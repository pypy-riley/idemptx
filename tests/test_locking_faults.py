"""
The WATCH/MULTI fallback of the lock against faults of the network: a real Redis behind the TCP proxy of
tests/redis_fault_proxy.py, which loses the reply to a command of the transaction and closes the connection, while
the WATCH and connecting again go through as usual. The helpers of the fallback's tests are those of
tests/test_locking.py, which cannot import the proxy itself (the proxy imports from it).
"""

import contextlib

import pytest
import redis
import redis.asyncio.retry
import redis.retry
from redis.backoff import NoBackoff

from tests.redis_compat import close_client
from tests.redis_fault_proxy import RedisFaultProxy
from tests.test_locking import (  # noqa: F401 (redis_server_url: a fixture of the tests)
    REAL_REDIS_KINDS,
    backend_of_kind,
    interfere_with_watch_attempts,
    redis_server_url,
    resolve,
)

# The client's retry policy: redis-py's default, and one that retries nothing, and would let a timeout only go through
# redis-py's failure handler, which raises WatchError for it while watching.
CLIENTS = ['default', 'timeouts-only']

# The command of the transaction whose reply is lost: the read of the lock after the WATCH, or MULTI ... EXEC, which
# Redis runs before its reply is lost.
COMMANDS = ['GET', 'EXEC']


def client_options(kind: str, client: str) -> dict:
    if client == 'default':
        return {}
    retry_class = redis.asyncio.retry.Retry if kind.endswith('-async') else redis.retry.Retry
    return {'retry': retry_class(NoBackoff(), 0, (redis.TimeoutError,))}


def is_command(name: str):
    return lambda command: command[0].upper() == name.encode()


@contextlib.asynccontextmanager
async def watch_fallback_behind_proxy(request, kind: str, client: str):
    """
    A Redis backend of `kind`, whose lock uses the WATCH/MULTI fallback, connected to the server through a proxy, and a
    sync client connected to the server directly, to look at the lock without going through the proxy.
    """
    server_url = request.getfixturevalue('redis_server_url')
    direct = redis.Redis.from_url(server_url)
    try:
        with RedisFaultProxy(server_url) as proxy:
            async with backend_of_kind(request, kind, url=proxy.url, **client_options(kind, client)) as storage:
                storage._scripting_supported = False
                yield storage, proxy, direct
    finally:
        close_client(direct)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
@pytest.mark.parametrize('client', CLIENTS)
@pytest.mark.parametrize('command', COMMANDS)
async def test_watch_fallback_gives_up_at_the_fourth_lost_reply(request, kind, client, command):
    """
    A reply of the transaction that is lost each time, the connection closed, is a connection problem each time,
    whatever errors the client's retry policy lists: the fourth makes the operation give up, without a fifth WATCH,
    and its ConnectionError leaves the outcome unknown. A lost reply to MULTI ... EXEC, which Redis ran, has the
    refresh take effect once under each WATCH, four times in all.
    """
    async with watch_fallback_behind_proxy(request, kind, client) as (storage, proxy, direct):
        lock_key = storage._lock_key('k')
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        lost = [proxy.lose_reply(is_command(command)) for _ in range(10)]

        with pytest.raises(redis.ConnectionError, match='outcome is unknown.* 4 times'):
            await resolve(storage.refresh_lock('k', ttl=60, token='a'))

        assert sum(fault.replied.is_set() for fault in lost) == 4
        assert proxy.count('WATCH') == 4
        assert proxy.count('GET') == 4
        assert direct.get(lock_key) == b'a'
        if command == 'GET':
            assert proxy.count('EXEC') == 0
            assert direct.pttl(lock_key) <= 10_000
        else:
            assert proxy.count('EXEC') == 4
            assert direct.pttl(lock_key) > 10_000


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
@pytest.mark.parametrize('client', CLIENTS)
@pytest.mark.parametrize('command', COMMANDS)
@pytest.mark.parametrize('losses', [1, 2, 3])
async def test_watch_fallback_completes_once_lost_replies_stop(request, kind, client, command, losses):
    """Up to three lost replies, the connection closed each time, leave the operation room to complete."""
    async with watch_fallback_behind_proxy(request, kind, client) as (storage, proxy, direct):
        lock_key = storage._lock_key('k')
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        lost = [proxy.lose_reply(is_command(command)) for _ in range(losses)]

        assert await resolve(storage.refresh_lock('k', ttl=60, token='a')) is True

        assert all(fault.replied.is_set() for fault in lost)
        assert proxy.count('WATCH') == losses + 1
        assert proxy.count('EXEC') == (losses + 1 if command == 'EXEC' else 1)
        assert direct.get(lock_key) == b'a'
        assert direct.pttl(lock_key) > 10_000


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
@pytest.mark.parametrize('client', CLIENTS)
@pytest.mark.parametrize('command', COMMANDS)
@pytest.mark.parametrize('losses', [3, 4])
async def test_watch_fallback_counts_lost_replies_apart_from_watched_key_changes(
    request, kind, client, command, losses
):
    """
    Lost replies and watched keys that change (the lock's expiry, not its owner) in turn: only the lost replies count,
    so that three of them let the operation complete, whatever the changes in between, and a fourth makes it give up.
    """
    async with watch_fallback_behind_proxy(request, kind, client) as (storage, proxy, direct):
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        point = 'watch' if command == 'GET' else 'exec'
        actions = {'lose': lambda pipe: proxy.lose_reply(is_command(command))}
        events = interfere_with_watch_attempts(
            storage, [{point: ['lose']}, {'exec': ['touch']}] * losses, actions=actions
        )

        if losses == 3:
            assert await resolve(storage.refresh_lock('k', ttl=60, token='a')) is True
            assert events == ['watch', 'lose', 'watch', 'touch'] * 3 + ['watch']
        else:
            with pytest.raises(redis.ConnectionError, match='outcome is unknown.* 4 times'):
                await resolve(storage.refresh_lock('k', ttl=60, token='a'))
            assert events == ['watch', 'lose', 'watch', 'touch'] * 3 + ['watch', 'lose']
        assert direct.get(storage._lock_key('k')) == b'a'
