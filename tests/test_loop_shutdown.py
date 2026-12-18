"""
What a request does with its lock as its event loop shuts down. Once the main coroutine of asyncio.run has ended, it
cancels every task that is left, once, and waits for those: not only the task of each request, as a server that cancels
a request does, but also the tasks that the request made, that waits for its endpoint's thread and that keeps its lock
alive among them. The thread itself goes on: an endpoint that still runs there must keep its lock.

Each app runs in a thread of its own, on an event loop of its own (see tests/loop_shutdown_helpers.py). Run cases that
could prevent the loop from closing or the process from exiting in a child process (tests/loop_shutdown_child.py) with a
deadline enforced by its parent.
"""

import asyncio
import gc
import inspect
import itertools
import json
import logging
import select
import signal
import subprocess
import threading
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from idemptx import decorator as decorator_module

from tests.loop_shutdown_helpers import (
    BEAT,
    CHILD_TIMEOUT,
    KINDS,
    LOCK_TTL,
    Child,
    Gate,
    Journal,
    Process,
    Scene,
    Sent,
    Storage,
    children,
)
from tests.test_locking import (  # noqa: F401 (redis_server_url is a fixture of the tests)
    CANCEL_SOURCES,
    STEP_TIMEOUT,
    FakeClock,
    logged,
    redis_server_url,
    time_limits_run_out_on_demand,
)

IN_PROGRESS = (409, None, {'error': 'in_progress'})
# A backend whose calls run in worker threads, and one whose calls run on the event loop.
SYNC_AND_ASYNC = ['memory', 'fakeredis-async']
ASYNC_KINDS = ['fakeredis-async', 'real-redis-async']


@pytest.fixture
def scene(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Iterator[Scene]:
    made = Scene(monkeypatch, request)
    yield made
    made.close()


@pytest.fixture
def child(scene: Scene, tmp_path: Path) -> Iterator[Callable[..., Child]]:
    with children(tmp_path) as start:
        yield start


class Cancellation:
    """
    How a request is cancelled while it runs (`how`):

    - 'request', 'scope' and 'middleware' cancel the request alone: its server does, or an anyio cancel scope, that of
      a timeout middleware or that in which Starlette's BaseHTTPMiddleware runs the app;
    - 'everything' is asyncio.run, which cancels every task that is left as its main coroutine has ended;
    - 'everything-twice' is asyncio.run, then somebody else who cancels every task once more;
    - 'X-then-everything' is X, then asyncio.run.

    'not-cancelled' does nothing.
    """

    def __init__(self, how: str) -> None:
        self.first, _, self.then = how.partition('-then-')
        sources = {'scope': 'cancel-scope', 'middleware': 'base-http-middleware'}
        self.source = CANCEL_SOURCES[sources[self.first]]() if self.first in sources else None

    def happens_to(self, process: Process, sent: Sent) -> None:
        if self.first == 'request':
            process.call(partial(sent.task.cancel, 'cancelled by the server'))
        elif self.source is not None:
            process.call(partial(self.source.cancel, sent.task))
        if self.first.startswith('everything') or self.then:
            process.shut_down()
        if self.first == 'everything-twice':
            process.call(process.cancel_everything)

    def ended(self, sent: Sent) -> None:
        """Checks that the request ended as what cancelled it first says, whatever else it did."""
        assert sent.ended.wait(STEP_TIMEOUT)
        if self.first == 'scope' and sent.error is None:  # the scope caught its cancellation, the only one it knows of
            assert sent.answer is not None and sent.answer[0] == 504
        elif self.first == 'middleware':
            assert isinstance(sent.error, TimeoutError if not self.then else (TimeoutError, asyncio.CancelledError))
        else:
            assert isinstance(sent.error, asyncio.CancelledError)
            assert self.first != 'request' or sent.error.args == ('cancelled by the server',)


ONE_REQUEST = ['request', 'scope', 'middleware']
EVERYTHING = ['everything', 'everything-twice', *(f'{how}-then-everything' for how in ONE_REQUEST)]


def running(
    scene: Scene, storage: Storage, endpoint: Callable[..., Any], how: str, **options: Any
) -> tuple[Process, Sent, Cancellation]:
    """A request whose plain `def` endpoint runs, held, in its thread, and what is going to cancel it."""
    process = scene.process(storage, endpoint, **options)
    cancellation = Cancellation(how)
    if cancellation.source is not None:
        process.app = cancellation.source.install(process.app)
    sent = process.send()
    scene.journal.wait('held', 'endpoint')
    return process, sent, cancellation


def observe_waits(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Notes in the journal each asyncio.wait as it starts: ('waits', who, {for what}, time limit). That a request has not
    ended yet, after however many turns of its event loop, does not prove that it waits: it may be about to give up. The
    clock of its time limits stands still until the test moves it, so what is left of one is known, and never runs out.
    """
    monkeypatch.setattr(decorator_module, 'time', SimpleNamespace(monotonic=FakeClock()))
    wait = asyncio.wait

    async def observed(tasks: Any, **options: Any) -> Any:
        scene.journal.add('waits', asyncio.current_task(), set(tasks), options.get('timeout'))
        return await wait(tasks, **options)

    monkeypatch.setattr(asyncio, 'wait', observed)


def waiter_of(scene: Scene, what: Any, count: int = 1) -> tuple[Any, float | None]:
    """Who waits for `what`, a task or a future, and with which time limit, once such a wait started `count` times."""
    event = scene.journal.wait('waits', such_that=lambda who, whom, limit: whom == {what}, count=count)
    return event[1], event[3]


def cancel_as_it_waits(scene: Scene, process: Process, sent: Sent, message: str) -> float | None:
    """
    Cancels the request alone while it waits for its lock cleanup, and returns once it has heard of that and waits for
    the same cleanup again: the time limit of that wait.
    """
    _, _, cleanup, _ = scene.journal.all('waits', sent.task)[-1]
    waits = len(scene.journal.all('waits', sent.task, cleanup))
    process.call(partial(sent.task.cancel, message))
    return scene.journal.wait('waits', sent.task, cleanup, count=waits + 1)[3]


# ------------------------------------------------------------------------------------------- the endpoint's thread


@pytest.mark.parametrize('how', EVERYTHING)
@pytest.mark.parametrize('kind', KINDS)
def test_def_endpoint_keeps_its_lock_until_it_returns_and_its_response_is_stored(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, kind: str, how: str
) -> None:
    observe_waits(scene, monkeypatch)
    storage, endpoint = scene.storage(kind), scene.endpoint()
    process, sent, cancellation = running(scene, storage, endpoint.plain(), how)
    cancellation.happens_to(process, sent)
    began = scene.clock()
    for _ in range(4):
        process.beat()
    assert scene.clock() - began > LOCK_TTL  # by the clock of the lease, only the refreshes kept it
    assert scene.ask(storage, endpoint.plain()) == IN_PROGRESS
    # The request waits for the call of its endpoint, and that for its thread, whose future nobody cancels: neither has
    # a time limit.
    _, call, [thread], limit = scene.journal.wait(
        'waits', such_that=lambda who, whom, limit: not any(isinstance(one, asyncio.Task) for one in whom)
    )
    assert limit is None and not thread.done()
    assert waiter_of(scene, call, count=2)[1] is None  # once cancelled
    assert not sent.ended.is_set() and scene.journal.all('loop closed') == []
    endpoint.gate.open()
    process.ends()
    cancellation.ended(sent)
    assert scene.ask(storage, endpoint.plain()) == (200, 'hit', {'run': 1})
    assert endpoint.runs == 1 and storage.lock() is None
    assert {event[2] for event in scene.journal.all('refresh_lock', 'returned')} == {True}
    stored = scene.journal.position('commit_result', 'called')
    assert scene.journal.position('endpoint returns') < stored < scene.journal.position('every task has ended')


def worker_is_done(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Is set once the worker thread of an endpoint has done all that idemptx has it do, before anyio hears of it."""
    done = threading.Event()
    run_in_threadpool = decorator_module.run_in_threadpool

    async def run(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        def call() -> Any:
            try:
                return func(*args, **kwargs)
            finally:
                done.set()

        return await run_in_threadpool(call)

    monkeypatch.setattr(decorator_module, 'run_in_threadpool', run)
    return done


@pytest.mark.parametrize('kind', KINDS)
def test_def_endpoint_that_has_returned_as_every_task_is_cancelled_has_its_response_stored(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    # The endpoint has returned, but the event loop has not heard of it: the wait for its thread is cancelled first.
    done = worker_is_done(monkeypatch)
    storage, endpoint = scene.storage(kind), scene.endpoint()
    process, sent, cancellation = running(scene, storage, endpoint.plain(), 'everything')

    def return_then_cancel() -> None:  # in one step of the event loop, which hears of nothing meanwhile
        endpoint.gate.open()
        assert done.wait(STEP_TIMEOUT)
        process.cancel_everything()

    process.call(return_then_cancel)
    cancellation.ended(sent)
    assert endpoint.runs == 1 and storage.lock() is None
    assert scene.ask(storage, endpoint.plain()) == (200, 'hit', {'run': 1})


@pytest.mark.parametrize('kind', KINDS)
def test_request_cancelled_again_as_it_is_handed_the_result_of_its_def_endpoint_stores_the_response(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    # Every task is cancelled while the endpoint runs, and once more as the wait for its thread is over, before the
    # request, which waited for that, goes on.
    waits: list[Any] = []
    call_endpoint = decorator_module._call_endpoint

    async def call(*args: Any) -> Any:
        waits.append(asyncio.current_task())
        return await call_endpoint(*args)

    monkeypatch.setattr(decorator_module, '_call_endpoint', call)
    storage, endpoint = scene.storage(kind), scene.endpoint()
    process, sent, cancellation = running(scene, storage, endpoint.plain(), 'everything')
    process.call(process.cancel_everything)

    def cancel_again_as_it_ends() -> None:
        # The request has seen the first cancellation (see Process.call) and waits for the result: it goes on only in
        # a later step than the callbacks of that task, whichever order those have.
        waits[0].add_done_callback(lambda task: process.cancel_everything())

    process.call(cancel_again_as_it_ends)
    endpoint.gate.open()
    cancellation.ended(sent)
    assert endpoint.runs == 1 and storage.lock() is None
    assert scene.ask(storage, endpoint.plain()) == (200, 'hit', {'run': 1})


@pytest.mark.parametrize('kind', KINDS)
def test_def_endpoint_that_waits_for_a_thread_as_its_loop_shuts_down_never_runs(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    storage, endpoint = scene.storage(kind), scene.endpoint()
    process = scene.process(storage, endpoint.plain())
    run_in_threadpool = decorator_module.run_in_threadpool

    async def run(*args: Any, **kwargs: Any) -> Any:
        decorator_module.anyio.to_thread.current_default_thread_limiter().total_tokens = 1
        scene.journal.add('asks for a thread')
        return await run_in_threadpool(*args, **kwargs)

    monkeypatch.setattr(decorator_module, 'run_in_threadpool', run)
    other = process.send('another key')
    scene.journal.wait('held', 'endpoint')  # it has the only thread
    sent = process.send()
    scene.journal.wait('asks for a thread', count=2)
    process.shut_down()
    Cancellation('everything').ended(sent)
    endpoint.gate.open()
    process.ends()
    Cancellation('everything').ended(other)
    assert endpoint.runs == 1 and storage.lock() is None
    assert scene.ask(storage, endpoint.plain()) == (200, 'new', {'run': 2})


@pytest.mark.parametrize('how', ['everything', 'request'])
@pytest.mark.parametrize('kind', SYNC_AND_ASYNC)
def test_def_endpoint_whose_thread_has_not_started_it_as_its_request_is_cancelled_never_runs(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, kind: str, how: str
) -> None:
    # The endpoint has its thread, which is about to start it. The request is gone by the time that it would.
    run_in_threadpool = decorator_module.run_in_threadpool
    storage, endpoint = scene.storage(kind), scene.endpoint()
    process = scene.process(storage, endpoint.plain())
    about_to_start = process.gates['thread', 0, ''] = Gate(scene.journal, 'thread')

    async def run(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        def call() -> Any:
            about_to_start.hold()
            try:
                return func(*args, **kwargs)
            finally:
                scene.journal.add('thread ends')

        return await run_in_threadpool(call)

    monkeypatch.setattr(decorator_module, 'run_in_threadpool', run)
    sent = process.send()
    scene.journal.wait('held', 'thread')
    cancellation = Cancellation(how)
    cancellation.happens_to(process, sent)
    cancellation.ended(sent)
    assert storage.lock() is None
    endpoint.gate.open()
    about_to_start.open()
    scene.journal.wait('thread ends')
    if how == 'request':
        process.shut_down()
    process.ends()
    assert endpoint.runs == 0


# ------------------------------------------------------------------------------- what the endpoint returns or raises


async def raising(error: BaseException) -> None:
    raise error


def raises(error: BaseException) -> Callable[[int], Any]:
    def outcome(run: int) -> Any:
        raise error

    return outcome


@pytest.mark.parametrize('how', ['not-cancelled', *ONE_REQUEST])
@pytest.mark.parametrize('by', ['endpoint', 'awaitable'])
@pytest.mark.parametrize('kind', [KeyboardInterrupt, SystemExit])
def test_interrupt_of_a_def_endpoint_ends_the_event_loop(
    scene: Scene, kind: type[BaseException], by: str, how: str
) -> None:
    # The endpoint raises it, or what it returned does as it is awaited. The interrupt escapes asyncio.run even when it
    # also becomes the cause of the request's cancellation.
    error = kind('stop')
    storage = scene.storage('memory')
    endpoint = scene.endpoint(raises(error) if by == 'endpoint' else lambda run: raising(error))
    process, sent, cancellation = running(scene, storage, endpoint.plain(), how)
    cancellation.happens_to(process, sent)
    endpoint.gate.open()
    process.closes()
    assert process.error is error and endpoint.runs == 1


@pytest.mark.parametrize(
    ('kind', 'how'),
    [
        *itertools.product(
            [ValueError, partial(HTTPException, 402), StopIteration],
            ['not-cancelled', 'request', 'everything', 'request-then-everything'],
        ),
        # With the others, it ends the event loop: see test_interrupt_of_a_def_endpoint_ends_the_event_loop.
        *itertools.product([KeyboardInterrupt, SystemExit], ['everything', 'request-then-everything']),
    ],
)
def test_exception_of_a_def_endpoint_is_the_cause_of_the_cancellation(
    scene: Scene, kind: Callable[[str], BaseException], how: str
) -> None:
    # No coroutine can raise StopIteration: anyio makes it the cause of a RuntimeError. The loop reports no exception
    # that nobody handled.
    error = kind('no')
    storage, endpoint = scene.storage('memory'), scene.endpoint(raises(error))
    process, sent, cancellation = running(scene, storage, endpoint.plain(), how)
    cancellation.happens_to(process, sent)
    endpoint.gate.open()
    assert sent.ended.wait(STEP_TIMEOUT)
    if how in ('not-cancelled', 'request'):
        process.shut_down()
    process.ends()
    if how == 'not-cancelled':
        if isinstance(error, HTTPException):
            assert sent.answer is not None and sent.answer[0] == 402
            return
        raised = sent.error
    else:
        cancellation.ended(sent)
        assert sent.error is not None
        raised = sent.error.__cause__
    if isinstance(error, StopIteration):
        assert type(raised) is RuntimeError and raised.args == ('coroutine raised StopIteration',)
        raised = raised.__cause__
    assert raised is error
    assert endpoint.runs == 1 and storage.lock() is None


@pytest.mark.parametrize('how', ['request', 'everything', 'request-then-everything'])
def test_cancelled_error_that_a_def_endpoint_raises_does_not_replace_the_cancellation(scene: Scene, how: str) -> None:
    storage, endpoint = scene.storage('memory'), scene.endpoint(raises(asyncio.CancelledError('of the endpoint')))
    process, sent, cancellation = running(scene, storage, endpoint.plain(), how)
    cancellation.happens_to(process, sent)
    endpoint.gate.open()
    cancellation.ended(sent)
    assert sent.error is not None and sent.error.args != ('of the endpoint',)
    assert isinstance(sent.error.__cause__, asyncio.CancelledError) and storage.lock() is None


# ------------------------------------------------------------------------------- an awaitable that the endpoint returns


class Returned:
    """
    What a plain `def` endpoint returns in its first run, an awaitable of some kind (`value`). One that does some work
    waits at `gate` first, which is let go at the end of the test at the latest, as any gate of a Process.
    """

    def __init__(self, scene: Scene, process: Process, kind: str) -> None:
        self.journal = scene.journal
        self.gate = process.gates['work', 0, ''] = Gate(scene.journal, 'work')
        self.value: Any = None
        if kind == 'coroutine':
            self.value = self.work()
        elif kind == 'future':
            self.value = process.call(process.loop.create_future)
        elif kind == 'task':  # one of the application, made after asyncio.run listed those that it cancels
            self.value = process.call(lambda: process.loop.create_task(self.work()))
            self.journal.wait('held', 'work')
        else:
            self.value = scene.idle_loop().create_future()

    async def work(self) -> dict[str, str]:
        await self.gate.hold_task()
        self.journal.add('work ends')
        return {'by': 'awaitable'}


@pytest.mark.parametrize('what', ['coroutine', 'future', 'task', 'future-of-another-loop'])
@pytest.mark.parametrize('kind', SYNC_AND_ASYNC)
def test_awaitable_that_a_def_endpoint_returns_once_every_task_is_cancelled_is_not_awaited(
    scene: Scene, kind: str, what: str
) -> None:
    # Nothing could stop that work any more. A coroutine is closed; what runs apart from the request, or may be shared,
    # is left to the application, neither awaited nor cancelled. The lock is released, as for any interrupted endpoint,
    # and a retry runs the endpoint again, with whatever it did before it returned.
    returned: list[Returned] = []
    storage = scene.storage(kind)
    endpoint = scene.endpoint(lambda run: returned[0].value if run == 1 else {'run': run})
    process, sent, cancellation = running(scene, storage, endpoint.plain(), 'everything')
    lingering = process.linger()
    cancellation.happens_to(process, sent)
    returned.append(Returned(scene, process, what))
    endpoint.gate.open()
    cancellation.ended(sent)
    [value] = [one.value for one in returned]
    assert storage.lock() is None and scene.journal.all('commit_result') == []
    if what == 'coroutine':
        assert inspect.getcoroutinestate(value) == inspect.CORO_CLOSED and scene.journal.all('held', 'work') == []
    else:
        assert process.call(lambda: (value.done(), value.cancelled())) == (False, False)
        if what == 'task':
            returned[0].gate.open()
            scene.journal.wait('work ends')
    assert scene.ask(storage, endpoint.plain()) == (200, 'new', {'run': 2})
    lingering.open()
    process.ends()


@pytest.mark.parametrize('how', ['not-cancelled', 'request', 'everything'])
@pytest.mark.parametrize('kind', SYNC_AND_ASYNC)
def test_awaitable_that_a_def_endpoint_returned_before_is_awaited_until_its_task_is_cancelled(
    scene: Scene, kind: str, how: str
) -> None:
    # A request that is cancelled alone waits for the awaitable to the end, as before; asyncio.run, which cancels the
    # task that awaits it, interrupts it, as it does an async endpoint.
    returned: list[Returned] = []
    storage = scene.storage(kind)
    endpoint = scene.endpoint(lambda run: returned[0].value if run == 1 else {'run': run})
    process, sent, cancellation = running(scene, storage, endpoint.plain(), how)
    returned.append(Returned(scene, process, 'coroutine'))
    endpoint.gate.open()
    scene.journal.wait('held', 'work')
    cancellation.happens_to(process, sent)
    if how != 'everything':
        returned[0].gate.open()
        assert sent.ended.wait(STEP_TIMEOUT)
        process.shut_down()
    process.ends()
    if how == 'not-cancelled':
        assert sent.answer == (200, 'new', {'by': 'awaitable'})
    else:
        cancellation.ended(sent)
    assert storage.lock() is None
    again = (200, 'new', {'run': 2}) if how == 'everything' else (200, 'hit', {'by': 'awaitable'})
    assert scene.ask(storage, endpoint.plain()) == again
    assert scene.journal.all('cancelled', 'work') == ([('cancelled', 'work')] if how == 'everything' else [])


@pytest.mark.filterwarnings('error')
def test_coroutine_that_a_def_endpoint_returns_once_its_event_loop_has_closed_is_closed() -> None:
    # An application that closes its event loop by force: nothing is left to take what the endpoint returns.
    started, go = threading.Event(), threading.Event()
    made: list[Any] = []

    def endpoint() -> Any:
        started.set()
        assert go.wait(STEP_TIMEOUT)
        made.append(raising(AssertionError('it ran')))
        return made[0]

    loop = asyncio.new_event_loop()

    async def new_run() -> Any:
        return decorator_module._ThreadRun(endpoint, lambda: True)

    run = loop.run_until_complete(new_run())
    loop.close()
    thread = threading.Thread(target=run._run, daemon=True)
    try:
        thread.start()
        assert started.wait(STEP_TIMEOUT)
    finally:
        go.set()
        thread.join(STEP_TIMEOUT)
    assert not thread.is_alive() and run.result is None
    assert inspect.getcoroutinestate(made[0]) == inspect.CORO_CLOSED


# ----------------------------------------------------------------------------------------------------- the heartbeat


@pytest.mark.parametrize('when', ['before-its-first-step', 'while-it-waits'])
@pytest.mark.parametrize('kind', KINDS)
def test_heartbeat_that_is_cancelled_is_replaced_by_one_that_goes_on_where_it_stopped(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, kind: str, when: str
) -> None:
    storage, endpoint = scene.storage(kind), scene.endpoint()
    times = 3
    if when == 'before-its-first-step':

        class Heartbeat(decorator_module._Heartbeat):
            started = 0

            def _start(self) -> None:
                super()._start()
                self.started += 1
                if self.started <= times:
                    self.task.cancel()

        monkeypatch.setattr(decorator_module, '_Heartbeat', Heartbeat)
    due = scene.clock() + BEAT
    process, sent, _ = running(scene, storage, endpoint.plain(), 'not-cancelled')
    if when == 'while-it-waits':
        for number in range(times):
            scene.journal.wait('beat due at', count=number + 1)
            scene.clock.advance(1)  # what is due does not depend on when the heartbeat was replaced
            process.cancel_heartbeat()
        scene.journal.wait('beat due at', count=times + 1)
    process.beat()
    assert {event[1] for event in scene.journal.all('beat due at') if event[1] <= scene.clock()} == {due}
    assert scene.journal.all('refresh_lock', 'returned')[-1] == ('refresh_lock', 'returned', True)
    process.beat()
    assert scene.clock() == due + BEAT
    endpoint.gate.open()
    assert sent.ended.wait(STEP_TIMEOUT) and sent.answer == (200, 'new', {'run': 1})
    process.shut_down()
    process.ends()


@pytest.mark.parametrize('reply', ['before', 'after'], ids=['not-sent-yet', 'reply-on-its-way'])
@pytest.mark.parametrize('kind', KINDS)
def test_heartbeat_that_is_cancelled_while_it_refreshes_tries_again_a_beat_after_it_sent_that(
    scene: Scene, caplog: pytest.LogCaptureFixture, kind: str, reply: str
) -> None:
    storage, endpoint = scene.storage(kind), scene.endpoint()
    process = scene.process(storage, endpoint.plain())
    began = scene.clock()
    # The first refresh of a request confirms its lock, before its endpoint starts: the second is the heartbeat's.
    gate = process.hold('refresh_lock', 2, reply)
    sent = process.send()
    scene.journal.wait('held', 'endpoint')
    scene.journal.wait('beat due at')
    scene.clock.advance(BEAT)
    scene.journal.wait('held', 'refresh_lock 2')
    scene.clock.advance(5)
    with caplog.at_level(logging.WARNING, logger='idemptx'):
        process.cancel_heartbeat()
        assert scene.journal.wait('beat due at', count=2) == ('beat due at', began + 2 * BEAT)
    assert (
        len([record for record in caplog.records if 'was cancelled, so the lock may or may not' in record.message]) == 1
    )
    assert scene.ask(storage, endpoint.plain()) == IN_PROGRESS
    gate.open()
    scene.clock.advance(BEAT - 5)
    scene.journal.wait('refresh_lock', 'called', count=3)
    endpoint.gate.open()
    assert sent.ended.wait(STEP_TIMEOUT) and sent.answer == (200, 'new', {'run': 1})
    process.shut_down()
    process.ends()


@pytest.mark.parametrize('kind', SYNC_AND_ASYNC)
def test_refresh_that_raises_cancelled_error_itself_is_logged_and_tried_again(
    scene: Scene, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    # The backend raises it, although nobody cancelled anything: it used to end the heartbeat, without a word.
    storage, endpoint = scene.storage(kind), scene.endpoint()
    process = scene.process(storage, endpoint.plain())
    process.fail('refresh_lock', 2, asyncio.CancelledError('of the backend'))
    began = scene.clock()
    sent = process.send()
    scene.journal.wait('held', 'endpoint')
    scene.journal.wait('beat due at')
    with caplog.at_level(logging.WARNING, logger='idemptx'):
        scene.clock.advance(BEAT)
        assert scene.journal.wait('beat due at', count=2) == ('beat due at', began + 2 * BEAT)
    assert logged(caplog, 'was cancelled, so the lock may or may not have been refreshed')
    returned = len(scene.journal.all('refresh_lock', 'returned'))
    scene.clock.advance(BEAT)
    assert scene.journal.wait('refresh_lock', 'returned', count=returned + 1)[2] is True
    endpoint.gate.open()
    assert sent.ended.wait(STEP_TIMEOUT) and sent.answer == (200, 'new', {'run': 1})
    process.shut_down()
    process.ends()


@pytest.mark.parametrize('first', ['replaced', 'settled', 'lost'])
def test_heartbeat_is_not_replaced_once_its_request_has_settled_the_lock_or_lost_it(
    child: Callable[..., Child], first: str
) -> None:
    # A cancelled heartbeat is replaced from its done callback, which may come before the request settles its lock, and
    # then the one that took over is stopped, or after that, and then none takes over. (In a process of its own: one
    # that went on would keep asyncio.run from returning.)
    process = child(heartbeat=first)
    process.exits()
    heartbeats = 2 if first == 'replaced' else 1
    assert process.events == [
        {'event': 'settled', 'settled': True, 'heartbeats': heartbeats},
        {'event': 'released', 'locks': 0, 'tasks': 0},
        {'event': 'closed', 'heartbeats': [True] * heartbeats},
        {'event': 'atexit'},
    ]


@pytest.mark.parametrize('kind', KINDS)
def test_heartbeat_that_took_over_has_ended_as_its_loop_closes_if_its_backend_answers_in_time(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    # asyncio.run does not wait for the heartbeat that took over. Its request does, as it settles the lock: a refresh of
    # an async backend that goes on although it is cancelled, but ends within the time limit of that, leaves nothing
    # behind. (One that takes longer may stay pending on the closed loop.)
    observe_waits(scene, monkeypatch)
    storage, endpoint = scene.storage(kind), scene.endpoint()
    process = scene.process(storage, endpoint.plain())
    refresh = process.hold('refresh_lock', 2, ignores_cancellation=True)
    sent = process.send()
    scene.journal.wait('held', 'endpoint')
    process.shut_down()
    scene.journal.wait('beat due at', count=2)
    [heartbeat] = process.tasks('idemptx-heartbeat:')
    scene.clock.advance(BEAT)
    scene.journal.wait('held', 'refresh_lock 2')
    endpoint.gate.open()
    if kind.endswith('-async'):
        scene.journal.wait('cancelled', 'refresh_lock 2')  # the request stopped the heartbeat, which goes on
    # The cleanup of the lock waits for that heartbeat, with no time limit of its own, and the request for the cleanup.
    cleanup, limit = waiter_of(scene, heartbeat)
    assert limit is None
    assert waiter_of(scene, cleanup) == (sent.task, decorator_module._CLEANUP_TIMEOUT)
    refresh.open()
    process.ends()  # which checks that no task, and no reference to one, is left
    Cancellation('everything').ended(sent)
    assert heartbeat.done() and storage.lock() is None
    assert scene.ask(storage, endpoint.plain()) == (200, 'hit', {'run': 1})


@pytest.mark.parametrize('kind', KINDS)
def test_lost_lock_is_neither_refreshed_nor_acquired_again_as_the_loop_shuts_down(scene: Scene, kind: str) -> None:
    storage, endpoint = scene.storage(kind), scene.endpoint()
    process, sent, cancellation = running(scene, storage, endpoint.plain(), 'everything')
    storage.lose_lock()
    process.beat()
    assert scene.journal.all('refresh heard')[-1] == ('refresh heard', False)
    refreshes = len(scene.journal.all('refresh_lock', 'called'))
    cancellation.happens_to(process, sent)
    assert process.tasks('idemptx-heartbeat:') == []
    endpoint.gate.open()
    process.ends()
    cancellation.ended(sent)
    assert len(scene.journal.all('refresh_lock', 'called')) == refreshes
    assert len(scene.journal.all('acquire_lock', 'called')) == 1
    # Nobody else took the key: the response is stored, as that of any endpoint that outlived its lock.
    assert scene.ask(storage, endpoint.plain()) == (200, 'hit', {'run': 1})


@pytest.mark.parametrize('kind', KINDS)
def test_heartbeat_takes_over_from_one_that_has_not_heard_yet_that_the_lock_is_lost(scene: Scene, kind: str) -> None:
    # The backend found the lock gone, but its reply is still on its way as every task is cancelled: for all that the
    # request knows, the lock is its own. The next refresh, a beat after that one was sent, has the same token, so it
    # takes nothing from the request that holds the lock by then, and it is the last.
    storage, endpoint = scene.storage(kind), scene.endpoint()
    process = scene.process(storage, endpoint.plain())
    began = scene.clock()
    reply = process.hold('refresh_lock', 2, 'after')
    sent = process.send()
    scene.journal.wait('held', 'endpoint')
    scene.journal.wait('beat due at')
    storage.lose_lock()
    scene.clock.advance(BEAT)
    scene.journal.wait('refresh_lock', 'returned', False)  # which the gate holds back from here on
    process.shut_down()
    assert scene.journal.wait('beat due at', count=2) == ('beat due at', began + 2 * BEAT)
    assert scene.journal.all('refresh heard') == [('refresh heard', True)]  # that before the endpoint started

    others = Journal()
    other_endpoint = scene.endpoint(lambda run: {'by': 'the other'}, journal=others)
    other = scene.process(storage, other_endpoint.plain(), journal=others)
    others_request = other.send()
    others.wait('held', 'endpoint')
    held = storage.lock()
    [heartbeat] = process.tasks('idemptx-heartbeat:')
    # Called after the callback that would replace it, which was added before.
    process.call(lambda: heartbeat.add_done_callback(lambda _: scene.journal.add('heartbeat ended')))
    scene.clock.advance(BEAT)
    scene.journal.wait('refresh heard', False)
    scene.journal.wait('heartbeat ended')
    assert process.tasks('idemptx-heartbeat:') == []
    after = storage.lock()
    assert held is not None and after is not None and after[0] == held[0]
    reply.open()
    endpoint.gate.open()
    process.ends()
    Cancellation('everything').ended(sent)
    assert len(scene.journal.all('refresh_lock', 'called')) == 3
    assert len(scene.journal.all('acquire_lock', 'called')) == 1
    other_endpoint.gate.open()
    assert others_request.ended.wait(STEP_TIMEOUT) and others_request.answer == (200, 'new', {'by': 'the other'})
    other.shut_down()
    other.ends()


# ------------------------------------------------------------------------------------------- another holder of the key


@pytest.mark.parametrize('late', ['refresh', 'commit', 'hold', 'release', 'commit-once-the-other-has-stored'])
@pytest.mark.parametrize('kind', KINDS)
def test_operations_that_come_late_leave_the_lock_and_the_response_of_another_request_alone(
    scene: Scene, kind: str, late: str
) -> None:
    storage, endpoint = scene.storage(kind), scene.endpoint(lambda run: {'by': 'the first'})
    policy: Any = 'release_lock' if late == 'release' else 'hold_lock'
    process = scene.process(storage, endpoint.plain(), on_cache_error=policy)
    refresh = None
    if late == 'refresh':
        refresh = process.hold('refresh_lock', 2, ignores_cancellation=True)
    elif late in ('hold', 'release'):
        process.fail('commit_result', 1, ConnectionError('no Redis'))
    sent = process.send()
    scene.journal.wait('held', 'endpoint')
    if refresh is not None:
        scene.journal.wait('beat due at')
        scene.clock.advance(BEAT)
        scene.journal.wait('held', 'refresh_lock 2')
    process.shut_down()
    storage.lose_lock()

    others = Journal()
    other_endpoint = scene.endpoint(lambda run: {'by': 'the other'}, journal=others)
    other = scene.process(storage, other_endpoint.plain(), journal=others)
    others_request = other.send()
    others.wait('held', 'endpoint')
    if late == 'commit-once-the-other-has-stored':
        other_endpoint.gate.open()
        assert others_request.ended.wait(STEP_TIMEOUT)
    before = storage.lock()
    if refresh is not None:
        refresh.open()
        assert scene.journal.wait('refresh_lock', 'returned', count=2)[2] is False
    endpoint.gate.open()
    process.ends()
    after = storage.lock()
    if late == 'commit-once-the-other-has-stored':
        assert before is None and after is None
    else:
        assert before is not None and after is not None
        assert after[0] == before[0] and after[1] <= before[1]
    if late == 'hold':
        assert scene.journal.all('refresh_lock', 'returned')[-1] == ('refresh_lock', 'returned', False)
    elif late == 'release':
        assert scene.journal.all('release_lock', 'returned') == [('release_lock', 'returned', False)]
    else:
        assert scene.journal.all('commit_result', 'returned') == [('commit_result', 'returned', False)]
    Cancellation('everything').ended(sent)
    other_endpoint.gate.open()
    assert others_request.ended.wait(STEP_TIMEOUT) and others_request.answer == (200, 'new', {'by': 'the other'})
    other.shut_down()
    other.ends()
    assert scene.ask(storage, endpoint.plain()) == (200, 'hit', {'by': 'the other'})
    assert (endpoint.runs, other_endpoint.runs) == (1, 1)


# ------------------------------------------------------------------------------------------------- storing the response


@pytest.mark.parametrize('policy', ['hold_lock', 'release_lock'])
@pytest.mark.parametrize('when', ['before-its-first-step', 'before-it-is-sent', 'reply-on-its-way'])
@pytest.mark.parametrize('kind', KINDS)
def test_store_that_is_cancelled_is_not_started_again_and_the_lock_is_treated_as_on_cache_error_says(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, kind: str, when: str, policy: Any
) -> None:
    # The request was cancelled while its endpoint ran, so its response is stored in a task of its own, and then every
    # task is cancelled, that one too. A call of a sync backend that has started goes on in its thread, and stores it.
    storage, endpoint = scene.storage(kind), scene.endpoint()
    if when == 'before-its-first-step':

        class Detached(decorator_module._Detached):
            def __init__(self, work: Any, *args: Any, **kwargs: Any) -> None:
                super().__init__(work, *args, **kwargs)
                if work.__name__ == '_store_response':
                    self.task.cancel()

        monkeypatch.setattr(decorator_module, '_Detached', Detached)
    process, sent, cancellation = running(scene, storage, endpoint.plain(), 'request', on_cache_error=policy)
    gate = None
    if when != 'before-its-first-step':
        gate = process.hold('commit_result', 1, 'before' if when == 'before-it-is-sent' else 'after')
    cancellation.happens_to(process, sent)
    endpoint.gate.open()
    if gate is not None:
        scene.journal.wait('held', 'commit_result 1')
        process.shut_down()
    cancellation.ended(sent)
    sent_late = gate is not None and when == 'before-it-is-sent' and not kind.endswith('-async')
    if when == 'reply-on-its-way':
        assert storage.lock() is None
    else:
        assert (storage.lock() is not None) == (policy == 'hold_lock')
    if gate is None:
        process.shut_down()
    else:
        gate.open()
        if sent_late:
            assert scene.journal.wait('commit_result', 'returned')[2] is True
    process.ends()
    assert len(scene.journal.all('commit_result', 'called')) == (0 if gate is None else 1)
    if when == 'reply-on-its-way' or sent_late:
        expected: Any = (200, 'hit', {'run': 1})
    else:
        expected = IN_PROGRESS if policy == 'hold_lock' else (200, 'new', {'run': 2})
    assert scene.ask(storage, endpoint.plain()) == expected


@pytest.mark.parametrize('kind', KINDS)
def test_request_whose_backend_answers_too_late_leaves_nothing_behind_once_it_has(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    # The time limit of a request is that of its own waits. Its event loop waits for a call that asyncio.run cancelled
    # and that goes on; a call in a thread goes on without it. Once each has ended, nothing is left of them.
    run_out = time_limits_run_out_on_demand(monkeypatch)
    storage, endpoint = scene.storage(kind), scene.endpoint()
    process, sent, cancellation = running(scene, storage, endpoint.plain(), 'request')
    lingering = process.linger()
    commit = process.hold('commit_result', 1, ignores_cancellation=True)
    hold = process.hold('refresh_lock', 2, ignores_cancellation=True)
    cancellation.happens_to(process, sent)
    endpoint.gate.open()
    scene.journal.wait('held', 'commit_result 1')
    process.shut_down()
    if kind.endswith('-async'):
        # The async store ignores cancellation, so the request needs this clock advance to stop waiting for it.
        # With a sync backend, the store task can end while its worker thread is still running. The request may
        # already have set its cleanup deadline, so wait for the hold attempt before advancing the clock.
        run_out()
    scene.journal.wait('held', 'refresh_lock 2')  # the attempt to hold the lock
    assert not sent.ended.is_set()
    run_out()
    cancellation.ended(sent)
    assert scene.journal.all('commit_result', 'returned') == scene.journal.all('loop closed') == []
    commit.open()
    hold.open()
    scene.journal.wait('commit_result', 'returned')
    scene.journal.wait('refresh_lock', 'returned', count=2)
    lingering.open()
    process.ends()
    assert endpoint.runs == 1


# ------------------------------------------------------------------------------------------------- an async endpoint


@pytest.mark.parametrize('how', ['everything', 'request-then-everything', 'scope-then-everything'])
@pytest.mark.parametrize('kind', KINDS)
def test_async_endpoint_keeps_its_lock_while_it_cleans_up_as_its_loop_shuts_down(
    scene: Scene, kind: str, how: str
) -> None:
    storage, endpoint = scene.storage(kind), scene.endpoint()
    process = scene.process(storage, endpoint.cleaning_up())
    cancellation = Cancellation(how)
    if cancellation.source is not None:
        process.app = cancellation.source.install(process.app)
    sent = process.send()
    scene.journal.wait('endpoint waits')
    cancellation.happens_to(process, sent)
    scene.journal.wait('held', 'endpoint')
    for _ in range(4):
        process.beat()
    assert scene.ask(storage, endpoint.cleaning_up()) == IN_PROGRESS
    assert scene.journal.all('release_lock') == []
    endpoint.gate.open()
    process.ends()
    cancellation.ended(sent)
    assert scene.journal.position('endpoint returns') < scene.journal.position('release_lock', 'called')
    assert storage.lock() is None
    assert scene.ask(storage, endpoint.cleaning_up()) == (200, 'new', {'run': 2})


# --------------------------------------------------------------------------------------------------- settling the lock


CLEANUP_CANCELLED = 'Idempotency lock cleanup was cancelled before it finished'


def interrupted(scene: Scene, kind: str, how: str = 'request', *holds: tuple[str, int, str]) -> Any:
    """
    A request whose `async def` endpoint was interrupted by the cancellation of that request alone, so that it releases
    its lock: its storage, its process, itself and its cancellation, and the gates that hold the calls `holds`.
    """
    storage, endpoint = scene.storage(kind), scene.endpoint()
    process = scene.process(storage, endpoint.cleaning_up())
    cancellation = Cancellation(how)
    if cancellation.source is not None:
        process.app = cancellation.source.install(process.app)
    gates = [process.hold(*hold) for hold in holds]
    sent = process.send()
    scene.journal.wait('endpoint waits')
    cancellation.happens_to(process, sent)
    scene.journal.wait('held', 'endpoint')
    endpoint.gate.open()
    return storage, process, sent, cancellation, gates


def failing(scene: Scene, kind: str, *holds: tuple[str, int, str]) -> Any:
    """
    A request that nobody has cancelled, and whose endpoint raises an error, so that it releases its lock: its storage,
    its process and itself, and the gates that hold the calls `holds`.
    """
    storage, endpoint = scene.storage(kind), scene.endpoint(raises(HTTPException(503)))
    process = scene.process(storage, endpoint.plain())
    gates = [process.hold(*hold) for hold in holds]
    sent = process.send()
    scene.journal.wait('held', 'endpoint')
    endpoint.gate.open()
    return storage, process, sent, gates


def cancelling_as_it_starts(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, times: int, then: Callable[[], None] = lambda: None
) -> None:
    """
    Cancels every task as each of the first `times` tasks that settle a lock is made, before its first step, and calls
    `then` as each later one is.
    """
    numbers = itertools.count(1)  # of the tasks, which nothing here keeps referenced

    class Detached(decorator_module._Detached):
        def __init__(self, work: Any, *args: Any, **kwargs: Any) -> None:
            super().__init__(work, *args, **kwargs)
            if work.__qualname__.startswith('_try_cleanup'):
                if next(numbers) <= times:
                    scene.processes[0].cancel_everything()
                else:
                    then()

    monkeypatch.setattr(decorator_module, '_Detached', Detached)


def time_limits_given(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The time limit of each wait of a request for a task of its own, in the order in which they start."""
    limits: list[float] = []
    wait_shielded = decorator_module._wait_shielded

    async def wait(task: Any, timeout: float | None = None) -> Any:
        if timeout is not None:
            limits.append(timeout)
        return await wait_shielded(task, timeout)

    monkeypatch.setattr(decorator_module, '_wait_shielded', wait)
    return limits


@pytest.mark.parametrize('how', ['request', 'scope'])
@pytest.mark.parametrize('when', ['before-its-first-step', 'before-it-is-sent', 'reply-on-its-way'])
@pytest.mark.parametrize('kind', KINDS)
def test_release_that_is_cancelled_with_its_request_is_tried_again(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, kind: str, when: str, how: str
) -> None:
    if when == 'before-its-first-step':
        cancelling_as_it_starts(scene, monkeypatch, 1)
        storage, process, sent, cancellation, gates = interrupted(scene, kind, how)
    else:
        hold = ('release_lock', 1, 'before' if when == 'before-it-is-sent' else 'after')
        storage, process, sent, cancellation, gates = interrupted(scene, kind, how, hold)
        scene.journal.wait('held', 'release_lock 1')
        process.shut_down()
    cancellation.ended(sent)
    assert storage.lock() is None
    for gate in gates:  # a call of a sync backend that has started ends in its thread
        gate.open()
    if not gates:
        process.shut_down()
    process.ends()
    assert len(scene.journal.all('release_lock', 'called')) == len(gates) + 1
    assert not logged(caplog, 'Idempotency lock cleanup')
    assert scene.ask(storage, scene.endpoints[0].cleaning_up()) == (200, 'new', {'run': 2})


@pytest.mark.parametrize('when', ['before', 'after'], ids=['not-sent-yet', 'reply-on-its-way'])
@pytest.mark.parametrize('kind', KINDS)
def test_hold_that_is_cancelled_with_its_request_is_tried_again(
    scene: Scene, caplog: pytest.LogCaptureFixture, kind: str, when: str
) -> None:
    # The response could not be stored, so the request holds the lock: a full lock_ttl from then on.
    storage, endpoint = scene.storage(kind), scene.endpoint()
    process = scene.process(storage, endpoint.plain())
    process.fail('commit_result', 1, ConnectionError('no Redis'))
    gate = process.hold('refresh_lock', 2, when)  # the first one confirmed the lock
    sent = process.send()
    scene.journal.wait('held', 'endpoint')
    endpoint.gate.open()
    scene.journal.wait('held', 'refresh_lock 2')
    process.shut_down()
    Cancellation('everything').ended(sent)
    assert len(scene.journal.all('refresh_lock', 'called')) == 3
    assert scene.journal.all('release_lock') == [] and storage.lock() is not None
    gate.open()
    process.ends()
    assert {event[2] for event in scene.journal.all('refresh_lock', 'returned')} == {True}
    assert not logged(caplog, CLEANUP_CANCELLED)
    assert scene.ask(storage, endpoint.plain()) == IN_PROGRESS


@pytest.mark.parametrize('kind', KINDS)
def test_second_attempt_to_release_goes_on_when_its_request_alone_is_cancelled_again(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    observe_waits(scene, monkeypatch)
    storage, process, sent, cancellation, (first, second) = interrupted(
        scene, kind, 'request', ('release_lock', 1, 'before'), ('release_lock', 2, 'before')
    )
    scene.journal.wait('held', 'release_lock 1')
    lingering = process.linger()
    process.call(process.cancel_everything)
    scene.journal.wait('held', 'release_lock 2')
    assert cancel_as_it_waits(scene, process, sent, 'once more') == decorator_module._CLEANUP_TIMEOUT
    assert storage.lock() is not None
    second.open()
    cancellation.ended(sent)  # with the first cancellation
    assert storage.lock() is None
    first.open()
    process.shut_down()
    lingering.open()
    process.ends()
    assert len(scene.journal.all('release_lock', 'called')) == 2


@pytest.mark.parametrize('when', ['before-its-first-step', 'before-it-is-sent'])
@pytest.mark.parametrize('kind', KINDS)
def test_second_attempt_to_release_that_is_cancelled_too_is_the_last(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, kind: str, when: str
) -> None:
    if when == 'before-its-first-step':
        cancelling_as_it_starts(scene, monkeypatch, 2)
        storage, process, sent, cancellation, gates = interrupted(scene, kind)
    else:
        storage, process, sent, cancellation, gates = interrupted(
            scene, kind, 'request', ('release_lock', 1, 'before'), ('release_lock', 2, 'before')
        )
        scene.journal.wait('held', 'release_lock 1')
        process.call(process.cancel_everything)
        scene.journal.wait('held', 'release_lock 2')
        process.shut_down()
    cancellation.ended(sent)
    assert storage.lock() is not None  # until it expires
    assert len([record for record in caplog.records if CLEANUP_CANCELLED in record.getMessage()]) == 1
    assert scene.ask(storage, scene.endpoints[0].cleaning_up()) == IN_PROGRESS
    for gate in gates:
        gate.open()
    if not gates:
        process.shut_down()
    process.ends()
    assert len(scene.journal.all('release_lock', 'called')) == len(gates)


@pytest.mark.parametrize('kind', KINDS)
def test_second_attempt_to_release_has_what_is_left_of_the_time_limit(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    run_out = time_limits_run_out_on_demand(monkeypatch)
    clock, limit = decorator_module.time.monotonic, decorator_module._CLEANUP_TIMEOUT
    limits = time_limits_given(monkeypatch)
    storage, process, sent, cancellation, gates = interrupted(
        scene, kind, 'request', ('release_lock', 1, 'before'), ('release_lock', 2, 'before')
    )
    scene.journal.wait('held', 'release_lock 1')
    clock.advance(limit / 4)
    process.shut_down()
    scene.journal.wait('held', 'release_lock 2')
    assert limits == pytest.approx([limit, limit * 3 / 4])
    assert not sent.ended.is_set()
    run_out()
    cancellation.ended(sent)
    assert logged(caplog, 'Idempotency lock cleanup did not finish within') and not logged(caplog, CLEANUP_CANCELLED)
    assert storage.lock() is not None
    for gate in gates:
        gate.open()
    process.ends()
    if kind.endswith('-async'):
        assert storage.lock() is not None
    else:  # the calls that had started go on, in their threads, and the first of them releases the lock
        scene.journal.wait('release_lock', 'returned', count=2)
        assert storage.lock() is None


@pytest.mark.parametrize('kind', KINDS)
def test_release_that_is_cancelled_as_its_time_runs_out_is_not_tried_again(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    run_out = time_limits_run_out_on_demand(monkeypatch)
    storage, process, sent, cancellation, (gate,) = interrupted(scene, kind, 'request', ('release_lock', 1, 'before'))
    scene.journal.wait('held', 'release_lock 1')

    process.call(partial(sent.task.cancel, 'once more'))

    def cancel_the_cleanup_as_time_runs_out() -> None:  # in one step: the request hears of both at once
        for task in asyncio.all_tasks() - process.own - {sent.task}:
            task.cancel()
        run_out()

    process.call(cancel_the_cleanup_as_time_runs_out)
    cancellation.ended(sent)
    assert logged(caplog, CLEANUP_CANCELLED) and storage.lock() is not None
    gate.open()
    process.shut_down()
    process.ends()
    assert len(scene.journal.all('release_lock', 'called')) == 1


@pytest.mark.parametrize('before', [False, True], ids=['not-cancelled', 'cancelled-before'])
@pytest.mark.parametrize('kind', SYNC_AND_ASYNC)
def test_release_whose_backend_raises_cancelled_error_itself_is_tried_once(
    scene: Scene, caplog: pytest.LogCaptureFixture, kind: str, before: bool
) -> None:
    # The request is not cancelled while it waits for that.
    hold = ('release_lock', 1, 'before')
    if before:
        storage, process, sent, cancellation, (gate,) = interrupted(scene, kind, 'request', hold)
    else:
        storage, process, sent, (gate,) = failing(scene, kind, hold)
    scene.journal.wait('held', 'release_lock 1')
    gate.error = asyncio.CancelledError('of the backend')
    gate.open()
    if before:
        cancellation.ended(sent)
    else:
        assert sent.ended.wait(STEP_TIMEOUT) and sent.answer is not None and sent.answer[0] == 503
    process.shut_down()
    process.ends()
    assert len(scene.journal.all('release_lock', 'called')) == 1
    assert storage.lock() is not None and not logged(caplog, CLEANUP_CANCELLED)


@pytest.mark.parametrize('second', ['releases-it', 'raises-it-too', 'finds-another-holder'])
@pytest.mark.parametrize('before', [False, True], ids=['not-cancelled', 'cancelled-before'])
@pytest.mark.parametrize('kind', SYNC_AND_ASYNC)
def test_release_whose_backend_raises_cancelled_error_itself_is_tried_again_if_its_request_is_cancelled_meanwhile(
    scene: Scene,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    kind: str,
    before: bool,
    second: str,
) -> None:
    # Nobody but the backend ended the cleanup. The request does not tell that from a cleanup that somebody cancelled:
    # it tries once more, within the same time limit, and with the same token, which releases its own lock only.
    observe_waits(scene, monkeypatch)
    clock, limit = decorator_module.time.monotonic, decorator_module._CLEANUP_TIMEOUT
    limits = time_limits_given(monkeypatch)
    holds = [('release_lock', 1, 'before'), ('release_lock', 2, 'before')]
    if before:
        storage, process, sent, cancellation, gates = interrupted(scene, kind, 'request', *holds)
    else:
        storage, process, sent, gates = failing(scene, kind, *holds)
        cancellation = Cancellation('request')
    scene.journal.wait('held', 'release_lock 1')
    clock.advance(limit / 4)
    left = cancel_as_it_waits(scene, process, sent, 'once more' if before else 'cancelled by the server')
    assert left == pytest.approx(limit * 3 / 4)
    gates[0].error = asyncio.CancelledError('of the backend')
    gates[0].open()
    scene.journal.wait('held', 'release_lock 2')
    assert limits == pytest.approx([limit, limit * 3 / 4])
    holder = None
    if second == 'raises-it-too':
        gates[1].error = asyncio.CancelledError('of the backend')
        holder = storage.lock()
    elif second == 'finds-another-holder':
        storage.lose_lock()
        others = Journal()
        other_endpoint = scene.endpoint(journal=others)
        scene.process(storage, other_endpoint.plain(), journal=others).send()
        others.wait('held', 'endpoint')
        holder = storage.lock()
    gates[1].open()
    cancellation.ended(sent)
    process.shut_down()
    process.ends()
    lock = storage.lock()
    assert (lock and lock[0]) == (holder and holder[0]) and (holder is None) == (second == 'releases-it')
    released = [] if second == 'raises-it-too' else [('release_lock', 'returned', second == 'releases-it')]
    assert scene.journal.all('release_lock', 'returned') == released
    assert len(scene.journal.all('release_lock', 'called')) == 2
    assert logged(caplog, CLEANUP_CANCELLED) == (second == 'raises-it-too')


@pytest.mark.parametrize('times', [1, 2], ids=['released', 'tried-again'])
def test_lock_is_settled_in_tasks_that_the_task_factory_of_the_application_makes(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, times: int
) -> None:
    # An async backend may count on what the factory does, as may whatever keeps track of the tasks of the application.
    class Tagged(asyncio.Task):  # type: ignore[type-arg]
        pass

    storage, endpoint = scene.storage('fakeredis-async'), scene.endpoint(raises(HTTPException(503)))
    process = scene.process(storage, endpoint.plain())
    release, made_by = process.inner.release_lock, []

    async def release_lock(*args: Any, **kwargs: Any) -> Any:
        made_by.append(type(asyncio.current_task()))
        return await release(*args, **kwargs)

    monkeypatch.setattr(process.inner, 'release_lock', release_lock)

    def factory(loop: Any, work: Any, **options: Any) -> Any:
        return Tagged(work, loop=loop, **options)

    process.call(partial(process.loop.set_task_factory, factory))
    gate = process.hold('release_lock', 1, 'after')
    sent = process.send()
    scene.journal.wait('held', 'endpoint')
    endpoint.gate.open()
    scene.journal.wait('held', 'release_lock 1')
    if times == 2:
        process.shut_down()
    gate.open()
    assert sent.ended.wait(STEP_TIMEOUT)
    if times == 1:
        process.shut_down()
    process.ends()
    assert made_by == [Tagged] * times and storage.lock() is None


@pytest.mark.parametrize('when', ['no-time-at-all', 'no-time-for-the-second', 'cancelled-before-its-first-step'])
@pytest.mark.parametrize('kind', SYNC_AND_ASYNC)
def test_cleanup_that_never_starts_leaves_no_coroutine_behind(
    scene: Scene,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    recwarn: pytest.WarningsRecorder,
    kind: str,
    when: str,
) -> None:
    if when == 'no-time-at-all':
        monkeypatch.setattr(decorator_module, '_CLEANUP_TIMEOUT', 0)
    elif when == 'no-time-for-the-second':  # the first had some left, which is over once the second is made
        cancelling_as_it_starts(scene, monkeypatch, 1, time_limits_run_out_on_demand(monkeypatch))
    else:
        cancelling_as_it_starts(scene, monkeypatch, 2)
    storage, process, sent, _ = failing(scene, kind)
    assert sent.ended.wait(STEP_TIMEOUT)
    process.shut_down()
    process.ends()
    assert scene.journal.all('release_lock') == [] and storage.lock() is not None
    cancelled = when == 'cancelled-before-its-first-step'
    assert logged(caplog, CLEANUP_CANCELLED) == cancelled
    assert logged(caplog, 'Idempotency lock cleanup did not finish within') == (not cancelled)
    del sent.task, sent.error  # its traceback refers to the task of the cleanup
    gc.collect()
    assert [str(warning.message) for warning in recwarn if 'never awaited' in str(warning.message)] == []


@pytest.mark.parametrize('kind', SYNC_AND_ASYNC)
def test_release_that_ends_although_its_request_is_cancelled_meanwhile_is_not_tried_again(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    observe_waits(scene, monkeypatch)
    storage, process, sent, (gate,) = failing(scene, kind, ('release_lock', 1, 'before'))
    scene.journal.wait('held', 'release_lock 1')
    left = cancel_as_it_waits(scene, process, sent, 'cancelled by the server')
    assert left == decorator_module._CLEANUP_TIMEOUT
    gate.open()
    Cancellation('request').ended(sent)
    process.shut_down()
    process.ends()
    assert scene.journal.all('release_lock') == [('release_lock', 'called'), ('release_lock', 'returned', True)]
    assert storage.lock() is None and not logged(caplog, 'Could not confirm the release')


@pytest.mark.parametrize('kind', KINDS)
def test_release_that_is_cancelled_without_its_request_is_tried_once(scene: Scene, kind: str) -> None:
    storage, process, sent, cancellation, (gate,) = interrupted(scene, kind, 'request', ('release_lock', 1, 'before'))
    scene.journal.wait('held', 'release_lock 1')

    def cancel_the_others() -> None:
        for task in asyncio.all_tasks() - process.own - {sent.task}:
            task.cancel()

    process.call(cancel_the_others)
    cancellation.ended(sent)
    assert storage.lock() is not None
    gate.open()
    process.shut_down()
    process.ends()
    assert len(scene.journal.all('release_lock', 'called')) == 1


@pytest.mark.parametrize('times', [1, 2])
@pytest.mark.parametrize('kind', KINDS)
def test_lock_that_was_granted_as_every_task_is_cancelled_is_given_back(scene: Scene, kind: str, times: int) -> None:
    # The backend has granted the lock, but its reply is on its way: the request never heard of it. Cancelled once more
    # as it gives the lock back, it tries that again.
    storage, endpoint = scene.storage(kind), scene.endpoint()
    process = scene.process(storage, endpoint.plain())
    reply = process.hold('acquire_lock', 1, 'after')
    release = process.hold('release_lock', 1)
    if times == 1:
        release.open()
    sent = process.send()
    scene.journal.wait('held', 'acquire_lock 1')
    assert storage.lock() is not None
    lingering = process.linger()
    process.shut_down()
    if times == 2:
        scene.journal.wait('held', 'release_lock 1')
        process.call(process.cancel_everything)
    Cancellation('everything').ended(sent)
    assert storage.lock() is None and endpoint.runs == 0
    reply.open()
    release.open()
    lingering.open()
    process.ends()
    assert len(scene.journal.all('release_lock', 'called')) == times


# ----------------------------------------------------------------------------------------------- processes of their own


@pytest.mark.parametrize('cleanup', ['runs', 'never runs'])
def test_process_exits_once_its_def_endpoint_has_returned(child: Callable[..., Child], cleanup: str) -> None:
    # Whatever becomes of the task that settles the lock, the heartbeat, which asyncio.run cancelled too, must not go
    # on, and nor must the one that took over from it, which asyncio.run does not wait for.
    process = child(decorator='idempotent', client='memory', cleanup=cleanup)
    process.until('every task is cancelled')
    process.let_go()
    process.exits()
    cancelled = ['cleanup cancelled'] if cleanup == 'never runs' else []
    expected = ['every task is cancelled', 'endpoint returns', *cancelled, 'request ends', 'closed', 'atexit']
    assert process.names() == expected and process.events[-2]['loop_closed'] is True
    assert process.events[-2]['heartbeats'] == [True, True]  # each of them has ended
    assert 'pending' not in process.errors.read_text()


@pytest.mark.parametrize(
    ('client', 'release'),
    [('sync', 'outlives the loop'), ('async', 'ends before the loop'), ('async', 'is not sent')],
)
def test_coalesced_run_gives_its_claim_up_once_its_def_endpoint_has_returned_and_its_process_exits(
    scene: Scene, child: Callable[..., Child], client: str, release: str
) -> None:
    # As the loop shuts down, the claim of the run stays until its endpoint returns, and only then is released, in the
    # background, which the event loop does not wait for. The call of a sync backend ends in its thread, which the
    # process waits for, once the loop has closed. That of an async one ends with the loop: if it was not sent by then,
    # the claim stays until it expires.
    storage = scene.storage('real-redis')
    process = child(storage, decorator='coalesce', client=client, release=release)
    process.until('every task is cancelled')
    assert storage.claims() == 1
    assert process.names() == ['claim', 'claim replied', 'every task is cancelled']
    process.let_go()
    process.exits()
    found = [name for name in process.names()[3:] if name != 'request ends']  # before the release or after it
    assert (
        found
        == {
            'outlives the loop': ['endpoint returns', 'release', 'closed', 'release replied', 'atexit'],
            'ends before the loop': ['endpoint returns', 'release', 'release replied', 'closed', 'atexit'],
            'is not sent': ['endpoint returns', 'closed', 'atexit'],
        }[release]
    )
    replies = [(event['kind'], event['value']) for event in process.events if event['event'] == 'release replied']
    assert replies == ([] if release == 'is not sent' else [('value', 1)])  # Redis released the claim
    assert storage.claims() == (1 if release == 'is not sent' else 0)
    assert [event['loop_closed'] for event in process.events if event['event'] == 'closed'] == [True]


def test_process_that_cannot_be_read_from_is_ended(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Of these tests themselves: the process runs already as the thread that reads from it fails to start.
    made: list[Any] = []
    popen = subprocess.Popen

    def noted(*args: Any, **kwargs: Any) -> Any:
        made.append(popen(*args, **kwargs))
        return made[-1]

    def refused(thread: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(subprocess, 'Popen', noted)
    try:
        with children(tmp_path) as start:
            with monkeypatch.context() as patched, pytest.raises(RuntimeError, match='new thread'):
                patched.setattr(threading.Thread, 'start', refused)
                start(decorator='idempotent', client='memory', cleanup='runs')
            (process,) = made
            assert select.select([process.stdout], [], [], CHILD_TIMEOUT)[0]
            assert json.loads(process.stdout.readline())['event'] == 'every task is cancelled'
            assert process.poll() is None  # it waits for its endpoint, which the test holds
        assert process.returncode == -signal.SIGKILL and process.stdin.closed and process.stdout.closed
    finally:
        for process in made:
            if process.poll() is None:
                process.kill()
                process.wait(STEP_TIMEOUT)
