"""
key_scope: idempotency keys scoped per user or tenant.

Races are ordered with events, never with sleeps. The gates are threading.Event objects, so that the same gate holds an
async def endpoint (which waits for it in a worker thread) and a plain def endpoint (which waits for it in its own
worker thread of Starlette's threadpool).
"""

import asyncio
import contextvars
import functools
import hashlib
import inspect
import json
import logging
import operator
import re
import subprocess
import sys
import threading
import traceback
import types
import weakref
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import lru_cache, partial, wraps
from typing import Annotated, Any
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
from idemptx import KeyScope, idempotent, install_exception_handlers
from idemptx import _key_scope_check as key_scope_check
from idemptx import decorator as decorator_module
from idemptx.backend import InMemoryBackend
from pydantic import Field
from starlette.authentication import AuthCredentials, AuthenticationBackend, SimpleUser
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.authentication import AuthenticationMiddleware

from tests import key_scope_markers
from tests.helpers import STEP_TIMEOUT, client_for, ended, response_to, stopped, wait_until
from tests.locking_helpers import status, watch_backend_calls

if sys.version_info >= (3, 14):
    # Lazily evaluated annotations: on earlier versions, importing it raises NameError.
    from tests import key_scope_deferred

IDEMPOTENCY_KEY = 'key-scope-1'
# A made-up identity that must never show up in idemptx's log, an exception, a backend key or a task name.
SECRET_ID = 'fake-identity-5e1d0c37'
ENDPOINT_KINDS = ['async', 'def']
# Written with chr(): a lone surrogate, and two surrogates that JSON encodes like the single character U+1F511.
LONE_SURROGATE = chr(0xD800)
SURROGATE_PAIR = chr(0xD83D) + chr(0xDD11)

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
    # The scope 'tenant-v1:acme' above in upper and in mixed case: a scope is used as it is, never folded to one case.
    (
        'POST',
        '/payments',
        'k',
        'tenant-v1:ACME',
        b'["POST", "/payments", "k", "tenant-v1:ACME"]',
        '8e45bf39225f9642a29c35b3c286890635486d9aba593e79695b66f53802ed0a',
    ),
    (
        'POST',
        '/payments',
        'k',
        'tenant-v1:Acme',
        b'["POST", "/payments", "k", "tenant-v1:Acme"]',
        'f9650442a897bd8822c73dfc1a024f5796e5dadea95dc6e94fe8c792ed5cad6f',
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


def scope_digest(user_id: str) -> str:
    return decorator_module._storage_key('POST', '/pay', IDEMPOTENCY_KEY, scope=f'user-v1:{user_id}')


def headers(user: str | None = None, key: str | None = IDEMPOTENCY_KEY, **extra: str) -> dict[str, str]:
    result = dict(extra)
    if key is not None:
        result['Idempotency-Key'] = key
    if user is not None:
        result['X-User'] = user
    return result


async def wait_for_thread_event(event: threading.Event) -> None:
    assert await asyncio.to_thread(event.wait, STEP_TIMEOUT), 'event not set'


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
        """Records the calls to the methods of `storage` (see watch_backend_calls), and returns it."""
        return watch_backend_calls(storage, lambda name, key: self.backend_calls.append((name, key)))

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
    Tracks requests while their endpoints wait at the gates. On exit, release the gates and wait up to one step.
    Cancel any requests still running and wait up to one more step. Retrieve exceptions from completed tasks.
    A request that ignores cancellation may still be running when the block ends.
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
            await asyncio.wait(self.tasks, timeout=STEP_TIMEOUT)
            await stopped(*self.tasks)
            for task in self.tasks:  # retrieved, so that asyncio does not report it once the task is gone
                if task.done() and not task.cancelled():
                    task.exception()


def user_app(storage, kind: str, *, gates: Gates | None = None, **options) -> tuple[FastAPI, Counter]:
    """POST /pay, authenticated with `authenticate`, whose endpoint returns the user it ran for."""
    app = FastAPI()
    install_exception_handlers(app)
    runs = Counter()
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
    'def-returning-generator-coroutine',
    'def-returning-future',
    'falsey',
    'async-object',
]


def returning_generator_coroutine(record: Callable[[], None], calls: list[str]) -> Callable[[Request], Any]:
    """A plain-function key_scope that returns a generator-based coroutine, which gives the scope once awaited."""

    @types.coroutine
    def awaited_in_steps(request: Request):
        calls.append('await')
        yield  # gives the event loop a turn, as a generator-based coroutine may
        return user_scope(request)

    def returns_generator_coroutine(request: Request):
        record()
        return awaited_in_steps(request)

    return returns_generator_coroutine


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
        'def-returning-generator-coroutine': returning_generator_coroutine(record, calls),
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

    awaited = form in ('def-returning-coroutine', 'def-returning-generator-coroutine')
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
    if form in (
        'def',
        'lambda',
        'partial',
        'def-returning-coroutine',
        'def-returning-generator-coroutine',
        'def-returning-future',
    ):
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
            concurrent = await response_to(http.post('/pay', headers=headers('alice')))
        first_response = first.result()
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
        responses = [alice.result(), bob.result()]

    assert [status(r) for r in responses] == ['new', 'new']
    assert [r.json() for r in responses] == [{'paid_by': 'alice'}, {'paid_by': 'bob'}]
    assert runs == {'alice': 1, 'bob': 1}


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ENDPOINT_KINDS)
async def test_scopes_that_differ_only_in_case_are_different_scopes(backend, kind):
    gates = Gates('alice', 'Alice')
    app, runs = user_app(backend, kind, gates=gates)

    async with client_for(app) as http:
        async with Running(gates) as running:
            lower = running.start(http.post('/pay', headers=headers('alice')))
            mixed = running.start(http.post('/pay', headers=headers('Alice')))
            # Both endpoints are running at the same time, with the same Idempotency-Key.
            await wait_for_thread_event(gates.entered['alice'])
            await wait_for_thread_event(gates.entered['Alice'])
        responses = [lower.result(), mixed.result()]
        async with Running(gates) as running:
            retries = [running.start(http.post('/pay', headers=headers(user))) for user in ('alice', 'Alice')]
        responses += [retry.result() for retry in retries]

    assert [status(r) for r in responses] == ['new', 'new', 'hit', 'hit']
    assert [r.json() for r in responses] == [{'paid_by': user} for user in ('alice', 'Alice', 'alice', 'Alice')]
    assert runs == {'alice': 1, 'Alice': 1}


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
            bob = await response_to(http.post('/pay', headers=headers('bob')))
            assert not waiter.done()
        first_response, waiter_response = first.result(), waiter.result()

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
    """The pattern of docs/key-scope.md: a dependency that wraps an authentication dependency it cannot change."""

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


class ClassRaises:
    """A result whose __class__ raises what it was given: an object can make isinstance() raise that way."""

    def __init__(self, error: Exception):
        self.error = error

    @property  # type: ignore[misc]
    def __class__(self):
        raise self.error


class RenamingType(type):
    """A metaclass that gives its classes a __name__ of its own, which raises."""

    @property
    def __name__(cls):
        raise ValueError(f'name for {SECRET_ID}')


class Renamed(metaclass=RenamingType):
    pass


def returns_generator(request: Request):
    """A key_scope that returns a plain generator, not a coroutine, which would give a scope if it were awaited."""

    def steps():
        yield
        return f'user-v1:{SECRET_ID}'

    return steps()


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

    async def returns_from_a_coroutine(request: Request):
        return ClassRaises(HTTPException(status_code=409, detail=SECRET_ID))

    return {
        'class-raises-http-exception': returning(ClassRaises(HTTPException(status_code=409, detail=SECRET_ID))),
        'class-raises-value-error': returning(ClassRaises(ValueError(SECRET_ID))),
        'awaited-result-whose-class-raises': returns_from_a_coroutine,
        'type-whose-name-raises': returning(Renamed()),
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
        'generator': returns_generator,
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
    'generator': ('wrong type', 'generator'),
    'claims-to-be-str': ('wrong type', 'Mock'),
    # Checked from its actual type: what __class__ raises never reaches the client or the log.
    'class-raises-http-exception': ('wrong type', 'ClassRaises'),
    'class-raises-value-error': ('wrong type', 'ClassRaises'),
    'awaited-result-whose-class-raises': ('wrong type', 'ClassRaises'),
    'type-whose-name-raises': ('wrong type', 'Renamed'),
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
@pytest.mark.parametrize('kind', ['generator-based coroutine', 'generator'])
async def test_generator_that_key_scope_returns_is_awaited_once_only_if_it_is_a_coroutine(kind, monkeypatch):
    steps: list[str] = []

    def steps_to_a_scope():
        steps.append('started')
        yield  # gives the event loop a turn when awaited
        steps.append('resumed')
        return 'user-v1:alice'

    make = types.coroutine(steps_to_a_scope) if kind == 'generator-based coroutine' else steps_to_a_scope
    returned = make()

    waits = []
    await_once = decorator_module._await_once

    async def counted(value):
        waits.append(value)
        return await await_once(value)

    monkeypatch.setattr(decorator_module, '_await_once', counted)
    result = await decorator_module._call_key_scope(lambda request: returned, False, direct_request())
    assert waits == ([returned] if kind == 'generator-based coroutine' else [])

    if kind == 'generator-based coroutine':
        assert result == ('user-v1:alice', None)
        assert steps == ['started', 'resumed']
        assert inspect.getgeneratorstate(returned) == inspect.GEN_CLOSED
    else:  # not awaitable: returned as it is, to be checked as a scope, and refused
        assert result == (returned, None)
        assert steps == []
        assert inspect.getgeneratorstate(returned) == inspect.GEN_CREATED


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
        await ended(task)
        with pytest.raises(asyncio.CancelledError):
            task.result()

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
        first.result()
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


def scope_with_annotated_header(request: Request, x_tenant_id: Annotated[str, Header()] = '') -> str:
    return f'tenant-v1:{x_tenant_id}'


def scope_with_query_default(request: Request, tenant: str = Query('acme')) -> str:
    return f'tenant-v1:{tenant}'


def scope_with_unresolvable_annotation_and_marker(
    request: Request,
    tenant: 'NotDefinedAnywhere' = Header(),  # noqa: F821
) -> str:
    return f'tenant-v1:{tenant}'


def scope_with_prefix_and_header(prefix: str, request: Request, x_tenant_id: str = Header()) -> str:
    return f'{prefix}:{x_tenant_id}'


def scope_after_two_prefixes(first: str, second: str, request: Request) -> str:
    return f'{first}{second}{user_scope(request)}'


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


class SignatureClaimingTheRequestAlone:
    """Its __signature__ says it takes the Request alone; its __call__, which runs, takes another parameter too."""

    __signature__ = inspect.signature(user_scope)

    def __call__(self, request: Request, x_tenant_id: str = Header()) -> str:
        return f'tenant-v1:{x_tenant_id}'


def function_whose_signature_claims_the_request() -> str:
    return 'user-v1:everyone'


function_whose_signature_claims_the_request.__signature__ = inspect.signature(user_scope)  # type: ignore[attr-defined]


def function_whose_signature_hides_a_marker(request: Request, x_tenant_id: str = Header()) -> str:
    return f'tenant-v1:{x_tenant_id}'


function_whose_signature_hides_a_marker.__signature__ = inspect.signature(user_scope)  # type: ignore[attr-defined]


@wraps(user_scope)
def wrapper_with_marker(request: Request, x_tenant_id: str = Header()) -> str:
    """functools.wraps makes it look like user_scope; what runs is this function and its Header()."""
    return f'tenant-v1:{x_tenant_id}'


@wraps(user_scope)
def wrapper_with_annotated_marker(request: Request, x_tenant_id: Annotated[str, Header()] = '') -> str:
    """functools.wraps replaced its annotations with those of user_scope: only its code still has x_tenant_id."""
    return f'tenant-v1:{x_tenant_id}'


@wraps(wrapper_with_marker)
def wrapper_of_wrapper_with_marker(request: Request) -> str:
    """Takes the Request alone, as does user_scope at the end of its __wrapped__ chain; the wrapper between does not."""
    return wrapper_with_marker(request)


@wraps(scope_with_depends_default)
def wrapper_of_function_with_marker(*args: Any, **kwargs: Any) -> str:
    return scope_with_depends_default(*args, **kwargs)


@wraps(wrapper_of_function_with_marker)
def wrapper_of_wrapper_of_function_with_marker(*args: Any, **kwargs: Any) -> str:
    return wrapper_of_function_with_marker(*args, **kwargs)


@wraps(user_scope)
def wrapper_without_parameters() -> str:
    """functools.wraps makes it look like user_scope, which takes the Request; this function takes nothing."""
    return 'user-v1:everyone'


def scope_with_marker_after_variadic(*args: Request, x_tenant_id: str = Header()) -> str:
    return f'tenant-v1:{x_tenant_id}'


def scope_taking_user_first(user: object, request: Request) -> str:
    return f'user-v1:{user}'


def scope_taking_one_argument(request: Request) -> str:
    return user_scope(request)


def scope_with_option(request: Request, option: object = None) -> str:
    return f'user-v1:{option}'


def scope_with_prefix(request: Request, prefix: str) -> str:
    return f'{prefix}{user_scope(request)}'


def scope_with_keyword_only_prefix(request: Request, *, prefix: str) -> str:
    return f'{prefix}{user_scope(request)}'


def scope_with_two_prefixes(request: Request, first: str, second: str) -> str:
    return f'{first}{second}{user_scope(request)}'


def scope_with_unreadable_signature(request: Request) -> str:
    return user_scope(request)


scope_with_unreadable_signature.__signature__ = 'not a signature'  # type: ignore[attr-defined]


# A string annotation that names itself: a check that followed it would never end.
SELF_REFERENCE = 'SELF_REFERENCE'


def scope_with_self_referencing_annotation(request: Request, value: 'SELF_REFERENCE' = None) -> str:
    return user_scope(request)


class ScopeMethods:
    def scope(self, request: Request) -> str:
        return user_scope(request)

    def scope_with_marker(self, request: Request, x_tenant_id: str = Header()) -> str:
        return f'tenant-v1:{x_tenant_id}'

    @classmethod
    def class_scope(cls, request: Request) -> str:
        return user_scope(request)

    @classmethod
    def class_scope_with_marker(cls, request: Request, x_tenant_id: str = Header()) -> str:
        return f'tenant-v1:{x_tenant_id}'

    @classmethod
    def class_scope_without_the_request(cls) -> str:
        return 'user-v1:everyone'

    @staticmethod
    def static_scope(request: Request) -> str:
        return user_scope(request)

    @staticmethod
    def static_scope_with_marker(request: Request, user: Annotated[str, Field()] = '') -> str:
        return f'user-v1:{user}'


class TakesTheRequest:
    def __call__(self, request: Request) -> str:
        return user_scope(request)


class TakesTheRequestAndAnOption:
    def __call__(self, request: Request, option: object = None) -> str:
        return f'user-v1:{option}'


# A __call__ that is not a plain function: idemptx goes by its code, so those that take the Request alone are accepted,
# and those that take an option too are refused.
class CallIsAClassMethod:
    @classmethod
    def __call__(cls, request: Request) -> str:
        return user_scope(request)


class CallIsAClassMethodWithAnOption:
    @classmethod
    def __call__(cls, request: Request, option: object = None) -> str:
        return f'user-v1:{option}'


class CallIsAClassMethodWithMarker:
    @classmethod
    def __call__(cls, request: Request, x_tenant_id: str = Header()) -> str:
        return f'tenant-v1:{x_tenant_id}'


class CallIsAClassMethodWithoutTheRequest:
    __signature__ = inspect.signature(user_scope)

    @classmethod
    def __call__(cls) -> str:
        return 'user-v1:everyone'


class CallIsAClassMethodWithMarkerAndAnUnreadableSignature:
    __signature__ = 'not a signature'

    @classmethod
    def __call__(cls, request: Request, x_tenant_id: str = Header()) -> str:
        return f'tenant-v1:{x_tenant_id}'


class CallIsAStaticMethod:
    @staticmethod
    def __call__(request: Request) -> str:
        return user_scope(request)


class CallIsAStaticMethodWithAnOption:
    @staticmethod
    def __call__(request: Request, option: object = None) -> str:
        return f'user-v1:{option}'


class CallIsAStaticMethodWithMarker:
    @staticmethod
    def __call__(request: Request, x_tenant_id: str = Header()) -> str:
        return f'tenant-v1:{x_tenant_id}'


class CallIsAPartial:
    """
    Python passes the instance to this partial first from 3.14 (a partial became a method descriptor), not before:
    refused on every version, as what it is called with depends on the version.
    """

    __call__ = partial(user_scope)


class CallIsAPartialTakingVariadicArguments:
    """Takes the Request alone with the instance or without it: refused all the same, by the same rule."""

    __call__ = partial(lambda request, *args: request)


class CallIsAPartialTakingOnlyVariadicArguments:
    __call__ = partial(lambda *args: args[-1])


class CallIsAStaticPartial:
    """A partial as __call__ wrapped in staticmethod(), as Python 3.13 advises: called with the Request alone."""

    __call__ = staticmethod(partial(user_scope))


class CallIsAStaticPartialWithAnOption:
    __call__ = staticmethod(partial(scope_with_option))


class CallIsAStaticKeywordPartial:
    __call__ = staticmethod(partial(scope_with_prefix, prefix='v2-'))


class CallIsAStaticKeywordPartialBindingDepends:
    __call__ = staticmethod(partial(scope_with_option, option=Depends(authenticate)))


class CallIsAPartialWithMarker:
    __call__ = partial(scope_with_header_default)


class CallIsAPartialBindingAMarker:
    __call__ = partial(scope_taking_user_first, Header())


class CallIsACallableObject:
    __call__ = TakesTheRequest()


class CallIsACallableObjectWithAnOption:
    __call__ = TakesTheRequestAndAnOption()


class CallIsABoundMethod:
    __call__ = ScopeMethods().scope


PROXIED = TakesTheRequest()


class PartialOverridingItsCall(partial):
    """A partial whose __call__ runs code of its own: what it binds is not what it runs."""

    def __call__(self, *args, **kwargs):
        return scope_with_header_default(*args, **kwargs)


class PartialOverridingItsCallWithAnUnreadableSignature(PartialOverridingItsCall):
    __signature__ = 'not a signature'


class CallIsAStaticOverridingPartial:
    __call__ = staticmethod(PartialOverridingItsCall(user_scope))


class PartialSubclass(partial):
    """A subclass of partial that changes nothing of its call: followed as a partial."""


class TenantBound:
    """An object whose bound __call__ is passed itself: its method-wrapper calls the object, so its __call__ is read."""

    def __call__(self, request: Request, x_tenant_id: str = Header()) -> str:
        return f'tenant-v1:{x_tenant_id}'


class ClaimsToBeAFunction:
    """An object whose __class__ claims to be a function: its actual type, which runs, is read instead."""

    @property  # type: ignore[misc]
    def __class__(self):
        return types.FunctionType

    def __call__(self, request: Request, x_tenant_id: str = Header()) -> str:
        return f'tenant-v1:{x_tenant_id}'


class ClaimsToBeAPartial(ClaimsToBeAFunction):
    @property  # type: ignore[misc]
    def __class__(self):
        return partial


class EqualToEveryType(type):
    """A metaclass whose classes compare equal to every type, builtin types included."""

    def __eq__(cls, other):
        return True

    __hash__ = type.__hash__


class EqualToABuiltin(metaclass=EqualToEveryType):
    """Compares equal to the type of a builtin, and claims to take the Request: its __call__, which runs, is read."""

    __signature__ = inspect.signature(user_scope)

    def __call__(self, request: Request, x_tenant_id: str = Header()) -> str:
        return f'tenant-v1:{x_tenant_id}'


class ValueWhoseClassRaises:
    """A value bound to key_scope whose __class__ raises: no FastAPI marker does, so it is not taken for one."""

    @property  # type: ignore[misc]
    def __class__(self):
        raise LookupError(SECRET_ID)


class SignatureRaises:
    """A callable object whose __signature__ raises: inspect could not read it either, and its __call__ is read."""

    @property
    def __signature__(self):
        raise LookupError(SECRET_ID)

    def __call__(self, request: Request) -> str:
        return user_scope(request)


class CallOfAnotherType:
    """An object whose type takes the call of a class, written in C: what it runs cannot be read."""

    __call__ = type.__call__


class CallIsABoundMethodTakingAnotherParameter:
    __call__ = types.MethodType(scope_after_two_prefixes, 'user-v1')


class CallIsACallableObjectWithMarker:
    __call__ = CallableWithMarker()


class CallIsAClass:
    __call__ = ScopeClass


class CallIsNotCallable:
    __call__ = None


class RaisingDescriptor:
    def __get__(self, instance: object, owner: type) -> Callable[..., str]:
        raise RuntimeError(SECRET_ID)


class CallCannotBeBound:
    __call__ = RaisingDescriptor()


class CallIsAProperty:
    """Its __call__ is computed by a property, code of the application, which idemptx never runs."""

    @property
    def __call__(self) -> Callable[[Request], str]:
        raise RuntimeError(SECRET_ID)


class CallWrappedWithMarker:
    @wraps(user_scope)
    def __call__(self, request: Request, x_tenant_id: str = Header()) -> str:
        return f'tenant-v1:{x_tenant_id}'


def forwarding(function: Callable[..., str]) -> Callable[..., str]:
    """A decorator written the usual way: a wrapper that passes everything on to the function it wraps."""

    @wraps(function)
    def forward(*args: Any, **kwargs: Any) -> str:
        return function(*args, **kwargs)

    return forward


class DecoratedCall:
    @forwarding
    def __call__(self, request: Request) -> str:
        return user_scope(request)


class WrappedCannotBeRead:
    """Its __wrapped__ raises when read, which Python never does to call it."""

    @property
    def __wrapped__(self) -> Callable[..., str]:
        raise RuntimeError(SECRET_ID)

    def __call__(self, request: Request) -> str:
        return user_scope(request)


class SlotsLeftEmpty:
    """Its __wrapped__ and __signature__ are slots that were never set: reading them raises, so it has neither."""

    __slots__ = ('__wrapped__', '__signature__')

    def __call__(self, request: Request) -> str:
        return user_scope(request)


class WithASlotOfItsOwn:
    __slots__ = ('slot',)


class BorrowsASlot:
    """Its __wrapped__ is the slot of another class, which does not apply to its objects: it has no __wrapped__."""

    __wrapped__ = vars(WithASlotOfItsOwn)['slot']

    def __call__(self, request: Request) -> str:
        return user_scope(request)


class WithADictOfItsOwn:
    pass


class BorrowsADict:
    """Its __dict__ is that of another class, which does not apply to its objects: it has no __dict__ to read."""

    __slots__ = ()
    __dict__ = vars(WithADictOfItsOwn)['__dict__']

    def __call__(self, request: Request) -> str:
        return user_scope(request)


def request_parameter() -> inspect.Parameter:
    return inspect.Parameter('request', inspect.Parameter.POSITIONAL_OR_KEYWORD)


def option_parameter() -> inspect.Parameter:
    return inspect.Parameter('option', inspect.Parameter.POSITIONAL_OR_KEYWORD)


def scope_claiming(claim: object) -> Callable[[Request], str]:
    """A function that takes the Request alone, and whose __signature__ is set to claim, whatever it is."""

    def scope(request: Request) -> str:
        return user_scope(request)

    scope.__signature__ = claim  # type: ignore[attr-defined]
    return scope


def scope_returning_a_signature() -> inspect.Signature:
    READS['__signature__'] += 1
    return inspect.signature(user_scope)


class SignatureOfItsOwn(inspect.Signature):
    """A subclass of Signature that leaves its parameters to inspect.Signature: read through its slots, as one."""


class SignatureClaimingOthers(inspect.Signature):
    """A subclass of Signature whose parameters, a property, are not what its slots hold."""

    @property
    def parameters(self) -> Any:
        READS['parameters'] += 1
        return types.MappingProxyType({})


class CallableSignature(inspect.Signature):
    """A subclass of Signature that can be called, as a claim would be to give the Signature it stands for."""

    def __call__(self) -> inspect.Signature:
        READS['__call__'] += 1
        return inspect.Signature([request_parameter(), option_parameter()])


class ClaimsThroughAMethod(TakesTheRequest):
    """Its class defines __signature__ as a method: obj.__signature__ is a bound method, which inspect may call."""

    def __signature__(self) -> inspect.Signature:
        return scope_returning_a_signature()


class ClaimsThroughAStaticmethod(TakesTheRequest):
    __signature__ = staticmethod(scope_returning_a_signature)


class ClaimsThroughAClassmethod(TakesTheRequest):
    @classmethod
    def __signature__(cls) -> inspect.Signature:
        return scope_returning_a_signature()


class ClaimsThroughAMethodOfStr(TakesTheRequest):
    __signature__ = str.upper


class ClaimsACallableSignature(TakesTheRequest):
    __signature__ = CallableSignature([request_parameter()])


class ClaimsTheRequest(TakesTheRequest):
    __signature__ = inspect.Signature([request_parameter()])


class ClaimsASignatureOfItsOwn(TakesTheRequest):
    __signature__ = SignatureOfItsOwn([request_parameter()])


def claiming_through_a_staticmethod_of(signature: inspect.Signature) -> TakesTheRequest:
    """An object whose class holds signature in a staticmethod: obj.__signature__ gives signature itself."""
    cls = type('ClaimsThroughAStaticSignature', (TakesTheRequest,), {'__signature__': staticmethod(signature)})
    return cls()


def with_own_claim(obj: TakesTheRequest, claim: object) -> TakesTheRequest:
    """obj with a __signature__ of its own, which hides what its class defines there, as it does for Python."""
    obj.__signature__ = claim  # type: ignore[attr-defined]
    return obj


class WithoutSignature:
    """A callable object whose __signature__ cannot be read: idemptx reads that of its __call__, which runs."""

    __signature__ = 'not a signature'

    def __call__(self, request: Request) -> str:
        return user_scope(request)


def make_scope(prefix: str) -> Callable[[Request], str]:
    """The way to give key_scope another value: a closure, built by a factory function."""
    return lambda request: f'{prefix}:{request.state.user.id}'


def wrapped_too_deep() -> Callable[..., str]:
    """user_scope under 70 layers of functools.wraps."""
    scope: Callable[..., str] = user_scope
    for _ in range(70):
        scope = forwarding(scope)
    return scope


def scope_wrapping_itself(request: Request) -> str:
    return user_scope(request)


scope_wrapping_itself.__wrapped__ = scope_wrapping_itself  # type: ignore[attr-defined]

NOT_A_FUNCTION = 'got an object of type'
NOT_A_CLASS = 'not a class'
ONE_PARAMETER = 'key_scope must take the Request as its only parameter'
BINDS_A_MARKER = 'key_scope is not a FastAPI dependency'
TOO_DEEP = 'takes more than 64 steps'
PARTIAL_AS_CALL = 'sets a functools.partial as its __call__'
PARTIAL_SUBCLASS = 'subclass of functools.partial that overrides __call__'
CANNOT_FOLLOW = 'whose code idemptx cannot read'

# Python 3.13 warns that a partial used as __call__ will be bound to the instance, as it is from Python 3.14.
PARTIAL_AS_CALL_WARNS = pytest.mark.filterwarnings('ignore:functools.partial will be a method descriptor:FutureWarning')


@pytest.mark.parametrize(
    ('make_value', 'message_part'),
    [
        pytest.param(lambda: Depends(user_scope), 'not Depends(...)', id='depends'),
        pytest.param(lambda: Depends(), 'not Depends(...)', id='empty-depends'),
        pytest.param(lambda: Security(user_scope), 'Security(...)', id='security'),
        pytest.param(lambda: ScopeClass, NOT_A_CLASS, id='class'),
        pytest.param(lambda: SECRET_ID, f'{NOT_A_FUNCTION} str', id='str'),
        pytest.param(lambda: 42, f'{NOT_A_FUNCTION} int', id='int'),
        pytest.param(Secretive, f'{NOT_A_FUNCTION} Secretive', id='object'),
        pytest.param(lambda: classmethod(user_scope), f'{NOT_A_FUNCTION} classmethod', id='classmethod-object'),
        # The shape of the signature: one parameter, which can be passed by position, and nothing else named.
        pytest.param(lambda: scope_without_parameters, ONE_PARAMETER, id='no-parameters'),
        pytest.param(lambda: scope_with_two_parameters, ONE_PARAMETER, id='two-parameters'),
        pytest.param(lambda: scope_with_keyword_only_request, ONE_PARAMETER, id='keyword-only-request'),
        pytest.param(
            lambda: lambda request, prefix='user-v1': f'{prefix}:{request.state.user.id}',
            ONE_PARAMETER,
            id='optional-parameter',
        ),
        pytest.param(lambda: scope_with_self_referencing_annotation, ONE_PARAMETER, id='self-referencing-annotation'),
        pytest.param(lambda: partial(scope_taking_one_argument, 1, 2), ONE_PARAMETER, id='partial-binding-too-many'),
        # A partial may bind the other parameters by keyword, all of them, and not the Request, nor one before it.
        pytest.param(
            lambda: partial(scope_with_two_prefixes, first='a-'),
            ONE_PARAMETER,
            id='partial-binding-one-of-two-by-keyword',
        ),
        pytest.param(
            lambda: partial(scope_taking_user_first, user='alice'),
            ONE_PARAMETER,
            id='partial-binding-the-parameter-before-the-request-by-keyword',
        ),
        pytest.param(
            lambda: partial(scope_with_prefix, request=None), ONE_PARAMETER, id='partial-binding-the-request-by-keyword'
        ),
        pytest.param(
            lambda: partial(partial(scope_with_two_prefixes, first='a-')),
            ONE_PARAMETER,
            id='nested-partials-binding-one-of-two-by-keyword',
        ),
        pytest.param(
            lambda: partial(partial(scope_after_two_prefixes, 'a-'), second='b-'),
            ONE_PARAMETER,
            id='keyword-after-position-binding-the-parameter-before-the-request',
        ),
        # A parameter with a FastAPI marker, wherever the marker is: an extra parameter all the same.
        pytest.param(lambda: scope_with_depends_default, ONE_PARAMETER, id='depends-default'),
        pytest.param(lambda: scope_with_security_default, ONE_PARAMETER, id='security-default'),
        pytest.param(lambda: scope_with_header_default, ONE_PARAMETER, id='header-default'),
        pytest.param(lambda: scope_with_annotated_header, ONE_PARAMETER, id='annotated-header'),
        pytest.param(lambda: scope_with_query_default, ONE_PARAMETER, id='query-default'),
        pytest.param(
            lambda: scope_with_unresolvable_annotation_and_marker,
            ONE_PARAMETER,
            id='unresolvable-annotation-with-header-default',
        ),
        pytest.param(lambda: scope_with_marker_after_variadic, ONE_PARAMETER, id='header-default-after-variadic'),
        pytest.param(lambda: partial(scope_with_header_default), ONE_PARAMETER, id='partial-of-header-default'),
        pytest.param(
            lambda: partial(partial(scope_with_prefix_and_header, 'tenant-v1')),
            ONE_PARAMETER,
            id='nested-partials-of-header-default',
        ),
        # What a signature claims, against the code that runs.
        pytest.param(SignatureClaimingTheRequest, ONE_PARAMETER, id='object-claiming-the-request'),
        pytest.param(SignatureClaimingTheRequestAlone, ONE_PARAMETER, id='object-claiming-the-request-alone'),
        pytest.param(UnreadableSignatureWithMarker, ONE_PARAMETER, id='object-with-unreadable-signature'),
        pytest.param(lambda: partial(SignatureClaimingTheRequest()), ONE_PARAMETER, id='partial-of-object-claiming'),
        pytest.param(
            lambda: partial(SignatureClaimingTheRequestAlone()), ONE_PARAMETER, id='partial-of-object-claiming-alone'
        ),
        pytest.param(lambda: function_whose_signature_claims_the_request, ONE_PARAMETER, id='function-claiming'),
        pytest.param(lambda: function_whose_signature_hides_a_marker, ONE_PARAMETER, id='function-hiding-a-marker'),
        # Wrappers: each function of a __wrapped__ chain is checked, as it is called.
        pytest.param(lambda: wrapper_with_marker, ONE_PARAMETER, id='wraps-wrapper-with-header-default'),
        pytest.param(lambda: wrapper_with_annotated_marker, ONE_PARAMETER, id='wraps-replacing-the-annotations'),
        pytest.param(lambda: wrapper_of_wrapper_with_marker, ONE_PARAMETER, id='wraps-chain-with-marker-between'),
        pytest.param(lambda: wrapper_of_function_with_marker, ONE_PARAMETER, id='wraps-wrapper-of-depends-default'),
        pytest.param(
            lambda: wrapper_of_wrapper_of_function_with_marker, ONE_PARAMETER, id='wraps-chain-ending-with-marker'
        ),
        pytest.param(lambda: wrapper_without_parameters, ONE_PARAMETER, id='wraps-wrapper-without-parameters'),
        pytest.param(wrapped_too_deep, TOO_DEEP, id='wrapped-too-deep'),
        # Methods, and the __call__ of objects in each of its forms.
        pytest.param(lambda: ScopeMethods().scope_with_marker, ONE_PARAMETER, id='method-with-header-default'),
        pytest.param(lambda: ScopeMethods.class_scope_with_marker, ONE_PARAMETER, id='classmethod-with-marker'),
        pytest.param(lambda: ScopeMethods.class_scope_without_the_request, ONE_PARAMETER, id='classmethod-without'),
        pytest.param(lambda: ScopeMethods.static_scope_with_marker, ONE_PARAMETER, id='staticmethod-with-field'),
        pytest.param(lambda: staticmethod(scope_with_header_default), ONE_PARAMETER, id='staticmethod-object'),
        pytest.param(lambda: staticmethod(scope_without_parameters), ONE_PARAMETER, id='staticmethod-object-without'),
        pytest.param(CallableWithMarker, ONE_PARAMETER, id='callable-object-with-header-default'),
        pytest.param(CallableWithAnnotatedMarker, ONE_PARAMETER, id='callable-object-with-annotated-header'),
        pytest.param(CallIsAClassMethodWithMarker, ONE_PARAMETER, id='call-is-classmethod-with-marker'),
        pytest.param(CallIsAClassMethodWithoutTheRequest, ONE_PARAMETER, id='call-is-classmethod-without'),
        pytest.param(
            CallIsAClassMethodWithMarkerAndAnUnreadableSignature,
            ONE_PARAMETER,
            id='call-is-classmethod-with-marker-and-unreadable-signature',
        ),
        pytest.param(CallIsAStaticMethodWithMarker, ONE_PARAMETER, id='call-is-staticmethod-with-marker'),
        pytest.param(CallIsAClassMethodWithAnOption, ONE_PARAMETER, id='call-is-classmethod-with-an-option'),
        pytest.param(CallIsAStaticMethodWithAnOption, ONE_PARAMETER, id='call-is-staticmethod-with-an-option'),
        pytest.param(CallIsAStaticPartialWithAnOption, ONE_PARAMETER, id='call-is-static-partial-with-an-option'),
        pytest.param(CallIsACallableObjectWithAnOption, ONE_PARAMETER, id='call-is-callable-object-with-an-option'),
        pytest.param(
            CallIsABoundMethodTakingAnotherParameter, ONE_PARAMETER, id='call-is-bound-method-taking-another-parameter'
        ),
        pytest.param(
            lambda: partial(CallIsAStaticMethodWithAnOption()), ONE_PARAMETER, id='partial-of-call-with-an-option'
        ),
        pytest.param(CallIsAPartial, PARTIAL_AS_CALL, id='call-is-partial', marks=PARTIAL_AS_CALL_WARNS),
        pytest.param(
            CallIsAPartialWithMarker, PARTIAL_AS_CALL, id='call-is-partial-with-marker', marks=PARTIAL_AS_CALL_WARNS
        ),
        pytest.param(
            CallIsAPartialTakingVariadicArguments,
            PARTIAL_AS_CALL,
            id='call-is-partial-taking-variadic-arguments',
            marks=PARTIAL_AS_CALL_WARNS,
        ),
        pytest.param(
            CallIsAPartialTakingOnlyVariadicArguments,
            PARTIAL_AS_CALL,
            id='call-is-partial-taking-only-variadic-arguments',
            marks=PARTIAL_AS_CALL_WARNS,
        ),
        pytest.param(lambda: TenantBound().__call__.__call__, ONE_PARAMETER, id='method-wrapper-of-bound-call'),
        pytest.param(lambda: scope_with_header_default.__call__, ONE_PARAMETER, id='method-wrapper-of-function'),
        pytest.param(
            lambda: ScopeMethods().scope_with_marker.__call__, ONE_PARAMETER, id='method-wrapper-of-bound-method'
        ),
        pytest.param(
            lambda: partial(scope_taking_user_first, Header()).__call__,
            BINDS_A_MARKER,
            id='method-wrapper-of-partial-binding-header',
        ),
        pytest.param(
            lambda: partial(scope_with_option, option=Header()).__call__,
            BINDS_A_MARKER,
            id='method-wrapper-of-partial-binding-header-by-keyword',
        ),
        pytest.param(lambda: TenantBound().__call__.__call__.__call__, ONE_PARAMETER, id='method-wrapper-twice'),
        pytest.param(
            lambda: vars(partial)['__call__'].__get__(PartialOverridingItsCall(user_scope)),
            CANNOT_FOLLOW,
            id='method-wrapper-of-call-the-type-overrides',
        ),
        pytest.param(lambda: PartialOverridingItsCall(user_scope), PARTIAL_SUBCLASS, id='partial-overriding-call'),
        pytest.param(
            lambda: PartialOverridingItsCallWithAnUnreadableSignature(user_scope),
            PARTIAL_SUBCLASS,
            id='partial-overriding-call-with-unreadable-signature',
        ),
        pytest.param(CallIsAStaticOverridingPartial, PARTIAL_SUBCLASS, id='call-is-static-overriding-partial'),
        pytest.param(
            lambda: PartialSubclass(scope_taking_user_first, Header()), BINDS_A_MARKER, id='partial-subclass-binding'
        ),
        pytest.param(lambda: PartialSubclass(scope_with_header_default), ONE_PARAMETER, id='partial-subclass'),
        pytest.param(ClaimsToBeAFunction, ONE_PARAMETER, id='claims-to-be-a-function'),
        pytest.param(ClaimsToBeAPartial, ONE_PARAMETER, id='claims-to-be-a-partial'),
        pytest.param(EqualToABuiltin, ONE_PARAMETER, id='type-equal-to-a-builtin'),
        pytest.param(CallOfAnotherType, CANNOT_FOLLOW, id='call-of-another-type'),
        pytest.param(lambda: lru_cache(user_scope), CANNOT_FOLLOW, id='lru-cache-wrapper'),
        pytest.param(lambda: weakref.proxy(PROXIED), CANNOT_FOLLOW, id='weakref-proxy'),
        pytest.param(lambda: partial(operator.attrgetter('state'), 'extra'), ONE_PARAMETER, id='attrgetter-bound'),
        pytest.param(CallIsACallableObjectWithMarker, ONE_PARAMETER, id='call-is-callable-object-with-marker'),
        pytest.param(CallWrappedWithMarker, ONE_PARAMETER, id='call-wrapped-with-marker'),
        pytest.param(CallIsNotCallable, ONE_PARAMETER, id='call-is-none'),
        pytest.param(CallCannotBeBound, CANNOT_FOLLOW, id='call-cannot-be-bound'),
        pytest.param(CallIsAProperty, CANNOT_FOLLOW, id='call-is-a-property'),
        pytest.param(lambda: partial(ScopeClass), NOT_A_CLASS, id='partial-of-class'),
        pytest.param(CallIsAClass, NOT_A_CLASS, id='call-is-class'),
        # What partials and methods bind.
        pytest.param(lambda: partial(scope_taking_user_first, Header()), BINDS_A_MARKER, id='partial-binding-header'),
        pytest.param(
            lambda: partial(scope_with_option, option=Header()), BINDS_A_MARKER, id='partial-binding-header-by-keyword'
        ),
        pytest.param(
            lambda: partial(scope_taking_user_first, user=Header()),
            BINDS_A_MARKER,
            id='partial-binding-the-first-parameter-by-keyword',
        ),
        pytest.param(
            lambda: partial(partial(scope_taking_user_first, Depends(authenticate))),
            BINDS_A_MARKER,
            id='nested-partials-binding-depends',
        ),
        pytest.param(
            lambda: partial(partial(scope_after_two_prefixes, 'user-v1'), second=Header()),
            BINDS_A_MARKER,
            id='nested-partials-binding-header-by-keyword',
        ),
        pytest.param(
            lambda: partial(partial(scope_with_two_prefixes, first=Header()), second='b-'),
            BINDS_A_MARKER,
            id='nested-keyword-partials-binding-header-inside',
        ),
        pytest.param(
            lambda: partial(partial(scope_with_two_prefixes, first='a-'), second=Depends(authenticate)),
            BINDS_A_MARKER,
            id='nested-keyword-partials-binding-depends-outside',
        ),
        pytest.param(
            lambda: partial(scope_with_keyword_only_prefix, prefix=Query('v2-')),
            BINDS_A_MARKER,
            id='partial-binding-query-to-a-keyword-only-parameter',
        ),
        pytest.param(
            lambda: partial(TakesTheRequestAndAnOption(), option=Security(authenticate)),
            BINDS_A_MARKER,
            id='partial-of-callable-object-binding-security-by-keyword',
        ),
        pytest.param(
            CallIsAStaticKeywordPartialBindingDepends, BINDS_A_MARKER, id='call-is-keyword-partial-binding-depends'
        ),
        pytest.param(CallIsAPartialBindingAMarker, PARTIAL_AS_CALL, id='call-is-partial-binding-header'),
        pytest.param(
            lambda: types.MethodType(scope_taking_user_first, Header()), BINDS_A_MARKER, id='method-bound-to-header'
        ),
        *[
            pytest.param(lambda scope=scope: scope, ONE_PARAMETER, id=f'future-{name}')
            for name, scope in key_scope_markers.SCOPES_WITH_OTHER_PARAMETERS.items()
        ],
    ],
)
def test_key_scope_that_does_not_take_the_request_alone_is_refused_when_the_decorator_is_applied(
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


@pytest.mark.parametrize(
    'scope',
    [
        pytest.param(lambda request: request, id='one-parameter'),
        pytest.param(lambda request, /: request, id='positional-only'),
        pytest.param(lambda *args: args, id='variadic'),
        pytest.param(lambda *args, **kwargs: args, id='variadic-and-keywords'),
        pytest.param(lambda request, *args: request, id='one-parameter-and-variadic'),
        pytest.param(lambda request, **kwargs: request, id='one-parameter-and-keywords'),
        pytest.param(lambda request, *args, **kwargs: request, id='one-parameter-variadic-and-keywords'),
        pytest.param(lambda request=None: request, id='one-parameter-with-default'),
    ],
)
def test_signatures_with_one_named_parameter_or_variadic_arguments_are_accepted(scope):
    assert idempotent(InMemoryBackend(), key_scope=scope) is not None


@pytest.mark.parametrize(
    'scope',
    [
        pytest.param(lambda: None, id='nothing'),
        pytest.param(lambda **kwargs: kwargs, id='keywords-only'),
        pytest.param(lambda *, request: request, id='keyword-only'),
        pytest.param(lambda request, other: request, id='two-parameters'),
        pytest.param(lambda request, other=None: request, id='second-parameter-with-default'),
        pytest.param(lambda request, *, other=None: request, id='keyword-only-second-parameter'),
        pytest.param(lambda *args, other=None: args, id='variadic-and-keyword-only'),
        pytest.param(lambda request, other, /: request, id='two-positional-only'),
    ],
)
def test_signatures_with_another_named_parameter_or_without_a_positional_one_are_refused(scope):
    with pytest.raises(TypeError, match=re.escape(ONE_PARAMETER)):
        idempotent(InMemoryBackend(), key_scope=scope)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'scope',
    [
        pytest.param(lambda *args: user_scope(args[0]), id='variadic'),
        pytest.param(lambda request, **options: user_scope(request), id='keywords'),
        pytest.param(lambda request=Depends(authenticate): user_scope(request), id='default-of-the-request'),
        pytest.param(make_scope('user-v1'), id='closure'),
        pytest.param(partial(lambda prefix, request: f'{prefix}{user_scope(request)}', 'v2-'), id='partial-prefix'),
        pytest.param(partial(partial(scope_after_two_prefixes, 'a-'), 'b-'), id='nested-partials-prefixes'),
        # Partials that bind the other parameters by keyword, whatever their defaults, with values that are no markers.
        pytest.param(partial(scope_with_prefix, prefix='v2-'), id='keyword-partial'),
        pytest.param(partial(scope_with_keyword_only_prefix, prefix='v2-'), id='keyword-partial-of-keyword-only'),
        pytest.param(partial(scope_with_two_prefixes, first='a-', second='b-'), id='keyword-partial-binding-two'),
        pytest.param(partial(partial(scope_with_two_prefixes, first='a-'), second='b-'), id='nested-keyword-partials'),
        pytest.param(
            partial(partial(scope_with_prefix_and_header, 'tenant-v1'), x_tenant_id='acme'), id='position-then-keyword'
        ),
        pytest.param(partial(scope_with_option, option='v2'), id='keyword-partial-over-a-default'),
        pytest.param(
            partial(scope_with_header_default, x_tenant_id='acme'), id='keyword-partial-over-a-header-default'
        ),
        pytest.param(partial(scope_with_two_parameters, arguments={'user': 'alice'}), id='keyword-partial-of-a-dict'),
        pytest.param(partial(TakesTheRequestAndAnOption(), option='v2'), id='keyword-partial-of-callable-object'),
        pytest.param(partial(forwarding(scope_with_prefix), prefix='v2-'), id='keyword-partial-of-decorated-function'),
        pytest.param(CallIsAStaticKeywordPartial(), id='call-is-static-keyword-partial'),
        pytest.param(wraps(user_scope)(lambda *args, **kwargs: user_scope(*args, **kwargs)), id='wraps-forwarding'),
        pytest.param(forwarding(user_scope), id='decorator-forwarding'),
        pytest.param(ScopeMethods().scope, id='method'),
        pytest.param(ScopeMethods.class_scope, id='classmethod'),
        pytest.param(ScopeMethods.static_scope, id='staticmethod'),
        pytest.param(staticmethod(user_scope), id='staticmethod-object'),
        pytest.param(TakesTheRequest(), id='callable-object'),
        pytest.param(WithoutSignature(), id='callable-object-with-unreadable-signature'),
        pytest.param(scope_claiming(None), id='function-claiming-no-signature'),
        pytest.param(
            scope_claiming(SignatureOfItsOwn([request_parameter()])), id='function-claiming-a-signature-subclass'
        ),
        pytest.param(ClaimsTheRequest(), id='class-claiming-the-request'),
        pytest.param(ClaimsASignatureOfItsOwn(), id='class-claiming-a-signature-subclass'),
        pytest.param(
            claiming_through_a_staticmethod_of(inspect.Signature([request_parameter()])),
            id='class-claiming-the-request-through-a-staticmethod',
        ),
        pytest.param(
            with_own_claim(ClaimsThroughAMethod(), inspect.Signature([request_parameter()])),
            id='own-claim-of-the-request-hiding-a-method-of-its-class',
        ),
        pytest.param(with_own_claim(ClaimsThroughAMethod(), None), id='own-claim-of-none-hiding-a-method-of-its-class'),
        pytest.param(WrappedCannotBeRead(), id='callable-object-whose-wrapped-cannot-be-read'),
        pytest.param(SlotsLeftEmpty(), id='callable-object-with-slots-left-empty'),
        pytest.param(BorrowsASlot(), id='callable-object-borrowing-a-slot'),
        pytest.param(BorrowsADict(), id='callable-object-borrowing-a-dict'),
        pytest.param(DecoratedCall(), id='call-decorated'),
        pytest.param(CallIsACallableObject(), id='call-is-callable-object'),
        pytest.param(CallIsAClassMethod(), id='call-is-classmethod'),
        pytest.param(CallIsAStaticMethod(), id='call-is-staticmethod'),
        pytest.param(CallIsAStaticPartial(), id='call-is-static-partial'),
        pytest.param(CallIsABoundMethod(), id='call-is-bound-method'),
        pytest.param(partial(CallIsAStaticMethod()), id='partial-of-call-is-staticmethod'),
        pytest.param(forwarding(CallIsAClassMethod()), id='decorator-forwarding-to-call-is-classmethod'),
        pytest.param(scope_with_unreadable_signature, id='function-with-unreadable-signature'),
        pytest.param(partial(scope_with_unreadable_signature), id='partial-of-function-with-unreadable-signature'),
        pytest.param(scope_wrapping_itself, id='function-wrapping-itself'),
        pytest.param(user_scope.__call__, id='method-wrapper-of-function'),
        pytest.param(ScopeMethods().scope.__call__, id='method-wrapper-of-bound-method'),
        pytest.param(TakesTheRequest().__call__.__call__, id='method-wrapper-of-bound-call'),
        pytest.param(partial(user_scope).__call__, id='method-wrapper-of-partial'),
        pytest.param(PartialSubclass(user_scope), id='partial-subclass'),
        pytest.param(PartialSubclass(scope_with_prefix, prefix='v2-'), id='keyword-partial-subclass'),
        pytest.param(partial(scope_with_option, option=ValueWhoseClassRaises()), id='binds-a-value-whose-class-raises'),
        pytest.param(SignatureRaises(), id='signature-raises'),
        *[
            pytest.param(scope, id=f'future-{name}')
            for name, scope in key_scope_markers.SCOPES_TAKING_THE_REQUEST_ALONE.items()
        ],
    ],
)
async def test_functions_that_take_the_request_alone_are_accepted(scope):
    app, runs = user_app(InMemoryBackend(), 'async', key_scope=scope)

    async with client_for(app) as http:
        response = await http.post('/pay', headers=headers('alice'))

    assert status(response) == 'new'
    assert runs == {'alice': 1}


@pytest.mark.parametrize(
    'scope',
    [
        pytest.param(operator.attrgetter('state.user'), id='attrgetter'),
        pytest.param(operator.itemgetter('x-user'), id='itemgetter'),
        pytest.param(operator.methodcaller('json'), id='methodcaller'),
        pytest.param(partial(operator.attrgetter('state')), id='partial-of-attrgetter'),
    ],
)
def test_operator_getters_that_take_one_object_are_accepted(scope):
    """attrgetter, itemgetter and methodcaller take one object, the Request, and call nothing that they hold."""
    assert idempotent(InMemoryBackend(), key_scope=scope) is not None


class CallIsABuiltin:
    """A builtin set as __call__, which Python calls as it is: what it runs cannot be read."""

    __call__ = len


# Builtins written in C that call what they get, and what they are given: idemptx refuses them whatever they get, rather
# than guess how they call it.
FORWARDERS = {'context-run': contextvars.copy_context().run, 'operator-call': operator.call}
FORWARDED = {
    'function-taking-the-request': ((user_scope,), {}),
    'function-taking-fewer': ((scope_taking_one_argument, 'v1'), {}),  # would call it with 'v1' and the Request
    'parameter-before-the-request': ((scope_taking_user_first, 'v1:'), {}),
    'keyword': ((scope_with_keyword_only_prefix,), {'prefix': 'v1:'}),
    'header-default': ((scope_with_header_default,), {}),
    'partial-binding-header': ((partial(scope_taking_user_first, Header()),), {}),
    'forwarder': ((operator.call, user_scope), {}),
}


@pytest.mark.parametrize(
    'make_value',
    [
        pytest.param(lambda: len, id='builtin-function'),
        pytest.param(lambda: str.upper, id='method-descriptor'),
        pytest.param(lambda: str.index, id='method-descriptor-taking-two'),
        pytest.param(lambda: getattr, id='builtin-without-a-signature'),
        pytest.param(lambda: 'user-v1:{0.state.user.id}'.format, id='bound-builtin-method'),
        pytest.param(lambda: types.FunctionType.__call__, id='slot-wrapper'),
        pytest.param(lambda: partial(getattr, object()), id='partial-of-builtin'),
        pytest.param(lambda: partial(sorted, key=len), id='partial-of-builtin-binding-a-keyword'),
        pytest.param(lambda: partial(len, 'x'), id='partial-of-builtin-binding-its-parameter'),
        pytest.param(lambda: partial(aiter, 1), id='partial-of-aiter'),
        pytest.param(lambda: partial(types.FunctionType.__call__, user_scope), id='slot-wrapper-of-a-function'),
        pytest.param(lambda: partial(vars(partial)['__call__'], partial(user_scope)), id='slot-wrapper-of-a-partial'),
        pytest.param(lambda: staticmethod(len), id='staticmethod-of-builtin'),
        pytest.param(CallIsABuiltin, id='call-is-a-builtin'),
        pytest.param(lambda: forwarding(len), id='wraps-builtin'),
        *[
            pytest.param(
                lambda forward=forward, args=args, kwargs=kwargs: partial(forward, *args, **kwargs),
                id=f'{forwarder}-{case}',
            )
            for forwarder, forward in FORWARDERS.items()
            for case, (args, kwargs) in FORWARDED.items()
        ],
    ],
)
def test_builtins_and_other_callables_written_in_c_are_refused(make_value):
    """
    What a builtin written in C runs cannot be read, and one may pass the Request on to code that idemptx cannot check
    (operator.call, Context.run), with arguments of its own: refused, whatever it would call, with a message that says
    to write the call in a closure.
    """
    with pytest.raises(TypeError) as raised:
        idempotent(InMemoryBackend(), key_scope=make_value())

    assert str(raised.value) == key_scope_check._CANNOT_FOLLOW
    assert 'closure' in str(raised.value)


@pytest.mark.asyncio
async def test_closure_that_makes_the_call_of_a_forwarding_builtin_is_accepted():
    """The way to call a function through a builtin: a closure, whose code is read, and runs."""
    app, runs = user_app(
        InMemoryBackend(), 'async', key_scope=lambda request: operator.call(scope_with_prefix, request, 'v2-')
    )

    async with client_for(app) as http:
        response = await http.post('/pay', headers=headers('alice'))

    assert status(response) == 'new'
    assert runs == {'alice': 1}


# What crafted objects make Python run when something reads or compares them: idemptx never does, to check key_scope nor
# to call it.
READS: Counter = Counter()


class AnnotationsObserved:
    """A callable object whose __annotations__, a property, counts its reads and raises."""

    def __init__(self, record: Callable[[], None]) -> None:
        self.record = record

    @property
    def __annotations__(self):  # type: ignore[override]
        READS['__annotations__'] += 1
        raise LookupError(SECRET_ID)

    def __call__(self, request: Request) -> str:
        self.record()
        return user_scope(request)


class AsyncAnnotationsObserved(AnnotationsObserved):
    async def __call__(self, request: Request) -> str:  # type: ignore[override]
        self.record()
        return user_scope(request)


class ClassObserved:
    """A callable object whose __class__, a property, counts its reads and raises."""

    def __init__(self, record: Callable[[], None]) -> None:
        self.record = record

    @property  # type: ignore[misc]
    def __class__(self):
        READS['__class__'] += 1
        raise LookupError(SECRET_ID)

    def __call__(self, request: Request) -> str:
        self.record()
        return user_scope(request)


class AsyncClassObserved(ClassObserved):
    async def __call__(self, request: Request) -> str:  # type: ignore[override]
        self.record()
        return user_scope(request)


class FuncNamesItself(partial[str]):
    """
    A subclass of partial that leaves its call alone, and whose func, a property, names the partial itself, as if it
    called itself: what it calls is the function that partial's own func holds.
    """

    @property
    def func(self) -> partial[str]:
        READS['func'] += 1
        if READS['func'] > 10:
            raise LookupError('the func of a partial was followed in a loop')
        return self


class ScopeMethodsOnTheLoop:
    async def scope(self, record: Callable[[], None], request: Request) -> str:
        record()
        return user_scope(request)


def recorded(record: Callable[[], None], request: Request) -> str:
    record()
    return user_scope(request)


async def recorded_on_the_loop(record: Callable[[], None], request: Request) -> str:
    record()
    return user_scope(request)


# Each form of key_scope, made with the function that records where it runs, and whether that is the event loop.
RESOLVED_FORMS: dict[str, tuple[Callable[[Callable[[], None]], Any], bool]] = {
    'function': (lambda record: partial(recorded, record), False),
    'coroutine-function': (lambda record: partial(recorded_on_the_loop, record), True),
    'annotations-property': (AnnotationsObserved, False),
    'annotations-property-of-coroutine-function': (AsyncAnnotationsObserved, True),
    'class-property': (ClassObserved, False),
    'class-property-of-coroutine-function': (AsyncClassObserved, True),
    'func-naming-the-partial': (lambda record: FuncNamesItself(recorded, record), False),
    'func-naming-the-partial-of-coroutine-function': (
        lambda record: FuncNamesItself(recorded_on_the_loop, record),
        True,
    ),
    'bound-coroutine-method': (lambda record: partial(ScopeMethodsOnTheLoop().scope, record), True),
    'staticmethod-of-coroutine-function': (lambda record: staticmethod(partial(recorded_on_the_loop, record)), True),
    'method-wrapper-of-coroutine-function': (lambda record: partial(recorded_on_the_loop, record).__call__, True),
}


@pytest.mark.asyncio
@pytest.mark.parametrize('form', list(RESOLVED_FORMS))
async def test_key_scope_runs_where_the_function_its_call_ends_in_runs_and_nothing_else_is_read(form):
    """
    The check that accepts key_scope also says where it runs: on the event loop if its call ends in a coroutine
    function, read from the code of that function alone, and in a worker thread otherwise. The decorator reads nothing
    else of it: neither its __annotations__ nor its __class__, nor the func of a partial but through partial itself.
    """
    READS.clear()
    make, on_the_loop = RESOLVED_FORMS[form]
    loop_thread = threading.get_ident()
    threads: list[bool] = []
    scope = make(lambda: threads.append(threading.get_ident() == loop_thread))
    app, runs = user_app(InMemoryBackend(), 'async', key_scope=scope)

    async with client_for(app) as http:
        response = await http.post('/pay', headers=headers('alice'))

    assert status(response) == 'new'
    assert runs == {'alice': 1}
    assert threads == [on_the_loop]
    assert READS == Counter()


class ReprObserved:
    """A value whose repr counts its calls and raises."""

    def __repr__(self) -> str:
        READS['__repr__'] += 1
        raise RuntimeError(SECRET_ID)


class KeyObserved:
    """A key that hashes like `name`, and counts every hash and comparison."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __hash__(self) -> int:
        READS['__hash__'] += 1
        return hash(self.name)

    def __eq__(self, other: object) -> bool:
        READS['__eq__'] += 1
        return False


class NameObserved(str):
    """A parameter name of a subclass of str, whose methods count their calls."""

    def __hash__(self) -> int:
        READS['name'] += 1
        return str.__hash__(self)

    def __eq__(self, other: object) -> bool:
        READS['name'] += 1
        return str.__eq__(self, other)

    def isidentifier(self) -> bool:
        READS['name'] += 1
        return True


def taking_anything(*args: Any, **kwargs: Any) -> str:
    return user_scope(args[-1])


def claiming(signature: inspect.Signature) -> Callable[..., str]:
    """A function whose code takes anything, and whose __signature__ claims what it takes."""
    scope = partial(taking_anything)
    scope.__signature__ = signature  # type: ignore[attr-defined]
    return scope


def claiming_a_default_whose_repr_raises() -> Callable[..., str]:
    return claiming(
        inspect.Signature(
            [
                inspect.Parameter('request', inspect.Parameter.POSITIONAL_OR_KEYWORD),
                inspect.Parameter('option', inspect.Parameter.POSITIONAL_OR_KEYWORD, default=ReprObserved()),
            ]
        )
    )


def claiming_a_name_of_another_type() -> Callable[..., str]:
    return claiming(
        inspect.Signature([inspect.Parameter(NameObserved('request'), inspect.Parameter.POSITIONAL_OR_KEYWORD)])
    )


def claiming_replaced_parameters() -> Callable[..., str]:
    signature = inspect.signature(user_scope)
    signature._parameters = dict(signature.parameters)  # type: ignore[attr-defined]
    return claiming(signature)


def claiming_a_parameter_that_is_not_one() -> Callable[..., str]:
    signature = inspect.signature(user_scope)
    signature._parameters = types.MappingProxyType({'request': 'not a parameter'})  # type: ignore[attr-defined]
    return claiming(signature)


def claiming_a_name_that_inspect_refuses() -> Callable[..., str]:
    """Claims one parameter, whose name, set after it was made, is no identifier: inspect refuses such a parameter."""
    parameter = inspect.Parameter('request', inspect.Parameter.POSITIONAL_OR_KEYWORD)
    parameter._name = 'the request'  # type: ignore[attr-defined]
    return claiming(inspect.Signature([parameter], __validate_parameters__=False))


def method_bound_with_the_most_arguments() -> Callable[..., str]:
    """A partial that binds as many arguments as idemptx follows, of a bound method, which binds one more."""
    return partial(types.MethodType(taking_anything, object()), *range(key_scope_check._MAX_ARGUMENTS))


def calling_itself() -> object:
    """An object whose class sets that object as __call__: calling it calls it again, and never reaches a function."""

    class CallsItself:
        pass

    scope = CallsItself()
    CallsItself.__call__ = scope  # type: ignore[assignment,method-assign]
    return scope


def calling_each_other() -> object:
    class First:
        pass

    class Second:
        pass

    first, second = First(), Second()
    First.__call__ = second  # type: ignore[assignment,method-assign]
    Second.__call__ = first  # type: ignore[assignment,method-assign]
    return first


def calling_itself_with_one_more_argument() -> object:
    """Calls itself again with one more argument each time: never the same call twice, never a function either."""

    class Grows:
        def __call__(self, *args: object) -> str:
            raise AssertionError('replaced below')

    scope = Grows()
    Grows.__call__ = staticmethod(partial(scope, 'again'))  # type: ignore[method-assign]
    return scope


def partial_with_a_keyword_of_another_type() -> Callable[..., str]:
    """A partial whose keywords got a key that is no str after it was made, which it cannot be called with."""
    scope = partial(scope_with_prefix, prefix='v2-')
    scope.keywords[KeyObserved('prefix')] = 'v3-'
    return scope


class CallObserved:
    @property
    def __call__(self) -> Callable[[Request], str]:
        READS['__call__'] += 1
        return user_scope


@pytest.mark.parametrize(
    ('make_value', 'message'),
    [
        pytest.param(
            lambda: partial(scope_taking_one_argument, 1, ReprObserved()),
            key_scope_check._ONE_PARAMETER,
            id='binding-too-many-with-a-repr-that-raises',
        ),
        pytest.param(
            lambda: partial(scope_taking_one_argument, ReprObserved()),
            key_scope_check._ONE_PARAMETER,
            id='binding-the-request-with-a-repr-that-raises',
        ),
        pytest.param(
            lambda: partial(scope_taking_one_argument, option=ReprObserved()),
            key_scope_check._ONE_PARAMETER,
            id='binding-a-keyword-it-does-not-take-with-a-repr-that-raises',
        ),
        pytest.param(
            lambda: types.MethodType(scope_taking_one_argument, ReprObserved()),
            key_scope_check._ONE_PARAMETER,
            id='method-bound-to-a-value-whose-repr-raises',
        ),
        pytest.param(
            claiming_a_default_whose_repr_raises,
            key_scope_check._ONE_PARAMETER,
            id='claiming-a-default-whose-repr-raises',
        ),
        pytest.param(
            claiming_a_name_of_another_type, key_scope_check._ONE_PARAMETER, id='claiming-a-name-of-another-type'
        ),
        pytest.param(claiming_replaced_parameters, key_scope_check._ONE_PARAMETER, id='claiming-replaced-parameters'),
        pytest.param(lambda: scope_claiming(len), key_scope_check._CALLABLE_CLAIM, id='claiming-a-builtin'),
        pytest.param(lambda: scope_claiming(str.upper), key_scope_check._CALLABLE_CLAIM, id='claiming-a-method-of-str'),
        pytest.param(
            lambda: scope_claiming(scope_returning_a_signature),
            key_scope_check._CALLABLE_CLAIM,
            id='claiming-a-function-that-returns-a-signature',
        ),
        pytest.param(
            lambda: scope_claiming(SignatureOfItsOwn([request_parameter(), option_parameter()])),
            key_scope_check._ONE_PARAMETER,
            id='claiming-a-signature-subclass-with-another-parameter',
        ),
        pytest.param(
            lambda: scope_claiming(SignatureClaimingOthers([request_parameter()])),
            key_scope_check._ONE_PARAMETER,
            id='claiming-a-signature-subclass-that-defines-its-parameters',
        ),
        pytest.param(
            lambda: scope_claiming(CallableSignature([request_parameter()])),
            key_scope_check._CALLABLE_CLAIM,
            id='claiming-a-signature-that-can-be-called',
        ),
        pytest.param(ClaimsThroughAMethod, key_scope_check._CALLABLE_CLAIM, id='class-claiming-through-a-method'),
        pytest.param(
            ClaimsThroughAStaticmethod, key_scope_check._CALLABLE_CLAIM, id='class-claiming-through-a-staticmethod'
        ),
        pytest.param(
            ClaimsThroughAClassmethod, key_scope_check._CALLABLE_CLAIM, id='class-claiming-through-a-classmethod'
        ),
        pytest.param(
            ClaimsThroughAMethodOfStr, key_scope_check._CALLABLE_CLAIM, id='class-claiming-through-a-method-of-str'
        ),
        pytest.param(
            ClaimsACallableSignature,
            key_scope_check._CALLABLE_CLAIM,
            id='class-claiming-a-signature-that-can-be-called',
        ),
        pytest.param(
            lambda: claiming_through_a_staticmethod_of(inspect.Signature([request_parameter(), option_parameter()])),
            key_scope_check._ONE_PARAMETER,
            id='class-claiming-another-parameter-through-a-staticmethod',
        ),
        pytest.param(
            lambda: with_own_claim(
                ClaimsThroughAMethod(), inspect.Signature([request_parameter(), option_parameter()])
            ),
            key_scope_check._ONE_PARAMETER,
            id='own-claim-of-another-parameter-hiding-a-method-of-its-class',
        ),
        pytest.param(
            lambda: with_own_claim(ClaimsTheRequest(), scope_returning_a_signature),
            key_scope_check._CALLABLE_CLAIM,
            id='own-claim-that-can-be-called-hiding-a-signature-of-its-class',
        ),
        pytest.param(
            claiming_a_parameter_that_is_not_one,
            key_scope_check._ONE_PARAMETER,
            id='claiming-a-parameter-that-is-not-one',
        ),
        pytest.param(
            claiming_a_name_that_inspect_refuses, key_scope_check._ONE_PARAMETER, id='claiming-a-name-inspect-refuses'
        ),
        pytest.param(CallObserved, key_scope_check._CANNOT_FOLLOW, id='call-is-a-property'),
        pytest.param(calling_itself, key_scope_check._CYCLE, id='calling-itself'),
        pytest.param(calling_each_other, key_scope_check._CYCLE, id='calling-each-other'),
        pytest.param(
            calling_itself_with_one_more_argument, key_scope_check._TOO_DEEP, id='calling-itself-with-more-arguments'
        ),
        pytest.param(
            lambda: partial(taking_anything, *range(300)), key_scope_check._TOO_DEEP, id='binding-too-many-arguments'
        ),
        pytest.param(
            method_bound_with_the_most_arguments, key_scope_check._TOO_DEEP, id='method-binding-one-argument-too-many'
        ),
        pytest.param(
            partial_with_a_keyword_of_another_type, key_scope_check._CANNOT_FOLLOW, id='keyword-of-another-type'
        ),
    ],
)
def test_crafted_key_scope_is_refused_with_a_fixed_message_without_running_its_code(make_value, message):
    """
    Objects made to trip the check, as a property that raises or a call that leads back to itself: idemptx follows
    none of them without bound, runs none of their code (no property, repr, hash or comparison) and refuses them with
    a fixed message, without an exception of theirs.
    """
    value = make_value()
    READS.clear()

    with pytest.raises(TypeError) as raised:
        idempotent(InMemoryBackend(), key_scope=value)

    assert str(raised.value) == message
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert READS == Counter()


def wrapped_in(layers: int) -> Callable[..., str]:
    """user_scope under `layers` layers of functools.wraps: each is one step to follow, and so is user_scope."""
    scope: Callable[..., str] = user_scope
    for _ in range(layers):
        scope = forwarding(scope)
    return scope


@pytest.mark.parametrize(
    ('make_value', 'accepted'),
    [
        pytest.param(lambda: wrapped_in(63), True, id='64-steps'),
        pytest.param(lambda: wrapped_in(64), False, id='65-steps'),
        pytest.param(lambda: partial(taking_anything, *range(256)), True, id='256-arguments'),
        pytest.param(lambda: partial(taking_anything, *range(257)), False, id='257-arguments'),
    ],
)
def test_call_is_followed_for_64_steps_with_256_arguments_bound_at_most(make_value, accepted):
    """The limits that the documentation gives: 64 steps, the function that the call ends in included, 256 arguments."""
    value = make_value()
    if accepted:
        assert idempotent(InMemoryBackend(), key_scope=value) is not None
        return
    with pytest.raises(TypeError) as raised:
        idempotent(InMemoryBackend(), key_scope=value)
    assert str(raised.value) == key_scope_check._TOO_DEEP


@pytest.mark.filterwarnings('ignore:non-string key in the __dict__ of class:RuntimeWarning')
def test_keys_of_another_type_in_a_namespace_are_never_hashed_or_compared():
    """
    The __dict__ of a class or of an object can hold a key that is no str, with the hash of a name that idemptx looks
    up: idemptx looks names up without hashing or comparing such a key, whose __eq__ is code of the application.
    """
    namespace: dict[object, object] = {'__call__': lambda self, request: user_scope(request)}
    namespace[KeyObserved('__call__')] = None
    namespace[KeyObserved('__signature__')] = None
    namespace[KeyObserved('__wrapped__')] = None
    with_odd_keys = type('WithOddKeys', (), namespace)()
    vars(with_odd_keys)[KeyObserved('__wrapped__')] = None
    vars(with_odd_keys)[KeyObserved('__signature__')] = None
    READS.clear()

    assert idempotent(InMemoryBackend(), key_scope=with_odd_keys) is not None
    assert READS == Counter()


# Run in a process of its own: an audit hook cannot be removed once added.
READ_CLAIMS_WITHOUT_GC = """
import inspect, json, sys
from idemptx import idempotent
from idemptx._key_scope_check import _ONE_PARAMETER
from idemptx.backend import InMemoryBackend

def scope(request):
    return 'user'

def taking_anything(*args):
    return 'user'

taking_anything.__signature__ = inspect.signature(scope)
outcome = {'claim-without-the-hook': idempotent(InMemoryBackend(), key_scope=taking_anything) is not None}

def deny(event, args):
    if event == 'gc.get_referents':
        raise RuntimeError('gc.get_referents is denied')

sys.addaudithook(deny)
outcome['no-claim'] = idempotent(InMemoryBackend(), key_scope=scope) is not None
try:
    idempotent(InMemoryBackend(), key_scope=taking_anything)
except TypeError as refused:
    outcome['claim'] = [str(refused) == _ONE_PARAMETER, refused.__cause__ is None, refused.__context__ is None]
print(json.dumps(outcome))
"""


def test_claimed_signature_is_refused_when_its_parameters_cannot_be_read():
    """
    idemptx reads the parameters that a claimed Signature holds through gc.get_referents (see _proxied_dict), which an
    audit hook can deny: the claim is then refused with the fixed TypeError, and key_scope without a claim, which does
    not need it, is accepted.
    """
    done = subprocess.run([sys.executable, '-c', READ_CLAIMS_WITHOUT_GC], capture_output=True, text=True, timeout=60)

    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {'claim-without-the-hook': True, 'no-claim': True, 'claim': [True, True, True]}


PLACEHOLDER = getattr(functools, 'Placeholder', None)
NEEDS_PLACEHOLDER = pytest.mark.skipif(PLACEHOLDER is None, reason='functools.Placeholder needs Python 3.14')


@NEEDS_PLACEHOLDER
@pytest.mark.asyncio
@pytest.mark.parametrize(
    'make_scope',
    [
        pytest.param(lambda: partial(scope_with_prefix, PLACEHOLDER, 'v2-'), id='placeholder-for-the-request'),
        pytest.param(
            lambda: partial(partial(scope_with_two_prefixes, PLACEHOLDER, 'a-'), PLACEHOLDER, 'b-'),
            id='nested-placeholders',
        ),
        pytest.param(
            lambda: partial(partial(scope_with_two_prefixes, PLACEHOLDER, 'a-'), second='b-'),
            id='placeholder-then-keyword',
        ),
    ],
)
async def test_placeholder_of_a_partial_takes_the_request(make_scope):
    """A functools.Placeholder leaves its position to the Request, and the values after it follow the Request."""
    app, runs = user_app(InMemoryBackend(), 'async', key_scope=make_scope())

    async with client_for(app) as http:
        response = await http.post('/pay', headers=headers('alice'))

    assert status(response) == 'new'
    assert runs == {'alice': 1}


@NEEDS_PLACEHOLDER
@pytest.mark.parametrize(
    ('make_value', 'message'),
    [
        pytest.param(
            lambda: partial(scope_with_two_prefixes, PLACEHOLDER, 'a-'),
            key_scope_check._ONE_PARAMETER,
            id='placeholder-leaving-a-parameter',
        ),
        pytest.param(
            lambda: partial(scope_with_two_prefixes, PLACEHOLDER, PLACEHOLDER, 'b-'),
            key_scope_check._ONE_PARAMETER,
            id='two-placeholders',
        ),
        pytest.param(
            lambda: partial(scope_after_two_prefixes, PLACEHOLDER, 'b-'),
            key_scope_check._ONE_PARAMETER,
            id='placeholder-before-the-parameter-of-the-request',
        ),
        pytest.param(
            lambda: partial(scope_with_option, PLACEHOLDER, Header()),
            key_scope_check._BINDS_A_MARKER,
            id='placeholder-then-header',
        ),
        pytest.param(
            lambda: partial(scope_taking_one_argument, PLACEHOLDER, ReprObserved()),
            key_scope_check._ONE_PARAMETER,
            id='placeholder-then-too-many-with-a-repr-that-raises',
        ),
    ],
)
def test_placeholder_that_leaves_the_request_anything_but_its_only_parameter_is_refused(make_value, message):
    value = make_value()
    READS.clear()

    with pytest.raises(TypeError) as raised:
        idempotent(InMemoryBackend(), key_scope=value)

    assert str(raised.value) == message
    assert READS == Counter()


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
    """
    Path, Query, Header, Cookie, Body, Form, File, a bare pydantic Field(), Depends and Security, in both places, and
    bound by a partial, by position or by keyword.
    """
    with pytest.raises(TypeError, match=re.escape(ONE_PARAMETER)):
        idempotent(InMemoryBackend(), key_scope=scope_with(FASTAPI_MARKERS[marker](), place))
    with pytest.raises(TypeError, match=re.escape(BINDS_A_MARKER)):
        idempotent(InMemoryBackend(), key_scope=partial(scope_taking_user_first, FASTAPI_MARKERS[marker]()))
    with pytest.raises(TypeError, match=re.escape(BINDS_A_MARKER)):
        idempotent(InMemoryBackend(), key_scope=partial(scope_with_option, option=FASTAPI_MARKERS[marker]()))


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


# Type aliases of the type statement (PEP 695), which needs Python 3.12: compiled from this source, so that this module
# still compiles on Python 3.11.
TYPE_STATEMENT_SCOPES = """
type HeaderAlias = Annotated[str, Header()]
type DependsAlias = Annotated[str, Depends(authenticate)]
type NestedAlias = HeaderAlias
type GenericHeader[T] = Annotated[T, Header()]
type OptionalHeader = HeaderAlias | None
type DocumentedAlias = Annotated[str, 'not a FastAPI marker']
type RequestAlias = Request
type Recursive = list[Recursive]

def header_alias(request: Request, x_tenant: HeaderAlias = '') -> str:
    return f'tenant-v1:{x_tenant}'

def depends_alias(request: Request, user: DependsAlias = '') -> str:
    return f'user-v1:{user}'

def nested_alias(request: Request, x_tenant: NestedAlias = '') -> str:
    return f'tenant-v1:{x_tenant}'

def generic_alias(request: Request, x_tenant: GenericHeader[str] = '') -> str:
    return f'tenant-v1:{x_tenant}'

def alias_of_union(request: Request, x_tenant: OptionalHeader = None) -> str:
    return f'tenant-v1:{x_tenant}'

def union_with_alias(request: Request, x_tenant: HeaderAlias | None = None) -> str:
    return f'tenant-v1:{x_tenant}'

def documented_alias(request: Request, prefix: DocumentedAlias = 'user-v1') -> str:
    return f'{prefix}:{request.state.user.id}'

def request_alias(request: RequestAlias) -> str:
    return user_scope(request)

def recursive_alias(request: Recursive | Request) -> str:
    return user_scope(request)
"""


@pytest.mark.skipif(sys.version_info < (3, 12), reason='the type statement (PEP 695) needs Python 3.12')
@pytest.mark.asyncio
async def test_type_statement_aliases_are_never_evaluated_to_check_key_scope():
    scopes: dict[str, Any] = {
        'Annotated': Annotated,
        'Depends': Depends,
        'Header': Header,
        'Request': Request,
        'authenticate': authenticate,
        'user_scope': user_scope,
    }
    exec(TYPE_STATEMENT_SCOPES, scopes)

    for name in (
        'header_alias',
        'depends_alias',
        'nested_alias',
        'generic_alias',
        'alias_of_union',
        'union_with_alias',
        'documented_alias',
    ):
        with pytest.raises(TypeError, match=re.escape(ONE_PARAMETER)):
            idempotent(InMemoryBackend(), key_scope=scopes[name])
    for name in ('request_alias', 'recursive_alias'):
        app, runs = user_app(InMemoryBackend(), 'async', key_scope=scopes[name])
        async with client_for(app) as http:
            response = await http.post('/pay', headers=headers('alice'))
        assert status(response) == 'new', name
        assert runs == {'alice': 1}, name


@pytest.mark.skipif(sys.version_info < (3, 14), reason='annotations are evaluated lazily from Python 3.14')
def test_lazily_evaluated_annotations_are_never_evaluated_to_check_key_scope():
    """
    On Python 3.14+, annotations without `from __future__ import annotations` are evaluated when asked for, and
    inspect.signature() raises NameError for a name that cannot be resolved: idemptx reads none of them.
    """
    scopes = list(key_scope_deferred.SCOPES_WITH_OTHER_PARAMETERS.values())
    assert len(scopes) == 14
    for scope in scopes:
        with pytest.raises(TypeError, match=re.escape(ONE_PARAMETER)):
            idempotent(InMemoryBackend(), key_scope=scope)


@pytest.mark.skipif(sys.version_info < (3, 14), reason='annotations are evaluated lazily from Python 3.14')
@pytest.mark.asyncio
async def test_lazily_evaluated_annotations_of_the_request_are_accepted():
    for name, scope in key_scope_deferred.SCOPES_TAKING_THE_REQUEST_ALONE.items():
        app, runs = user_app(InMemoryBackend(), 'async', key_scope=scope)
        async with client_for(app) as http:
            response = await http.post('/pay', headers=headers('alice'))
        assert status(response) == 'new', name
        assert runs == {'alice': 1}, name


@pytest.mark.skipif(sys.version_info < (3, 14), reason='annotations are evaluated lazily from Python 3.14')
@pytest.mark.asyncio
async def test_annotations_are_never_evaluated_to_check_or_call_key_scope():
    """
    On Python 3.14+, an annotation is code that runs when something asks for it: idemptx never does, to check key_scope
    when it is applied nor to call it, whether key_scope is accepted or refused.
    """
    assert key_scope_deferred.ANNOTATIONS_EVALUATED == 0
    for name, scope in key_scope_deferred.COUNTED_SCOPES_WITH_OTHER_PARAMETERS.items():
        with pytest.raises(TypeError, match=re.escape(ONE_PARAMETER)):
            idempotent(InMemoryBackend(), key_scope=scope)
        assert key_scope_deferred.ANNOTATIONS_EVALUATED == 0, name
    for name, scope in key_scope_deferred.COUNTED_SCOPES_TAKING_THE_REQUEST_ALONE.items():
        app, runs = user_app(InMemoryBackend(), 'async', key_scope=scope)
        async with client_for(app) as http:
            response = await http.post('/pay', headers=headers('alice'))
        assert status(response) == 'new', name
        assert key_scope_deferred.ANNOTATIONS_EVALUATED == 0, name

    # The counter counts: reading the annotations evaluates them.
    inspect.get_annotations(key_scope_deferred.counted_request_alone)
    assert key_scope_deferred.ANNOTATIONS_EVALUATED == 2


def test_key_scope_type_alias_is_exported():
    assert 'KeyScope' in idemptx.__all__
    assert idemptx.KeyScope is decorator_module.KeyScope
    scope: KeyScope = user_scope
    assert idempotent(InMemoryBackend(), key_scope=scope) is not None
    assert idempotent(InMemoryBackend(), key_scope=None) is not None
