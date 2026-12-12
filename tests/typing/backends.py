"""The storage backends, and custom backends written against the interface."""

# pyright: strict, reportUnnecessaryTypeIgnoreComment=true

from typing import Any

import redis
import redis.asyncio as aioredis
from fastapi import FastAPI, Request
from idemptx import idempotent
from idemptx.backend import AsyncRedisBackend, InMemoryBackend, RedisBackend
from idemptx.backend.base import AsyncStorageBackend, StorageBackend
from typing_extensions import assert_type


class DictBackend(StorageBackend):
    """A custom sync backend (not thread-safe: enough for type checking)."""

    def __init__(self) -> None:
        self.records: dict[str, dict[str, Any]] = {}
        self.locks: dict[str, str] = {}

    def get(self, key: str) -> dict[str, Any] | None:
        return self.records.get(key)

    def set(self, key: str, value: dict[str, Any], ttl: float) -> None:
        self.records[key] = value

    def acquire_lock(self, key: str, ttl: float, token: str) -> bool:
        return self.locks.setdefault(key, token) == token

    def release_lock(self, key: str, token: str) -> bool:
        if self.locks.get(key) != token:
            return False
        del self.locks[key]
        return True

    def refresh_lock(self, key: str, ttl: float, token: str) -> bool:
        return self.locks.get(key) == token

    def commit_result(self, key: str, value: dict[str, Any], ttl: float, token: str) -> bool:
        if self.locks.get(key, token) != token or (key not in self.locks and key in self.records):
            return False
        self.locks.pop(key, None)
        self.records[key] = value
        return True


class AsyncDictBackend(AsyncStorageBackend):
    """A custom async backend."""

    def __init__(self) -> None:
        self.inner = DictBackend()

    async def get(self, key: str) -> dict[str, Any] | None:
        return self.inner.get(key)

    async def set(self, key: str, value: dict[str, Any], ttl: float) -> None:
        self.inner.set(key, value, ttl)

    async def acquire_lock(self, key: str, ttl: float, token: str) -> bool:
        return self.inner.acquire_lock(key, ttl, token)

    async def release_lock(self, key: str, token: str) -> bool:
        return self.inner.release_lock(key, token)

    async def refresh_lock(self, key: str, ttl: float, token: str) -> bool:
        return self.inner.refresh_lock(key, ttl, token)

    async def commit_result(self, key: str, value: dict[str, Any], ttl: float, token: str) -> bool:
        return self.inner.commit_result(key, value, ttl, token)


app = FastAPI()


@app.post('/custom')
@idempotent(storage_backend=AsyncDictBackend())
async def create_custom(request: Request) -> dict[str, bool]:
    return {'ok': True}


@app.post('/memory')
@idempotent(storage_backend=InMemoryBackend(sweep_interval=30.0))
async def create_memory(request: Request) -> dict[str, bool]:
    return {'ok': True}


def redis_backends() -> None:
    sync_backend = RedisBackend(redis.Redis(host='localhost', port=6379, db=0), prefix='app:')
    async_backend = AsyncRedisBackend(aioredis.Redis(host='localhost', port=6379, db=0))
    idempotent(storage_backend=sync_backend)
    idempotent(storage_backend=async_backend)


def read_sync(backend: StorageBackend, redis_backend: RedisBackend, memory: InMemoryBackend) -> None:
    assert_type(backend.get('key'), dict[str, Any] | None)
    assert_type(redis_backend.get('key'), dict[str, Any] | None)
    assert_type(memory.get('key'), dict[str, Any] | None)
    record = backend.get('key')
    if record is not None:
        status_code: int = record['status_code']
        _ = status_code
        record[0]  # type: ignore[index]
    assert_type(backend.acquire_lock('job', ttl=60, token='t'), bool)
    assert_type(backend.refresh_lock('job', ttl=60.0, token='t'), bool)
    assert_type(backend.release_lock('job', token='t'), bool)
    assert_type(backend.commit_result('job', {'status_code': 200}, ttl=60, token='t'), bool)


async def read_async(backend: AsyncStorageBackend, redis_backend: AsyncRedisBackend) -> None:
    assert_type(await backend.get('key'), dict[str, Any] | None)
    assert_type(await redis_backend.get('key'), dict[str, Any] | None)
    assert_type(await backend.acquire_lock('job', ttl=60, token='t'), bool)
    assert_type(await backend.commit_result('job', {'status_code': 200}, ttl=60, token='t'), bool)


def calls_without_a_token(memory: InMemoryBackend) -> None:
    # 0.2.x calls: locks have owners since 0.3.0.
    memory.acquire_lock('key', 30)  # type: ignore[call-arg]
    memory.release_lock('key')  # type: ignore[call-arg]
