"""Helpers that keep the tests working on every redis-py version idemptx supports (see pyproject.toml)."""

import redis
import redis.asyncio


def close_client(client) -> None:
    """Close a sync Redis client, real or fakeredis, and its connections."""
    client.close()
    # Before redis-py 5, close() kept the client's pool, and its sockets, open.
    client.connection_pool.disconnect()


async def aclose_client(client) -> None:
    """Close a redis.asyncio client, real or fakeredis, and its connections."""
    # aclose() only exists since redis-py 5.0.1, which deprecated the awaitable close() it replaces.
    close = getattr(client, 'aclose', None)
    if close is None:
        close = client.close
    await close()
    # Before redis-py 5.0.1, close() kept the pool of a client made with from_url(), and its sockets, open.
    await client.connection_pool.disconnect()


def run_no_scripts(client, unknown=('EVALSHA', 'SCRIPT'), error=None) -> None:
    """
    Makes a client, sync or asyncio, get the answer of a server that does not know the commands `unknown`, or `error`
    if given, when it sends one of them. Any other command runs as usual.
    """
    execute_command = client.execute_command

    async def refused(answer):
        raise answer

    def without_scripts(*args, **options):
        name = args[0].split()[0]
        if name not in unknown:
            return execute_command(*args, **options)
        answer = error or redis.ResponseError(f"unknown command '{name}', with args beginning with: ")
        if isinstance(client, redis.asyncio.Redis):
            return refused(answer)
        raise answer

    client.execute_command = without_scripts
