"""
Lock ownership, concurrency and storage-failure tests.

Concurrent scenarios are scheduled explicitly with asyncio.Event gates and backend hooks
(or a fake clock), so outcomes never depend on how long a sleep happens to take.
"""

import asyncio
import contextlib
import contextvars
import gc
import inspect
import json
import logging
import math
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import uuid
import weakref
from collections import Counter, defaultdict
from collections.abc import Callable
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import anyio
import anyio.from_thread
import anyio.to_thread
import fakeredis
import pytest
import pytest_asyncio
import redis
import redis.asyncio as aioredis
import redis.asyncio.retry
import redis.backoff
import redis.retry
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from httpx import ASGITransport, AsyncClient
from idemptx import decorator as decorator_module
from idemptx.backend import redis as redis_backend
from idemptx.backend.base import AsyncStorageBackend
from idemptx.backend.memory import InMemoryBackend
from idemptx.backend.redis import AsyncRedisBackend, RedisBackend
from idemptx.decorator import idempotent
from idemptx.exceptions import ConflictRequestException, MissingKeyException, RequestInProgressException
from idemptx.responses import dump_response, load_response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware

from tests.redis_compat import aclose_client, close_client

try:
    from redis.event import AfterConnectionReleasedEvent, AsyncAfterConnectionReleasedEvent, EventDispatcher
except ImportError:  # redis-py before 5.3 has no events
    AfterConnectionReleasedEvent = AsyncAfterConnectionReleasedEvent = EventDispatcher = None

# Upper bound for any single wait in a test. Only reached when a test is broken; never part of normal timing.
STEP_TIMEOUT = 5


# --------------------------------------------------------------------------- helpers


async def resolve(result):
    if inspect.isawaitable(result):
        return await result
    return result


async def wait_for(event: asyncio.Event) -> None:
    await asyncio.wait_for(event.wait(), STEP_TIMEOUT)


async def wait_until(condition) -> None:
    """Waits until `condition()` holds (a state change, not a duration), failing after STEP_TIMEOUT."""
    deadline = time.monotonic() + STEP_TIMEOUT
    while not condition():
        assert time.monotonic() < deadline, 'condition not reached'
        await asyncio.sleep(0.001)


class FakeClock:
    def __init__(self, start: float = 1000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class ClockedMemoryBackend(InMemoryBackend):
    """InMemoryBackend whose notion of time is a FakeClock."""

    def __init__(self, clock: FakeClock, **kwargs):
        self.clock = clock
        super().__init__(**kwargs)

    def _now(self) -> float:
        return self.clock()


class HookedBackend(AsyncStorageBackend):
    """
    Async wrapper around any backend that lets a test pause, observe or fail individual calls.

    `before[name]` runs before delegating and may raise to fail the call; `after[name]` runs with the
    result. Both receive a namespace with the method name, its 1-based call index, args, kwargs and result.
    """

    def __init__(self, inner):
        self.inner = inner
        self.before = {}
        self.after = {}
        self.counts = Counter()

    async def _call(self, name, *args, **kwargs):
        self.counts[name] += 1
        info = SimpleNamespace(name=name, index=self.counts[name], args=args, kwargs=kwargs, result=None)
        if name in self.before:
            await self.before[name](info)
        info.result = await resolve(getattr(self.inner, name)(*args, **kwargs))
        if name in self.after:
            await self.after[name](info)
        return info.result

    async def get(self, key):
        return await self._call('get', key)

    async def set(self, key, value, ttl):
        return await self._call('set', key, value, ttl=ttl)

    async def acquire_lock(self, key, ttl, token):
        return await self._call('acquire_lock', key, ttl=ttl, token=token)

    async def release_lock(self, key, token):
        return await self._call('release_lock', key, token=token)

    async def refresh_lock(self, key, ttl, token):
        return await self._call('refresh_lock', key, ttl=ttl, token=token)

    async def commit_result(self, key, value, ttl, token):
        return await self._call('commit_result', key, value, ttl=ttl, token=token)


class Handler:
    """Endpoint body that counts executions and can block or fail a given (1-based) call."""

    def __init__(self):
        self.calls = 0
        self.started = defaultdict(asyncio.Event)
        self.gates = {}
        self.errors = {}
        self.responses = {}  # call number -> response to return instead of the default JSONResponse

    def block(self, call_number: int) -> asyncio.Event:
        self.gates[call_number] = asyncio.Event()
        return self.gates[call_number]

    async def __call__(self, request: Request):
        self.calls += 1
        number = self.calls
        self.started[number].set()
        if number in self.gates:
            await wait_for(self.gates[number])
        if number in self.errors:
            raise self.errors[number]
        return self.responses.get(number) or JSONResponse({'call': number})


def install_test_handlers(app: FastAPI) -> None:
    @app.exception_handler(MissingKeyException)
    async def missing_key(request: Request, exc: MissingKeyException):
        return JSONResponse(status_code=400, content={'error': 'missing_key'})

    @app.exception_handler(ConflictRequestException)
    async def conflict(request: Request, exc: ConflictRequestException):
        return JSONResponse(status_code=409, content={'error': 'conflict'})

    @app.exception_handler(RequestInProgressException)
    async def in_progress(request: Request, exc: RequestInProgressException):
        return JSONResponse(status_code=409, content={'error': 'in_progress'})


def build_app(storage_backend, handler, *, paths=('/pay',), methods=('POST',), **options):
    app = FastAPI()
    install_test_handlers(app)

    @idempotent(storage_backend=storage_backend, **options)
    async def endpoint(request: Request):
        return await handler(request)

    for path in paths:
        app.add_api_route(path, endpoint, methods=list(methods))
    return app


def client_for(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url='http://test')


async def send(client: AsyncClient, key: str, *, path: str = '/pay', method: str = 'POST'):
    return await client.request(method, path, json={'amount': 1}, headers={'Idempotency-Key': key})


def status(response) -> str | None:
    return response.headers.get('X-Idempotency-Status')


def is_in_progress(response) -> bool:
    return response.status_code == 409 and response.json() == {'error': 'in_progress'}


def logged(caplog, text: str, *, with_traceback: bool = False) -> bool:
    return any(text in r.getMessage() and (r.exc_info is not None or not with_traceback) for r in caplog.records)


# --------------------------------------------------------------------------- backends


def _free_port() -> int:
    try:
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            return sock.getsockname()[1]
    except OSError as exc:  # e.g. EPERM in a sandbox that forbids binding sockets
        pytest.skip(f'cannot bind a local port for redis-server: {exc}')


@pytest.fixture(scope='module')
def redis_server_url():
    """
    A real Redis for the Lua scripts of the lock and of @coalesce, which fakeredis cannot run without the optional
    `lupa` package.

    Uses IDEMPTX_TEST_REDIS_URL if set, else starts a throwaway redis-server; skips when neither is available.
    """
    url = os.environ.get('IDEMPTX_TEST_REDIS_URL')
    if url:
        yield url
        return

    binary = shutil.which('redis-server')
    if binary is None:
        pytest.skip('redis-server not installed: Lua scripts are only exercised against a real Redis')

    port = _free_port()
    process = subprocess.Popen(
        [binary, '--port', str(port), '--bind', '127.0.0.1', '--save', '', '--appendonly', 'no'],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    client = redis.Redis(host='127.0.0.1', port=port)
    deadline = time.monotonic() + STEP_TIMEOUT
    try:
        while True:
            try:
                client.ping()
                break
            except redis.ConnectionError:
                if process.poll() is not None or time.monotonic() > deadline:
                    pytest.skip('could not start redis-server')
                time.sleep(0.05)
        yield f'redis://127.0.0.1:{port}/0'
    finally:
        close_client(client)
        process.terminate()
        process.wait(STEP_TIMEOUT)


@contextlib.asynccontextmanager
async def backend_of_kind(request, kind: str, *, url: str | None = None, prefix: str | None = None, **client_options):
    """
    A fresh backend: 'memory', 'fakeredis', 'fakeredis-async', 'real-redis' or 'real-redis-async'.

    `client_options` are passed to the Redis client, e.g. decode_responses=True for replies as str instead of bytes.
    The real-Redis kinds connect to `url` if given, else to the redis_server_url fixture's server, and use `prefix`
    if given, else a new one; their keys are deleted afterwards.
    """
    if kind == 'memory':
        yield InMemoryBackend()
    elif kind == 'fakeredis':
        yield RedisBackend(fakeredis.FakeRedis(**client_options))
    elif kind == 'fakeredis-async':
        yield AsyncRedisBackend(fakeredis.aioredis.FakeRedis(**client_options))
    else:
        server_url = request.getfixturevalue('redis_server_url')
        prefix = prefix or f'idemptx-test:{uuid.uuid4().hex}:'
        try:
            if kind == 'real-redis':
                client = redis.Redis.from_url(url or server_url, **client_options)
                try:
                    yield RedisBackend(client, prefix=prefix)
                finally:
                    close_client(client)
            else:
                client = aioredis.Redis.from_url(url or server_url, **client_options)
                try:
                    yield AsyncRedisBackend(client, prefix=prefix)
                finally:
                    await aclose_client(client)
        finally:
            # Delete this test's keys, like conftest.py does. That keeps the keys of other tests out of the way,
            # but does not make a shared server safe to use: some tests change the whole server (SCRIPT FLUSH,
            # ACL users), so IDEMPTX_TEST_REDIS_URL must point at a Redis meant for testing only.
            cleanup_client = redis.Redis.from_url(server_url)
            try:
                for key in cleanup_client.scan_iter(match=f'{prefix}*'):
                    cleanup_client.delete(key)
            finally:
                close_client(cleanup_client)


# The protocols the backend contract tests speak to a real Redis, as far as the installed redis-py supports them:
# redis-py 4 only speaks RESP2; redis-py 5 adds `protocol` (RESP2 stays the default until redis-py 8 switches to
# RESP3), and redis-py 8 adds the unified reply shapes of `legacy_responses=False`.
_CLIENT_PARAMETERS = inspect.signature(redis.Redis.__init__).parameters
if 'protocol' in _CLIENT_PARAMETERS:
    REAL_REDIS_PROTOCOLS = {'resp2': {'protocol': 2}, 'resp3': {'protocol': 3}}
    if 'legacy_responses' in _CLIENT_PARAMETERS:
        REAL_REDIS_PROTOCOLS['resp3-unified'] = {'protocol': 3, 'legacy_responses': False}
else:
    REAL_REDIS_PROTOCOLS = {'resp2': {}}


def redis_backend_params() -> list:
    """Every Redis backend, with replies as bytes and as str and, on a real server, over every protocol."""
    params = []
    for kind in ('fakeredis', 'fakeredis-async', 'real-redis', 'real-redis-async'):
        protocols = REAL_REDIS_PROTOCOLS if kind.startswith('real-') else {'': {}}
        for protocol, options in protocols.items():
            for decode_responses in (False, True):
                test_id = '-'.join(filter(None, [kind, protocol, 'str' if decode_responses else '']))
                params.append(pytest.param((kind, {**options, 'decode_responses': decode_responses}), id=test_id))
    return params


@pytest_asyncio.fixture(params=[pytest.param(('memory', {}), id='memory'), *redis_backend_params()])
async def lock_backend(request):
    """Every backend implementation; the 'real-redis' variants run the Lua scripts on a real server."""
    kind, client_options = request.param
    async with backend_of_kind(request, kind, **client_options) as storage:
        yield storage


@pytest_asyncio.fixture(params=redis_backend_params())
async def redis_lock_backend(request):
    """Every Redis backend, with the client settings of redis_backend_params()."""
    kind, client_options = request.param
    async with backend_of_kind(request, kind, **client_options) as storage:
        yield storage


async def force_expire_lock(storage, key: str) -> None:
    """Make the lock on `key` disappear exactly as if its TTL had run out."""
    if isinstance(storage, InMemoryBackend):
        del storage._locks[key]
    else:
        await resolve(storage.redis.delete(storage._lock_key(key)))


async def lock_seconds_left(storage, key: str) -> float:
    """How long the lock on `key` has left before it expires, as the backend sees it."""
    if isinstance(storage, InMemoryBackend):
        return storage._locks[key][0] - storage._now()
    return await resolve(storage.redis.pttl(storage._lock_key(key))) / 1000


def lose_set_nx_reply_and_retry(storage) -> list:
    """
    Makes the backend's Redis client act like redis-py with retries enabled (retry_on_timeout=True, retry=..., or
    the defaults of redis-py 6+) when the reply to a SET NX is lost: the command has run on the server, but the
    client never sees the reply, so it sends the command again and returns the reply to that retry.

    Returns the list of keys this happened for.
    """
    send = storage.redis.set
    retried = []

    if isinstance(storage, AsyncRedisBackend):

        async def set_with_lost_reply(name, *args, **kwargs):
            if kwargs.get('nx'):
                await send(name, *args, **kwargs)  # runs on the server; its reply never arrives
                retried.append(name)
            return await send(name, *args, **kwargs)

    else:

        def set_with_lost_reply(name, *args, **kwargs):
            if kwargs.get('nx'):
                send(name, *args, **kwargs)  # runs on the server; its reply never arrives
                retried.append(name)
            return send(name, *args, **kwargs)

    storage.redis.set = set_with_lost_reply
    return retried


# --------------------------------------------------------------------------- 1. re-check cache under the lock


@pytest.mark.asyncio
async def test_lock_winner_rechecks_cache_before_running_handler(backend):
    hooked = HookedBackend(backend)
    b_missed = asyncio.Event()
    resume_b = asyncio.Event()

    async def pause_first_lookup(info):
        if info.index == 1:  # request B's first cache lookup: a miss
            b_missed.set()
            await wait_for(resume_b)

    hooked.after['get'] = pause_first_lookup
    handler = Handler()

    async with client_for(build_app(hooked, handler)) as client:
        task_b = asyncio.create_task(send(client, 'toctou'))
        await wait_for(b_missed)
        resp_a = await send(client, 'toctou')  # A runs, caches and releases the lock while B is paused
        resume_b.set()  # B now wins the lock A released
        resp_b = await task_b

    assert status(resp_a) == 'new'
    assert status(resp_b) == 'hit'
    assert resp_b.json() == resp_a.json() == {'call': 1}
    assert handler.calls == 1


@pytest.mark.asyncio
async def test_concurrent_requests_with_same_key_run_handler_once(backend):
    waiters = 4
    hooked = HookedBackend(backend)
    refused_tokens = set()
    all_waiting = asyncio.Event()

    async def track_refusals(info):
        if info.result is False:
            refused_tokens.add(info.kwargs['token'])
            if len(refused_tokens) >= waiters:
                all_waiting.set()

    hooked.after['acquire_lock'] = track_refusals
    handler = Handler()
    gate = handler.block(1)

    async with client_for(build_app(hooked, handler, wait_timeout=STEP_TIMEOUT)) as client:
        first = asyncio.create_task(send(client, 'burst'))
        await wait_for(handler.started[1])
        others = [asyncio.create_task(send(client, 'burst')) for _ in range(waiters)]
        await wait_for(all_waiting)
        gate.set()
        responses = await asyncio.gather(first, *others)

    assert handler.calls == 1
    assert [status(r) for r in responses] == ['new'] + ['hit'] * waiters
    assert all(r.json() == {'call': 1} for r in responses)


@pytest.mark.asyncio
async def test_recheck_reply_crossing_lease_expiry_replays_newer_result():
    clock = FakeClock()
    hooked = HookedBackend(ClockedMemoryBackend(clock))
    a_rechecking = asyncio.Event()
    resume_a = asyncio.Event()

    async def pause_recheck(info):
        if info.index == 2:  # A's re-check after acquiring the lock has read a miss
            a_rechecking.set()
            await wait_for(resume_a)

    hooked.after['get'] = pause_recheck
    handler = Handler()

    async with client_for(build_app(hooked, handler, lock_ttl=30)) as client:
        task_a = asyncio.create_task(send(client, 'slow-recheck'))
        await wait_for(a_rechecking)
        clock.advance(31)  # A's lease runs out while its re-check reply is in flight
        resp_b = await send(client, 'slow-recheck')
        resume_a.set()
        resp_a = await task_a
        replay = await send(client, 'slow-recheck')

    assert status(resp_b) == 'new'
    assert status(resp_a) == 'hit'
    assert resp_a.json() == resp_b.json() == replay.json() == {'call': 1}
    assert handler.calls == 1


@pytest.mark.asyncio
async def test_acquire_reply_crossing_lease_expiry_does_not_start_handler():
    clock = FakeClock()
    hooked = HookedBackend(ClockedMemoryBackend(clock))
    a_acquired = asyncio.Event()
    resume_a = asyncio.Event()

    async def pause_first_grant(info):
        if info.result is True and not a_acquired.is_set():
            a_acquired.set()
            await wait_for(resume_a)

    hooked.after['acquire_lock'] = pause_first_grant
    handler = Handler()
    gate_b = handler.block(1)

    async with client_for(build_app(hooked, handler, lock_ttl=30)) as client:
        task_a = asyncio.create_task(send(client, 'slow-grant'))
        await wait_for(a_acquired)
        clock.advance(31)  # the lock A was granted expires before A hears about it
        task_b = asyncio.create_task(send(client, 'slow-grant'))
        await wait_for(handler.started[1])  # B took the expired lock and is running
        resume_a.set()
        resp_a = await task_a
        gate_b.set()
        resp_b = await task_b

    assert is_in_progress(resp_a)
    assert status(resp_b) == 'new'
    assert handler.calls == 1


@pytest.mark.asyncio
async def test_heartbeat_starts_as_soon_as_lock_is_acquired():
    hooked = HookedBackend(InMemoryBackend())
    rechecking = asyncio.Event()
    resume = asyncio.Event()
    refreshed_while_rechecking = asyncio.Event()

    async def pause_recheck(info):
        if info.index == 2:
            rechecking.set()
            await wait_for(resume)

    async def note_refresh(info):
        if rechecking.is_set() and not resume.is_set():
            refreshed_while_rechecking.set()

    hooked.after['get'] = pause_recheck
    hooked.after['refresh_lock'] = note_refresh
    handler = Handler()

    async with client_for(build_app(hooked, handler, lock_ttl=0.3)) as client:
        task = asyncio.create_task(send(client, 'beat-early'))
        await wait_for(rechecking)
        await wait_for(refreshed_while_rechecking)
        resume.set()
        resp = await task

    assert status(resp) == 'new'
    assert handler.calls == 1


@pytest.mark.asyncio
async def test_lease_is_invalid_when_refresh_reply_arrives_after_it_would_have_expired():
    clock = FakeClock()
    hooked = HookedBackend(InMemoryBackend())
    lease = decorator_module._Lease(hooked, 'k', 10, clock=clock)
    assert hooked.inner.acquire_lock('k', ttl=10, token=lease.token)
    lease.renewed(clock())
    assert lease.valid

    async def slow_reply(info):
        clock.advance(9.5)  # the backend extended the lock, but its reply took 9.5s of our 10s lease

    hooked.after['refresh_lock'] = slow_reply

    assert await lease.confirm() is False
    assert lease.lost is False  # the backend still had our lock; it is just not safe to start work on it
    assert lease.valid is False


@pytest.mark.asyncio
async def test_request_gives_up_when_every_claimed_lease_is_lost_before_starting():
    class LeaseLosingBackend(InMemoryBackend):
        def refresh_lock(self, key, ttl, token):
            return False  # the lock always vanishes between acquiring it and confirming it

    hooked = HookedBackend(LeaseLosingBackend())
    handler = Handler()

    # A wait_timeout that does not run out during the test, so every claim is allowed and only the cap stops it.
    async with client_for(build_app(hooked, handler, wait_timeout=STEP_TIMEOUT)) as client:
        resp = await send(client, 'flapping')

    assert is_in_progress(resp)
    assert handler.calls == 0
    assert hooked.counts['acquire_lock'] == decorator_module._MAX_CLAIM_ATTEMPTS


@pytest.mark.asyncio
@pytest.mark.parametrize(('wait_timeout', 'claims_again'), [(0.1, False), (60, True)])
async def test_key_is_claimed_again_only_before_the_wait_deadline(monkeypatch, wait_timeout, claims_again):
    clock = FakeClock(start=0.0)
    run_decorator_on_clock(monkeypatch, clock)
    hooked = HookedBackend(ClockedMemoryBackend(clock))
    claim_times = []

    async def note_claim(info):
        claim_times.append(clock())

    async def slow_first_confirm(info):
        if info.index == 1:
            clock.advance(31)  # the check before the handler runs after the lock expired: the lease is lost

    hooked.before['acquire_lock'] = note_claim
    hooked.before['refresh_lock'] = slow_first_confirm
    handler = Handler()

    async with client_for(build_app(hooked, handler, wait_timeout=wait_timeout, lock_ttl=30)) as client:
        resp = await send(client, 'reclaim')

    if claims_again:  # t=31 is still within wait_timeout=60
        assert claim_times == [0, 31]
        assert status(resp) == 'new'
        assert handler.calls == 1
    else:  # wait_timeout=0.1 ended long before t=31: the request no longer takes the lock
        assert claim_times == [0]
        assert is_in_progress(resp)
        assert handler.calls == 0


# --------------------------------------------------------------------------- 2. lock ownership, lock_ttl, heartbeat


@pytest.mark.asyncio
async def test_acquire_lock_returns_bool(lock_backend):
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='a')) is True
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='b')) is False


@pytest.mark.asyncio
async def test_acquire_lock_again_with_the_owner_token_succeeds_without_extending_it(lock_backend):
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='a')) is True

    assert await resolve(lock_backend.acquire_lock('k', ttl=1000, token='a')) is True  # already ours
    assert await resolve(lock_backend.acquire_lock('k', ttl=1000, token='b')) is False
    assert 0 < await lock_seconds_left(lock_backend, 'k') <= 10  # neither call changed its expiry

    assert await resolve(lock_backend.release_lock('k', token='a')) is True
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='b')) is True


@pytest.mark.asyncio
async def test_acquire_retried_after_a_lost_reply_finds_its_own_lock(redis_lock_backend):
    retried = lose_set_nx_reply_and_retry(redis_lock_backend)

    assert await resolve(redis_lock_backend.acquire_lock('k', ttl=10, token='a')) is True
    assert await resolve(redis_lock_backend.acquire_lock('k', ttl=10, token='b')) is False  # retried too: still 'a's
    assert len(retried) == 2

    assert await resolve(redis_lock_backend.release_lock('k', token='a')) is True


@pytest.mark.asyncio
async def test_lease_of_a_retried_acquire_counts_from_when_it_was_first_sent():
    clock = FakeClock(start=0.0)
    inner = ClockedMemoryBackend(clock)
    hooked = HookedBackend(inner)

    async def first_attempt_runs_but_its_reply_is_lost(info):
        assert inner.acquire_lock(*info.args, **info.kwargs)  # took the lock at t=0
        clock.advance(20)  # the client gives up waiting for the reply and retries the command

    hooked.before['acquire_lock'] = first_attempt_runs_but_its_reply_is_lost
    lease = decorator_module._Lease(hooked, 'k', 30, clock=clock)

    result = await decorator_module._replay_or_acquire_lock(
        hooked, 'k', lease.token, 30, None, validate=False, timeout=0, clock=clock, on_acquired=lease.renewed
    )

    assert result is None  # the retry found the lock its first attempt took
    assert lease.valid
    clock.advance(7)  # t=27: lock_ttl after the first attempt was sent, minus the safety margin
    assert not lease.valid  # not trusted for a whole lock_ttl from the reply at t=20


@pytest.mark.asyncio
async def test_request_whose_lock_reply_was_lost_and_retried_runs_once(redis_lock_backend):
    lose_set_nx_reply_and_retry(redis_lock_backend)
    handler = Handler()

    async with client_for(build_app(redis_lock_backend, handler)) as client:
        first = await send(client, 'lost-reply')
        retry = await send(client, 'lost-reply')

    assert status(first) == 'new'  # not RequestInProgressException for a lock that is its own
    assert status(retry) == 'hit'
    assert retry.json() == first.json() == {'call': 1}
    assert handler.calls == 1


@pytest.mark.asyncio
async def test_only_lock_owner_can_release(lock_backend):
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='a')) is True

    assert await resolve(lock_backend.release_lock('k', token='b')) is False
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='c')) is False  # still held by 'a'

    assert await resolve(lock_backend.release_lock('k', token='a')) is True
    assert await resolve(lock_backend.release_lock('k', token='a')) is False
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='c')) is True


@pytest.mark.asyncio
async def test_expired_owner_cannot_release_or_refresh_next_owners_lock(lock_backend):
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='a')) is True
    await force_expire_lock(lock_backend, 'k')
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='b')) is True

    assert await resolve(lock_backend.release_lock('k', token='a')) is False
    assert await resolve(lock_backend.refresh_lock('k', ttl=10, token='a')) is False
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='c')) is False  # 'b' still holds it

    assert await resolve(lock_backend.release_lock('k', token='b')) is True


@pytest.mark.asyncio
async def test_refresh_lock_requires_live_owned_lock(lock_backend):
    assert await resolve(lock_backend.refresh_lock('k', ttl=10, token='a')) is False
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='a')) is True
    assert await resolve(lock_backend.refresh_lock('k', ttl=10, token='a')) is True
    assert await resolve(lock_backend.refresh_lock('k', ttl=10, token='b')) is False


@pytest.mark.asyncio
async def test_expired_holder_cannot_release_lock_of_next_holder():
    clock = FakeClock()
    handler = Handler()
    gate_a = handler.block(1)
    handler.errors[1] = HTTPException(status_code=503)  # A fails, so nothing is cached for C to replay
    gate_b = handler.block(2)

    async with client_for(build_app(ClockedMemoryBackend(clock), handler, lock_ttl=10)) as client:
        task_a = asyncio.create_task(send(client, 'stale'))
        await wait_for(handler.started[1])
        clock.advance(11)  # A's lock expires while A is still running (heartbeat is ~3.3s of real time away)

        task_b = asyncio.create_task(send(client, 'stale'))
        await wait_for(handler.started[2])
        gate_a.set()
        resp_a = await task_a  # A releases with its own token: B's lock must survive

        resp_c = await send(client, 'stale')
        gate_b.set()
        resp_b = await task_b

    assert resp_a.status_code == 503
    assert is_in_progress(resp_c)
    assert status(resp_b) == 'new'
    assert handler.calls == 2


@pytest.mark.asyncio
async def test_heartbeat_keeps_lock_while_handler_outlives_lock_ttl():
    lock_ttl = 0.3  # heartbeat every 100ms of real time
    clock = FakeClock()
    hooked = HookedBackend(ClockedMemoryBackend(clock))
    refresh_results = []
    refreshed = asyncio.Event()

    async def age_lock(info):
        # Each refresh lands when 90% of lock_ttl has passed in backend time, so after three refreshes
        # the original lock would long be expired without the heartbeat.
        clock.advance(lock_ttl * 0.9)

    async def record_refresh(info):
        refresh_results.append(info.result)
        if info.index == 3:
            refreshed.set()

    hooked.before['refresh_lock'] = age_lock
    hooked.after['refresh_lock'] = record_refresh
    handler = Handler()
    gate = handler.block(1)

    async with client_for(build_app(hooked, handler, lock_ttl=lock_ttl)) as client:
        task_a = asyncio.create_task(send(client, 'slow'))
        await wait_for(refreshed)
        resp_b = await send(client, 'slow')
        gate.set()
        resp_a = await task_a

    assert all(refresh_results)
    assert is_in_progress(resp_b)
    assert status(resp_a) == 'new'
    assert handler.calls == 1


@pytest.mark.asyncio
async def test_heartbeat_reports_lost_lock_and_release_leaves_new_owner_alone(caplog):
    caplog.set_level(logging.WARNING, logger='idemptx')
    storage = InMemoryBackend()
    hooked = HookedBackend(storage)
    lost = asyncio.Event()

    handler = Handler()
    gate = handler.block(1)

    async def hand_lock_to_someone_else(info):
        if handler.started[1].is_set():  # a heartbeat beat, not the check before the handler starts
            storage._locks[info.args[0]] = (time.monotonic() + 60, 'someone-else')

    async def note_result(info):
        if info.result is False:
            lost.set()

    hooked.before['refresh_lock'] = hand_lock_to_someone_else
    hooked.after['refresh_lock'] = note_result

    async with client_for(build_app(hooked, handler, lock_ttl=0.3)) as client:
        task = asyncio.create_task(send(client, 'lost'))
        await wait_for(lost)
        gate.set()
        resp = await task

    assert status(resp) == 'new'
    assert hooked.counts['refresh_lock'] == 2  # the pre-handler check, then one beat: it stops once the lock is lost
    assert logged(caplog, 'Lost idempotency lock')
    assert logged(caplog, 'was lost while the handler ran')
    assert logged(caplog, 'Could not confirm that the response')
    assert storage._store == {}  # the request that now owns the key decides what gets stored
    assert [entry[1] for entry in storage._locks.values()] == ['someone-else']


@pytest.mark.asyncio
async def test_heartbeat_survives_refresh_errors(caplog):
    caplog.set_level(logging.WARNING, logger='idemptx')
    hooked = HookedBackend(InMemoryBackend())
    refreshed = asyncio.Event()
    handler = Handler()
    gate = handler.block(1)
    failed = []

    async def fail_first_beat(info):
        if handler.started[1].is_set() and not failed:
            failed.append(info.index)
            raise ConnectionError('redis blip')

    results_after_error = []

    async def note_result(info):
        if failed:
            results_after_error.append(info.result)
            if len(results_after_error) == 2:
                refreshed.set()

    hooked.before['refresh_lock'] = fail_first_beat
    hooked.after['refresh_lock'] = note_result

    async with client_for(build_app(hooked, handler, lock_ttl=0.3)) as client:
        task = asyncio.create_task(send(client, 'blip'))
        await wait_for(refreshed)
        contender = await send(client, 'blip')  # the lock is still exclusively ours after the failed beat
        gate.set()
        resp = await task

    assert results_after_error[:2] == [True, True]
    assert is_in_progress(contender)
    assert status(resp) == 'new'
    assert handler.calls == 1
    assert logged(caplog, 'Failed to refresh idempotency lock', with_traceback=True)


@pytest.mark.asyncio
async def test_commit_result_stores_response_and_releases_owned_lock(lock_backend):
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='a')) is True
    assert await resolve(lock_backend.commit_result('k', {'v': 'a'}, ttl=10, token='a')) is True

    assert await resolve(lock_backend.get('k')) == {'v': 'a'}
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='b')) is True  # the commit released it


@pytest.mark.asyncio
async def test_commit_result_never_overwrites_newer_owner(lock_backend):
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='a')) is True
    await force_expire_lock(lock_backend, 'k')
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='b')) is True

    assert await resolve(lock_backend.commit_result('k', {'v': 'a'}, ttl=10, token='a')) is False
    assert await resolve(lock_backend.get('k')) is None
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='c')) is False  # 'b' still holds it

    assert await resolve(lock_backend.commit_result('k', {'v': 'b'}, ttl=10, token='b')) is True
    assert await resolve(lock_backend.commit_result('k', {'v': 'a'}, ttl=10, token='a')) is False
    assert await resolve(lock_backend.get('k')) == {'v': 'b'}


@pytest.mark.asyncio
async def test_commit_result_after_lapsed_lease_is_stored_if_nobody_claimed_the_key(lock_backend):
    assert await resolve(lock_backend.acquire_lock('k', ttl=10, token='a')) is True
    await force_expire_lock(lock_backend, 'k')

    assert await resolve(lock_backend.commit_result('k', {'v': 'a'}, ttl=10, token='a')) is True
    assert await resolve(lock_backend.get('k')) == {'v': 'a'}


@pytest.mark.asyncio
async def test_stale_holder_cannot_overwrite_newer_result():
    clock = FakeClock()
    storage = ClockedMemoryBackend(clock)
    handler = Handler()
    gate_a = handler.block(1)

    async with client_for(build_app(storage, handler, lock_ttl=30)) as client:
        task_a = asyncio.create_task(send(client, 'stale-commit'))
        await wait_for(handler.started[1])
        clock.advance(31)  # A's lease runs out while its handler is still working
        resp_b = await send(client, 'stale-commit')
        before = await send(client, 'stale-commit')
        gate_a.set()
        resp_a = await task_a
        after = await send(client, 'stale-commit')

    assert resp_a.json() == {'call': 1}
    assert status(resp_a) == 'new'  # A's client still gets A's own response
    assert resp_b.json() == before.json() == after.json() == {'call': 2}
    record = storage.get(decorator_module._storage_key('POST', '/pay', 'stale-commit'))
    assert json.loads(load_response(record).body) == {'call': 2}
    assert handler.calls == 2


@pytest.mark.asyncio
async def test_response_is_stored_when_lease_lapsed_without_contender():
    clock = FakeClock()
    storage = ClockedMemoryBackend(clock)
    handler = Handler()
    gate = handler.block(1)

    async with client_for(build_app(storage, handler, lock_ttl=30)) as client:
        task = asyncio.create_task(send(client, 'lapsed'))
        await wait_for(handler.started[1])
        clock.advance(31)  # the lease runs out, but no other request claims the key
        gate.set()
        resp = await task
        replay = await send(client, 'lapsed')

    assert status(resp) == 'new'
    assert status(replay) == 'hit'
    assert replay.json() == {'call': 1}
    assert handler.calls == 1


def retry_after_lost_reply(hooked: HookedBackend, name: str) -> None:
    """
    Every call of backend method `name` runs twice, like a command whose reply was lost and that the client sent
    again: the first attempt takes effect, and the caller gets the result of the retry.
    """

    async def first_attempt(info):
        await resolve(getattr(hooked.inner, name)(*info.args, **info.kwargs))

    hooked.before[name] = first_attempt


@pytest.mark.asyncio
async def test_unconfirmed_commit_is_logged_without_claiming_another_request_owns_the_key(backend, caplog):
    caplog.set_level(logging.WARNING, logger='idemptx')
    hooked = HookedBackend(backend)
    retry_after_lost_reply(hooked, 'commit_result')  # the retry finds the response stored and returns False
    handler = Handler()

    async with client_for(build_app(hooked, handler)) as client:
        first = await send(client, 'commit-retried')
        replay = await send(client, 'commit-retried')

    assert status(first) == 'new'
    assert status(replay) == 'hit'  # it was stored by the first attempt, and nobody else claimed the key
    assert replay.json() == {'call': 1}
    assert handler.calls == 1
    assert logged(caplog, 'Could not confirm that the response')
    assert not logged(caplog, 'another request has claimed')


@pytest.mark.asyncio
async def test_unconfirmed_release_is_logged_without_claiming_another_request_took_the_lock(backend, caplog):
    caplog.set_level(logging.WARNING, logger='idemptx')
    hooked = HookedBackend(backend)
    retry_after_lost_reply(hooked, 'release_lock')  # the retry finds the lock gone and returns False
    handler = Handler()
    handler.errors[1] = HTTPException(status_code=503)

    async with client_for(build_app(hooked, handler)) as client:
        first = await send(client, 'release-retried')
        retry = await send(client, 'release-retried')

    assert first.status_code == 503
    assert status(retry) == 'new'  # the first attempt released the lock
    assert handler.calls == 2
    assert logged(caplog, 'Could not confirm the release')
    assert not logged(caplog, 'taken over')


# --------------------------------------------------------------------------- 3. cache write failure


async def _storage_down(info):
    raise RuntimeError('storage down')


@pytest.mark.asyncio
async def test_cache_write_failure_holds_lock_so_retry_does_not_rerun_handler(backend, caplog):
    caplog.set_level(logging.WARNING, logger='idemptx')
    hooked = HookedBackend(backend)
    hooked.before['commit_result'] = _storage_down
    handler = Handler()

    async with client_for(build_app(hooked, handler)) as client:
        first = await send(client, 'unstored')
        retry = await send(client, 'unstored')

    assert status(first) == 'new'
    assert first.json() == {'call': 1}
    assert is_in_progress(retry)
    assert handler.calls == 1
    assert hooked.counts['release_lock'] == 0
    assert logged(caplog, 'Could not confirm storing the response', with_traceback=True)
    assert logged(caplog, 'attempting to hold the lock until lock_ttl expires', with_traceback=True)


@pytest.mark.asyncio
async def test_cache_write_failure_hold_ends_after_lock_ttl():
    clock = FakeClock()
    hooked = HookedBackend(ClockedMemoryBackend(clock))
    hooked.before['commit_result'] = _storage_down
    handler = Handler()

    async with client_for(build_app(hooked, handler, lock_ttl=10)) as client:
        assert status(await send(client, 'unstored')) == 'new'
        clock.advance(9)
        assert is_in_progress(await send(client, 'unstored'))
        clock.advance(2)
        retry = await send(client, 'unstored')

    assert status(retry) == 'new'
    assert handler.calls == 2


@pytest.mark.asyncio
async def test_cache_write_failure_with_release_lock_policy_is_fail_open(backend, caplog):
    caplog.set_level(logging.WARNING, logger='idemptx')
    hooked = HookedBackend(backend)
    hooked.before['commit_result'] = _storage_down
    handler = Handler()

    async with client_for(build_app(hooked, handler, on_cache_error='release_lock')) as client:
        first = await send(client, 'unstored')
        retry = await send(client, 'unstored')

    assert status(first) == 'new'
    assert status(retry) == 'new'
    assert handler.calls == 2
    assert logged(caplog, 'attempting to release the lock', with_traceback=True)


@pytest.mark.asyncio
async def test_cache_write_failure_still_returns_response_when_holding_lock_fails(caplog):
    caplog.set_level(logging.WARNING, logger='idemptx')
    hooked = HookedBackend(InMemoryBackend())

    async def storage_down_after_cache_write(info):
        if hooked.counts['commit_result']:
            raise RuntimeError('storage down')

    hooked.before['commit_result'] = _storage_down
    hooked.before['refresh_lock'] = storage_down_after_cache_write
    handler = Handler()

    async with client_for(build_app(hooked, handler)) as client:
        resp = await send(client, 'unstored')

    assert status(resp) == 'new'
    assert logged(caplog, 'Failed to extend idempotency lock', with_traceback=True)


# --------------------------------------------------------------------------- cancellation


def running_heartbeats() -> list:
    return [t for t in asyncio.all_tasks() if t.get_name().startswith('idemptx-heartbeat') and not t.done()]


async def cancel_and_wait(task: asyncio.Task) -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def _block_forever(info):
    await asyncio.Event().wait()


# How a request gets cancelled while its endpoint runs. The server cancels the request's task once (e.g. when it shuts
# down), while an anyio cancel scope cancels it again at every await for as long as it is inside that scope. Each
# source wraps the app, cancels the first request it sees, waits until the cancellation is on its way (`issued()`),
# then checks how that request ended for its client.


class CancelScopeTimeout:
    """
    A pure ASGI request-timeout middleware built on an anyio cancel scope, like one that runs the app in
    `anyio.move_on_after(timeout)`, answering 504 when the scope caught its own cancellation. `expire()` stands for
    the timeout of the first request expiring. A cancellation that escapes the scope reaches the client.
    """

    def __init__(self, app):
        self.app = app
        self.scopes = []

    def expire(self) -> None:
        self.scopes[0].cancel()

    async def __call__(self, scope, receive, send):
        with anyio.CancelScope() as cancel_scope:
            self.scopes.append(cancel_scope)
            await self.app(scope, receive, send)
        # anyio 3 has no cancelled_caught: there, the scope swallows any CancelledError once cancel() was called.
        if getattr(cancel_scope, 'cancelled_caught', cancel_scope.cancel_called):
            await send({'type': 'http.response.start', 'status': 504, 'headers': []})
            await send({'type': 'http.response.body', 'body': b''})


class TaskCancel:
    """The server cancels the request's task, once."""

    message = 'cancelled by the server'

    def install(self, app):
        return app

    def cancel(self, task: asyncio.Task) -> None:
        task.cancel(self.message)

    async def issued(self) -> None:
        pass

    async def ended_cancelled(self, task: asyncio.Task) -> None:
        with pytest.raises(asyncio.CancelledError):
            await task


class ScopeCancel:
    """A timeout middleware's anyio cancel scope (CancelScopeTimeout) cancels the request."""

    def install(self, app):
        self.middleware = CancelScopeTimeout(app)
        return self.middleware

    def cancel(self, task: asyncio.Task) -> None:
        self.middleware.expire()

    async def issued(self) -> None:
        pass

    async def ended_cancelled(self, task: asyncio.Task) -> None:
        assert (await task).status_code == 504


class CallNextGiveUp:
    """
    A BaseHTTPMiddleware whose dispatch gives up on call_next and raises TimeoutError, as
    `await asyncio.wait_for(call_next(request), timeout)` does when its timeout expires: Starlette then cancels the task
    that runs the app through an anyio task group. Only the first request times out, when `cancel()` is called.
    """

    def install(self, app):
        timed_out = self.timed_out = asyncio.Event()
        gave_up = self.gave_up = asyncio.Event()
        requests = []

        class GiveUpOnCallNext(BaseHTTPMiddleware):
            async def dispatch(self, request, call_next):
                requests.append(request)
                if len(requests) > 1:
                    return await call_next(request)
                response = asyncio.ensure_future(call_next(request))
                await timed_out.wait()
                response.cancel()
                # Starlette's task group cancels the app's task as this exception reaches it, before it next waits.
                gave_up.set()
                raise TimeoutError

        app.add_middleware(GiveUpOnCallNext)
        return app

    def cancel(self, task: asyncio.Task) -> None:
        self.timed_out.set()

    async def issued(self) -> None:
        await wait_for(self.gave_up)

    async def ended_cancelled(self, task: asyncio.Task) -> None:
        with pytest.raises(TimeoutError):  # re-raised by Starlette's ServerErrorMiddleware after its 500
            await task


CANCEL_SOURCES = {'task-cancel': TaskCancel, 'cancel-scope': ScopeCancel, 'base-http-middleware': CallNextGiveUp}
ANYIO_CANCEL_SOURCES = ['cancel-scope', 'base-http-middleware']
# The response that the client of a request cancelled while its lock is settled gets, besides its cancellation (see
# ended_cancelled): the timeout middleware's 504, or the 500 that ServerErrorMiddleware sends for the TimeoutError of
# BaseHTTPMiddleware.
RESPONSES_OF_A_CANCELLED_REQUEST = {'task-cancel': [], 'cancel-scope': [504], 'base-http-middleware': [500]}


class RecordLeaving:
    """A pure ASGI middleware that records the exception that leaves the app inside it, the same object."""

    def __init__(self, app, leaving: list):
        self.app = app
        self.leaving = leaving

    async def __call__(self, scope, receive, send):
        try:
            await self.app(scope, receive, send)
        except BaseException as exc:
            self.leaving.append(exc)
            raise


def recording_statuses(app, statuses: list):
    """`app`, recording the status of every response it starts to send, in `statuses`."""

    async def recorded(scope, receive, send):
        async def record(message):
            if message['type'] == 'http.response.start':
                statuses.append(message['status'])
            await send(message)

        await app(scope, receive, record)

    return recorded


def ignoring_cancellation(
    cancelled: asyncio.Event,
    finish: asyncio.Event,
    *,
    then_complete: bool = False,
    entered: Callable[[], object] | None = None,
):
    """
    A HookedBackend hook that holds the first call it sees until `finish` is set, even once it is cancelled, as a
    backend client that cleans up after a cancellation can: it calls `entered()`, if given, once the call is in
    progress, and sets `cancelled` when it is cancelled. Then the call raises the cancellation, or, with
    `then_complete`, goes through as if it had not been cancelled.
    """

    async def hook(info):
        if info.index != 1:
            return
        if entered is not None:
            entered()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            await finish.wait()
            if not then_complete:
                raise

    return hook


def time_limits_run_out_on_demand(monkeypatch) -> Callable[[], None]:
    """
    Makes the time limits of the steps that end a request (_CLEANUP_TIMEOUT, see _wait_shielded) run out when the
    returned function is called, never on their own, however slowly the machine runs: the decorator measures time with
    a FakeClock that stands still until then (its only other use of time.monotonic is the deadline of wait_timeout,
    which the tests that use this leave at 0). Meanwhile, a request that waits for such a step checks the clock again
    every _CLEANUP_TIMEOUT seconds, made short here. Call the function in a `finally` as well: a request still waiting
    when the test fails then stops waiting.
    """
    monkeypatch.setattr(decorator_module, '_CLEANUP_TIMEOUT', 0.05)
    clock = FakeClock()
    monkeypatch.setattr(decorator_module, 'time', SimpleNamespace(monotonic=clock))
    return partial(clock.advance, decorator_module._CLEANUP_TIMEOUT)


async def wait_for_abandoned_tasks() -> None:
    """Waits until the tasks that requests stopped waiting for have finished, and checks that none is left."""
    if decorator_module._abandoned_tasks:
        await asyncio.wait(set(decorator_module._abandoned_tasks), timeout=STEP_TIMEOUT)
    assert decorator_module._abandoned_tasks == set()


@pytest.mark.asyncio
async def test_cancel_during_result_commit_holds_lock_by_default():
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    committing = asyncio.Event()

    async def stall_commit(info):
        committing.set()
        await asyncio.Event().wait()

    hooked.before['commit_result'] = stall_commit
    handler = Handler()

    async with client_for(build_app(hooked, handler)) as client:
        task = asyncio.create_task(send(client, 'cancel-commit'))
        await wait_for(committing)  # the handler has succeeded; its response is on its way to storage
        await cancel_and_wait(task)

        assert running_heartbeats() == []
        assert len(inner._locks) == 1  # held until lock_ttl, like a failed write
        assert inner._store == {}
        retry = await send(client, 'cancel-commit')

    assert is_in_progress(retry)
    assert handler.calls == 1


@pytest.mark.asyncio
async def test_cancel_during_result_commit_with_release_lock_policy_releases_it():
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    committing = asyncio.Event()

    async def stall_commit(info):
        if info.index == 1:
            committing.set()
            await asyncio.Event().wait()

    hooked.before['commit_result'] = stall_commit
    handler = Handler()

    async with client_for(build_app(hooked, handler, on_cache_error='release_lock')) as client:
        task = asyncio.create_task(send(client, 'cancel-commit'))
        await wait_for(committing)
        await cancel_and_wait(task)

        assert running_heartbeats() == []
        assert inner._locks == {}
        retry = await send(client, 'cancel-commit')

    assert status(retry) == 'new'  # fail-open, as documented for release_lock
    assert handler.calls == 2


@pytest.mark.asyncio
async def test_cleanup_finishes_even_if_cancelled_while_releasing():
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    releasing = asyncio.Event()
    finish_release = asyncio.Event()

    async def slow_release(info):
        releasing.set()
        await wait_for(finish_release)

    hooked.before['release_lock'] = slow_release
    handler = Handler()
    handler.errors[1] = HTTPException(status_code=503)

    async with client_for(build_app(hooked, handler)) as client:
        task = asyncio.create_task(send(client, 'cancel-cleanup'))
        await wait_for(releasing)  # the handler failed and the lock is being released
        task.cancel()
        await asyncio.sleep(0)  # deliver the cancellation while the release is still in flight
        assert not task.done()
        finish_release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert running_heartbeats() == []
        assert inner._locks == {}  # the release completed despite the cancellation
        retry = await send(client, 'cancel-cleanup')

    assert status(retry) == 'new'
    assert handler.calls == 2


@pytest.mark.asyncio
async def test_cleanup_finishes_even_if_cancelled_while_holding_lock():
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    holding = asyncio.Event()
    finish_hold = asyncio.Event()
    hold_results = []

    async def slow_hold(info):
        if hooked.counts['commit_result']:  # the refresh that holds the lock after the failed write
            holding.set()
            await wait_for(finish_hold)

    async def record_hold(info):
        if hooked.counts['commit_result']:
            hold_results.append(info.result)

    hooked.before['commit_result'] = _storage_down
    hooked.before['refresh_lock'] = slow_hold
    hooked.after['refresh_lock'] = record_hold
    handler = Handler()

    async with client_for(build_app(hooked, handler)) as client:
        task = asyncio.create_task(send(client, 'cancel-hold'))
        await wait_for(holding)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        finish_hold.set()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert running_heartbeats() == []
        assert hold_results == [True]
        assert len(inner._locks) == 1
        retry = await send(client, 'cancel-hold')

    assert is_in_progress(retry)
    assert handler.calls == 1


@pytest.mark.asyncio
async def test_lock_cleanup_gives_up_after_its_time_limit(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger='idemptx')
    monkeypatch.setattr(decorator_module, '_CLEANUP_TIMEOUT', 0.05)
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    hooked.before['release_lock'] = _block_forever  # the backend never answers the release
    handler = Handler()
    handler.errors[1] = HTTPException(status_code=503)

    async with client_for(build_app(hooked, handler)) as client:
        resp = await asyncio.wait_for(send(client, 'stuck-cleanup'), STEP_TIMEOUT)

        assert running_heartbeats() == []
        retry = await send(client, 'stuck-cleanup')

    assert resp.status_code == 503  # the request is not held hostage by its cleanup
    assert logged(caplog, 'did not finish within')
    assert len(inner._locks) == 1  # never released, so it is left to expire after lock_ttl
    assert is_in_progress(retry)
    assert handler.calls == 1


@pytest.mark.asyncio
async def test_cancel_mid_handler_stops_heartbeat_and_releases_lock():
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    beat_in_flight = asyncio.Event()
    beat_cancelled = asyncio.Event()
    handler = Handler()
    handler.block(1)

    async def stall_heartbeat(info):
        if handler.started[1].is_set() and not beat_in_flight.is_set():  # the first beat after the handler started
            beat_in_flight.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                beat_cancelled.set()
                raise

    hooked.before['refresh_lock'] = stall_heartbeat

    async with client_for(build_app(hooked, handler, lock_ttl=0.3)) as client:
        task = asyncio.create_task(send(client, 'cancel-handler'))
        await wait_for(beat_in_flight)  # the handler is running and a heartbeat refresh is in flight
        await cancel_and_wait(task)

        assert beat_cancelled.is_set()
        assert running_heartbeats() == []
        assert inner._locks == {}
        assert inner._store == {}
        retry = await send(client, 'cancel-handler')

    # The endpoint's outcome is unknown when it is cancelled half-way, so its key is not protected afterwards.
    assert status(retry) == 'new'
    assert handler.calls == 2


@pytest.mark.asyncio
async def test_cancel_while_acquire_reply_is_in_flight_gives_lock_back():
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    granted = asyncio.Event()

    async def stall_after_grant(info):
        if info.result is True and info.index == 1:
            granted.set()
            await asyncio.Event().wait()

    hooked.after['acquire_lock'] = stall_after_grant
    handler = Handler()

    async with client_for(build_app(hooked, handler)) as client:
        task = asyncio.create_task(send(client, 'cancel-acquire'))
        await wait_for(granted)
        await cancel_and_wait(task)

        assert inner._locks == {}
        retry = await send(client, 'cancel-acquire')

    assert status(retry) == 'new'
    assert handler.calls == 1


@pytest.mark.asyncio
async def test_failed_acquire_gives_back_the_lock_it_may_have_taken(backend):
    hooked = HookedBackend(backend)

    async def lose_first_reply(info):
        if info.index == 1:  # the backend took the lock, but the connection broke before the reply arrived
            raise redis.ConnectionError('connection lost')

    hooked.after['acquire_lock'] = lose_first_reply
    handler = Handler()

    async with client_for(build_app(hooked, handler)) as client:
        with pytest.raises(redis.ConnectionError):
            await send(client, 'acquire-error')
        retry = await send(client, 'acquire-error')

    assert hooked.counts['release_lock'] >= 1
    assert status(retry) == 'new'  # the key is not blocked until lock_ttl by a lock nobody works under
    assert handler.calls == 1


@pytest.mark.asyncio
async def test_failed_acquire_raises_its_own_error_when_giving_back_the_lock_fails_too(caplog):
    caplog.set_level(logging.WARNING, logger='idemptx')
    hooked = HookedBackend(InMemoryBackend())
    hooked.before['acquire_lock'] = _storage_down
    hooked.before['release_lock'] = _release_fails
    handler = Handler()

    async with client_for(build_app(hooked, handler)) as client:
        with pytest.raises(RuntimeError, match='storage down'):
            await send(client, 'storage-down')

    assert hooked.counts['release_lock'] == 1
    assert logged(caplog, 'Failed to release idempotency lock', with_traceback=True)
    assert handler.calls == 0


# --------------------------------------------------------------------------- uncached responses vs failed cache writes

# Responses the decorator does not cache at all (ResponseCapture returns no record): nothing is stored, so the lock is
# released normally and a retry runs the endpoint again, whatever on_cache_error says. (response, decorator options)
UNCACHED_RESPONSES = {
    'server-error': (lambda: JSONResponse({'error': 'try again'}, status_code=503), {}),
    'status-not-in-cache_status_codes': (
        lambda: JSONResponse({'error': 'not found'}, status_code=404),
        {'cache_status_codes': range(200, 300)},
    ),
    'streaming': (lambda: StreamingResponse(iter([b'chunk']), media_type='text/plain'), {}),
}

# Responses that are cached, whatever their type: when storing them fails, on_cache_error decides about the lock.
CACHED_RESPONSES = {
    'json': lambda: JSONResponse({'paid': True}),
    'plain-text': lambda: PlainTextResponse('paid'),
    'bytes': lambda: Response(b'\x00\x01', media_type='application/octet-stream'),
    'dict': lambda: {'paid': True},  # rendered by the decorator the way FastAPI would
}


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', UNCACHED_RESPONSES)
async def test_uncached_response_releases_lock_even_with_hold_lock(backend, caplog, kind):
    caplog.set_level(logging.WARNING, logger='idemptx')
    make_response, options = UNCACHED_RESPONSES[kind]
    hooked = HookedBackend(backend)
    hooked.before['commit_result'] = _storage_down  # would fail if anything tried to store these responses
    handler = Handler()
    handler.responses[1] = make_response()
    handler.responses[2] = make_response()

    async with client_for(build_app(hooked, handler, on_cache_error='hold_lock', **options)) as client:
        first = await send(client, 'uncached')
        retry = await send(client, 'uncached')

    assert status(first) == status(retry) == 'new'  # not cached, and the lock was released rather than held
    assert handler.calls == 2
    assert hooked.counts['commit_result'] == 0
    assert not logged(caplog, 'Could not confirm storing')


@pytest.mark.asyncio
@pytest.mark.parametrize('on_cache_error', ['hold_lock', 'release_lock'])
@pytest.mark.parametrize('kind', CACHED_RESPONSES)
async def test_failed_write_of_any_cached_response_follows_on_cache_error(backend, caplog, kind, on_cache_error):
    caplog.set_level(logging.WARNING, logger='idemptx')
    hooked = HookedBackend(backend)
    hooked.before['commit_result'] = _storage_down
    handler = Handler()
    handler.responses[1] = CACHED_RESPONSES[kind]()

    async with client_for(build_app(hooked, handler, on_cache_error=on_cache_error)) as client:
        first = await send(client, 'write-fails')
        retry = await send(client, 'write-fails')

    assert first.status_code == 200
    assert status(first) == 'new'  # the client still gets the endpoint's response
    assert hooked.counts['commit_result'] >= 1
    assert logged(caplog, 'Could not confirm storing the response', with_traceback=True)
    if on_cache_error == 'hold_lock':
        assert is_in_progress(retry)
        assert handler.calls == 1
    else:
        assert status(retry) == 'new'
        assert handler.calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('on_cache_error', ['hold_lock', 'release_lock'])
async def test_cancel_while_storing_non_json_response_follows_on_cache_error(on_cache_error):
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    committing = asyncio.Event()

    async def stall_commit(info):
        if info.index == 1:
            committing.set()
            await asyncio.Event().wait()

    hooked.before['commit_result'] = stall_commit
    handler = Handler()
    handler.responses[1] = PlainTextResponse('paid')

    async with client_for(build_app(hooked, handler, on_cache_error=on_cache_error)) as client:
        task = asyncio.create_task(send(client, 'cancel-plain'))
        await wait_for(committing)
        await cancel_and_wait(task)

        assert running_heartbeats() == []
        assert inner._store == {}
        assert len(inner._locks) == (1 if on_cache_error == 'hold_lock' else 0)
        retry = await send(client, 'cancel-plain')

    if on_cache_error == 'hold_lock':
        assert is_in_progress(retry)
        assert handler.calls == 1
    else:
        assert status(retry) == 'new'
        assert handler.calls == 2


# --------------------------------------------------------------------------- plain-function endpoints


def build_sync_app(storage_backend, endpoint, **options) -> FastAPI:
    app = FastAPI()
    install_test_handlers(app)
    app.add_api_route('/pay', idempotent(storage_backend=storage_backend, **options)(endpoint), methods=['POST'])
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['returns', 'raises'])
async def test_cancelled_sync_endpoint_keeps_lock_until_its_thread_returns(outcome):
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def pay(request: Request):  # a plain function: FastAPI-style, it runs in Starlette's threadpool
        calls.append(request)
        if len(calls) == 1:
            started.set()
            release.wait(STEP_TIMEOUT)
            if outcome == 'raises':
                raise HTTPException(status_code=503)
        return {'call': len(calls)}

    async with client_for(build_sync_app(hooked, pay, lock_ttl=0.3)) as client:
        task = asyncio.create_task(send(client, 'sync-cancel'))
        try:
            assert await asyncio.to_thread(started.wait, STEP_TIMEOUT)
            task.cancel()  # the worker thread cannot be interrupted: the endpoint keeps running
            beats = hooked.counts['refresh_lock']
            # Four more beats (lock_ttl / 3 apart) outlast a whole lock_ttl: only the heartbeat keeps the lock.
            await wait_until(lambda: hooked.counts['refresh_lock'] >= beats + 4)
            retry_while_running = await send(client, 'sync-cancel')
            assert not task.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert running_heartbeats() == []
        retry_after = await send(client, 'sync-cancel')

    assert is_in_progress(retry_while_running)  # never two runs of the endpoint at once
    if outcome == 'returns':
        assert status(retry_after) == 'hit'  # the response was stored before the cancellation went through
        assert retry_after.json() == {'call': 1}
        assert len(calls) == 1
    else:
        assert status(retry_after) == 'new'  # it failed, so the lock was released and nothing cached
        assert retry_after.json() == {'call': 2}
        assert len(calls) == 2
    assert inner._locks == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('source', CANCEL_SOURCES)
async def test_sync_endpoint_cancelled_before_its_thread_starts_never_runs(source):
    inner = InMemoryBackend()
    calls = []
    cancel = CANCEL_SOURCES[source]()

    def pay(request: Request):
        calls.append(request)
        return {'call': len(calls)}

    limiter = anyio.to_thread.current_default_thread_limiter()  # Starlette's threadpool for sync endpoints
    total_tokens = limiter.total_tokens
    limiter.total_tokens = 1
    blocker = threading.Event()
    occupant = asyncio.create_task(anyio.to_thread.run_sync(blocker.wait, STEP_TIMEOUT))
    try:
        async with client_for(cancel.install(build_sync_app(inner, pay))) as client:
            await wait_until(lambda: limiter.borrowed_tokens == 1)
            task = asyncio.create_task(send(client, 'queued'))
            await wait_until(lambda: limiter.statistics().tasks_waiting == 1)  # queued for a worker thread
            cancel.cancel(task)
            await ended(task)
            await cancel.ended_cancelled(task)
            blocker.set()
            await occupant

            assert inner._locks == {}
            retry = await send(client, 'queued')
    finally:
        blocker.set()
        limiter.total_tokens = total_tokens

    assert status(retry) == 'new'
    assert retry.json() == {'call': 1}
    assert len(calls) == 1  # the cancelled request never ran the endpoint


async def ended(task: asyncio.Task) -> None:
    """Waits until `task` is done, without cancelling it if that takes too long (unlike asyncio.wait_for)."""
    await asyncio.wait({task}, timeout=STEP_TIMEOUT)
    assert task.done(), 'the request never ended'


class BlockingWork:
    """Blocking work that counts its runs and holds the first one until `release` is set, then returns or fails."""

    def __init__(self, *, fails: bool = False):
        self.calls = 0
        self.started = threading.Event()
        self.release = threading.Event()
        self.fails = fails

    def __call__(self) -> int:
        self.calls += 1
        if self.calls == 1:
            self.started.set()
            self.release.wait(STEP_TIMEOUT)
            if self.fails:
                raise HTTPException(status_code=503)
        return self.calls


def build_work_app(storage_backend, work: BlockingWork, *, endpoint: str, **options) -> FastAPI:
    """
    An app whose endpoint does `work`: a plain `def` endpoint in its worker thread, or an `async def` one that hands
    it to the threadpool, which anyio does not interrupt either (`run_in_threadpool` waits for it in a shielded scope).
    """
    if endpoint == 'def':

        def pay(request: Request):
            return {'call': work()}

    else:

        async def pay(request: Request):
            return {'call': await run_in_threadpool(work)}

    return build_sync_app(storage_backend, pay, **options)


def write_waits_first(storage):
    """
    `storage`, with its writes made to wait for the event loop once before they go out, if it is an async backend.

    On an open connection, an async Redis client sends a write before it first waits, for the reply: a cancellation
    that arrives then cannot keep the write from being stored, although the request never learns that it was. When the
    client first has to open a connection, it waits before sending, and a cancellation then keeps the write from going
    out. Sync backends wait for a worker thread before every call anyway.
    """
    if not isinstance(storage, AsyncStorageBackend):
        return storage
    hooked = HookedBackend(storage)

    async def wait_once(info):
        await asyncio.sleep(0)

    hooked.before['commit_result'] = wait_once
    return hooked


async def cancel_while_work_runs(app, cancel, work: BlockingWork, key: str) -> SimpleNamespace:
    """
    Sends a request whose endpoint does `work`, cancels it with `cancel` once the work runs, and retries its key while
    the work still runs and once the cancelled request has ended.
    """
    async with client_for(cancel.install(app)) as client:
        task = asyncio.create_task(send(client, key))
        try:
            assert await asyncio.to_thread(work.started.wait, STEP_TIMEOUT)
            cancel.cancel(task)
            retry_while_running = await asyncio.wait_for(send(client, key), STEP_TIMEOUT)
            assert not task.done()
        finally:
            work.release.set()
        await ended(task)
        await cancel.ended_cancelled(task)

        assert running_heartbeats() == []
        retry_after = await asyncio.wait_for(send(client, key), STEP_TIMEOUT)
    return SimpleNamespace(retry_while_running=retry_while_running, retry_after=retry_after)


@pytest.mark.asyncio
@pytest.mark.parametrize('on_cache_error', ['hold_lock', 'release_lock'])
@pytest.mark.parametrize('source', CANCEL_SOURCES)
async def test_def_endpoint_cancelled_while_it_runs_stores_its_response(backend, source, on_cache_error):
    work = BlockingWork()
    app = build_work_app(write_waits_first(backend), work, endpoint='def', on_cache_error=on_cache_error)

    result = await cancel_while_work_runs(app, CANCEL_SOURCES[source](), work, 'def-cancel')

    assert is_in_progress(result.retry_while_running)  # the request keeps the lock until the endpoint returns
    assert status(result.retry_after) == 'hit'  # its response was stored before the cancellation went through
    assert result.retry_after.json() == {'call': 1}
    assert work.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('on_cache_error', ['hold_lock', 'release_lock'])
async def test_def_endpoint_whose_request_an_anyio_scope_cancels_just_as_it_returns_stores_its_response(
    monkeypatch, backend, on_cache_error
):
    # The scope is cancelled once the endpoint's call is over and the request is about to resume: anyio does not
    # cancel a task whose wait is already over, so the cancellation reaches the request only at its next await.
    cancel = ScopeCancel()
    call_endpoint = decorator_module._call_endpoint

    async def cancel_once_it_returns(*args):
        if not cancel.middleware.scopes[1:]:  # the first request only
            asyncio.current_task().add_done_callback(lambda call: cancel.cancel(task))
        return await call_endpoint(*args)

    monkeypatch.setattr(decorator_module, '_call_endpoint', cancel_once_it_returns)
    calls = []

    def pay(request: Request):
        calls.append(1)
        return {'call': len(calls)}

    app = build_sync_app(write_waits_first(backend), pay, on_cache_error=on_cache_error)
    async with client_for(cancel.install(app)) as client:
        task = asyncio.create_task(send(client, 'just-returned'))
        await ended(task)
        await cancel.ended_cancelled(task)
        retry = await asyncio.wait_for(send(client, 'just-returned'), STEP_TIMEOUT)

    assert status(retry) == 'hit'
    assert retry.json() == {'call': 1}
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('on_cache_error', ['hold_lock', 'release_lock'])
@pytest.mark.parametrize('source', ANYIO_CANCEL_SOURCES)
async def test_async_endpoint_returning_after_an_anyio_cancellation_stores_its_response(
    backend, source, on_cache_error
):
    # The endpoint runs to its end in spite of the cancellation, which anyio delivers at the request's next await.
    work = BlockingWork()
    app = build_work_app(write_waits_first(backend), work, endpoint='async', on_cache_error=on_cache_error)

    result = await cancel_while_work_runs(app, CANCEL_SOURCES[source](), work, 'async-cancel')

    assert is_in_progress(result.retry_while_running)
    assert status(result.retry_after) == 'hit'
    assert result.retry_after.json() == {'call': 1}
    assert work.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('source', ANYIO_CANCEL_SOURCES)
async def test_def_endpoint_failing_after_an_anyio_cancellation_releases_the_lock(source):
    inner = InMemoryBackend()
    work = BlockingWork(fails=True)

    result = await cancel_while_work_runs(
        build_work_app(inner, work, endpoint='def'), CANCEL_SOURCES[source](), work, 'def-fails'
    )

    assert is_in_progress(result.retry_while_running)
    assert status(result.retry_after) == 'new'  # nothing to store: the lock was released, so the retry runs it
    assert result.retry_after.json() == {'call': 2}
    assert work.calls == 2
    assert inner._locks == {}


class Paid(BaseModel):
    call: int


@pytest.mark.asyncio
@pytest.mark.parametrize('source', CANCEL_SOURCES)
async def test_cancellation_goes_through_when_the_response_fails_to_render_after_it(source):
    # The endpoint returned, but its value does not fit its response_model: there is no response to store, so the lock
    # is released, and the request ends with its cancellation, not with the error from rendering the value.
    inner = InMemoryBackend()
    work = BlockingWork()

    def pay(request: Request):
        call = work()
        return {'call': call if call > 1 else 'not a number'}

    app = FastAPI()
    install_test_handlers(app)
    app.add_api_route('/pay', idempotent(storage_backend=inner)(pay), methods=['POST'], response_model=Paid)

    result = await cancel_while_work_runs(app, CANCEL_SOURCES[source](), work, 'bad-value')

    assert is_in_progress(result.retry_while_running)
    assert status(result.retry_after) == 'new'
    assert result.retry_after.json() == {'call': 2}
    assert work.calls == 2
    assert inner._locks == {}


@pytest.mark.asyncio
@pytest.mark.skipif(not hasattr(asyncio.Task, 'cancelling'), reason='Task.cancelling() needs Python 3.11')
async def test_anyio_cancellation_reaches_a_waiting_def_endpoint_request_once():
    # An anyio cancel scope cancels its task again at every await: waiting for the worker thread must not turn into a
    # loop that wakes up on every iteration of the event loop until the endpoint returns.
    work = BlockingWork()
    cancel = ScopeCancel()

    async with client_for(cancel.install(build_work_app(InMemoryBackend(), work, endpoint='def'))) as client:
        task = asyncio.create_task(send(client, 'no-spin'))
        try:
            assert await asyncio.to_thread(work.started.wait, STEP_TIMEOUT)
            cancel.cancel(task)
            retry_while_running = await send(client, 'no-spin')  # many iterations of the event loop
            cancellations = task.cancelling()
        finally:
            work.release.set()
        await ended(task)
        await cancel.ended_cancelled(task)

    assert is_in_progress(retry_while_running)
    assert cancellations == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('on_cache_error', ['hold_lock', 'release_lock'])
@pytest.mark.parametrize(
    ('endpoint', 'source'), [*(('def', source) for source in CANCEL_SOURCES), ('async', 'cancel-scope')]
)
async def test_storing_the_response_after_a_cancellation_gives_up_after_its_time_limit(
    monkeypatch, caplog, endpoint, source, on_cache_error
):
    caplog.set_level(logging.WARNING, logger='idemptx')
    run_out = time_limits_run_out_on_demand(monkeypatch)
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)

    async def stall_first_write(info):
        if info.index == 1:  # the backend never answers the write of the cancelled request
            run_out()  # the time limit for storing runs out once the write is in progress, never before
            await asyncio.Event().wait()

    hooked.before['commit_result'] = stall_first_write
    work = BlockingWork()
    app = build_work_app(hooked, work, endpoint=endpoint, on_cache_error=on_cache_error)

    # The cancelled request is not held hostage by the write, and still ends with its cancellation.
    try:
        result = await cancel_while_work_runs(app, CANCEL_SOURCES[source](), work, 'stuck-write')
    finally:
        run_out()

    assert logged(caplog, 'after its request was cancelled')
    if on_cache_error == 'hold_lock':
        assert is_in_progress(result.retry_after)
        assert work.calls == 1
    else:
        assert status(result.retry_after) == 'new'
        assert work.calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('source', ANYIO_CANCEL_SOURCES)
async def test_async_endpoint_interrupted_by_an_anyio_cancellation_releases_the_lock(backend, source):
    handler = Handler()
    handler.block(1)
    cancel = CANCEL_SOURCES[source]()

    async with client_for(cancel.install(build_app(backend, handler))) as client:
        task = asyncio.create_task(send(client, 'interrupted'))
        await wait_for(handler.started[1])
        cancel.cancel(task)
        await ended(task)
        await cancel.ended_cancelled(task)

        assert running_heartbeats() == []
        retry = await send(client, 'interrupted')

    # As with any cancellation, the endpoint's outcome is unknown when it is interrupted half-way.
    assert status(retry) == 'new'
    assert handler.calls == 2


# Codex review, item 1: a cancellation that first reaches the request while it settles its lock still goes through.
@pytest.mark.asyncio
@pytest.mark.parametrize('on_cache_error', ['hold_lock', 'release_lock'])
@pytest.mark.parametrize('source', CANCEL_SOURCES)
async def test_cancellation_while_the_lock_is_settled_goes_through_and_only_one_response_is_sent(
    source, on_cache_error
):
    # The endpoint returned, its response could not be stored, and the request holds or releases the lock as
    # on_cache_error says when it is cancelled: also a cancel scope's cancellation, which anyio does not deliver inside
    # the cleanup's shield, reaches the request then, so the timeout middleware answers, and only it.
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    settling = asyncio.Event()
    finish = asyncio.Event()

    async def pause_settling(info):
        if hooked.counts['commit_result']:  # not the refresh that confirms the lease before the endpoint starts
            settling.set()
            await wait_for(finish)

    hooked.before['commit_result'] = _storage_down
    hooked.before['refresh_lock' if on_cache_error == 'hold_lock' else 'release_lock'] = pause_settling
    calls = []

    def pay(request: Request):
        calls.append(1)
        return {'call': len(calls)}

    cancel = CANCEL_SOURCES[source]()
    statuses = []
    app = recording_statuses(cancel.install(build_sync_app(hooked, pay, on_cache_error=on_cache_error)), statuses)
    async with client_for(app) as client:
        task = asyncio.create_task(send(client, 'settling'))
        try:
            await wait_for(settling)
            cancel.cancel(task)
            await cancel.issued()
        finally:
            finish.set()
        await ended(task)
        await cancel.ended_cancelled(task)
        assert statuses == RESPONSES_OF_A_CANCELLED_REQUEST[source]

        assert running_heartbeats() == []
        retry = await asyncio.wait_for(send(client, 'settling'), STEP_TIMEOUT)

    if on_cache_error == 'hold_lock':
        assert len(inner._locks) == 1
        assert is_in_progress(retry)
        assert len(calls) == 1
    else:
        assert status(retry) == 'new'
        assert len(calls) == 2


# Codex review, item 2: a cancellation that arrives while the lock is settled does not replace the one going on.
@pytest.mark.asyncio
@pytest.mark.parametrize('first', ['task-cancel', 'cancel-scope'])
async def test_cancellation_while_the_lock_is_settled_does_not_replace_the_one_going_on(first):
    # Cancelled while its endpoint ran, the request then fails to store the response, and the server cancels it again
    # while it releases the lock: it goes on with its first cancellation, the same exception, which a cancel scope
    # catches as its own (anyio 4 then still lets it through, since the server's cancellation is pending as well).
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    releasing = asyncio.Event()
    finish = asyncio.Event()

    async def pause_release(info):
        releasing.set()
        await wait_for(finish)

    hooked.before['commit_result'] = _storage_down
    hooked.before['release_lock'] = pause_release
    work = BlockingWork()
    leaving = []
    app = build_work_app(hooked, work, endpoint='def', on_cache_error='release_lock')
    app.add_middleware(RecordLeaving, leaving=leaving)
    cancel = CANCEL_SOURCES[first]()

    async with client_for(cancel.install(app)) as client:
        task = asyncio.create_task(send(client, 'cancelled-twice'))
        try:
            assert await asyncio.to_thread(work.started.wait, STEP_TIMEOUT)
            cancel.cancel(task)
        finally:
            work.release.set()
        try:
            await wait_for(releasing)
            task.cancel('cancelled again')
        finally:
            finish.set()
        await ended(task)
        if not task.cancelled():  # anyio 3 lets the cancel scope catch any CancelledError once it was cancelled
            assert task.result().status_code == 504
        assert running_heartbeats() == []

    [error] = leaving
    assert isinstance(error, asyncio.CancelledError)
    assert error.args != ('cancelled again',)
    if first == 'task-cancel':
        assert error.args == (TaskCancel.message,)
    assert inner._locks == {}


@pytest.mark.asyncio
async def test_cancellation_while_an_unconfirmed_lock_is_given_back_does_not_replace_the_one_going_on():
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    granted = asyncio.Event()
    releasing = asyncio.Event()
    finish = asyncio.Event()

    async def stall_after_grant(info):
        if info.index == 1:
            granted.set()
            await asyncio.Event().wait()

    async def pause_release(info):
        releasing.set()
        await wait_for(finish)

    hooked.after['acquire_lock'] = stall_after_grant
    hooked.before['release_lock'] = pause_release
    leaving = []
    app = build_app(hooked, Handler())
    app.add_middleware(RecordLeaving, leaving=leaving)

    async with client_for(app) as client:
        task = asyncio.create_task(send(client, 'acquire-cancelled-twice'))
        try:
            await wait_for(granted)
            task.cancel('cancelled first')
            await wait_for(releasing)
            task.cancel('cancelled again')
        finally:
            finish.set()
        await ended(task)

    [error] = leaving
    assert error.args == ('cancelled first',)
    assert inner._locks == {}


# Codex review, item 3: a CancelledError that a def endpoint raises itself does not replace the request's cancellation.
def is_from_the_endpoint(error: BaseException | None) -> bool:
    """
    Whether `error` is the CancelledError that the endpoint raised, or, on Python 3.10, the one that stands for it once
    it ended the task that called the endpoint: Python 3.10 raises a new CancelledError for a cancelled task, with the
    original as its context.
    """
    while isinstance(error, asyncio.CancelledError):
        if error.args == ('raised by the endpoint',):
            return True
        error = error.__context__
    return False


@pytest.mark.asyncio
@pytest.mark.parametrize('source', [None, *CANCEL_SOURCES])
async def test_cancelled_error_raised_by_a_def_endpoint_does_not_replace_the_request_cancellation(source):
    # After a cancellation of the request, the request goes on with it, raised from the endpoint's exception, so a
    # cancel scope still catches it; a request that was not cancelled raises the endpoint's exception as it is. There
    # is no response to store either way, and the lock is released.
    inner = InMemoryBackend()
    work = BlockingWork()

    def pay(request: Request):
        call = work()
        if call == 1:
            raise asyncio.CancelledError('raised by the endpoint')
        return {'call': call}

    leaving = []
    app = build_sync_app(inner, pay)
    app.add_middleware(RecordLeaving, leaving=leaving)
    cancel = None if source is None else CANCEL_SOURCES[source]()

    async with client_for(app if cancel is None else cancel.install(app)) as client:
        task = asyncio.create_task(send(client, 'endpoint-cancelled-error'))
        try:
            assert await asyncio.to_thread(work.started.wait, STEP_TIMEOUT)
            if cancel is not None:
                cancel.cancel(task)
        finally:
            work.release.set()
        await ended(task)
        if cancel is None:
            assert task.cancelled()
        else:
            await cancel.ended_cancelled(task)
        assert running_heartbeats() == []
        retry = await asyncio.wait_for(send(client, 'endpoint-cancelled-error'), STEP_TIMEOUT)

    [error] = leaving
    if cancel is None:
        assert is_from_the_endpoint(error)
    else:
        assert error.args != ('raised by the endpoint',)
        assert is_from_the_endpoint(error.__cause__)
        assert not is_from_the_endpoint(error.__context__)  # anyio 3 would take it for the one that ended the task
    if source == 'task-cancel':
        assert error.args == (TaskCancel.message,)
    assert status(retry) == 'new'
    assert retry.json() == {'call': 2}


# Codex review, item 4: the request waits for storing and for settling the lock for at most their time limits, even if
# the backend does not give in to being cancelled.
@pytest.mark.asyncio
@pytest.mark.parametrize('on_cache_error', ['hold_lock', 'release_lock'])
@pytest.mark.parametrize('source', CANCEL_SOURCES)
async def test_request_stops_waiting_for_a_write_that_ignores_being_cancelled(
    monkeypatch, caplog, source, on_cache_error
):
    caplog.set_level(logging.WARNING, logger='idemptx')
    run_out = time_limits_run_out_on_demand(monkeypatch)
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    write_cancelled = asyncio.Event()
    finish = asyncio.Event()
    # The time limit for storing runs out once the write is in progress, never before.
    hooked.before['commit_result'] = ignoring_cancellation(write_cancelled, finish, entered=run_out)
    work = BlockingWork()
    app = build_work_app(hooked, work, endpoint='def', on_cache_error=on_cache_error)

    try:
        # The request ends, its heartbeat stopped (checked there), while the write it gave up on still holds on.
        result = await cancel_while_work_runs(app, CANCEL_SOURCES[source](), work, 'write-ignores-cancel')
        assert write_cancelled.is_set()
        assert decorator_module._abandoned_tasks
    finally:
        run_out()
        finish.set()
    await wait_for_abandoned_tasks()

    assert logged(caplog, 'after its request was cancelled; the request stopped waiting for it')
    if on_cache_error == 'hold_lock':
        assert is_in_progress(result.retry_after)
        assert work.calls == 1
    else:
        assert status(result.retry_after) == 'new'
        assert work.calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('source', [None, *CANCEL_SOURCES])
async def test_request_stops_waiting_for_a_lock_release_that_ignores_being_cancelled(monkeypatch, caplog, source):
    caplog.set_level(logging.WARNING, logger='idemptx')
    run_out = time_limits_run_out_on_demand(monkeypatch)
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    releasing, release_cancelled = asyncio.Event(), asyncio.Event()
    finish = asyncio.Event()
    hooked.before['release_lock'] = ignoring_cancellation(release_cancelled, finish, entered=releasing.set)
    work = BlockingWork(fails=True)  # nothing to store: the lock is released
    app = build_work_app(hooked, work, endpoint='def')
    cancel = None if source is None else CANCEL_SOURCES[source]()

    try:
        async with client_for(app if cancel is None else cancel.install(app)) as client:
            task = asyncio.create_task(send(client, 'release-ignores-cancel'))
            try:
                assert await asyncio.to_thread(work.started.wait, STEP_TIMEOUT)
                if cancel is not None:
                    cancel.cancel(task)
            finally:
                work.release.set()
            # The heartbeat has stopped and the release is in progress, however long that took: the request still
            # waits for it until its time limit runs out, now.
            await wait_for(releasing)
            assert not task.done()
            run_out()
            await ended(task)
            if cancel is None:
                assert task.result().status_code == 503
            else:
                await cancel.ended_cancelled(task)
            assert release_cancelled.is_set()
            assert running_heartbeats() == []
            retry = await asyncio.wait_for(send(client, 'release-ignores-cancel'), STEP_TIMEOUT)
    finally:
        run_out()
        finish.set()
    await wait_for_abandoned_tasks()

    assert logged(caplog, 'cleanup did not finish within')
    assert len(inner._locks) == 1  # never released: it expires after lock_ttl
    assert is_in_progress(retry)
    assert work.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('on_cache_error', ['hold_lock', 'release_lock'])
async def test_write_that_completes_after_the_request_stopped_waiting_never_overwrites_another_request(
    monkeypatch, on_cache_error
):
    # The request stops waiting for its write, settles the lock as on_cache_error says, and ends; the write still goes
    # through later. commit_result checks the lock token, so it stores the response only while the lock is still this
    # request's, or once the key has neither a lock nor a stored response: when it held the lock, a retry meanwhile got
    # 409; when it released it, a retry ran the endpoint again, and the late write stores nothing over its response.
    run_out = time_limits_run_out_on_demand(monkeypatch)
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    write_cancelled = asyncio.Event()
    finish = asyncio.Event()
    commits = []

    async def record_commit(info):
        commits.append((info.index, info.result))

    # The time limit for storing runs out once the write is in progress, never before.
    hooked.before['commit_result'] = ignoring_cancellation(write_cancelled, finish, then_complete=True, entered=run_out)
    hooked.after['commit_result'] = record_commit
    work = BlockingWork()
    app = build_work_app(hooked, work, endpoint='def', on_cache_error=on_cache_error)

    try:
        result = await cancel_while_work_runs(app, ScopeCancel(), work, 'late-write')
    finally:
        run_out()
        finish.set()
    await wait_for_abandoned_tasks()
    async with client_for(app) as client:
        replay = await send(client, 'late-write')

    assert status(replay) == 'hit'
    if on_cache_error == 'hold_lock':
        assert is_in_progress(result.retry_after)
        assert commits == [(1, True)]  # the lock was still this request's: its response is stored after all
        assert replay.json() == {'call': 1}
        assert work.calls == 1
    else:
        assert status(result.retry_after) == 'new'
        assert commits == [(2, True), (1, False)]
        assert replay.json() == {'call': 2}
        assert work.calls == 2


@pytest.mark.asyncio
async def test_write_that_completes_after_its_request_released_the_lock_is_stored_if_no_retry_came_first(monkeypatch):
    # Codex review, round 2, item 4: with release_lock the request gives its lock back, then the write it stopped
    # waiting for goes through before any retry. The key has neither a lock nor a stored response, so commit_result
    # stores it, and the retry replays it.
    run_out = time_limits_run_out_on_demand(monkeypatch)
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    write_cancelled = asyncio.Event()
    finish = asyncio.Event()
    commits = []

    async def record_commit(info):
        commits.append((info.index, info.result))

    # The time limit for storing runs out once the write is in progress, never before.
    hooked.before['commit_result'] = ignoring_cancellation(write_cancelled, finish, then_complete=True, entered=run_out)
    hooked.after['commit_result'] = record_commit
    work = BlockingWork()
    cancel = ScopeCancel()
    app = build_work_app(hooked, work, endpoint='def', on_cache_error='release_lock')

    try:
        async with client_for(cancel.install(app)) as client:
            task = asyncio.create_task(send(client, 'late-write-first'))
            try:
                assert await asyncio.to_thread(work.started.wait, STEP_TIMEOUT)
                cancel.cancel(task)
            finally:
                work.release.set()
            await ended(task)
            await cancel.ended_cancelled(task)
            assert write_cancelled.is_set()
            assert inner._locks == {}  # the request released its lock; nothing is stored yet
            assert commits == []
            finish.set()
            await wait_for_abandoned_tasks()
            retry = await send(client, 'late-write-first')
    finally:
        run_out()
        finish.set()

    assert commits == [(1, True)]
    assert status(retry) == 'hit'
    assert retry.json() == {'call': 1}
    assert work.calls == 1


@pytest.mark.asyncio
async def test_heartbeat_stops_once_the_lock_is_settled_even_if_its_refresh_ignores_being_cancelled(monkeypatch):
    monkeypatch.setattr(decorator_module, '_CLEANUP_TIMEOUT', 0.05)
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    beating = asyncio.Event()
    finish = asyncio.Event()

    async def swallow_cancellation(info):
        if info.index == 2:  # the heartbeat's first refresh: the first one confirms the lease before the endpoint
            beating.set()
            while not finish.is_set():
                with contextlib.suppress(asyncio.CancelledError):
                    await finish.wait()

    hooked.before['refresh_lock'] = swallow_cancellation
    work = BlockingWork(fails=True)
    app = build_work_app(hooked, work, endpoint='def', lock_ttl=0.3)  # the heartbeat beats every 0.1 s

    try:
        async with client_for(app) as client:
            task = asyncio.create_task(send(client, 'stuck-beat'))
            try:
                await wait_for(beating)
            finally:
                work.release.set()
            await ended(task)
            assert task.result().status_code == 503
            beats = running_heartbeats()
            assert beats  # still in its refresh, which ignored being cancelled
            # Codex review, round 2, item 3: the request stopped waiting for it, but it is kept until it ends.
            assert set(beats) <= decorator_module._abandoned_tasks
    finally:
        finish.set()
    await asyncio.wait(beats, timeout=STEP_TIMEOUT)
    assert running_heartbeats() == []  # it did not go on refreshing the lock once its refresh returned
    await wait_for_abandoned_tasks()


# Codex review, item 6: a TimeoutError of the response itself is not mistaken for the time limit.
class TimingOutResponse(JSONResponse):
    def render(self, content) -> bytes:
        raise asyncio.TimeoutError('rendering failed')


@pytest.mark.asyncio
@pytest.mark.parametrize('source', CANCEL_SOURCES)
async def test_timeout_error_rendering_the_response_after_a_cancellation_is_kept_as_its_cause(caplog, source):
    caplog.set_level(logging.WARNING, logger='idemptx')
    inner = InMemoryBackend()
    work = BlockingWork()

    def pay(request: Request):
        return {'call': work()}

    app = FastAPI()
    install_test_handlers(app)
    app.add_api_route(
        '/pay', idempotent(storage_backend=inner)(pay), methods=['POST'], response_class=TimingOutResponse
    )
    leaving = []
    app.add_middleware(RecordLeaving, leaving=leaving)
    cancel = CANCEL_SOURCES[source]()

    async with client_for(cancel.install(app)) as client:
        task = asyncio.create_task(send(client, 'render-timeout'))
        try:
            assert await asyncio.to_thread(work.started.wait, STEP_TIMEOUT)
            cancel.cancel(task)
        finally:
            work.release.set()
        await ended(task)
        await cancel.ended_cancelled(task)
        assert running_heartbeats() == []

    [error] = leaving
    assert isinstance(error, asyncio.CancelledError)
    assert isinstance(error.__cause__, asyncio.TimeoutError)
    assert error.__cause__.args == ('rendering failed',)
    assert not logged(caplog, 'after its request was cancelled')
    assert inner._locks == {}  # nothing to store: the lock is released


# docs/advanced-usage.md says that only an endpoint that returns has its response stored.
@pytest.mark.asyncio
@pytest.mark.parametrize('source', ANYIO_CANCEL_SOURCES)
async def test_async_endpoint_awaiting_again_after_its_threadpool_work_is_interrupted_there(source):
    work = BlockingWork()

    async def pay(request: Request):
        call = await run_in_threadpool(work)
        await anyio.sleep(0)  # anyio delivers the cancellation here: the endpoint does not return
        return {'call': call}

    app = build_sync_app(InMemoryBackend(), pay)

    result = await cancel_while_work_runs(app, CANCEL_SOURCES[source](), work, 'awaits-again')

    assert status(result.retry_after) == 'new'
    assert result.retry_after.json() == {'call': 2}
    assert work.calls == 2


# Codex review, round 2, item 1: a sync backend call keeps its worker thread until it returns.
class GatedCommitBackend(InMemoryBackend):
    """Sync backend whose commit_result holds its worker thread until `release` is set, like a stalled Redis reply."""

    def __init__(self):
        super().__init__()
        self.release = threading.Event()
        self.guard = threading.Lock()
        self.writing = 0
        self.refreshes = Counter()

    def commit_result(self, key, value, ttl, token):
        with self.guard:
            self.writing += 1
        try:
            assert self.release.wait(STEP_TIMEOUT), 'the test never let the write through'
            return super().commit_result(key, value, ttl, token)
        finally:
            with self.guard:
                self.writing -= 1

    def refresh_lock(self, key, ttl, token):
        self.refreshes[key] += 1
        return super().refresh_lock(key, ttl, token)


@pytest.mark.asyncio
@pytest.mark.parametrize('source', CANCEL_SOURCES)
async def test_sync_write_that_its_request_stopped_waiting_for_keeps_its_thread_until_it_returns(monkeypatch, source):
    # Two requests stop waiting for their writes, stuck in their worker threads. Each write keeps its thread, so a third
    # backend call waits for one of them, and the second request's lock cleanup, which was still waiting for a thread
    # when its request stopped waiting for it, never starts.
    monkeypatch.setattr(decorator_module, '_BACKEND_THREAD_LIMIT', 2)
    run_out = time_limits_run_out_on_demand(monkeypatch)
    backend = GatedCommitBackend()
    limiter = decorator_module._backend_limiter()
    first, second = (decorator_module._storage_key('POST', '/pay', name) for name in ('first', 'second'))
    try:
        for writes, name in enumerate(('first', 'second'), start=1):
            work = BlockingWork()
            cancel = CANCEL_SOURCES[source]()
            async with client_for(cancel.install(build_work_app(backend, work, endpoint='def'))) as client:
                task = asyncio.create_task(send(client, name))
                try:
                    assert await asyncio.to_thread(work.started.wait, STEP_TIMEOUT)
                    cancel.cancel(task)
                finally:
                    work.release.set()
                # Each time limit runs out once the step it limits is under way, never before: the first request's
                # lock cleanup has all the time it needs to hold the lock.
                await wait_until(lambda: backend.writing == writes)  # its write is stuck in its thread
                assert not task.done()
                run_out()
                if name == 'second':
                    # Its lock cleanup waits for a thread, which the two stuck writes keep.
                    await wait_until(lambda: limiter.statistics().tasks_waiting == 1)
                    assert not task.done()
                    run_out()
                await ended(task)  # its write is still stuck: the request did not wait for it
                await cancel.ended_cancelled(task)
        await wait_for_abandoned_tasks()  # the requests' store and lock cleanup tasks
        assert limiter.borrowed_tokens == 2  # the two writes still have their threads
        assert backend.writing == 2

        third = asyncio.create_task(decorator_module._call_backend(backend, 'get', 'third'))
        await wait_until(lambda: limiter.statistics().tasks_waiting == 1)  # it waits for one of their threads
        assert not third.done()
        # Plain-function endpoints have a threadpool of their own, which the stuck writes leave alone.
        assert await anyio.to_thread.run_sync(threading.get_ident) != threading.get_ident()
    finally:
        run_out()
        backend.release.set()
    assert await asyncio.wait_for(third, STEP_TIMEOUT) is None
    await wait_until(lambda: limiter.borrowed_tokens == 0)  # the writes gave their threads back once they returned

    assert backend.refreshes == {first: 2, second: 1}  # confirming and holding; the second hold never started


@pytest.mark.asyncio
async def test_sync_backend_can_use_anyio_from_thread():
    # The calls of a sync backend run in anyio's worker threads: an application's own backend, or a credential provider
    # or a response callback that it gives redis-py, may run something on the event loop from there.
    class FromThreadBackend(InMemoryBackend):
        def get(self, key):
            loops.append(anyio.from_thread.run_sync(asyncio.get_running_loop))
            return super().get(key)

    loops = []
    async with client_for(build_app(FromThreadBackend(), Handler())) as client:
        assert status(await asyncio.wait_for(send(client, 'a'), STEP_TIMEOUT)) == 'new'
    assert loops and set(loops) == {asyncio.get_running_loop()}


@pytest.mark.asyncio
async def test_sync_call_keeps_its_thread_when_the_server_cancels_its_request(monkeypatch):
    monkeypatch.setattr(decorator_module, '_CLEANUP_TIMEOUT', 0.05)
    storage = StallingMemoryBackend(stall_key=decorator_module._storage_key('POST', '/pay', 'stalled'))
    try:
        async with client_for(build_app(storage, Handler())) as client:
            task = asyncio.create_task(send(client, 'stalled'))
            assert await asyncio.to_thread(storage.stalled.wait, STEP_TIMEOUT)
            await cancel_and_wait(task)  # the server's Task.cancel(): the request stops waiting for its read
        limiter = decorator_module._backend_limiter()
        assert limiter.borrowed_tokens == 1  # the read still has its thread
        assert limiter.statistics().tasks_waiting == 0
    finally:
        storage.resume.set()
    await wait_until(lambda: limiter.borrowed_tokens == 0)  # given back once the read returned
    await wait_for_abandoned_tasks()


@pytest.mark.asyncio
@pytest.mark.parametrize('source', CANCEL_SOURCES)
async def test_sync_call_still_waiting_for_a_thread_never_starts_once_its_request_is_cancelled(monkeypatch, source):
    monkeypatch.setattr(decorator_module, '_BACKEND_THREAD_LIMIT', 1)
    monkeypatch.setattr(decorator_module, '_CLEANUP_TIMEOUT', 0.05)
    stalled, queued = (decorator_module._storage_key('POST', '/pay', name) for name in ('stalled', 'queued'))
    storage = StallingMemoryBackend(stall_key=stalled)
    handler = Handler()
    cancel = CANCEL_SOURCES[source]()
    try:
        async with (
            client_for(build_app(storage, handler)) as other_client,
            client_for(cancel.install(build_app(storage, handler))) as client,
        ):
            holder = asyncio.create_task(send(other_client, 'stalled'))  # its read has the only thread
            assert await asyncio.to_thread(storage.stalled.wait, STEP_TIMEOUT)
            limiter = decorator_module._backend_limiter()
            task = asyncio.create_task(send(client, 'queued'))
            await wait_until(lambda: limiter.statistics().tasks_waiting == 1)  # its read waits for that thread
            cancel.cancel(task)
            await ended(task)
            await cancel.ended_cancelled(task)
            storage.resume.set()
            assert status(await asyncio.wait_for(holder, STEP_TIMEOUT)) == 'new'
    finally:
        storage.resume.set()
    await wait_for_abandoned_tasks()

    assert queued not in storage.gets  # the cancelled request's read never ran, not even once the thread was free
    assert limiter.borrowed_tokens == 0
    assert handler.calls == 1


@pytest.mark.asyncio
async def test_sync_call_that_has_its_thread_token_but_not_its_thread_yet_never_starts_once_dropped():
    # anyio.to_thread.run_sync stops waiting, natively cancelled, after it took the token and before its worker thread
    # started the call: the token is given back at once, and the thread finds the call dropped.
    limiter = decorator_module._BackendLimiter(1)
    calls = []
    call = decorator_module._BackendCall(lambda: calls.append('ran'), limiter)

    await call.__aenter__()
    assert limiter.borrowed_tokens == 1
    await call.__aexit__(asyncio.CancelledError, asyncio.CancelledError(), None)

    assert limiter.borrowed_tokens == 0
    assert await anyio.to_thread.run_sync(call.run) is None
    assert calls == []


# Codex review, round 3, items 1 and 2: on every supported anyio version, sync backend calls get their worker threads
# first come, first served, also when the calls waiting for one are cancelled as threads are freed.
class GatedReadBackend(InMemoryBackend):
    """
    Sync backend whose reads of keys that start with 'held' hold their worker thread until `release` is set. Records
    the keys of the reads that started, and the most reads that ran at once.
    """

    def __init__(self):
        super().__init__()
        self.release = threading.Event()
        self.guard = threading.Lock()
        self.started = []
        self.running = 0
        self.most_running = 0

    def get(self, key):
        with self.guard:
            self.started.append(key)
            self.running += 1
            self.most_running = max(self.most_running, self.running)
        try:
            if key.startswith('held'):
                assert self.release.wait(STEP_TIMEOUT), 'the test never let the read through'
            return super().get(key)
        finally:
            with self.guard:
                self.running -= 1


class BackendReads:
    """Reads of a sync backend through _call_backend, each in a task and an anyio cancel scope of its own."""

    def __init__(self, backend):
        self.backend = backend
        self.tasks = {}
        self.scopes = {}

    def start(self, key: str) -> asyncio.Task:
        async def read():
            with anyio.CancelScope() as scope:
                self.scopes[key] = scope
                return await decorator_module._call_backend(self.backend, 'get', key)

        self.tasks[key] = asyncio.create_task(read())
        return self.tasks[key]

    def cancel(self, key: str, source: str) -> None:
        """Cancels the read: natively ('task-cancel', as the server does) or through its scope ('cancel-scope')."""
        if source == 'task-cancel':
            self.tasks[key].cancel()
        else:
            self.scopes[key].cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize('order', ['cancelled-then-freed', 'freed-then-cancelled'])
@pytest.mark.parametrize('limit', [2, 40])
@pytest.mark.parametrize('source', ['task-cancel', 'cancel-scope'])
async def test_sync_calls_still_get_threads_when_the_calls_waiting_for_them_are_cancelled_as_they_are_freed(
    monkeypatch, source, limit, order
):
    # As many calls wait for a thread as there are threads, and each is cancelled in the iteration of the event loop in
    # which a thread is freed: before the thread is handed on, or once it was handed to it and before it runs again.
    # The thread goes on to the next call each time, so the call that waits behind them, and a later one, get one.
    monkeypatch.setattr(decorator_module, '_BACKEND_THREAD_LIMIT', limit)
    backend = GatedReadBackend()
    reads = BackendReads(backend)
    held = [reads.start(f'held-{i}') for i in range(limit)]
    await wait_until(lambda: len(backend.started) == limit)
    limiter = decorator_module._backend_limiter()
    cancelled = [f'cancelled-{i}' for i in range(limit)]
    for i, key in enumerate([*cancelled, 'survivor']):
        reads.start(key)
        await wait_until(lambda: limiter.statistics().tasks_waiting == i + 1)  # they wait in this order

    release = limiter.release
    to_cancel = list(cancelled)

    def release_as_the_waiting_calls_are_cancelled():
        if order == 'cancelled-then-freed':
            while to_cancel:
                reads.cancel(to_cancel.pop(0), source)
            release()
        else:
            release()  # hands the thread to the call that has waited longest
            if to_cancel:
                reads.cancel(to_cancel.pop(0), source)  # that call

    monkeypatch.setattr(limiter, 'release', release_as_the_waiting_calls_are_cancelled)
    backend.release.set()
    await asyncio.wait_for(asyncio.gather(*held), STEP_TIMEOUT)
    await asyncio.wait({reads.tasks[key] for key in cancelled}, timeout=STEP_TIMEOUT)
    assert await asyncio.wait_for(reads.tasks['survivor'], STEP_TIMEOUT) is None
    assert await asyncio.wait_for(reads.start('late'), STEP_TIMEOUT) is None

    assert backend.started[limit:] == ['survivor', 'late']  # none of the cancelled calls ran
    assert backend.most_running == limit
    await wait_until(lambda: limiter.borrowed_tokens == 0)
    assert limiter.statistics().tasks_waiting == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('limit', [2, 40])
async def test_sync_call_that_comes_as_a_thread_is_handed_to_a_waiting_call_waits_its_turn(monkeypatch, limit):
    # A call asks for a thread just as one is freed and handed to the call that waited for it, before that call runs
    # again: the thread stays that call's, and the new call waits, so no more calls run at once than there are threads.
    monkeypatch.setattr(decorator_module, '_BACKEND_THREAD_LIMIT', limit)
    backend = GatedReadBackend()
    reads = BackendReads(backend)
    held = [reads.start(f'held-{i}') for i in range(limit - 1)]
    await wait_until(lambda: len(backend.started) == limit - 1)
    limiter = decorator_module._backend_limiter()
    await limiter.acquire()  # the last thread, which the test frees below
    waited = reads.start('held-waited')
    await wait_until(lambda: limiter.statistics().tasks_waiting == 1)

    acquire = limiter.acquire
    handed_over = []

    async def acquire_as_a_thread_is_handed_over():
        if not handed_over:
            handed_over.append(True)
            limiter.release()  # the thread goes to 'held-waited', which has not run since
        await acquire()

    monkeypatch.setattr(limiter, 'acquire', acquire_as_a_thread_is_handed_over)
    newcomer = reads.start('newcomer')
    try:
        await wait_until(lambda: 'held-waited' in backend.started)
        await wait_until(lambda: limiter.statistics().tasks_waiting == 1)  # the new call waits for a thread
        assert limiter.borrowed_tokens == limit
        assert not newcomer.done()
    finally:
        backend.release.set()
    await asyncio.wait_for(asyncio.gather(*held, waited, newcomer), STEP_TIMEOUT)

    assert backend.started[-2:] == ['held-waited', 'newcomer']
    assert backend.most_running == limit
    await wait_until(lambda: limiter.borrowed_tokens == 0)


# Codex review, round 3, item 3: work that the request stops waiting for is stopped at once, so that a call that its
# worker thread was about to start never starts, whichever of the thread and the work's task goes on first.
class RecordingMemoryBackend(InMemoryBackend):
    """Sync backend that counts the calls of its lock and response methods."""

    def __init__(self):
        super().__init__()
        self.called = Counter()

    def commit_result(self, key, value, ttl, token):
        self.called['commit_result'] += 1
        return super().commit_result(key, value, ttl, token)

    def release_lock(self, key, token):
        self.called['release_lock'] += 1
        return super().release_lock(key, token)

    def refresh_lock(self, key, ttl, token):
        self.called['refresh_lock'] += 1
        return super().refresh_lock(key, ttl, token)


def pausing_backend_thread(monkeypatch, method: str) -> SimpleNamespace:
    """
    Pauses the first call of the sync backend method `method` in its worker thread, once anyio has handed it to the
    thread and before the call starts (see _BackendCall.run): `poised` is set then. The thread goes on once `go` is
    set, and sets `returned` when it is done with the call. `calls` holds the paused call.
    """
    pause = SimpleNamespace(poised=threading.Event(), go=threading.Event(), returned=threading.Event(), calls=[])
    run = decorator_module._BackendCall.run

    def run_once_let_go(call):
        if call.func.func.__name__ != method or pause.calls:
            return run(call)
        pause.calls.append(call)
        pause.poised.set()
        assert pause.go.wait(STEP_TIMEOUT), 'the test never let the thread go on'
        try:
            return run(call)
        finally:
            pause.returned.set()

    monkeypatch.setattr(decorator_module._BackendCall, 'run', run_once_let_go)
    return pause


def time_runs_out_once(monkeypatch, ready: threading.Event) -> None:
    """
    Makes the first time limit of a step that ends a request (see _wait_shielded) run out once `ready` is set, instead
    of after _CLEANUP_TIMEOUT seconds; the later ones are as usual.
    """
    wait_shielded = decorator_module._wait_shielded
    ran_out = []

    async def wait(task, timeout=None):
        if timeout is None or ran_out:
            return await wait_shielded(task, timeout)
        ran_out.append(True)
        with anyio.CancelScope(shield=True):
            await asyncio.to_thread(ready.wait, STEP_TIMEOUT)
        return await wait_shielded(task, 0)

    monkeypatch.setattr(decorator_module, '_wait_shielded', wait)


def once_given_up(monkeypatch, pause: SimpleNamespace, order: str) -> list:
    """
    Records the state of the paused call (see pausing_backend_thread) as the request stops waiting for the work that
    made it (see _abandon), and, for order 'thread-first', lets its thread go on before the work's task runs again.
    Returns the list of recorded states.
    """
    abandon = decorator_module._abandon
    states = []

    def abandon_then(work):
        abandon(work)
        states.append(pause.calls[0].state)
        if order == 'thread-first':
            pause.go.set()
            assert pause.returned.wait(STEP_TIMEOUT)  # blocks the event loop: the task cannot run meanwhile

    monkeypatch.setattr(decorator_module, '_abandon', abandon_then)
    return states


async def let_paused_thread_go(pause: SimpleNamespace) -> None:
    pause.go.set()
    assert await asyncio.to_thread(pause.returned.wait, STEP_TIMEOUT)


@pytest.mark.asyncio
@pytest.mark.parametrize('order', ['thread-first', 'task-first'])
@pytest.mark.parametrize('source', CANCEL_SOURCES)
async def test_write_that_its_thread_was_about_to_start_never_starts_once_its_request_stopped_waiting(
    monkeypatch, source, order
):
    backend = RecordingMemoryBackend()
    pause = pausing_backend_thread(monkeypatch, 'commit_result')
    time_runs_out_once(monkeypatch, pause.poised)  # as the write is about to start in its thread
    states = once_given_up(monkeypatch, pause, order)
    work = BlockingWork()
    cancel = CANCEL_SOURCES[source]()

    async with client_for(cancel.install(build_work_app(backend, work, endpoint='def'))) as client:
        task = asyncio.create_task(send(client, 'about-to-write'))
        try:
            assert await asyncio.to_thread(work.started.wait, STEP_TIMEOUT)
            cancel.cancel(task)
        finally:
            work.release.set()
        await ended(task)
        await cancel.ended_cancelled(task)
        await wait_for_abandoned_tasks()
        if order == 'task-first':
            await let_paused_thread_go(pause)
        retry = await send(client, 'about-to-write')

    assert states == ['dropped']  # at once, before the thread or the task went on
    assert backend.called['commit_result'] == 0
    assert retry.status_code == 409  # hold_lock: the lock is held until lock_ttl
    assert work.calls == 1
    assert decorator_module._backend_limiter().borrowed_tokens == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('order', ['thread-first', 'task-first'])
async def test_lock_release_that_its_thread_was_about_to_start_never_starts_once_its_request_stopped_waiting(
    monkeypatch, order
):
    backend = RecordingMemoryBackend()
    pause = pausing_backend_thread(monkeypatch, 'release_lock')
    time_runs_out_once(monkeypatch, pause.poised)  # as the release is about to start in its thread
    states = once_given_up(monkeypatch, pause, order)
    handler = Handler()
    handler.responses[1] = JSONResponse({'error': 'unavailable'}, status_code=503)  # not cached: the lock is released

    async with client_for(build_app(backend, handler)) as client:
        response = await send(client, 'about-to-release')
        await wait_for_abandoned_tasks()
        if order == 'task-first':
            await let_paused_thread_go(pause)
        retry = await send(client, 'about-to-release')

    assert response.status_code == 503
    assert states == ['dropped']
    assert backend.called['release_lock'] == 0
    assert retry.status_code == 409  # the lock was never released: it expires after lock_ttl
    assert handler.calls == 1
    assert decorator_module._backend_limiter().borrowed_tokens == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('order', ['thread-first', 'task-first'])
async def test_refresh_that_its_thread_was_about_to_start_never_starts_once_the_lock_is_settled(monkeypatch, order):
    backend = RecordingMemoryBackend()
    pause = pausing_backend_thread(monkeypatch, 'refresh_lock')
    lease = decorator_module._Lease(backend, 'settled', ttl=0.03)  # a refresh every 10 ms
    assert backend.acquire_lock('settled', ttl=60, token=lease.token)
    heartbeat = decorator_module._Detached(decorator_module._keep_lock_alive(lease), name='idemptx-heartbeat:settled')
    assert await asyncio.to_thread(pause.poised.wait, STEP_TIMEOUT)  # its first refresh is about to start
    stop = heartbeat.stop
    states = []

    def stop_then():
        stop()
        states.append(pause.calls[0].state)
        if order == 'thread-first':
            pause.go.set()
            assert pause.returned.wait(STEP_TIMEOUT)

    heartbeat.stop = stop_then
    await asyncio.wait_for(decorator_module._settle_lock(heartbeat, lease, 'release')(), STEP_TIMEOUT)
    if order == 'task-first':
        await let_paused_thread_go(pause)

    assert states == ['dropped']
    assert heartbeat.task.cancelled()
    assert backend.called == {'release_lock': 1}  # the refresh never started
    assert backend._locks == {}
    await wait_until(lambda: decorator_module._backend_limiter().borrowed_tokens == 0)


@pytest.mark.asyncio
async def test_stopped_work_that_goes_on_although_cancelled_calls_the_backend_no_more(monkeypatch, backend):
    called = []
    get = backend.get
    if inspect.iscoroutinefunction(get):

        async def recorded_get(key):
            called.append(key)
            return await get(key)

    else:

        def recorded_get(key):
            called.append(key)
            return get(key)

    monkeypatch.setattr(backend, 'get', recorded_get)
    waiting = asyncio.Event()

    async def swallows_its_cancellation():
        try:
            waiting.set()
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            pass  # goes on, as code that swallows a cancellation does
        return await decorator_module._call_backend(backend, 'get', 'after-stop')

    work = decorator_module._Detached(swallows_its_cancellation())
    await wait_for(waiting)
    work.stop()
    with pytest.raises(asyncio.CancelledError):
        await work.task
    assert called == []


# Codex review, round 4, item 2: the context of the task of a step holds nothing that holds the task, so the context,
# and what the request's context variables hold, is freed with the task, without the cycle collector.
@pytest.mark.asyncio
@pytest.mark.parametrize('step', ['lock-cleanup', 'heartbeat'])
async def test_finished_detached_work_frees_the_context_of_its_request_without_the_cycle_collector(step):
    request_data = contextvars.ContextVar('request_data')
    refs = []

    class RequestData:
        pass

    async def one_request():
        data = RequestData()
        token = request_data.set(data)
        refs.append(weakref.ref(data))
        try:
            if step == 'lock-cleanup':
                await decorator_module._run_cleanup(partial(asyncio.sleep, 0), None)
            else:
                lease = decorator_module._Lease(InMemoryBackend(), 'freed', ttl=60)
                heartbeat = decorator_module._Detached(decorator_module._keep_lock_alive(lease))
                await decorator_module._settle_lock(heartbeat, lease, 'none')()
        finally:
            request_data.reset(token)

    gc.collect()
    gc.disable()
    try:
        for _ in range(100):
            await one_request()
        alive = sum(ref() is not None for ref in refs)
    finally:
        gc.enable()
    assert alive == 0


# Codex review, round 2, item 2: a response whose rendering outlasts the time limit treats the lock as on_cache_error
# says, and is not stored once the request has stopped waiting for it.
def rendering_until(
    finish: asyncio.Event,
    rendering: asyncio.Event,
    *,
    ignores_cancellation: bool = False,
    entered: Callable[[], object] | None = None,
):
    """
    A render_response that renders the first response, then holds it until `finish` is set: a rendering that awaits.
    It sets `rendering` and calls `entered()`, if given, once the first rendering is in progress.
    """
    render = decorator_module.render_response

    async def slow_render(result, **kwargs):
        response = await render(result, **kwargs)
        if rendering.is_set():
            return response
        rendering.set()
        if entered is not None:
            entered()
        if not ignores_cancellation:
            await finish.wait()
        while not finish.is_set():
            with contextlib.suppress(asyncio.CancelledError):
                await finish.wait()
        return response

    return slow_render


@pytest.mark.asyncio
@pytest.mark.parametrize('on_cache_error', ['hold_lock', 'release_lock'])
@pytest.mark.parametrize('source', CANCEL_SOURCES)
async def test_response_still_rendered_when_the_request_stops_waiting_treats_the_lock_as_on_cache_error_says(
    monkeypatch, caplog, source, on_cache_error
):
    caplog.set_level(logging.WARNING, logger='idemptx')
    run_out = time_limits_run_out_on_demand(monkeypatch)
    finish, rendering = asyncio.Event(), asyncio.Event()
    # The time limit for storing runs out once the rendering is in progress, never before.
    monkeypatch.setattr(decorator_module, 'render_response', rendering_until(finish, rendering, entered=run_out))
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    work = BlockingWork()
    app = build_work_app(hooked, work, endpoint='def', on_cache_error=on_cache_error)

    try:
        result = await cancel_while_work_runs(app, CANCEL_SOURCES[source](), work, 'slow-render')
    finally:
        run_out()
        finish.set()
    await wait_for_abandoned_tasks()

    assert rendering.is_set()
    assert logged(caplog, 'after its request was cancelled; the request stopped waiting for it')
    if on_cache_error == 'hold_lock':
        assert is_in_progress(result.retry_after)
        assert hooked.counts['commit_result'] == 0
        assert work.calls == 1
    else:
        assert status(result.retry_after) == 'new'
        assert work.calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('source', CANCEL_SOURCES)
async def test_response_rendered_after_the_request_stopped_waiting_is_not_stored(monkeypatch, source):
    monkeypatch.setattr(decorator_module, '_CLEANUP_TIMEOUT', 0.05)
    finish, rendering = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(
        decorator_module, 'render_response', rendering_until(finish, rendering, ignores_cancellation=True)
    )
    inner = InMemoryBackend()
    hooked = HookedBackend(inner)
    work = BlockingWork()
    app = build_work_app(hooked, work, endpoint='def')

    try:
        result = await cancel_while_work_runs(app, CANCEL_SOURCES[source](), work, 'late-render')
    finally:
        finish.set()
    await wait_for_abandoned_tasks()  # the rendering has returned

    assert is_in_progress(result.retry_after)  # hold_lock: the request held the lock
    assert hooked.counts['commit_result'] == 0  # and the rendering that returned afterwards stored nothing
    assert len(inner._locks) == 1
    assert work.calls == 1


def capture_leases(monkeypatch, **lease_options) -> list:
    """Records every lease the decorator creates, constructed with `lease_options` added (e.g. a fake clock)."""
    leases = []

    class RecordedLease(decorator_module._Lease):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs, **lease_options)
            leases.append(self)

    monkeypatch.setattr(decorator_module, '_Lease', RecordedLease)
    return leases


def run_decorator_on_clock(monkeypatch, clock: FakeClock) -> list:
    """Makes the decorator measure all time (leases, wait deadlines) with `clock`; returns the leases it creates."""
    monkeypatch.setattr(decorator_module, 'time', SimpleNamespace(monotonic=clock))
    replay_or_acquire = partial(decorator_module._replay_or_acquire_lock, clock=clock)
    monkeypatch.setattr(decorator_module, '_replay_or_acquire_lock', replay_or_acquire)
    return capture_leases(monkeypatch, clock=clock)


@contextlib.asynccontextmanager
async def one_busy_endpoint_thread():
    """
    Shrinks Starlette's threadpool for plain-function endpoints to one worker thread and keeps that thread busy, so
    the next plain-function endpoint queues for it. Yields a namespace with the limiter and `free()`, which lets
    the queued endpoint have the thread.
    """
    limiter = anyio.to_thread.current_default_thread_limiter()
    total_tokens = limiter.total_tokens
    limiter.total_tokens = 1
    blocker = threading.Event()
    occupant = asyncio.create_task(anyio.to_thread.run_sync(blocker.wait, STEP_TIMEOUT))

    async def free() -> None:
        blocker.set()
        await occupant

    try:
        await wait_until(lambda: limiter.borrowed_tokens == 1)
        yield SimpleNamespace(limiter=limiter, free=free)
    finally:
        await free()
        limiter.total_tokens = total_tokens


async def run_queued_sync_endpoint_after_takeover(
    storage, b_state: str, lose_lease, *, lock_ttl: float
) -> SimpleNamespace:
    """
    Request A takes the lock and its plain-function endpoint queues for a worker thread. While it waits,
    `lose_lease()` makes A lose its lock, and request B (an async endpoint for the same key) takes the key and
    either keeps running (b_state='running') or stores its response ('stored'). Then A's endpoint gets the thread.
    """
    a_calls = []

    def pay(request: Request):
        a_calls.append(request)
        return {'worker': 'A'}

    handler_b = Handler()
    gate_b = handler_b.block(1) if b_state == 'running' else None
    app_a = build_sync_app(storage, pay, lock_ttl=lock_ttl)
    app_b = build_app(storage, handler_b, lock_ttl=lock_ttl)

    async with one_busy_endpoint_thread() as pool, client_for(app_a) as client_a, client_for(app_b) as client_b:
        task_a = asyncio.create_task(send(client_a, 'queued'))
        await wait_until(lambda: pool.limiter.statistics().tasks_waiting == 1)  # A holds the lock and waits
        await lose_lease()
        task_b = asyncio.create_task(send(client_b, 'queued'))
        if b_state == 'running':
            await wait_for(handler_b.started[1])
        else:
            await asyncio.wait_for(asyncio.shield(task_b), STEP_TIMEOUT)
        await pool.free()  # A's endpoint gets its worker thread
        resp_a = await asyncio.wait_for(task_a, STEP_TIMEOUT)
        if gate_b is not None:
            gate_b.set()
        resp_b = await asyncio.wait_for(task_b, STEP_TIMEOUT)
        replay = await send(client_a, 'queued')

    return SimpleNamespace(a_calls=a_calls, b_calls=handler_b.calls, resp_a=resp_a, resp_b=resp_b, replay=replay)


def assert_only_b_ran(result: SimpleNamespace, b_state: str) -> None:
    assert result.a_calls == []  # A's endpoint never started: only B's ran for this key
    assert result.b_calls == 1
    assert status(result.resp_b) == 'new'
    if b_state == 'running':
        assert is_in_progress(result.resp_a)
    else:
        assert status(result.resp_a) == 'hit'
        assert result.resp_a.json() == {'call': 1}
    assert status(result.replay) == 'hit'
    assert result.replay.json() == result.resp_b.json() == {'call': 1}


@pytest.mark.asyncio
@pytest.mark.parametrize('b_state', ['running', 'stored'])
async def test_queued_sync_endpoint_does_not_start_after_its_heartbeat_lost_the_lock(
    lock_backend, monkeypatch, b_state
):
    leases = capture_leases(monkeypatch)
    cache_key = decorator_module._storage_key('POST', '/pay', 'queued')

    async def lose_lease():
        await force_expire_lock(lock_backend, cache_key)
        await wait_until(lambda: leases[0].lost)  # A's own heartbeat finds that the lock is gone

    result = await run_queued_sync_endpoint_after_takeover(lock_backend, b_state, lose_lease, lock_ttl=0.3)

    assert_only_b_ran(result, b_state)


@pytest.mark.asyncio
@pytest.mark.parametrize('b_state', ['running', 'stored'])
async def test_queued_sync_endpoint_does_not_start_after_its_lease_ran_out(monkeypatch, b_state):
    clock = FakeClock()
    leases = run_decorator_on_clock(monkeypatch, clock)

    async def lose_lease():
        clock.advance(31)  # A's lease runs out, and so does its lock in the backend

    # With lock_ttl=30 no heartbeat beats during the test: only the lease's own clock says it ran out.
    storage = ClockedMemoryBackend(clock)
    result = await run_queued_sync_endpoint_after_takeover(storage, b_state, lose_lease, lock_ttl=30)

    assert not leases[0].lost

    assert_only_b_ran(result, b_state)


# --------------------------------------------------------------------------- 4. key namespaces and composition


@pytest.mark.asyncio
async def test_lock_and_cache_namespaces_do_not_collide(lock_backend):
    assert await resolve(lock_backend.acquire_lock('x', ttl=10, token='a')) is True
    assert await resolve(lock_backend.get('x:lock')) is None
    assert await resolve(lock_backend.get('x')) is None

    await resolve(lock_backend.set('x:lock', {'v': 1}, ttl=10))
    await resolve(lock_backend.set('x', {'v': 2}, ttl=10))
    assert await resolve(lock_backend.release_lock('x', token='a')) is True

    assert await resolve(lock_backend.get('x:lock')) == {'v': 1}
    assert await resolve(lock_backend.get('x')) == {'v': 2}


@pytest.mark.asyncio
async def test_colons_in_path_and_key_do_not_collide(backend):
    handler = Handler()
    app = build_app(backend, handler, paths=('/orders', '/orders:cancel'))

    async with client_for(app) as client:
        cancel = await send(client, 'k8', path='/orders:cancel')
        order = await send(client, 'cancel:k8', path='/orders')

    assert status(cancel) == 'new'
    assert status(order) == 'new'
    assert order.json() == {'call': 2}
    assert handler.calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('validate_signature', [True, False])
async def test_http_method_is_part_of_cache_key(backend, validate_signature):
    handler = Handler()
    app = build_app(backend, handler, methods=('POST', 'PUT'), validate_signature=validate_signature)

    async with client_for(app) as client:
        post = await send(client, 'same', method='POST')
        put = await send(client, 'same', method='PUT')

    assert status(post) == 'new'
    assert status(put) == 'new'
    assert put.json() == {'call': 2}


def test_storage_key_is_unambiguous_fixed_length_and_method_aware():
    storage_key = decorator_module._storage_key

    assert storage_key('POST', '/orders:cancel', 'k8') != storage_key('POST', '/orders', 'cancel:k8')
    assert storage_key('POST', '/a', 'k') != storage_key('PUT', '/a', 'k')
    assert storage_key('post', '/a', 'k') == storage_key('POST', '/a', 'k')
    assert re.fullmatch(r'[0-9a-f]{64}', storage_key('POST', '/a', 'x' * 10_000 + ':lock'))


@pytest.mark.asyncio
async def test_redis_keys_use_one_prefix_and_a_separate_lock_namespace():
    client = fakeredis.FakeRedis(decode_responses=True)
    handler = Handler()
    gate = handler.block(1)

    async with client_for(build_app(RedisBackend(client), handler)) as http:
        task = asyncio.create_task(send(http, 'layout'))
        await wait_for(handler.started[1])
        keys_while_running = set(client.keys('*'))
        gate.set()
        await task
    keys_after = set(client.keys('*'))

    digest = decorator_module._storage_key('POST', '/pay', 'layout')
    assert keys_while_running == {f'idempotency:lock:{{{digest}}}'}
    assert keys_after == {f'idempotency:cache:{{{digest}}}'}


# --------------------------------------------------------------------------- 5. waiting for an in-flight request


@pytest.mark.asyncio
async def test_waiter_takes_over_lock_released_without_cached_response(backend):
    hooked = HookedBackend(backend)
    b_waiting = asyncio.Event()

    async def note_refusal(info):
        if info.result is False:
            b_waiting.set()

    hooked.after['acquire_lock'] = note_refusal
    handler = Handler()
    gate_a = handler.block(1)
    handler.errors[1] = HTTPException(status_code=503)

    async with client_for(build_app(hooked, handler, wait_timeout=STEP_TIMEOUT)) as client:
        task_a = asyncio.create_task(send(client, 'handover'))
        await wait_for(handler.started[1])
        started = time.monotonic()
        task_b = asyncio.create_task(send(client, 'handover'))
        await wait_for(b_waiting)
        gate_a.set()
        resp_a = await task_a
        resp_b = await task_b
        elapsed = time.monotonic() - started

    assert resp_a.status_code == 503
    assert status(resp_b) == 'new'
    assert resp_b.json() == {'call': 2}
    assert elapsed < STEP_TIMEOUT


@pytest.mark.asyncio
async def test_waiter_replays_response_cached_while_waiting(backend):
    hooked = HookedBackend(backend)
    b_waiting = asyncio.Event()

    async def note_refusal(info):
        if info.result is False:
            b_waiting.set()

    hooked.after['acquire_lock'] = note_refusal
    handler = Handler()
    gate = handler.block(1)

    async with client_for(build_app(hooked, handler, wait_timeout=STEP_TIMEOUT)) as client:
        task_a = asyncio.create_task(send(client, 'replay'))
        await wait_for(handler.started[1])
        task_b = asyncio.create_task(send(client, 'replay'))
        await wait_for(b_waiting)
        gate.set()
        resp_a, resp_b = await asyncio.gather(task_a, task_b)

    assert status(resp_a) == 'new'
    assert status(resp_b) == 'hit'
    assert resp_b.json() == {'call': 1}
    assert handler.calls == 1


@pytest.mark.asyncio
async def test_wait_deadline_includes_backend_latency():
    clock = FakeClock(start=0.0)
    get_latency = 0.15
    timeout = 0.3
    inner = InMemoryBackend()
    assert inner.acquire_lock('k', ttl=60, token='holder')
    hooked = HookedBackend(inner)
    slept = []

    async def slow_get(info):
        clock.advance(get_latency)

    async def fake_sleep(seconds):
        slept.append(seconds)
        clock.advance(seconds)

    hooked.before['get'] = slow_get

    with pytest.raises(RequestInProgressException):
        await decorator_module._replay_or_acquire_lock(
            hooked, 'k', 'me', 60, 'sig', validate=True, timeout=timeout, interval=0.1, clock=clock, sleep=fake_sleep
        )

    assert clock.now <= timeout + get_latency + 1e-9  # overshoots the deadline by at most one backend call
    assert sum(slept) <= timeout
    assert hooked.counts['get'] == 2


@pytest.mark.asyncio
async def test_wait_loop_does_not_claim_lock_after_deadline():
    clock = FakeClock(start=0.0)
    inner = ClockedMemoryBackend(clock)
    assert inner.acquire_lock('k', ttl=1, token='holder')
    hooked = HookedBackend(inner)

    async def oversleep(seconds):
        clock.advance(10)  # the event loop was late: the deadline and the holder's lock both passed meanwhile

    with pytest.raises(RequestInProgressException):
        await decorator_module._replay_or_acquire_lock(
            hooked, 'k', 'waiter', 30, 'sig', validate=True, timeout=0.1, clock=clock, sleep=oversleep
        )

    assert hooked.counts['acquire_lock'] == 1
    assert hooked.counts['get'] == 2  # a late round may still replay a cached response
    assert inner.release_lock('k', token='waiter') is False


@pytest.mark.asyncio
async def test_wait_loop_does_not_claim_lock_when_lookup_exhausts_deadline():
    clock = FakeClock(start=0.0)
    inner = ClockedMemoryBackend(clock)
    assert inner.acquire_lock('k', ttl=0.05, token='holder')
    hooked = HookedBackend(inner)

    async def slow_second_lookup(info):
        if info.index == 2:
            clock.advance(1)  # the lookup returns after the deadline, when the holder's lock is gone

    async def no_sleep(seconds):
        clock.advance(seconds)

    hooked.before['get'] = slow_second_lookup

    with pytest.raises(RequestInProgressException):
        await decorator_module._replay_or_acquire_lock(
            hooked, 'k', 'waiter', 30, 'sig', validate=True, timeout=0.3, interval=0.1, clock=clock, sleep=no_sleep
        )

    assert hooked.counts['acquire_lock'] == 1
    assert inner.release_lock('k', token='waiter') is False


@pytest.mark.asyncio
async def test_zero_wait_timeout_still_tries_the_lock_once():
    clock = FakeClock(start=0.0)
    hooked = HookedBackend(ClockedMemoryBackend(clock))

    result = await decorator_module._replay_or_acquire_lock(
        hooked, 'k', 'me', 30, 'sig', validate=True, timeout=0, clock=clock, sleep=asyncio.sleep
    )

    assert result is None
    assert hooked.counts['acquire_lock'] == 1


@pytest.mark.asyncio
async def test_claiming_again_after_the_deadline_replays_but_never_takes_the_lock():
    clock = FakeClock(start=0.0)
    hooked = HookedBackend(ClockedMemoryBackend(clock))

    with pytest.raises(RequestInProgressException):  # nobody holds the key, but the wait is over
        await decorator_module._replay_or_acquire_lock(
            hooked, 'k', 'me', 30, None, validate=False, timeout=0, clock=clock, sleep=asyncio.sleep, reclaim=True
        )
    assert hooked.counts['acquire_lock'] == 0

    hooked.inner.set('k', dump_response(JSONResponse({'call': 1}), None), ttl=60)
    replay = await decorator_module._replay_or_acquire_lock(
        hooked, 'k', 'me', 30, None, validate=False, timeout=0, clock=clock, sleep=asyncio.sleep, reclaim=True
    )
    assert status(replay) == 'hit'
    assert json.loads(replay.body) == {'call': 1}
    assert hooked.counts['acquire_lock'] == 0


# --------------------------------------------------------------------------- 6. release failures


async def _release_fails(info):
    raise RuntimeError('release failed')


@pytest.mark.asyncio
async def test_release_failure_does_not_mask_handler_exception(backend, caplog):
    caplog.set_level(logging.WARNING, logger='idemptx')
    hooked = HookedBackend(backend)
    hooked.before['release_lock'] = _release_fails
    handler = Handler()
    handler.errors[1] = ValueError('boom')

    async with client_for(build_app(hooked, handler)) as client:
        with pytest.raises(ValueError, match='boom'):
            await send(client, 'masked')

    assert logged(caplog, 'Failed to release idempotency lock', with_traceback=True)


@pytest.mark.asyncio
async def test_release_failure_does_not_mask_successful_response(backend, caplog):
    caplog.set_level(logging.WARNING, logger='idemptx')
    hooked = HookedBackend(backend)
    hooked.before['release_lock'] = _release_fails
    handler = Handler()
    # A 5xx is not cached (cache_status_codes), so the lock is released rather than committed.
    handler.responses[1] = JSONResponse({'call': 1}, status_code=503)

    async with client_for(build_app(hooked, handler)) as client:
        resp = await send(client, 'masked')

    assert resp.status_code == 503
    assert status(resp) == 'new'
    assert logged(caplog, 'Failed to release idempotency lock', with_traceback=True)


# --------------------------------------------------------------------------- 7. Redis-specific behaviour


@pytest.mark.asyncio
async def test_real_redis_runs_lua_scripts(redis_server_url):
    client = aioredis.Redis.from_url(redis_server_url)
    storage = AsyncRedisBackend(client, prefix=f'idemptx-test:{uuid.uuid4().hex}:')
    try:
        assert await storage.acquire_lock('k', ttl=10, token='a') is True
        assert await storage.refresh_lock('k', ttl=20, token='a') is True
        assert 10_000 < await client.pttl(storage._lock_key('k')) <= 20_000
        assert await storage.release_lock('k', token='b') is False
        assert await storage.release_lock('k', token='a') is True
        assert storage._scripting_supported is True
    finally:
        await aclose_client(client)


UNKNOWN_EVALSHA = "unknown command 'evalsha', with args beginning with: "


def without_lua(storage):
    """Make every lock script fail the way a server without scripting does, whatever fakeredis supports."""
    calls = []

    def unsupported(keys, args):
        calls.append(keys)
        raise redis.ResponseError(UNKNOWN_EVALSHA)

    async def unsupported_async(keys, args):
        return unsupported(keys, args)

    script = unsupported_async if isinstance(storage, AsyncRedisBackend) else unsupported
    storage._release_script = storage._refresh_script = storage._commit_script = script
    return calls


def test_redis_backend_falls_back_to_watch_when_server_has_no_lua(caplog):
    caplog.set_level(logging.WARNING, logger='idemptx')
    storage = RedisBackend(fakeredis.FakeRedis())
    script_calls = without_lua(storage)

    assert storage.acquire_lock('k', ttl=10, token='a') is True
    assert storage.refresh_lock('k', ttl=10, token='a') is True
    assert storage.release_lock('k', token='b') is False
    assert storage.commit_result('k', {'v': 1}, ttl=10, token='a') is True
    assert storage.get('k') == {'v': 1}
    assert storage.acquire_lock('k', ttl=10, token='c') is True  # the commit released the lock
    assert storage.release_lock('k', token='c') is True

    assert storage._scripting_supported is False
    assert len(script_calls) == 1  # scripting is not retried once the server rejected it
    assert sum('Lua scripting' in r.getMessage() for r in caplog.records) == 1


@pytest.mark.asyncio
async def test_async_redis_backend_falls_back_to_watch_when_server_has_no_lua(caplog):
    caplog.set_level(logging.WARNING, logger='idemptx')
    storage = AsyncRedisBackend(fakeredis.aioredis.FakeRedis())
    script_calls = without_lua(storage)

    assert await storage.acquire_lock('k', ttl=10, token='a') is True
    assert await storage.refresh_lock('k', ttl=10, token='a') is True
    assert await storage.release_lock('k', token='b') is False
    assert await storage.commit_result('k', {'v': 1}, ttl=10, token='a') is True
    assert await storage.get('k') == {'v': 1}
    assert await storage.acquire_lock('k', ttl=10, token='c') is True
    assert await storage.release_lock('k', token='c') is True

    assert storage._scripting_supported is False
    assert len(script_calls) == 1
    assert sum('Lua scripting' in r.getMessage() for r in caplog.records) == 1


# Errors a server with Lua can answer a script with. Only a server without scripting falls back to WATCH/MULTI: an ACL
# that denies scripting (NOPERM) is a configuration to report, not to work around.
UNEXPECTED_SCRIPT_ERRORS = {
    'WRONGTYPE': (redis.ResponseError, 'WRONGTYPE Operation against a key holding the wrong kind of value'),
    'NOPERM': (redis.exceptions.NoPermissionError, "User app has no permissions to run the 'evalsha' command"),
}


@pytest.mark.parametrize('error', UNEXPECTED_SCRIPT_ERRORS)
def test_redis_backend_propagates_unexpected_script_errors(error):
    error_class, message = UNEXPECTED_SCRIPT_ERRORS[error]
    storage = RedisBackend(fakeredis.FakeRedis())

    def failing(keys, args):
        raise error_class(message)

    storage._release_script = failing
    with pytest.raises(error_class, match=re.escape(message)):
        storage.release_lock('k', token='a')
    assert storage._scripting_supported is True


@pytest.mark.asyncio
@pytest.mark.parametrize('error', UNEXPECTED_SCRIPT_ERRORS)
async def test_async_redis_backend_propagates_unexpected_script_errors(error):
    error_class, message = UNEXPECTED_SCRIPT_ERRORS[error]
    storage = AsyncRedisBackend(fakeredis.aioredis.FakeRedis())

    async def failing(keys, args):
        raise error_class(message)

    storage._release_script = failing
    with pytest.raises(error_class, match=re.escape(message)):
        await storage.release_lock('k', token='a')
    assert storage._scripting_supported is True


WATCH_OPERATIONS = {
    'release': lambda storage: storage.release_lock('k', token='a'),
    'refresh': lambda storage: storage.refresh_lock('k', ttl=10, token='a'),
    'commit': lambda storage: storage.commit_result('k', {'v': 1}, ttl=10, token='a'),
}


@pytest.mark.parametrize('operation', WATCH_OPERATIONS)
@pytest.mark.parametrize('rewritten_token', ['a', 'b'])
def test_watch_fallback_rechecks_owner_when_lock_changes_mid_transaction(monkeypatch, operation, rewritten_token):
    client = fakeredis.FakeRedis()
    storage = RedisBackend(client)
    storage._scripting_supported = False
    assert storage.acquire_lock('k', ttl=10, token='a') is True
    lock_key = storage._lock_key('k')
    make_pipeline = client.pipeline
    interfered = []

    def pipeline_with_interference(*args, **kwargs):
        pipe = make_pipeline(*args, **kwargs)
        watched_get = pipe.get

        def get(key):
            value = watched_get(key)
            if not interfered:  # someone rewrites the lock between WATCH and EXEC, aborting the transaction
                interfered.append(key)
                client.set(lock_key, rewritten_token, px=10_000)
            return value

        pipe.get = get
        return pipe

    monkeypatch.setattr(client, 'pipeline', pipeline_with_interference)

    assert WATCH_OPERATIONS[operation](storage) is (rewritten_token == 'a')
    assert interfered == [lock_key]
    if rewritten_token == 'b':  # the new owner's lock and (absent) result are left alone
        assert client.get(lock_key) == b'b'
        assert client.get(storage._key('k')) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', WATCH_OPERATIONS)
@pytest.mark.parametrize('rewritten_token', ['a', 'b'])
async def test_async_watch_fallback_rechecks_owner_when_lock_changes_mid_transaction(
    monkeypatch, operation, rewritten_token
):
    client = fakeredis.aioredis.FakeRedis()
    storage = AsyncRedisBackend(client)
    storage._scripting_supported = False
    assert await storage.acquire_lock('k', ttl=10, token='a') is True
    lock_key = storage._lock_key('k')
    make_pipeline = client.pipeline
    interfered = []

    def pipeline_with_interference(*args, **kwargs):
        pipe = make_pipeline(*args, **kwargs)
        watched_get = pipe.get

        async def get(key):
            value = await watched_get(key)
            if not interfered:  # someone rewrites the lock between WATCH and EXEC, aborting the transaction
                interfered.append(key)
                await client.set(lock_key, rewritten_token, px=10_000)
            return value

        pipe.get = get
        return pipe

    monkeypatch.setattr(client, 'pipeline', pipeline_with_interference)

    assert await WATCH_OPERATIONS[operation](storage) is (rewritten_token == 'a')
    assert interfered == [lock_key]
    if rewritten_token == 'b':
        assert await client.get(lock_key) == b'b'
        assert await client.get(storage._key('k')) is None


REAL_REDIS_KINDS = ['real-redis', 'real-redis-async']


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
async def test_lock_scripts_are_loaded_again_after_script_flush(request, kind):
    """After SCRIPT FLUSH (or a restart), EVALSHA answers NOSCRIPT and the client loads the script again."""
    async with backend_of_kind(request, kind) as storage:
        shas = [script.sha for script in (storage._release_script, storage._refresh_script, storage._commit_script)]
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        assert await resolve(storage.refresh_lock('k', ttl=10, token='a')) is True

        # This empties the script cache of the whole server: any other client of it loads its scripts again too.
        await resolve(storage.redis.script_flush())
        assert not any(await resolve(storage.redis.script_exists(*shas)))

        assert await resolve(storage.refresh_lock('k', ttl=20, token='a')) is True
        assert await resolve(storage.commit_result('k', {'v': 1}, ttl=10, token='a')) is True
        assert await resolve(storage.acquire_lock('k', ttl=10, token='b')) is True
        assert await resolve(storage.release_lock('k', token='b')) is True

        assert all(await resolve(storage.redis.script_exists(*shas)))
        assert await resolve(storage.get('k')) == {'v': 1}
        assert storage._scripting_supported is True


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
@pytest.mark.parametrize('operation', WATCH_OPERATIONS)
async def test_error_inside_a_lock_script_raises_instead_of_falling_back_to_watch(request, kind, operation):
    async with backend_of_kind(request, kind) as storage:
        lock_key = storage._lock_key('k')
        await resolve(storage.redis.hset(lock_key, 'owner', 'a'))  # not a string: the script's GET fails

        with pytest.raises(redis.ResponseError, match='WRONGTYPE'):
            await resolve(WATCH_OPERATIONS[operation](storage))

        assert storage._scripting_supported is True
        assert await resolve(storage.redis.hgetall(lock_key)) == {b'owner': b'a'}


@contextlib.contextmanager
def redis_acl_user(server_url: str, *rules: str):
    """The URL of a new ACL user of the test server with only the given ACL rules. The user is deleted afterwards."""
    username, password = f'idemptx-test-{uuid.uuid4().hex}', uuid.uuid4().hex
    admin = redis.Redis.from_url(server_url)
    try:
        admin.execute_command('ACL', 'SETUSER', username, 'on', f'>{password}', *rules)
        url = urllib.parse.urlsplit(server_url)
        host = f'[{url.hostname}]' if ':' in url.hostname else url.hostname
        yield url._replace(netloc=f'{username}:{password}@{host}:{url.port or 6379}').geturl()
    finally:
        admin.execute_command('ACL', 'DELUSER', username)
        close_client(admin)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
async def test_lock_scripts_denied_by_acl_raise_instead_of_falling_back_to_watch(request, redis_server_url, kind):
    # A user that may run every command but the scripting ones, as on a managed Redis whose ACL disallows Lua.
    with redis_acl_user(redis_server_url, '~*', '&*', '+@all', '-@scripting') as user_url:
        async with backend_of_kind(request, kind, url=user_url) as storage:
            assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True

            for operation in WATCH_OPERATIONS.values():
                with pytest.raises(redis.exceptions.NoPermissionError):
                    await resolve(operation(storage))

            assert storage._scripting_supported is True
            assert await resolve(storage.redis.get(storage._lock_key('k'))) == b'a'  # neither released nor committed
            assert await resolve(storage.get('k')) is None


# The permissions docs/redis-compatibility.md lists under "ACL permissions", besides the key pattern: the commands the
# backends run, directly or inside their Lua scripts (Redis checks those against the user's ACL too), on each path.
DOCUMENTED_ACL_RULES = {
    'lua': ('+get', '+set', '+del', '+pexpire', '+exists', '+evalsha', '+script|load'),
    'watch-fallback': ('+get', '+set', '+del', '+pexpire', '+exists', '+watch', '+multi', '+exec', '+unwatch'),
}


# Where it lists them: the rules of its `ACL SETUSER` example, and the permissions the WATCH/MULTI fallback needs "in
# place of" the scripting ones.
DOCS_ACL_SETUSER = re.compile(r'^ *ACL SETUSER \S+ (.*)$', re.MULTILINE)
DOCS_ACL_FALLBACK = re.compile(r'needs\s+`([^`]*)`\s+in\s+place\s+of\s+`([^`]*)`')


def test_docs_list_the_acl_permissions_that_are_tested():
    """docs/redis-compatibility.md lists exactly the tested permissions: none missing and none extra, in any order."""
    documented = (Path(__file__).resolve().parents[1] / 'docs' / 'redis-compatibility.md').read_text(encoding='utf-8')
    lua, fallback = set(DOCUMENTED_ACL_RULES['lua']), set(DOCUMENTED_ACL_RULES['watch-fallback'])

    examples = DOCS_ACL_SETUSER.findall(documented)
    assert len(examples) == 1, examples
    rules = examples[0].split()
    assert 'on' in rules
    default_prefix = inspect.signature(RedisBackend).parameters['prefix'].default
    assert [rule for rule in rules if rule.startswith('~')] == [f'~{default_prefix}*']
    assert {rule for rule in rules if rule != 'on' and not rule.startswith(('>', '~'))} == lua

    replacements = DOCS_ACL_FALLBACK.findall(documented)
    assert len(replacements) == 1, replacements
    added, replaced = (set(listed.split()) for listed in replacements[0])
    assert (added, replaced) == (fallback - lua, lua - fallback)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
@pytest.mark.parametrize('path', DOCUMENTED_ACL_RULES)
async def test_documented_acl_permissions_allow_every_backend_operation(request, redis_server_url, kind, path):
    """A Redis user with only the documented permissions can take every branch of every backend operation."""
    prefix = f'idemptx-test:{uuid.uuid4().hex}:'
    rules = [f'~{prefix}*', *DOCUMENTED_ACL_RULES[path]]
    if urllib.parse.urlsplit(redis_server_url).path.strip('/') not in ('', '0'):
        rules.append('+select')  # redis-py selects a database other than 0 when it connects, as the docs say
    with redis_acl_user(redis_server_url, *rules) as user_url:
        async with backend_of_kind(request, kind, url=user_url, prefix=prefix) as storage:
            if path == 'lua':
                # Empty the script cache, so that the first script call answers NOSCRIPT and SCRIPT LOAD runs too. This
                # affects the whole server, as in test_lock_scripts_are_loaded_again_after_script_flush.
                admin = redis.Redis.from_url(redis_server_url)
                try:
                    admin.script_flush()
                finally:
                    close_client(admin)
            else:
                storage._scripting_supported = False  # as on a server without Lua scripting

            steps = [
                ('get, nothing stored', lambda: storage.get('k'), None),
                ('acquire', lambda: storage.acquire_lock('k', ttl=10, token='a'), True),
                ('acquire, same token', lambda: storage.acquire_lock('k', ttl=10, token='a'), True),
                ('acquire, other token', lambda: storage.acquire_lock('k', ttl=10, token='b'), False),
                ('refresh', lambda: storage.refresh_lock('k', ttl=10, token='a'), True),
                ('refresh, other token', lambda: storage.refresh_lock('k', ttl=10, token='b'), False),
                ('commit, other token', lambda: storage.commit_result('k', {'v': 0}, ttl=10, token='b'), False),
                ('commit', lambda: storage.commit_result('k', {'v': 1}, ttl=10, token='a'), True),
                ('get', lambda: storage.get('k'), {'v': 1}),
                ('commit, response stored', lambda: storage.commit_result('k', {'v': 2}, ttl=10, token='a'), False),
                ('acquire another key', lambda: storage.acquire_lock('k2', ttl=10, token='c'), True),
                ('release, other token', lambda: storage.release_lock('k2', token='d'), False),
                ('release', lambda: storage.release_lock('k2', token='c'), True),
                ('commit, no lock', lambda: storage.commit_result('k3', {'v': 3}, ttl=10, token='e'), True),
            ]
            results = {name: await resolve(step()) for name, step, _ in steps}

            assert results == {name: expected for name, _, expected in steps}
            assert storage._scripting_supported is (path == 'lua')


# --------------------------------------------------------------------------- the WATCH fallback keeps its connection

# A WATCH belongs to the connection it was sent on. When that connection is dropped, by the application resetting the
# client's pool say, redis-py connects again at the next command without saying so, and a transaction sent on the new
# connection runs without the WATCH. fakeredis keeps the WATCH of each of its connections as Redis does, so it shows
# the same.
WATCH_FALLBACK_KINDS = ['fakeredis', 'fakeredis-async', *REAL_REDIS_KINDS]


@contextlib.asynccontextmanager
async def watch_fallback_backend(request, kind: str, **client_options):
    """A Redis backend of `kind` whose lock uses the WATCH/MULTI fallback, as on a server without Lua scripting."""
    async with backend_of_kind(request, kind, **client_options) as storage:
        storage._scripting_supported = False
        yield storage


def record_watch_connections(storage) -> list:
    """Make the lock's WATCH/MULTI transactions on `storage` record the connection of each WATCH, in a list."""
    make_pipeline = storage.redis.pipeline
    connections = []

    def pipeline(*args, **kwargs):
        pipe = make_pipeline(*args, **kwargs)
        watch = pipe.watch

        if isinstance(storage, AsyncRedisBackend):

            async def recorded(*names):
                reply = await watch(*names)
                connections.append(pipe.connection)
                return reply

        else:

            def recorded(*names):
                reply = watch(*names)
                connections.append(pipe.connection)
                return reply

        pipe.watch = recorded
        return pipe

    storage.redis.pipeline = pipeline
    return connections


def drop_connections_during_watch(storage, *, drop_at: str, change: Callable | None = None) -> list:
    """
    Make the first WATCH/MULTI transaction of the lock on `storage` lose its connection, as when the application calls
    `disconnect()` on the client's pool while a request is in that transaction: every connection of the pool, those in
    use included, is dropped right after the first WATCH (drop_at='watch') or right before the first MULTI ... EXEC is
    sent, after the reads it compares (drop_at='exec'). `change(client)`, if given, then changes what the transaction
    compared, right before the first MULTI ... EXEC is sent, through another connection of the client, as another
    request would.

    Returns the list of what happened, in order: 'watch' for each WATCH sent, 'drop' and 'change'.
    """
    make_pipeline = storage.redis.pipeline
    events = []

    def due(point: str) -> list:
        """What to do at `point` ('watch' after a WATCH, 'exec' before a MULTI ... EXEC): each thing once only."""
        actions = []
        if point == drop_at and 'drop' not in events:
            events.append('drop')
            actions.append(storage.redis.connection_pool.disconnect)
        if point == 'exec' and change is not None and 'change' not in events:
            events.append('change')
            actions.append(partial(change, storage.redis))
        return actions

    def pipeline(*args, **kwargs):
        pipe = make_pipeline(*args, **kwargs)
        hook = _hook_async_pipeline if isinstance(storage, AsyncRedisBackend) else _hook_pipeline
        hook(pipe, events, due)
        return pipe

    storage.redis.pipeline = pipeline
    return events


def _hook_pipeline(pipe, events: list, due: Callable) -> None:
    watch, execute = pipe.watch, pipe.execute

    def watch_then(*names):
        reply = watch(*names)
        events.append('watch')
        for action in due('watch'):
            action()
        return reply

    def execute_after(*args, **kwargs):
        for action in due('exec'):
            action()
        return execute(*args, **kwargs)

    pipe.watch, pipe.execute = watch_then, execute_after


def _hook_async_pipeline(pipe, events: list, due: Callable) -> None:
    watch, execute = pipe.watch, pipe.execute

    async def watch_then(*names):
        reply = await watch(*names)
        events.append('watch')
        for action in due('watch'):
            await resolve(action())
        return reply

    async def execute_after(*args, **kwargs):
        for action in due('exec'):
            await resolve(action())
        return await execute(*args, **kwargs)

    pipe.watch, pipe.execute = watch_then, execute_after


def hand_lock_on(storage, ttl_ms: int = 10_000) -> Callable:
    """A `change` that hands the lock on `k` to another request, as when its lease lapsed and another one took it."""
    return lambda client: client.set(storage._lock_key('k'), 'b', px=ttl_ms)


def store_newer_response(storage) -> Callable:
    """A `change` that stores the response of another request for `k`."""
    return lambda client: client.set(storage._key('k'), storage._encode({'v': 'newer'}), px=10_000)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
async def test_release_never_deletes_a_lock_handed_on_while_its_connection_was_replaced(request, kind):
    async with watch_fallback_backend(request, kind) as storage:
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        events = drop_connections_during_watch(storage, drop_at='exec', change=hand_lock_on(storage))

        assert await resolve(storage.release_lock('k', token='a')) is False

        # The transaction was not sent on the new connection: the lock was read again, and found to be another's.
        assert events == ['watch', 'drop', 'change', 'watch']
        assert await resolve(storage.redis.get(storage._lock_key('k'))) == b'b'


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
async def test_refresh_never_extends_a_lock_handed_on_while_its_connection_was_replaced(request, kind):
    async with watch_fallback_backend(request, kind) as storage:
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        events = drop_connections_during_watch(storage, drop_at='exec', change=hand_lock_on(storage, ttl_ms=5_000))

        assert await resolve(storage.refresh_lock('k', ttl=60, token='a')) is False

        assert events == ['watch', 'drop', 'change', 'watch']
        assert await resolve(storage.redis.get(storage._lock_key('k'))) == b'b'
        assert await resolve(storage.redis.pttl(storage._lock_key('k'))) <= 5_000


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
async def test_commit_never_deletes_a_lock_handed_on_while_its_connection_was_replaced(request, kind):
    async with watch_fallback_backend(request, kind) as storage:
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        events = drop_connections_during_watch(storage, drop_at='exec', change=hand_lock_on(storage))

        assert await resolve(storage.commit_result('k', {'v': 'stale'}, ttl=10, token='a')) is False

        assert events == ['watch', 'drop', 'change', 'watch']
        assert await resolve(storage.redis.get(storage._lock_key('k'))) == b'b'
        assert await resolve(storage.get('k')) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
async def test_commit_never_overwrites_a_response_stored_while_its_connection_was_replaced(request, kind):
    async with watch_fallback_backend(request, kind) as storage:
        # The lease lapsed and nobody claimed the key: the response is stored only if no other one is by then.
        events = drop_connections_during_watch(storage, drop_at='exec', change=store_newer_response(storage))

        assert await resolve(storage.commit_result('k', {'v': 'stale'}, ttl=10, token='a')) is False

        assert events == ['watch', 'drop', 'change', 'watch']
        assert await resolve(storage.get('k')) == {'v': 'newer'}


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
async def test_watch_fallback_reads_again_when_its_connection_is_replaced_before_the_read(request, kind):
    """A connection replaced between the WATCH and the read: the read and what follows never run without the WATCH."""
    async with watch_fallback_backend(request, kind) as storage:
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        events = drop_connections_during_watch(storage, drop_at='watch', change=hand_lock_on(storage))

        assert await resolve(storage.release_lock('k', token='a')) is False

        # The first read found the connection replaced and started again. The second attempt's WATCH saw the change
        # (EXEC answered that a watched key changed), and the third read the lock as another's.
        assert events == ['watch', 'drop', 'watch', 'change', 'watch']
        assert await resolve(storage.redis.get(storage._lock_key('k'))) == b'b'


# Each lock operation of the WATCH/MULTI fallback, on a state that nothing changes while its connection is replaced:
# what it leaves, and that it still succeeds.
UNCHANGED_STATE_OPERATIONS = {
    'release': (True, lambda storage: storage.release_lock('k', token='a')),
    'refresh': (True, lambda storage: storage.refresh_lock('k', ttl=60, token='a')),
    'commit': (True, lambda storage: storage.commit_result('k', {'v': 1}, ttl=10, token='a')),
    'commit-without-lock': (False, lambda storage: storage.commit_result('k', {'v': 1}, ttl=10, token='a')),
}


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
@pytest.mark.parametrize('drop_at', ['watch', 'exec'])
@pytest.mark.parametrize('operation', UNCHANGED_STATE_OPERATIONS)
async def test_watch_fallback_completes_on_a_new_connection_when_nothing_changed(request, kind, drop_at, operation):
    locked, run = UNCHANGED_STATE_OPERATIONS[operation]
    async with watch_fallback_backend(request, kind) as storage:
        lock_key = storage._lock_key('k')
        if locked:
            assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        events = drop_connections_during_watch(storage, drop_at=drop_at)

        assert await resolve(run(storage)) is True

        assert events == ['watch', 'drop', 'watch']  # it read and compared again on the new connection
        if operation == 'refresh':
            assert await resolve(storage.redis.pttl(lock_key)) > 10_000
        else:
            assert await resolve(storage.redis.get(lock_key)) is None
        if operation.startswith('commit'):
            assert await resolve(storage.get('k')) == {'v': 1}


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
@pytest.mark.parametrize('retry_on', [redis.RedisError, Exception], ids=['redis-errors', 'every-exception'])
async def test_watch_fallback_keeps_its_connection_when_the_client_retries_errors(request, kind, retry_on):
    """
    The retry policy of a client that retries on redis-py's errors, or on any exception, takes no part in the
    transaction: the new connection is refused, and the transaction starts over from the WATCH, with no retry.
    """
    backoff = BoundedBackoff()
    async with watch_fallback_backend(request, kind, **client_retrying(kind, [retry_on], backoff=backoff)) as storage:
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        events = drop_connections_during_watch(storage, drop_at='exec', change=hand_lock_on(storage))

        assert await resolve(storage.release_lock('k', token='a')) is False

        assert events == ['watch', 'drop', 'change', 'watch']
        assert await resolve(storage.redis.get(storage._lock_key('k'))) == b'b'
        assert backoff.retries == 0


def guard_left_on(connection) -> set:
    """What a WATCH/MULTI transaction still has replaced on `connection`: nothing, once it has given it back."""
    left = {'connect', 'connect_check_health'} & set(vars(connection))
    if isinstance(connection.retry, redis_backend._RetryNothing | redis_backend._AsyncRetryNothing):
        left.add('retry')
    return left


def connections_in_use(storage) -> int:
    return len(storage.redis.connection_pool._in_use_connections)


def other_client(storage) -> redis.Redis:
    """A sync client of its own to the server of `storage`, for changes that must not take a connection of its pool."""
    options = storage.redis.connection_pool.connection_kwargs
    if isinstance(storage.redis, fakeredis.FakeRedis | fakeredis.aioredis.FakeRedis):
        return fakeredis.FakeRedis(host=options['host'], port=options['port'])
    return redis.Redis(host=options['host'], port=options['port'], db=options.get('db', 0))


def register_connect_callback(connection, callback) -> None:
    """Registers a connect callback, as the application would: redis-py 5.0.1 has a private method for it only."""
    register = getattr(connection, 'register_connect_callback', None) or connection._register_connect_callback
    register(callback)


def deregister_connect_callback(connection, callback) -> None:
    """Removes a connect callback: redis-py 4 and 5.0.0 have no method for it, and 5.0.1 a private one only."""
    deregister = getattr(connection, 'deregister_connect_callback', None) or getattr(
        connection, '_deregister_connect_callback', None
    )
    if deregister is None:
        connection._connect_callbacks.remove(weakref.WeakMethod(callback))
    else:
        deregister(callback)


class OneShotConnectListener:
    """
    A connect callback of the application's that removes itself the first time it runs, which redis-py lets it do. The
    connection then skips the callback registered after it, that time.
    """

    def __init__(self, connection):
        self.calls = 0
        register_connect_callback(connection, self.on_connect)

    def on_connect(self, connection) -> None:
        self.calls += 1
        deregister_connect_callback(connection, self.on_connect)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
@pytest.mark.parametrize('drop_at', ['watch', 'exec'])
@pytest.mark.parametrize('operation', WATCH_OPERATIONS)
async def test_watch_fallback_keeps_its_connection_whatever_the_connect_callbacks_do(request, kind, drop_at, operation):
    """
    The connect callbacks of the application play no part in keeping a transaction on its connection: one that removes
    itself as it runs, so that redis-py skips the next one, still sees the connection connect again, once.
    """
    async with watch_fallback_backend(request, kind) as storage:
        lock_key = storage._lock_key('k')
        connections = record_watch_connections(storage)
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        assert await resolve(storage.refresh_lock('k', ttl=10, token='a')) is True
        listener = OneShotConnectListener(connections[0])
        drop_connections_during_watch(storage, drop_at=drop_at, change=hand_lock_on(storage, ttl_ms=5_000))

        assert await resolve(WATCH_OPERATIONS[operation](storage)) is False

        # Neither released, refreshed (to 10 seconds) nor committed: the lock is the other request's.
        assert await resolve(storage.redis.get(lock_key)) == b'b'
        assert await resolve(storage.redis.pttl(lock_key)) <= 5_000
        assert await resolve(storage.get('k')) is None
        assert listener.calls == 1
        assert set(connections) == {connections[0]}
        assert guard_left_on(connections[0]) == set()


def hand_every_lock_on(storage) -> Callable:
    """A `change` that hands each lock held on `storage`, whatever its key, to another request."""
    pattern = storage._lock_key('*')

    if isinstance(storage, AsyncRedisBackend):

        async def change(client):
            for key in await client.keys(pattern):
                await client.set(key, 'b', px=10_000)

    else:

        def change(client):
            for key in client.keys(pattern):
                client.set(key, 'b', px=10_000)

    return change


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
async def test_lock_handed_on_while_its_connection_is_replaced_before_the_endpoint_starts_never_runs_it(request, kind):
    """The refresh that confirms the lock before the endpoint starts finds it handed on: 409, the endpoint never ran."""
    async with watch_fallback_backend(request, kind) as storage:
        connections = record_watch_connections(storage)
        assert await resolve(storage.acquire_lock('warm-up', ttl=10, token='w')) is True
        assert await resolve(storage.release_lock('warm-up', token='w')) is True
        listener = OneShotConnectListener(connections[0])
        events = drop_connections_during_watch(storage, drop_at='exec', change=hand_every_lock_on(storage))
        handler = Handler()

        async with client_for(build_app(storage, handler)) as client:
            response = await send(client, 'k')

        assert is_in_progress(response)
        assert handler.calls == 0
        # The refresh read the lock again on the new connection, found it handed on, and the release that followed did
        # not touch it.
        assert events == ['watch', 'drop', 'change', 'watch', 'watch']
        assert await resolve(storage.redis.keys(storage._lock_key('*'))) != []
        assert listener.calls == 1
        assert guard_left_on(connections[0]) == set()


class InterruptedReply:
    """
    Makes the reply to the first MULTI ... EXEC of the lock's WATCH/MULTI transactions on a backend fail to be read,
    once the transaction was sent: the read raises ValueError ('error'), or waits until cancelled ('cancel'). As
    redis-py does when reading a reply fails, the read closes the connection first, so that the connection has to
    connect again for whatever is sent on it next, such as the UNWATCH of the pipeline's reset.
    """

    def __init__(self, storage, how: str):
        self.how = how
        self.reading = asyncio.Event()  # the transaction was sent, and its reply is being read
        self.raised = []  # what the read raised
        self.connection = None
        self._watches = [0]
        self._is_async = isinstance(storage, AsyncRedisBackend)
        make_pipeline = storage.redis.pipeline

        def pipeline(*args, **kwargs):
            pipe = make_pipeline(*args, **kwargs)
            self._hook(pipe)
            return pipe

        storage.redis.pipeline = pipeline

    @property
    def watches(self) -> int:
        """The WATCHes that the pipeline whose reply was interrupted started to send, the first included."""
        return self._watches[0]

    def _hook(self, pipe) -> None:
        watch, execute = pipe.watch, pipe.execute
        watches = [0]

        def interrupt() -> None:
            if self.connection is None:
                self._watches = watches
                self.connection = pipe.connection
                self.connection.read_response = self._read_async if self._is_async else self._read

        if self._is_async:

            async def watch_counted(*names):
                watches[0] += 1
                return await watch(*names)

            async def execute_interrupted(*args, **kwargs):
                interrupt()
                return await execute(*args, **kwargs)

        else:

            def watch_counted(*names):
                watches[0] += 1
                return watch(*names)

            def execute_interrupted(*args, **kwargs):
                interrupt()
                return execute(*args, **kwargs)

        pipe.watch, pipe.execute = watch_counted, execute_interrupted

    def _read(self, *args, **kwargs):
        del self.connection.read_response
        self.reading.set()
        error = ValueError('the reply could not be read')
        self.raised.append(error)
        self.connection.disconnect()
        raise error

    async def _read_async(self, *args, **kwargs):
        del self.connection.read_response
        self.reading.set()
        try:
            if self.how == 'error':
                raise ValueError('the reply could not be read')
            await asyncio.Event().wait()
        except BaseException as exc:
            self.raised.append(exc)
            await self.connection.disconnect(nowait=True)
            raise


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
@pytest.mark.parametrize('operation', WATCH_OPERATIONS)
async def test_watch_fallback_raises_an_error_that_comes_once_its_transaction_was_sent(request, kind, operation):
    """
    Once MULTI ... EXEC was sent, whether it ran is not known: an error while its reply is read is raised as it is, and
    the transaction is not sent again, though the connection connects again for the UNWATCH of the pipeline's reset.
    """
    async with watch_fallback_backend(request, kind) as storage:
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        reply = InterruptedReply(storage, 'error')

        with pytest.raises(ValueError) as raised:
            await resolve(WATCH_OPERATIONS[operation](storage))

        assert raised.value is reply.raised[0]
        assert reply.watches == 1
        assert guard_left_on(reply.connection) == set()
        assert connections_in_use(storage) == 0
        assert await resolve(storage.redis.ping()) is True


ASYNC_WATCH_FALLBACK_KINDS = ['fakeredis-async', 'real-redis-async']


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ASYNC_WATCH_FALLBACK_KINDS)
@pytest.mark.parametrize('source', ['task-cancel', 'cancel-scope'])
@pytest.mark.parametrize('operation', WATCH_OPERATIONS)
async def test_watch_fallback_lets_a_cancellation_that_comes_once_its_transaction_was_sent_through(
    request, kind, source, operation
):
    """
    A cancellation while the reply to MULTI ... EXEC is read goes through: the transaction is not sent again.
    Task.cancel() delivers it once, and the CancelledError it raised is the one that comes out; an anyio scope delivers
    it again at each await until the operation leaves it, those of the pipeline's reset included.
    """
    async with watch_fallback_backend(request, kind) as storage:
        assert await storage.acquire_lock('k', ttl=10, token='a') is True
        reply = InterruptedReply(storage, 'cancel')
        outcome = []
        scopes = []

        async def run():
            with anyio.CancelScope() as scope:
                scopes.append(scope)
                try:
                    outcome.append(await WATCH_OPERATIONS[operation](storage))
                except BaseException as exc:
                    outcome.append(exc)
                    raise

        task = asyncio.create_task(run())
        await wait_for(reply.reading)
        if source == 'task-cancel':
            task.cancel()
        else:
            scopes[0].cancel()
        await ended(task)

        assert len(outcome) == 1
        assert isinstance(outcome[0], asyncio.CancelledError)
        if source == 'task-cancel':
            assert task.cancelled()
            assert outcome[0] is reply.raised[0]
            assert connections_in_use(storage) == 0
        else:
            assert not task.cancelled()  # the scope caught its cancellation
        assert reply.watches == 1
        assert guard_left_on(reply.connection) == set()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ASYNC_WATCH_FALLBACK_KINDS)
@pytest.mark.parametrize('source', CANCEL_SOURCES)
async def test_request_cancelled_while_the_reply_to_its_lock_refresh_is_read_never_runs_the_endpoint(
    request, kind, source
):
    async with watch_fallback_backend(request, kind) as storage:
        reply = InterruptedReply(storage, 'cancel')
        handler = Handler()
        cancel = CANCEL_SOURCES[source]()

        async with client_for(cancel.install(build_app(storage, handler))) as client:
            task = asyncio.create_task(send(client, 'k'))
            await wait_for(reply.reading)  # the refresh that confirms the lock before the endpoint starts
            cancel.cancel(task)
            await cancel.issued()
            await ended(task)
            await cancel.ended_cancelled(task)
            await wait_for_abandoned_tasks()

        assert handler.calls == 0
        assert reply.watches == 1
        assert guard_left_on(reply.connection) == set()


class Borrower:
    """
    Takes the connection that a WATCH/MULTI transaction gives back, the moment it is back in the pool, as the next user
    of a pool of one connection would: it has the connection connect again first (`disconnect()` on the pool), then
    sends a PING ('ping') or subscribes to a channel ('pubsub'). `results` holds 'ok', or what it raised.
    """

    def __init__(self, storage, use: str):
        self.client = storage.redis
        self.use = use
        self.armed = True
        self.results = []

    def borrow(self) -> None:
        if not self.armed:
            return
        self.armed = False
        try:
            self.client.connection_pool.disconnect()
            if self.use == 'ping':
                assert self.client.ping() is True
            else:
                pubsub = self.client.pubsub()
                try:
                    pubsub.subscribe('handover')
                    assert pubsub.get_message(timeout=STEP_TIMEOUT)['type'] == 'subscribe'
                finally:
                    pubsub.reset()
        except Exception as exc:
            self.results.append(exc)
        else:
            self.results.append('ok')

    async def borrow_async(self) -> None:
        if not self.armed:
            return
        self.armed = False
        try:
            await self.client.connection_pool.disconnect()
            if self.use == 'ping':
                assert await self.client.ping() is True
            else:
                pubsub = self.client.pubsub()
                try:
                    await pubsub.subscribe('handover')
                    assert (await pubsub.get_message(timeout=STEP_TIMEOUT))['type'] == 'subscribe'
                finally:
                    # aclose() only exists since redis-py 5.0.1, which deprecated reset() for it.
                    await (getattr(pubsub, 'aclose', None) or pubsub.reset)()
        except Exception as exc:
            self.results.append(exc)
        else:
            self.results.append('ok')


def borrow_once_released(storage, borrower: Borrower) -> None:
    """Make `borrower` take the next connection that goes back to the pool of `storage`, from the pool's release()."""
    pool = storage.redis.connection_pool
    release = pool.release

    if isinstance(storage, AsyncRedisBackend):

        async def release_then_borrow(connection):
            await release(connection)
            await borrower.borrow_async()

    else:

        def release_then_borrow(connection):
            release(connection)
            borrower.borrow()

    pool.release = release_then_borrow


# The ways a transaction of the WATCH/MULTI fallback can end, each with what releasing a lock held by 'a' returns: it
# completes; it finds the lock another's; EXEC answers that a watched key changed (the transaction starts over); the
# connection has to connect again before MULTI ... EXEC is sent (the transaction starts over); reading the reply to
# MULTI ... EXEC fails (ValueError).
HANDOVER_PATHS = {
    'completed': True,
    'lock-of-another': False,
    'watched-key-changed': True,
    'connection-replaced': True,
    'reply-failed': ValueError,
}


async def end_transaction_by(storage, path: str, other: redis.Redis):
    """Releases the lock of 'a' on `storage`, ending its first transaction by `path`; returns its result, or error."""
    lock_key = storage._lock_key('k')
    other.set(lock_key, 'b' if path == 'lock-of-another' else 'a', px=10_000)
    if path == 'watched-key-changed':
        interfere_with_watch_attempts(storage, [{'exec': ['touch']}], client=other)
    elif path == 'connection-replaced':
        interfere_with_watch_attempts(storage, [{'exec': ['drop']}])
    elif path == 'reply-failed':
        InterruptedReply(storage, 'error')
    try:
        return await resolve(storage.release_lock('k', token='a'))
    except ValueError:
        return ValueError


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
@pytest.mark.parametrize('path', HANDOVER_PATHS)
@pytest.mark.parametrize('use', ['ping', 'pubsub'])
async def test_watch_fallback_gives_its_connection_back_as_redis_py_has_it(request, kind, path, use):
    """
    Whatever ends a transaction, its connection goes back to the pool as redis-py has it: whoever takes it next, the
    moment it is back, can have it connect again, to send a command or to subscribe.
    """
    async with watch_fallback_backend(request, kind, max_connections=1) as storage:
        other = other_client(storage)
        try:
            borrower = Borrower(storage, use)
            borrow_once_released(storage, borrower)

            assert await end_transaction_by(storage, path, other) is HANDOVER_PATHS[path]

            assert borrower.results == ['ok']
            assert connections_in_use(storage) == 0
            assert await resolve(storage.redis.ping()) is True
        finally:
            close_client(other)


class BorrowOnRelease:
    """A listener of the pool's release events, as an application registers with an EventDispatcher of redis-py."""

    def __init__(self, borrower: Borrower):
        self.borrower = borrower

    def listen(self, event) -> None:
        self.borrower.borrow()


class BorrowOnReleaseAsync(BorrowOnRelease):
    async def listen(self, event) -> None:
        await self.borrower.borrow_async()


class ReleaseListenerProbe:
    """
    A listener of the pool's release events that finds out whether another listener could use the pool the moment it
    is called: `cannot` holds why not, if so. redis-py 7 calls listeners while it holds a lock of the dispatcher (a
    `threading.Lock`, an `asyncio.Lock`) that the release of the listener's own command waits for, forever; redis-py
    8.2 sends the event before the connection is back in the pool.
    """

    def __init__(self, storage, dispatcher):
        self.pool = storage.redis.connection_pool
        self.dispatcher = dispatcher
        self.cannot = None

    def listen(self, event) -> None:
        dispatcher_lock = self.dispatcher._lock
        if dispatcher_lock.acquire(blocking=False):
            dispatcher_lock.release()
        else:
            self.cannot = 'redis-py holds a lock of its dispatcher, which a listener that uses the pool would wait for'
        self.check(event)

    def check(self, event) -> None:
        if event.connection not in self.pool._available_connections:
            self.cannot = 'redis-py sends the event before the connection is back in the pool'


class ReleaseListenerProbeAsync(ReleaseListenerProbe):
    async def listen(self, event) -> None:
        if self.dispatcher._async_lock.locked():
            self.cannot = 'redis-py holds a lock of its dispatcher, which a listener that uses the pool would wait for'
        self.check(event)


@pytest.mark.asyncio
@pytest.mark.skipif(
    not hasattr(EventDispatcher, 'register_listeners'), reason='redis-py before 7 takes no listeners of its events'
)
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
@pytest.mark.parametrize('path', HANDOVER_PATHS)
async def test_watch_fallback_gives_its_connection_back_as_redis_py_has_it_to_a_release_listener(request, kind, path):
    """The same, for whoever takes the connection from a listener of the event that redis-py sends once it is back."""
    dispatcher = EventDispatcher()
    async with watch_fallback_backend(request, kind, max_connections=1, event_dispatcher=dispatcher) as storage:
        if kind == 'real-redis-async':
            event, probe, use = AsyncAfterConnectionReleasedEvent, ReleaseListenerProbeAsync, BorrowOnReleaseAsync
        else:
            event, probe, use = AfterConnectionReleasedEvent, ReleaseListenerProbe, BorrowOnRelease
        probe = probe(storage, dispatcher)
        dispatcher.register_listeners({event: [probe]})
        assert await resolve(storage.redis.ping()) is True
        if probe.cannot:
            pytest.skip(f'a listener of release events cannot use the pool: {probe.cannot}')
        other = other_client(storage)
        try:
            borrower = Borrower(storage, 'ping')
            dispatcher.register_listeners({event: [use(borrower)]})

            assert await end_transaction_by(storage, path, other) is HANDOVER_PATHS[path]

            assert borrower.results == ['ok']
            assert await resolve(storage.redis.ping()) is True
        finally:
            close_client(other)


class RetriedWithoutEnd(BaseException):
    """Raised by `BoundedBackoff` past its limit: a BaseException, which a client that retries on Exception lets out."""


class BoundedBackoff(redis.backoff.NoBackoff):
    """
    No wait between retries, as `NoBackoff`, for a client's retry policy: it counts the retries of every connection of
    the client (copies of the policy share it), and makes a test fail, rather than hang, when a retry loop does not end.
    """

    def __init__(self, limit: int = 20):
        super().__init__()
        self.retries = 0
        self.limit = limit

    def __deepcopy__(self, memo):
        return self

    def compute(self, failures: int) -> float:
        self.retries += 1
        if self.retries > self.limit:
            raise RetriedWithoutEnd(f'the client retried {self.retries} times')
        return super().compute(failures)


def client_retrying(kind: str, errors: list, *, retries: int = 3, backoff=None) -> dict:
    """Client options that retry on `errors`, `retries` times (-1: without end), with `backoff` (no wait by default)."""
    retry_class = redis.asyncio.retry.Retry if kind.endswith('-async') else redis.retry.Retry
    return {'retry': retry_class(backoff or redis.backoff.NoBackoff(), retries), 'retry_on_error': errors}


def client_retrying_every_exception(kind: str) -> dict:
    return client_retrying(kind, [Exception])


# Retry policies of a client: the client's own default, and one that retries three times on each of these errors.
CLIENT_RETRIES = {
    'default': None,
    'every-exception': [Exception],
    'redis-error': [redis.RedisError],
    'watch-error': [redis.WatchError],
}


def client_retry_options(kind: str, retry_on: str, backoff=None) -> dict:
    errors = CLIENT_RETRIES[retry_on]
    return {} if errors is None else client_retrying(kind, errors, backoff=backoff)


class CountingRetry(redis.retry.Retry):
    """A retry policy that counts the commands it runs, in `runs`."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.runs = 0

    def call_with_retry(self, *args, **kwargs):
        self.runs += 1
        return super().call_with_retry(*args, **kwargs)


class AsyncCountingRetry(redis.asyncio.retry.Retry):
    """An asyncio retry policy that counts the commands it runs, in `runs`."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.runs = 0

    async def call_with_retry(self, *args, **kwargs):
        self.runs += 1
        return await super().call_with_retry(*args, **kwargs)


def counting_retry(kind: str, *, retries: int = 0, errors: tuple | None = None, backoff=None):
    """A retry policy for a client of `kind` that counts the commands it runs, retrying on `errors` if given."""
    retry_class = AsyncCountingRetry if kind.endswith('-async') else CountingRetry
    if errors is None:
        return retry_class(backoff or redis.backoff.NoBackoff(), retries)
    return retry_class(backoff or redis.backoff.NoBackoff(), retries, errors)


def set_retry_at_first_read(storage, retry) -> None:
    """
    Make the application set `retry` on the client of `storage`, with its public `set_retry()`, which sets it on the
    connections in use as well, the moment the first read of the lock's transaction gets its reply.
    """
    reads = []

    def set_once(reply, **options):
        if not reads:
            storage.redis.set_retry(retry)
        reads.append(reply)
        return reply

    storage.redis.set_response_callback('GET', set_once)


def lose_reply_to_exec(pipe) -> None:
    """
    Makes the reply to the MULTI ... EXEC about to be sent on `pipe` get lost once Redis ran it: the read gets the
    reply, then closes the connection and raises ConnectionError, as a connection that broke right then would.
    """
    connection = pipe.connection
    read = connection.read_response

    def lost(reply):
        if not isinstance(reply, list):
            return reply
        del connection.read_response
        raise redis.ConnectionError('the reply to EXEC was lost')

    if inspect.iscoroutinefunction(read):

        async def read_async(*args, **kwargs):
            reply = await read(*args, **kwargs)
            if isinstance(reply, list):
                await connection.disconnect(nowait=True)
            return lost(reply)

        connection.read_response = read_async
    else:

        def read_sync(*args, **kwargs):
            reply = read(*args, **kwargs)
            if isinstance(reply, list):
                connection.disconnect()
            return lost(reply)

        connection.read_response = read_sync


def interfere_with_watch_attempts(storage, plan: list, *, client=None, actions: dict | None = None) -> list:
    """
    Make the attempts of the lock's WATCH/MULTI transactions on `storage` follow `plan`, one entry per attempt (each
    WATCH starts one), in order; attempts past its end run undisturbed. An entry maps a point of the attempt ('watch',
    right after its WATCH, or 'exec', right before its MULTI ... EXEC is sent) to what to do there, in order:

    - 'drop' every connection of the pool, those in use included, as when the application calls `disconnect()` on the
      client's pool;
    - 'touch' the lock of `k` (its expiry, not its owner), so that EXEC answers that a watched key changed;
    - 'hand-on' the lock of `k` to another request;
    - 'lose-reply': the reply to the MULTI ... EXEC about to be sent is lost once Redis ran it (`lose_reply_to_exec`);
    - an action of `actions`, which maps more names to what to do, given the pipeline.

    Changes go through `client` if given (sync), else through another connection of the backend's client.

    Returns the list of what happened, in order: 'watch' for each WATCH sent, and each thing done.
    """
    events = []
    lock_key = storage._lock_key('k')
    changes = client or storage.redis
    do = {
        'drop': lambda pipe: storage.redis.connection_pool.disconnect(),
        'touch': lambda pipe: changes.pexpire(lock_key, 20_000),
        'hand-on': lambda pipe: changes.set(lock_key, 'b', px=10_000),
        'lose-reply': lose_reply_to_exec,
        **(actions or {}),
    }

    def due(pipe, point: str) -> list:
        attempt = events.count('watch') - 1
        actions = plan[attempt].get(point, []) if attempt < len(plan) else []
        events.extend(actions)
        return [partial(do[action], pipe) for action in actions]

    make_pipeline = storage.redis.pipeline

    def pipeline(*args, **kwargs):
        pipe = make_pipeline(*args, **kwargs)
        hook = _hook_async_pipeline if isinstance(storage, AsyncRedisBackend) else _hook_pipeline
        hook(pipe, events, partial(due, pipe))
        return pipe

    storage.redis.pipeline = pipeline
    return events


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
@pytest.mark.parametrize('operation', WATCH_OPERATIONS)
async def test_watch_fallback_starts_over_three_times_when_its_connection_is_replaced(request, kind, operation):
    async with watch_fallback_backend(request, kind) as storage:
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        events = interfere_with_watch_attempts(storage, [{'watch': ['drop']}, {'exec': ['drop']}, {'exec': ['drop']}])

        assert await resolve(WATCH_OPERATIONS[operation](storage)) is True

        assert events == ['watch', 'drop'] * 3 + ['watch']


def assert_nothing_ran_and_the_pool_is_as_it_was(storage, lock_ttl_ms: int):
    """The lock of 'a' was neither released, refreshed nor committed, and the pool has every connection as it was."""

    async def check():
        lock_key = storage._lock_key('k')
        assert await resolve(storage.redis.get(lock_key)) == b'a'
        assert await resolve(storage.redis.pttl(lock_key)) <= lock_ttl_ms
        assert await resolve(storage.get('k')) is None
        pool = storage.redis.connection_pool
        assert connections_in_use(storage) == 0
        assert all(guard_left_on(connection) == set() for connection in pool._available_connections)
        assert await resolve(storage.redis.ping()) is True

    return check()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
@pytest.mark.parametrize('drop_at', ['watch', 'exec'])
@pytest.mark.parametrize('operation', WATCH_OPERATIONS)
async def test_watch_fallback_gives_up_when_its_connection_is_replaced_at_each_attempt(
    request, kind, drop_at, operation
):
    """
    A connection replaced at each attempt makes the operation fail, as a Redis that cannot be reached does, at the
    fourth attempt, without any of them having sent its transaction on a new connection. The pool works as before.
    """
    async with watch_fallback_backend(request, kind) as storage:
        assert await resolve(storage.acquire_lock('k', ttl=5, token='a')) is True
        events = interfere_with_watch_attempts(storage, [{drop_at: ['drop']}] * 10)

        with pytest.raises(redis.ConnectionError, match='4 times'):
            await resolve(WATCH_OPERATIONS[operation](storage))

        assert events == ['watch', 'drop'] * 4
        await assert_nothing_ran_and_the_pool_is_as_it_was(storage, lock_ttl_ms=5_000)
        del storage.redis.pipeline  # no more interference
        assert await resolve(WATCH_OPERATIONS[operation](storage)) is True


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
@pytest.mark.parametrize('operation', WATCH_OPERATIONS)
@pytest.mark.parametrize('replaced', [3, 4])
@pytest.mark.parametrize('retry_on', CLIENT_RETRIES)
async def test_watch_fallback_counts_replaced_connections_apart_from_watched_key_changes(
    request, kind, operation, replaced, retry_on
):
    """
    A watched key that changes starts the transaction over as often as it happens, as it always did, and uses up none
    of the attempts that replaced connections have, whatever the client retries: three of them in between still let
    the operation complete, and a fourth makes it give up.
    """
    async with watch_fallback_backend(request, kind, **client_retry_options(kind, retry_on)) as storage:
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        events = interfere_with_watch_attempts(storage, [{'exec': ['drop']}, {'exec': ['touch']}] * replaced)

        if replaced == 3:
            assert await resolve(WATCH_OPERATIONS[operation](storage)) is True
            assert events == ['watch', 'drop', 'watch', 'touch'] * 3 + ['watch']
        else:
            with pytest.raises(redis.ConnectionError, match='4 times'):
                await resolve(WATCH_OPERATIONS[operation](storage))
            assert events == ['watch', 'drop', 'watch', 'touch'] * 3 + ['watch', 'drop']


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
@pytest.mark.parametrize('drop_at', ['watch', 'exec'])
@pytest.mark.parametrize('retries', [3, -1], ids=['three-retries', 'retries-without-end'])
async def test_watch_fallback_gives_up_as_well_when_the_client_retries_every_exception(request, kind, drop_at, retries):
    """
    A client that retries on any exception, a few times or without end, and without waiting, takes no part in the
    transaction: each refusal to connect again counts as a replaced connection, and the fourth makes the operation give
    up, with no retry of the client in between (a retry without end, which never waits, would hold an event loop).
    """
    backoff = BoundedBackoff()
    options = client_retrying(kind, [Exception], retries=retries, backoff=backoff)
    async with watch_fallback_backend(request, kind, **options) as storage:
        assert await resolve(storage.acquire_lock('k', ttl=5, token='a')) is True
        events = interfere_with_watch_attempts(storage, [{drop_at: ['drop']}] * 10)

        with pytest.raises(redis.ConnectionError, match='4 times'):
            await resolve(storage.release_lock('k', token='a'))

        assert events == ['watch', 'drop'] * 4
        assert backoff.retries == 0
        await assert_nothing_ran_and_the_pool_is_as_it_was(storage, lock_ttl_ms=5_000)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
@pytest.mark.parametrize('operation', WATCH_OPERATIONS)
@pytest.mark.parametrize('retries', [3, -1], ids=['three-retries', 'retries-without-end'])
async def test_watch_fallback_never_runs_a_transaction_that_a_client_retrying_every_exception_sends_again(
    request, kind, operation, retries
):
    """
    Once EXEC answered that a watched key changed, redis-py no longer watches, and a client that retries on any
    exception would send MULTI ... EXEC again, without the WATCH (redis-py 6 and later do). Its retry policy takes no
    part in the transaction: the operation reads the lock again, finds it another's, and ends, in a few steps whatever
    the client's retries, a policy that retries without end and never waits included.
    """
    backoff = BoundedBackoff()
    options = client_retrying(kind, [Exception], retries=retries, backoff=backoff)
    async with watch_fallback_backend(request, kind, **options) as storage:
        lock_key = storage._lock_key('k')
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        events = interfere_with_watch_attempts(storage, [{'exec': ['hand-on']}])

        assert await resolve(WATCH_OPERATIONS[operation](storage)) is False

        assert events == ['watch', 'hand-on', 'watch']
        assert backoff.retries == 0
        # Neither released, refreshed nor committed: the lock is the other request's.
        assert await resolve(storage.redis.get(lock_key)) == b'b'
        assert await resolve(storage.redis.pttl(lock_key)) <= 10_000
        assert await resolve(storage.get('k')) is None
        assert connections_in_use(storage) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
@pytest.mark.parametrize('operation', WATCH_OPERATIONS)
@pytest.mark.parametrize('retry_on', CLIENT_RETRIES)
async def test_watch_fallback_starts_over_for_each_watched_key_change_whatever_the_client_retries(
    request, kind, operation, retry_on
):
    """
    A watched key that changes before EXEC (the lock's expiry, not its owner) starts the transaction over as often as
    it happens, and uses up none of the attempts that replaced connections have, whatever the client retries: its retry
    policy takes no part in the transaction.
    """
    backoff = BoundedBackoff()
    async with watch_fallback_backend(request, kind, **client_retry_options(kind, retry_on, backoff)) as storage:
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        events = interfere_with_watch_attempts(storage, [{'exec': ['touch']}] * 6)

        assert await resolve(WATCH_OPERATIONS[operation](storage)) is True

        assert events == ['watch', 'touch'] * 6 + ['watch']
        assert backoff.retries == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
@pytest.mark.parametrize('retry_on', CLIENT_RETRIES)
async def test_watch_fallback_may_have_run_a_transaction_whose_reply_was_lost_when_it_gives_up(request, kind, retry_on):
    """
    The reply to a MULTI ... EXEC that Redis ran is lost: redis-py, still watching, raises WatchError for it, and the
    transaction starts over. A connection that failed so counts as a connection problem, as a replaced one does: after
    three replaced connections, the operation gives up, and its ConnectionError leaves the outcome unknown: the refresh
    sent first took effect.
    """
    async with watch_fallback_backend(request, kind, **client_retry_options(kind, retry_on)) as storage:
        lock_key = storage._lock_key('k')
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        events = interfere_with_watch_attempts(storage, [{'exec': ['lose-reply']}] + [{'exec': ['drop']}] * 10)

        with pytest.raises(redis.ConnectionError, match='outcome is unknown.* 4 times'):
            await resolve(storage.refresh_lock('k', ttl=60, token='a'))

        assert events == ['watch', 'lose-reply'] + ['watch', 'drop'] * 3
        assert await resolve(storage.redis.get(lock_key)) == b'a'
        assert await resolve(storage.redis.pttl(lock_key)) > 10_000
        assert connections_in_use(storage) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
@pytest.mark.parametrize('retry_on', CLIENT_RETRIES)
async def test_watch_fallback_raises_a_value_error_of_a_response_callback_once(request, kind, retry_on):
    """
    A ValueError that a response callback of the application raises once Redis ran MULTI ... EXEC comes out once,
    whatever the client retries: the transaction is neither sent again nor started over, and it took effect. How
    another error comes out is redis-py's: a WatchError starts the transaction over (see the test below).
    """
    backoff = BoundedBackoff()
    async with watch_fallback_backend(request, kind, **client_retry_options(kind, retry_on, backoff)) as storage:
        lock_key = storage._lock_key('k')
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        events = interfere_with_watch_attempts(storage, [])
        replies = []

        def refuse_reply(reply, **options):
            replies.append(reply)
            raise ValueError('the application cannot take this reply')

        storage.redis.set_response_callback('PEXPIRE', refuse_reply)

        with pytest.raises(ValueError, match='cannot take this reply'):
            await resolve(storage.refresh_lock('k', ttl=60, token='a'))

        assert events == ['watch']
        assert replies == [1]
        assert backoff.retries == 0
        assert await resolve(storage.redis.pttl(lock_key)) > 10_000
        assert connections_in_use(storage) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
@pytest.mark.parametrize('retry_on', CLIENT_RETRIES)
async def test_watch_fallback_starts_over_when_a_response_callback_raises_watch_error(request, kind, retry_on):
    """
    A WatchError that a response callback of the application raises once Redis ran MULTI ... EXEC starts the
    transaction over, as any WatchError does, whatever the client retries: the refresh runs a second time, and the
    operation completes.
    """
    async with watch_fallback_backend(request, kind, **client_retry_options(kind, retry_on)) as storage:
        lock_key = storage._lock_key('k')
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        events = interfere_with_watch_attempts(storage, [])
        replies = []

        def watch_error_once(reply, **options):
            replies.append(reply)
            if len(replies) == 1:
                raise redis.WatchError('raised by the application')
            return reply

        storage.redis.set_response_callback('PEXPIRE', watch_error_once)

        assert await resolve(storage.refresh_lock('k', ttl=60, token='a')) is True

        assert events == ['watch', 'watch']
        assert replies == [1, 1]
        assert await resolve(storage.redis.pttl(lock_key)) > 10_000
        assert connections_in_use(storage) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
@pytest.mark.parametrize('operation', WATCH_OPERATIONS)
async def test_watch_fallback_keeps_a_retry_policy_set_on_the_client_during_its_transaction(request, kind, operation):
    """
    A retry policy that the application sets on the client while a transaction runs (`set_retry()`, which sets it on
    the connections in use as well) runs the rest of the transaction, and stays once it is over: the next command on
    that connection runs through it, and the client still has it.
    """
    async with watch_fallback_backend(request, kind, max_connections=1) as storage:
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        connections = record_watch_connections(storage)
        retry = counting_retry(kind)
        set_retry_at_first_read(storage, retry)

        assert await resolve(WATCH_OPERATIONS[operation](storage)) is True

        assert retry.runs > 0
        assert storage.redis.get_retry() is retry
        assert connections[0].retry is retry
        assert guard_left_on(connections[0]) == set()
        runs = retry.runs
        assert await resolve(storage.redis.ping()) is True
        assert retry.runs > runs
        assert connections_in_use(storage) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
@pytest.mark.parametrize('operation', WATCH_OPERATIONS)
async def test_watch_fallback_gives_up_at_the_fourth_refusal_when_a_retry_policy_set_during_it_retries_every_exception(
    request, kind, operation
):
    """
    A retry policy that retries three times on any exception, set on the client while a transaction runs, turns the
    refusal to connect again that follows into a WatchError (redis-py raises one for a connection that fails while
    watching). That refusal counts all the same: the fourth makes the operation give up, without a fifth WATCH, and
    nothing ran. The policy stays on the client.
    """
    async with watch_fallback_backend(request, kind) as storage:
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        retry = counting_retry(kind, retries=3, errors=(Exception,), backoff=BoundedBackoff())
        set_retry_at_first_read(storage, retry)
        events = interfere_with_watch_attempts(storage, [{'exec': ['drop']}] * 4)

        with pytest.raises(redis.ConnectionError, match='4 times'):
            await resolve(WATCH_OPERATIONS[operation](storage))

        assert events == ['watch', 'drop'] * 4
        assert storage.redis.get_retry() is retry
        await assert_nothing_ran_and_the_pool_is_as_it_was(storage, lock_ttl_ms=10_000)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
@pytest.mark.parametrize('operation', WATCH_OPERATIONS)
async def test_watch_fallback_may_not_end_in_a_client_retry_without_end_set_during_it_but_never_overwrites_the_lock(
    request, kind, operation
):
    """
    A limit of the client's settings, not a promise of idemptx: a retry policy that retries any exception without end,
    set on the client while a transaction runs, runs the rest of it, and once EXEC answered that a watched key changed
    (the lock was handed on), redis-py 5.0.2 and later retry the transaction, whose refusals to connect again they
    retry in turn, without end: idemptx does not get control back, and the operation may not end (`BoundedBackoff`
    ends it here). What does hold: the transaction is never sent on a new connection, so the lock of the other request
    is neither released, refreshed nor overwritten.
    """
    async with watch_fallback_backend(request, kind) as storage:
        lock_key = storage._lock_key('k')
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        retry = counting_retry(kind, retries=-1, errors=(Exception,), backoff=BoundedBackoff())
        set_retry_at_first_read(storage, retry)
        interfere_with_watch_attempts(storage, [{'exec': ['hand-on']}])

        try:
            result = await resolve(WATCH_OPERATIONS[operation](storage))
        except RetriedWithoutEnd:
            result = None  # the client's retries did not end

        assert result in (False, None)
        assert await resolve(storage.redis.get(lock_key)) == b'b'
        assert await resolve(storage.redis.pttl(lock_key)) <= 10_000
        assert await resolve(storage.get('k')) is None


class ConnectionWithFixedConnect(redis.Connection):
    """A connection whose connect() cannot be replaced on the object, as idemptx needs to keep it from connecting."""

    @property
    def connect(self):
        return super().connect


class AsyncConnectionWithFixedConnect(aioredis.Connection):
    """An asyncio connection whose connect() cannot be replaced on the object."""

    @property
    def connect(self):
        return super().connect


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REAL_REDIS_KINDS)
@pytest.mark.parametrize('operation', WATCH_OPERATIONS)
async def test_watch_fallback_fails_instead_of_running_on_a_connection_it_cannot_keep(request, kind, operation):
    """A transaction that could go on without its WATCH is not run: the operation fails, as any storage failure."""
    connection_class = AsyncConnectionWithFixedConnect if kind == 'real-redis-async' else ConnectionWithFixedConnect
    async with watch_fallback_backend(request, kind, connection_class=connection_class) as storage:
        assert await resolve(storage.acquire_lock('k', ttl=5, token='a')) is True

        with pytest.raises(TypeError, match='connect cannot be replaced'):
            await resolve(WATCH_OPERATIONS[operation](storage))

        await assert_nothing_ran_and_the_pool_is_as_it_was(storage, lock_ttl_ms=5_000)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
async def test_watch_fallback_puts_back_a_connect_that_the_connection_has_of_its_own(request, kind):
    """
    A connect method that the application set on the connection object itself, to count connections say, is put back
    once the transaction is over, and runs when the connection connects again for the next attempt.
    """
    async with watch_fallback_backend(request, kind) as storage:
        connections = record_watch_connections(storage)
        assert await resolve(storage.acquire_lock('k', ttl=10, token='a')) is True
        assert await resolve(storage.refresh_lock('k', ttl=10, token='a')) is True
        connection = connections[0]
        connects = []
        connect = connection.connect

        def counted(*args, **kwargs):
            connects.append(args)
            return connect(*args, **kwargs)

        connection.connect = counted
        events = drop_connections_during_watch(storage, drop_at='exec')

        assert await resolve(storage.refresh_lock('k', ttl=10, token='a')) is True

        assert events == ['watch', 'drop', 'watch']
        assert set(connections) == {connection}
        assert vars(connection)['connect'] is counted
        assert connects != []
        assert 'connect_check_health' not in vars(connection)


# --------------------------------------------------------------------------- sync backends stay off the event loop


class StallingMemoryBackend(InMemoryBackend):
    """Sync backend whose first GET for one key blocks the calling thread until the test releases it."""

    def __init__(self, stall_key: str):
        super().__init__()
        self.stall_key = stall_key
        self.stalled = threading.Event()
        self.resume = threading.Event()
        self.refreshed_twice_during_stall = threading.Event()
        self.refreshes = 0
        self.refreshes_at_stall = None
        self.refreshes_during_stall = None
        self.gets = []

    def get(self, key):
        self.gets.append(key)
        if key == self.stall_key and not self.stalled.is_set():
            self.refreshes_at_stall = self.refreshes
            self.stalled.set()
            self.resume.wait(STEP_TIMEOUT)
            self.refreshes_during_stall = self.refreshes - self.refreshes_at_stall
        return super().get(key)

    def refresh_lock(self, key, ttl, token):
        result = super().refresh_lock(key, ttl, token)
        self.refreshes += 1
        if self.refreshes_at_stall is not None and self.refreshes - self.refreshes_at_stall >= 2:
            self.refreshed_twice_during_stall.set()
        return result


@pytest.mark.asyncio
async def test_stalled_sync_backend_call_does_not_stop_other_heartbeats():
    storage = StallingMemoryBackend(stall_key=decorator_module._storage_key('POST', '/pay', 'unrelated'))
    handler = Handler()
    gate = handler.block(1)

    async with client_for(build_app(storage, handler, lock_ttl=0.3)) as client:
        task_a = asyncio.create_task(send(client, 'long-running'))
        await wait_for(handler.started[1])
        task_c = asyncio.create_task(send(client, 'unrelated'))  # its sync GET stalls on the same event loop
        assert await asyncio.to_thread(storage.stalled.wait, STEP_TIMEOUT)
        assert await asyncio.to_thread(storage.refreshed_twice_during_stall.wait, STEP_TIMEOUT)
        storage.resume.set()
        gate.set()
        resp_a = await task_a
        resp_c = await task_c

    assert storage.refreshes_during_stall >= 2  # A's heartbeat kept renewing while C's GET was stuck
    assert status(resp_a) == 'new'
    assert status(resp_c) == 'new'
    assert handler.calls == 2


def record_calling_threads(storage) -> list:
    threads = []
    for name in ('get', 'set', 'acquire_lock', 'release_lock', 'refresh_lock', 'commit_result'):
        method = getattr(storage, name, None)
        if method is None:
            continue

        def recording(*args, _method=method, **kwargs):
            threads.append(threading.get_ident())
            return _method(*args, **kwargs)

        setattr(storage, name, recording)
    return threads


@pytest.mark.asyncio
@pytest.mark.parametrize('make_backend', [InMemoryBackend, lambda: RedisBackend(fakeredis.FakeRedis())])
async def test_sync_backend_methods_run_off_the_event_loop_thread(make_backend):
    storage = make_backend()
    threads = record_calling_threads(storage)

    async with client_for(build_app(storage, Handler())) as client:
        assert status(await send(client, 'threads')) == 'new'
        assert status(await send(client, 'threads')) == 'hit'

    assert threads
    assert threading.get_ident() not in threads


# --------------------------------------------------------------------------- 8. in-memory backend


def test_memory_backend_ignores_wall_clock_jumps(monkeypatch):
    storage = InMemoryBackend()
    storage.set('k', {'v': 1}, ttl=10)
    real_time = time.time
    monkeypatch.setattr(time, 'time', lambda: real_time() + 3600)

    assert storage.get('k') == {'v': 1}


def test_memory_backend_drops_expired_entries_on_read():
    clock = FakeClock()
    storage = ClockedMemoryBackend(clock)
    storage.set('k', {'v': 1}, ttl=10)
    assert storage.acquire_lock('lock', ttl=10, token='a') is True
    clock.advance(10)

    assert storage.get('k') is None
    assert 'k' not in storage._store
    assert storage.refresh_lock('lock', ttl=10, token='a') is False
    assert 'lock' not in storage._locks
    assert storage.acquire_lock('lock', ttl=10, token='b') is True


def test_memory_backend_sweeps_expired_entries_periodically():
    clock = FakeClock()
    storage = ClockedMemoryBackend(clock, sweep_interval=60)
    for i in range(100):
        storage.set(f'k{i}', {'i': i}, ttl=10)
        assert storage.acquire_lock(f'k{i}', ttl=10, token='a')
    storage.set('long', {'keep': True}, ttl=600)

    clock.advance(30)
    storage.get('unrelated')  # sweep not due yet: expired entries are only dropped when read
    assert len(storage._store) == 101

    clock.advance(31)
    storage.get('unrelated')  # any call runs the due sweep
    assert set(storage._store) == {'long'}
    assert storage._locks == {}


@pytest.mark.parametrize('sweep_interval', [0, -1])
def test_memory_backend_rejects_non_positive_sweep_interval(sweep_interval):
    with pytest.raises(ValueError, match='sweep_interval'):
        InMemoryBackend(sweep_interval=sweep_interval)


# --------------------------------------------------------------------------- 9. option validation


def test_idempotent_parameter_order_is_fixed():
    # Positional callers depend on this order: new options are only ever appended, and since key_scope they are
    # keyword-only, so the nine positional parameters stay as they are.
    parameters = inspect.signature(idempotent).parameters
    assert list(parameters) == [
        'storage_backend',
        'key_ttl',
        'required',
        'wait_timeout',
        'validate_signature',
        'signature_headers',
        'cache_status_codes',
        'lock_ttl',
        'on_cache_error',
        'key_scope',
    ]
    assert [name for name, p in parameters.items() if p.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD] == list(
        parameters
    )[:9]
    assert parameters['key_scope'].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters['key_scope'].default is None


@pytest.mark.parametrize(
    'options',
    [
        {'key_ttl': 0},
        {'key_ttl': -1},
        {'key_ttl': math.nan},
        {'key_ttl': math.inf},
        {'key_ttl': True},
        {'key_ttl': '300'},
        {'lock_ttl': 0},
        {'lock_ttl': -5},
        {'wait_timeout': -0.1},
        {'wait_timeout': math.nan},
        {'on_cache_error': 'ignore'},
    ],
)
def test_invalid_options_are_rejected_at_decoration_time(options):
    name = next(iter(options))
    with pytest.raises(ValueError, match=name):
        idempotent(storage_backend=InMemoryBackend(), **options)


def test_boundary_options_are_accepted():
    idempotent(storage_backend=InMemoryBackend(), key_ttl=0.5, lock_ttl=0.1, wait_timeout=0)


def test_key_ttl_defaults_to_one_hour():
    assert inspect.signature(idempotent).parameters['key_ttl'].default == 3600


@pytest.mark.asyncio
async def test_response_is_replayed_for_one_hour_by_default():
    clock = FakeClock()
    handler = Handler()

    async with client_for(build_app(ClockedMemoryBackend(clock), handler)) as client:
        first = await send(client, 'one-hour')
        clock.advance(3599)
        replay = await send(client, 'one-hour')
        clock.advance(1)
        after_an_hour = await send(client, 'one-hour')

    assert (status(first), status(replay), status(after_an_hour)) == ('new', 'hit', 'new')
    assert handler.calls == 2


@pytest.mark.asyncio
async def test_default_key_ttl_is_what_the_backend_stores(backend):
    hooked = HookedBackend(backend)
    ttls = []

    async def record_ttl(info):
        ttls.append(info.kwargs['ttl'])

    hooked.after['commit_result'] = record_ttl

    async with client_for(build_app(hooked, Handler())) as client:
        assert status(await send(client, 'stored-for-an-hour')) == 'new'

    assert ttls == [3600]
    if isinstance(backend, RedisBackend | AsyncRedisBackend):
        cache_key = backend._key(decorator_module._storage_key('POST', '/pay', 'stored-for-an-hour'))
        assert 3_590_000 < await resolve(backend.redis.pttl(cache_key)) <= 3_600_000
