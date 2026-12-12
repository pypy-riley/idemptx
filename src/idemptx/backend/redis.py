import json
import logging
import math
from collections.abc import Callable
from typing import Annotated, Any

import redis
import redis.asyncio as aioredis

from .base import AsyncStorageBackend, StorageBackend

logger = logging.getLogger(__name__)

# Compare-and-delete / compare-and-expire: only act on the lock while it still holds the caller's token.
_RELEASE_LOCK_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""

_REFRESH_LOCK_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('pexpire', KEYS[1], ARGV[2])
end
return 0
"""


def _ttl_ms(ttl: float) -> int:
    """Convert a TTL in seconds to whole milliseconds, never rounding a positive TTL down to zero."""
    return max(1, math.ceil(ttl * 1000))


def _is_scripting_unsupported(exc: redis.ResponseError) -> bool:
    """True when the server rejected EVALSHA/SCRIPT as an unknown command (e.g. fakeredis without lupa)."""
    return 'unknown command' in str(exc).lower()


class BaseRedisBackend:
    """
    Shared base logic for both sync and async Redis backends.
    Provides common key formatting and JSON serialization.

    Keys are namespaced as ``{prefix}cache:{key}`` for cached responses and
    ``{prefix}lock:{key}`` for locks, so a lock can never collide with cached data.

    Lock release and refresh run as Lua compare-and-set scripts. If the server does not
    support scripting, the backend logs a warning once and falls back to an equivalent
    WATCH/MULTI/EXEC optimistic transaction.
    """

    def __init__(self, prefix: Annotated[str, 'Key prefix namespace'] = 'idempotency:'):
        self.prefix = prefix
        self._scripting_supported = True

    def _key(self, key: str) -> str:
        return f'{self.prefix}cache:{key}'

    def _lock_key(self, key: str) -> str:
        return f'{self.prefix}lock:{key}'

    @staticmethod
    def _encode(value: dict) -> str:
        return json.dumps(value)

    @staticmethod
    def _decode(value: bytes | str | None) -> dict | None:
        if not value:
            return None
        return json.loads(value)

    @staticmethod
    def _token_matches(current: bytes | str | None, token: str) -> bool:
        if isinstance(current, bytes):
            current = current.decode()
        return current == token

    def _disable_scripting(self, exc: redis.ResponseError) -> None:
        self._scripting_supported = False
        logger.warning(
            'Redis server does not support Lua scripting (%s); falling back to WATCH/MULTI for lock compare-and-set.',
            exc,
        )


class RedisBackend(StorageBackend, BaseRedisBackend):
    """
    Redis-based synchronous implementation of the StorageBackend interface.

    Stores idempotent response payloads and manages distributed locks using Redis.
    """

    def __init__(
        self,
        redis_instance: redis.Redis,
        prefix: Annotated[str, 'Key prefix namespace'] = 'idempotency:',
    ):
        self.redis = redis_instance
        super().__init__(prefix=prefix)
        self._release_script = redis_instance.register_script(_RELEASE_LOCK_SCRIPT)
        self._refresh_script = redis_instance.register_script(_REFRESH_LOCK_SCRIPT)

    def get(self, key: str) -> dict | None:
        return self._decode(self.redis.get(self._key(key)))

    def set(self, key: str, value: dict, ttl: float) -> None:
        self.redis.set(self._key(key), self._encode(value), px=_ttl_ms(ttl))

    def acquire_lock(self, key: str, ttl: float, token: str) -> bool:
        return bool(self.redis.set(self._lock_key(key), token, nx=True, px=_ttl_ms(ttl)))

    def release_lock(self, key: str, token: str) -> bool:
        lock_key = self._lock_key(key)
        return self._compare_and_apply(self._release_script, lock_key, token, (), lambda pipe: pipe.delete(lock_key))

    def refresh_lock(self, key: str, ttl: float, token: str) -> bool:
        lock_key = self._lock_key(key)
        ttl_ms = _ttl_ms(ttl)
        return self._compare_and_apply(
            self._refresh_script, lock_key, token, (ttl_ms,), lambda pipe: pipe.pexpire(lock_key, ttl_ms)
        )

    def _compare_and_apply(
        self, script: Any, lock_key: str, token: str, extra_args: tuple, command: Callable[[Any], Any]
    ) -> bool:
        if self._scripting_supported:
            try:
                return bool(script(keys=[lock_key], args=[token, *extra_args]))
            except redis.ResponseError as exc:
                if not _is_scripting_unsupported(exc):
                    raise
                self._disable_scripting(exc)

        with self.redis.pipeline() as pipe:
            while True:
                try:
                    pipe.watch(lock_key)
                    if not self._token_matches(pipe.get(lock_key), token):
                        return False
                    pipe.multi()
                    command(pipe)
                    return bool(pipe.execute()[0])
                except redis.WatchError:
                    # The lock changed between WATCH and EXEC: re-check the owner.
                    continue


class AsyncRedisBackend(AsyncStorageBackend, BaseRedisBackend):
    """
    Redis-based asynchronous implementation of the AsyncStorageBackend interface.

    Supports awaitable operations for idempotent response caching and distributed locking.
    """

    def __init__(
        self,
        redis_instance: aioredis.Redis,
        prefix: Annotated[str, 'Key prefix namespace'] = 'idempotency:',
    ):
        self.redis = redis_instance
        super().__init__(prefix=prefix)
        self._release_script = redis_instance.register_script(_RELEASE_LOCK_SCRIPT)
        self._refresh_script = redis_instance.register_script(_REFRESH_LOCK_SCRIPT)

    async def get(self, key: str) -> dict | None:
        return self._decode(await self.redis.get(self._key(key)))

    async def set(self, key: str, value: dict, ttl: float) -> None:
        await self.redis.set(self._key(key), self._encode(value), px=_ttl_ms(ttl))

    async def acquire_lock(self, key: str, ttl: float, token: str) -> bool:
        return bool(await self.redis.set(self._lock_key(key), token, nx=True, px=_ttl_ms(ttl)))

    async def release_lock(self, key: str, token: str) -> bool:
        lock_key = self._lock_key(key)
        return await self._compare_and_apply(
            self._release_script, lock_key, token, (), lambda pipe: pipe.delete(lock_key)
        )

    async def refresh_lock(self, key: str, ttl: float, token: str) -> bool:
        lock_key = self._lock_key(key)
        ttl_ms = _ttl_ms(ttl)
        return await self._compare_and_apply(
            self._refresh_script, lock_key, token, (ttl_ms,), lambda pipe: pipe.pexpire(lock_key, ttl_ms)
        )

    async def _compare_and_apply(
        self, script: Any, lock_key: str, token: str, extra_args: tuple, command: Callable[[Any], Any]
    ) -> bool:
        if self._scripting_supported:
            try:
                return bool(await script(keys=[lock_key], args=[token, *extra_args]))
            except redis.ResponseError as exc:
                if not _is_scripting_unsupported(exc):
                    raise
                self._disable_scripting(exc)

        async with self.redis.pipeline() as pipe:
            while True:
                try:
                    await pipe.watch(lock_key)
                    if not self._token_matches(await pipe.get(lock_key), token):
                        return False
                    pipe.multi()
                    command(pipe)
                    return bool((await pipe.execute())[0])
                except redis.WatchError:
                    # The lock changed between WATCH and EXEC: re-check the owner.
                    continue
