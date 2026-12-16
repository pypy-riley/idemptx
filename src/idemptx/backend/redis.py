import json
import logging
import math
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, NoReturn

import redis
import redis.asyncio as aioredis
from redis.asyncio.retry import Retry as AsyncRetry
from redis.backoff import NoBackoff
from redis.retry import Retry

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
    """True when the error of a script call says "unknown command", as without EVALSHA (e.g. fakeredis without lupa)."""
    return 'unknown command' in str(exc).lower()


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


def _ok(command: str, reply: Any, *, or_none: bool = False) -> bool:
    """
    Returns True for OK, which redis-py makes True: the only reply to a SET or a WATCH. With `or_none`, returns False
    for None, the reply to a SET NX that found the key taken.
    """
    if reply is None and or_none:
        return False
    if reply is True or (_is_exactly(reply, bytes) and reply == b'OK') or (_is_exactly(reply, str) and reply == 'OK'):
        return True
    raise _invalid_reply(command, 'True, OK or None' if or_none else 'True or OK')


def _flag(command: str, reply: Any, *, or_bool: bool = False) -> bool:
    """Returns the reply 1 or 0 as a bool. With `or_bool`, it may be one already, which redis-py makes PEXPIRE's."""
    if _is_exactly(reply, int) and reply in (0, 1):
        return reply == 1
    if or_bool and (reply is True or reply is False):
        return reply is True
    raise _invalid_reply(command, '1 or 0, or True or False' if or_bool else '1 or 0')


def _exec_replies(replies: Any, commands: int) -> list[Any]:
    """Returns the replies to the `commands` commands of a MULTI ... EXEC, each still to be checked."""
    if _is_exactly(replies, list) and len(replies) == commands:
        return replies
    raise _invalid_reply('EXEC', f'a list of {commands}')


def _check_stored(replies: Any, *, released: bool) -> None:
    """Checks the replies to the MULTI ... EXEC that stored a response and, if `released`, deleted the lock."""
    stored, *deleted = _exec_replies(replies, 2 if released else 1)
    _ok('SET', stored)
    if released and not _flag('DEL', deleted[0]):
        # EXEC runs only while the lock is as it was read, ours, so DEL finds it.
        raise _invalid_reply('DEL', '1')


# A WATCH/MULTI transaction whose connection failed (a connection error or a timeout) or had to connect again after its
# WATCH starts over from the WATCH, this many times at most in one operation, in all; the next time makes the operation
# raise redis.ConnectionError instead, with an outcome unknown. A WatchError with neither (a watched key that changed, or
# one that a response callback of the application raised) starts it over as often as it happens.
_MAX_CONNECTION_PROBLEMS = 3

# The methods that a redis-py connection calls on itself to connect when it is not connected, before it sends a command:
# send_packed_command() calls connect() before redis-py 6 and connect_check_health() from redis-py 6 on, where connect()
# calls connect_check_health() too. Both are replaced whatever the version: one that redis-py does not have is never
# called. A connection never connects to read a reply.
_CONNECT_METHODS = ('connect', 'connect_check_health')

_ABSENT = object()


class _ConnectionReplaced(Exception):
    """The connection of a WATCH/MULTI transaction had to connect again after its WATCH, which a new one lacks."""


class _RetryNothing(Retry):
    """
    The retry policy of a connection while it runs a WATCH/MULTI transaction: it sends no command again, and calls
    ``failed()`` before it hands an error to redis-py's failure handler (a connection error or a timeout).
    """

    def __init__(self, failed: Callable[[], None]) -> None:
        super().__init__(NoBackoff(), 0)
        self._failed = failed

    def call_with_retry(self, do: Callable[[], Any], fail: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        def failing(*details: Any) -> Any:
            self._failed()
            return fail(*details)

        return super().call_with_retry(do, failing, *args, **kwargs)


class _AsyncRetryNothing(AsyncRetry):
    """
    The retry policy of an asyncio connection while it runs a WATCH/MULTI transaction: it sends no command again, and
    calls ``failed()`` before it hands an error to redis-py's failure handler (a connection error or a timeout).
    """

    def __init__(self, failed: Callable[[], None]) -> None:
        super().__init__(NoBackoff(), 0)
        self._failed = failed

    async def call_with_retry(self, do: Callable[[], Any], fail: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        async def failing(*details: Any) -> Any:
            self._failed()
            return await fail(*details)

        return await super().call_with_retry(do, failing, *args, **kwargs)


class _KeepWatchConnection:
    """
    Keeps a WATCH/MULTI transaction on the connection of its WATCH, from its WATCH until its pipeline resets.

    A WATCH holds on the connection it was sent on only. When that connection is dropped after the WATCH (the
    application calls ``disconnect()`` on the client's pool, a health check fails, ...), redis-py connects again before
    the next command without raising, and the transaction would go on without the WATCH, so without the compare it
    stands for. Once the WATCH has its reply, ``install()`` changes the connection, on that object only:

    - its connect methods raise ``_ConnectionReplaced`` instead of connecting, and count it in ``refused``: no read or
      command of the transaction is then sent on another connection, and the caller starts the transaction over;
    - its ``retry``, through which redis-py runs each command of a pipeline, is one that sends no command again
      (``retry_nothing``), in place of the client's: a retry of the client would send MULTI ... EXEC again once EXEC
      found a watched key changed, when redis-py no longer watches, and it would loop on a refusal to connect, out of
      the caller's reach. The errors that the default policy handles (connection errors and timeouts), whatever errors
      the client's policy lists, still go through redis-py's failure handler, which disconnects and, while watching,
      raises ``WatchError``: ``failed`` tells that the connection failed so, which that ``WatchError`` does not. Any
      other error, a refusal to connect included, is raised as it is.

    A retry policy that the application sets on the client during the transaction (``set_retry()`` sets it on the
    connections in use too) runs the rest of it: it may turn a refusal into a ``WatchError``, or retry without end,
    which is why the caller counts refusals with ``refused`` rather than by what it catches. It does not call
    ``failed``, though: a connection that fails in the attempt in which the policy changed may not count, so that the
    caller's limit holds only while the client's settings stay as they are.

    ``remove()`` puts the connection back as it was, but for what was replaced again in the meantime (by
    ``set_retry()``, say), which stays as it is. The pipeline's reset calls it first, before its ``UNWATCH`` and before
    the connection goes back to the pool, so that the reset, whoever uses the connection next, the connect callbacks,
    the handshake and the client's retry policy are left to redis-py. A connection whose connect methods or ``retry``
    cannot be replaced on the object makes ``install()`` raise ``TypeError``, after the WATCH and before any read or
    command of the transaction is sent.
    """

    def __init__(self, pipe: Any, retry_nothing: Callable[[Callable[[], None]], Retry | AsyncRetry]) -> None:
        self.refused = 0
        self.failed = False
        self._pipe = pipe
        self._retry_nothing = retry_nothing(self._fail)
        self._replaced: list[tuple[dict[str, Any], str, object, object]] = []

    @property
    def connection_problems(self) -> int:
        """The refusals to connect again in this attempt, and one more if its connection failed."""
        return self.refused + (1 if self.failed else 0)

    def install(self) -> None:
        """Starts keeping the transaction, once the WATCH has its reply. The caller calls remove() whatever happens."""
        connection = self._pipe.connection
        refuse = self._refuse
        for name in _CONNECT_METHODS:
            self._replace(connection, name, refuse)
        self._replace(connection, 'retry', self._retry_nothing)
        self._replace(self._pipe, 'reset', self._removed_before(self._pipe.reset))

    def remove(self) -> None:
        """Puts back what it replaced and that still has the value it set. Once removed, it does nothing."""
        while self._replaced:
            own, name, previous, value = self._replaced.pop()
            if own.get(name, _ABSENT) is not value:
                # Replaced again since: the newer value stays.
                continue
            if previous is _ABSENT:
                del own[name]
            else:
                own[name] = previous

    def _replace(self, owner: Any, name: str, value: object) -> None:
        # On the object itself, whatever its class has: an attribute of its own comes first, unless its class has a
        # data descriptor (a property, say) under that name. vars() raises TypeError for an object without attributes
        # of its own.
        own = vars(owner)
        self._replaced.append((own, name, own.get(name, _ABSENT), value))
        own[name] = value
        if getattr(owner, name, None) is not value:
            raise TypeError(
                f'{type(owner).__name__}.{name} cannot be replaced on the object, which the WATCH/MULTI fallback of '
                'the lock needs to keep a transaction on the connection of its WATCH'
            )

    def _removed_before(self, reset: Callable[..., Any]) -> Callable[..., Any]:
        def reset_as_before(*args: Any, **kwargs: Any) -> Any:
            self.remove()
            return reset(*args, **kwargs)

        return reset_as_before

    def _refuse(self, *args: object, **kwargs: object) -> NoReturn:
        self.refused += 1
        raise _ConnectionReplaced('the connection of a WATCH/MULTI transaction had to connect again after its WATCH')

    def _fail(self) -> None:
        # Once in an attempt, however many failure handlers the error goes through (a failed health check runs inside
        # the command it checks for).
        self.failed = True


def _gave_up(problems: int) -> redis.ConnectionError:
    return redis.ConnectionError(
        'gave up the WATCH/MULTI transaction of a lock operation, whose outcome is unknown: its connection failed or '
        f'had to connect again after the WATCH {problems} times'
    )


class BaseRedisBackend:
    """
    Shared base logic for both sync and async Redis backends.
    Provides common key formatting and JSON serialization.

    Keys are namespaced as ``{prefix}cache:{{key}}`` for cached responses and
    ``{prefix}lock:{{key}}`` for locks, so a lock can never collide with cached data. The
    ``{key}`` hash tag keeps both keys of one request in the same Redis Cluster slot.

    Lock release, refresh and result commits run as Lua compare-and-set scripts. If the server
    does not support scripting, the backend logs a warning once and falls back to an equivalent
    WATCH/MULTI/EXEC optimistic transaction. Its reads and commands are sent on the connection
    its WATCH was sent on or not at all, and the client's retry policy sends none of them again:
    when that connection fails or has to connect again in between, the transaction starts over
    from the WATCH, three times at most in all before the operation raises redis.ConnectionError,
    with an outcome unknown if an EXEC sent before lost its reply (see ``_KeepWatchConnection``).

    What redis-py returns for each command is checked before it counts (see ``_value``, ``_ok``,
    ``_flag`` and ``_exec_replies``): any value but those they accept makes the operation raise
    redis.InvalidResponse, a storage failure, with an outcome unknown. Nothing is sent again for
    it, and the connection is left to the client. An invalid reply that redis-py turned into one
    of these values cannot be told from a valid one.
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
        return self._decode(_value(self.redis.get(self._key(key))))

    def set(self, key: str, value: dict[str, Any], ttl: float) -> None:
        _ok('SET', self.redis.set(self._key(key), self._encode(value), px=_ttl_ms(ttl)))

    def acquire_lock(self, key: str, ttl: float, token: str) -> bool:
        lock_key = self._lock_key(key)
        if _ok('SET NX', self.redis.set(lock_key, token, nx=True, px=_ttl_ms(ttl)), or_none=True):
            return True
        # A client that retries commands may have sent this SET NX twice: the first one took the lock but its reply
        # was lost, so the retry found the lock taken. Check whether it is ours (its expiry is left as it is).
        return self._token_matches(_value(self.redis.get(lock_key)), token)

    def release_lock(self, key: str, token: str) -> bool:
        lock_key = self._lock_key(key)

        def transaction(pipe) -> bool:
            if not self._token_matches(_value(pipe.get(lock_key)), token):
                return False
            pipe.multi()
            pipe.delete(lock_key)
            return _flag('DEL', _exec_replies(pipe.execute(), 1)[0])

        return self._atomically(self._release_script, [lock_key], [token], transaction)

    def refresh_lock(self, key: str, ttl: float, token: str) -> bool:
        lock_key = self._lock_key(key)
        ttl_ms = _ttl_ms(ttl)

        def transaction(pipe) -> bool:
            if not self._token_matches(_value(pipe.get(lock_key)), token):
                return False
            pipe.multi()
            pipe.pexpire(lock_key, ttl_ms)
            return _flag('PEXPIRE', _exec_replies(pipe.execute(), 1)[0], or_bool=True)

        return self._atomically(self._refresh_script, [lock_key], [token, ttl_ms], transaction)

    def commit_result(self, key: str, value: dict[str, Any], ttl: float, token: str) -> bool:
        lock_key, cache_key = self._lock_key(key), self._key(key)
        payload, ttl_ms = self._encode(value), _ttl_ms(ttl)

        def transaction(pipe) -> bool:
            owner = _value(pipe.get(lock_key))
            if owner is None:
                if _flag('EXISTS', pipe.exists(cache_key)):
                    return False
            elif not self._token_matches(owner, token):
                return False
            pipe.multi()
            pipe.set(cache_key, payload, px=ttl_ms)
            if owner is not None:
                pipe.delete(lock_key)
            _check_stored(pipe.execute(), released=owner is not None)
            return True

        return self._atomically(self._commit_script, [lock_key, cache_key], [token, payload, ttl_ms], transaction)

    def _atomically(self, script: Any, keys: list, args: list, transaction: Callable[[Any], bool]) -> bool:
        """
        Run a compare-and-set as a Lua script, or as a WATCH/MULTI/EXEC transaction without scripting.

        The transaction starts over, from the WATCH, when it raises WatchError with no connection problem (a watched
        key changed before EXEC, or a response callback of the application raised it), as often as it happens. It
        starts over as well when its connection failed (a connection error or a timeout, which redis-py raises
        WatchError for while watching) or had to connect again after the WATCH, which a new connection would not have:
        that, _MAX_CONNECTION_PROBLEMS times at most in all, after which it raises redis.ConnectionError. An EXEC sent
        before may have taken effect, its reply lost: that error leaves the outcome unknown. The client's retry policy
        takes no part in the transaction (see _KeepWatchConnection), unless the application sets another one on the
        client during it; how another error comes out is redis-py's. A reply that its check does not accept
        ends the operation with redis.InvalidResponse: neither a connection problem nor a server without scripting, it
        starts nothing over, and the pipeline resets as usual.
        """
        if self._scripting_supported:
            try:
                return _flag('EVALSHA', script(keys=keys, args=args))
            except redis.ResponseError as exc:
                if not _is_scripting_unsupported(exc):
                    raise
                self._disable_scripting(exc)

        with self.redis.pipeline() as pipe:
            problems = 0
            while True:
                keep = _KeepWatchConnection(pipe, _RetryNothing)
                try:
                    _ok('WATCH', pipe.watch(*keys))
                    keep.install()
                    return transaction(pipe)
                except redis.WatchError:
                    if not keep.connection_problems:
                        # A watched key changed between WATCH and EXEC, or a response callback of the application raised
                        # WatchError: re-check from scratch, as often as it happens.
                        continue
                    # The connection failed while watching, which redis-py raises WatchError for, or a retry policy set
                    # on the client during the transaction turned a refusal into one.
                except _ConnectionReplaced:
                    pass
                finally:
                    keep.remove()
                # The connection failed, or had to connect again, after the WATCH: nothing of the transaction was sent on
                # a new connection, but a MULTI ... EXEC whose reply was lost may have run. Reset the pipeline, which may
                # still be watching (when a read was refused), and re-check from scratch. Each such attempt counts, with
                # each refusal in it (a retry policy set on the client during the transaction may run into several).
                pipe.reset()
                problems += keep.connection_problems
                if problems > _MAX_CONNECTION_PROBLEMS:
                    raise _gave_up(problems)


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
        return self._decode(_value(await self.redis.get(self._key(key))))

    async def set(self, key: str, value: dict[str, Any], ttl: float) -> None:
        _ok('SET', await self.redis.set(self._key(key), self._encode(value), px=_ttl_ms(ttl)))

    async def acquire_lock(self, key: str, ttl: float, token: str) -> bool:
        lock_key = self._lock_key(key)
        if _ok('SET NX', await self.redis.set(lock_key, token, nx=True, px=_ttl_ms(ttl)), or_none=True):
            return True
        # A client that retries commands may have sent this SET NX twice: the first one took the lock but its reply
        # was lost, so the retry found the lock taken. Check whether it is ours (its expiry is left as it is).
        return self._token_matches(_value(await self.redis.get(lock_key)), token)

    async def release_lock(self, key: str, token: str) -> bool:
        lock_key = self._lock_key(key)

        async def transaction(pipe) -> bool:
            if not self._token_matches(_value(await pipe.get(lock_key)), token):
                return False
            pipe.multi()
            pipe.delete(lock_key)
            return _flag('DEL', _exec_replies(await pipe.execute(), 1)[0])

        return await self._atomically(self._release_script, [lock_key], [token], transaction)

    async def refresh_lock(self, key: str, ttl: float, token: str) -> bool:
        lock_key = self._lock_key(key)
        ttl_ms = _ttl_ms(ttl)

        async def transaction(pipe) -> bool:
            if not self._token_matches(_value(await pipe.get(lock_key)), token):
                return False
            pipe.multi()
            pipe.pexpire(lock_key, ttl_ms)
            return _flag('PEXPIRE', _exec_replies(await pipe.execute(), 1)[0], or_bool=True)

        return await self._atomically(self._refresh_script, [lock_key], [token, ttl_ms], transaction)

    async def commit_result(self, key: str, value: dict[str, Any], ttl: float, token: str) -> bool:
        lock_key, cache_key = self._lock_key(key), self._key(key)
        payload, ttl_ms = self._encode(value), _ttl_ms(ttl)

        async def transaction(pipe) -> bool:
            owner = _value(await pipe.get(lock_key))
            if owner is None:
                if _flag('EXISTS', await pipe.exists(cache_key)):
                    return False
            elif not self._token_matches(owner, token):
                return False
            pipe.multi()
            pipe.set(cache_key, payload, px=ttl_ms)
            if owner is not None:
                pipe.delete(lock_key)
            _check_stored(await pipe.execute(), released=owner is not None)
            return True

        return await self._atomically(self._commit_script, [lock_key, cache_key], [token, payload, ttl_ms], transaction)

    async def _atomically(
        self, script: Any, keys: list, args: list, transaction: Callable[[Any], Awaitable[bool]]
    ) -> bool:
        """
        Run a compare-and-set as a Lua script, or as a WATCH/MULTI/EXEC transaction without scripting.

        The transaction starts over, from the WATCH, when it raises WatchError with no connection problem (a watched
        key changed before EXEC, or a response callback of the application raised it), as often as it happens. It
        starts over as well when its connection failed (a connection error or a timeout, which redis-py raises
        WatchError for while watching) or had to connect again after the WATCH, which a new connection would not have:
        that, _MAX_CONNECTION_PROBLEMS times at most in all, after which it raises redis.ConnectionError. An EXEC sent
        before may have taken effect, its reply lost: that error leaves the outcome unknown. The client's retry policy
        takes no part in the transaction (see _KeepWatchConnection), unless the application sets another one on the
        client during it; how another error comes out is redis-py's. A reply that its check does not accept
        ends the operation with redis.InvalidResponse: neither a connection problem nor a server without scripting, it
        starts nothing over, and the pipeline resets as usual.
        """
        if self._scripting_supported:
            try:
                return _flag('EVALSHA', await script(keys=keys, args=args))
            except redis.ResponseError as exc:
                if not _is_scripting_unsupported(exc):
                    raise
                self._disable_scripting(exc)

        async with self.redis.pipeline() as pipe:
            problems = 0
            while True:
                keep = _KeepWatchConnection(pipe, _AsyncRetryNothing)
                try:
                    _ok('WATCH', await pipe.watch(*keys))
                    keep.install()
                    return await transaction(pipe)
                except redis.WatchError:
                    if not keep.connection_problems:
                        # A watched key changed between WATCH and EXEC, or a response callback of the application raised
                        # WatchError: re-check from scratch, as often as it happens.
                        continue
                    # The connection failed while watching, which redis-py raises WatchError for, or a retry policy set
                    # on the client during the transaction turned a refusal into one.
                except _ConnectionReplaced:
                    pass
                finally:
                    keep.remove()
                # The connection failed, or had to connect again, after the WATCH: nothing of the transaction was sent on
                # a new connection, but a MULTI ... EXEC whose reply was lost may have run. Reset the pipeline, which may
                # still be watching (when a read was refused), and re-check from scratch. Each such attempt counts, with
                # each refusal in it (a retry policy set on the client during the transaction may run into several).
                await pipe.reset()
                problems += keep.connection_problems
                if problems > _MAX_CONNECTION_PROBLEMS:
                    raise _gave_up(problems)
