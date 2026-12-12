"""Helpers that keep the tests working on every redis-py version idemptx supports (see pyproject.toml)."""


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
