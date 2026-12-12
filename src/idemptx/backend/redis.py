import json
import logging
import math
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

import redis
import redis.asyncio as aioredis

from .base import AsyncStorageBackend, StorageBackend

logger: logging.Logger = logging.getLogger(__name__)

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

# Store the response (KEYS[2]) if the lock (KEYS[1]) is still ours, releasing it in the same step, or if
# nobody holds the lock and nothing is stored yet. Never overwrite a newer owner's lock or response.
_COMMIT_RESULT_SCRIPT = """
local owner = redis.call('get', KEYS[1])
if owner == ARGV[1] then
    redis.call('set', KEYS[2], ARGV[2], 'PX', ARGV[3])
    redis.call('del', KEYS[1])
    return 1
end
if not owner and redis.call('exists', KEYS[2]) == 0 then
    redis.call('set', KEYS[2], ARGV[2], 'PX', ARGV[3])
    return 1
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

    Keys are namespaced as ``{prefix}cache:{{key}}`` for cached responses and
    ``{prefix}lock:{{key}}`` for locks, so a lock can never collide with cached data. The
    ``{key}`` hash tag keeps both keys of one request in the same Redis Cluster slot.

    Lock release, refresh and result commits run as Lua compare-and-set scripts. If the server
    does not support scripting, the backend logs a warning once and falls back to an equivalent
    WATCH/MULTI/EXEC optimistic transaction.
    """

    def __init__(self, prefix: Annotated[str, 'Key prefix namespace'] = 'idempotency:'):
        self.prefix = prefix
        self._scripting_supported = True

    def _key(self, key: str) -> str:
        return f'{self.prefix}cache:{{{key}}}'

    def _lock_key(self, key: str) -> str:
        return f'{self.prefix}lock:{{{key}}}'

    @staticmethod
    def _encode(value: dict[str, Any]) -> str:
        return json.dumps(value)

    @staticmethod
    def _decode(value: bytes | str | None) -> dict[str, Any] | None:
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
        self._commit_script = redis_instance.register_script(_COMMIT_RESULT_SCRIPT)

    def get(self, key: str) -> dict[str, Any] | None:
        return self._decode(self.redis.get(self._key(key)))

    def set(self, key: str, value: dict[str, Any], ttl: float) -> None:
        self.redis.set(self._key(key), self._encode(value), px=_ttl_ms(ttl))

    def acquire_lock(self, key: str, ttl: float, token: str) -> bool:
        lock_key = self._lock_key(key)
        if self.redis.set(lock_key, token, nx=True, px=_ttl_ms(ttl)):
            return True
        # A client that retries commands may have sent this SET NX twice: the first one took the lock but its reply
        # was lost, so the retry found the lock taken. Check whether it is ours (its expiry is left as it is).
        return self._token_matches(self.redis.get(lock_key), token)

    def release_lock(self, key: str, token: str) -> bool:
        lock_key = self._lock_key(key)

        def transaction(pipe) -> bool:
            if not self._token_matches(pipe.get(lock_key), token):
                return False
            pipe.multi()
            pipe.delete(lock_key)
            return bool(pipe.execute()[0])

        return self._atomically(self._release_script, [lock_key], [token], transaction)

    def refresh_lock(self, key: str, ttl: float, token: str) -> bool:
        lock_key = self._lock_key(key)
        ttl_ms = _ttl_ms(ttl)

        def transaction(pipe) -> bool:
            if not self._token_matches(pipe.get(lock_key), token):
                return False
            pipe.multi()
            pipe.pexpire(lock_key, ttl_ms)
            return bool(pipe.execute()[0])

        return self._atomically(self._refresh_script, [lock_key], [token, ttl_ms], transaction)

    def commit_result(self, key: str, value: dict[str, Any], ttl: float, token: str) -> bool:
        lock_key, cache_key = self._lock_key(key), self._key(key)
        payload, ttl_ms = self._encode(value), _ttl_ms(ttl)

        def transaction(pipe) -> bool:
            owner = pipe.get(lock_key)
            if owner is None:
                if pipe.exists(cache_key):
                    return False
            elif not self._token_matches(owner, token):
                return False
            pipe.multi()
            pipe.set(cache_key, payload, px=ttl_ms)
            if owner is not None:
                pipe.delete(lock_key)
            pipe.execute()
            return True

        return self._atomically(self._commit_script, [lock_key, cache_key], [token, payload, ttl_ms], transaction)

    def _atomically(self, script: Any, keys: list, args: list, transaction: Callable[[Any], bool]) -> bool:
        """Run a compare-and-set as a Lua script, or as a WATCH/MULTI/EXEC transaction without scripting."""
        if self._scripting_supported:
            try:
                return bool(script(keys=keys, args=args))
            except redis.ResponseError as exc:
                if not _is_scripting_unsupported(exc):
                    raise
                self._disable_scripting(exc)

        with self.redis.pipeline() as pipe:
            while True:
                try:
                    pipe.watch(*keys)
                    return transaction(pipe)
                except redis.WatchError:
                    # A watched key changed between WATCH and EXEC: re-check from scratch.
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
        self._commit_script = redis_instance.register_script(_COMMIT_RESULT_SCRIPT)

    async def get(self, key: str) -> dict[str, Any] | None:
        return self._decode(await self.redis.get(self._key(key)))

    async def set(self, key: str, value: dict[str, Any], ttl: float) -> None:
        await self.redis.set(self._key(key), self._encode(value), px=_ttl_ms(ttl))

    async def acquire_lock(self, key: str, ttl: float, token: str) -> bool:
        lock_key = self._lock_key(key)
        if await self.redis.set(lock_key, token, nx=True, px=_ttl_ms(ttl)):
            return True
        # A client that retries commands may have sent this SET NX twice: the first one took the lock but its reply
        # was lost, so the retry found the lock taken. Check whether it is ours (its expiry is left as it is).
        return self._token_matches(await self.redis.get(lock_key), token)

    async def release_lock(self, key: str, token: str) -> bool:
        lock_key = self._lock_key(key)

        async def transaction(pipe) -> bool:
            if not self._token_matches(await pipe.get(lock_key), token):
                return False
            pipe.multi()
            pipe.delete(lock_key)
            return bool((await pipe.execute())[0])

        return await self._atomically(self._release_script, [lock_key], [token], transaction)

    async def refresh_lock(self, key: str, ttl: float, token: str) -> bool:
        lock_key = self._lock_key(key)
        ttl_ms = _ttl_ms(ttl)

        async def transaction(pipe) -> bool:
            if not self._token_matches(await pipe.get(lock_key), token):
                return False
            pipe.multi()
            pipe.pexpire(lock_key, ttl_ms)
            return bool((await pipe.execute())[0])

        return await self._atomically(self._refresh_script, [lock_key], [token, ttl_ms], transaction)

    async def commit_result(self, key: str, value: dict[str, Any], ttl: float, token: str) -> bool:
        lock_key, cache_key = self._lock_key(key), self._key(key)
        payload, ttl_ms = self._encode(value), _ttl_ms(ttl)

        async def transaction(pipe) -> bool:
            owner = await pipe.get(lock_key)
            if owner is None:
                if await pipe.exists(cache_key):
                    return False
            elif not self._token_matches(owner, token):
                return False
            pipe.multi()
            pipe.set(cache_key, payload, px=ttl_ms)
            if owner is not None:
                pipe.delete(lock_key)
            await pipe.execute()
            return True

        return await self._atomically(self._commit_script, [lock_key, cache_key], [token, payload, ttl_ms], transaction)

    async def _atomically(
        self, script: Any, keys: list, args: list, transaction: Callable[[Any], Awaitable[bool]]
    ) -> bool:
        """Run a compare-and-set as a Lua script, or as a WATCH/MULTI/EXEC transaction without scripting."""
        if self._scripting_supported:
            try:
                return bool(await script(keys=keys, args=args))
            except redis.ResponseError as exc:
                if not _is_scripting_unsupported(exc):
                    raise
                self._disable_scripting(exc)

        async with self.redis.pipeline() as pipe:
            while True:
                try:
                    await pipe.watch(*keys)
                    return await transaction(pipe)
                except redis.WatchError:
                    # A watched key changed between WATCH and EXEC: re-check from scratch.
                    continue
