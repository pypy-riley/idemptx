"""
key_scope: idempotency keys scoped per user or tenant.

Races are ordered with events, never with sleeps. The gates are threading.Event objects, so that the same gate holds an
async def endpoint (which waits for it in a worker thread) and a plain def endpoint (which waits for it in its own
worker thread of Starlette's threadpool).
"""

import asyncio
import hashlib
import inspect
import json
import logging
import re
import sys
import threading
import time
import traceback
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial, wraps
from typing import Annotated, Any, Literal
from unittest.mock import Mock

import anyio.to_thread
import idemptx
import pydantic.fields
import pytest
from fastapi import (
    APIRouter,
    Body,
    Cookie,
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    Security,
    params,
)
from httpx import ASGITransport, AsyncClient
from idemptx import KeyScope, idempotent, install_exception_handlers
from idemptx import _key_scope_check as key_scope_check
from idemptx import decorator as decorator_module
from idemptx.backend import InMemoryBackend
from pydantic import Field
from starlette.authentication import AuthCredentials, AuthenticationBackend, SimpleUser
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.authentication import AuthenticationMiddleware

from tests import key_scope_markers

if sys.version_info >= (3, 14):
    # Lazily evaluated annotations: on earlier versions, importing it raises NameError.
    from tests import key_scope_deferred

STEP_TIMEOUT = 5
IDEMPOTENCY_KEY = 'key-scope-1'
# A made-up identity that must never show up in idemptx's log, an exception, a backend key or a task name.
SECRET_ID = 'fake-identity-5e1d0c37'
ENDPOINT_KINDS = ['async', 'def']
# Written with chr(): a lone surrogate, and two surrogates that JSON encodes like the single character U+1F511.
LONE_SURROGATE = chr(0xD800)
SURROGATE_PAIR = chr(0xD83D) + chr(0xDD11)
BACKEND_METHODS = ('get', 'set', 'acquire_lock', 'release_lock', 'refresh_lock', 'commit_result')

# (method, path, Idempotency-Key, scope, the bytes hashed, the digest): the four-item form of a scoped key, pinned so
# that it cannot change by accident either.
SCOPED_KEYS = [
    (
        'POST',
        '/payments',
        'k',
        'user-v1:42',
        b'["POST", "/payments", "k", "user-v1:42"]',
        'd0fb6c7e818c0881a9d898cef315b8841e7b1b8e80e9544f5d0fc78139f62be7',
    ),
    (
        'POST',
        '/payments',
        'k',
        'tenant-v1:acme',
        b'["POST", "/payments", "k", "tenant-v1:acme"]',
        '679af5d74d58e78b17147e177ec9fba6a44ed5d4405928ef2ec30ea2c2c46537',
    ),
    (
        'PATCH',
        '/ünïcödé',
        '鍵-🔑',
        'user-v1:🔑',
        b'["PATCH", "/\\u00fcn\\u00efc\\u00f6d\\u00e9", "\\u9375-\\ud83d\\udd11", "user-v1:\\ud83d\\udd11"]',
        '80a5367694224e209387af4390db1e9da8a5ce4702a546c58e9585de8bc5ff18',
    ),
    (
        'POST',
        '/orders',
        'k',
        '["user-v1", "42"]',
        b'["POST", "/orders", "k", "[\\"user-v1\\", \\"42\\"]"]',
        'e342e250ab088167ec0959eb912f8d5bf042a8023c1a0637914995914feade34',
    ),
]


# --------------------------------------------------------------------------- helpers


@dataclass(frozen=True)
class User:
    id: str


def authenticate(request: Request, x_user: str = Header()) -> User:
    """Stands in for a real authentication dependency: X-User is trusted here, and only in these tests."""
    user = User(x_user)
    request.state.user = user
    return user


def user_scope(request: Request) -> str:
    user: object = getattr(request.state, 'user', None)
    if not isinstance(user, User) or not user.id.strip():
        raise LookupError('no authenticated user in request.state')
    return f'user-v1:{user.id}'


def scope_digest(user_id: str, *, path: str = '/pay', key: str = IDEMPOTENCY_KEY) -> str:
    return decorator_module._storage_key('POST', path, key, scope=f'user-v1:{user_id}')


def client_for(app: FastAPI, *, raise_app_exceptions: bool = True) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=raise_app_exceptions), base_url='http://test'
    )


def headers(user: str | None = None, key: str | None = IDEMPOTENCY_KEY, **extra: str) -> dict[str, str]:
    result = dict(extra)
    if key is not None:
        result['Idempotency-Key'] = key
    if user is not None:
        result['X-User'] = user
    return result


def status(response) -> str | None:
    return response.headers.get('X-Idempotency-Status')


async def wait_for_thread_event(event: threading.Event) -> None:
    assert await asyncio.to_thread(event.wait, STEP_TIMEOUT), 'event not set'


async def wait_until(condition) -> None:
    """Waits until `condition()` holds (a state change, not a duration), failing after STEP_TIMEOUT."""
    deadline = time.monotonic() + STEP_TIMEOUT
    while not condition():
        assert time.monotonic() < deadline, 'condition not reached'
        await asyncio.sleep(0.001)


class Spy:
    """Records every call idemptx makes to a backend, as (method, key), and every request signature it computes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch):
        self.backend_calls: list[tuple[str, str]] = []
        self.signatures = 0
        real_hash_request = decorator_module.hash_request

        def counted_hash_request(*args, **kwargs):
            self.signatures += 1
            return real_hash_request(*args, **kwargs)

        monkeypatch.setattr(decorator_module, 'hash_request', counted_hash_request)

    def watch(self, storage):
        """Wraps the methods of `storage` in place, keeping each one sync or async, and returns it."""
        calls = self.backend_calls
        for name in BACKEND_METHODS:
            method = getattr(storage, name)
            if inspect.iscoroutinefunction(method):

                async def recorded(key, *args, _name=name, _method=method, **kwargs):
                    calls.append((_name, key))
                    return await _method(key, *args, **kwargs)

            else:

                def recorded(key, *args, _name=name, _method=method, **kwargs):
                    calls.append((_name, key))
                    return _method(key, *args, **kwargs)

            setattr(storage, name, recorded)
        return storage

    def keys(self) -> set[str]:
        return {key for _, key in self.backend_calls}


@pytest.fixture
def spy(monkeypatch):
    return Spy(monkeypatch)


class Gates:
    """Per-user gates: `entered[user]` is set when the endpoint starts for that user, and it waits for `release[user]`."""

    def __init__(self, *users: str):
        self.entered = {user: threading.Event() for user in users}
        self.release = {user: threading.Event() for user in users}

    def pass_through(self, user: str) -> None:
        if user in self.entered:
            self.entered[user].set()
            assert self.release[user].wait(STEP_TIMEOUT), 'gate not released'

    def release_all(self) -> None:
        for event in self.release.values():
            event.set()


class Running:
    """
    Requests sent as tasks while `gates` hold their endpoints. Leaving the block, whether the test passed or failed,
    releases every gate and waits for every task it started (cancelling one still running after STEP_TIMEOUT), and
    retrieves their exceptions: a failing test leaves no request running and no worker thread waiting on a gate, and
    reports its own assertion.
    """

    def __init__(self, gates: Gates):
        self.gates = gates
        self.tasks: list[asyncio.Task] = []

    def start(self, request: Awaitable[Any]) -> asyncio.Task:
        task = asyncio.ensure_future(request)
        self.tasks.append(task)
        return task

    async def __aenter__(self) -> 'Running':
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        self.gates.release_all()
        if self.tasks:
            _, still_running = await asyncio.wait(self.tasks, timeout=STEP_TIMEOUT)
            for task in still_running:
                task.cancel()
            await asyncio.gather(*self.tasks, return_exceptions=True)


def user_app(
    storage, kind: str, *, gates: Gates | None = None, runs: Counter | None = None, **options
) -> tuple[FastAPI, Counter]:
    """POST /pay, authenticated with `authenticate`, whose endpoint returns the user it ran for."""
    app = FastAPI()
    install_exception_handlers(app)
    runs = Counter() if runs is None else runs
    options.setdefault('key_scope', user_scope)

    def run(user: User) -> dict[str, str]:
        runs[user.id] += 1
        if gates is not None:
            gates.pass_through(user.id)
        return {'paid_by': user.id}

    if kind == 'async':

        @app.post('/pay')
        @idempotent(storage, **options)
        async def pay(request: Request, user: User = Depends(authenticate)):
            return await asyncio.to_thread(run, user)

    else:

        @app.post('/pay')
        @idempotent(storage, **options)
        def pay_sync(request: Request, user: User = Depends(authenticate)):
            return run(user)

    return app, runs


# --------------------------------------------------------------------------- the key


@pytest.mark.parametrize(('method', 'path', 'key', 'scope', 'material', 'digest'), SCOPED_KEYS)
def test_scoped_key_is_four_json_items_hashed(method, path, key, scope, material, digest):
    assert json.dumps([method.upper(), path, key, scope]).encode() == material
    assert hashlib.sha256(material).hexdigest() == digest
    assert decorator_module._storage_key(method, path, key, scope=scope) == digest


def test_scope_none_keeps_the_key_of_0_3_0_and_a_scope_changes_it():
    unscoped = decorator_module._storage_key('POST', '/pay', 'k')

    assert decorator_module._storage_key('POST', '/pay', 'k', scope=None) == unscoped
    assert hashlib.sha256(b'["POST", "/pay", "k"]').hexdigest() == unscoped
    assert decorator_module._storage_key('POST', '/pay', 'k', scope='user-v1:a') != unscoped
    assert decorator_module._storage_key('POST', '/pay', 'k', scope='user-v1:a') != decorator_module._storage_key(
        'POST', '/pay', 'k', scope='user-v1:b'
    )
    # The scope has a JSON item of its own: it cannot be confused with a key that contains it.
    assert decorator_module._storage_key('POST', '/pay', 'k', scope='x') != decorator_module._storage_key(
        'POST', '/pay', 'k", "x'
    )


# --------------------------------------------------------------------------- the forms key_scope can take


class FalseyScope:
    """A callable object that is false: key_scope must be tested against None, not for truth."""

    def __init__(self, calls: list[str]):
        self.calls = calls

    def __bool__(self) -> bool:
        return False

    def __call__(self, request: Request) -> str:
        self.calls.append('call')
        return user_scope(request)


class AsyncScope:
    def __init__(self, calls: list[str]):
        self.calls = calls

    async def __call__(self, request: Request) -> str:
        self.calls.append('call')
        return user_scope(request)


SCOPE_FORMS = [
    'def',
    'async',
    'lambda',
    'partial',
    'def-returning-coroutine',
    'def-returning-future',
    'falsey',
    'async-object',
]


def scope_of_form(form: str, calls: list[str], threads: list[bool], loop: asyncio.AbstractEventLoop):
    """A key_scope of the given form that records each call, and whether it ran on the event loop's thread."""
    loop_thread = threading.get_ident()
    completed = {user: loop.create_future() for user in ('alice', 'bob')}
    for user, future in completed.items():
        future.set_result(f'user-v1:{user}')

    def record() -> None:
        calls.append('call')
        threads.append(threading.get_ident() == loop_thread)

    async def awaited(request: Request) -> str:
        calls.append('await')
        return user_scope(request)

    def sync(request: Request) -> str:
        record()
        return user_scope(request)

    async def coroutine_function(request: Request) -> str:
        record()
        return user_scope(request)

    def returns_coroutine(request: Request):
        record()
        return awaited(request)

    def returns_future(request: Request):
        record()
        return completed[request.state.user.id]  # an asyncio Future that is already done

    def with_prefix(prefix: str, request: Request) -> str:
        record()
        return prefix + user_scope(request)

    return {
        'def': sync,
        'async': coroutine_function,
        'lambda': lambda request: (record(), user_scope(request))[1],
        'partial': partial(with_prefix, 'v2-'),
        'def-returning-coroutine': returns_coroutine,
        'def-returning-future': returns_future,
        'falsey': FalseyScope(calls),
        'async-object': AsyncScope(calls),
    }[form]


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ENDPOINT_KINDS)
@pytest.mark.parametrize('form', SCOPE_FORMS)
async def test_every_form_of_key_scope_is_called_once_per_request_with_a_key(form, kind, spy):
    calls: list[str] = []
    threads: list[bool] = []
    scope = scope_of_form(form, calls, threads, asyncio.get_running_loop())
    storage = spy.watch(InMemoryBackend())
    app, runs = user_app(storage, kind, key_scope=scope)

    async with client_for(app) as http:
        first = await http.post('/pay', headers=headers('alice'))
        first_calls, calls[:] = list(calls), []
        retry = await http.post('/pay', headers=headers('alice'))
        retry_calls = list(calls)
        other = await http.post('/pay', headers=headers('bob'))

    awaited = form == 'def-returning-coroutine'
    assert first_calls == retry_calls == ['call'] + ['await'] * awaited
    assert (status(first), status(retry), status(other)) == ('new', 'hit', 'new')
    assert other.json() == {'paid_by': 'bob'}
    assert runs == {'alice': 1, 'bob': 1}
    prefix = 'v2-' if form == 'partial' else ''
    expected_keys = {
        decorator_module._storage_key('POST', '/pay', IDEMPOTENCY_KEY, scope=f'{prefix}user-v1:{user}')
        for user in ('alice', 'bob')
    }
    assert spy.keys() == expected_keys
    # A plain function runs in the threadpool, as FastAPI runs sync dependencies; a coroutine function on the loop.
    if form in ('def', 'lambda', 'partial', 'def-returning-coroutine', 'def-returning-future'):
        assert threads and not any(threads)
    elif form == 'async':
        assert threads and all(threads)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ENDPOINT_KINDS)
@pytest.mark.parametrize('required', [True, False])
@pytest.mark.parametrize('key', [None, ''])
async def test_request_without_a_key_never_calls_key_scope_or_the_backend(key, required, kind, spy):
    calls: list[str] = []

    def scope(request: Request) -> str:
        calls.append('call')
        return user_scope(request)

    storage = spy.watch(InMemoryBackend())
    app, runs = user_app(storage, kind, key_scope=scope, required=required)

    async with client_for(app) as http:
        response = await http.post('/pay', headers=headers('alice', key=key))

    if required:
        assert response.status_code == 400
        assert runs == {}
    else:
        assert response.status_code == 200
        assert response.json() == {'paid_by': 'alice'}
        assert status(response) is None
        assert runs == {'alice': 1}
    assert calls == []
    assert spy.backend_calls == []
    assert spy.signatures == 0


@pytest.mark.asyncio
async def test_scope_is_resolved_once_before_the_signature_and_outside_the_claim_loop(spy):
    """A lease lost before the endpoint started makes the request claim the key again, with the same scope."""
    calls: list[str] = []
    order: list[str] = []
    storage = spy.watch(InMemoryBackend())
    lost_once = []
    real_refresh = storage.refresh_lock

    def refresh_lock(key, ttl, token):
        order.append('refresh_lock')
        if not lost_once:
            lost_once.append(token)
            return False  # the lock was found gone before the endpoint started
        return real_refresh(key, ttl=ttl, token=token)

    storage.refresh_lock = refresh_lock
    real_hash_request = decorator_module.hash_request

    def scope(request: Request) -> str:
        calls.append('call')
        order.append('scope')
        return user_scope(request)

    def hash_request(*args, **kwargs):
        order.append('signature')
        return real_hash_request(*args, **kwargs)

    app, runs = user_app(storage, 'async', key_scope=scope, wait_timeout=STEP_TIMEOUT)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(decorator_module, 'hash_request', hash_request)
        async with client_for(app) as http:
            response = await http.post('/pay', headers=headers('alice'))

    assert status(response) == 'new'
    assert runs == {'alice': 1}
    assert calls == ['call']
    assert order[:2] == ['scope', 'signature']
    assert order.count('refresh_lock') >= 2  # the first lease was lost, the second one confirmed
    assert [name for name, _ in spy.backend_calls].count('acquire_lock') == 2
    assert spy.keys() == {scope_digest('alice')}


# --------------------------------------------------------------------------- isolation


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ENDPOINT_KINDS)
async def test_different_scopes_with_the_same_key_each_run_once(backend, kind):
    app, runs = user_app(backend, kind)

    async with client_for(app) as http:
        alice = await http.post('/pay', headers=headers('alice'))
        bob = await http.post('/pay', headers=headers('bob'))
        alice_retry = await http.post('/pay', headers=headers('alice'))
        bob_retry = await http.post('/pay', headers=headers('bob'))

    assert [status(r) for r in (alice, bob, alice_retry, bob_retry)] == ['new', 'new', 'hit', 'hit']
    assert alice.json() == alice_retry.json() == {'paid_by': 'alice'}
    assert bob.json() == bob_retry.json() == {'paid_by': 'bob'}
    assert alice_retry.content == alice.content
    assert runs == {'alice': 1, 'bob': 1}


@pytest.mark.asyncio
@pytest.mark.parametrize('drop_scope', [False, True])
async def test_isolation_comes_from_the_scope_in_the_key(monkeypatch, drop_scope):
    """With the scope left out of the key, the same requests share one response: the test above would fail."""
    if drop_scope:
        real_storage_key = decorator_module._storage_key
        monkeypatch.setattr(
            decorator_module,
            '_storage_key',
            lambda method, path, key, *, scope=None: real_storage_key(method, path, key),
        )
    app, runs = user_app(InMemoryBackend(), 'async')

    async with client_for(app) as http:
        alice = await http.post('/pay', headers=headers('alice'))
        bob = await http.post('/pay', headers=headers('bob'))

    if drop_scope:
        assert (status(bob), bob.json(), runs) == ('hit', {'paid_by': 'alice'}, {'alice': 1})
    else:
        assert (status(alice), status(bob), bob.json(), runs) == (
            'new',
            'new',
            {'paid_by': 'bob'},
            {'alice': 1, 'bob': 1},
        )


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ENDPOINT_KINDS)
async def test_same_scope_sent_concurrently_runs_once(backend, kind):
    gates = Gates('alice')
    app, runs = user_app(backend, kind, gates=gates)

    async with client_for(app) as http:
        async with Running(gates) as running:
            first = running.start(http.post('/pay', headers=headers('alice')))
            await wait_for_thread_event(gates.entered['alice'])
            concurrent = await http.post('/pay', headers=headers('alice'))
        first_response = await first
        after = await http.post('/pay', headers=headers('alice'))

    assert concurrent.status_code == 409
    assert concurrent.headers['Retry-After'] == '1'
    assert status(first_response) == 'new'
    assert status(after) == 'hit'
    assert after.content == first_response.content
    assert runs == {'alice': 1}


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ENDPOINT_KINDS)
async def test_different_scopes_sent_concurrently_do_not_block_each_other(backend, kind):
    gates = Gates('alice', 'bob')
    app, runs = user_app(backend, kind, gates=gates)

    async with client_for(app) as http:
        async with Running(gates) as running:
            alice = running.start(http.post('/pay', headers=headers('alice')))
            bob = running.start(http.post('/pay', headers=headers('bob')))
            # Both endpoints are running at the same time, with the same Idempotency-Key.
            await wait_for_thread_event(gates.entered['alice'])
            await wait_for_thread_event(gates.entered['bob'])
        responses = await asyncio.gather(alice, bob)

    assert [status(r) for r in responses] == ['new', 'new']
    assert [r.json() for r in responses] == [{'paid_by': 'alice'}, {'paid_by': 'bob'}]
    assert runs == {'alice': 1, 'bob': 1}


@pytest.mark.asyncio
async def test_waiting_and_every_backend_call_stay_within_the_scope(backend, spy):
    """wait_timeout waits for a request of the same scope only, and each scope uses one digest throughout."""
    spy.watch(backend)
    gates = Gates('alice')
    app, runs = user_app(backend, 'async', gates=gates, wait_timeout=STEP_TIMEOUT)

    async with client_for(app) as http:
        async with Running(gates) as running:
            first = running.start(http.post('/pay', headers=headers('alice')))
            await wait_for_thread_event(gates.entered['alice'])
            waiter = running.start(http.post('/pay', headers=headers('alice')))
            # The waiter has tried the lock and found it taken: it waits for the first request.
            await wait_until(lambda: spy.backend_calls.count(('acquire_lock', scope_digest('alice'))) >= 2)
            assert not waiter.done()
            # Another user with the same key does not wait for alice's request.
            bob = await http.post('/pay', headers=headers('bob'))
            assert not waiter.done()
        first_response, waiter_response = await asyncio.gather(first, waiter)

    assert (status(first_response), status(waiter_response), status(bob)) == ('new', 'hit', 'new')
    assert waiter_response.content == first_response.content
    assert runs == {'alice': 1, 'bob': 1}
    assert spy.keys() == {scope_digest('alice'), scope_digest('bob')}
    alice_methods = {name for name, key in spy.backend_calls if key == scope_digest('alice')}
    assert {'get', 'acquire_lock', 'refresh_lock', 'commit_result'} <= alice_methods


# --------------------------------------------------------------------------- renewed credentials


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('signature_headers', 'retry_status'), [(('cookie',), 200), (('authorization', 'cookie'), 422)]
)
async def test_retry_with_a_renewed_token(backend, signature_headers, retry_status):
    """With a scope from the authenticated user, leaving authorization out of the signature lets a renewed token replay."""
    app, runs = user_app(backend, 'async', signature_headers=signature_headers)

    async with client_for(app) as http:
        first = await http.post('/pay', headers=headers('alice', Authorization='Bearer old-token'))
        retry = await http.post('/pay', headers=headers('alice', Authorization='Bearer renewed-token'))

    assert status(first) == 'new'
    assert retry.status_code == retry_status
    if retry_status == 200:
        assert status(retry) == 'hit'
        assert retry.content == first.content
    assert runs == {'alice': 1}


# --------------------------------------------------------------------------- where the identity comes from

WRITERS = ['def', 'async', 'yield', 'async-yield']
SOURCES = ['parameter', 'nested', 'route', 'router', 'include_router']


def writer_of(writer: str, events: list[str], written: list[tuple[Request, User]]):
    """A dependency of the given form that authenticates X-User and puts the user in request.state."""

    def write(request: Request) -> User:
        events.append('auth')
        user = User(request.headers['x-user'])
        request.state.user = user
        written.append((request, user))
        return user

    async def write_async(request: Request) -> User:
        return write(request)

    def write_yield(request: Request):
        try:
            yield write(request)
        finally:
            events.append('cleanup')

    async def write_async_yield(request: Request):
        try:
            yield write(request)
        finally:
            events.append('cleanup')

    return {'def': write, 'async': write_async, 'yield': write_yield, 'async-yield': write_async_yield}[writer]


def endpoint_of(kind: str, handle, dependency=None):
    """An endpoint of the given kind that returns handle(request), with a parameter that depends on `dependency`."""
    if dependency is None:
        if kind == 'async':

            async def endpoint(request: Request):
                return handle(request)

            return endpoint

        def endpoint_sync(request: Request):
            return handle(request)

        return endpoint_sync

    if kind == 'async':

        async def endpoint_with_dependency(request: Request, identity: object = Depends(dependency)):
            return handle(request)

        return endpoint_with_dependency

    def endpoint_sync_with_dependency(request: Request, identity: object = Depends(dependency)):
        return handle(request)

    return endpoint_sync_with_dependency


def add_route(app: FastAPI, source: str, endpoint, dependency) -> str:
    """Adds POST /pay with the writer `dependency` declared where `source` says, and returns the path to call."""
    on = [Depends(dependency)]
    if source not in ('router', 'include_router'):
        app.add_api_route('/pay', endpoint, methods=['POST'], dependencies=on if source == 'route' else [])
        return '/pay'
    router = APIRouter(dependencies=on if source == 'router' else [])
    router.add_api_route('/pay', endpoint, methods=['POST'])
    app.include_router(router, prefix='/api', dependencies=on if source == 'include_router' else [])
    return '/api/pay'


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ENDPOINT_KINDS)
@pytest.mark.parametrize('writer', WRITERS)
@pytest.mark.parametrize('source', SOURCES)
async def test_scope_reads_the_identity_a_dependency_put_in_request_state(source, writer, kind):
    events: list[str] = []
    written: list[tuple[Request, User]] = []
    dependency = writer_of(writer, events, written)

    def nested(user: User = Depends(dependency)) -> str:
        events.append('nested')
        return user.id

    def scope(request: Request) -> str:
        # The Request and the user that the dependency wrote for this very request.
        assert request is written[-1][0] and request.state.user is written[-1][1]
        events.append('scope')
        return user_scope(request)

    def handle(request: Request) -> str:
        events.append('handler')
        return request.state.user.id

    app = FastAPI()
    endpoint = endpoint_of(kind, handle, {'parameter': dependency, 'nested': nested}.get(source))
    path = add_route(app, source, idempotent(InMemoryBackend(), key_scope=scope)(endpoint), dependency)

    async with client_for(app) as http:
        for user, expected in (('alice', 'new'), ('alice', 'hit'), ('bob', 'new')):
            events.clear()
            response = await http.post(path, headers=headers(user))
            assert response.status_code == 200
            assert response.json() == user
            assert status(response) == expected
            assert events == (
                ['auth']
                + ['nested'] * (source == 'nested')
                + ['scope']
                + ['handler'] * (expected == 'new')
                + ['cleanup'] * ('yield' in writer)
            )
    # Each request wrote its own Request and User.
    assert len({id(request) for request, _ in written}) == 3


@pytest.mark.asyncio
async def test_adapter_dependency_shares_the_authenticated_user_with_the_scope():
    """The README's pattern: a dependency that wraps an authentication dependency it cannot change."""

    @dataclass(frozen=True)
    class Principal:
        id: str

    tokens = {'Bearer alice-token': Principal('alice'), 'Bearer bob-token': Principal('bob')}

    def current_user(authorization: str = Header()) -> Principal:
        principal = tokens.get(authorization)
        if principal is None:
            raise HTTPException(status_code=401)
        return principal

    def payment_user(request: Request, user: Principal = Depends(current_user)) -> Principal:
        request.state.payment_principal = user
        return user

    def payment_scope(request: Request) -> str:
        principal: object = getattr(request.state, 'payment_principal', None)
        if not isinstance(principal, Principal):
            raise LookupError('payment_user did not run')
        subject = principal.id
        if not isinstance(subject, str) or not subject.strip():
            raise ValueError('invalid user ID')
        return f'user-v1:{subject}'

    runs = Counter()
    app = FastAPI()

    @app.post('/payments')
    @idempotent(InMemoryBackend(), key_scope=payment_scope, signature_headers=('cookie',))
    async def create_payment(request: Request, owner: Principal = Depends(payment_user)):
        runs[owner.id] += 1
        return {'owner': owner.id}

    async with client_for(app, raise_app_exceptions=False) as http:
        alice = await http.post('/payments', headers=headers(Authorization='Bearer alice-token'))
        bob = await http.post('/payments', headers=headers(Authorization='Bearer bob-token'))
        alice_retry = await http.post('/payments', headers=headers(Authorization='Bearer alice-token'))
        anonymous = await http.post('/payments', headers=headers(Authorization='Bearer unknown'))
        # Overriding the authentication dependency, as a test would, still goes through the adapter.
        app.dependency_overrides[current_user] = lambda: Principal('carol')
        carol = await http.post('/payments', headers=headers(Authorization='Bearer anything'))
        carol_retry = await http.post('/payments', headers=headers(Authorization='Bearer anything-else'))

    assert [status(r) for r in (alice, bob, alice_retry)] == ['new', 'new', 'hit']
    assert bob.json() == {'owner': 'bob'}
    assert anonymous.status_code == 401
    assert (status(carol), status(carol_retry), carol.json()) == ('new', 'hit', {'owner': 'carol'})
    assert runs == {'alice': 1, 'bob': 1, 'carol': 1}


class HeaderAuthBackend(AuthenticationBackend):
    """Authenticates `Authorization: demo-<name>` as user <name>; anything else is anonymous."""

    def __init__(self, events: list[str]):
        self.events = events

    async def authenticate(self, conn):
        self.events.append('auth')
        authorization = conn.headers.get('authorization', '')
        if authorization.startswith('demo-'):
            return AuthCredentials(['authenticated']), SimpleUser(authorization.removeprefix('demo-'))
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize('mounted', [False, True])
async def test_scope_reads_the_user_of_authentication_middleware(mounted):
    events: list[str] = []

    def require_login(request: Request) -> None:
        if not request.user.is_authenticated:
            raise HTTPException(status_code=401)

    def middleware_scope(request: Request) -> str:
        events.append('scope')
        user = request.user
        if not isinstance(user, SimpleUser):
            raise LookupError('not authenticated')
        return f'user-v1:{user.username}'

    app = FastAPI()
    app.add_middleware(AuthenticationMiddleware, backend=HeaderAuthBackend(events))
    target = FastAPI() if mounted else app
    if mounted:
        app.mount('/child', target)

    @target.post('/pay', dependencies=[Depends(require_login)])
    @idempotent(InMemoryBackend(), key_scope=middleware_scope, signature_headers=())
    async def pay(request: Request):
        events.append('handler')
        return {'paid_by': request.user.username}

    path = '/child/pay' if mounted else '/pay'
    async with client_for(app) as http:
        alice = await http.post(path, headers=headers(Authorization='demo-alice'))
        alice_retry = await http.post(path, headers=headers(Authorization='demo-alice'))
        bob = await http.post(path, headers=headers(Authorization='demo-bob'))
        anonymous = await http.post(path, headers=headers())

    assert [status(r) for r in (alice, alice_retry, bob)] == ['new', 'hit', 'new']
    assert bob.json() == {'paid_by': 'bob'}
    assert anonymous.status_code == 401
    assert events == ['auth', 'scope', 'handler', 'auth', 'scope', 'auth', 'scope', 'handler', 'auth']


@pytest.mark.asyncio
async def test_mounted_app_does_not_get_the_dependencies_of_the_parent_app(spy, caplog):
    """A sub-application mounted with app.mount() runs none of the parent's dependencies: the scope finds no user."""
    events: list[str] = []

    def parent_authentication(request: Request) -> None:
        events.append('parent')
        request.state.user = User('alice')

    app = FastAPI(dependencies=[Depends(parent_authentication)])
    child = FastAPI()
    app.mount('/child', child)

    @child.post('/pay')
    @idempotent(spy.watch(InMemoryBackend()), key_scope=user_scope)
    async def pay(request: Request):
        events.append('handler')

    async with client_for(app, raise_app_exceptions=False) as http:
        response = await http.post('/child/pay', headers=headers())

    assert response.status_code == 500
    assert events == []
    assert spy.backend_calls == []
    assert spy.signatures == 0
    # The route's own path template only: what the request matched before it (root_path) is never logged.
    assert 'key_scope user_scope failed for POST /pay: raised (LookupError).' in caplog.text


def scope_without_user(request: Request) -> str:
    raise LookupError(f'no user for {request.url.path}')


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('mounts', 'path'),
    [
        (['/tenants/{tenant}'], f'/tenants/{SECRET_ID}/orders/{SECRET_ID}-order/pay'),
        (['/regions/{region}', '/tenants/{tenant}'], f'/regions/{SECRET_ID}-region/tenants/{SECRET_ID}/orders/o-1/pay'),
    ],
    ids=['dynamic-mount', 'nested-dynamic-mounts'],
)
async def test_log_names_the_route_template_and_no_value_a_mount_matched(mounts, path, caplog):
    """
    Starlette appends the part of the path that a Mount matched, its parameters' values included, to root_path: the log
    names the route's own template only, never root_path, so no tenant or region from the path reaches it.
    """
    innermost = FastAPI()

    @innermost.post('/orders/{order_id}/pay')
    @idempotent(InMemoryBackend(), key_scope=scope_without_user)
    async def pay(request: Request, order_id: str):
        raise AssertionError('the endpoint must not run')

    app = innermost
    for mount in reversed(mounts):
        parent = FastAPI()
        parent.mount(mount, app)
        app = parent

    with caplog.at_level(logging.ERROR, logger='idemptx'):
        async with client_for(app, raise_app_exceptions=False) as http:
            response = await http.post(path, headers=headers())

    assert response.status_code == 500
    records = [r.getMessage() for r in caplog.records if r.name.startswith('idemptx')]
    assert len(records) == 1
    assert records[0].startswith(
        'key_scope scope_without_user failed for POST /orders/{order_id}/pay: raised (LookupError).'
    )
    assert SECRET_ID not in caplog.text


# --------------------------------------------------------------------------- failures


def started_coroutine_whose_cleanup_raises():
    """A coroutine paused at its first await, whose finally clause raises when idemptx closes it."""

    async def paused() -> str:
        try:
            await asyncio.Event().wait()
        finally:
            raise ValueError(f'cleanup failed for {SECRET_ID}')
        return SECRET_ID

    coroutine = paused()
    coroutine.send(None)
    return coroutine


def failing_scope(case: str, loop: asyncio.AbstractEventLoop):
    """A key_scope that fails in the given way; SECRET_ID is in every value it returns and every message it raises."""

    async def returns_coroutine(request: Request):
        async def inner() -> str:
            return SECRET_ID

        return inner()

    async def returns_started_coroutine(request: Request):
        return started_coroutine_whose_cleanup_raises()

    inner, outer = loop.create_future(), loop.create_future()
    inner.set_result(SECRET_ID)
    outer.set_result(inner)

    def returns_nested_future(request: Request):
        return outer  # done, and its result is another Future

    def raises(request: Request) -> str:
        raise ValueError(f'no tenant for {SECRET_ID}')

    def raises_unicode_error(request: Request) -> str:
        # Raised by the function itself, so 'raised': the check of the result's encoding is not what failed.
        return str.encode(f'user-v1:{SECRET_ID}{LONE_SURROGATE}', 'utf-8').decode()

    def returning(value):
        return lambda request: value

    return {
        'coroutine-whose-cleanup-raises': returns_started_coroutine,
        'claims-to-be-str': returning(Mock(spec=str)),
        'missing-state': user_scope,
        'none': returning(None),
        'int': returning(42),
        'bytes': returning(SECRET_ID.encode()),
        'dict': returning({'user': SECRET_ID}),
        'empty': returning(''),
        'blank': returning(' \t\n'),
        'lone-surrogate': returning(f'user-v1:{SECRET_ID}{LONE_SURROGATE}'),
        'surrogate-pair': returning(f'user-v1:{SECRET_ID}{SURROGATE_PAIR}'),
        'raises': raises,
        'raises-unicode-error': raises_unicode_error,
        'future-after-one-await': returns_nested_future,
        'coroutine-after-one-await': returns_coroutine,
    }[case]


FAILURES = {
    'missing-state': ('raised', 'LookupError'),
    'none': ('wrong type', 'NoneType'),
    'int': ('wrong type', 'int'),
    'bytes': ('wrong type', 'bytes'),
    'dict': ('wrong type', 'dict'),
    'empty': ('empty', 'str'),
    'blank': ('empty', 'str'),
    'lone-surrogate': ('invalid unicode', 'str'),
    'surrogate-pair': ('invalid unicode', 'str'),
    'raises': ('raised', 'ValueError'),
    'raises-unicode-error': ('raised', 'UnicodeEncodeError'),
    'future-after-one-await': ('wrong type', 'Future'),
    'coroutine-after-one-await': ('wrong type', 'coroutine'),
    'coroutine-whose-cleanup-raises': ('wrong type', 'coroutine'),
    'claims-to-be-str': ('wrong type', 'Mock'),
}


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ENDPOINT_KINDS)
@pytest.mark.parametrize('case', list(FAILURES))
async def test_failing_scope_answers_500_before_the_signature_the_backend_or_the_endpoint(case, kind, spy, caplog):
    scope = failing_scope(case, asyncio.get_running_loop())
    storage = spy.watch(InMemoryBackend())
    runs = Counter()
    app = FastAPI()
    install_exception_handlers(app)

    def run(request: Request) -> dict[str, bool]:
        runs['endpoint'] += 1
        return {'ok': True}

    # No dependency writes request.state.user: the 'missing-state' case finds none.
    if kind == 'async':

        @app.post('/tenants/{tenant_id}/pay')
        @idempotent(storage, key_scope=scope)
        async def pay(tenant_id: str, request: Request):
            return run(request)

    else:

        @app.post('/tenants/{tenant_id}/pay')
        @idempotent(storage, key_scope=scope)
        def pay_sync(tenant_id: str, request: Request):
            return run(request)

    path = f'/tenants/{SECRET_ID}/pay'
    async with client_for(app, raise_app_exceptions=False) as http:
        response = await http.post(path, headers=headers(SECRET_ID), json={'user': SECRET_ID})
    with caplog.at_level(logging.ERROR, logger='idemptx'):
        caplog.clear()
        async with client_for(app) as http:
            with pytest.raises(RuntimeError) as raised:
                await http.post(path, headers=headers(SECRET_ID), json={'user': SECRET_ID})

    assert response.status_code == 500
    assert runs == {}
    assert spy.backend_calls == []
    assert spy.signatures == 0
    # One error, with the function's name, the route's path template (not the path, which holds SECRET_ID), the
    # category and the type, and nothing else.
    problem, type_name = FAILURES[case]
    records = [r for r in caplog.records if r.name.startswith('idemptx')]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    assert records[0].exc_info is None and records[0].stack_info is None
    assert (
        records[0]
        .getMessage()
        .startswith(
            f'key_scope {scope.__qualname__} failed for POST /tenants/{{tenant_id}}/pay: {problem} ({type_name}).'
        )
    )
    # The RuntimeError carries a fixed message and no trace of the original exception.
    error = raised.value
    assert str(error) == decorator_module._KEY_SCOPE_FAILED
    assert error.__cause__ is None and error.__context__ is None and error.__suppress_context__
    for text in (caplog.text, response.text, ''.join(traceback.format_exception(error))):
        assert SECRET_ID not in text


@pytest.mark.asyncio
async def test_result_whose_cleanup_raises_still_fails_with_the_fixed_error(caplog):
    """Closing a returned coroutine runs its finally clause: what that raises is dropped, and the coroutine is closed."""
    returned = []

    async def scope(request: Request):
        returned.append(started_coroutine_whose_cleanup_raises())
        return returned[-1]

    with caplog.at_level(logging.ERROR, logger='idemptx'), pytest.raises(RuntimeError) as raised:
        await decorator_module._resolve_key_scope(scope, True, 'scope', direct_request())

    error = raised.value
    assert str(error) == decorator_module._KEY_SCOPE_FAILED
    assert error.__cause__ is None and error.__context__ is None
    assert inspect.getcoroutinestate(returned[0]) == inspect.CORO_CLOSED
    assert 'cleanup failed' not in caplog.text and SECRET_ID not in caplog.text
    assert 'cleanup failed' not in ''.join(traceback.format_exception(error))
    assert 'key_scope scope failed for POST <unknown>: wrong type (coroutine).' in caplog.text


@pytest.mark.asyncio
async def test_check_of_the_result_that_raises_fails_with_the_fixed_error(monkeypatch, caplog):
    def broken_check(scope: object) -> str | None:
        raise TypeError(f'cannot check {SECRET_ID}')

    monkeypatch.setattr(decorator_module, '_key_scope_problem', broken_check)

    with caplog.at_level(logging.ERROR, logger='idemptx'), pytest.raises(RuntimeError) as raised:
        await decorator_module._resolve_key_scope(lambda request: 'user-v1:42', False, 'scope', direct_request())

    assert raised.value.__context__ is None and raised.value.__cause__ is None
    assert 'key_scope scope failed for POST <unknown>: invalid result (str).' in caplog.text
    assert SECRET_ID not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('exception_class', [HTTPException, StarletteHTTPException])
@pytest.mark.parametrize('form', ['def', 'async'])
async def test_http_exception_from_key_scope_reaches_the_client_as_it_is(form, exception_class, spy, caplog):
    """A 401 or 403 the application raises keeps its status and headers, and nothing else happens."""

    def deny(request: Request) -> str:
        raise exception_class(status_code=401, detail='sign in first', headers={'WWW-Authenticate': 'Bearer'})

    async def deny_async(request: Request) -> str:
        return deny(request)

    app, runs = user_app(spy.watch(InMemoryBackend()), 'async', key_scope=deny if form == 'def' else deny_async)
    async with client_for(app) as http:
        response = await http.post('/pay', headers=headers('alice'))

    assert response.status_code == 401
    assert response.headers['WWW-Authenticate'] == 'Bearer'
    assert response.json() == {'detail': 'sign in first'}
    assert runs == {}
    assert spy.backend_calls == []
    assert spy.signatures == 0
    assert [r for r in caplog.records if r.name.startswith('idemptx')] == []


@pytest.mark.asyncio
async def test_plain_function_scope_does_not_wait_for_the_threadpool_of_endpoints():
    """Plain-function endpoints and dependencies may take every thread of Starlette's threadpool: key_scope has its own."""
    default_limiter = anyio.to_thread.current_default_thread_limiter()
    original_tokens = default_limiter.total_tokens
    busy, release = threading.Event(), threading.Event()
    scope_threads: list[int] = []

    async def authenticate_async(request: Request, x_user: str = Header()) -> User:
        request.state.user = User(x_user)
        return request.state.user

    def plain_scope(request: Request) -> str:
        scope_threads.append(threading.get_ident())
        return user_scope(request)

    app = FastAPI()

    @app.post('/pay')
    @idempotent(InMemoryBackend(), key_scope=plain_scope)
    async def pay(request: Request, user: User = Depends(authenticate_async)):
        return {'paid_by': user.id}

    default_limiter.total_tokens = 1
    gates = Gates()
    gates.release['blocker'] = release
    try:
        async with Running(gates) as running:
            # A slow plain-function endpoint, say, holds the only thread of the default limiter.
            blocker = running.start(anyio.to_thread.run_sync(lambda: (busy.set(), release.wait(STEP_TIMEOUT))))
            await wait_for_thread_event(busy)
            assert default_limiter.borrowed_tokens == default_limiter.total_tokens
            async with client_for(app) as http:
                first = await asyncio.wait_for(http.post('/pay', headers=headers('alice')), STEP_TIMEOUT)
                retry = await asyncio.wait_for(http.post('/pay', headers=headers('alice')), STEP_TIMEOUT)
            assert not blocker.done()
    finally:
        default_limiter.total_tokens = original_tokens
    await blocker

    assert (status(first), status(retry)) == ('new', 'hit')
    assert len(scope_threads) == 2 and threading.get_ident() not in scope_threads


@pytest.mark.asyncio
async def test_surrogates_cannot_make_a_scope_collide_with_another_one():
    """Two surrogates and the one character they stand for encode alike in JSON: the surrogates are refused."""
    assert len(SURROGATE_PAIR) == 2 and len('\U0001f511') == 1
    assert json.dumps([SURROGATE_PAIR]) == json.dumps(['\U0001f511'])
    scopes = {'valid': 'user-v1:\U0001f511', 'surrogates': f'user-v1:{SURROGATE_PAIR}'}
    runs = Counter()
    app = FastAPI()

    @app.post('/pay')
    @idempotent(InMemoryBackend(), key_scope=lambda request: scopes[request.headers['x-user']], signature_headers=())
    async def pay(request: Request):
        runs[request.headers['x-user']] += 1
        return {'paid_by': request.headers['x-user']}

    async with client_for(app, raise_app_exceptions=False) as http:
        valid = await http.post('/pay', headers=headers('valid'))
        surrogates = await http.post('/pay', headers=headers('surrogates'))

    assert status(valid) == 'new'
    assert surrogates.status_code == 500  # not the valid scope's response
    assert runs == {'valid': 1}


@pytest.mark.asyncio
async def test_cancellation_while_the_scope_runs_propagates(spy):
    entered = asyncio.Event()
    outcome: list[str] = []

    async def slow_scope(request: Request) -> str:
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            outcome.append('cancelled')
            raise
        return 'never'

    app, runs = user_app(spy.watch(InMemoryBackend()), 'async', key_scope=slow_scope)
    async with client_for(app) as http:
        task = asyncio.create_task(http.post('/pay', headers=headers('alice')))
        await asyncio.wait_for(entered.wait(), STEP_TIMEOUT)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert outcome == ['cancelled']
    assert runs == {}
    assert spy.backend_calls == []
    assert spy.signatures == 0


# --------------------------------------------------------------------------- privacy


@pytest.mark.asyncio
async def test_scope_never_appears_in_logs_backend_keys_stored_records_or_task_names(caplog, spy):
    storage = InMemoryBackend()
    spy.watch(storage)
    gates = Gates(SECRET_ID)
    app, runs = user_app(storage, 'async', gates=gates)
    caplog.set_level(logging.DEBUG)

    async with client_for(app) as http:
        async with Running(gates) as running:
            first = running.start(http.post('/pay', headers=headers(SECRET_ID)))
            await wait_for_thread_event(gates.entered[SECRET_ID])
            task_names = [task.get_name() for task in asyncio.all_tasks()]
        await first
        retry = await http.post('/pay', headers=headers(SECRET_ID))

    assert status(retry) == 'hit'
    assert any(name.startswith('idemptx-heartbeat:') for name in task_names)
    assert not any(SECRET_ID in name for name in task_names)
    assert not any(SECRET_ID in key for key in spy.keys())
    stored = json.dumps({key: entry[1] for key, entry in storage._store.items()})
    assert SECRET_ID not in json.dumps(list(storage._store)) and SECRET_ID in retry.text  # the body is the endpoint's
    assert 'user-v1' not in stored
    assert [r for r in caplog.records if r.name.startswith('idemptx')] == []


# --------------------------------------------------------------------------- calling the decorated function directly


def direct_request(key: str | None = IDEMPOTENCY_KEY) -> Request:
    raw_headers = [] if key is None else [(b'idempotency-key', key.encode())]
    request = Request({'type': 'http', 'method': 'POST', 'path': '/pay', 'headers': raw_headers, 'query_string': b''})
    request.state.user = User('alice')
    return request


@pytest.mark.asyncio
async def test_decorated_function_called_directly_uses_the_scope_of_the_request_it_gets(caplog):
    storage = InMemoryBackend()

    @idempotent(storage, key_scope=user_scope, validate_signature=False)
    async def pay(request: Request):
        return {'paid_by': request.state.user.id}

    @idempotent(storage, key_scope=lambda request: 1 / 0)
    async def broken(request: Request):
        return {}

    response = await pay(direct_request())
    with pytest.raises(RuntimeError):
        await broken(direct_request())

    assert status(response) == 'new'
    assert list(storage._store) == [scope_digest('alice')]
    # Without a route, the log has no path template to name.
    assert '.<lambda> failed for POST <unknown>: raised (ZeroDivisionError).' in caplog.text


# --------------------------------------------------------------------------- checks when the decorator is applied


class ScopeClass:
    def __init__(self, request: Request):
        self.request = request


class Secretive:
    """Not callable, and its repr is a secret."""

    def __repr__(self) -> str:
        return SECRET_ID


def scope_without_parameters() -> str:
    return 'user-v1:everyone'


def scope_with_two_parameters(request: Request, arguments: dict) -> str:
    return f'user-v1:{arguments["user"]}'


def scope_with_keyword_only_request(*, request: Request) -> str:
    return user_scope(request)


def scope_with_depends_default(request: Request, user: User = Depends(authenticate)) -> str:
    return f'user-v1:{user}'


def scope_with_security_default(request: Request, user: User = Security(authenticate, scopes=['pay'])) -> str:
    return f'user-v1:{user}'


def scope_with_header_default(request: Request, x_tenant_id: str = Header()) -> str:
    return f'tenant-v1:{x_tenant_id}'


def scope_with_query_default(request: Request, tenant: str = Query('acme')) -> str:
    return f'tenant-v1:{tenant}'


def scope_with_unresolvable_annotation(request: Request, prefix: 'NotDefinedAnywhere' = 'user-v1') -> str:  # noqa: F821
    return f'{prefix}:{request.state.user.id}'


def scope_with_unresolvable_annotation_and_marker(
    request: Request,
    tenant: 'NotDefinedAnywhere' = Header(),  # noqa: F821
) -> str:
    return f'tenant-v1:{tenant}'


class CallableWithMarker:
    def __call__(self, request: Request, x_tenant_id: str = Header()) -> str:
        return f'tenant-v1:{x_tenant_id}'


class CallableWithAnnotatedMarker:
    def __call__(self, request: Request, x_tenant_id: Annotated[str, Header()] = '') -> str:
        return f'tenant-v1:{x_tenant_id}'


class UnreadableSignatureWithMarker:
    """Its __signature__ cannot be read, which must not hide the marker of its __call__."""

    __signature__ = 'not a signature'

    def __call__(self, request: Request, x_tenant_id: str = Header()) -> str:
        return f'tenant-v1:{x_tenant_id}'


class SignatureClaimingTheRequest:
    """Its __signature__ says it takes the Request; its __call__, which runs, takes nothing."""

    __signature__ = inspect.Signature([inspect.Parameter('request', inspect.Parameter.POSITIONAL_ONLY)])

    def __call__(self) -> str:
        return 'user-v1:everyone'


@wraps(user_scope)
def wrapper_with_marker(request: Request, x_tenant_id: str = Header()) -> str:
    """functools.wraps makes it look like user_scope; what runs is this function and its Header()."""
    return f'tenant-v1:{x_tenant_id}'


@wraps(scope_with_depends_default)
def wrapper_of_function_with_marker(*args: Any, **kwargs: Any) -> str:
    return scope_with_depends_default(*args, **kwargs)


@wraps(user_scope)
def wrapper_without_parameters() -> str:
    """functools.wraps makes it look like user_scope, which takes the Request; this function takes nothing."""
    return 'user-v1:everyone'


def scope_with_marker_after_variadic(*args: Request, x_tenant_id: str = Header()) -> str:
    return f'tenant-v1:{x_tenant_id}'


def scope_taking_user_first(user: object, request: Request) -> str:
    return f'user-v1:{user}'


def scope_with_option(request: Request, option: object = None) -> str:
    return f'user-v1:{option}'


def scope_with_unreadable_signature(request: Request) -> str:
    return user_scope(request)


scope_with_unreadable_signature.__signature__ = 'not a signature'  # type: ignore[attr-defined]


def scope_taking_one_argument(request: Request) -> str:
    return user_scope(request)


class ScopeMethods:
    def scope(self, request: Request) -> str:
        return user_scope(request)

    def scope_with_marker(self, request: Request, x_tenant_id: str = Header()) -> str:
        return f'tenant-v1:{x_tenant_id}'


def wrapped_too_deep():
    """user_scope under 70 layers of functools.wraps."""
    scope = user_scope
    for _ in range(70):
        scope = wraps(scope)(lambda *args, _scope=scope: _scope(*args))
    return scope


def scope_wrapping_itself(request: Request) -> str:
    return user_scope(request)


scope_wrapping_itself.__wrapped__ = scope_wrapping_itself  # type: ignore[attr-defined]

# A string annotation that names itself: following it never ends.
SELF_REFERENCE = 'SELF_REFERENCE'


def scope_with_self_referencing_annotation(request: Request, value: 'SELF_REFERENCE' = None) -> str:
    return user_scope(request)


def scope_with_forward_reference_inside(
    request: Request,
    names: Annotated['NotDefinedAnywhere', 'documentation'] = None,  # noqa: F821 - typing makes it a ForwardRef
) -> str:
    return user_scope(request)


def scope_with_callable_annotation(request: Request, format_scope: Callable[[str], str] = str) -> str:
    return format_scope(user_scope(request))


def scope_with_literal_annotation(
    request: Request, mode: Literal['ANNOTATED_ONLY_FOR_TYPE_CHECKING[str, Header()]', 'plain'] = 'plain'
) -> str:
    # Literal's arguments are values, not annotations: this one is a str that looks like one.
    return user_scope(request)


NOT_A_FUNCTION = 'got an object of type'
NOT_ONE_ARGUMENT = 'can be called with the Request as its only argument'
NOT_A_DEPENDENCY = 'key_scope is not a FastAPI dependency'
UNRESOLVED_ANNOTATED = 'an annotation that may be an Annotated[...] with a FastAPI parameter'
TOO_DEEP = 'goes through more than 64 wrappers'
NO_SIGNATURE = 'its signature cannot be read'


@pytest.mark.parametrize(
    ('make_value', 'message_part'),
    [
        (lambda: Depends(user_scope), 'not Depends(...)'),
        (lambda: Depends(), 'not Depends(...)'),
        (lambda: Security(user_scope), 'Security(...)'),
        (lambda: ScopeClass, 'not a class'),
        (lambda: SECRET_ID, f'{NOT_A_FUNCTION} str'),
        (lambda: 42, f'{NOT_A_FUNCTION} int'),
        (Secretive, f'{NOT_A_FUNCTION} Secretive'),
        (lambda: scope_without_parameters, NOT_ONE_ARGUMENT),
        (lambda: scope_with_two_parameters, NOT_ONE_ARGUMENT),
        (lambda: scope_with_keyword_only_request, NOT_ONE_ARGUMENT),
        (lambda: key_scope_markers.annotated_depends_without_default, NOT_ONE_ARGUMENT),
        (lambda: scope_with_depends_default, NOT_A_DEPENDENCY),
        (lambda: scope_with_security_default, NOT_A_DEPENDENCY),
        (lambda: scope_with_header_default, NOT_A_DEPENDENCY),
        (lambda: scope_with_query_default, NOT_A_DEPENDENCY),
        (lambda: partial(scope_with_header_default), NOT_A_DEPENDENCY),
        (lambda: scope_with_unresolvable_annotation_and_marker, NOT_A_DEPENDENCY),
        (CallableWithMarker, NOT_A_DEPENDENCY),
        (CallableWithAnnotatedMarker, NOT_A_DEPENDENCY),
        (lambda: wrapper_with_marker, NOT_A_DEPENDENCY),
        (lambda: wrapper_of_function_with_marker, NOT_A_DEPENDENCY),
        (lambda: partial(scope_taking_user_first, Header()), NOT_A_DEPENDENCY),
        (lambda: partial(scope_with_option, option=Header()), NOT_A_DEPENDENCY),
        (lambda: partial(scope_taking_user_first, user=Header()), NOT_ONE_ARGUMENT),
        (lambda: partial(partial(scope_taking_user_first, Depends(authenticate))), NOT_A_DEPENDENCY),
        (UnreadableSignatureWithMarker, NOT_A_DEPENDENCY),
        (lambda: scope_with_marker_after_variadic, NOT_A_DEPENDENCY),
        (lambda: wrapper_without_parameters, NOT_ONE_ARGUMENT),
        (lambda: partial(scope_taking_one_argument, 1, 2), NOT_ONE_ARGUMENT),
        (SignatureClaimingTheRequest, NOT_ONE_ARGUMENT),
        (lambda: scope_with_unreadable_signature, NO_SIGNATURE),
        (lambda: partial(scope_with_unreadable_signature), NO_SIGNATURE),
        (lambda: ScopeMethods().scope_with_marker, NOT_A_DEPENDENCY),
        (wrapped_too_deep, TOO_DEEP),
        (lambda: scope_with_self_referencing_annotation, UNRESOLVED_ANNOTATED),
        *[(lambda scope=scope: scope, NOT_A_DEPENDENCY) for scope in key_scope_markers.SCOPES_WITH_MARKERS.values()],
        *[
            (lambda scope=scope: scope, UNRESOLVED_ANNOTATED)
            for scope in key_scope_markers.SCOPES_WITH_UNRESOLVED_ANNOTATED.values()
        ],
    ],
    ids=[
        'depends',
        'empty-depends',
        'security',
        'class',
        'str',
        'int',
        'object',
        'no-parameters',
        'two-parameters',
        'keyword-only-request',
        'future-annotated-depends-without-default',
        'depends-default',
        'security-default',
        'header-default',
        'query-default',
        'partial-with-header-default',
        'unresolvable-annotation-with-header-default',
        'callable-object-with-header-default',
        'callable-object-with-annotated-header',
        'wraps-wrapper-with-header-default',
        'wraps-wrapper-of-function-with-depends-default',
        'partial-binding-header-positionally',
        'partial-binding-header-by-keyword',
        'partial-binding-the-first-parameter-by-keyword',
        'nested-partials-binding-depends',
        'unreadable-signature-with-header-default',
        'header-default-after-variadic',
        'wraps-wrapper-without-parameters',
        'partial-binding-too-many-arguments',
        'signature-claiming-the-request',
        'function-with-unreadable-signature',
        'partial-of-function-with-unreadable-signature',
        'method-with-header-default',
        'wrapped-too-deep',
        'self-referencing-annotation',
        *[f'future-{name}' for name in key_scope_markers.SCOPES_WITH_MARKERS],
        *[f'future-{name}' for name in key_scope_markers.SCOPES_WITH_UNRESOLVED_ANNOTATED],
    ],
)
def test_key_scope_that_is_not_a_function_of_the_request_is_refused_when_the_decorator_is_applied(
    make_value, message_part
):
    value = make_value()

    with pytest.raises(TypeError) as raised:
        idempotent(InMemoryBackend(), key_scope=value)

    message = str(raised.value)
    assert message_part in message
    assert 'key_scope' in message
    assert repr(value) not in message
    assert SECRET_ID not in message
    assert 'ScopeClass' not in message
    assert raised.value.__cause__ is None


class WithoutSignature:
    """A callable object whose __signature__ cannot be read: idemptx reads that of its __call__, which runs."""

    __signature__ = 'not a signature'

    def __call__(self, request: Request) -> str:
        return user_scope(request)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'scope',
    [
        lambda request, prefix='user-v1': f'{prefix}:{request.state.user.id}',
        key_scope_markers.annotated_plain_metadata,
        key_scope_markers.unresolvable_annotations_without_markers,
        scope_with_unresolvable_annotation,
        WithoutSignature(),
        partial(scope_with_two_parameters, arguments={'user': 'alice'}),
        partial(lambda prefix, request: f'{prefix}:{request.state.user.id}', 'user-v1'),
        lambda *args: user_scope(args[0]),
        wraps(user_scope)(lambda *args, **kwargs: user_scope(*args, **kwargs)),
        ScopeMethods().scope,
        scope_wrapping_itself,
        scope_with_forward_reference_inside,
        scope_with_callable_annotation,
        scope_with_literal_annotation,
    ],
    ids=[
        'optional-parameter',
        'future-annotated-plain-metadata',
        'future-unresolvable-annotations-without-markers',
        'unresolvable-annotation',
        'unreadable-signature-of-callable-object',
        'partial-binding-a-keyword',
        'partial-binding-a-prefix',
        'variadic',
        'wraps-wrapper-forwarding-everything',
        'method',
        'function-wrapping-itself',
        'forward-reference-inside-an-annotation',
        'callable-annotation',
        'literal-annotation',
    ],
)
async def test_functions_that_take_the_request_alone_are_accepted(scope):
    app, runs = user_app(InMemoryBackend(), 'async', key_scope=scope)

    async with client_for(app) as http:
        response = await http.post('/pay', headers=headers('alice'))

    assert status(response) == 'new'
    assert runs == {'alice': 1}


FASTAPI_MARKERS = {
    'Path': Path,
    'Query': Query,
    'Header': Header,
    'Cookie': Cookie,
    'Body': Body,
    'Form': Form,
    'File': File,
    'Field': Field,
    'Depends': lambda: Depends(authenticate),
    'Security': lambda: Security(authenticate),
}


def scope_with(marker, place: str):
    """A key_scope with a parameter that has the marker as its default, or in its Annotated[...] metadata."""
    if place == 'default':

        def scope_with_marker_default(request: Request, value: str = marker) -> str:
            return f'user-v1:{value}'

        return scope_with_marker_default

    def scope_with_annotated_marker(request: Request, value: Annotated[str, marker] = '') -> str:
        return f'user-v1:{value}'

    return scope_with_annotated_marker


@pytest.mark.parametrize('place', ['default', 'annotated'])
@pytest.mark.parametrize('marker', list(FASTAPI_MARKERS))
def test_every_fastapi_parameter_marker_is_refused(marker, place):
    """Path, Query, Header, Cookie, Body, Form, File, a bare pydantic Field(), Depends and Security, in both places."""
    with pytest.raises(TypeError, match=NOT_A_DEPENDENCY):
        idempotent(InMemoryBackend(), key_scope=scope_with(FASTAPI_MARKERS[marker](), place))


def test_markers_idemptx_refuses_are_the_classes_fastapi_resolves():
    """
    FastAPI resolves a parameter whose default or Annotated[...] metadata is a FieldInfo (the class of Path, Query,
    Header, Cookie, Body, Form and File, and of pydantic's Field()) or a Depends (Security included). fastapi.params
    re-exports pydantic's FieldInfo: if a FastAPI release changed that, this test says so.
    """
    assert key_scope_check.FASTAPI_MARKERS == (params.Depends, params.FieldInfo)
    assert params.FieldInfo is pydantic.fields.FieldInfo
    assert issubclass(params.Param, params.FieldInfo) and issubclass(params.Body, params.FieldInfo)
    assert issubclass(params.Security, params.Depends)
    for name, make_marker in FASTAPI_MARKERS.items():
        assert isinstance(make_marker(), key_scope_check.FASTAPI_MARKERS), name


@pytest.mark.skipif(sys.version_info < (3, 14), reason='annotations are evaluated lazily from Python 3.14')
def test_lazily_evaluated_annotations_that_cannot_be_resolved_hide_no_marker():
    """
    On Python 3.14+, annotations without `from __future__ import annotations` are evaluated when asked for, and
    inspect.signature() raises NameError for a name that cannot be resolved: idemptx reads them without evaluating them.
    """
    cases = [
        *[(scope, NOT_A_DEPENDENCY) for scope in key_scope_deferred.SCOPES_WITH_MARKERS.values()],
        *[(scope, UNRESOLVED_ANNOTATED) for scope in key_scope_deferred.SCOPES_WITH_UNRESOLVED_ANNOTATED.values()],
    ]
    assert len(cases) == 7
    for scope, message_part in cases:
        with pytest.raises(TypeError, match=re.escape(message_part)):
            idempotent(InMemoryBackend(), key_scope=scope)


@pytest.mark.skipif(sys.version_info < (3, 14), reason='annotations are evaluated lazily from Python 3.14')
@pytest.mark.asyncio
async def test_lazily_evaluated_annotations_without_markers_are_accepted():
    app, runs = user_app(
        InMemoryBackend(), 'async', key_scope=key_scope_deferred.unresolvable_annotations_without_markers
    )

    async with client_for(app) as http:
        response = await http.post('/pay', headers=headers('alice'))

    assert status(response) == 'new'
    assert runs == {'alice': 1}


def test_builtin_without_a_signature_is_accepted():
    """inspect cannot read the signature of some builtins: idemptx calls them as they are, as before."""
    builtins_without_signature = []
    for builtin in (min, max, iter, next, getattr, vars, dir):
        try:
            inspect.signature(builtin)
        except ValueError:
            builtins_without_signature.append(builtin)
    if not builtins_without_signature:
        pytest.skip('every candidate builtin has a signature in this Python version')

    for builtin in builtins_without_signature:
        assert idempotent(InMemoryBackend(), key_scope=builtin) is not None


def test_key_scope_type_alias_is_exported():
    assert 'KeyScope' in idemptx.__all__
    assert idemptx.KeyScope is decorator_module.KeyScope
    scope: KeyScope = user_scope
    assert idempotent(InMemoryBackend(), key_scope=scope) is not None
    assert idempotent(InMemoryBackend(), key_scope=None) is not None
