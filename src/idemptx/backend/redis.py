import json
import math
from typing import Annotated, Any

import redis
import redis.asyncio as aioredis

from .base import AsyncStorageBackend, StorageBackend

# Take the lock if nobody holds it, or if the caller's token does already, leaving its expiry as it is: a client that
# retries commands may send this twice, when the reply to the first, which took the lock, was lost. It is a script like
# the others, so that a server that runs no scripts, where nothing could refresh or release the lock, never takes it.
_ACQUIRE_LOCK_SCRIPT = """
if redis.call('set', KEYS[1], ARGV[1], 'NX', 'PX', ARGV[2]) then
    return 1
end
if redis.call('get', KEYS[1]) == ARGV[1] then
    return 1
end
return 0
"""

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


_NEEDS_LUA = (
    'idemptx needs a Redis server that runs Lua scripts (EVALSHA and SCRIPT LOAD), and this one answered that it does '
    'not know the command. Use Redis 7 or later, or a service that allows Lua scripts. In tests with fakeredis, install '
    "its Lua support: pip install 'fakeredis[lua]'"
)


def _runs_no_scripts(exc: redis.ResponseError) -> bool:
    """
    Whether the error of a script says that the server does not know the command, as fakeredis without lupa does. An
    error that redis-py has a class of its own for, such as NoPermissionError, never does, whatever its message.
    """
    return type(exc) is redis.ResponseError and 'unknown command' in str(exc).lower()


# A lock counts as held or extended, and a response as stored, only on a value that redis-py returns when Redis did so.
# Something else at the other end of the connection may send what redis-py can read all the same: a TCP connection that
# connected to itself gives each command back, as a list, which is true. That is a failure of the storage, neither a
# success nor a "no" of Redis. So what redis-py returns is checked before it counts. Accepted are what its own response
# callback makes of a reply of Redis to that command, and that reply as it is, which a callback of the application may
# return instead; anything else raises redis.InvalidResponse. What redis-py made of the reply before is out of reach:
# an invalid reply that its callback turned into an accepted value passes.


def _is_exactly(reply: Any, kind: type) -> bool:
    """
    Whether the reply is of the built-in type `kind` itself. A subclass, which no callback of redis-py makes for these
    commands, can define what its values are equal to and whether they are true: a 0 of Redis could pass for a success.
    """
    return type(reply) is kind


def _invalid_reply(command: str, expected: str) -> redis.InvalidResponse:
    # Never the reply itself, which may hold the command: its keys, the lock's token or a response.
    return redis.InvalidResponse(
        f'invalid reply to {command}: expected {expected}. Whether the command ran is unknown. The other end of the '
        'connection may not be a Redis server, or a response callback of the client may have changed the reply'
    )


def _value(reply: Any) -> bytes | str | None:
    """Returns the reply to a GET: the value, whatever it holds, or None."""
    if reply is None or _is_exactly(reply, bytes) or _is_exactly(reply, str):
        return reply
    raise _invalid_reply('GET', 'bytes, str or None')


def _check_ok(reply: Any) -> None:
    """Checks that the reply to a SET is OK, which redis-py makes True."""
    if reply is True or (_is_exactly(reply, bytes) and reply == b'OK') or (_is_exactly(reply, str) and reply == 'OK'):
        return
    raise _invalid_reply('SET', 'True or OK')


def _flag(reply: Any) -> bool:
    """Returns the reply of a script, 1 or 0, as a bool."""
    if _is_exactly(reply, int) and reply in (0, 1):
        return reply == 1
    raise _invalid_reply('EVALSHA', '1 or 0')


class BaseRedisBackend:
    """
    Shared base logic for both sync and async Redis backends.
    Provides common key formatting and JSON serialization.

    Keys are namespaced as ``{prefix}cache:{{key}}`` for cached responses and
    ``{prefix}lock:{{key}}`` for locks, so a lock can never collide with cached data. The
    ``{key}`` hash tag keeps both keys of one request in the same Redis Cluster slot.

    Each lock operation is one Lua script, so the server must run Lua scripts: on one that runs
    none, they raise redis.ResponseError, and no lock is taken.

    What redis-py returns for each command is checked before it counts (see ``_value``,
    ``_check_ok`` and ``_flag``): any value but those they accept makes the operation raise
    redis.InvalidResponse, a storage failure, with an outcome unknown. Nothing is sent again for
    it, and the connection is left to the client. An invalid reply that redis-py turned into one
    of these values cannot be told from a valid one.
    """

    def __init__(self, prefix: Annotated[str, 'Key prefix namespace'] = 'idempotency:'):
        self.prefix = prefix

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
        self._acquire_script = redis_instance.register_script(_ACQUIRE_LOCK_SCRIPT)
        self._release_script = redis_instance.register_script(_RELEASE_LOCK_SCRIPT)
        self._refresh_script = redis_instance.register_script(_REFRESH_LOCK_SCRIPT)
        self._commit_script = redis_instance.register_script(_COMMIT_RESULT_SCRIPT)

    def get(self, key: str) -> dict[str, Any] | None:
        return self._decode(_value(self.redis.get(self._key(key))))

    def set(self, key: str, value: dict[str, Any], ttl: float) -> None:
        _check_ok(self.redis.set(self._key(key), self._encode(value), px=_ttl_ms(ttl)))

    def acquire_lock(self, key: str, ttl: float, token: str) -> bool:
        return self._run_script(self._acquire_script, [self._lock_key(key)], [token, _ttl_ms(ttl)])

    def release_lock(self, key: str, token: str) -> bool:
        return self._run_script(self._release_script, [self._lock_key(key)], [token])

    def refresh_lock(self, key: str, ttl: float, token: str) -> bool:
        return self._run_script(self._refresh_script, [self._lock_key(key)], [token, _ttl_ms(ttl)])

    def commit_result(self, key: str, value: dict[str, Any], ttl: float, token: str) -> bool:
        keys = [self._lock_key(key), self._key(key)]
        return self._run_script(self._commit_script, keys, [token, self._encode(value), _ttl_ms(ttl)])

    def _run_script(self, script: Any, keys: list[str], args: list[Any]) -> bool:
        try:
            return _flag(script(keys=keys, args=args))
        except redis.ResponseError as exc:
            if _runs_no_scripts(exc):
                raise redis.ResponseError(_NEEDS_LUA) from exc
            raise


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
        self._acquire_script = redis_instance.register_script(_ACQUIRE_LOCK_SCRIPT)
        self._release_script = redis_instance.register_script(_RELEASE_LOCK_SCRIPT)
        self._refresh_script = redis_instance.register_script(_REFRESH_LOCK_SCRIPT)
        self._commit_script = redis_instance.register_script(_COMMIT_RESULT_SCRIPT)

    async def get(self, key: str) -> dict[str, Any] | None:
        return self._decode(_value(await self.redis.get(self._key(key))))

    async def set(self, key: str, value: dict[str, Any], ttl: float) -> None:
        _check_ok(await self.redis.set(self._key(key), self._encode(value), px=_ttl_ms(ttl)))

    async def acquire_lock(self, key: str, ttl: float, token: str) -> bool:
        return await self._run_script(self._acquire_script, [self._lock_key(key)], [token, _ttl_ms(ttl)])

    async def release_lock(self, key: str, token: str) -> bool:
        return await self._run_script(self._release_script, [self._lock_key(key)], [token])

    async def refresh_lock(self, key: str, ttl: float, token: str) -> bool:
        return await self._run_script(self._refresh_script, [self._lock_key(key)], [token, _ttl_ms(ttl)])

    async def commit_result(self, key: str, value: dict[str, Any], ttl: float, token: str) -> bool:
        keys = [self._lock_key(key), self._key(key)]
        return await self._run_script(self._commit_script, keys, [token, self._encode(value), _ttl_ms(ttl)])

    async def _run_script(self, script: Any, keys: list[str], args: list[Any]) -> bool:
        try:
            return _flag(await script(keys=keys, args=args))
        except redis.ResponseError as exc:
            if _runs_no_scripts(exc):
                raise redis.ResponseError(_NEEDS_LUA) from exc
            raise
