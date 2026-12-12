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

# Set IDEMPTX_TEST_REDIS_URL (e.g. redis://localhost:6379/0) to also run every backend test against a real
# Redis server. Each test gets its own key prefix, and its keys are deleted afterwards.
REDIS_URL = os.environ.get('IDEMPTX_TEST_REDIS_URL')
BACKENDS = ['memory', 'redis', 'async-redis']
if REDIS_URL:
    BACKENDS += ['real-redis', 'real-async-redis']


@pytest.fixture(params=BACKENDS)
def backend(request):
    if request.param == 'memory':
        yield InMemoryBackend()
    elif request.param == 'redis':
        redis_client = fakeredis.FakeRedis(decode_responses=True)
        yield RedisBackend(redis_client)
    elif request.param == 'async-redis':
        redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
        yield AsyncRedisBackend(redis_client)
    else:
        prefix = f'idemptx-test:{uuid.uuid4().hex}:'
        if request.param == 'real-redis':
            yield RedisBackend(redis.Redis.from_url(REDIS_URL, decode_responses=True), prefix=prefix)
        else:
            yield AsyncRedisBackend(aioredis.Redis.from_url(REDIS_URL, decode_responses=True), prefix=prefix)
        with redis.Redis.from_url(REDIS_URL) as cleanup_client:
            for key in cleanup_client.scan_iter(match=f'{prefix}*'):
                cleanup_client.delete(key)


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
