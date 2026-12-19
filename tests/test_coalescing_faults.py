"""
Tests of how @coalesce deals with a Redis that fails, is slow, or answers late: the breaker of a backend object, the
calls of _RedisOps.run (_RedisCall), the heartbeat of a generation, the steps that end one, and faults of the network
between the client and a real server (see tests.redis_fault_proxy).

Each operation is held, released and made to fail by the test: with events, gates and the hooks of the decorator, and
a clock of the test's own wherever a deadline is checked. Where a wait has to run out, the test holds what it waits
for until it has.
"""

import asyncio
import gc
import logging
import threading
import weakref
from collections.abc import Callable
from functools import partial
from typing import Any

import anyio
import anyio.to_thread
import fakeredis
import pytest
import pytest_asyncio
import redis
import redis.asyncio.retry
import redis.retry
from fastapi import HTTPException, Request
from idemptx import coalescing, decorator
from idemptx.backend import _coalescing
from idemptx.backend._coalescing import (
    _SCRIPTS,
    _SHAS,
    _AsyncRedisCoalescing,
    _CoalesceMalformed,
    _CoalesceUnavailable,
    _OpBudget,
    _Reply,
    _SyncRedisCoalescing,
)
from idemptx.coalescing import _SETTLE, _Breaker, _RedisOps
from idemptx.decorator import _Detached
from redis.backoff import NoBackoff

from tests.coalescing_helpers import NAMED_CANCEL_SOURCES, REQUEST_NAME, Clock, Handler, Watch, named, stop_requests
from tests.coalescing_redis_helpers import (
    COALESCE_ACL_RULES,
    REDIS_KINDS,
    TWO_SOURCES,
    Process,
    Shared,
    bodies,
    cancelled,
    ended_in_redis,
    following,
    leading,
    open_together,
    poll_once,
    processes,
    with_select,
)
from tests.helpers import STEP_TIMEOUT, ended, wait_for, wait_for_abandoned_tasks, wait_until
from tests.locking_helpers import redis_acl_user
from tests.redis_compat import aclose_client, close_client
from tests.redis_fault_proxy import RedisFaultProxy

KINDS = ['sync', 'async']


class Now:
    """A clock that only the test moves."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def generous_op_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    # Each Redis operation may take as long as a step, unless a test says otherwise.
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', STEP_TIMEOUT)


# ------------------------------------------------------------------------------------------------ the breaker


def test_breaker_opens_on_a_failure_and_lets_one_probe_through_once_its_time_is_up(caplog: Any) -> None:
    breaker, clock = _Breaker('RedisBackend'), Now()
    breaker.clock = clock
    ticket = breaker.admit()
    assert ticket == ('closed', 0) and breaker.admit() == ('closed', 0)
    with caplog.at_level(logging.INFO, logger='idemptx.coalescing'):
        breaker.done(ticket, 'failed', 'timeout')
        assert breaker.state == 'open' and breaker.admit() is None
        clock.now += coalescing._BREAKER_OPEN - 0.001
        assert breaker.admit() is None
        clock.now += 0.001
        probe = breaker.admit()
        assert probe is not None and probe[0] == 'probe'
        assert breaker.admit() is None  # one probe at a time
        breaker.done(probe, 'unsent', 'deadline')  # it sent nothing: the probe is handed back
        second = breaker.admit()
        assert second is not None and second != probe
        breaker.done(second, 'ok', 'pending')
    assert breaker.state == 'closed' and breaker.admit() == ('closed', breaker.epoch)
    messages = [(record.levelname, record.getMessage()) for record in caplog.records]
    assert messages == [
        (
            'WARNING',
            '@coalesce: Redis of a RedisBackend failed (timeout); for the next 5s, requests are coalesced within each '
            'event loop only.',
        ),
        ('INFO', '@coalesce: Redis of a RedisBackend answered again; requests are coalesced across processes again.'),
    ]


def test_failed_probe_opens_the_breaker_again() -> None:
    breaker, clock = _Breaker('RedisBackend'), Now()
    breaker.clock = clock
    breaker.done(breaker.admit(), 'failed', 'error')
    clock.now += coalescing._BREAKER_OPEN
    breaker.done(breaker.admit(), 'failed', 'timeout')
    assert breaker.state == 'open' and breaker.admit() is None
    clock.now += coalescing._BREAKER_OPEN
    assert breaker.admit() is not None


def test_tickets_of_an_earlier_state_change_nothing() -> None:
    breaker, clock = _Breaker('RedisBackend'), Now()
    breaker.clock = clock
    first, second = breaker.admit(), breaker.admit()
    breaker.done(first, 'failed', 'error')
    clock.now += coalescing._BREAKER_OPEN
    probe = breaker.admit()
    breaker.done(probe, 'ok', 'owner')
    assert breaker.state == 'closed'
    breaker.done(second, 'failed', 'error')  # let through before the breaker opened
    breaker.done(probe, 'failed', 'error')  # settled already
    assert breaker.state == 'closed'
    breaker.done(breaker.admit(), 'unsent', 'stopped')
    assert breaker.state == 'closed'


def test_every_reply_settles_a_ticket_as_its_kind_says() -> None:
    assert {kind for kind, settled in _SETTLE.items() if settled == 'ok'} == {
        'owner',
        'follower',
        'ready',
        'closed',
        'pending',
        'lost',
        'malformed',
        'too_large',
    }
    assert {kind for kind, settled in _SETTLE.items() if settled == 'unsent'} == {'deadline', 'stopped'}
    assert {kind for kind, settled in _SETTLE.items() if settled == 'failed'} == {'timeout', 'error'}


# ------------------------------------------------------------------------------------------------ ops.run


class Ops:
    """A _RedisOps on an adapter of `kind` (on fakeredis, which no test here calls), with operations of the test."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        if kind == 'sync':
            self.client: Any = fakeredis.FakeRedis()
            adapter: Any = _SyncRedisCoalescing(self.client, 'p:')
        else:
            self.client = fakeredis.aioredis.FakeRedis()
            adapter = _AsyncRedisCoalescing(self.client, 'p:')
        self.clock = Now()
        self.breaker = _Breaker('RedisBackend')
        self.breaker.clock = self.clock
        self.hooks = coalescing._Hooks()
        self.ops = _RedisOps(adapter, self.breaker, self.hooks)
        self.go = threading.Event() if kind == 'sync' else asyncio.Event()
        self.started = asyncio.Event()
        self.calls = 0
        self.loop = asyncio.get_running_loop()

    async def close(self) -> None:
        if self.kind == 'sync':
            close_client(self.client)
        else:
            await aclose_client(self.client)

    def answering(self, outcome: Any, *, wait: bool = False) -> Any:
        """An operation that returns `outcome`, or raises it if it is an exception: once `go` is set, if `wait`."""
        ops = self

        def finish() -> Any:
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        if self.kind == 'sync':

            def sync_operation(*, step: str, budget: _OpBudget) -> Any:
                ops.calls += 1
                ops.loop.call_soon_threadsafe(ops.started.set)
                if wait:
                    assert ops.go.wait(STEP_TIMEOUT)
                return finish()

            return sync_operation

        async def async_operation(*, step: str, budget: _OpBudget) -> Any:
            ops.calls += 1
            ops.started.set()
            if wait:
                await ops.go.wait()
            return finish()

        return async_operation

    def open_breaker(self) -> None:
        self.breaker.done(self.breaker.admit(), 'failed', 'error')

    def half_open(self) -> None:
        self.open_breaker()
        self.clock.now += coalescing._BREAKER_OPEN


@pytest_asyncio.fixture(params=KINDS)
async def ops(request: Any) -> Any:
    made = Ops(request.param)
    yield made
    await wait_for_abandoned_tasks()
    await made.close()


@pytest.mark.asyncio
async def test_ops_run_settles_a_ticket_for_each_reply_in_the_table_and_for_no_other(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    produced, settled = set(), set()
    done = ops.breaker.done

    def recorded(ticket: tuple[str, int], how: str, kind: str) -> None:
        settled.add(kind)
        done(ticket, how, kind)

    monkeypatch.setattr(ops.breaker, 'done', recorded)

    async def run(operation: Any, **options: Any) -> Any:
        result = await ops.ops.run('claim', operation, **options)
        produced.add(result.reply.kind)
        assert result.cancellation is None
        return result.reply

    for kind in ('owner', 'follower', 'ready', 'closed', 'pending', 'lost', 'too_large'):
        assert (await run(ops.answering(_Reply(kind)), admit=True)).kind == kind
    assert (await run(ops.answering(_CoalesceMalformed('x')), admit=True)).kind == 'malformed'
    assert (await run(ops.answering(None), guard=lambda: False, admit=True)).kind == 'stopped'
    assert (await run(ops.answering(None), deadline=ops.hooks.clock(), admit=True)).kind == 'deadline'
    assert ops.breaker.state == 'closed' and ops.calls == 8
    # What REFRESH, RELEASE, FINISH and PUBLISH come to, which the breaker does not admit.
    assert (await run(ops.answering(_Reply('value', value=1)))).kind == 'value'
    assert (await run(ops.answering(ConnectionError('gone')), admit=True)).kind == 'error'
    assert ops.breaker.state == 'open'
    assert (await run(ops.answering(_Reply('owner')), admit=True)).kind == 'open'  # no ticket: nothing is sent
    assert ops.calls == 10
    ops.clock.now += coalescing._BREAKER_OPEN
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 0.01)
    assert (await run(ops.answering(_Reply('owner'), wait=True), admit=True)).kind == 'timeout'  # the probe
    ops.go.set()
    assert ops.breaker.state == 'open'
    assert produced == set(_SETTLE) | {'open', 'value'}
    assert settled == set(_SETTLE)


@pytest.mark.asyncio
@pytest.mark.parametrize('raised', [_CoalesceUnavailable('error'), ConnectionError('gone'), RuntimeError('bug')])
@pytest.mark.parametrize('source', ['task-cancel', 'cancel-scope'])
async def test_probe_of_a_cancelled_request_is_settled_once_as_its_reply_says(
    ops: Ops, raised: Exception, source: str
) -> None:
    ops.half_open()
    epoch = ops.breaker.epoch
    results: list[Any] = []
    scopes: list[Any] = []

    async def request() -> None:
        with anyio.CancelScope() as scope:
            scopes.append(scope)
            result = await ops.ops.run('poll', ops.answering(raised, wait=True), admit=True)
            results.append(result)
            if result.cancellation is not None:
                raise result.cancellation

    task = asyncio.create_task(request())
    await wait_for(ops.started)
    if source == 'task-cancel':
        task.cancel()
    else:
        scopes[0].cancel()
    await asyncio.sleep(0)  # the cancellation reaches the shielded wait
    ops.go.set()
    await ended(task)
    if source == 'task-cancel':
        with pytest.raises(asyncio.CancelledError):
            task.result()
    else:
        task.result()
    (result,) = results
    assert result.reply.kind == 'error' and isinstance(result.cancellation, asyncio.CancelledError)
    assert ops.breaker.state == 'open' and ops.breaker.probe is None and ops.breaker.epoch == epoch + 1


@pytest.mark.asyncio
async def test_operation_without_a_ticket_that_fails_settles_nothing(ops: Ops) -> None:
    result = await ops.ops.run('release', ops.answering(RuntimeError('bug')))
    assert result == (_Reply('error'), None) and ops.breaker.state == 'closed'


@pytest.mark.asyncio
async def test_reply_that_comes_late_goes_to_on_late_only(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 0.01)
    late: list[_Reply] = []
    result = await ops.ops.run(
        'claim', ops.answering(_Reply('owner', gen='7'), wait=True), admit=True, on_late=late.append
    )
    assert result.reply.kind == 'timeout' and ops.breaker.state == 'open'
    epoch = ops.breaker.epoch
    ops.go.set()
    await wait_until(lambda: late)
    await wait_for_abandoned_tasks()
    assert late == [_Reply('owner', gen='7')] and ops.breaker.epoch == epoch


@pytest.mark.asyncio
async def test_reply_taken_in_time_does_not_go_to_on_late(ops: Ops) -> None:
    late: list[_Reply] = []
    result = await ops.ops.run('claim', ops.answering(_Reply('owner', gen='7')), admit=True, on_late=late.append)
    assert result.reply == _Reply('owner', gen='7') and late == []


@pytest.mark.asyncio
async def test_operation_of_stopped_work_creates_no_call(ops: Ops) -> None:
    resumed = asyncio.Event()

    async def work() -> Any:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            resumed.set()  # it swallows its cancellation and goes on
        return await ops.ops.run('finish', ops.answering(_Reply('value', value=1)))

    detached = _Detached(work())
    await asyncio.sleep(0)
    detached.stop()
    result = await asyncio.wait_for(detached.task, STEP_TIMEOUT)
    assert resumed.is_set() and result == (_Reply('stopped'), None) and ops.calls == 0


@pytest.mark.asyncio
async def test_hooks_see_each_operation_before_and_after_it_runs(ops: Ops) -> None:
    seen: list[Any] = []

    async def before(op: str) -> None:
        seen.append(('before', op))

    ops.hooks.before_redis = before
    ops.hooks.after_redis = lambda op, reply: seen.append(('after', op, reply.kind))
    await ops.ops.run('refresh', ops.answering(_Reply('value', value=1)))
    assert seen == [('before', 'refresh'), ('after', 'refresh', 'value')]


# ------------------------------------------------------------------------------------------------ _RedisCall


@pytest.mark.asyncio
async def test_sync_call_given_up_on_keeps_its_thread_and_token_until_it_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ops = Ops('sync')
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 0.01)
    result = await ops.ops.run('claim', ops.answering(_Reply('owner'), wait=True), admit=True)
    assert result.reply.kind == 'timeout'
    limiter = coalescing._coalesce_limiter()
    assert limiter.borrowed_tokens == 1
    ops.go.set()
    await wait_for_abandoned_tasks()
    assert limiter.borrowed_tokens == 0
    await ops.close()


@pytest.mark.asyncio
async def test_sync_call_still_queued_for_a_thread_when_its_work_stops_never_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(coalescing, '_COALESCE_THREAD_LIMIT', 1)
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 0.01)
    ops = Ops('sync')
    assert (await ops.ops.run('claim', ops.answering(_Reply('owner'), wait=True))).reply.kind == 'timeout'
    assert coalescing._coalesce_limiter().borrowed_tokens == 1  # the only thread is taken
    ran = threading.Event()
    queued = asyncio.Event()

    def refresh(*, step: str, budget: _OpBudget) -> _Reply:
        ran.set()
        return _Reply('value', value=1)

    async def heartbeat() -> Any:
        queued.set()
        return await ops.ops.run('refresh', refresh)

    beat = _Detached(heartbeat())
    await wait_for(queued)
    await wait_until(lambda: beat.state.calls)
    beat.stop()  # as when its flight closes: the call that waits for a thread is dropped at once
    reply, cancellation = await asyncio.wait_for(beat.task, STEP_TIMEOUT)
    assert reply.kind == 'stopped' and isinstance(cancellation, asyncio.CancelledError)
    ops.go.set()
    await wait_for_abandoned_tasks()
    assert not ran.is_set() and coalescing._coalesce_limiter().borrowed_tokens == 0
    await ops.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('gives_in', [True, False])
async def test_async_call_given_up_on_is_stopped_after_a_while(monkeypatch: pytest.MonkeyPatch, gives_in: bool) -> None:
    ops = Ops('async')
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 0.01)
    monkeypatch.setattr(coalescing, '_REAP_AFTER', 0.01)
    stopped = asyncio.Event()

    async def claim(*, step: str, budget: _OpBudget) -> _Reply:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.set()
            if gives_in:
                raise
        return _Reply('owner', gen='7')  # its reply was on its way when it was asked to stop

    late: list[_Reply] = []
    result = await ops.ops.run('claim', claim, admit=True, on_late=late.append)
    assert result.reply.kind == 'timeout'
    await wait_for(stopped)
    await wait_for_abandoned_tasks()
    assert late == ([] if gives_in else [_Reply('owner', gen='7')])
    assert ops.breaker.state == 'open'  # settled once, when it was given up on
    await ops.close()


@pytest.mark.asyncio
async def test_call_given_up_on_by_its_stopped_parent_while_waited_for_says_stopped(ops: Ops) -> None:
    results: list[Any] = []

    async def work() -> None:
        results.append(await ops.ops.run('refresh', ops.answering(_Reply('value', value=1), wait=True)))

    detached = _Detached(work())
    await wait_for(ops.started)
    await wait_until(lambda: detached.state.calls)
    for call in list(detached.state.calls):
        call.drop()  # stopping the parent drops its calls first
    ops.go.set()
    await asyncio.wait_for(detached.task, STEP_TIMEOUT)
    assert results == [(_Reply('stopped'), None)]


@pytest.mark.asyncio
async def test_sync_call_whose_thread_never_started_says_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    ops = Ops('sync')
    call = coalescing._RedisCall(
        'claim',
        ops.answering(_Reply('owner')),
        'run',
        _OpBudget(1.0, None),
        sync=True,
        hooks=ops.hooks,
        on_late=None,
        parent=None,
    )
    call.drop()
    assert await asyncio.wait_for(call.wait(STEP_TIMEOUT, 'timeout'), STEP_TIMEOUT) == (_Reply('stopped'), None)
    await wait_for_abandoned_tasks()
    assert ops.calls == 0
    await ops.close()


# ------------------------------------------------------------------------------------------------ threads of sync calls


def own_threads() -> list[threading.Thread]:
    """The threads that run the calls of a sync adapter."""
    return [thread for thread in threading.enumerate() if thread.name == 'idemptx-coalesce']


async def own_threads_ended() -> None:
    await wait_until(lambda: own_threads() == [])


async def run_in_own_thread(func: Callable[[], Any]) -> Any:
    """What `func` returns in a thread of its own, or a failure after STEP_TIMEOUT."""
    return await asyncio.wait_for(coalescing._run_in_own_thread(func, coalescing._coalesce_limiter()), STEP_TIMEOUT)


class Held:
    """A call of a sync adapter, `number`, held in its thread until the test lets it go; then it ends as `outcome`."""

    def __init__(self, number: int = 0, outcome: Any = None) -> None:
        self.number = number
        self.outcome = outcome
        self.loop = asyncio.get_running_loop()
        self.started = asyncio.Event()
        self.go = threading.Event()

    def __call__(self) -> Any:
        self.loop.call_soon_threadsafe(self.started.set)
        assert self.go.wait(STEP_TIMEOUT)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.number


@pytest.mark.asyncio
@pytest.mark.parametrize('source', ['task-cancel', 'cancel-scope'])
async def test_forty_sync_calls_run_at_once_and_each_keeps_its_place_until_it_returns(source: str) -> None:
    limiter = coalescing._coalesce_limiter()
    calls = [Held(number) for number in range(42)]
    scopes: dict[int, anyio.CancelScope] = {}

    async def wait_for_call(call: Held) -> Any:
        with anyio.CancelScope() as scopes[call.number]:
            return await coalescing._run_in_own_thread(call, limiter)

    def cancel(number: int) -> None:
        if source == 'task-cancel':
            waits[number].cancel()
        else:
            scopes[number].cancel()

    def started() -> list[int]:
        return [call.number for call in calls if call.started.is_set()]

    waits = [asyncio.create_task(wait_for_call(call)) for call in calls]
    for call in calls[:40]:
        await wait_for(call.started)
    await wait_until(lambda: limiter.waiting() == 2)
    assert started() == list(range(40)) and len(own_threads()) == 40 and limiter.borrowed_tokens == 40

    cancel(40)  # it waits for a place: it never runs
    await ended(waits[40])
    cancel(0)  # it runs: it keeps its place, whether its request still waits for it (shielded) or not
    if source == 'task-cancel':
        await ended(waits[0])
    assert limiter.borrowed_tokens == 40 and limiter.waiting() == 1 and len(started()) == 40

    calls[0].go.set()
    await wait_for(calls[41].started)  # the place that the first call gave back as it returned
    assert limiter.borrowed_tokens == 40 and not calls[40].started.is_set()
    for call in calls:
        call.go.set()
    results = await asyncio.wait_for(asyncio.gather(*waits, return_exceptions=True), STEP_TIMEOUT)
    assert results[1:40] + results[41:] == [*range(1, 40), 41]
    await wait_until(lambda: limiter.borrowed_tokens == 0)
    await own_threads_ended()
    assert not calls[40].started.is_set()


@pytest.mark.asyncio
async def test_sync_call_runs_in_the_context_of_its_request_and_changes_nothing_in_it() -> None:
    REQUEST_NAME.set('a')

    def call() -> tuple[str, str]:
        found = REQUEST_NAME.get()
        REQUEST_NAME.set('changed')
        return found, REQUEST_NAME.get()

    assert await run_in_own_thread(call) == ('a', 'changed')
    assert REQUEST_NAME.get() == 'a'


def test_thread_of_a_sync_call_runs_no_async_library_as_a_worker_thread_of_anyio_does() -> None:
    # sniffio comes with AnyIO before 4.12, and is optional since: anyio.run leaves the name of the library in the
    # context that a call is made in, and refuses to run where it finds one.
    sniffio = pytest.importorskip('sniffio', reason='no async library is named without sniffio')
    library = sniffio.current_async_library_cvar

    async def seven() -> int:
        return 7

    def call() -> tuple[Any, str, int]:
        return library.get(), REQUEST_NAME.get(), anyio.run(seven)

    async def main() -> None:
        REQUEST_NAME.set('a')
        assert library.get() == 'asyncio'
        assert await run_in_own_thread(call) == (None, 'a', 7) == await anyio.to_thread.run_sync(call)
        assert library.get() == 'asyncio'

    anyio.run(main)


@pytest.mark.parametrize('daemon', [False, True])
def test_thread_of_a_sync_call_is_a_daemon_if_that_of_its_event_loop_is(daemon: bool) -> None:
    found: list[bool] = []

    async def main() -> None:
        found.append(await run_in_own_thread(lambda: threading.current_thread().daemon))

    thread = threading.Thread(target=lambda: asyncio.run(main()), daemon=daemon)
    thread.start()
    thread.join(STEP_TIMEOUT)
    assert found == [daemon]


@pytest.mark.asyncio
@pytest.mark.parametrize('raised', [ConnectionError('gone'), StopIteration('used up'), StopAsyncIteration('used up')])
async def test_exception_of_a_sync_call_is_a_failure_and_gives_its_place_back(
    raised: Exception, coalescing_state: Any
) -> None:
    ops, limiter, call = Ops('sync'), coalescing._coalesce_limiter(), Held(outcome=raised)
    call.go.set()
    with pytest.raises(RuntimeError if isinstance(raised, StopIteration) else type(raised)) as caught:
        await asyncio.wait_for(coalescing._run_in_own_thread(call, limiter), STEP_TIMEOUT)
    assert raised in (caught.value, caught.value.__cause__)  # a StopIteration is the cause of the RuntimeError
    assert limiter.borrowed_tokens == 0
    result = await ops.ops.run('claim', ops.answering(raised), admit=True)
    assert result == (_Reply('error'), None) and ops.breaker.state == 'open'
    assert limiter.borrowed_tokens == 0
    await wait_for_abandoned_tasks()
    await own_threads_ended()
    await ops.close()


@pytest.mark.asyncio
async def test_exception_of_a_sync_call_is_freed_without_the_cycle_collector() -> None:
    class Local:
        """What the function that fails holds, and its exception with it, through the traceback."""

    held: weakref.WeakSet[Local] = weakref.WeakSet()

    def call() -> None:
        local = Local()
        held.add(local)
        raise ValueError

    gc.collect()
    gc.disable()
    try:
        wait = asyncio.create_task(coalescing._run_in_own_thread(call, coalescing._coalesce_limiter()))
        await ended(wait)  # not asyncio.wait_for, which makes a cycle of its own
        assert type(wait.exception()) is ValueError and len(held) == 1
        del wait
        await own_threads_ended()
        assert len(held) == 0
    finally:
        gc.enable()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', [None, ConnectionError, StopIteration, SystemExit])
async def test_outcome_of_a_sync_call_that_nothing_waits_for_any_more_is_dropped_and_its_place_given_back(
    kind: type[BaseException] | None, coalescing_state: Any
) -> None:
    limiter, call = coalescing._coalesce_limiter(), Held(outcome=kind and kind())
    wait = asyncio.create_task(coalescing._run_in_own_thread(call, limiter))
    await wait_for(call.started)
    wait.cancel()
    await ended(wait)
    assert wait.cancelled() and limiter.borrowed_tokens == 1
    call.go.set()
    await wait_until(lambda: limiter.borrowed_tokens == 0)
    await own_threads_ended()  # coalescing_state checks that asyncio reported nothing


@pytest.mark.asyncio
async def test_sync_call_whose_thread_cannot_start_is_a_failure_and_gives_its_place_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ops, limiter = Ops('sync'), coalescing._coalesce_limiter()

    def start(thread: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patched:
        patched.setattr(threading.Thread, 'start', start)
        result = await ops.ops.run('claim', ops.answering(_Reply('owner')), admit=True)
    assert result == (_Reply('error'), None) and ops.calls == 0 and limiter.borrowed_tokens == 0
    await ops.close()


@pytest.mark.parametrize('kind', [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize('waited_for', [True, False])
def test_interrupt_raised_by_a_sync_call_ends_the_event_loop_and_is_raised_once(
    monkeypatch: pytest.MonkeyPatch, kind: type[BaseException], waited_for: bool
) -> None:
    # Never an 'error' of Redis: asyncio raises it out of the loop, also once its request gave up on the call, and no
    # task is left with it, which asyncio would report once nothing refers to the exception any more.
    found: list[Any] = []
    reported: list[Any] = []
    wait = coalescing._RedisCall.wait

    async def give_up_once_started(call: Any, limit: float, *args: Any) -> Any:
        await wait_for(found[0].started)  # in its thread: it is given up on, not dropped before it starts
        return await wait(call, 0.001, *args)

    if not waited_for:
        monkeypatch.setattr(coalescing._RedisCall, 'wait', give_up_once_started)

    def run() -> None:
        raised = kind()

        async def main() -> None:
            asyncio.get_running_loop().set_exception_handler(lambda loop, context: reported.append(str(context)))
            ops = Ops('sync')
            found.extend([ops, coalescing._coalesce_limiter()])
            if waited_for:
                ops.go.set()
            result = await ops.ops.run('claim', ops.answering(raised, wait=True), admit=True)
            if waited_for:  # the loop ends, and cancels the request
                assert result.reply.kind == 'stopped'
                raise result.cancellation
            assert result.reply.kind == 'timeout'
            ops.go.set()
            await wait_for(asyncio.Event())  # until the interrupt ends the loop

        with pytest.raises(kind) as caught:
            asyncio.run(main())
        assert caught.value is raised

    run()
    gc.collect()
    assert reported == []
    ops, limiter = found
    assert limiter.borrowed_tokens == 0
    if waited_for:
        assert ops.breaker.state == 'closed' and ops.breaker.probe is None
    for thread in own_threads():
        thread.join(STEP_TIMEOUT)
    assert own_threads() == []
    close_client(ops.client)


@pytest.mark.parametrize('kind', [None, ConnectionError, StopIteration, SystemExit])
def test_sync_call_that_returns_once_its_event_loop_has_closed_ends_its_thread_and_takes_no_place_of_the_next(
    monkeypatch: pytest.MonkeyPatch, kind: type[BaseException] | None
) -> None:
    failed: list[Any] = []
    monkeypatch.setattr(threading, 'excepthook', failed.append)
    reported: list[str] = []
    loop = asyncio.new_event_loop()
    loop.set_exception_handler(lambda loop, context: reported.append(context['message']))
    # A thread delivers its result to the event loop before it ends: one of an earlier test may still be ending.
    before = set(own_threads())
    held: list[threading.Event] = []

    async def start() -> tuple[Held, Any]:
        call = Held(outcome=kind and kind())
        held.append(call.go)
        wait = asyncio.create_task(coalescing._run_in_own_thread(call, coalescing._coalesce_limiter()))
        await wait_for(call.started)
        return call, wait

    async def next_loop() -> int:
        assert coalescing._coalesce_limiter().borrowed_tokens == 0
        return await run_in_own_thread(lambda: 7)

    try:
        call, wait = loop.run_until_complete(start())
        loop.close()  # with the call in its thread, and a task that waits for it
        (thread,) = set(own_threads()) - before
        call.go.set()
        thread.join(STEP_TIMEOUT)
        wait._log_destroy_pending = False  # a task of a closed loop: it can only be thrown away
        del call, wait
        gc.collect()
        assert not thread.is_alive() and failed == [] and reported == []
        assert asyncio.run(next_loop()) == 7
    finally:
        for go in held:  # lets a call that the test left in its thread end
            go.set()
        started = set(own_threads()) - before
        for thread in started:
            thread.join(STEP_TIMEOUT)
    assert not any(thread.is_alive() for thread in started)


# ------------------------------------------------------------------------------------------------ two processes


@pytest_asyncio.fixture(params=REDIS_KINDS)
async def shared(request: pytest.FixtureRequest, coalescing_state: Any) -> Any:
    # Redis holds the script of every operation as the test starts, whatever a test before flushed: an operation that
    # the test holds or follows is one command, EVALSHA. A test of what a missing script comes to flushes them itself.
    # What a flight sends once it closed, in the background, has ended before coalescing_state checks that no task is
    # left.
    made = Shared.of(request, request.param)
    try:
        every_script_loaded(made)
        yield made
    finally:
        try:
            await stop_requests(coalescing_state)
        finally:
            await made.close()


def flight_of(process: Process) -> Any:
    (flight,) = process.coalescer._registry().flights.values()
    return flight


def wrap(process: Process, op: str, around: Any) -> list[Any]:
    """
    Replaces operation `op` of the process's adapter with one that calls `around(original, *args, **kwargs)` in its
    stead, sync or async as the adapter is: returns the list of the calls it got.
    """
    adapter = process.ops.adapter
    original = getattr(adapter, op)
    calls: list[Any] = []
    if process.ops.sync:

        def sync_operation(*args: Any, **kwargs: Any) -> Any:
            calls.append(args)
            return around(original, *args, **kwargs)

        setattr(adapter, op, sync_operation)
    else:

        async def async_operation(*args: Any, **kwargs: Any) -> Any:
            calls.append(args)
            result = around(original, *args, **kwargs)
            return await result if asyncio.iscoroutine(result) else result

        setattr(adapter, op, async_operation)
    return calls


def first_wait_limited_once_on_its_way(
    monkeypatch: pytest.MonkeyPatch, task: Callable[[], Any], on_its_way: asyncio.Event
) -> None:
    """
    Makes the time limit of the first Redis call that the task `task()` waits for run only once `on_its_way` is set,
    and gives every other call the time of a step.
    """
    wait = coalescing._RedisCall.wait
    waited: list[Any] = []

    async def waiting(call: Any, limit: float, *args: Any) -> Any:
        if waited or asyncio.current_task() is not task():
            return await wait(call, STEP_TIMEOUT, *args)
        waited.append(call)
        await wait_for(on_its_way)
        return await wait(call, limit, *args)

    monkeypatch.setattr(coalescing._RedisCall, 'wait', waiting)


class Beats:
    """The waits of a heartbeat between refreshes (`hooks.beat_wait`), each held until the test lets it go."""

    def __init__(self, process: Process) -> None:
        self.held: list[asyncio.Event] = []
        process.hooks.beat_wait = self.wait

    async def wait(self, flight: Any, seconds: float) -> None:
        event = asyncio.Event()
        self.held.append(event)
        await event.wait()

    async def holding(self) -> None:
        await wait_until(lambda: len(self.held) == 1)

    def release(self) -> None:
        held, self.held = self.held, []
        for event in held:
            event.set()


@pytest.mark.asyncio
@pytest.mark.parametrize('closes', [False, True])
async def test_heartbeat_sends_a_refresh_only_once_the_last_one_returned(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, closes: bool, coalescing_state: Any
) -> None:
    # A beat every 50ms on the clock of the test, which stands still: a refresh is waited for until the next beat, 50ms
    # and more of real time, and not after that. That time runs for the first refresh once it is on its way, in its
    # worker thread or its task, so that a thread slow to start on a loaded machine does not have it given up on before;
    # every other call may take as long as a step.
    monkeypatch.setattr(coalescing, '_REDIS_LEASE', 0.15)
    every_script_loaded(shared)  # each refresh is one call of the adapter
    handler = Handler('async')
    (a,) = processes(shared, handler, count=1)
    Clock().install(a.wrapper)
    beats = Beats(a)
    unblock = threading.Event()
    returned, on_its_way = asyncio.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()
    beating: list[Any] = []
    first_wait_limited_once_on_its_way(monkeypatch, lambda: beating[0] if beating else None, on_its_way)

    def around(original: Any, *args: Any, **kwargs: Any) -> Any:
        # The first refresh is on its way until the test unblocks it. Given up on meanwhile, it then sends nothing.
        first = len(calls) == 1
        if a.ops.sync:
            try:
                if first:
                    loop.call_soon_threadsafe(on_its_way.set)
                    assert unblock.wait(STEP_TIMEOUT)
                return original(*args, **kwargs)
            finally:
                if first:
                    loop.call_soon_threadsafe(returned.set)

        async def run() -> Any:
            try:
                if first:
                    on_its_way.set()
                    await loop.run_in_executor(None, unblock.wait, STEP_TIMEOUT)
                return await original(*args, **kwargs)
            finally:
                if first:
                    returned.set()

        return run()

    calls = wrap(a, 'refresh', around)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    heartbeat = flight_of(a).heartbeat
    beating.append(heartbeat.task)
    await beats.holding()
    beats.release()
    await wait_until(lambda: len(calls) == 1)
    await beats.holding()  # given up on at the next beat, it has not returned
    assert a.sent('refresh') == ['deadline'] and heartbeat.state.calls
    if closes:
        handler.gates['a1'].open()  # the flight closes: the refresh that runs returns, and no other is sent
        await ended(a1)
        unblock.set()
        await wait_for(returned)
        await wait_for_abandoned_tasks()
        assert len(calls) == 1
        return
    beats.release()
    await beats.holding()
    assert len(calls) == 1  # that beat sent nothing
    unblock.set()
    await wait_for(returned)
    await wait_until(lambda: not heartbeat.state.calls)
    beats.release()
    await wait_until(lambda: len(calls) == 2)
    await beats.holding()
    assert a.sent('refresh') == ['deadline', 'value']
    handler.gates['a1'].open()
    await ended(a1)


@pytest.mark.asyncio
@pytest.mark.parametrize('deadline_passed', [False, True])
async def test_response_goes_out_once_finish_replied_and_publish_then_has_a_time_limit_of_its_own(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, deadline_passed: bool, coalescing_state: Any
) -> None:
    handler = Handler('async')
    a, b = processes(shared, handler, wait_timeout=1)
    clock = Clock().install(a.wrapper)
    limits: list[float] = []
    wait = coalescing._RedisCall.wait

    async def recording(call: Any, limit: float, *args: Any) -> Any:
        limits.append(limit)
        return await wait(call, limit, *args)

    monkeypatch.setattr(coalescing._RedisCall, 'wait', recording)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    b1 = await following(b, 'b1')

    def finish(original: Any, *args: Any, **kwargs: Any) -> Any:
        # FINISH takes all of its time limit but 10ms, on the clock of the test: PUBLISH has one of its own.
        if a.ops.sync:
            result = original(*args, **kwargs)
            clock.advance(STEP_TIMEOUT - 0.01, wake=False)
            return result

        async def run() -> Any:
            result = await original(*args, **kwargs)
            clock.advance(STEP_TIMEOUT - 0.01, wake=False)
            return result

        return run()

    wrap(a, 'finish', finish)
    publish = a.hold('publish')
    if deadline_passed:
        clock.advance(2, wake=False)  # the steps that end a generation have time limits of their own
    limits.clear()
    handler.gates['a1'].open()
    await ended(a1)  # FINISH closed the generation: the response goes out before PUBLISH
    assert a1.result().json() == {'ran': 'a1'}
    assert a.replies == [('claim', 'owner'), ('finish', 'value')]
    await wait_for(publish.entered)
    assert limits == [pytest.approx(STEP_TIMEOUT)] * 2
    assert await poll_once(b) == 'closed'  # b1 joined before it closed: it waits for the outcome
    publish.open()
    await wait_for_abandoned_tasks()
    assert a.sent('publish') == ['value']
    b.polls.auto = True
    assert await poll_once(b) == 'ready'
    await ended(b1)
    assert handler.calls == ['a1'] and b1.result().json() == {'ran': 'a1'}


@pytest.mark.asyncio
@pytest.mark.parametrize('fails', ['timeout', 'error'])
async def test_publish_that_fails_releases_the_generation_and_its_followers_run_the_endpoint(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, fails: str, coalescing_state: Any
) -> None:
    handler = Handler('async')
    a, b = processes(shared, handler)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    b1 = await following(b, 'b1')
    publish = a.hold('publish')
    if fails == 'timeout':
        monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 0.05)  # for PUBLISH, which the test holds that long
        a.on_reply('publish', 'timeout', partial(monkeypatch.setattr, coalescing, '_REDIS_OP_TIMEOUT', STEP_TIMEOUT))
    else:
        wrap(a, 'publish', lambda original, *args, **kwargs: raising(a, ConnectionError('gone')))
    handler.gates['a1'].open()
    await ended(a1)
    assert a1.result().json() == {'ran': 'a1'}
    await wait_for(publish.entered)
    if fails == 'timeout':
        await wait_until(lambda: a.sent('publish') == ['timeout'])
    publish.open()
    await wait_for_abandoned_tasks()
    # The outcome is not known to be written: RELEASE takes the mark that FINISH left, and b1 claims again.
    assert a.replies == [('claim', 'owner'), ('finish', 'value'), ('publish', fails), ('release', 'value')]
    b.polls.auto = True
    assert await poll_once(b) == 'lost'
    await ended(b1)
    assert handler.calls == ['a1', 'b1'] and b1.result().json() == {'ran': 'b1'}
    assert b.sent('claim') == ['follower', 'owner']


def raising(process: Process, error: BaseException) -> Any:
    """What an operation of `process` that raises `error` returns: sync, or async, as its adapter is."""
    if process.ops.sync:
        raise error

    async def fail() -> Any:
        raise error

    return fail()


@pytest.mark.asyncio
async def test_open_breaker_holds_back_claims_and_polls_but_not_what_an_owner_sends(
    shared: Shared, coalescing_state: Any
) -> None:
    handler = Handler('async')
    a, b = processes(shared, handler)
    beats = Beats(a)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    b1 = await following(b, 'b1')
    for process in (a, b):
        process.ops.breaker.done(process.ops.breaker.admit(), 'failed', 'error')
    other = await asyncio.wait_for(named('a2', a.send('/r?other')), STEP_TIMEOUT)  # within the process only
    assert other.json() == {'ran': 'a2'}
    await beats.holding()
    beats.release()
    await wait_until(lambda: a.sent('refresh') == ['value'])
    handler.gates['a1'].open()
    await ended(a1)
    await wait_for_abandoned_tasks()
    assert a.replies == [
        ('claim', 'owner'),
        ('claim', 'open'),
        ('refresh', 'value'),
        ('finish', 'value'),
        ('publish', 'value'),
    ]
    b.polls.release()
    await ended(b1)  # its poll is held back too: it runs the endpoint within its process
    assert b.sent('poll') == ['open'] and b1.result().json() == {'ran': 'b1'}


@pytest.mark.asyncio
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_owner_reply_that_comes_with_a_cancellation_goes_to_the_next_driver(
    shared: Shared, source: str, coalescing_state: Any
) -> None:
    handler = Handler('async')
    cancel = NAMED_CANCEL_SOURCES[source]()
    (a,) = processes(shared, handler, count=1)
    a.install(cancel)
    watch = Watch(a.wrapper)
    claim = a.hold_reply('claim')
    a1 = named('a1', a.send())
    await wait_for(claim.entered)
    a2 = named('a2', a.send())
    await watch.joined_by('a2')
    cancel.cancel('a1', a1)
    await cancel.issued('a1')
    claim.open()
    await ended(a1, a2)
    await cancel.ended_cancelled(a1)
    assert handler.calls == ['a2'] and a2.result().json() == {'ran': 'a2'}
    assert a.replies == [('claim', 'owner'), ('finish', 'value')]


@pytest.mark.asyncio
@pytest.mark.parametrize('held', ['reply', 'command'])
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_poll_reply_that_comes_with_a_cancellation_is_applied_before_the_drive_role_is_handed_on(
    shared: Shared, source: str, held: str, coalescing_state: Any
) -> None:
    # The poll was sent when the cancellation came, and its reply is applied; or it was not sent yet, and is not sent:
    # the request that takes the drive role over polls itself.
    handler = Handler('async')
    cancel = TWO_SOURCES[source]()
    a, b = processes(shared, handler)
    b.install(cancel)
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    b1 = await following(b, 'b1')
    b2 = named('b2', b.send())
    await watch_b.joined_by('b2')
    poll = b.hold_reply('poll') if held == 'reply' else b.hold('poll')
    b.polls.release()
    await wait_for(poll.entered)
    cancel.cancel('b1', b1)
    await cancel.issued('b1')
    poll.open()
    await ended(b1)
    await cancel.ended_cancelled(b1)
    if held == 'reply':
        assert watch_b.joined['b2'].confirmed is not None  # the pending reply confirmed b2, which took over
        assert b.sent('poll') == ['pending']
    else:
        assert watch_b.joined['b2'].confirmed is None and b.sent('poll') == ['stopped']
        b.polls.release()
        await wait_until(lambda: watch_b.joined['b2'].confirmed is not None)  # b2's own poll confirmed it
    await b.polls.holding()
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    b.polls.release()
    await ended(b2)
    assert b2.result().json() == {'ran': 'a1'} and b.sent('claim') == ['follower']


@pytest.mark.asyncio
async def test_request_that_joined_while_a_poll_was_on_its_way_is_confirmed_by_the_next_one(
    shared: Shared, coalescing_state: Any
) -> None:
    handler = Handler('async')
    a, b = processes(shared, handler)
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    b1 = await following(b, 'b1')
    poll = b.hold('poll')
    b.polls.release()
    await wait_for(poll.entered)
    b2 = named('b2', b.send())
    await watch_b.joined_by('b2')
    poll.open()
    await b.polls.holding()
    assert b.sent('poll') == ['pending'] and watch_b.joined['b2'].confirmed is None
    b.polls.release()
    await wait_until(lambda: b.sent('poll') == ['pending', 'pending'])
    assert watch_b.joined['b2'].confirmed is not None
    await b.polls.holding()
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    b.polls.release()
    await ended(b1, b2)
    assert [task.result().json() for task in (b1, b2)] == [{'ran': 'a1'}] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize('raises', [False, True])
@pytest.mark.parametrize('held', ['reply', 'command'])
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_driver_cancelled_while_its_generation_ends_hands_the_response_out_first(
    shared: Shared, source: str, held: str, raises: bool, coalescing_state: Any
) -> None:
    # FINISH was sent when the cancellation came, and its reply is applied; or it was not sent yet, and is not sent:
    # the generation is released, and the processes that joined it run the endpoint themselves.
    handler = Handler('async')
    cancel = TWO_SOURCES[source]()
    a, b = processes(shared, handler)
    a.install(cancel)
    watch = Watch(a.wrapper)
    if raises:
        handler.raises['a1'] = HTTPException(418)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    a2 = named('a2', a.send())
    await watch.joined_by('a2')
    b1 = await following(b, 'b1')
    finish = a.hold_reply('finish') if held == 'reply' else a.hold('finish')
    handler.gates['a1'].open()
    await wait_for(finish.entered)
    cancel.cancel('a1', a1)
    await cancel.issued('a1')
    finish.open()
    await ended(a1, a2)
    await cancel.ended_cancelled(a1)
    assert a2.result().json() == ({'ran': 'a2'} if raises else {'ran': 'a1'})
    await wait_for_abandoned_tasks()
    b.polls.release()
    await ended(b1)
    if held == 'reply':
        assert a.sent('finish') == ['value'] and a.sent('publish') == ['value'] and a.sent('release') == []
        assert b1.result().json() == ({'ran': 'b1'} if raises else {'ran': 'a1'})
    else:
        assert a.sent('finish') == ['stopped'] and a.sent('publish') == [] and a.sent('release') == ['value']
        assert b1.result().json() == {'ran': 'b1'}
    assert sorted(handler.calls) == (['a1', 'a2', 'b1'] if raises else ['a1', 'b1'] if held == 'command' else ['a1'])


@pytest.mark.asyncio
async def test_claim_beside_an_active_claim_that_idemptx_did_not_write_runs_within_the_process(
    shared: Shared, coalescing_state: Any
) -> None:
    handler = Handler('async')
    a, b = processes(shared, handler)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    (active,) = (name for name in shared.admin.keys(f'{shared.prefix}coalesce:*:active'))
    value = shared.admin.get(active)
    shared.admin.set(active, 'not what idemptx writes', keepttl=True)
    b1 = await asyncio.wait_for(named('b1', b.send()), STEP_TIMEOUT)
    assert b1.json() == {'ran': 'b1'} and b.sent('claim') == ['malformed']
    shared.admin.set(active, value, keepttl=True)
    b2 = await following(b, 'b2')
    shared.admin.set(active, 'not what idemptx writes', keepttl=True)
    b.polls.release()
    await ended(b2)
    assert b2.result().json() == {'ran': 'b2'} and b.sent('poll') == ['malformed']
    assert b.ops.breaker.state == 'closed'
    shared.admin.set(active, value, keepttl=True)
    handler.gates['a1'].open()
    await ended(a1)


@pytest.mark.asyncio
async def test_follower_whose_poll_fails_runs_the_endpoint_within_its_process(
    shared: Shared, coalescing_state: Any
) -> None:
    handler = Handler('async')
    a, b = processes(shared, handler)
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    b1 = await following(b, 'b1')
    b2 = named('b2', b.send())
    await watch_b.joined_by('b2')
    wrap(b, 'poll', lambda original, *args, **kwargs: (_ for _ in ()).throw(ConnectionError('gone')))
    b.polls.release()
    await ended(b1, b2)
    assert b.sent('poll') == ['error'] and handler.calls == ['a1', 'b1']
    assert [task.result().json() for task in (b1, b2)] == [{'ran': 'b1'}] * 2
    handler.gates['a1'].open()
    await ended(a1)


@pytest.mark.asyncio
async def test_follower_polls_on_its_own_while_the_generation_runs(shared: Shared, coalescing_state: Any) -> None:
    handler = Handler('async')
    a, b = processes(shared, handler)
    b.hooks.poll_wait = coalescing._sleep  # the waits of production: a few milliseconds each
    a1 = await leading(handler, a, 'a1', check_owner=False)
    b1 = named('b1', b.send())
    await wait_until(lambda: 'pending' in b.sent('poll'))
    handler.gates['a1'].open()
    await ended(a1, b1)
    assert b1.result().json() == {'ran': 'a1'}


@pytest.mark.asyncio
async def test_hook_that_fails_as_a_request_starts_to_drive_hands_the_role_on(
    shared: Shared, coalescing_state: Any
) -> None:
    handler = Handler('async')
    (a,) = processes(shared, handler, count=1)

    def on_drive(flight: Any, req: Any) -> None:
        raise RuntimeError('a hook failed')

    a.hooks.on_drive = on_drive
    with pytest.raises(RuntimeError, match='a hook failed'):
        await named('a1', a.send())
    assert handler.calls == [] and a.replies == []


# ------------------------------------------------------------------------------------------------ faults of the network


@pytest_asyncio.fixture(params=REDIS_KINDS)
async def real(request: pytest.FixtureRequest, coalescing_state: Any) -> Any:
    made = Shared.of(request, request.param)
    try:
        with RedisFaultProxy(made.url) as proxy:
            made.proxy = proxy
            for name, script in _SCRIPTS.items():  # so that each operation is one command, EVALSHA
                made.admin.script_load(script)
            yield made
            await stop_requests(coalescing_state)
    finally:
        await made.close()


def through_proxy(shared: Shared, *, retries: bool = False, socket_timeout: float = 0.3) -> Any:
    """A backend on a client of the proxy, with its time limits and retries set, not left to redis-py's defaults."""
    retry = (redis.asyncio.retry.Retry if shared.is_async else redis.retry.Retry)(NoBackoff(), 1 if retries else 0)
    return shared.backend(
        url=shared.proxy.url,
        socket_timeout=socket_timeout,
        socket_connect_timeout=socket_timeout,
        retry_on_timeout=retries,
        retry=retry,
    )


def is_script(name: str) -> Any:
    """What matches EVALSHA of the script of operation `name`: the command with which that operation takes effect."""
    sha = _SHAS[name].encode()
    return lambda command: command[0].upper() == b'EVALSHA' and command[1] == sha


def key_kind(key: bytes) -> str:
    """What a coalescing key is: 'active', 'joined', 'gen' or 'result'."""
    return key.partition(b'}:')[2].split(b':')[0].decode()


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['refuse', 'blackhole'])
async def test_redis_that_cannot_be_reached_is_left_out_and_requests_are_coalesced_within_each_process(
    real: Shared, monkeypatch: pytest.MonkeyPatch, fault: str, coalescing_state: Any
) -> None:
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 0.1)  # the default, which a request may wait for
    handler = Handler('async')
    a = Process(real, handler.endpoint(), backend=through_proxy(real))
    watch = Watch(a.wrapper)
    getattr(real.proxy, fault)()
    first = await asyncio.wait_for(named('a1', a.send()), STEP_TIMEOUT)
    assert first.json() == {'ran': 'a1'}
    assert a.replies == [('claim', 'error' if fault == 'refuse' else 'timeout')]
    assert a.ops.breaker.state == 'open'
    a2 = await leading(handler, a, 'a2', check_owner=False)
    a3 = named('a3', a.send())
    await watch.joined_by('a3')
    handler.gates['a2'].open()
    await ended(a2, a3)
    assert handler.calls == ['a1', 'a2'] and a3.result().json() == {'ran': 'a2'}
    assert a.sent('claim') == [a.replies[0][1], 'open']
    if a.ops.sync:
        assert coalescing._coalesce_limiter().borrowed_tokens <= 1  # the claim that may still wait for its socket
    await wait_for_abandoned_tasks()  # until its socket times out
    real.proxy.forward()


@pytest.mark.asyncio
async def test_owner_whose_redis_fails_before_its_generation_ends_still_answers_its_requests(
    real: Shared, monkeypatch: pytest.MonkeyPatch, coalescing_state: Any
) -> None:
    monkeypatch.setattr(_coalescing, '_REDIS_LEASE', 0.3)  # the claim that is left behind expires soon
    handler = Handler('async')
    a = Process(real, handler.endpoint(), backend=through_proxy(real))
    b = Process(real, handler.endpoint())
    b.hooks.poll_wait = coalescing._sleep
    watch = Watch(a.wrapper)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    a2 = named('a2', a.send())
    await watch.joined_by('a2')
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 0.1)
    real.proxy.blackhole()
    handler.gates['a1'].open()
    await ended(a1, a2)
    assert [task.result().json() for task in (a1, a2)] == [{'ran': 'a1'}] * 2
    assert a.sent('finish') == ['timeout']
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', STEP_TIMEOUT)
    b1 = await asyncio.wait_for(named('b1', b.send()), STEP_TIMEOUT)  # the claim expires, and b1 claims anew
    assert b1.json() == {'ran': 'b1'} and b.sent('claim')[-1] == 'owner'
    await wait_for_abandoned_tasks()
    real.proxy.forward()


@pytest.mark.asyncio
@pytest.mark.parametrize('retries', [False, True])
async def test_claim_whose_owner_reply_comes_late_is_released_once(
    real: Shared, monkeypatch: pytest.MonkeyPatch, retries: bool, coalescing_state: Any
) -> None:
    handler = Handler('async')
    a = Process(real, handler.endpoint(), backend=through_proxy(real, retries=retries))
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 0.1)
    held = real.proxy.hold_reply(is_script('claim'))
    response = await asyncio.wait_for(named('a1', a.send()), STEP_TIMEOUT)
    assert response.json() == {'ran': 'a1'} and a.replies == [('claim', 'timeout')]
    assert held.wait()  # the claim ran: this process owns a generation that it gave up on
    assert sorted(real.keys()) == ['active', 'gen']
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', STEP_TIMEOUT)
    held.release()
    await wait_until(lambda: a.sent('release') == ['value'])
    await wait_for_abandoned_tasks()
    assert a.sent('release') == ['value'] and sorted(real.keys()) == ['gen']


@pytest.mark.asyncio
async def test_claim_whose_reply_is_lost_expires_with_its_lease(
    real: Shared, monkeypatch: pytest.MonkeyPatch, coalescing_state: Any
) -> None:
    monkeypatch.setattr(_coalescing, '_REDIS_LEASE', 0.3)
    monkeypatch.setattr(coalescing, '_REAP_AFTER', 0.05)
    handler = Handler('async')
    a = Process(real, handler.endpoint(), backend=through_proxy(real, socket_timeout=STEP_TIMEOUT))
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 0.1)
    lost = real.proxy.lose_reply(is_script('claim'), close=False)
    response = await asyncio.wait_for(named('a1', a.send()), STEP_TIMEOUT)
    assert response.json() == {'ran': 'a1'} and a.replies == [('claim', 'timeout')]
    assert lost.wait()
    (_, ttl) = real.keys()['active']
    assert 0 < ttl <= 300
    await wait_until(lambda: 'active' not in real.keys())
    if not a.ops.sync:
        await wait_for_abandoned_tasks()  # asked to stop once _REAP_AFTER passed
    real.proxy.refuse()  # the sync call waits for its socket until it is closed
    await wait_for_abandoned_tasks()
    real.proxy.accept()


# ----------------------------------------------------------------------------------------------- the end of a heartbeat


@pytest.mark.asyncio
async def test_heartbeat_ends_once_its_claim_is_lost(
    shared: Shared, caplog: pytest.LogCaptureFixture, coalescing_state: Any
) -> None:
    handler = Handler('async')
    (a,) = processes(shared, handler, count=1)
    beats = Beats(a)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    heartbeat = flight_of(a).heartbeat
    (active,) = shared.admin.keys(f'{shared.prefix}coalesce:*:active')
    shared.admin.delete(active)
    await beats.holding()
    with caplog.at_level(logging.DEBUG, logger='idemptx.coalescing'):
        beats.release()
        await asyncio.wait_for(heartbeat.task, STEP_TIMEOUT)
    assert a.sent('refresh') == ['value'] and beats.held == []
    assert any('the claim of a generation in Redis was lost' in record.getMessage() for record in caplog.records)
    handler.gates['a1'].open()
    await ended(a1)
    assert a1.result().json() == {'ran': 'a1'} and a.sent('finish') == ['value']  # -1: nothing more is sent
    assert a.sent('release') == []


@pytest.mark.asyncio
async def test_heartbeat_that_goes_on_once_its_flight_closed_sends_nothing(
    shared: Shared, coalescing_state: Any
) -> None:
    handler = Handler('async')
    (a,) = processes(shared, handler, count=1)

    async def swallowing(flight: Any, seconds: float) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            pass  # a wait that does not give in to being stopped

    a.hooks.beat_wait = swallowing
    refreshes = wrap(a, 'refresh', lambda original, *args, **kwargs: original(*args, **kwargs))
    a1 = await leading(handler, a, 'a1', check_owner=False)
    heartbeat = flight_of(a).heartbeat
    handler.gates['a1'].open()
    await ended(a1)
    await asyncio.wait_for(heartbeat.task, STEP_TIMEOUT)
    assert a.sent('refresh') == ['stopped'] and refreshes == []


@pytest.mark.asyncio
async def test_heartbeat_stopped_while_a_refresh_runs_ends_with_that_stop(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, coalescing_state: Any
) -> None:
    handler = Handler('async')
    (a,) = processes(shared, handler, count=1)
    beats = Beats(a)
    refresh = a.hold('refresh')
    a1 = await leading(handler, a, 'a1', check_owner=False)
    heartbeat = flight_of(a).heartbeat
    await beats.holding()
    beats.release()
    await wait_for(refresh.entered)
    # Let the shielded wait for this refresh run out while the call is still held. Its reaper runs later.
    (call,) = heartbeat.state.calls
    shielded = coalescing._wait_shielded
    loop = asyncio.get_running_loop()
    later = loop.call_later
    timers = []

    def schedule(delay: float, callback: Any, *args: Any, **kwargs: Any) -> Any:
        if callback == call._reap:
            timers.append((delay, callback))
            delay = 2 * STEP_TIMEOUT
        return later(delay, callback, *args, **kwargs)

    async def expire(task: Any, timeout: float | None = None) -> Any:
        return await shielded(task, 0 if task is call.work.task else timeout)

    monkeypatch.setattr(loop, 'call_later', schedule)
    monkeypatch.setattr(coalescing, '_wait_shielded', expire)
    try:
        handler.gates['a1'].open()
        await ended(a1)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(heartbeat.task, STEP_TIMEOUT)
        if shared.is_async:
            assert not call.work.task.done() and not call.work.state.stopped
            assert timers == [(coalescing._REAP_AFTER, call._reap)]
            timers[0][1]()
            assert call.work.state.stopped
    finally:
        refresh.open()
    await wait_for_abandoned_tasks()
    assert a.sent('refresh') == ['stopped']


@pytest.mark.asyncio
async def test_claim_whose_request_deadline_passed_before_it_was_sent_is_made_again_by_the_next_driver(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, coalescing_state: Any
) -> None:
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 100)  # on the test's clock, which moves while the claim waits
    handler = Handler('async')
    (a,) = processes(shared, handler, count=1, wait_timeout=10)
    clock = Clock().install(a.wrapper)
    watch = Watch(a.wrapper)
    claim = a.hold('claim')
    a1 = named('a1', a.send())
    await wait_for(claim.entered)
    clock.advance(5, wake=False)
    a2 = named('a2', a.send())
    await watch.joined_by('a2')
    clock.advance(6, wake=False)  # past a1's deadline, before a2's
    claim.open()
    await ended(a1, a2)
    assert a.sent('claim') == ['deadline', 'owner']  # a2 claimed with a token of its own
    assert sorted(handler.calls) == ['a1', 'a2'] and a2.result().json() == {'ran': 'a2'}


@pytest.mark.asyncio
async def test_reaper_of_a_call_that_ended_does_nothing() -> None:
    ops = Ops('async')
    call = coalescing._RedisCall(
        'claim',
        ops.answering(_Reply('owner')),
        'run',
        _OpBudget(1.0, None),
        sync=False,
        hooks=ops.hooks,
        on_late=None,
        parent=None,
    )
    assert await call.wait(STEP_TIMEOUT, 'timeout') == (_Reply('owner'), None)
    call._reap()  # its timer had fired as the task ended
    assert not call.work.state.stopped
    await ops.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_abandoned_hand_out_sends_nothing_to_redis_once_it_resumes(
    real: Shared, monkeypatch: pytest.MonkeyPatch, source: str, coalescing_state: Any
) -> None:
    monkeypatch.setattr(coalescing, '_CLEANUP_TIMEOUT', 0.05)
    handler = Handler('def')  # runs to its end once its request is cancelled: its response is handed out
    cancel = TWO_SOURCES[source]()
    a = Process(real, handler.endpoint(), backend=through_proxy(real, socket_timeout=STEP_TIMEOUT))
    a.install(cancel)
    watch = Watch(a.wrapper)
    stopped, resume = asyncio.Event(), asyncio.Event()

    async def stalls_until_resumed(flight: Any) -> None:
        if REQUEST_NAME.get() != 'a1':
            return
        try:
            await resume.wait()
        except asyncio.CancelledError:
            stopped.set()  # swallowed, as code that cleans up after a cancellation may
            await resume.wait()  # ends if it is cancelled again, as the event loop of a test that failed closes

    a.hooks.before_seal = stalls_until_resumed
    sent = {
        op: wrap(a, op, lambda original, *args, **kwargs: original(*args, **kwargs)) for op in ('finish', 'publish')
    }
    try:
        a1 = await leading(handler, a, 'a1', check_owner=False)
        a2 = named('a2', a.send())
        await watch.joined_by('a2')
        cancel.cancel('a1', a1)
        await cancel.issued('a1')
        handler.gates['a1'].open()
        await ended(a1)
        await cancel.ended_cancelled(a1)
        await wait_for(stopped)
        await ended(a2)
        assert a2.result().json() == {'ran': 'a2'}
        await wait_until(lambda: a.sent('release') == ['value'])  # the generation of a1 is given up
        a3 = await leading(handler, a, 'a3', check_owner=False)  # the next generation
        (active,) = real.admin.keys(f'{real.prefix}coalesce:*:active')
        claim, before = real.admin.get(active), len(real.proxy.commands)
    finally:
        resume.set()
    await wait_for_abandoned_tasks()
    assert sent == {'finish': [], 'publish': []} and a.sent('finish') == []  # its request was cancelled
    # What the client of a sent meanwhile: nothing. The server's own counts would have the commands of others in them, a
    # health check's PING say.
    assert real.proxy.commands[before:] == []
    assert real.admin.get(active) == claim
    handler.gates['a3'].open()
    await ended(a3)
    assert handler.calls == ['a1', 'a2', 'a3']


@pytest.mark.asyncio
@pytest.mark.parametrize('op', ['refresh', 'publish'])
async def test_refresh_or_publish_that_reaches_redis_late_leaves_the_next_generation_alone(
    real: Shared, monkeypatch: pytest.MonkeyPatch, op: str, coalescing_state: Any
) -> None:
    handler = Handler('async')
    a = Process(real, handler.endpoint(), backend=through_proxy(real, socket_timeout=STEP_TIMEOUT))
    b = Process(real, handler.endpoint())
    Clock().install(a.wrapper)
    beats = Beats(a)
    late = real.proxy.delay_command(is_script(op))  # on its way to Redis until the test lets it go
    if op == 'refresh':
        monkeypatch.setattr(_coalescing, '_REDIS_LEASE', 0.3)  # the claim runs out while its refresh is on its way
        a1 = await leading(handler, a, 'a1', check_owner=False)
        await beats.holding()
        monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 0.05)
        beats.release()
        await wait_until(lambda: a.sent('refresh') == ['timeout'])
        monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', STEP_TIMEOUT)
        await wait_until(lambda: 'active' not in real.keys())
        b1 = await leading(handler, b, 'b1', check_owner=False)  # the owner of the next generation
    else:
        a1 = await leading(handler, a, 'a1', check_owner=False)
        gate = handler.hold('b1')
        b1 = await following(b, 'b1')
        # PUBLISH, sent once the response went out, is given up on after 50ms; RELEASE has a time limit of its own.
        a.on_reply('finish', 'value', partial(monkeypatch.setattr, coalescing, '_REDIS_OP_TIMEOUT', 0.05))
        a.on_reply('publish', 'timeout', partial(monkeypatch.setattr, coalescing, '_REDIS_OP_TIMEOUT', STEP_TIMEOUT))
        handler.gates['a1'].open()
        await ended(a1)
        assert a1.result().json() == {'ran': 'a1'}
        await wait_until(lambda: a.sent('release') == ['value'])  # the outcome is not known to be written: released
        assert a.sent('publish') == ['timeout']
        b.polls.release()
        await wait_for(gate.entered)  # b1 found the generation lost, and claimed the next one
    assert b.sent('claim')[-1] == 'owner' and not late.seen.is_set()
    await wait_until(lambda: late.command is not None)  # held by the proxy, as late.wait() blocks the event loop
    (active,) = real.admin.keys(f'{real.prefix}coalesce:*:active')
    claim = real.admin.get(active)
    late.release()
    # Not its claim, nor its mark: nothing changed.
    assert late.wait()
    assert late.reply == (b'0' if op == 'refresh' else b'-1')
    assert real.admin.get(active) == claim and 0 < real.admin.pttl(active) <= _coalescing._REDIS_LEASE * 1000
    assert not [name for name in real.keys() if name.startswith('result:')]
    handler.gates['b1'].open()
    if op == 'refresh':
        handler.gates['a1'].open()
    await ended(a1, b1)
    assert sorted(handler.calls) == ['a1', 'b1'] and b1.result().json() == {'ran': 'b1'}


# -------------------------------------------------------------------------------------------- requests that arrive late


def late_process(real: Shared, a: Process, handler: Handler, where: str) -> Process:
    """Where the request that arrives once a's response went out is sent: to a itself, or to a process of its own."""
    late = a if where == 'same-process' else Process(real, handler.endpoint())
    late.polls.auto = False  # its polls wait until the test lets them go
    return late


async def ran_itself(late: Process, task: Any) -> None:
    """Lets the polls of `late` go on until its request `task` has ended."""
    late.polls.auto = True
    late.polls.release()
    await ended(task)


@pytest.mark.asyncio
@pytest.mark.parametrize('where', ['other-process', 'same-process'])
async def test_request_that_arrives_while_the_outcome_is_on_its_way_to_redis_never_gets_it(
    real: Shared, where: str, coalescing_state: Any
) -> None:
    # FINISH closed the generation before the response went out; PUBLISH, on its way to Redis, comes after.
    handler = Handler('async')
    a = Process(real, handler.endpoint(), backend=through_proxy(real, socket_timeout=STEP_TIMEOUT))
    b = Process(real, handler.endpoint())
    late = late_process(real, a, handler, where)
    published = real.proxy.delay_command(is_script('publish'))
    a1 = await leading(handler, a, 'a1', check_owner=False)
    b1 = await following(b, 'b1')
    handler.gates['a1'].open()
    await ended(a1)
    assert a1.result().json() == {'ran': 'a1'} and a.sent('finish') == ['value']
    (mark,) = (value for name, (value, _) in real.keys().items() if name.startswith('result:'))
    assert sorted(name.partition(':')[0] for name in real.keys()) == ['gen', 'result'] and not mark.startswith('{')
    c1 = await asyncio.wait_for(named('c1', late.send()), STEP_TIMEOUT)
    assert c1.json() == {'ran': 'c1'} and late.sent('claim')[-1] == 'owner'  # the next generation
    assert not published.seen.is_set()
    published.release()
    await wait_for_abandoned_tasks()
    assert a.sent('publish') == ['value']  # for b1, which joined before the generation closed
    b.polls.release()
    await ended(b1)
    assert b1.result().json() == {'ran': 'a1'} and handler.calls == ['a1', 'c1']


@pytest.mark.asyncio
@pytest.mark.parametrize('where', ['other-process', 'same-process'])
async def test_request_that_joins_a_generation_whose_finish_was_given_up_on_never_gets_its_outcome(
    real: Shared, monkeypatch: pytest.MonkeyPatch, where: str, coalescing_state: Any
) -> None:
    # FINISH and the RELEASE sent once it was given up on are both on their way to Redis: the generation may still be
    # joined, once its response went out, but nothing ever writes an outcome for it.
    handler = Handler('async')
    a = Process(real, handler.endpoint(), backend=through_proxy(real, socket_timeout=STEP_TIMEOUT))
    b = Process(real, handler.endpoint())
    late = late_process(real, a, handler, where)
    finished = real.proxy.delay_command(is_script('finish'))
    released = real.proxy.delay_command(is_script('release'))
    a1 = await leading(handler, a, 'a1', check_owner=False)
    b1 = await following(b, 'b1')
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 0.05)  # FINISH is given up on after 50ms
    a.on_reply('finish', 'timeout', partial(monkeypatch.setattr, coalescing, '_REDIS_OP_TIMEOUT', STEP_TIMEOUT))
    handler.gates['a1'].open()
    await ended(a1)
    assert a1.result().json() == {'ran': 'a1'} and a.sent('finish') == ['timeout']
    c1 = named('c1', late.send())
    await late.polls.holding()
    assert late.sent('claim')[-1] == 'follower'  # the generation of a1, which a1's FINISH has not closed yet
    # Fault.wait() blocks the event loop: each command must be held by the proxy already, not still on its way from an
    # async adapter, which could not send it meanwhile.
    await wait_until(lambda: finished.command is not None and released.command is not None)
    finished.release()
    assert finished.wait()
    released.release()
    assert released.wait()
    await wait_for_abandoned_tasks()
    assert a.sent('publish') == [] and not [name for name in real.keys() if name.startswith('result:')]
    await ran_itself(late, c1)
    assert c1.result().json() == {'ran': 'c1'} and late.sent('poll')[-1] == 'lost'
    await ran_itself(b, b1)
    assert b1.result().json() == {'ran': 'b1'} and sorted(handler.calls) == ['a1', 'b1', 'c1']


@pytest.mark.asyncio
@pytest.mark.parametrize('where', ['other-process', 'same-process'])
async def test_request_that_joins_a_generation_that_the_acl_kept_from_closing_never_gets_its_outcome(
    real: Shared, where: str, coalescing_state: Any
) -> None:
    # A user that may not run DEL: FINISH fails before it writes anything, and so does the RELEASE after it. The
    # generation stays open until its lease runs out, and has no outcome to read.
    rules = tuple(rule for rule in COALESCE_ACL_RULES if rule != '+del')
    with redis_acl_user(real.url, f'~{real.prefix}*', *with_select(real.url, rules)) as user_url:
        handler = Handler('async')
        a = Process(real, handler.endpoint(), backend=real.backend(url=user_url))
        b = Process(real, handler.endpoint())
        late = late_process(real, a, handler, where)
        a1 = await leading(handler, a, 'a1', check_owner=False)
        b1 = await following(b, 'b1')
        handler.gates['a1'].open()
        await ended(a1)
        await wait_for_abandoned_tasks()
        assert a1.result().json() == {'ran': 'a1'}
        assert a.replies == [('claim', 'owner'), ('finish', 'error'), ('release', 'error')]
        assert a.ops.breaker.state == 'closed'  # what ends a generation does not open it
        assert sorted(real.keys()) == ['active', 'gen', 'joined']
        c1 = named('c1', late.send())
        await late.polls.holding()
        assert late.sent('claim')[-1] == 'follower'
        assert await poll_once(late) == 'pending' and sorted(real.keys()) == ['active', 'gen', 'joined']
        for name in real.admin.keys(f'{real.prefix}coalesce:*'):  # the lease runs out
            if key_kind(name) in ('active', 'joined'):
                real.admin.delete(name)
        await ran_itself(late, c1)
        assert c1.result().json() == {'ran': 'c1'} and late.sent('poll')[-1] == 'lost'

        if where == 'same-process':
            # b1 follows c1. Reduce the remaining lease before POLL so an accidental renewal is observable even
            # when CLAIM and POLL run in the same millisecond. Only the test may move this expiry.
            (active,) = (key for key in real.admin.keys(f'{real.prefix}coalesce:*') if key_kind(key) == 'active')
            expiries = []

            def before_poll() -> None:
                assert real.admin.pexpire(active, 1500)
                expiries.append(real.admin.execute_command('PEXPIRETIME', active))

            def after_poll() -> None:
                expiries.append(real.admin.execute_command('PEXPIRETIME', active))
                for name in real.admin.keys(f'{real.prefix}coalesce:*'):
                    if key_kind(name) in ('active', 'joined'):
                        real.admin.delete(name)

            b.on_reply('claim', 'follower', before_poll)
            b.on_reply('poll', 'pending', after_poll)
        await ran_itself(b, b1)
        assert b1.result().json() == {'ran': 'b1'} and sorted(handler.calls) == ['a1', 'b1', 'c1']
        if where == 'same-process':
            assert len(expiries) == 2 and expiries[0] > 0 and expiries[0] == expiries[1]
            assert b.sent('poll') == ['lost', 'pending', 'lost']
            assert b.sent('claim') == ['follower', 'follower', 'owner']
        else:
            assert b.sent('poll') == ['lost'] and b.sent('claim') == ['follower', 'owner']
        await wait_for_abandoned_tasks()


@pytest.mark.asyncio
@pytest.mark.parametrize('where', ['other-process', 'same-process'])
async def test_claim_that_reaches_redis_once_its_pool_was_reset_never_opens_again_a_generation_that_closed(
    real: Shared, where: str, coalescing_state: Any
) -> None:
    # The claim of process b is on its way to Redis, held, while a runs generation G, c joins it, and both get G's
    # response. Then b's connection pool is reset, as an app that rebuilds its clients may, with the claim still out,
    # and the claim reaches Redis once G has closed. A script runs whole, with no other command between its own: it
    # starts G + 1, which nobody runs, never G again, and a request that arrives from then on never gets G's response.
    handler = Handler('async')
    a = Process(real, handler.endpoint())
    # A sync client whose pool is reset does not always wake the thread that waits for a reply on it: the thread then
    # waits until its socket times out, after a second.
    b = Process(real, handler.endpoint(), backend=through_proxy(real, socket_timeout=1.0))
    c = Process(real, handler.endpoint())
    late = late_process(real, a, handler, where)
    held = real.proxy.delay_command(is_script('claim'))
    b1 = named('b1', b.send())
    await wait_until(lambda: held.command is not None)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    c1 = await following(c, 'c1')
    handler.gates['a1'].open()
    await ended(a1)
    await wait_until(lambda: a.sent('publish') == ['value'])  # not wait_for_abandoned_tasks: b's claim is still out
    await ran_itself(c, c1)
    assert a1.result().json() == c1.result().json() == {'ran': 'a1'} and c.sent('poll')[-1] == 'ready'
    (gen,) = (name.partition(':')[2] for name in real.keys() if name.startswith('result:'))
    assert sorted(real.keys()) == ['gen', f'result:{gen}']
    pool = b.backend.redis.connection_pool
    if b.ops.sync:
        pool.disconnect()
    else:
        await pool.disconnect()
    held.release()
    await ended(b1)
    assert b1.result().json() == {'ran': 'b1'} and b.replies == [('claim', 'error')]
    await wait_until(lambda: 'active' in real.keys())  # the claim did run, late
    assert real.keys()['active'][0].startswith(f'{int(gen) + 1}.')
    d1 = named('d1', late.send())
    await late.polls.holding()
    assert late.sent('claim')[-1] == 'follower'  # of G + 1, whose owner does not know that it owns it
    assert await poll_once(late) == 'pending'
    for name in real.admin.keys(f'{real.prefix}coalesce:*'):  # its lease runs out
        if key_kind(name) in ('active', 'joined'):
            real.admin.delete(name)
    await ran_itself(late, d1)
    assert d1.result().json() == {'ran': 'd1'} and late.sent('poll')[-1] == 'lost'
    assert sorted(handler.calls) == ['a1', 'b1', 'd1']
    await wait_for_abandoned_tasks()


def script_sent(shared: Shared, name: str) -> tuple[int, int]:
    """How many times the proxy got EVALSHA of the script of operation `name`, and SCRIPT LOAD of it."""
    with shared.proxy.lock:
        commands = list(shared.proxy.commands)
    run = sum(1 for command in commands if is_script(name)(command))
    loaded = sum(1 for command in commands if is_script_load(name)(command))
    return run, loaded


@pytest.mark.asyncio
@pytest.mark.parametrize('cause', ['timeout', *TWO_SOURCES])
async def test_claim_given_up_on_while_redis_answers_that_it_lost_the_script_sends_nothing_more(
    real: Shared, monkeypatch: pytest.MonkeyPatch, cause: str, coalescing_state: Any
) -> None:
    # Redis lost its scripts (it restarted, or they were flushed): EVALSHA of the claim comes back NOSCRIPT, held by the
    # proxy until the request gave up on the claim, after its time limit, whether the request was cancelled meanwhile
    # or not. The adapter then sends neither SCRIPT LOAD nor EVALSHA again.
    monkeypatch.setattr(coalescing, '_REAP_AFTER', STEP_TIMEOUT)  # the async call is not stopped before it replies
    handler = Handler('async')
    a = Process(real, handler.endpoint(), backend=through_proxy(real, socket_timeout=STEP_TIMEOUT))
    source = None if cause == 'timeout' else TWO_SOURCES[cause]()
    if source is not None:
        a.install(source)
    real.admin.script_flush()  # this affects the whole server: each script is loaded again the next time it runs
    noscript = real.proxy.hold_reply(is_script('claim'))
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 0.1)
    a1 = named('a1', a.send())
    await wait_until(noscript.replied.is_set)
    if source is None:
        await ended(a1)
        assert a1.result().json() == {'ran': 'a1'}
    else:
        await cancelled(source, 'a1', a1)
        assert handler.calls == []
    assert a.replies == [('claim', 'timeout')] and noscript.reply.startswith(b'NOSCRIPT')
    noscript.release()
    await wait_for_abandoned_tasks()
    assert script_sent(real, 'claim') == (1, 0) and real.proxy.count('SCRIPT') == 0


def is_script_load(name: str) -> Any:
    """What matches SCRIPT LOAD of the script of operation `name`."""
    return lambda command: command[0].upper() == b'SCRIPT' and command[-1] == _SCRIPTS[name]


@pytest.mark.asyncio
@pytest.mark.parametrize('stop', ['noscript', 'script-load'])
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_claim_cancelled_while_redis_answers_that_it_lost_the_script_sends_nothing_more(
    real: Shared, monkeypatch: pytest.MonkeyPatch, source: str, stop: str, coalescing_state: Any
) -> None:
    # The request is cancelled while the reply to EVALSHA of its claim (NOSCRIPT), or to the SCRIPT LOAD that follows
    # it, is on its way back, well within the time limit of the claim, and that reply comes then: the adapter sends
    # nothing more, neither SCRIPT LOAD nor EVALSHA again, and the request ends cancelled without waiting for the limit.
    monkeypatch.setattr(coalescing, '_REAP_AFTER', STEP_TIMEOUT)
    handler = Handler('async')
    a = Process(real, handler.endpoint(), backend=through_proxy(real, socket_timeout=STEP_TIMEOUT))
    cancel = TWO_SOURCES[source]()
    a.install(cancel)
    budgets: list[Any] = []
    wrap(a, 'claim', lambda original, *args, **kwargs: (budgets.append(kwargs['budget']), original(*args, **kwargs))[1])
    real.admin.script_flush()  # this affects the whole server: each script is loaded again the next time it runs
    held = real.proxy.hold_reply(is_script('claim') if stop == 'noscript' else is_script_load('claim'))
    a1 = named('a1', a.send())
    await wait_until(held.replied.is_set)
    cancel.cancel('a1', a1)
    await cancel.issued('a1')
    await wait_until(lambda: budgets[0].stopped)  # the request took the cancellation: the claim sends nothing more
    held.release()
    await ended(a1)
    await cancel.ended_cancelled(a1)
    assert handler.calls == [] and a.replies == [('claim', 'stopped')]
    assert script_sent(real, 'claim') == ((1, 0) if stop == 'noscript' else (1, 1))
    assert real.proxy.count('SCRIPT') == (0 if stop == 'noscript' else 1)
    await wait_for_abandoned_tasks()
    assert script_sent(real, 'claim') == ((1, 0) if stop == 'noscript' else (1, 1)) and sorted(real.keys()) == []


@pytest.mark.asyncio
async def test_refresh_of_a_heartbeat_stopped_while_redis_answers_that_it_lost_the_script_sends_nothing_more(
    real: Shared, monkeypatch: pytest.MonkeyPatch, coalescing_state: Any
) -> None:
    # The flight closes while EVALSHA of its heartbeat's refresh comes back NOSCRIPT: the heartbeat, and the refresh
    # that it runs, are stopped, and the refresh sends neither SCRIPT LOAD nor EVALSHA again. FINISH, which nobody
    # stopped, loads its own script and runs it.
    monkeypatch.setattr(coalescing, '_REAP_AFTER', STEP_TIMEOUT)
    handler = Handler('async')
    a = Process(real, handler.endpoint(), backend=through_proxy(real, socket_timeout=STEP_TIMEOUT))
    beats = Beats(a)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    heartbeat = flight_of(a).heartbeat
    await beats.holding()
    real.admin.script_flush()
    noscript = real.proxy.hold_reply(is_script('refresh'))
    beats.release()
    await wait_until(noscript.replied.is_set)
    handler.gates['a1'].open()
    await ended(a1)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(heartbeat.task, STEP_TIMEOUT)
    assert a1.result().json() == {'ran': 'a1'} and a.sent('refresh') == ['stopped'] and a.sent('finish') == ['value']
    noscript.release()
    await wait_for_abandoned_tasks()
    assert script_sent(real, 'refresh') == (1, 0) and script_sent(real, 'finish') == (2, 1)


def command_name(args: Any) -> str:
    return str(args[0]).upper().split()[0]


class AfterReply:
    """
    Holds the client of a process right after Redis answered its `count`-th command, its reply in hand, until the test
    lets it go on (`go`): `answered` is set then. Records the name of each command that the client sends (`sent`), and
    sets `returned` once the call of the adapter that sent the command held has returned, in the worker thread of a sync
    one.
    """

    def __init__(self, process: Process, count: int) -> None:
        self.count = count
        self.sync = process.ops.sync
        self.loop = asyncio.get_running_loop()
        self.sent: list[str] = []
        self.answered = asyncio.Event()
        self.going = asyncio.Event()
        self.going_for_thread = threading.Event()
        self.returned = threading.Event()
        client = process.backend.redis
        self.actual = client.execute_command
        client.execute_command = self._execute_command if self.sync else self._async_execute_command
        wrap(process, 'claim', self._around)

    def go(self) -> None:
        self.going.set()
        self.going_for_thread.set()

    def _execute_command(self, *args: Any, **options: Any) -> Any:
        self.sent.append(command_name(args))
        try:
            return self.actual(*args, **options)
        finally:
            if len(self.sent) == self.count:
                self.loop.call_soon_threadsafe(self.answered.set)
                assert self.going_for_thread.wait(STEP_TIMEOUT)

    async def _async_execute_command(self, *args: Any, **options: Any) -> Any:
        self.sent.append(command_name(args))
        try:
            return await self.actual(*args, **options)
        finally:
            if len(self.sent) == self.count:
                self.answered.set()
                await self.going.wait()

    def _around(self, original: Any, *args: Any, **kwargs: Any) -> Any:
        if self.sync:
            try:
                return original(*args, **kwargs)
            finally:
                self._returned()

        async def run() -> Any:
            try:
                return await original(*args, **kwargs)
            finally:
                self._returned()

        return run()

    def _returned(self) -> None:
        if len(self.sent) >= self.count:  # the call that sent the command held
            self.returned.set()


@pytest.mark.asyncio
@pytest.mark.parametrize('timing', ['woken', 'settled'])
@pytest.mark.parametrize('stop', ['noscript', 'script-load'])
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_claim_cancelled_as_redis_answers_that_it_lost_the_script_starts_nothing_more(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, source: str, stop: str, timing: str, coalescing_state: Any
) -> None:
    # The request is cancelled as the reply to EVALSHA of its claim (NOSCRIPT), or to the SCRIPT LOAD that follows it,
    # comes, before the cancellation has reached it. 'woken': an async adapter is woken up with the reply, and the
    # request is cancelled in the same callback, with no await in between; the worker thread of a sync one goes on with
    # the reply once the request was cancelled, and the event loop waits for it to return before the request runs
    # again. 'settled': the request is cancelled once its wait for the reply is over, before it runs again, which anyio
    # does not interrupt: the cancellation reaches it only at the await that checks for it before the next step. The
    # adapter sends that one command and returns: the request, which takes the cancellation, starts no other.
    calls: list[Any] = []

    class Recorded(coalescing._RedisCall):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            calls.append(self)

    monkeypatch.setattr(coalescing, '_RedisCall', Recorded)
    handler = Handler('async')
    (a,) = processes(shared, handler, count=1)
    cancel = TWO_SOURCES[source]()
    a.install(cancel)
    shared.admin.script_flush()  # this affects the whole server: each script is loaded again the next time it runs
    held = AfterReply(a, 1 if stop == 'noscript' else 2)
    a1 = named('a1', a.send())
    await wait_for(held.answered)
    if timing == 'settled':
        # Called once the step ended, after the wait of the request, which was registered first, is over.
        calls[-1].work.task.add_done_callback(lambda task: cancel.cancel('a1', a1))
        held.go()
    elif a.ops.sync:
        cancel.cancel('a1', a1)
        held.go()
        assert held.returned.wait(STEP_TIMEOUT)  # blocks the event loop: the request has not taken the cancellation
    else:
        held.go()  # the adapter's task runs first, with the reply, then the request
        cancel.cancel('a1', a1)
    await ended(a1)
    await cancel.ended_cancelled(a1)
    await wait_for_abandoned_tasks()
    assert held.sent == (['EVALSHA'] if stop == 'noscript' else ['EVALSHA', 'SCRIPT'])
    assert handler.calls == [] and a.replies == [('claim', 'stopped')] and sorted(shared.keys()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize('stop', ['noscript', 'script-load'])
async def test_claim_whose_request_is_not_cancelled_loads_its_script_and_runs_it(
    shared: Shared, stop: str, coalescing_state: Any
) -> None:
    handler = Handler('async')
    (a,) = processes(shared, handler, count=1)
    shared.admin.script_flush()
    held = AfterReply(a, 1 if stop == 'noscript' else 2)
    a1 = named('a1', a.send())
    await wait_for(held.answered)
    held.go()
    await ended_in_redis(a1)
    assert held.sent[:3] == ['EVALSHA', 'SCRIPT', 'EVALSHA'] and a.sent('claim') == ['owner']
    assert a1.result().json() == {'ran': 'a1'}


def commands_of(process: Process) -> list[str]:
    """
    Records each command that the client of `process` sends from now on: the operation whose script an EVALSHA runs,
    or the command's name.
    """
    client = process.backend.redis
    actual = client.execute_command
    scripts = {sha: name for name, sha in _SHAS.items()}
    sent: list[str] = []

    def record(args: Any) -> None:
        command = command_name(args)
        sent.append(scripts.get(str(args[1]), command) if command == 'EVALSHA' else command)

    def execute_command(*args: Any, **options: Any) -> Any:
        record(args)
        return actual(*args, **options)

    async def async_execute_command(*args: Any, **options: Any) -> Any:
        record(args)
        return await actual(*args, **options)

    client.execute_command = execute_command if process.ops.sync else async_execute_command
    return sent


def every_script_loaded(shared: Shared) -> None:
    """
    Redis holds the script of every operation, whatever the tests before did: each operation is one command, EVALSHA,
    and one call of the adapter.
    """
    for script in _SCRIPTS.values():
        shared.admin.script_load(script)


def scripts_of_claims_polls_and_releases_only(shared: Shared) -> None:
    """Redis holds the scripts of CLAIM, POLL and RELEASE only: FINISH or PUBLISH would need a SCRIPT LOAD too."""
    shared.admin.script_flush()  # this affects the whole server: each script is loaded again the next time it runs
    for name in ('claim', 'poll', 'release'):
        shared.admin.script_load(_SCRIPTS[name])


@pytest.mark.asyncio
@pytest.mark.parametrize('raises', [False, True], ids=['returns', 'raises'])
@pytest.mark.parametrize('source', ['not-cancelled', *TWO_SOURCES])
async def test_driver_cancelled_while_a_plain_function_endpoint_runs_only_releases_its_generation(
    shared: Shared, source: str, raises: bool, coalescing_state: Any
) -> None:
    # The endpoint runs to its end once its request was cancelled, and returns, or raises: its response still goes to
    # a2, which waits in the same process, but the request starts no Redis command from then on but the RELEASE of the
    # generation it owns, neither FINISH nor PUBLISH, nor the SCRIPT LOAD that either would need. b1, in another process,
    # finds the generation lost, claims a new one and runs the endpoint. Not cancelled, the request closes the
    # generation and publishes its outcome, which b1 gets.
    handler = Handler('sync')
    a, b = processes(shared, handler)
    cancel = None if source == 'not-cancelled' else TWO_SOURCES[source]()
    if cancel is not None:
        a.install(cancel)
    watch = Watch(a.wrapper)
    if raises:
        handler.raises['a1'] = HTTPException(418)
    scripts_of_claims_polls_and_releases_only(shared)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    a2 = named('a2', a.send())
    await watch.joined_by('a2')
    b1 = await following(b, 'b1')
    driver = flight_of(a).driver
    sent = commands_of(a)
    if cancel is not None:
        cancel.cancel('a1', a1)
        await cancel.issued('a1')
        await wait_until(lambda: driver.cancelled)  # while the endpoint still runs
    handler.gates['a1'].open()
    await ended(a1, a2)
    if cancel is not None:
        await cancel.ended_cancelled(a1)
    await wait_for_abandoned_tasks()
    assert a2.result().json() == ({'ran': 'a2'} if raises else {'ran': 'a1'})
    b.polls.release()
    await ended_in_redis(b1)
    if cancel is None:
        assert sent == ['finish', 'SCRIPT', 'finish', 'publish', 'SCRIPT', 'publish']
        assert a.replies == [('claim', 'owner'), ('finish', 'value'), ('publish', 'value')]
        assert b.sent('poll') == ['ready'] and b.sent('claim') == ['follower']
        assert b1.result().json() == ({'ran': 'b1'} if raises else {'ran': 'a1'})
    else:
        assert sent == ['release'] and a.replies == [('claim', 'owner'), ('release', 'value')]
        assert b.sent('poll') == ['lost'] and b.sent('claim') == ['follower', 'owner']
        assert b1.result().json() == {'ran': 'b1'}
    ran = ['a1', *(['a2'] if raises else []), *(['b1'] if cancel is not None or raises else [])]
    assert sorted(handler.calls) == ran


@pytest.mark.asyncio
@pytest.mark.parametrize('source', ['not-cancelled', *TWO_SOURCES])
async def test_driver_cancelled_while_a_plain_function_endpoint_runs_stops_renewing_its_claim_at_once(
    shared: Shared, source: str, coalescing_state: Any
) -> None:
    # The heartbeat stops the moment the cancellation reaches the request, while the endpoint still runs: a beat that
    # comes then renews nothing. Once the claim expired, b1, in another process, finds it lost, and claims and runs the
    # endpoint; the RELEASE that the cancelled request sends once its endpoint returned finds a claim that is not its
    # own, and changes nothing. a2, which waits in the same process, gets the response of a1. Not cancelled, the
    # heartbeat renews the claim.
    handler = Handler('sync')
    a, b = processes(shared, handler)
    cancel = None if source == 'not-cancelled' else TWO_SOURCES[source]()
    if cancel is not None:
        a.install(cancel)
    Clock().install(a.wrapper)  # it stands still: a refresh has two beats' time, however long the test takes
    beats = Beats(a)
    watch = Watch(a.wrapper)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    a2 = named('a2', a.send())
    await watch.joined_by('a2')
    b1 = await following(b, 'b1')
    await beats.holding()
    driver, heartbeat = flight_of(a).driver, flight_of(a).heartbeat
    if cancel is None:
        beats.release()
        await wait_until(lambda: a.sent('refresh') == ['value'])
        await beats.holding()
        handler.gates['a1'].open()
        await ended_in_redis(a1, a2)
        b.polls.release()
        await ended(b1)
        assert a.replies == [('claim', 'owner'), ('refresh', 'value'), ('finish', 'value'), ('publish', 'value')]
        assert bodies(a2.result(), b1.result()) == [{'ran': 'a1'}] * 2
        return
    cancel.cancel('a1', a1)
    await cancel.issued('a1')
    await wait_until(lambda: driver.cancelled)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(heartbeat.task, STEP_TIMEOUT)  # stopped there and then
    beats.release()  # the beat that was due comes: nothing renews the claim
    for name in shared.admin.keys(f'{shared.prefix}coalesce:*'):  # so it runs out
        if key_kind(name) in ('active', 'joined'):
            shared.admin.delete(name)
    b_runs = handler.hold('b1')
    b.polls.release()
    await wait_for(b_runs.entered)
    assert b.sent('poll') == ['lost'] and b.sent('claim') == ['follower', 'owner']
    claim_of_b = shared.keys()['active'][0]
    handler.gates['a1'].open()
    await ended(a1, a2)
    await cancel.ended_cancelled(a1)
    await wait_for_abandoned_tasks()
    assert a2.result().json() == {'ran': 'a1'}
    assert a.replies == [('claim', 'owner'), ('release', 'value')]
    assert shared.keys()['active'][0] == claim_of_b  # the release of a1 found a claim that is not its own
    b_runs.open()
    await ended_in_redis(b1)
    assert b1.result().json() == {'ran': 'b1'} and handler.calls == ['a1', 'b1']


def cancel_everything_of(tasks: set[Any]) -> None:
    """Cancels each of `tasks` once, in one step, as asyncio.run does with every task that is left when it ends."""
    for task in tasks:
        task.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize('claim', ['kept', 'expired'])
@pytest.mark.parametrize('source', ['everything', *TWO_SOURCES])
async def test_driver_whose_every_task_is_cancelled_while_a_plain_function_endpoint_runs_waits_for_the_endpoint(
    shared: Shared, source: str, claim: str, coalescing_state: Any
) -> None:
    # As its event loop shuts down, the tasks that a1 made are cancelled too: that which waits for the thread of its
    # endpoint, and the heartbeat, which nothing replaces. With another source, a1 alone was cancelled before. The
    # endpoint goes on, so a1 waits for it, renews nothing, and gives the claim up only once it has returned. If the
    # claim has expired by then, b1, in another process, has claimed and runs the endpoint, and the RELEASE of a1 leaves
    # that claim alone. a2, which waits in the same process, gets the response of a1.
    every_script_loaded(shared)  # each operation is one command
    handler = Handler('sync')
    a, b = processes(shared, handler)
    cancel = TWO_SOURCES[source]() if source in TWO_SOURCES else TWO_SOURCES['task-cancel']()
    a.install(cancel)
    beats = Beats(a)
    watch = Watch(a.wrapper)
    others = asyncio.all_tasks()
    a1 = await leading(handler, a, 'a1', check_owner=False)
    await beats.holding()
    tasks = asyncio.all_tasks() - others
    a2 = named('a2', a.send())
    await watch.joined_by('a2')
    b1 = await following(b, 'b1')
    driver, heartbeat = flight_of(a).driver, flight_of(a).heartbeat
    assert {a1, heartbeat.task} < tasks  # and that which waits for the thread
    sent = commands_of(a)
    if source in TWO_SOURCES:
        cancel.cancel('a1', a1)
        await cancel.issued('a1')
        await wait_until(lambda: driver.cancelled)
    cancel_everything_of(tasks)
    await wait_until(lambda: driver.cancelled and heartbeat.task.done())
    beats.release()  # the beat that was due comes: nothing renews the claim
    assert not a1.done() and not a2.done() and 'active' in shared.keys()
    if claim == 'expired':
        for name in shared.admin.keys(f'{shared.prefix}coalesce:*'):
            if key_kind(name) in ('active', 'joined'):
                shared.admin.delete(name)
        b_runs = handler.hold('b1')
        b.polls.release()
        await wait_for(b_runs.entered)
    active = shared.keys()['active'][0]
    assert sent == [] and beats.held == []
    handler.gates['a1'].open()
    await ended(a1, a2)
    if source != 'cancel-scope':  # which may catch its own cancellation, or let that of the task pass
        await cancel.ended_cancelled(a1)
    await wait_for_abandoned_tasks()
    assert a2.result().json() == {'ran': 'a1'}
    assert sent == ['release'] and a.replies == [('claim', 'owner'), ('release', 'value')]
    if claim == 'expired':
        assert shared.keys()['active'][0] == active  # that of b1
        b_runs.open()
    else:
        assert 'active' not in shared.keys()
        b.polls.release()
    await ended_in_redis(b1)
    assert b.sent('poll') == ['lost'] and b.sent('claim') == ['follower', 'owner']
    assert b1.result().json() == {'ran': 'b1'} and handler.calls == ['a1', 'b1']


@pytest.mark.asyncio
async def test_claim_is_not_renewed_while_an_async_endpoint_cleans_up_once_its_heartbeat_is_cancelled_too(
    shared: Shared, coalescing_state: Any
) -> None:
    # A request that is cancelled alone renews its claim until its async endpoint has cleaned up (see
    # test_driver_whose_async_endpoint_cleans_up_once_cancelled_renews_its_claim_until_the_cancellation_comes_out). As
    # its event loop shuts down, its heartbeat is cancelled too, and the claim may expire meanwhile.
    every_script_loaded(shared)  # each operation is one command
    entered, cleaning_up, cleaned_up = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def clean_up() -> None:
        cleaning_up.set()
        await cleaned_up.wait()

    endpoint, calls = held_until_cancelled(entered, clean_up)
    a = Process(shared, endpoint)
    beats = Beats(a)
    others = asyncio.all_tasks()
    a1 = named('a1', a.send())
    await wait_for(entered)
    await beats.holding()
    tasks = asyncio.all_tasks() - others
    heartbeat, ended_its_callbacks = flight_of(a).heartbeat, asyncio.Event()
    heartbeat.task.add_done_callback(lambda _: ended_its_callbacks.set())  # runs after those that were added before
    sent = commands_of(a)
    cancel_everything_of(tasks)
    await wait_for(cleaning_up)
    await wait_for(ended_its_callbacks)
    assert asyncio.all_tasks() - others == {a1}  # nothing took the place of the heartbeat
    beats.release()
    assert sent == [] and 'active' in shared.keys()
    cleaned_up.set()
    await ended(a1)
    await wait_for_abandoned_tasks()
    assert a1.cancelled() and sent == ['release'] and 'active' not in shared.keys() and calls == ['a1']


@pytest.mark.asyncio
@pytest.mark.parametrize('scripts', ['loaded', 'refresh-not-loaded'])
@pytest.mark.parametrize('held', ['command', 'reply'])
@pytest.mark.parametrize('kind', ['async', 'sync'])
@pytest.mark.parametrize('source', ['not-cancelled', *TWO_SOURCES])
async def test_driver_cancelled_while_its_finish_is_on_its_way_stops_renewing_its_claim(
    real: Shared, source: str, kind: str, held: str, scripts: str, coalescing_state: Any
) -> None:
    # a1 ran the endpoint and closes its generation, which b1, in another process, joined: FINISH is held on its way to
    # Redis, or its reply on its way back, and a1 is cancelled meanwhile. The heartbeat stops the moment a1 sees the
    # cancellation: the beat that comes then sends nothing, neither REFRESH nor the SCRIPT LOAD that a REFRESH whose
    # script Redis does not hold needs. The reply to FINISH is still waited for, and applied: the generation is closed,
    # and its outcome published, which b1 gets. Not cancelled, the beat renews the claim meanwhile, as before.
    if scripts == 'refresh-not-loaded':
        scripts_loaded_but(real, 'refresh')
    handler = Handler(kind)
    a = Process(real, handler.endpoint(), backend=through_proxy(real, socket_timeout=STEP_TIMEOUT))
    b = Process(real, handler.endpoint())
    cancel = None if source == 'not-cancelled' else TWO_SOURCES[source]()
    if cancel is not None:
        a.install(cancel)
    Clock().install(a.wrapper)  # it stands still: a refresh has two beats' time, however long the test takes
    beats = Beats(a)
    budgets: list[Any] = []
    wrap(
        a, 'finish', lambda original, *args, **kwargs: (budgets.append(kwargs['budget']), original(*args, **kwargs))[1]
    )
    a1 = await leading(handler, a, 'a1', check_owner=False)
    b1 = await following(b, 'b1')
    await beats.holding()
    heartbeat = flight_of(a).heartbeat
    fault = (real.proxy.delay_command if held == 'command' else real.proxy.hold_reply)(is_script('finish'))
    sent = commands_of(a)
    handler.gates['a1'].open()
    await wait_until(lambda: fault.command is not None if held == 'command' else fault.replied.is_set())
    if cancel is not None:
        cancel.cancel('a1', a1)
        await cancel.issued('a1')
        await wait_until(lambda: budgets[0].stopped)  # a1 saw the cancellation as it waits for the reply to FINISH
    assert sent == ['finish']
    beats.release()  # the beat that was due comes
    await wait_until(lambda: heartbeat.task.done() or a.sent('refresh') != [])
    fault.release()
    await ended(a1)
    if cancel is not None:
        await cancel.ended_cancelled(a1)
    else:
        assert a1.result().json() == {'ran': 'a1'}
    await wait_for_abandoned_tasks()
    renewed = ['refresh', 'SCRIPT', 'refresh'] if scripts == 'refresh-not-loaded' else ['refresh']
    if cancel is not None:
        assert sent == ['finish', 'publish'] and a.sent('refresh') == []
        assert a.replies == [('claim', 'owner'), ('finish', 'value'), ('publish', 'value')]
    else:
        assert sent == ['finish', *renewed, 'publish'] and a.sent('refresh') == ['value']
    b.polls.release()
    await ended(b1)
    assert b.sent('poll') == ['ready'] and b1.result().json() == {'ran': 'a1'} and handler.calls == ['a1']


def held_until_cancelled(entered: asyncio.Event, on_cancelled: Callable[[], Any]) -> tuple[Any, list[str]]:
    """
    An async endpoint that answers at once, but for a1, which waits until it is cancelled, then does what
    `on_cancelled()` does (an awaitable, awaited); and the names of the requests that ran it.
    """
    calls: list[str] = []

    async def endpoint(request: Request) -> Any:
        name = REQUEST_NAME.get()
        calls.append(name)
        if name != 'a1':
            return {'ran': name}
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await on_cancelled()
            raise
        raise AssertionError('not cancelled')

    return endpoint, calls


@pytest.mark.asyncio
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_driver_whose_async_endpoint_cleans_up_once_cancelled_renews_its_claim_until_the_cancellation_comes_out(
    shared: Shared, source: str, coalescing_state: Any
) -> None:
    # A boundary of the cancellation rule, which is about what @coalesce does: an async endpoint runs in the request's
    # own task, so a cancellation reaches the endpoint's code first, and @coalesce sees it only once it comes out of
    # the endpoint. Here the endpoint awaits a clean-up once cancelled, shielded, then lets the cancellation go on:
    # until then, the request still runs the endpoint, and the heartbeat renews the claim; from then on, the request
    # sends nothing but the RELEASE of its generation, and b1, in another process, finds it lost, claims and runs.
    every_script_loaded(shared)  # each operation is one command
    entered, cleaning_up, cleaned_up = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def clean_up() -> None:
        with anyio.CancelScope(shield=True):
            cleaning_up.set()
            await cleaned_up.wait()

    endpoint, calls = held_until_cancelled(entered, clean_up)
    a, b = Process(shared, endpoint), Process(shared, endpoint)
    cancel = TWO_SOURCES[source]()
    a.install(cancel)
    Clock().install(a.wrapper)  # it stands still: a refresh has two beats' time, however long the test takes
    beats = Beats(a)
    a1 = named('a1', a.send())
    await wait_for(entered)
    b1 = await following(b, 'b1')
    await beats.holding()
    sent = commands_of(a)
    cancel.cancel('a1', a1)
    await cancel.issued('a1')
    await wait_for(cleaning_up)
    beats.release()
    await wait_until(lambda: a.sent('refresh') == ['value'])  # renewed while the endpoint cleans up
    await beats.holding()
    cleaned_up.set()
    await ended(a1)
    await cancel.ended_cancelled(a1)
    await wait_for_abandoned_tasks()
    assert sent == ['refresh', 'release']
    assert a.replies == [('claim', 'owner'), ('refresh', 'value'), ('release', 'value')]
    b.polls.release()
    await ended_in_redis(b1)
    assert b.sent('poll') == ['lost'] and b.sent('claim') == ['follower', 'owner']
    assert b1.result().json() == {'ran': 'b1'} and calls == ['a1', 'b1']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_driver_whose_async_endpoint_turns_its_cancellation_into_an_http_exception(
    shared: Shared, source: str, coalescing_state: Any
) -> None:
    # A boundary of the cancellation rule: the endpoint catches the cancellation and raises an HTTPException instead,
    # which is all that @coalesce sees. With Task.cancel(), delivered once, it is an exception like any other, never
    # shared: the request closes the generation, and has the processes that joined it run the endpoint themselves
    # (FINISH, then PUBLISH of a bypass marker). With an anyio cancel scope, the scope's cancellation is still pending:
    # the request takes it before FINISH, and only releases its generation. Either way, b1, in another process, runs
    # the endpoint itself, and never gets the exception.
    every_script_loaded(shared)  # each operation is one command
    entered = asyncio.Event()

    async def give_up() -> None:
        raise HTTPException(503, 'gave up')

    endpoint, calls = held_until_cancelled(entered, give_up)
    a, b = Process(shared, endpoint), Process(shared, endpoint)
    cancel = TWO_SOURCES[source]()
    a.install(cancel)
    a1 = named('a1', a.send())
    await wait_for(entered)
    b1 = await following(b, 'b1')
    sent = commands_of(a)
    cancel.cancel('a1', a1)
    await cancel.issued('a1')
    await ended(a1)
    await wait_for_abandoned_tasks()
    b.polls.release()
    await ended_in_redis(b1)
    if source == 'task-cancel':
        assert a1.result().status_code == 503
        assert sent == ['finish', 'publish']
        assert a.replies == [('claim', 'owner'), ('finish', 'value'), ('publish', 'value')]
        assert b.sent('poll') == ['ready'] and b.sent('claim') == ['follower']  # a bypass marker: b1 runs on its own
    else:
        await cancel.ended_cancelled(a1)
        assert sent == ['release']  # FINISH took the cancellation before it sent anything
        assert a.replies == [('claim', 'owner'), ('finish', 'stopped'), ('release', 'value')]
        assert b.sent('poll') == ['lost'] and b.sent('claim') == ['follower', 'owner']
    assert b1.result().json() == {'ran': 'b1'} and calls == ['a1', 'b1']


def scripts_loaded_but(shared: Shared, *missing: str) -> None:
    """Redis holds the script of every operation but those of `missing`, which then need a SCRIPT LOAD."""
    shared.admin.script_flush()  # this affects the whole server: each script is loaded again the next time it runs
    for name, script in _SCRIPTS.items():
        if name not in missing:
            shared.admin.script_load(script)


def cancelled_as_its_next_redis_wait_ends(
    monkeypatch: pytest.MonkeyPatch,
    task: Callable[[], Any],
    cancel: Callable[[], None],
    first: Callable[[], None] | None = None,
) -> None:
    """
    Cancels the request that runs in the task `task()` (`cancel()`) once the next Redis call that it waits for has its
    reply: its wait is over, but it has not resumed yet. `first()`, if given, is called as the reply comes, before the
    request is woken: what it wakes runs before the request resumes, and before it is cancelled.
    """
    wait = coalescing._RedisCall.wait
    armed = [True]

    async def waiting(call: Any, limit: float, *args: Any) -> Any:
        if armed and asyncio.current_task() is task():
            armed.clear()
            loop = asyncio.get_running_loop()

            def replied(_: Any) -> None:
                if first is not None:
                    first()
                loop.call_soon(cancel)

            call.work.task.add_done_callback(replied)  # before the wait's own, which wakes the request
        return await wait(call, limit, *args)

    monkeypatch.setattr(coalescing._RedisCall, 'wait', waiting)


def cancelled_as_its_endpoint_returns(
    monkeypatch: pytest.MonkeyPatch, name: str, cancel: Callable[[], None], first: Callable[[], None]
) -> None:
    """
    Cancels request `name` (`cancel()`) once the plain-function endpoint that it runs has returned: its wait for the
    endpoint is over, but it has not resumed yet. `first()` is called as the endpoint returns, before the request is
    woken: what it wakes runs before the request resumes.
    """
    call_endpoint = decorator._call_endpoint
    armed = [True]

    async def calling(func: Any, is_async: bool, args: Any, kwargs: Any) -> Any:
        try:
            return await call_endpoint(func, is_async, args, kwargs)
        finally:
            if armed and not is_async and REQUEST_NAME.get() == name:
                armed.clear()
                asyncio.get_running_loop().call_soon(first)
                task = asyncio.current_task()
                assert task is not None
                task.add_done_callback(lambda _: cancel())  # after the wait's own, which wakes the request

    monkeypatch.setattr(decorator, '_call_endpoint', calling)


def outcomes_in_redis(shared: Shared) -> list[str]:
    """What Redis holds of the outcomes of generations: 'result:G' for each, mark or outcome."""
    return [key for key in shared.keys() if key.startswith('result:')]


@pytest.mark.asyncio
@pytest.mark.parametrize('finish', ['loaded', 'not-loaded'])
@pytest.mark.parametrize('kind', ['async', 'sync'])
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_beat_before_a_driver_cancelled_as_finish_replies_resumes_may_renew_its_claim_harmlessly(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, source: str, kind: str, finish: str, coalescing_state: Any
) -> None:
    """
    An accepted boundary of the cancellation rule, pinned as harmless, not as one that never happens: the heartbeat
    renews a claim in a task of its own, which stops once the driver sees its cancellation, not the moment the
    cancellation is issued. a1 is cancelled once the reply to its FINISH came, before it resumed, as the beat that was
    due comes: the heartbeat runs first, and may send a REFRESH before a1 sees the cancellation (as with an anyio
    cancel scope, which delivers it only at a1's next await that checks for one), which renews the claim. a1 itself
    starts nothing more but what the reply allows. With the script of FINISH in Redis, FINISH closed the generation,
    which b1, in another process, joined: its outcome is published, and b1 gets it. Without it, Redis answered NOSCRIPT:
    a1 loads nothing, RELEASE gives the generation up, and b1 claims a new one and runs the endpoint. a2, in the same
    process, gets the response of a1 either way, and Redis holds no outcome that FINISH did not confirm.
    """
    scripts_loaded_but(shared, *(['finish'] if finish == 'not-loaded' else []))
    handler = Handler(kind)
    a, b = processes(shared, handler)
    cancel = TWO_SOURCES[source]()
    a.install(cancel)
    Clock().install(a.wrapper)  # it stands still: a refresh has two beats' time, however long the test takes
    beats = Beats(a)
    watch = Watch(a.wrapper)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    a2 = named('a2', a.send())
    await watch.joined_by('a2')
    b1 = await following(b, 'b1')
    gen = flight_of(a).gen
    await beats.holding()
    cancelled_as_its_next_redis_wait_ends(monkeypatch, lambda: a1, partial(cancel.cancel, 'a1', a1), beats.release)
    sent = commands_of(a)
    handler.gates['a1'].open()
    await ended(a1, a2)
    await cancel.ended_cancelled(a1)
    await wait_for_abandoned_tasks()
    closed = finish == 'loaded'
    renewed = ['refresh'] if 'refresh' in sent else []  # sent before a1 saw the cancellation, or not at all
    assert sent == ['finish', *renewed, 'publish' if closed else 'release']
    assert a.sent('refresh') == ['stopped']  # stopped once a1 saw the cancellation, whether it was sent or not
    assert [reply for reply in a.replies if reply[0] != 'refresh'] == (
        [('claim', 'owner'), ('finish', 'value'), ('publish', 'value')]
        if closed
        else [('claim', 'owner'), ('finish', 'stopped'), ('release', 'value')]
    )
    assert 'active' not in shared.keys()  # closed, or given up: a renewal changed nothing
    assert outcomes_in_redis(shared) == ([f'result:{gen}'] if closed else [])
    assert a2.result().json() == {'ran': 'a1'}
    b.polls.release()
    await ended_in_redis(b1)
    if closed:
        assert b.sent('poll') == ['ready'] and b.sent('claim') == ['follower']
        assert b1.result().json() == {'ran': 'a1'} and handler.calls == ['a1']
    else:
        assert b.sent('poll') == ['lost'] and b.sent('claim') == ['follower', 'owner']
        assert b1.result().json() == {'ran': 'b1'} and handler.calls == ['a1', 'b1']


@pytest.mark.asyncio
@pytest.mark.parametrize('finish', ['loaded', 'not-loaded'])
@pytest.mark.parametrize('kind', ['async', 'sync'])
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_refresh_whose_script_is_missing_as_its_driver_is_cancelled_may_load_it_harmlessly(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, source: str, kind: str, finish: str, coalescing_state: Any
) -> None:
    """
    An accepted boundary of the cancellation rule, pinned as harmless, not as one that never happens: the heartbeat's
    REFRESH, whose script Redis does not hold, gets its NOSCRIPT reply as the reply to a1's FINISH comes, and a1 is
    cancelled then, before it resumed. The heartbeat runs first, and may send the SCRIPT LOAD of its next step before a1
    sees the cancellation (as with an anyio cancel scope), but nothing after it: the EVALSHA that would renew the
    claim is never sent. a1 itself starts nothing more but what its reply allows: with the script of FINISH in Redis,
    FINISH closed the generation, which b1, in another process, joined, and its outcome is published, which b1 gets;
    without it, RELEASE gives the generation up, and b1 claims a new one and runs the endpoint. a2, in the same process,
    gets the response of a1 either way, and Redis holds no outcome that FINISH did not confirm.
    """
    scripts_loaded_but(shared, 'refresh', *(['finish'] if finish == 'not-loaded' else []))
    handler = Handler(kind)
    a, b = processes(shared, handler)
    cancel = TWO_SOURCES[source]()
    a.install(cancel)
    Clock().install(a.wrapper)  # it stands still: a refresh has two beats' time, however long the test takes
    beats = Beats(a)
    watch = Watch(a.wrapper)
    # The heartbeat takes the operation of the adapter as it starts: the replies are held from before then.
    refreshed, finished = a.hold_reply('refresh'), a.hold_reply('finish')
    a1 = await leading(handler, a, 'a1', check_owner=False)
    a2 = named('a2', a.send())
    await watch.joined_by('a2')
    b1 = await following(b, 'b1')
    gen = flight_of(a).gen
    await beats.holding()
    sent = commands_of(a)
    beats.release()
    await wait_for(refreshed.entered)  # Redis answered NOSCRIPT
    cancelled_as_its_next_redis_wait_ends(monkeypatch, lambda: a1, partial(cancel.cancel, 'a1', a1))
    handler.gates['a1'].open()
    await wait_for(finished.entered)
    open_together(refreshed, finished)  # the two replies come together, that of REFRESH first
    await ended(a1, a2)
    await cancel.ended_cancelled(a1)
    await wait_for_abandoned_tasks()
    closed = finish == 'loaded'
    loaded = ['SCRIPT'] if 'SCRIPT' in sent else []  # sent before a1 saw the cancellation, or not at all
    assert sent == ['refresh', 'finish', *loaded, 'publish' if closed else 'release']
    assert shared.admin.script_exists(_SHAS['refresh']) == [bool(loaded)]
    assert a.sent('refresh') == ['stopped']
    assert [reply for reply in a.replies if reply[0] != 'refresh'] == (
        [('claim', 'owner'), ('finish', 'value'), ('publish', 'value')]
        if closed
        else [('claim', 'owner'), ('finish', 'stopped'), ('release', 'value')]
    )
    assert 'active' not in shared.keys()
    assert outcomes_in_redis(shared) == ([f'result:{gen}'] if closed else [])
    assert a2.result().json() == {'ran': 'a1'}
    b.polls.release()
    await ended_in_redis(b1)
    if closed:
        assert b.sent('poll') == ['ready'] and b.sent('claim') == ['follower']
        assert b1.result().json() == {'ran': 'a1'} and handler.calls == ['a1']
    else:
        assert b.sent('poll') == ['lost'] and b.sent('claim') == ['follower', 'owner']
        assert b1.result().json() == {'ran': 'b1'} and handler.calls == ['a1', 'b1']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_beat_before_a_driver_cancelled_as_its_def_endpoint_returns_resumes_may_renew_its_claim_harmlessly(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, source: str, coalescing_state: Any
) -> None:
    """
    An accepted boundary of the cancellation rule, pinned as harmless, not as one that never happens: a1 is cancelled
    once its plain-function endpoint returned, before it resumed, as the beat that was due comes. The heartbeat runs
    first, and may send a REFRESH before a1 sees the cancellation (as with an anyio cancel scope), which renews the
    claim. a1 sends nothing then but the RELEASE of its generation, neither FINISH nor PUBLISH: a2, in the same process,
    gets its response, and b1, in another process, finds the generation lost, claims a new one, and runs the endpoint.
    Redis holds no outcome of a1's generation.
    """
    every_script_loaded(shared)  # each operation is one command
    handler = Handler('sync')
    a, b = processes(shared, handler)
    cancel = TWO_SOURCES[source]()
    a.install(cancel)
    Clock().install(a.wrapper)  # it stands still: a refresh has two beats' time, however long the test takes
    beats = Beats(a)
    watch = Watch(a.wrapper)

    def cancel_a1() -> None:
        cancel.cancel('a1', a1)

    cancelled_as_its_endpoint_returns(monkeypatch, 'a1', cancel_a1, beats.release)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    a2 = named('a2', a.send())
    await watch.joined_by('a2')
    b1 = await following(b, 'b1')
    await beats.holding()
    sent = commands_of(a)
    handler.gates['a1'].open()
    await ended(a1, a2)
    await cancel.ended_cancelled(a1)
    await wait_for_abandoned_tasks()
    renewed = ['refresh'] if 'refresh' in sent else []  # sent before a1 saw the cancellation, or not at all
    assert sent == [*renewed, 'release']
    assert a.sent('refresh') == ['stopped']
    assert [reply for reply in a.replies if reply[0] != 'refresh'] == [('claim', 'owner'), ('release', 'value')]
    assert 'active' not in shared.keys() and outcomes_in_redis(shared) == []
    assert a2.result().json() == {'ran': 'a1'}
    b.polls.release()
    await ended_in_redis(b1)
    assert b.sent('poll') == ['lost'] and b.sent('claim') == ['follower', 'owner']
    assert b1.result().json() == {'ran': 'b1'} and handler.calls == ['a1', 'b1']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_follower_cancelled_as_its_wait_for_the_next_poll_ends_sends_no_poll(
    shared: Shared, source: str, coalescing_state: Any
) -> None:
    # The wait of b1 before its next poll ends, and b1 is cancelled in the same callback, before it runs again: anyio
    # does not interrupt a wait that is over, and the cancellation reaches b1 only at the await that checks for it
    # before the poll starts. b2, which waits in the same process, drives on and polls itself.
    every_script_loaded(shared)  # each poll is one command
    handler = Handler('async')
    cancel = TWO_SOURCES[source]()
    a, b = processes(shared, handler)
    b.install(cancel)
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1', check_owner=False)
    b1 = await following(b, 'b1')
    b2 = named('b2', b.send())
    await watch_b.joined_by('b2')
    sent = commands_of(b)
    b.polls.release()
    cancel.cancel('b1', b1)
    await ended(b1)
    await cancel.ended_cancelled(b1)
    await b.polls.holding()  # b2 waits for its own poll
    # b1 sent no poll. Task.cancel() reaches it in the wait, so it starts none; the cancellation of a scope reaches it
    # before the poll starts, which it stops before the command goes out.
    assert sent == [] and b.sent('poll') == ([] if source == 'task-cancel' else ['stopped'])
    assert await poll_once(b) == 'pending'  # b2's own poll confirms it
    await b.polls.holding()
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    assert await poll_once(b) == 'ready'
    await ended(b2)
    assert sent == ['poll', 'poll'] and b2.result().json() == {'ran': 'a1'}


@pytest.mark.asyncio
async def test_follower_whose_own_task_cancels_its_scope_as_its_wait_ends_sends_no_poll(
    shared: Shared, coalescing_state: Any
) -> None:
    # Code in b1's own task cancels the cancel scope that b1 runs in, as its wait for the next poll ends: anyio does not
    # cancel the task that cancels the scope there and then, but at the next await that checks for it, the one before
    # the poll starts. b2, which waits in the same process, drives on and polls itself.
    every_script_loaded(shared)  # each poll is one command
    handler = Handler('async')
    cancel = NAMED_CANCEL_SOURCES['cancel-scope']()
    a, b = processes(shared, handler)
    b.install(cancel)
    watch_b = Watch(b.wrapper)
    armed = asyncio.Event()

    async def wait_then_cancel_its_own_scope(flight: Any, seconds: float) -> None:
        await b.polls.wait(flight, seconds)
        if armed.is_set():
            armed.clear()
            cancel.cancel('b1', b1)

    b.hooks.poll_wait = wait_then_cancel_its_own_scope
    a1 = await leading(handler, a, 'a1', check_owner=False)
    b1 = await following(b, 'b1')
    b2 = named('b2', b.send())
    await watch_b.joined_by('b2')
    sent = commands_of(b)
    armed.set()
    b.polls.release()
    await ended(b1)
    await cancel.ended_cancelled(b1)
    await b.polls.holding()  # b2 waits for its own poll
    assert sent == [] and b.sent('poll') == ['stopped']  # b1 took the cancellation before its poll started
    assert await poll_once(b) == 'pending'
    await b.polls.holding()
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    assert await poll_once(b) == 'ready'
    await ended(b2)
    assert sent == ['poll', 'poll'] and b2.result().json() == {'ran': 'a1'}
