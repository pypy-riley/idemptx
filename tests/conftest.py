import os
import uuid

import fakeredis
import pytest
import pytest_asyncio
import redis
import redis.asyncio as aioredis
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from idemptx.backend.memory import InMemoryBackend
from idemptx.backend.redis import AsyncRedisBackend, RedisBackend
from idemptx.decorator import idempotent
from idemptx.exceptions import install_exception_handlers

from tests.redis_compat import aclose_client, close_client

# Set IDEMPTX_TEST_REDIS_URL (e.g. redis://localhost:6379/0) to also run every backend test against a real
# Redis server. Each test gets its own key prefix, and its keys are deleted afterwards. Use a Redis meant for
# testing only, not a shared one: some tests in test_locking.py change the whole server (SCRIPT FLUSH, an ACL user).
REDIS_URL = os.environ.get('IDEMPTX_TEST_REDIS_URL')
# Set IDEMPTX_REQUIRE_REAL_REDIS=1, as CI does, to make the run fail instead of leaving out or skipping the real-Redis
# tests when IDEMPTX_TEST_REDIS_URL is not set or no Redis server answers there.
REQUIRE_REAL_REDIS = os.environ.get('IDEMPTX_REQUIRE_REAL_REDIS', '') not in ('', '0')
BACKENDS = ['memory', 'redis', 'async-redis']
if REDIS_URL:
    BACKENDS += ['real-redis', 'real-async-redis']


def pytest_configure(config):
    if not REQUIRE_REAL_REDIS:
        return
    if not REDIS_URL:
        raise pytest.UsageError('IDEMPTX_REQUIRE_REAL_REDIS is set, but IDEMPTX_TEST_REDIS_URL is not')
    try:
        client = redis.Redis.from_url(REDIS_URL, socket_timeout=5)
        try:
            client.ping()
        finally:
            close_client(client)
    except (redis.RedisError, ValueError) as exc:
        raise pytest.UsageError(
            f'IDEMPTX_REQUIRE_REAL_REDIS is set, but no Redis server answers at IDEMPTX_TEST_REDIS_URL: {exc}'
        ) from exc


@pytest_asyncio.fixture(params=BACKENDS)
async def backend(request):
    if request.param == 'memory':
        yield InMemoryBackend()
        return

    prefix = f'idemptx-test:{uuid.uuid4().hex}:'
    if request.param == 'redis':
        client = fakeredis.FakeRedis(decode_responses=True)
        storage = RedisBackend(client)
    elif request.param == 'async-redis':
        client = fakeredis.aioredis.FakeRedis(decode_responses=True)
        storage = AsyncRedisBackend(client)
    elif request.param == 'real-redis':
        client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
        storage = RedisBackend(client, prefix=prefix)
    else:
        client = aioredis.Redis.from_url(REDIS_URL, decode_responses=True)
        storage = AsyncRedisBackend(client, prefix=prefix)
    try:
        yield storage
    finally:
        if isinstance(storage, AsyncRedisBackend):
            await aclose_client(client)
        else:
            close_client(client)
        if request.param.startswith('real-'):
            cleanup_client = redis.Redis.from_url(REDIS_URL)
            try:
                for key in cleanup_client.scan_iter(match=f'{prefix}*'):
                    cleanup_client.delete(key)
            finally:
                close_client(cleanup_client)


@pytest.fixture
def app(backend):
    app = FastAPI()
    install_exception_handlers(app)

    @app.post('/echo')
    @idempotent(storage_backend=backend)
    async def echo(request: Request):
        data = await request.json()
        return JSONResponse(content={'echo': data})

    return app


@pytest.fixture
def sync_client(app, backend):
    if isinstance(backend, AsyncRedisBackend):
        return None
    return TestClient(app)


@pytest_asyncio.fixture
async def async_client(app, backend):
    if not isinstance(backend, AsyncRedisBackend):
        yield None
        return
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url='http://test') as client:
        yield client
