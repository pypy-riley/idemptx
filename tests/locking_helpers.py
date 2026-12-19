"""
Helpers for the tests of @idempotent and its backends: apps whose endpoint the test holds, backends whose calls it
holds or watches, each kind of backend on fakeredis and on a real Redis, the ways a request gets cancelled, and the
clock of the decorator's time limits.
"""

import asyncio
import contextlib
import inspect
import threading
import urllib.parse
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable
from functools import partial
from types import SimpleNamespace

import anyio
import fakeredis
import pytest
import redis
import redis.asyncio as aioredis
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from httpx import AsyncClient
from idemptx import decorator as decorator_module
from idemptx.backend.base import AsyncStorageBackend
from idemptx.backend.memory import InMemoryBackend
from idemptx.backend.redis import AsyncRedisBackend, RedisBackend
from idemptx.decorator import idempotent
from idemptx.exceptions import ConflictRequestException, MissingKeyException, RequestInProgressException
from starlette.middleware.base import BaseHTTPMiddleware

from tests.helpers import STEP_TIMEOUT, resolve, wait_for
from tests.redis_compat import aclose_client, close_client

# --------------------------------------------------------------------------- apps and requests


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


def build_app(
    storage_backend, handler, *, paths=('/pay',), methods=('POST',), handlers=install_test_handlers, **options
):
    """
    An app with `handler` under @idempotent(storage_backend, **options) at each of `paths`, whose exceptions the
    handlers that `handlers(app)` registers answer: by default those of the tests, which answer a conflict with a 409,
    or, with install_exception_handlers, those of idemptx, which answer it with a 422.
    """
    app = FastAPI()
    handlers(app)

    @idempotent(storage_backend=storage_backend, **options)
    async def endpoint(request: Request):
        return await handler(request)

    for path in paths:
        app.add_api_route(path, endpoint, methods=list(methods))
    return app


def build_sync_app(storage_backend, endpoint, **options) -> FastAPI:
    app = FastAPI()
    install_test_handlers(app)
    app.add_api_route('/pay', idempotent(storage_backend=storage_backend, **options)(endpoint), methods=['POST'])
    return app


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


async def send(client: AsyncClient, key: str, *, path: str = '/pay', method: str = 'POST'):
    return await client.request(method, path, json={'amount': 1}, headers={'Idempotency-Key': key})


def status(response) -> str | None:
    return response.headers.get('X-Idempotency-Status')


def is_in_progress(response) -> bool:
    return response.status_code == 409 and response.json() == {'error': 'in_progress'}


def logged(caplog, text: str, *, with_traceback: bool = False) -> bool:
    return any(text in r.getMessage() and (r.exc_info is not None or not with_traceback) for r in caplog.records)


# --------------------------------------------------------------------------- backends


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

    async def acquire_lock(self, key, ttl, token):
        return await self._call('acquire_lock', key, ttl=ttl, token=token)

    async def release_lock(self, key, token):
        return await self._call('release_lock', key, token=token)

    async def refresh_lock(self, key, ttl, token):
        return await self._call('refresh_lock', key, ttl=ttl, token=token)

    async def commit_result(self, key, value, ttl, token):
        return await self._call('commit_result', key, value, ttl=ttl, token=token)


# The methods of a backend that @idempotent calls. Listed here, not read from the abstract base classes: a method
# removed from them by mistake must make the tests that watch it fail, not leave it out of what they watch.
BACKEND_METHODS = ('get', 'acquire_lock', 'release_lock', 'refresh_lock', 'commit_result')


def watch_backend_calls(storage, on_call: Callable[[str, str], object]):
    """
    `storage`, each of whose methods in BACKEND_METHODS calls `on_call(name, key)` before it does its work. Wrapped in
    place, each method stays sync or async: idemptx still calls a sync one in a worker thread, where `on_call` runs too.
    """
    for name in BACKEND_METHODS:
        method = getattr(storage, name)
        if inspect.iscoroutinefunction(method):

            async def watched(key, *args, _name=name, _method=method, **kwargs):
                on_call(_name, key)
                return await _method(key, *args, **kwargs)

        else:

            def watched(key, *args, _name=name, _method=method, **kwargs):
                on_call(_name, key)
                return _method(key, *args, **kwargs)

        setattr(storage, name, watched)
    return storage


def spy_on(storage) -> list[tuple[str, str]]:
    """Records (method, key) for every call idemptx makes to `storage`."""
    calls: list[tuple[str, str]] = []
    watch_backend_calls(storage, lambda name, key: calls.append((name, key)))
    return calls


def connections_in_use(storage) -> int:
    return len(storage.redis.connection_pool._in_use_connections)


# The kinds of backend_of_kind that run on Redis.
REDIS_KINDS = ['fakeredis', 'fakeredis-async', 'real-redis', 'real-redis-async']
FAKE_REDIS_KINDS, REAL_REDIS_KINDS = REDIS_KINDS[:2], REDIS_KINDS[2:]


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


async def response_seconds_left(storage, key: str) -> float:
    """How long the response stored for `key` has left before it expires, as the backend sees it."""
    if isinstance(storage, InMemoryBackend):
        return storage._store[key][0] - storage._now()
    return await resolve(storage.redis.pttl(storage._key(key))) / 1000


async def set_lock_seconds_left(storage, key: str, seconds: float) -> None:
    """Makes the lock on `key` expire `seconds` from now, as if time had passed, keeping its token."""
    if isinstance(storage, InMemoryBackend):
        storage._locks[key] = (storage._now() + seconds, storage._locks[key][1])
    else:
        assert await resolve(storage.redis.pexpire(storage._lock_key(key), round(seconds * 1000)))


async def backend_time(storage) -> float:
    """The time, in seconds, on the clock that the backend counts expiries with: Redis's TIME on Redis."""
    if isinstance(storage, InMemoryBackend):
        return storage._now()
    seconds, microseconds = await resolve(storage.redis.time())
    return seconds + microseconds / 1_000_000


# Redis sets an expiry, and tells the time left before it, in whole milliseconds of its clock: the time left that it
# reports may be short of the exact one by up to this much.
EXPIRY_RESOLUTION = 0.001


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


# The permissions docs/redis-compatibility.md lists under "ACL permissions", besides the key pattern: the commands the
# backends run, directly or inside their Lua scripts (Redis checks those against the user's ACL too).
DOCUMENTED_ACL_RULES = ('+get', '+set', '+del', '+pexpire', '+exists', '+evalsha', '+script|load')


# --------------------------------------------------------------------------- cancellation


def running_heartbeats() -> list:
    return [t for t in asyncio.all_tasks() if t.get_name().startswith('idemptx-heartbeat') and not t.done()]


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
        if cancel_scope.cancelled_caught:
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


# --------------------------------------------------------------------------- time


class FakeClock:
    def __init__(self, start: float = 1000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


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
