"""
key_scope and the cancellation of a request, by the server's Task.cancel() and by an anyio cancel scope.

A cancellation while key_scope runs, or while the request awaits what it returned, ends the request before it reads the
cache or takes the lock, whatever key_scope then returns or raises: nothing is stored or logged, and a retry runs the
endpoint. What key_scope returns after its request was cancelled is disposed of once: a coroutine that has not started is
closed, and a Task or a Future is left running, never cancelled, and an exception it raises later is retrieved, never
handed to the event loop's exception handler. A cancellation while the endpoint runs keeps the guarantees of 0.3.1, under
the request's scope: without key_scope, the response is stored under the key that 0.3.1 uses. A plain-function key_scope
keeps its worker thread until it returns, with threads of its own, handed out first come, first served.

Races are ordered with events, never with sleeps (see tests/locking_helpers.py, whose cancel sources these tests use).
"""

import asyncio
import gc
import inspect
import logging
import threading
import warnings
import weakref
from collections.abc import Callable

import anyio.from_thread
import anyio.to_thread
import pytest
from fastapi import FastAPI, HTTPException, Request
from httpx import AsyncClient
from idemptx import decorator as decorator_module
from idemptx.backend.memory import InMemoryBackend
from starlette.concurrency import run_in_threadpool

from tests.helpers import STEP_TIMEOUT, client_for, ended, wait_for_abandoned_tasks, wait_until
from tests.locking_helpers import (
    ANYIO_CANCEL_SOURCES,
    FIRST_REQUEST_CANCEL_SOURCES,
    BlockingWork,
    HookedBackend,
    build_sync_app,
    is_in_progress,
    running_heartbeats,
    status,
    write_waits_first,
)

KEY = 'cancel-key-scope'


def scope_of_user(request: Request) -> str:
    """The scope of the user that the X-User header names: these tests leave authentication out."""
    return f'user-v1:{request.headers["x-user"]}'


async def send_as(client: AsyncClient, user: str):
    return await client.post('/pay', headers={'Idempotency-Key': KEY, 'X-User': user})


async def stored(storage, key: str, scope: str | None):
    return await decorator_module._call_backend(
        storage, 'get', decorator_module._storage_key('POST', '/pay', key, scope=scope)
    )


class ClassRaises:
    """A result whose __class__ raises an HTTPException: an object can make isinstance() raise that way."""

    @property  # type: ignore[misc]
    def __class__(self):
        raise HTTPException(status_code=409, detail='alice@example.com')


class BlockingScope:
    """
    A key_scope that holds its first call until it is released, then does what `then` says, and returns the scope of
    the user in the X-User header on later calls. Its kinds:

    - 'def': a plain function, held in its worker thread;
    - 'async': a coroutine function, held at an await that a cancellation interrupts;
    - 'async-thread': a coroutine function that waits in the threadpool, which anyio does not interrupt;
    - 'def-coroutine': a plain function, held in its worker thread, that then returns a coroutine (kept in
      `coroutines`, in the order of the calls) that returns the result;
    - 'def-waiting-coroutine': a plain function that returns at once a coroutine that waits in the threadpool.
    """

    def __init__(self, kind: str, *, then: str = 'returns'):
        self.kind = kind
        # What the first call does once released: 'returns', 'raises', 'http-exception', 'invalid' or 'class-raises'.
        self.then = then
        self.calls = 0
        self.started = threading.Event()
        self.release = threading.Event()
        self.returned = threading.Event()
        self.coroutines: list = []
        self.coroutine_ran = threading.Event()
        self.first_coroutine_ran = threading.Event()  # that of the first call

    def _enter(self) -> bool:
        self.calls += 1
        if self.calls == 1:
            self.started.set()
            return True
        return False

    def _hold(self) -> None:
        assert self.release.wait(STEP_TIMEOUT), 'the test never released key_scope'
        self.returned.set()

    def _finish(self, request: Request, first: bool) -> object:
        if first and self.then == 'raises':
            raise LookupError('no session for alice@example.com')
        if first and self.then == 'http-exception':
            raise HTTPException(status_code=401)
        if first and self.then == 'invalid':
            return ''
        if first and self.then == 'class-raises':
            return ClassRaises()
        return scope_of_user(request)

    def _blocking(self, request: Request) -> object:
        first = self._enter()
        if first:
            self._hold()
        return self._finish(request, first)

    async def _later(self, request: Request, first: bool) -> object:
        self.coroutine_ran.set()
        if first:
            self.first_coroutine_ran.set()
        return self._finish(request, first)

    async def _waiting(self, request: Request) -> object:
        first = self._enter()
        if first:
            await asyncio.Event().wait()  # until the request is cancelled
        return self._finish(request, first)

    async def _in_threadpool(self, request: Request) -> object:
        return await run_in_threadpool(self._blocking, request)

    def _returning_a_coroutine(self, request: Request):
        # The coroutine is made and kept before the call can be held, so that `coroutines` follows the order of the
        # calls, however late the worker thread of the first one goes on once it is released.
        coroutine = self._later(request, self.calls == 0)
        self.coroutines.append(coroutine)
        if self._enter():
            self._hold()
        return coroutine

    def _returning_a_waiting_coroutine(self, request: Request):
        return run_in_threadpool(self._blocking, request)

    @property
    def key_scope(self):
        return {
            'def': self._blocking,
            'async': self._waiting,
            'async-thread': self._in_threadpool,
            'def-coroutine': self._returning_a_coroutine,
            'def-waiting-coroutine': self._returning_a_waiting_coroutine,
        }[self.kind]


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


SCOPE_KINDS = ['def', 'async', 'async-thread', 'def-coroutine', 'def-waiting-coroutine']


def idemptx_records(caplog) -> list:
    return [record for record in caplog.records if record.name.startswith('idemptx')]


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', SCOPE_KINDS)
@pytest.mark.parametrize('source', FIRST_REQUEST_CANCEL_SOURCES)
async def test_cancellation_while_key_scope_runs_ends_the_request_before_the_backend_is_called(caplog, source, kind):
    caplog.set_level(logging.DEBUG, logger='idemptx')
    storage = HookedBackend(InMemoryBackend())
    scope = BlockingScope(kind)
    calls: list[str] = []
    cancel = FIRST_REQUEST_CANCEL_SOURCES[source]()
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
    assert idemptx_records(caplog) == []
    if kind == 'def-coroutine':
        # The coroutine returned after the cancellation never ran: it was closed instead.
        await wait_until(lambda: inspect.getcoroutinestate(scope.coroutines[0]) == inspect.CORO_CLOSED)
        assert scope.coroutines[0] is not scope.coroutines[-1]
    await wait_for_abandoned_tasks()


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['empty-cache', 'cached-response', 'scope-raises'])
async def test_server_cancellation_that_key_scope_never_awaited_ends_the_request_before_the_backend_is_called(
    caplog, backend, case
):
    """
    The server's Task.cancel() only asks for a cancellation, which reaches the request at its next await that
    suspends. key_scope may run to its end without one, as this one does, which cancels its own request and then
    returns or raises at once, and so may the backend calls that come next: the request yields before it uses what
    key_scope gave, and ends with the cancellation there, before it reads the cache or takes the lock.
    """
    caplog.set_level(logging.DEBUG, logger='idemptx')
    storage = HookedBackend(backend)
    calls: list[str] = []
    cancelling = False

    async def scope(request: Request) -> str:
        if cancelling:
            asyncio.current_task().cancel()
            if case == 'scope-raises':
                raise LookupError('alice@example.com')
        return scope_of_user(request)

    app = build_sync_app(storage, counting_endpoint(calls), key_scope=scope)
    async with client_for(app) as client:
        if case == 'cached-response':
            assert status(await send_as(client, 'alice')) == 'new'
            storage.counts.clear()
            calls.clear()
        cancelling = True
        task = asyncio.create_task(send_as(client, 'alice'))
        await asyncio.wait({task}, timeout=STEP_TIMEOUT)

        assert task.cancelled()
        assert sum(storage.counts.values()) == 0
        assert calls == []
        assert running_heartbeats() == []
        assert idemptx_records(caplog) == []
        cancelling = False
        retry = await asyncio.wait_for(send_as(client, 'alice'), STEP_TIMEOUT)

    assert status(retry) == ('hit' if case == 'cached-response' else 'new')
    assert retry.json() == {'call': 1}
    assert calls == ([] if case == 'cached-response' else ['alice'])


@pytest.mark.asyncio
@pytest.mark.parametrize('then', ['raises', 'http-exception', 'invalid', 'class-raises'])
@pytest.mark.parametrize('kind', ['def', 'async-thread', 'def-coroutine', 'def-waiting-coroutine'])
@pytest.mark.parametrize('source', FIRST_REQUEST_CANCEL_SOURCES)
async def test_cancellation_while_key_scope_runs_goes_through_whatever_it_then_does(caplog, source, kind, then):
    # Neither a worker thread nor the threadpool is interrupted: the cancellation goes through once key_scope or what it
    # returned is done, instead of its error or its invalid result, which is neither logged, nor answered, nor kept with
    # the cancellation (it may hold user data).
    caplog.set_level(logging.DEBUG, logger='idemptx')
    storage = HookedBackend(InMemoryBackend())
    scope = BlockingScope(kind, then=then)
    calls: list[str] = []
    cancel = FIRST_REQUEST_CANCEL_SOURCES[source]()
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
        assert await asyncio.to_thread(scope.returned.wait, STEP_TIMEOUT)
        await wait_until(lambda: decorator_module._key_scope_limiter().borrowed_tokens == 0)
        assert sum(storage.counts.values()) == 0
        assert calls == []
        retry = await asyncio.wait_for(send_as(client, 'alice'), STEP_TIMEOUT)

    assert status(retry) == 'new'
    assert calls == ['alice']
    assert idemptx_records(caplog) == []
    assert 'alice@example.com' not in caplog.text
    if kind == 'def-coroutine':
        await wait_until(lambda: inspect.getcoroutinestate(scope.coroutines[0]) == inspect.CORO_CLOSED)
        assert not scope.first_coroutine_ran.is_set()  # closed without running
        assert scope.coroutine_ran.is_set()  # that of the retry ran
    await wait_for_abandoned_tasks()


@pytest.mark.asyncio
@pytest.mark.parametrize('source', FIRST_REQUEST_CANCEL_SOURCES)
async def test_coroutine_a_plain_key_scope_returns_after_its_request_is_cancelled_is_closed_without_warning(source):
    scope = BlockingScope('def-coroutine')
    cancel = FIRST_REQUEST_CANCEL_SOURCES[source]()
    app = build_sync_app(InMemoryBackend(), counting_endpoint([]), key_scope=scope.key_scope)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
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
            await wait_until(lambda: len(scope.coroutines) == 1)
            await wait_until(lambda: inspect.getcoroutinestate(scope.coroutines[0]) == inspect.CORO_CLOSED)
        scope.coroutines.clear()
        del task
        gc.collect()

    assert not scope.coroutine_ran.is_set()
    assert [str(warning.message) for warning in caught if 'never awaited' in str(warning.message)] == []


async def pending_task(started: asyncio.Event, finish: asyncio.Future) -> str:
    started.set()
    return await finish


class WatchedFuture(asyncio.Future):
    """
    A Future that sets `watched` once something waits for it with a callback, as asyncio.wait does: idemptx adds its own
    callbacks with asyncio.Future's method, which this override does not see.
    """

    def __init__(self, *, loop: asyncio.AbstractEventLoop) -> None:
        super().__init__(loop=loop)
        self.watched = asyncio.Event()

    def add_done_callback(self, fn, *, context=None) -> None:
        super().add_done_callback(fn, context=context)
        self.watched.set()


class WatchedTask(asyncio.Task):
    """A Task that sets `watched` once something waits for it with a callback (see WatchedFuture)."""

    def __init__(self, coro, *, loop: asyncio.AbstractEventLoop) -> None:
        super().__init__(coro, loop=loop)
        self.watched = asyncio.Event()

    def add_done_callback(self, fn, *, context=None) -> None:
        super().add_done_callback(fn, context=context)
        self.watched.set()


def shared_work(kind: str) -> tuple[asyncio.Future, asyncio.Future]:
    """Work that other code owns and settles through `inner`: a Future itself, or a Task that waits for one."""
    loop = asyncio.get_running_loop()
    inner: asyncio.Future = loop.create_future()
    if kind == 'future':
        future = WatchedFuture(loop=loop)
        return future, future
    return WatchedTask(pending_task(asyncio.Event(), inner), loop=loop), inner


def handed_to_the_loop(errors: list) -> list:
    """What asyncio handed to the loop's exception handler, as text: an exception never retrieved, say."""
    return [f'{context.get("message")}: {context.get("exception")!r}' for context in errors]


@pytest.mark.asyncio
@pytest.mark.parametrize('source', FIRST_REQUEST_CANCEL_SOURCES)
async def test_task_a_plain_key_scope_returns_after_its_request_is_cancelled_is_left_running(monkeypatch, source):
    # A Task that key_scope returns may be shared with other code, which owns it: idemptx never cancels it, and an
    # exception it raises later is retrieved, not left for asyncio to hand to the loop's exception handler.
    loop = asyncio.get_running_loop()
    started, finish = asyncio.Event(), loop.create_future()
    tasks: list[asyncio.Task] = []
    release = threading.Event()
    disposed = asyncio.Event()
    dispose = decorator_module._dispose

    def disposing(value: object) -> None:
        dispose(value)
        disposed.set()

    monkeypatch.setattr(decorator_module, '_dispose', disposing)

    def task_scope(request: Request):
        tasks.append(anyio.from_thread.run_sync(lambda: loop.create_task(pending_task(started, finish))))
        assert release.wait(STEP_TIMEOUT)
        return tasks[0]

    storage = HookedBackend(InMemoryBackend())
    cancel = FIRST_REQUEST_CANCEL_SOURCES[source]()
    app = build_sync_app(storage, counting_endpoint([]), key_scope=task_scope)
    errors: list[dict] = []
    loop.set_exception_handler(lambda loop, context: errors.append(context))
    try:
        async with client_for(cancel.install(app)) as client:
            request = asyncio.create_task(send_as(client, 'alice'))
            try:
                await asyncio.wait_for(started.wait(), STEP_TIMEOUT)
                cancel.cancel(request)
                await cancel.issued()
            finally:
                release.set()
            await ended(request)
            await cancel.ended_cancelled(request)
            await asyncio.wait_for(disposed.wait(), STEP_TIMEOUT)  # the Task returned too late is disposed of

            assert not tasks[0].done()  # left running: not cancelled
            finish.set_exception(LookupError('alice@example.com'))
            await asyncio.wait({tasks[0]}, timeout=STEP_TIMEOUT)  # waits without reading its exception
        assert sum(storage.counts.values()) == 0
        alive = weakref.ref(tasks[0])
        tasks.clear()
        del request
        gc.collect()
        assert alive() is None
    finally:
        loop.set_exception_handler(None)
    assert handed_to_the_loop(errors) == []


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['future', 'task'])
@pytest.mark.parametrize('source', FIRST_REQUEST_CANCEL_SOURCES)
async def test_shared_work_that_fails_after_its_request_stopped_waiting_is_not_handed_to_the_event_loop(
    caplog, source, kind
):
    """
    A request cancelled while it waits for a Future or a Task that key_scope returned stops waiting, and leaves it
    running: when it fails later, its exception is retrieved, so that asyncio does not hand it, user data included, to
    the loop's exception handler.
    """
    caplog.set_level(logging.DEBUG, logger='idemptx')
    loop = asyncio.get_running_loop()
    errors: list[dict] = []
    loop.set_exception_handler(lambda loop, context: errors.append(context))
    shared, settle = shared_work(kind)
    returned = [shared]

    def shared_scope(request: Request):
        return returned[0]

    storage = HookedBackend(InMemoryBackend())
    calls: list[str] = []
    cancel = FIRST_REQUEST_CANCEL_SOURCES[source]()
    app = build_sync_app(storage, counting_endpoint(calls), key_scope=shared_scope)
    try:
        async with client_for(cancel.install(app)) as client:
            request = asyncio.create_task(send_as(client, 'alice'))
            await asyncio.wait_for(shared.watched.wait(), STEP_TIMEOUT)  # the request waits for it now
            cancel.cancel(request)
            await cancel.issued()
            await ended(request)
            await cancel.ended_cancelled(request)
            assert not shared.done()  # left running: not cancelled

            settle.set_exception(LookupError('alice@example.com'))
            await asyncio.wait({shared}, timeout=STEP_TIMEOUT)  # waits without reading its exception
            assert shared.done()
        assert calls == []
        assert sum(storage.counts.values()) == 0
        alive = weakref.ref(shared)
        returned.clear()
        del shared, settle, request
        gc.collect()
        assert alive() is None
    finally:
        loop.set_exception_handler(None)
    assert handed_to_the_loop(errors) == []
    assert idemptx_records(caplog) == []
    assert 'alice@example.com' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['result', 'exception', 'http-exception', 'cancelled'])
@pytest.mark.parametrize('kind', ['future', 'task'])
async def test_shared_work_that_key_scope_returns_gives_its_outcome_to_the_request_waiting_for_it(
    caplog, kind, outcome
):
    """
    A request that waits for a Future or a Task that key_scope returned gets its result, or the HTTPException it raises
    as key_scope's own, or fails with a 500 when it raises anything else or other code cancels it, which is not the
    request's cancellation; an exception is retrieved either way.
    """
    loop = asyncio.get_running_loop()
    errors: list[dict] = []
    loop.set_exception_handler(lambda loop, context: errors.append(context))
    shared, settle = shared_work(kind)
    returned = [shared]

    def shared_scope(request: Request):
        return returned[0]

    storage = HookedBackend(InMemoryBackend())
    calls: list[str] = []
    app = build_sync_app(storage, counting_endpoint(calls), key_scope=shared_scope)
    try:
        async with client_for(app) as client:
            request = asyncio.create_task(send_as(client, 'alice'))
            await asyncio.wait_for(shared.watched.wait(), STEP_TIMEOUT)  # the request waits for it now
            if outcome == 'result':
                settle.set_result('user-v1:alice')
            elif outcome == 'exception':
                settle.set_exception(LookupError('alice@example.com'))
            elif outcome == 'http-exception':
                settle.set_exception(HTTPException(status_code=401, detail='Not authenticated'))
            else:
                shared.cancel()
            await asyncio.wait({request}, timeout=STEP_TIMEOUT)
            failure = request.exception()  # the request's own outcome: the app has no exception handler
            response = None if failure else request.result()
        alive = weakref.ref(shared)
        returned.clear()
        del shared, settle, request
        gc.collect()
        assert alive() is None
    finally:
        loop.set_exception_handler(None)
    assert handed_to_the_loop(errors) == []
    assert 'alice@example.com' not in caplog.text
    if outcome == 'result':
        assert status(response) == 'new'
        assert calls == ['alice']
        return
    if outcome == 'http-exception':  # the application's answer, as from key_scope itself: passed on, not logged
        assert failure is None
        assert response.status_code == 401
        assert response.json() == {'detail': 'Not authenticated'}
        assert calls == []
        assert sum(storage.counts.values()) == 0
        assert idemptx_records(caplog) == []
        return
    assert type(failure) is RuntimeError  # answered with a 500
    assert str(failure) == decorator_module._KEY_SCOPE_FAILED
    assert calls == []
    assert sum(storage.counts.values()) == 0
    raised = 'LookupError' if outcome == 'exception' else 'CancelledError'
    [record] = idemptx_records(caplog)
    assert f'.shared_scope failed for POST /pay: raised ({raised}).' in record.getMessage()


@pytest.mark.asyncio
async def test_future_of_another_event_loop_fails_the_request_without_being_waited_for(caplog):
    # It could only fail, or never end: it is refused at once, as a result of the wrong type, and left as it is.
    other = asyncio.new_event_loop()
    try:
        foreign = other.create_future()
        storage = HookedBackend(InMemoryBackend())
        calls: list[str] = []
        app = build_sync_app(storage, counting_endpoint(calls), key_scope=lambda request: foreign)
        async with client_for(app) as client:
            with pytest.raises(RuntimeError, match='key_scope did not return a valid scope'):  # answered with a 500
                await asyncio.wait_for(send_as(client, 'alice'), STEP_TIMEOUT)
        assert calls == []
        assert sum(storage.counts.values()) == 0
        assert not foreign.done()
        [record] = idemptx_records(caplog)
        assert '.<lambda> failed for POST /pay: wrong type (Future).' in record.getMessage()
    finally:
        other.close()


class UnwatchableFuture(asyncio.Future):
    """A Future whose add_done_callback, which asyncio.wait calls, raises: what the application overrides may fail."""

    def __init__(self, make_error: Callable[[], Exception], *, loop: asyncio.AbstractEventLoop) -> None:
        super().__init__(loop=loop)
        self.make_error = make_error

    def add_done_callback(self, fn, *, context=None) -> None:
        raise self.make_error()


@pytest.mark.asyncio
@pytest.mark.parametrize('done', [False, True], ids=['pending', 'done'])
@pytest.mark.parametrize(
    ('make_error', 'raised'),
    [
        pytest.param(lambda: LookupError('alice@example.com'), 'LookupError', id='lookup-error'),
        pytest.param(
            lambda: HTTPException(status_code=409, detail='alice@example.com'), 'HTTPException', id='http-exception'
        ),
    ],
)
async def test_future_that_cannot_be_waited_for_fails_the_request_with_the_fixed_error(
    caplog, make_error, raised, done
):
    """
    Waiting for the Future failed, whatever it raised, an HTTPException included, which is not the application
    answering the request: that exception is neither passed on to the client nor logged, and the request fails with the
    fixed error.
    """
    loop = asyncio.get_running_loop()
    errors: list[dict] = []
    loop.set_exception_handler(lambda loop, context: errors.append(context))
    shared = UnwatchableFuture(make_error, loop=loop)
    if done:
        shared.set_result('user-v1:alice')
    returned = [shared]
    storage = HookedBackend(InMemoryBackend())
    calls: list[str] = []
    app = build_sync_app(storage, counting_endpoint(calls), key_scope=lambda request: returned[0])
    try:
        async with client_for(app) as client:
            with pytest.raises(RuntimeError, match='key_scope did not return a valid scope'):  # answered with a 500
                await asyncio.wait_for(send_as(client, 'alice'), STEP_TIMEOUT)
            if not done:
                assert not shared.done()  # left running: not cancelled
                shared.set_exception(LookupError('alice@example.com'))
            await asyncio.sleep(0)  # its done callbacks run: idemptx's own retrieves its exception
        alive = weakref.ref(shared)
        returned.clear()
        del shared
        gc.collect()
        assert alive() is None
    finally:
        loop.set_exception_handler(None)
    assert handed_to_the_loop(errors) == []
    assert calls == []
    assert sum(storage.counts.values()) == 0
    [record] = idemptx_records(caplog)
    assert f'.<lambda> failed for POST /pay: raised ({raised}).' in record.getMessage()
    assert 'alice@example.com' not in caplog.text


class UninitializedFuture(asyncio.Future):
    """A Future whose __init__ never calls that of asyncio.Future: it has no event loop, and asking for it raises."""

    def __init__(self) -> None:
        pass


@pytest.mark.asyncio
async def test_future_without_an_event_loop_fails_the_request_without_being_waited_for(monkeypatch, caplog):
    # Which event loop it belongs to cannot be told: it is refused, as a Future of another event loop is.
    returned = UninitializedFuture()
    with pytest.raises(RuntimeError):
        asyncio.Future.get_loop(returned)
    assert decorator_module._of_another_loop(returned)
    waited: list[object] = []
    await_once = decorator_module._await_once

    async def watched_await_once(awaitable: object):
        waited.append(awaitable)
        return await await_once(awaitable)

    monkeypatch.setattr(decorator_module, '_await_once', watched_await_once)
    storage = HookedBackend(InMemoryBackend())
    calls: list[str] = []
    app = build_sync_app(storage, counting_endpoint(calls), key_scope=lambda request: returned)
    async with client_for(app) as client:
        with pytest.raises(RuntimeError, match='key_scope did not return a valid scope'):  # answered with a 500
            await asyncio.wait_for(send_as(client, 'alice'), STEP_TIMEOUT)
    assert waited == []
    assert calls == []
    assert sum(storage.counts.values()) == 0
    [record] = idemptx_records(caplog)
    assert '.<lambda> failed for POST /pay: wrong type (UninitializedFuture).' in record.getMessage()


class HidingItsDict(type):
    """A metaclass whose classes raise when their __dict__ is read: what they define cannot be told."""

    def __getattribute__(cls, name: str):
        if name == '__dict__':
            raise LookupError('alice@example.com')
        return super().__getattribute__(name)


class Untold(metaclass=HidingItsDict):
    """An awaitable that gives a valid scope, of a class whose __dict__ cannot be read."""

    def __init__(self) -> None:
        self.awaited = 0

    def __await__(self):
        self.awaited += 1
        yield from ()
        return 'user-v1:alice'


@pytest.mark.asyncio
async def test_result_of_a_class_that_hides_what_it_defines_fails_the_request_without_being_awaited(caplog):
    # Whether it can be awaited is told from its class, which does not tell: it is checked as a scope, and refused.
    returned = Untold()
    assert decorator_module._is_awaitable(returned) is False
    storage = HookedBackend(InMemoryBackend())
    calls: list[str] = []
    app = build_sync_app(storage, counting_endpoint(calls), key_scope=lambda request: returned)
    async with client_for(app) as client:
        with pytest.raises(RuntimeError, match='key_scope did not return a valid scope'):  # answered with a 500
            await asyncio.wait_for(send_as(client, 'alice'), STEP_TIMEOUT)
    assert returned.awaited == 0
    assert calls == []
    assert sum(storage.counts.values()) == 0
    [record] = idemptx_records(caplog)
    assert '.<lambda> failed for POST /pay: wrong type (Untold).' in record.getMessage()
    assert 'alice@example.com' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('first', ['returns', 'gives-up'])
async def test_what_a_plain_key_scope_returns_is_disposed_of_once_whichever_comes_first(monkeypatch, first):
    disposed: list[object] = []
    monkeypatch.setattr(decorator_module, '_dispose', disposed.append)
    handoff = decorator_module._KeyScopeHandoff(asyncio.get_running_loop())
    value = object()

    if first == 'returns':
        await asyncio.to_thread(handoff.deliver, value)  # the request has not given up yet: it is kept for it
        assert disposed == []
        handoff.abandon()  # the request gives up: it disposes of it
    else:
        handoff.abandon()
        await asyncio.to_thread(handoff.deliver, value)  # returned late: the thread has the loop dispose of it
        await wait_until(lambda: disposed != [])
    for _ in range(3):
        await asyncio.sleep(0)

    assert disposed == [value]
    assert handoff.take() is None


def test_coroutine_a_plain_key_scope_returns_once_its_event_loop_has_closed_is_closed_in_its_thread(monkeypatch):
    """
    Its request gave up on key_scope, and its event loop closed, before key_scope returned: the worker thread disposes
    of what it returned itself, once, as no event loop is left to do it on.
    """
    disposed: list[tuple[object, threading.Thread]] = []
    dispose = decorator_module._dispose

    def counted(value: object) -> None:
        disposed.append((value, threading.current_thread()))
        dispose(value)

    monkeypatch.setattr(decorator_module, '_dispose', counted)

    async def scope() -> str:
        return 'user-v1:alice'

    returned = scope()
    loop = asyncio.new_event_loop()  # not the test's: none runs here
    handoff = decorator_module._KeyScopeHandoff(loop)
    returns = threading.Event()
    failed: list[BaseException] = []

    def worker() -> None:  # what the worker thread does once key_scope returns
        try:
            if returns.wait(STEP_TIMEOUT):
                handoff.deliver(returned)
        except BaseException as exc:
            failed.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        handoff.abandon()  # the request gives up on key_scope
        loop.close()
    finally:
        returns.set()
    thread.join(STEP_TIMEOUT)
    assert not thread.is_alive()
    assert failed == []
    assert disposed == [(returned, thread)]
    assert inspect.getcoroutinestate(returned) == inspect.CORO_CLOSED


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
        assert limiter.waiting() == 0
    finally:
        scope.release.set()
    await wait_until(lambda: limiter.borrowed_tokens == 0)  # given back once key_scope returned


@pytest.mark.asyncio
@pytest.mark.parametrize('source', FIRST_REQUEST_CANCEL_SOURCES)
async def test_plain_key_scope_still_waiting_for_a_thread_never_starts_once_its_request_is_cancelled(
    monkeypatch, source
):
    monkeypatch.setattr(decorator_module, '_KEY_SCOPE_THREAD_LIMIT', 1)
    scope = BlockingScope('def')
    calls: list[str] = []
    cancel = FIRST_REQUEST_CANCEL_SOURCES[source]()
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
            await wait_until(lambda: limiter.waiting() == 1)  # its key_scope waits for that thread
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
    *(pytest.param('def', source, id=f'def-{source}') for source in FIRST_REQUEST_CANCEL_SOURCES),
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
    cancel = FIRST_REQUEST_CANCEL_SOURCES[source]()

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
