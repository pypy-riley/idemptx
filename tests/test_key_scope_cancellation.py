"""
key_scope and the cancellation of a request, by the server's Task.cancel() and by an anyio cancel scope.

A cancellation while key_scope runs ends the request before it reads the cache or takes the lock: nothing is stored,
and a retry runs the endpoint. A cancellation while the endpoint runs keeps the guarantees of 0.3.1, under the
request's scope: without key_scope, the response is stored under the key that 0.3.1 uses. A plain-function key_scope
keeps its worker thread until it returns, with threads of its own, handed out first come, first served.

Races are ordered with events, never with sleeps (see tests/test_locking.py, whose cancel sources these tests use).
"""

import asyncio
import logging
import threading

import anyio.to_thread
import pytest
from fastapi import FastAPI, HTTPException, Request
from httpx import AsyncClient
from idemptx import decorator as decorator_module
from idemptx.backend.memory import InMemoryBackend
from starlette.concurrency import run_in_threadpool

from tests.test_locking import (
    ANYIO_CANCEL_SOURCES,
    CANCEL_SOURCES,
    STEP_TIMEOUT,
    BlockingWork,
    HookedBackend,
    build_sync_app,
    client_for,
    ended,
    is_in_progress,
    running_heartbeats,
    status,
    wait_for_abandoned_tasks,
    wait_until,
    write_waits_first,
)

KEY = 'cancel-key-scope'


def scope_of_user(request: Request) -> str:
    """The scope of the user that the X-User header names: these tests leave authentication out."""
    return f'user-v1:{request.headers["x-user"]}'


async def send_as(client: AsyncClient, user: str, key: str = KEY):
    return await client.post('/pay', headers={'Idempotency-Key': key, 'X-User': user})


async def stored(storage, key: str, scope: str | None):
    return await decorator_module._call_backend(
        storage, 'get', decorator_module._storage_key('POST', '/pay', key, scope=scope)
    )


class BlockingScope:
    """
    A key_scope that holds its first call until it is released, then returns the scope of the user in the X-User
    header: a plain function, in its worker thread, or a coroutine function, on the event loop.
    """

    def __init__(self, kind: str, *, then: str = 'returns'):
        self.kind = kind
        self.then = then  # what the first call does once released: 'returns', 'raises', 'http-exception' or 'invalid'
        self.calls = 0
        self.started = threading.Event()
        self.release = threading.Event()
        self.returned = threading.Event()

    def _enter(self) -> bool:
        self.calls += 1
        if self.calls == 1:
            self.started.set()
            return True
        return False

    @property
    def key_scope(self):
        if self.kind == 'def':

            def blocking_scope(request: Request) -> str:
                if self._enter():
                    assert self.release.wait(STEP_TIMEOUT), 'the test never released key_scope'
                    self.returned.set()
                    if self.then == 'raises':
                        raise LookupError('no session for alice@example.com')
                    if self.then == 'http-exception':
                        raise HTTPException(status_code=401)
                    if self.then == 'invalid':
                        return ''
                return scope_of_user(request)

            return blocking_scope

        async def waiting_scope(request: Request) -> str:
            if self._enter():
                await asyncio.Event().wait()  # until the request is cancelled
            return scope_of_user(request)

        return waiting_scope


def build_users_work_app(storage, work: BlockingWork, *, endpoint: str, **options) -> FastAPI:
    """
    An app whose endpoint does `work` and returns the user it ran for: a plain `def` endpoint in its worker thread, or
    an `async def` one that hands it to the threadpool (see build_work_app in tests/test_locking.py).
    """
    if endpoint == 'def':

        def pay(request: Request) -> dict[str, str]:
            work()
            return {'user': request.headers['x-user']}

    else:

        async def pay(request: Request) -> dict[str, str]:
            await run_in_threadpool(work)
            return {'user': request.headers['x-user']}

    return build_sync_app(storage, pay, **options)


def counting_endpoint(calls: list):
    def pay(request: Request) -> dict[str, int]:
        calls.append(request.headers['x-user'])
        return {'call': len(calls)}

    return pay


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['def', 'async'])
@pytest.mark.parametrize('source', CANCEL_SOURCES)
async def test_cancellation_while_key_scope_runs_ends_the_request_before_the_backend_is_called(source, kind):
    storage = HookedBackend(InMemoryBackend())
    scope = BlockingScope(kind)
    calls: list[str] = []
    cancel = CANCEL_SOURCES[source]()
    app = build_sync_app(storage, counting_endpoint(calls), key_scope=scope.key_scope)

    async with client_for(cancel.install(app)) as client:
        task = asyncio.create_task(send_as(client, 'alice'))
        try:
            assert await asyncio.to_thread(scope.started.wait, STEP_TIMEOUT)
            cancel.cancel(task)
            await cancel.issued()
        finally:
            scope.release.set()
        await ended(task)
        await cancel.ended_cancelled(task)

        # Neither the cache nor the lock was touched: there is nothing to give back or to store.
        assert sum(storage.counts.values()) == 0
        assert running_heartbeats() == []
        retry = await asyncio.wait_for(send_as(client, 'alice'), STEP_TIMEOUT)

    assert status(retry) == 'new'
    assert retry.json() == {'call': 1}
    assert calls == ['alice']
    assert scope.calls == 2
    await wait_for_abandoned_tasks()


@pytest.mark.asyncio
@pytest.mark.parametrize('then', ['raises', 'http-exception', 'invalid'])
@pytest.mark.parametrize('source', ANYIO_CANCEL_SOURCES)
async def test_anyio_cancellation_while_a_plain_key_scope_runs_goes_through_whatever_it_then_does(caplog, source, then):
    # anyio does not interrupt the worker thread: the cancellation goes through once key_scope has returned, instead of
    # its error, which is neither logged nor kept with the cancellation (it may hold user data).
    caplog.set_level(logging.DEBUG, logger='idemptx')
    storage = HookedBackend(InMemoryBackend())
    scope = BlockingScope('def', then=then)
    cancel = CANCEL_SOURCES[source]()
    app = build_sync_app(storage, counting_endpoint([]), key_scope=scope.key_scope)

    async with client_for(cancel.install(app)) as client:
        task = asyncio.create_task(send_as(client, 'alice'))
        try:
            assert await asyncio.to_thread(scope.started.wait, STEP_TIMEOUT)
            cancel.cancel(task)
            await cancel.issued()
        finally:
            scope.release.set()
        await ended(task)
        await cancel.ended_cancelled(task)

    assert scope.returned.is_set()
    assert sum(storage.counts.values()) == 0
    assert not [record for record in caplog.records if record.name.startswith('idemptx')]
    assert 'alice@example.com' not in caplog.text


@pytest.mark.asyncio
async def test_plain_key_scope_keeps_its_thread_until_it_returns_when_the_server_cancels_its_request():
    scope = BlockingScope('def')
    app = build_sync_app(InMemoryBackend(), counting_endpoint([]), key_scope=scope.key_scope)
    try:
        async with client_for(app) as client:
            task = asyncio.create_task(send_as(client, 'alice'))
            assert await asyncio.to_thread(scope.started.wait, STEP_TIMEOUT)
            task.cancel()  # the server's Task.cancel(): the request stops waiting for key_scope at once
            await ended(task)
            assert task.cancelled()
            assert not scope.returned.is_set()
        limiter = decorator_module._key_scope_limiter()
        assert limiter.borrowed_tokens == 1  # key_scope still has its thread
        assert limiter.statistics().tasks_waiting == 0
    finally:
        scope.release.set()
    await wait_until(lambda: limiter.borrowed_tokens == 0)  # given back once key_scope returned


@pytest.mark.asyncio
@pytest.mark.parametrize('source', CANCEL_SOURCES)
async def test_plain_key_scope_still_waiting_for_a_thread_never_starts_once_its_request_is_cancelled(
    monkeypatch, source
):
    monkeypatch.setattr(decorator_module, '_KEY_SCOPE_THREAD_LIMIT', 1)
    scope = BlockingScope('def')
    calls: list[str] = []
    cancel = CANCEL_SOURCES[source]()
    try:
        async with (
            client_for(build_sync_app(InMemoryBackend(), counting_endpoint(calls), key_scope=scope.key_scope)) as other,
            client_for(
                cancel.install(build_sync_app(InMemoryBackend(), counting_endpoint(calls), key_scope=scope.key_scope))
            ) as client,
        ):
            holder = asyncio.create_task(send_as(other, 'alice'))  # its key_scope has the only thread
            assert await asyncio.to_thread(scope.started.wait, STEP_TIMEOUT)
            limiter = decorator_module._key_scope_limiter()
            task = asyncio.create_task(send_as(client, 'bob'))
            await wait_until(lambda: limiter.statistics().tasks_waiting == 1)  # its key_scope waits for that thread
            cancel.cancel(task)
            await ended(task)
            await cancel.ended_cancelled(task)
            scope.release.set()
            assert status(await asyncio.wait_for(holder, STEP_TIMEOUT)) == 'new'
    finally:
        scope.release.set()

    assert scope.calls == 1  # the cancelled request's key_scope never ran, not even once the thread was free
    assert calls == ['alice']
    await wait_until(lambda: limiter.borrowed_tokens == 0)
    await wait_for_abandoned_tasks()


@pytest.mark.asyncio
async def test_key_scope_threads_are_apart_from_backend_threads(monkeypatch):
    monkeypatch.setattr(decorator_module, '_KEY_SCOPE_THREAD_LIMIT', 1)
    monkeypatch.setattr(decorator_module, '_BACKEND_THREAD_LIMIT', 1)
    scope = BlockingScope('def')
    try:
        async with client_for(
            build_sync_app(InMemoryBackend(), counting_endpoint([]), key_scope=scope.key_scope)
        ) as client:
            task = asyncio.create_task(send_as(client, 'alice'))
            assert await asyncio.to_thread(scope.started.wait, STEP_TIMEOUT)
            # key_scope holds its only thread: backend calls, lock refreshes included, still get theirs, and so do the
            # plain-function endpoints of Starlette's threadpool.
            assert (
                await asyncio.wait_for(decorator_module._call_backend(InMemoryBackend(), 'get', 'other'), STEP_TIMEOUT)
                is None
            )
            assert await anyio.to_thread.run_sync(threading.get_ident) != threading.get_ident()
            assert decorator_module._backend_limiter().borrowed_tokens == 0
            assert decorator_module._key_scope_limiter().borrowed_tokens == 1
            scope.release.set()
            assert status(await asyncio.wait_for(task, STEP_TIMEOUT)) == 'new'
    finally:
        scope.release.set()


ENDPOINT_CANCELLATIONS = [
    *(pytest.param('def', source, id=f'def-{source}') for source in CANCEL_SOURCES),
    *(pytest.param('async', source, id=f'async-{source}') for source in ANYIO_CANCEL_SOURCES),
]


@pytest.mark.asyncio
@pytest.mark.parametrize('scoped', [False, True], ids=['without-key-scope', 'with-key-scope'])
@pytest.mark.parametrize(('endpoint', 'source'), ENDPOINT_CANCELLATIONS)
async def test_response_of_an_endpoint_whose_request_is_cancelled_is_stored_under_its_scope(
    backend, endpoint, source, scoped
):
    """
    The guarantees of 0.3.1 for a def endpoint that runs to its end although its request is cancelled, and for an async
    endpoint that returns although an anyio cancel scope cancelled it: the request keeps the lock until the endpoint
    returns, stores its response, and only then lets the cancellation through. With key_scope, under its scope: another
    user with the same Idempotency-Key runs the endpoint for themselves meanwhile. Without key_scope, under the key of
    0.3.1, which that user shares.
    """
    work = BlockingWork()
    options = {'key_scope': scope_of_user} if scoped else {}
    app = build_users_work_app(write_waits_first(backend), work, endpoint=endpoint, **options)
    cancel = CANCEL_SOURCES[source]()

    async with client_for(cancel.install(app)) as client:
        task = asyncio.create_task(send_as(client, 'alice'))
        try:
            assert await asyncio.to_thread(work.started.wait, STEP_TIMEOUT)
            cancel.cancel(task)
            retry_while_running = await asyncio.wait_for(send_as(client, 'alice'), STEP_TIMEOUT)
            other_while_running = await asyncio.wait_for(send_as(client, 'bob'), STEP_TIMEOUT)
            assert not task.done()
        finally:
            work.release.set()
        await ended(task)
        await cancel.ended_cancelled(task)
        assert running_heartbeats() == []
        retry_after = await asyncio.wait_for(send_as(client, 'alice'), STEP_TIMEOUT)
        other_after = await asyncio.wait_for(send_as(client, 'bob'), STEP_TIMEOUT)

    assert is_in_progress(retry_while_running)  # the request keeps the lock until the endpoint returns
    assert status(retry_after) == 'hit'  # its response was stored before the cancellation went through
    assert retry_after.json() == {'user': 'alice'}
    if scoped:
        assert status(other_while_running) == 'new'
        assert other_while_running.json() == {'user': 'bob'}
        assert status(other_after) == 'hit'
        assert other_after.json() == {'user': 'bob'}
        assert work.calls == 2
        assert await stored(backend, KEY, 'user-v1:alice') is not None
        assert await stored(backend, KEY, 'user-v1:bob') is not None
        assert await stored(backend, KEY, None) is None
    else:
        assert is_in_progress(other_while_running)
        assert status(other_after) == 'hit'
        assert other_after.json() == {'user': 'alice'}  # the response stored for the key, whoever sends it
        assert work.calls == 1
        assert await stored(backend, KEY, None) is not None
    await wait_for_abandoned_tasks()
