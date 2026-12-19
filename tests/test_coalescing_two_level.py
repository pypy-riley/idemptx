"""
Tests of @coalesce across processes: two "processes" on one event loop, each an app with the endpoint under
@coalesce, made by one factory, with a Redis backend object of its own on one Redis, so with registries of their own
and generations in common. Each runs on a real server, sync and async (see tests.conftest.redis_server_url: skipped
without one), with an `async def` and a plain `def` endpoint; and on a server that runs no scripts, fakeredis made to
run none, where each process coalesces its requests within itself only.

Every step is ordered with gates, the hooks of the processes and their polls (see tests.coalescing_redis_helpers),
never with sleeps.
"""

import asyncio
import enum
import gc
import json
import logging
import sys
import typing
import weakref
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from functools import partial
from typing import Annotated, Any, ForwardRef, Generic, Literal, Optional, TypeVar, Union

import fakeredis
import httpx
import pydantic
import pytest
import pytest_asyncio
import typing_extensions
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from idemptx import coalesce, coalescing
from idemptx.backend import InMemoryBackend
from idemptx.backend._coalescing import _SCRIPTS, _encode_payload
from idemptx.backend.redis import AsyncRedisBackend, RedisBackend
from pydantic import BaseModel, Field, create_model
from pydantic.v1 import BaseModel as BaseModelV1
from pydantic.v1.generics import GenericModel as GenericModelV1

from tests import first_models, second_models
from tests.coalescing_helpers import (
    KEEPING_HEADERS,
    NAMED_CANCEL_SOURCES,
    Clock,
    Handler,
    Watch,
    keeping_lines,
    named,
    responding_with,
    stop_requests,
)
from tests.coalescing_redis_helpers import (
    FAKE_KINDS,
    REDIS_KINDS,
    TWO_SOURCES,
    Process,
    Shared,
    bodies,
    cancelled,
    coalescer_of,
    ended_in_redis,
    following,
    leading,
    poll_once,
    processes,
    text,
)
from tests.helpers import STEP_TIMEOUT, ended, wait_for, wait_for_abandoned_tasks, wait_until
from tests.redis_fault_proxy import RedisFaultProxy


@pytest.fixture(params=['async', 'sync'])
def handler(request: pytest.FixtureRequest) -> Handler:
    return Handler(request.param)


@pytest_asyncio.fixture(params=REDIS_KINDS)
async def shared(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, coalescing_state: Any) -> Any:
    # Each Redis operation may take as long as a step: a slow machine never makes one time out, unless a test says so.
    # Redis holds the script of every operation as the test starts, whatever a test before flushed: an operation that
    # the test holds or follows is one command, EVALSHA. What a flight sends once it closed, in the background, has ended
    # before coalescing_state checks that no task is left.
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', STEP_TIMEOUT)
    made = Shared.of(request, request.param)
    try:
        for script in _SCRIPTS.values():
            made.admin.script_load(script)
        yield made
    finally:
        try:
            await stop_requests(coalescing_state)
        finally:
            await made.close()


# ----------------------------------------------------------------------------------------------- one run, two processes


@pytest.mark.asyncio
async def test_concurrent_requests_of_two_processes_share_one_run(
    shared: Shared, handler: Handler, coalescing_state: Any
) -> None:
    a, b = processes(shared, handler)
    watch_a, watch_b = Watch(a.wrapper), Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1')
    a2, a3 = named('a2', a.send()), named('a3', a.send())
    b1 = await following(b, 'b1')
    b2, b3 = named('b2', b.send()), named('b3', b.send())
    await watch_a.joined_by('a2', 'a3')
    await watch_b.joined_by('b2', 'b3')
    # A reply sent once the last of them joined says that the generation still runs: they may all have its result.
    assert await poll_once(b) == 'pending'
    await b.polls.holding()
    handler.gates['a1'].open()
    await ended_in_redis(a1, a2, a3)
    assert await poll_once(b) == 'ready'
    await ended(b1, b2, b3)

    assert handler.calls == ['a1']
    assert bodies(a1.result(), a2.result(), a3.result(), b1.result(), b2.result(), b3.result()) == [{'ran': 'a1'}] * 6
    assert a.sent('finish') == a.sent('publish') == ['value']
    assert watch_b.drove == ['b1']
    keys = shared.keys()
    assert sorted(name.partition(':')[0] for name in keys) == ['gen', 'result']  # the claim ended, its result stays
    assert all(0 < ttl <= 2000 for name, (_, ttl) in keys.items() if name.startswith('result:'))


@pytest.mark.asyncio
async def test_request_that_joins_once_the_result_was_published_runs_the_next_round(
    shared: Shared, handler: Handler, coalescing_state: Any
) -> None:
    a, b = processes(shared, handler)
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    assert await poll_once(b) == 'pending'
    await b.polls.holding()
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    b2 = named('b2', b.send())  # after the result was published, before b's next poll: no reply showed it running yet
    await watch_b.joined_by('b2')
    assert await poll_once(b) == 'ready'
    await ended(b1, b2)

    assert handler.calls == ['a1', 'b2']
    assert bodies(b1.result(), b2.result()) == [{'ran': 'a1'}, {'ran': 'b2'}]
    assert b.sent('claim') == ['follower', 'owner']  # b2 drove the next round, which claimed a new generation
    assert b.sent('finish') == ['value'] and b.sent('publish') == []  # nobody joined it: no result written


@pytest.mark.asyncio
async def test_generation_that_nobody_joined_writes_no_result(
    shared: Shared, handler: Handler, coalescing_state: Any
) -> None:
    (a,) = processes(shared, handler, count=1)
    response = await named('a1', a.send())
    assert response.json() == {'ran': 'a1'}
    assert a.replies == [('claim', 'owner'), ('finish', 'value')]
    assert sorted(shared.keys()) == ['gen']


@pytest.mark.asyncio
async def test_follower_that_joined_before_the_claim_was_answered_is_confirmed_by_it(
    shared: Shared, handler: Handler, coalescing_state: Any
) -> None:
    # The driver itself joined before its claim was sent: the follower reply confirms it.
    a, b = processes(shared, handler)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    assert await poll_once(b) == 'ready'
    await ended(b1)
    assert handler.calls == ['a1'] and b1.result().json() == {'ran': 'a1'}


# -------------------------------------------------------------------------------------------- handing the drive role on


@pytest.mark.asyncio
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_owner_whose_driver_is_cancelled_keeps_its_generation(
    shared: Shared, source: str, coalescing_state: Any
) -> None:
    handler = Handler('async')
    cancel = NAMED_CANCEL_SOURCES[source]()
    a, b = processes(shared, handler)
    a.install(cancel)
    watch = Watch(a.wrapper)
    a1 = await leading(handler, a, 'a1')
    a2 = named('a2', a.send())
    await watch.joined_by('a2')
    b1 = await following(b, 'b1')
    cancel.cancel('a1', a1)
    await cancel.issued('a1')
    await ended_in_redis(a1, a2)
    await cancel.ended_cancelled(a1)
    assert await poll_once(b) == 'ready'
    await ended(b1)

    assert handler.calls == ['a1', 'a2']
    assert a.sent('claim') == ['owner']  # a2 took the drive role over with the generation a1 claimed
    assert bodies(a2.result(), b1.result()) == [{'ran': 'a2'}] * 2


@pytest.mark.asyncio
async def test_flight_log_says_how_often_redis_was_claimed(
    shared: Shared, handler: Handler, caplog: pytest.LogCaptureFixture, coalescing_state: Any
) -> None:
    (a,) = processes(shared, handler, count=1)
    with caplog.at_level(logging.DEBUG, logger='idemptx.coalescing'):
        await named('a1', a.send())
    lines = [record.getMessage() for record in caplog.records if record.getMessage().startswith('@coalesce GET')]
    assert len(lines) == 1 and '(redis)' in lines[0] and ', 1 attempts to claim the run in Redis, in ' in lines[0]


@pytest.mark.asyncio
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_follower_whose_driver_is_cancelled_hands_the_generation_to_a_confirmed_request(
    shared: Shared, handler: Handler, source: str, coalescing_state: Any
) -> None:
    cancel = NAMED_CANCEL_SOURCES[source]()
    a, b = processes(shared, handler)
    b.install(cancel)
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    b2 = named('b2', b.send())
    await watch_b.joined_by('b2')
    assert await poll_once(b) == 'pending'  # b2 is confirmed
    await b.polls.holding()
    await cancelled(cancel, 'b1', b1)
    await b.polls.holding()  # b2 drives, and waits to poll the same generation
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    assert await poll_once(b) == 'ready'
    await ended(b2)

    assert handler.calls == ['a1'] and b2.result().json() == {'ran': 'a1'}
    assert b.sent('claim') == ['follower'] and watch_b.drove == ['b1', 'b2']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_unconfirmed_request_that_takes_the_drive_role_over_runs_the_next_round_once_the_result_is_ready(
    shared: Shared, handler: Handler, source: str, coalescing_state: Any
) -> None:
    cancel = TWO_SOURCES[source]()
    a, b = processes(shared, handler)
    b.install(cancel)
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    b2 = named('b2', b.send())
    await watch_b.joined_by('b2')
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    await cancelled(cancel, 'b1', b1)
    await b.polls.holding()
    assert await poll_once(b) == 'ready'  # for a generation that b2 never saw running
    await ended(b2)

    assert handler.calls == ['a1', 'b2'] and b2.result().json() == {'ran': 'b2'}
    assert b.sent('claim') == ['follower', 'owner']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_request_that_takes_the_drive_role_over_is_confirmed_by_its_own_pending_poll(
    shared: Shared, handler: Handler, source: str, coalescing_state: Any
) -> None:
    cancel = TWO_SOURCES[source]()
    a, b = processes(shared, handler)
    b.install(cancel)
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    b2 = named('b2', b.send())
    await watch_b.joined_by('b2')
    await cancelled(cancel, 'b1', b1)
    await b.polls.holding()
    assert await poll_once(b) == 'pending'
    await b.polls.holding()
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    assert await poll_once(b) == 'ready'
    await ended(b2)
    assert handler.calls == ['a1'] and b2.result().json() == {'ran': 'a1'}


@pytest.mark.asyncio
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_requests_that_take_over_one_after_another_are_cancelled_too(
    shared: Shared, handler: Handler, source: str, coalescing_state: Any
) -> None:
    cancel = TWO_SOURCES[source]()
    a, b = processes(shared, handler)
    b.install(cancel)
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    b2, b3 = named('b2', b.send()), named('b3', b.send())
    await watch_b.joined_by('b2', 'b3')
    await cancelled(cancel, 'b1', b1)
    await b.polls.holding()
    await cancelled(cancel, 'b2', b2)
    await b.polls.holding()
    await cancelled(cancel, 'b3', b3)  # nobody left: the flight closes, and sends nothing
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    assert watch_b.drove == ['b1', 'b2', 'b3']
    assert b.replies == [('claim', 'follower')]


@pytest.mark.asyncio
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_owner_left_by_its_cancelled_driver_releases_its_claim_once_in_the_background(
    shared: Shared, handler: Handler, source: str, coalescing_state: Any
) -> None:
    cancel = NAMED_CANCEL_SOURCES[source]()
    a, b = processes(shared, handler)
    a.install(cancel)
    claim, release = a.hold_reply('claim'), a.hold('release')
    a1 = named('a1', a.send())
    await wait_for(claim.entered)
    cancel.cancel('a1', a1)
    await cancel.issued('a1')
    claim.open()  # the claim was sent: its reply is applied before the cancellation goes on
    await wait_for(release.entered)
    await ended(a1)  # without waiting for the release
    await cancel.ended_cancelled(a1)
    assert sorted(shared.keys()) == ['active', 'gen']
    release.open()
    await wait_for_abandoned_tasks()

    assert handler.calls == []
    assert a.replies == [('claim', 'owner'), ('release', 'value')]
    assert sorted(shared.keys()) == ['gen']
    response = await named('b1', b.send())  # the generation is free: the next request claims a new one
    assert response.json() == {'ran': 'b1'} and b.sent('claim') == ['owner']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_driver_cancelled_before_its_claim_is_sent_sends_nothing(
    shared: Shared, handler: Handler, source: str, coalescing_state: Any
) -> None:
    cancel = NAMED_CANCEL_SOURCES[source]()
    a, b = processes(shared, handler)
    a.install(cancel)
    claim = a.hold('claim')  # before the adapter sends EVALSHA
    a1 = named('a1', a.send())
    await wait_for(claim.entered)
    cancel.cancel('a1', a1)
    await cancel.issued('a1')
    claim.open()
    await ended(a1)
    await cancel.ended_cancelled(a1)
    await wait_for_abandoned_tasks()

    assert handler.calls == [] and a.replies == [('claim', 'stopped')]
    assert sorted(shared.keys()) == []
    response = await named('b1', b.send())
    assert response.json() == {'ran': 'b1'} and b.sent('claim') == ['owner']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_follower_left_by_its_cancelled_driver_sends_nothing(
    shared: Shared, handler: Handler, source: str, coalescing_state: Any
) -> None:
    cancel = TWO_SOURCES[source]()
    a, b = processes(shared, handler)
    b.install(cancel)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    await cancelled(cancel, 'b1', b1)
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    assert b.replies == [('claim', 'follower')]
    assert a.sent('publish') == ['value']  # b1 joined: its process might still want the result


# ------------------------------------------------------------------------------------------------ what is not shared


@pytest.mark.asyncio
async def test_requests_of_another_process_run_the_endpoint_at_once_when_the_owner_does_not_share(
    shared: Shared, handler: Handler, coalescing_state: Any
) -> None:
    a, b = processes(shared, handler)
    watch_b = Watch(b.wrapper)
    handler.respond = lambda request, name: JSONResponse({'ran': name}, status_code=404)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    b2 = named('b2', b.send())
    await watch_b.joined_by('b2')
    assert await poll_once(b) == 'pending'
    await b.polls.holding()
    gates = [handler.hold('b1'), handler.hold('b2')]
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    assert await poll_once(b) == 'ready'  # a bypass marker
    for gate in gates:
        await wait_for(gate.entered)  # both run the endpoint at once
    for gate in gates:
        gate.open()
    await ended(b1, b2)
    assert sorted(handler.calls) == ['a1', 'b1', 'b2']
    assert bodies(b1.result(), b2.result()) == [{'ran': 'b1'}, {'ran': 'b2'}]


@pytest.mark.asyncio
async def test_exception_is_never_shared_across_processes(
    shared: Shared, handler: Handler, coalescing_state: Any
) -> None:
    a, b = processes(shared, handler)
    handler.raises['a1'] = HTTPException(418)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    assert a1.result().status_code == 418
    assert a.sent('finish') == a.sent('publish') == ['value']
    assert await poll_once(b) == 'ready'
    await ended(b1)
    assert handler.calls == ['a1', 'b1'] and b1.result().json() == {'ran': 'b1'}


@pytest.mark.asyncio
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_owner_whose_runs_are_all_interrupted_releases_its_generation_and_the_other_processes_claim_it_again(
    shared: Shared, source: str, coalescing_state: Any
) -> None:
    # The drive role was handed on too many times: a5 runs the endpoint itself, and the last cancelled driver sends no
    # Redis command but the RELEASE of the generation, neither FINISH nor a marker. b1 and c1, in two other processes,
    # find it lost: b1 claims a new generation and runs the endpoint, and c1 follows it and gets its response.
    handler = Handler('async')
    cancel = TWO_SOURCES[source]()
    a, b, c = processes(shared, handler, count=3)
    a.install(cancel)
    watch_a = Watch(a.wrapper)
    names = ['a1', 'a2', 'a3', 'a4']
    for name in names:
        handler.hold(name)
    a1 = named('a1', a.send())
    await wait_for(handler.gates['a1'].entered)
    tasks = {'a1': a1, **{name: named(name, a.send()) for name in [*names[1:], 'a5']}}
    await watch_a.joined_by(*names[1:], 'a5')
    b1 = await following(b, 'b1')
    c1 = await following(c, 'c1')
    for name in names:
        await wait_for(handler.gates[name].entered)
        await cancelled(cancel, name, tasks[name])
    await ended(tasks['a5'])  # it ran the endpoint itself
    await wait_for_abandoned_tasks()
    assert a.replies == [('claim', 'owner'), ('release', 'value')]
    b_runs = handler.hold('b1')
    assert await poll_once(b) == 'lost'
    await wait_for(b_runs.entered)
    assert await poll_once(c) == 'lost'
    await c.polls.holding()
    assert await poll_once(c) == 'pending'  # c1 follows the generation of b1
    await c.polls.holding()
    b_runs.open()
    await ended_in_redis(b1)
    assert await poll_once(c) == 'ready'
    await ended(c1)

    assert handler.calls == [*names, 'a5', 'b1']
    assert bodies(tasks['a5'].result(), b1.result(), c1.result()) == [{'ran': 'a5'}, {'ran': 'b1'}, {'ran': 'b1'}]
    assert b.sent('claim') == ['follower', 'owner'] and c.sent('claim') == ['follower', 'follower']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_owner_whose_runs_are_all_interrupted_and_that_nobody_joined_in_redis_only_releases_its_generation(
    shared: Shared, source: str, coalescing_state: Any
) -> None:
    handler = Handler('async')
    cancel = TWO_SOURCES[source]()
    (a,) = processes(shared, handler, count=1)
    a.install(cancel)
    watch_a = Watch(a.wrapper)
    names = ['a1', 'a2', 'a3', 'a4']
    for name in names:
        handler.hold(name)
    a1 = named('a1', a.send())
    await wait_for(handler.gates['a1'].entered)
    tasks = {'a1': a1, **{name: named(name, a.send()) for name in [*names[1:], 'a5']}}
    await watch_a.joined_by(*names[1:], 'a5')
    for name in names:
        await wait_for(handler.gates[name].entered)
        await cancelled(cancel, name, tasks[name])
    await ended(tasks['a5'])  # it ran the endpoint itself
    await wait_for_abandoned_tasks()

    assert handler.calls == [*names, 'a5']
    assert a.replies == [('claim', 'owner'), ('release', 'value')]
    assert sorted(name.partition(':')[0] for name in shared.keys()) == ['gen']


# ------------------------------------------------------------------------------------------------ deadlines


@pytest.mark.asyncio
async def test_driver_whose_deadline_passed_while_it_polled_runs_alone_and_confirmed_requests_share(
    shared: Shared, handler: Handler, coalescing_state: Any
) -> None:
    a, b = processes(shared, handler, wait_timeout=10)
    clock = Clock().install(b.wrapper)
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')  # its deadline: 10s from now
    clock.advance(5, wake=False)
    b2 = named('b2', b.send())  # 15s from the start
    await watch_b.joined_by('b2')
    assert await poll_once(b) == 'pending'
    await b.polls.holding()
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    b.on_reply('poll', 'ready', lambda: clock.advance(6, wake=False))  # after b1's deadline, before b2's
    b.polls.release()
    await ended(b1, b2)
    assert handler.calls == ['a1', 'b1']
    assert bodies(b1.result(), b2.result()) == [{'ran': 'b1'}, {'ran': 'a1'}]


@pytest.mark.asyncio
async def test_driver_whose_deadline_passes_between_polls_hands_the_generation_on(
    shared: Shared, handler: Handler, coalescing_state: Any
) -> None:
    a, b = processes(shared, handler, wait_timeout=10)
    clock = Clock().install(b.wrapper)
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    clock.advance(5, wake=False)
    b2 = named('b2', b.send())
    await watch_b.joined_by('b2')
    assert await poll_once(b) == 'pending'
    await b.polls.holding()
    clock.advance(6, wake=False)
    b.polls.release()  # b1 finds its deadline passed: b2 takes over, without a claim of its own
    await ended(b1)
    await b.polls.holding()
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    assert await poll_once(b) == 'ready'
    await ended(b2)
    assert handler.calls == ['a1', 'b1'] and b.sent('claim') == ['follower']
    assert bodies(b1.result(), b2.result()) == [{'ran': 'b1'}, {'ran': 'a1'}]
    assert b.polls.seconds[0] <= 10 * 1.2 * 0.010 + 1e-9  # the first polls come soon


@pytest.mark.asyncio
async def test_owner_reply_that_arrives_at_the_drivers_deadline_goes_to_the_next_driver(
    shared: Shared, handler: Handler, monkeypatch: pytest.MonkeyPatch, coalescing_state: Any
) -> None:
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 100)  # on the test's clock, which moves while the claim runs
    (a,) = processes(shared, handler, count=1, wait_timeout=10)
    clock = Clock().install(a.wrapper)
    watch = Watch(a.wrapper)
    claim = a.hold('claim')
    a1 = named('a1', a.send())
    await wait_for(claim.entered)
    clock.advance(5, wake=False)
    a2 = named('a2', a.send())
    await watch.joined_by('a2')
    a.on_reply('claim', 'owner', lambda: clock.advance(5, wake=False))  # it comes at a1's deadline
    claim.open()
    await ended_in_redis(a1, a2)
    # a1 runs the endpoint alone; a2 runs it as the owner of the generation, never sharing a1's response.
    assert sorted(handler.calls) == ['a1', 'a2']
    assert bodies(a1.result(), a2.result()) == [{'ran': 'a1'}, {'ran': 'a2'}]
    assert a.replies == [('claim', 'owner'), ('finish', 'value')]


# ------------------------------------------------------------------------------------------------ sizes and payloads


def padded(size: int) -> Any:
    return lambda request, name: {'ran': name, 'pad': 'x' * size}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('writer', 'reader', 'pad', 'poll'),
    [
        pytest.param(50, 65536, 100, 'ready', id='too-large-for-the-owner'),  # a bypass marker
        pytest.param(65536, 100, 6000, 'too_large', id='payload-too-large-for-the-reader'),
        pytest.param(65536, 100, 1000, 'ready', id='body-too-large-for-the-reader'),
    ],
)
async def test_response_larger_than_a_process_shares_is_run_by_each_request_of_it(
    shared: Shared, handler: Handler, writer: int, reader: int, pad: int, poll: str, coalescing_state: Any
) -> None:
    handler.respond = padded(pad)
    a = Process(shared, handler.endpoint(), max_response_bytes=writer)
    b = Process(shared, handler.endpoint(), max_response_bytes=reader)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    assert await poll_once(b) == poll
    await ended(b1)
    assert handler.calls == ['a1', 'b1'] and b1.result().json()['ran'] == 'b1'


def result_key(shared: Shared, gen: str) -> str:
    (active,) = (text(name) for name in shared.admin.keys(f'{shared.prefix}coalesce:*:active'))
    return active.removesuffix('active') + f'result:{gen}'


def active_gen(shared: Shared) -> str:
    return shared.keys()['active'][0].partition('.')[0]


PAYLOADS = {
    'not-json': (lambda gen: 'not json', {}),
    'other-generation': (lambda gen: _encode_payload('1' * 16, 200, (), b'x', ()), {}),
    'status-not-shared-here': (lambda gen: _encode_payload(gen, 404, (), b'x', ()), {}),
    'set-cookie': (lambda gen: _encode_payload(gen, 200, ((b'set-cookie', b'a=b'),), b'x', ()), {}),
    'partial-content': (lambda gen: _encode_payload(gen, 206, (), b'x', ()), {}),
    'private': (lambda gen: _encode_payload(gen, 200, ((b'cache-control', b'private'),), b'x', ()), {'public': True}),
    'content-length-twice': (
        lambda gen: _encode_payload(gen, 200, ((b'content-length', b'1'), (b'content-length', b'1')), b'x', ()),
        {},
    ),
    'vary-digest-missing': (
        lambda gen: _encode_payload(gen, 200, ((b'vary', b'x-group'),), b'x', ()),
        {'public': True},
    ),
    'too-large-and-not-ascii': (lambda gen: 'é' * 10_000, {'max_response_bytes': 100}),
    # Vary digests that no writer makes: more than it writes, one name twice, a name that the Vary header does not hold.
    'vary-digests-too-many': (lambda gen: vary_payload(gen, [f'x-{n}' for n in range(17)]), {}),
    'vary-digest-twice': (lambda gen: vary_payload(gen, ['x-group'], ['x-group', 'x-group']), {}),
    'vary-digest-not-in-the-header': (lambda gen: vary_payload(gen, ['x-group'], ['x-other']), {}),
}
MALFORMED_PAYLOADS = {'not-json', 'other-generation', *(case for case in PAYLOADS if case.startswith('vary-digest'))}
MALFORMED_PAYLOADS.discard('vary-digest-missing')


def vary_payload(gen: str, header: list[str], digests: list[str] | None = None) -> str:
    """A payload whose Vary header names `header`, with a digest for each name of `digests` (by default, `header`)."""
    vary = tuple((name, 'a' * 64) for name in (header if digests is None else digests))
    return _encode_payload(gen, 200, ((b'vary', ', '.join(header).encode()),), b'x', vary)


@pytest.mark.asyncio
@pytest.mark.parametrize('case', PAYLOADS)
async def test_result_that_this_process_would_not_share_is_run_by_each_request_of_it(
    shared: Shared, handler: Handler, case: str, caplog: pytest.LogCaptureFixture, coalescing_state: Any
) -> None:
    payload, options = PAYLOADS[case]
    a, b = processes(shared, handler, **options)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    gen = active_gen(shared)
    shared.admin.set(result_key(shared, gen), payload(gen), px=2000)
    with caplog.at_level(logging.WARNING, logger='idemptx.coalescing'):
        await poll_once(b)
        await ended(b1)
        b2 = await following(b, 'b2')  # the same generation again: a warning is logged once
        await poll_once(b)
        await ended(b2)
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    assert handler.calls == ['a1', 'b1', 'b2']
    assert bodies(b1.result(), b2.result()) == [{'ran': 'b1'}, {'ran': 'b2'}]
    warnings = [r.getMessage() for r in caplog.records if 'was not in the format that idemptx writes' in r.getMessage()]
    assert len(warnings) == (1 if case in MALFORMED_PAYLOADS else 0)


@pytest.mark.asyncio
async def test_response_whose_vary_digests_do_not_fit_in_a_payload_is_published_as_a_bypass_marker(
    shared: Shared, handler: Handler, coalescing_state: Any
) -> None:
    names = [f'x-{letter}{"v" * 998}' for letter in 'abcdefghijklmnop']
    handler.respond = lambda request, name: JSONResponse({'ran': name}, headers={'Vary': ', '.join(names)})
    a, b = processes(shared, handler, public=True, max_response_bytes=20_000)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    assert await poll_once(b) == 'ready'
    await ended(b1)
    gen = shared.keys()
    (payload,) = (value for name, (value, _) in gen.items() if name.startswith('result:'))
    assert json.loads(payload)['kind'] == 'bypass'
    assert handler.calls == ['a1', 'b1']


@pytest.mark.asyncio
@pytest.mark.parametrize('header', KEEPING_HEADERS)
async def test_response_that_a_header_keeps_from_others_whatever_the_case_of_its_name_is_not_shared_across_processes(
    shared: Shared, handler: Handler, header: str, coalescing_state: Any
) -> None:
    kept = KEEPING_HEADERS[header]
    names = [kept.name]  # not the lowercase name that Starlette writes
    handler.respond = responding_with(header, names)
    a, b = processes(shared, handler, **kept.options)
    first, second = kept.requests
    gate = handler.hold('a1')
    a1 = named('a1', a.send(headers=first))
    await wait_for(gate.entered)
    b.polls.auto = False
    b1 = named('b1', b.send(headers=second))
    await b.polls.holding()
    assert (a.sent('claim'), b.sent('claim')) == (['owner'], ['follower'])
    gate.open()
    await ended_in_redis(a1)
    assert await poll_once(b) == 'ready'
    await ended(b1)
    (payload,) = (value for name, (value, _) in shared.keys().items() if name.startswith('result:'))
    published = json.loads(payload)
    if header == 'vary':  # shared with the requests that send the values it varies on only
        expected = coalescing._vary_digest('x-group', ((b'x-group', first['x-group'].encode()),))
        assert published['kind'] == 'snapshot'
        assert published['vary'] == [['x-group', expected]]
    else:
        assert published['kind'] == 'bypass'
    assert handler.calls == ['a1', 'b1']
    for response, name in ((a1.result(), 'a1'), (b1.result(), 'b1')):
        assert response.content == name.encode()
        assert response.headers.get_list(kept.name) == [value for _, value in keeping_lines(header, names, name)]


# ------------------------------------------------------------------------------------------------ identity


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'other',
    [
        pytest.param({}, id='nothing'),
        pytest.param({'namespace': 'other'}, id='namespace'),
        pytest.param({'prefix': 'idemptx-test:other:'}, id='prefix'),
        pytest.param({'route': {'status_code': 201}}, id='route'),
        pytest.param({'path': '/s'}, id='path'),
    ],
)
async def test_processes_that_differ_in_what_tells_their_requests_apart_do_not_share(
    shared: Shared, handler: Handler, other: dict[str, Any], coalescing_state: Any
) -> None:
    a = Process(shared, handler.endpoint())
    other = dict(other)  # the parameter itself is the same object in each run of the test
    prefix = other.pop('prefix', None)
    if prefix is not None:  # a backend object of its own, in this run
        other['backend'] = shared.backend(prefix=f'{shared.prefix}{prefix}')
    b = Process(shared, handler.endpoint(), **other)
    a1 = await leading(handler, a, 'a1')
    if not other:  # the same in every way: b1 joins a1's generation, and gets its response
        b1 = await following(b, 'b1')
        handler.gates['a1'].open()
        await ended_in_redis(a1)
        b.polls.auto = True
        b.polls.release()
        await ended(b1)
        assert b1.result().json() == {'ran': 'a1'} and handler.calls == ['a1']
        return
    response = await asyncio.wait_for(named('b1', b.send()), STEP_TIMEOUT)
    assert response.json() == {'ran': 'b1'} and b.sent('claim') == ['owner']
    handler.gates['a1'].open()
    await ended_in_redis(a1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('options', 'second'),
    [
        pytest.param({'public': True}, {'headers': {'host': 'other.example'}}, id='host-on-a-public-route'),
        pytest.param({}, {'url': 'https://testserver/r'}, id='scheme'),
        pytest.param({}, {'root_path': '/v1'}, id='root-path'),
        pytest.param({}, {'url': '/%72'}, id='raw-path'),
    ],
)
async def test_requests_of_two_processes_that_differ_only_in_their_host_scheme_or_paths_claim_generations_of_their_own(
    shared: Shared, handler: Handler, options: dict[str, Any], second: dict[str, Any], coalescing_state: Any
) -> None:
    a, b = processes(shared, handler, **options)
    transport = httpx.ASGITransport(app=b.app, root_path=second.get('root_path', ''))
    async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as client:
        a1 = await leading(handler, a, 'a1')
        b1 = named('b1', lambda: client.get(second.get('url', '/r'), headers=second.get('headers')))
        await wait_until(lambda: b.sent('claim'))  # as the owner of a generation of its own, b1 runs at once
        handler.gates['a1'].open()
        await ended_in_redis(a1, b1)
    assert (a.sent('claim'), b.sent('claim')) == (['owner'], ['owner'])
    assert bodies(a1.result(), b1.result()) == [{'ran': 'a1'}, {'ran': 'b1'}]
    assert handler.calls == ['a1', 'b1']


def page_of(item: Any) -> Any:
    """A model that a class statement defines in a function: each one has the same module and qualified name."""

    class Page(BaseModel):
        items: list[item]  # type: ignore[valid-type]

    return Page


def rows_of(item: Any) -> Any:
    """A dataclass that a class statement defines in a function."""

    @dataclass
    class Rows:
        items: list[item]  # type: ignore[valid-type]

    return Rows


def response_models(case: str) -> tuple[Any, Any]:
    """Two response models of one name, or one repr, that output other fields of {'a': 1, 'b': 2}: a then b."""
    if case == 'generic-model':
        return Page[FirstItem], Page[SecondItem]  # type: ignore[valid-type]
    if case == 'model-made-in-a-function':
        return page_of(FirstItem), page_of(SecondItem)
    if case == 'dataclass-made-in-a-function':
        return rows_of(FirstItem), rows_of(SecondItem)
    if case == 'create-model':
        # In this module, which holds another Page.
        return tuple(create_model('Page', items=(list[item], ...)) for item in (FirstItem, SecondItem))  # type: ignore[return-value,valid-type]
    if case == 'concrete-name':
        return FirstNamedPage, SecondNamedPage
    aliases = [typing_extensions.TypeAliasType('Items', list[item]) for item in (FirstItem, SecondItem)]  # type: ignore[valid-type]
    if case == 'type-alias':
        return aliases[0], aliases[1]
    if case == 'annotated-type-alias':
        return Annotated[aliases[0], Field(description='rows')], Annotated[aliases[1], Field(description='rows')]
    # A serializer of the same repr, whose return type is Page[Item] of either module.
    serializers = [pydantic.PlainSerializer(list, return_type=list[Page[item]]) for item in (FirstItem, SecondItem)]  # type: ignore[valid-type]
    return Annotated[list[Page[BothItem]], serializers[0]], Annotated[list[Page[BothItem]], serializers[1]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'case',
    [
        'generic-model',
        'convertor',
        'model-made-in-a-function',
        'dataclass-made-in-a-function',
        'create-model',
        'concrete-name',
        'type-alias',
        'annotated-type-alias',
        'serializer',
    ],
)
async def test_routes_that_differ_in_what_their_names_or_templates_hide_do_not_share(
    shared: Shared, handler: Handler, case: str, coalescing_state: Any
) -> None:
    # Page[Item] of two modules: one name, two models that output other fields; and so with a name of its own that names
    # the argument's class only, NamedPageItem. /{x:int} and /{x:str}: one template, two values of x for /01. A model or
    # a dataclass defined in a function, or made by create_model under a name that this module holds another class
    # under, for Item of either module, a type alias of list[Item] of either module, bare or in Annotated, and a
    # serializer whose return type names Item of either module: one name, or one repr, and no form that is the same in
    # every process, so their requests are coalesced within each process only.
    if case == 'convertor':
        handler.respond = lambda request, name: {'ran': name, 'x': request.path_params['x']}
        left, right = {'path': '/{x:int}'}, {'path': '/{x:str}'}
        path, expected = '/01', [{'ran': 'a1', 'x': 1}, {'ran': 'b1', 'x': '01'}]
    else:
        both: Any = [{'a': 1, 'b': 2}]
        outputs: list[Any] = [[{'a': 1}], [{'b': 2}]]
        if case not in ('type-alias', 'annotated-type-alias'):
            both, outputs = {'items': both}, [{'items': rows} for rows in outputs]
        if case == 'serializer':
            both, outputs = [both], [[body] for body in outputs]
        handler.respond = lambda request, name: both
        left, right = ({'route': {'response_model': model}} for model in response_models(case))
        path, expected = '/r', outputs
    in_redis = case in ('convertor', 'generic-model', 'concrete-name')
    a, b = Process(shared, handler.endpoint(), **left), Process(shared, handler.endpoint(), **right)
    gate = handler.hold('a1')
    a1 = named('a1', a.send(path))
    await wait_for(gate.entered)
    response = await asyncio.wait_for(named('b1', b.send(path)), STEP_TIMEOUT)
    # A generation of its own each, never one in common; or, coalesced within each process only, none.
    assert [a.sent('claim'), b.sent('claim')] == ([['owner'], ['owner']] if in_redis else [[], []])
    gate.open()
    await ended_in_redis(a1)
    assert handler.calls == ['a1', 'b1']
    assert [a1.result().json(), response.json()] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['generic-model', 'concrete-name'])
async def test_routes_with_the_same_generic_model_share(
    shared: Shared, handler: Handler, case: str, coalescing_state: Any
) -> None:
    # What tells the generic models of the test above apart: the same one in both processes, b1 joins the generation
    # of a1, and gets its response.
    handler.respond = lambda request, name: {'items': [{'a': 1, 'b': 2}]}
    model = response_models(case)[0]
    a, b = (Process(shared, handler.endpoint(), route={'response_model': model}) for _ in range(2))
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    b.polls.release()
    await ended(b1)
    assert [a1.result().json(), b1.result().json()] == [{'items': [{'a': 1}]}] * 2 and handler.calls == ['a1']


class EqualBackend(RedisBackend):
    """Every two of them compare equal, whatever their prefixes."""

    def __eq__(self, other: object) -> bool:
        return True

    def __hash__(self) -> int:
        return 0


class AsyncEqualBackend(AsyncRedisBackend):
    def __eq__(self, other: object) -> bool:
        return True

    def __hash__(self) -> int:
        return 0


@pytest.mark.asyncio
@pytest.mark.parametrize('same_prefix', [False, True], ids=['other-prefix', 'same-prefix'])
async def test_backends_that_compare_equal_with_other_prefixes_are_told_apart(
    shared: Shared, handler: Handler, same_prefix: bool, coalescing_state: Any
) -> None:
    kind = AsyncEqualBackend if shared.is_async else EqualBackend
    first = kind(shared.client(), prefix=shared.prefix)
    second = kind(shared.client(), prefix=shared.prefix if same_prefix else f'{shared.prefix}other:')
    assert first == second
    a = Process(shared, handler.endpoint(), backend=first)
    b = Process(shared, handler.endpoint(), backend=second)
    assert a.ops.adapter is not b.ops.adapter and a.ops.breaker is not b.ops.breaker
    a1 = await leading(handler, a, 'a1')
    b.polls.auto = False
    b1 = named('b1', b.send())
    if same_prefix:  # two backend objects, one prefix: their processes share
        await b.polls.holding()
        handler.gates['a1'].open()
        await ended_in_redis(a1)
        b.polls.auto = True
        b.polls.release()
    await ended(b1)
    assert b1.result().json() == {'ran': 'a1' if same_prefix else 'b1'}
    assert b.sent('claim') == ['follower' if same_prefix else 'owner']
    handler.gates['a1'].open()
    await ended_in_redis(a1)


@pytest.mark.asyncio
async def test_endpoints_of_one_backend_object_share_its_adapter_and_breaker(shared: Shared, handler: Handler) -> None:
    backend = shared.backend()
    a = Process(shared, handler.endpoint(), backend=backend)
    b = Process(shared, handler.endpoint(), backend=backend, path='/s')
    assert a.ops.adapter is b.ops.adapter and a.ops.breaker is b.ops.breaker


@pytest.mark.asyncio
@pytest.mark.parametrize(('namespaces', 'expected'), [(('tests', 'tests'), 'eu'), (('tests/eu', 'tests/us'), 'us')])
async def test_apps_reading_different_data_share_unless_their_namespaces_differ(
    shared: Shared, namespaces: tuple[str, str], expected: str, coalescing_state: Any
) -> None:
    # One factory, two deployments: only the namespace tells them apart, as docs/coalescing.md says.
    handlers = {'eu': Handler('async'), 'us': Handler('async')}
    for region, handler in handlers.items():
        handler.respond = lambda request, name, region=region: {'data': region}
    a = Process(shared, handlers['eu'].endpoint(), namespace=namespaces[0])
    b = Process(shared, handlers['us'].endpoint(), namespace=namespaces[1])
    gate = handlers['eu'].hold('a1')
    a1 = named('a1', a.send())
    await wait_for(gate.entered)
    b.polls.auto = True
    b1 = named('b1', b.send())
    if expected == 'eu':
        await wait_until(lambda: b.sent('claim') == ['follower'])
    else:
        await ended(b1)
    gate.open()
    await ended_in_redis(a1, b1)
    assert b1.result().json() == {'data': expected}


@pytest.mark.asyncio
async def test_route_that_cannot_be_told_apart_in_every_process_is_coalesced_within_the_process_only(
    shared: Shared, handler: Handler, caplog: pytest.LogCaptureFixture, coalescing_state: Any
) -> None:
    (a,) = processes(shared, handler, count=1, route={'response_model': Annotated[dict[str, Any], object()]})
    watch = Watch(a.wrapper)
    with caplog.at_level(logging.WARNING, logger='idemptx.coalescing'):
        gate = handler.hold('a1')
        a1 = named('a1', a.send())
        await wait_for(gate.entered)
        a2 = named('a2', a.send())
        await watch.joined_by('a2')
        gate.open()
        await ended_in_redis(a1, a2)
        await named('a3', a.send())
    assert handler.calls == ['a1', 'a3'] and a2.result().json() == {'ran': 'a1'}
    assert a.replies == []
    warnings = [r.getMessage() for r in caplog.records if 'cannot be encoded the same way' in r.getMessage()]
    assert len(warnings) == 1


class Renamed(BaseModel):
    """A model whose module holds another one under its name for a while (see the test below)."""

    a: int


# The model that takes the name of Renamed in this module, as its module and qualified name say.
Replacement = create_model('Renamed', __module__=__name__, b=(int, ...))


@pytest.mark.asyncio
async def test_route_whose_model_its_module_holds_no_more_under_its_name_is_coalesced_within_the_process_only(
    shared: Shared, handler: Handler, caplog: pytest.LogCaptureFixture, coalescing_state: Any
) -> None:
    # The identity of a's route, made by its first request, names Renamed, found under its name then. While the module
    # holds Replacement under that name, b's route, whose model it is, is named the same way: a's requests are coalesced
    # within the process only, never in the generation of b's, until the module holds Renamed again.
    handler.respond = lambda request, name: {'a': 1, 'b': 2}
    a = Process(shared, handler.endpoint(), route={'response_model': Renamed})
    b = Process(shared, handler.endpoint(), route={'response_model': Replacement})
    with caplog.at_level(logging.WARNING, logger='idemptx.coalescing'):
        assert (await named('a0', a.send())).json() == {'a': 1} and a.sent('claim') == ['owner']
        with pytest.MonkeyPatch.context() as patch:
            patch.setitem(globals(), 'Renamed', Replacement)
            gate = handler.hold('a1')
            a1 = named('a1', a.send())
            await wait_for(gate.entered)
            response = await asyncio.wait_for(named('b1', b.send()), STEP_TIMEOUT)
            gate.open()
            await ended_in_redis(a1)
        assert [a.sent('claim'), b.sent('claim')] == [['owner'], ['owner']]
        assert [a1.result().json(), response.json()] == [{'a': 1}, {'b': 2}]
        await ended_in_redis(named('a2', a.send()))
    assert handler.calls == ['a0', 'a1', 'b1', 'a2'] and a.sent('claim') == ['owner', 'owner']
    warnings = [r.getMessage() for r in caplog.records if 'cannot be encoded the same way' in r.getMessage()]
    assert len(warnings) == 1


# A model made with create_model and bound in this module under the name it was made with, as a class written here is.
Bound = create_model('Bound', __module__=__name__, ran=(str, ...))
# A model made with create_model under a name that this module does not hold it under.
Unbound = create_model('Elsewhere', __module__=__name__, ran=(str, ...))
# Another model made under the name of Bound, which this module may hold under that name instead.
Rebound = create_model('Bound', __module__=__name__, ran=(str, ...))


def made_by_a_factory(name: str) -> Any:
    """A model that create_model makes in a function, which returns it."""
    return create_model(name, __module__=__name__, ran=(str, ...))


# A model that a factory made, bound in this module under the name it was made with, and one bound under another name.
Made = made_by_a_factory('Made')
Remade = made_by_a_factory('Made')


def defined_in_a_function() -> Any:
    """A model that a class statement defines in the body of a function, which returns it."""

    class Defined(BaseModel):
        ran: str

    return Defined


# Bound in this module under its name, but its qualified name holds '<locals>': it cannot be found by it.
Defined = defined_in_a_function()

MODELS = {
    'bound': Bound,
    'not-bound': Unbound,
    'factory-bound': Made,
    'factory-not-bound': Remade,
    'class-in-a-function': Defined,
}


@pytest.mark.asyncio
@pytest.mark.parametrize('model', MODELS)
async def test_model_made_with_create_model_is_coalesced_across_processes_if_its_module_holds_it_under_its_name(
    shared: Shared, handler: Handler, model: str, caplog: pytest.LogCaptureFixture, coalescing_state: Any
) -> None:
    # The identity of a route names its model by module and qualified name: a model that create_model made, at the top
    # level or in a function that returns it, is found there if its module holds it under the name it was made with, as
    # a class written there is, and its requests are coalesced across processes; one that its module does not hold
    # under that name, or a class that a class statement defines in a function, within each process only.
    handler.respond = lambda request, name: [{'ran': name}]
    kind = MODELS[model]
    found = model in ('bound', 'factory-bound')
    a, b = processes(shared, handler, route={'response_model': list[kind]})  # type: ignore[valid-type]
    with caplog.at_level(logging.WARNING, logger='idemptx.coalescing'):
        gate = handler.hold('a1')
        a1 = named('a1', a.send())
        await wait_for(gate.entered)
        if found:
            b1 = await following(b, 'b1')
        else:
            b1 = named('b1', b.send())
            await ended(b1)
        gate.open()
        await ended_in_redis(a1)
        b.polls.release()
        await ended(b1)
    assert a1.result().json() == [{'ran': 'a1'}]
    if found:
        assert b1.result().json() == [{'ran': 'a1'}] and handler.calls == ['a1']
        assert [a.sent('claim'), b.sent('claim')] == [['owner'], ['follower']]
    else:
        assert b1.result().json() == [{'ran': 'b1'}] and handler.calls == ['a1', 'b1']
        assert a.replies == b.replies == []
    warnings = [r.getMessage() for r in caplog.records if 'cannot be encoded the same way' in r.getMessage()]
    assert len(warnings) == (0 if found else 2)


def change_of(change: str, patch: pytest.MonkeyPatch) -> None:
    """
    What may change while a flight follows another process's generation: this module holds the model of its route,
    Bound, under its name no more ('unbound'), or holds another model there ('rebound'); or nothing ('none').
    """
    if change == 'unbound':
        patch.delitem(globals(), 'Bound')
    elif change == 'rebound':
        patch.setitem(globals(), 'Bound', Rebound)


CHANGES = ['none', 'unbound', 'rebound']


@pytest.mark.asyncio
@pytest.mark.parametrize('change', CHANGES)
async def test_request_that_may_no_longer_follow_another_process_does_not_join_a_flight_that_follows_one(
    shared: Shared, handler: Handler, change: str, caplog: pytest.LogCaptureFixture, coalescing_state: Any
) -> None:
    # b1 follows the generation of a1. Then the request that b2 is may no longer be coalesced across processes (see
    # change_of): it must not get the outcome of a generation of another process, so it does not join the flight of
    # b1, the same request, and runs the endpoint in a flight of its own beside it, which b3 joins. With nothing
    # changed, it joins the flight of b1, and gets the response of a1.
    handler.respond = lambda request, name: [{'ran': name}]
    a, b = processes(shared, handler, route={'response_model': list[Bound]})
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    with caplog.at_level(logging.WARNING, logger='idemptx.coalescing'), pytest.MonkeyPatch.context() as patch:
        change_of(change, patch)
        if change == 'none':
            b2 = named('b2', b.send())
            await watch_b.joined_by('b2')
            assert await poll_once(b) == 'pending'  # which confirms b2
        else:
            gate = handler.hold('b2')
            b2 = named('b2', b.send())
            await wait_for(gate.entered)
            b3 = named('b3', b.send())
            await watch_b.joined_by('b3')  # the flight of b2, beside that of b1
            gate.open()
            await ended(b2, b3)
            assert bodies(b2.result(), b3.result()) == [[{'ran': 'b2'}]] * 2
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    await b.polls.holding()
    b.polls.release()
    await ended(b1, b2)
    assert [a1.result().json(), b1.result().json()] == [[{'ran': 'a1'}]] * 2
    assert b2.result().json() == ([{'ran': 'a1'}] if change == 'none' else [{'ran': 'b2'}])
    assert handler.calls == (['a1'] if change == 'none' else ['a1', 'b2']) and b.sent('claim') == ['follower']
    warnings = [r.getMessage() for r in caplog.records if 'cannot be encoded the same way' in r.getMessage()]
    assert len(warnings) == (1 if change in ('unbound', 'rebound') else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize('change', CHANGES)
async def test_next_round_of_a_flight_claims_only_if_its_requests_may_still_follow_another_process(
    shared: Shared, handler: Handler, change: str, caplog: pytest.LogCaptureFixture, coalescing_state: Any
) -> None:
    # b2 joined the flight of b1, which follows the generation of a1, too late to get its outcome: it goes on in the
    # next round of the flight, which claims again, while a2 runs a new generation. If the request may no longer be
    # coalesced across processes by then (see change_of), that round claims nothing and runs the endpoint within the
    # process: what let b2 join the flight is checked again before each claim. With nothing changed, it follows the
    # generation of a2.
    handler.respond = lambda request, name: [{'ran': name}]
    a, b = processes(shared, handler, route={'response_model': list[Bound]})
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    b2 = named('b2', b.send())
    await watch_b.joined_by('b2')  # after the last reply about the generation of a1: none confirms it
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    a2 = await leading(handler, a, 'a2')
    with caplog.at_level(logging.WARNING, logger='idemptx.coalescing'), pytest.MonkeyPatch.context() as patch:
        change_of(change, patch)
        assert await poll_once(b) == 'ready'
        await ended(b1)
        if change == 'none':
            await wait_until(lambda: b.sent('claim') == ['follower', 'follower'])
        else:
            await ended(b2)
    handler.gates['a2'].open()
    await ended_in_redis(a2)
    if change == 'none':
        await b.polls.holding()
        b.polls.release()
        await ended(b2)
    assert [a1.result().json(), b1.result().json(), a2.result().json()] == [
        [{'ran': 'a1'}],
        [{'ran': 'a1'}],
        [{'ran': 'a2'}],
    ]
    if change == 'none':
        assert b2.result().json() == [{'ran': 'a2'}] and handler.calls == ['a1', 'a2']
        assert b.sent('claim') == ['follower', 'follower']
    else:
        assert b2.result().json() == [{'ran': 'b2'}] and handler.calls == ['a1', 'a2', 'b2']
        assert b.sent('claim') == ['follower']
    warnings = [r.getMessage() for r in caplog.records if 'cannot be encoded the same way' in r.getMessage()]
    assert len(warnings) == (1 if change in ('unbound', 'rebound') else 0)


@pytest.mark.asyncio
async def test_model_rebound_under_its_name_while_a_generation_runs_is_kept_apart_by_a_namespace_of_its_own(
    shared: Shared, handler: Handler, coalescing_state: Any
) -> None:
    # The name of a model says the same thing in every process that takes part in a generation, until its last
    # response is handed out: a model swapped for another under the same name while one runs needs a namespace of its
    # own. Here this module holds Rebound under the name of Bound while a1, whose route has Bound, runs a generation:
    # a2, whose model is no longer found under its name, runs beside it within its process, and b1, whose route has
    # Rebound, in a namespace of its own, claims a generation of its own.
    handler.respond = lambda request, name: [{'ran': name}]
    a = Process(shared, handler.endpoint(), route={'response_model': list[Bound]})
    b = Process(shared, handler.endpoint(), namespace='tests-v2', route={'response_model': list[Rebound]})
    a1 = await leading(handler, a, 'a1')
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(globals(), 'Bound', Rebound)
        a2 = await asyncio.wait_for(named('a2', a.send()), STEP_TIMEOUT)
        b1 = await asyncio.wait_for(named('b1', b.send()), STEP_TIMEOUT)
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    assert bodies(a1.result(), a2, b1) == [[{'ran': 'a1'}], [{'ran': 'a2'}], [{'ran': 'b1'}]]
    assert [a.sent('claim'), b.sent('claim')] == [['owner'], ['owner']]


# ------------------------------------------------------------------------------------------------ sealing


class Terminal:
    """Holds the steps that end the generation of the next flights of a process that seal, until the test opens it."""

    def __init__(self, process: Process) -> None:
        self.entered = asyncio.Event()
        self.opened = asyncio.Event()
        process.hooks.before_terminal = self.wait

    async def wait(self, flight: Any) -> None:
        self.entered.set()
        await self.opened.wait()


@pytest.mark.asyncio
async def test_request_that_arrives_while_a_generation_ends_waits_for_it_then_claims_a_new_one(
    shared: Shared, handler: Handler, coalescing_state: Any
) -> None:
    a, b = processes(shared, handler)
    watch_a = Watch(a.wrapper)
    terminal = Terminal(a)
    a1 = await leading(handler, a, 'a1')
    a2 = named('a2', a.send())
    await watch_a.joined_by('a2')
    handler.gates['a1'].open()
    await wait_for(terminal.entered)
    b1 = await following(b, 'b1')  # joins the generation, which has not ended yet
    gen = active_gen(shared)
    finish, claim = a.hold_reply('finish'), a.hold('claim')
    shared.admin.script_load(_SCRIPTS['finish'])  # so that the reply held is that of FINISH, not a NOSCRIPT before it
    a3 = named('a3', a.send())  # a new flight, after the sealed one
    await wait_until(lambda: len(watch_a.drove) == 2)
    assert not a2.done() and not a3.done()  # nobody has the response before the generation ended
    terminal.opened.set()
    await wait_for(finish.entered)
    # The generation ended in Redis, but a does not know it yet: a3 has not tried to claim, and nobody has the response.
    keys = shared.keys()
    assert 'active' not in keys and f'result:{gen}' in keys
    assert not claim.entered.is_set() and not a1.done() and not a2.done()
    finish.open()
    await wait_for(claim.entered)
    assert a.replies[:2] == [('claim', 'owner'), ('finish', 'value')]  # a3 claims only once the end is known
    claim.open()
    await ended_in_redis(a1, a2, a3)
    assert await poll_once(b) == 'ready'
    await ended(b1)
    assert handler.calls == ['a1', 'a3']
    assert bodies(a2.result(), a3.result(), b1.result()) == [{'ran': 'a1'}, {'ran': 'a3'}, {'ran': 'a1'}]
    # The outcome of a1 is published in the background, before or after a3 claims (see the next test). That of a3 is
    # not, as no other process joined its generation, and nothing else is sent.
    assert Counter(a.replies) == Counter({('claim', 'owner'): 2, ('finish', 'value'): 2, ('publish', 'value'): 1})


@pytest.mark.asyncio
@pytest.mark.parametrize('published', ['before-claim', 'after-claim', 'after-finish'])
async def test_outcome_goes_to_the_followers_of_its_generation_whenever_the_next_one_is_claimed(
    shared: Shared, handler: Handler, published: str, coalescing_state: Any
) -> None:
    # Once FINISH ended the generation of a1, its PUBLISH, in the background, and the CLAIM of a3, the next request of
    # the process, are under way at once, and Redis may run either first: PUBLISH comes before that CLAIM, after it, or
    # even once the generation of a3 has ended too. Whatever the order, b1, which followed a1, gets the response of a1,
    # and a request that arrived once a1 was answered never does: c1 follows a3, and b2, which joined b1 in its process,
    # goes on to the generation of a3, or, if that one has ended, to one of its own.
    a, b, c = processes(shared, handler, count=3)
    watch_a, watch_b = Watch(a.wrapper), Watch(b.wrapper)
    terminal = Terminal(a)
    a1 = await leading(handler, a, 'a1')
    a2 = named('a2', a.send())
    await watch_a.joined_by('a2')
    b1 = await following(b, 'b1')
    publish, claim, gate = a.hold('publish'), a.hold('claim'), handler.hold('a3')
    handler.gates['a1'].open()
    await wait_for(terminal.entered)
    a3 = named('a3', a.send())
    await wait_until(lambda: watch_a.drove == ['a1', 'a3'])
    terminal.opened.set()
    await wait_for(publish.entered)
    await wait_for(claim.entered)  # the generation of a1 ended, and neither command was sent
    await ended(a1, a2)

    if published == 'before-claim':
        publish.open()
        await wait_until(lambda: a.sent('publish') == ['value'])
    claim.open()
    await wait_for(gate.entered)
    assert a.sent('claim') == ['owner', 'owner']
    b2 = named('b2', b.send())
    await watch_b.joined_by('b2')
    c1 = await following(c, 'c1')
    if published == 'after-finish':
        gate.open()
        await ended(a3)
        await wait_until(lambda: a.sent('publish') == ['value'])  # the outcome of a3, for c1
    if published != 'before-claim':
        assert await poll_once(b) == 'closed'  # b1 waits for the outcome of a1, whatever became of the next generation
        await b.polls.holding()
        publish.open()
        await wait_until(lambda: len(a.sent('publish')) == (2 if published == 'after-finish' else 1))
    assert await poll_once(b) == 'ready'
    await ended(b1)
    if published != 'after-finish':
        await b.polls.holding()  # b2 follows a3
        gate.open()
        await ended_in_redis(a3)
        assert await poll_once(b) == 'ready'
    assert await poll_once(c) == 'ready'
    await ended(b2, c1)

    assert bodies(a1.result(), a2.result(), b1.result()) == [{'ran': 'a1'}] * 3
    assert bodies(a3.result(), c1.result()) == [{'ran': 'a3'}] * 2
    own = published == 'after-finish'  # nobody ran the endpoint any more when b2 claimed
    assert b2.result().json() == {'ran': 'b2' if own else 'a3'}
    assert handler.calls == (['a1', 'a3', 'b2'] if own else ['a1', 'a3'])
    assert b.sent('claim') == ['follower', 'owner' if own else 'follower'] and c.sent('claim') == ['follower']
    assert [op for op, _ in a.replies] == {
        'before-claim': ['claim', 'finish', 'publish', 'claim', 'finish', 'publish'],
        'after-claim': ['claim', 'finish', 'claim', 'publish', 'finish', 'publish'],
        'after-finish': ['claim', 'finish', 'claim', 'finish', 'publish', 'publish'],
    }[published]
    assert not {'active', 'joined'} & set(shared.keys())


@pytest.mark.asyncio
async def test_request_after_a_run_that_completed_never_gets_its_response(
    shared: Shared, handler: Handler, coalescing_state: Any
) -> None:
    data = ['old']
    handler.respond = lambda request, name: {'data': data[0], 'ran': name}
    a, b = processes(shared, handler)
    watch_a = Watch(a.wrapper)
    a1 = await leading(handler, a, 'a1')
    a2 = named('a2', a.send())
    await watch_a.joined_by('a2')
    handler.gates['a1'].open()
    await ended_in_redis(a1, a2)
    a3 = await asyncio.wait_for(named('a3', a.send()), STEP_TIMEOUT)  # completes before the data changes
    data[0] = 'new'
    a4 = await asyncio.wait_for(named('a4', a.send()), STEP_TIMEOUT)
    b1 = await asyncio.wait_for(named('b1', b.send()), STEP_TIMEOUT)
    assert [r.json()['data'] for r in (a2.result(), a3, a4, b1)] == ['old', 'old', 'new', 'new']


@pytest.mark.asyncio
async def test_steps_that_end_a_generation_take_one_operation_timeout_then_release_it_in_the_background(
    shared: Shared, handler: Handler, monkeypatch: pytest.MonkeyPatch, coalescing_state: Any
) -> None:
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', 0.05)
    a, b = processes(shared, handler)
    watch_a = Watch(a.wrapper)
    a1 = await leading(handler, a, 'a1')
    a2 = named('a2', a.send())
    await watch_a.joined_by('a2')
    finish = a.hold('finish')
    handler.gates['a1'].open()
    await ended(a1, a2)  # FINISH gave up on: the requests have the response all the same
    assert bodies(a1.result(), a2.result()) == [{'ran': 'a1'}] * 2
    assert finish.entered.is_set()
    await wait_until(lambda: ('release', 'value') in a.replies)
    finish.open()
    await wait_for_abandoned_tasks()
    assert a.sent('finish') == ['timeout'] and sorted(shared.keys()) == ['gen']
    response = await asyncio.wait_for(named('b1', b.send()), STEP_TIMEOUT)
    assert response.json() == {'ran': 'b1'} and b.sent('claim') == ['owner']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_successor_of_a_cancelled_successor_waits_for_the_flight_before_them(
    shared: Shared, handler: Handler, source: str, coalescing_state: Any
) -> None:
    cancel = TWO_SOURCES[source]()
    (a,) = processes(shared, handler, count=1)
    a.install(cancel)
    watch = Watch(a.wrapper)
    terminal = Terminal(a)
    a1 = asyncio.wait_for(named('a1', a.send()), STEP_TIMEOUT)
    a1 = asyncio.ensure_future(a1)
    await wait_for(terminal.entered)
    a2 = named('a2', a.send())
    await wait_until(lambda: watch.drove == ['a1', 'a2'])
    a3 = named('a3', a.send())
    await watch.joined_by('a3')
    await cancelled(cancel, 'a2', a2)
    await wait_until(lambda: watch.drove == ['a1', 'a2', 'a3'])
    assert a.sent('claim') == ['owner']  # a3 waits for a1's flight before it claims
    terminal.opened.set()
    await ended_in_redis(a1, a3)
    assert handler.calls == ['a1', 'a3']
    assert a.replies == [('claim', 'owner'), ('finish', 'value'), ('claim', 'owner'), ('finish', 'value')]


@pytest.mark.asyncio
async def test_flight_whose_generation_is_ending_keeps_its_place_in_max_in_flight(
    shared: Shared, handler: Handler, coalescing_state: Any
) -> None:
    (a,) = processes(shared, handler, count=1, max_in_flight=1)
    finish = a.hold('finish')
    k1 = named('k1', a.send())
    await wait_for(finish.entered)
    registry = a.coalescer._registry()
    assert registry.flights == {} and len(registry.slots) == 1
    k2 = await asyncio.wait_for(named('k2', a.send('/r?other')), STEP_TIMEOUT)  # runs alone: no place left
    assert k2.json() == {'ran': 'k2'} and a.replies == [('claim', 'owner')]  # k1's claim only
    finish.open()
    await ended(k1)
    assert registry.slots == {}
    k3 = await asyncio.wait_for(named('k3', a.send('/r?other')), STEP_TIMEOUT)
    assert k3.json() == {'ran': 'k3'} and a.sent('claim') == ['owner', 'owner']


# ------------------------------------------------------------------------------------------------ Vary


@pytest.mark.asyncio
async def test_response_of_another_process_goes_only_to_requests_with_the_values_it_varies_on(
    shared: Shared, handler: Handler, coalescing_state: Any
) -> None:
    handler.respond = lambda request, name: JSONResponse({'ran': name}, headers={'Vary': 'X-Group'})
    a, b = processes(shared, handler, public=True)
    watch_b = Watch(b.wrapper)
    a1 = handler.hold('a1')
    a1_task = named('a1', a.send(headers={'x-group': 'red'}))
    await wait_for(a1.entered)
    b.polls.auto = False
    b1 = named('b1', b.send(headers={'x-group': 'blue'}))
    await b.polls.holding()
    b2 = named('b2', b.send(headers={'x-group': 'red'}))
    b3 = named('b3', b.send(headers={'x-group': 'blue2'}))
    await watch_b.joined_by('b2', 'b3')
    assert await poll_once(b) == 'pending'
    await b.polls.holding()
    a1.open()
    await ended_in_redis(a1_task)
    assert await poll_once(b) == 'ready'
    await ended(b1, b2, b3)
    assert sorted(handler.calls) == ['a1', 'b1', 'b3']
    assert bodies(b1.result(), b2.result(), b3.result()) == [{'ran': 'b1'}, {'ran': 'a1'}, {'ran': 'b3'}]


# ------------------------------------------------------------------------------------------------ the next round


@pytest.mark.asyncio
async def test_requests_that_joined_too_late_for_a_result_go_on_in_the_next_round(
    shared: Shared, handler: Handler, coalescing_state: Any
) -> None:
    a, b = processes(shared, handler)
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    b2, b3 = named('b2', b.send()), named('b3', b.send())
    await watch_b.joined_by('b2', 'b3')
    gate = handler.hold('b2')
    assert await poll_once(b) == 'ready'
    await ended(b1)
    assert b1.result().json() == {'ran': 'a1'}
    await wait_for(gate.entered)  # b2 drives the next round, b3 waits in it
    assert watch_b.drove == ['b1', 'b2'] and not b3.done()
    gate.open()
    await ended(b2, b3)
    assert handler.calls == ['a1', 'b2']
    assert bodies(b2.result(), b3.result()) == [{'ran': 'b2'}] * 2
    assert b.sent('claim') == ['follower', 'owner']


OWN_OUTCOMES = ['returns', 'raises', 'task-cancel', 'cancel-scope']


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', OWN_OUTCOMES)
async def test_request_moved_to_the_next_round_that_times_out_runs_alone_with_its_own_outcome(
    shared: Shared, outcome: str, coalescing_state: Any
) -> None:
    handler = Handler('async')
    a, b = processes(shared, handler, wait_timeout=10)
    cancel = NAMED_CANCEL_SOURCES[outcome]() if outcome in NAMED_CANCEL_SOURCES else None
    if cancel is not None:
        b.install(cancel)
    clock = Clock().install(b.wrapper)
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    b2, b3 = named('b2', b.send()), named('b3', b.send())
    await watch_b.joined_by('b2', 'b3')
    gate, own = handler.hold('b2'), handler.hold('b3')
    error = RuntimeError('its own')
    if outcome == 'raises':
        handler.raises['b3'] = error
    assert await poll_once(b) == 'ready'
    await wait_for(gate.entered)
    clock.advance(11)  # b3, moved to the next round, times out there; b2 runs the endpoint, whatever the time
    await wait_for(own.entered)
    if cancel is not None:
        await cancelled(cancel, 'b3', b3)
    else:
        own.open()
        await ended(b3)
    gate.open()
    await ended(b1, b2)
    if outcome == 'returns':
        assert b3.result().json() == {'ran': 'b3'}
    elif outcome == 'raises':
        assert b3.exception() is error
    assert handler.calls == ['a1', 'b2', 'b3']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', TWO_SOURCES)
async def test_next_round_whose_requests_are_all_cancelled_releases_its_claim(
    shared: Shared, source: str, coalescing_state: Any
) -> None:
    handler = Handler('async')
    cancel = TWO_SOURCES[source]()
    a, b = processes(shared, handler)
    b.install(cancel)
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1')
    b1 = await following(b, 'b1')
    handler.gates['a1'].open()
    await ended_in_redis(a1)
    b2, b3 = named('b2', b.send()), named('b3', b.send())
    await watch_b.joined_by('b2', 'b3')
    gate = handler.hold('b2')
    assert await poll_once(b) == 'ready'
    await ended(b1)
    await wait_for(gate.entered)
    await cancelled(cancel, 'b3', b3)
    await cancelled(cancel, 'b2', b2)
    await wait_for_abandoned_tasks()
    assert b.replies[-2:] == [('claim', 'owner'), ('release', 'value')]
    assert sorted(name.partition(':')[0] for name in shared.keys()) == [
        'gen',
        'result',
    ]  # a1's result, until it expires


# ----------------------------------------------------------------------------------------- a server without scripts


@pytest_asyncio.fixture(params=FAKE_KINDS)
async def scriptless(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, coalescing_state: Any) -> Any:
    """A Redis that processes share, and that runs no scripts: see Shared."""
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', STEP_TIMEOUT)
    made = Shared(request.param)
    try:
        yield made
    finally:
        try:
            await stop_requests(coalescing_state)
        finally:
            await made.close()


@pytest.mark.asyncio
async def test_processes_on_a_redis_that_runs_no_scripts_coalesce_within_each_event_loop_and_try_redis_again_later(
    scriptless: Shared, handler: Handler, caplog: pytest.LogCaptureFixture, coalescing_state: Any
) -> None:
    a, b = processes(scriptless, handler)
    clock = Clock()
    a.ops.breaker.clock = b.ops.breaker.clock = clock
    watch = Watch(a.wrapper)
    with caplog.at_level(logging.WARNING, logger='idemptx.coalescing'):
        gate = handler.hold('a1')
        a1 = named('a1', a.send())
        await wait_for(gate.entered)
        a2 = named('a2', a.send())
        await watch.joined_by('a2')  # in a's event loop, a2 waits for the run of a1
        b1 = await asyncio.wait_for(named('b1', b.send()), STEP_TIMEOUT)  # in b's, b1 runs the endpoint itself
        gate.open()
        await ended_in_redis(a1, a2)
        a3 = await asyncio.wait_for(named('a3', a.send()), STEP_TIMEOUT)  # the breaker of a keeps its claim from Redis
        clock.advance(coalescing._BREAKER_OPEN, wake=False)
        a4 = await asyncio.wait_for(named('a4', a.send()), STEP_TIMEOUT)  # the probe that it lets through fails too
    assert bodies(a1.result(), a2.result(), b1, a3, a4) == [
        {'ran': 'a1'},
        {'ran': 'a1'},
        {'ran': 'b1'},
        {'ran': 'a3'},
        {'ran': 'a4'},
    ]
    assert handler.calls == ['a1', 'b1', 'a3', 'a4']
    # As any failure of Redis: the claim that fails opens the breaker of its backend object, with a warning, again
    # each time a claim fails once the breaker lets one through.
    assert a.replies == [('claim', 'error'), ('claim', 'open'), ('claim', 'error')]
    assert b.replies == [('claim', 'error')]
    assert a.ops.breaker.state == b.ops.breaker.state == 'open'
    failed = (
        f'@coalesce: Redis of a {type(a.backend).__name__} failed (error); for the next 5s, requests are coalesced '
        'within each event loop only.'
    )
    assert [r.getMessage() for r in caplog.records if r.name == 'idemptx.coalescing'] == [failed] * 3
    assert scriptless.keys() == {}


# ------------------------------------------------------------------------------------------------ rounds


@pytest.fixture
def proxy(shared: Shared) -> Iterator[RedisFaultProxy]:
    """
    A way to the server of `shared` that counts the commands of the clients that take it, and of no others. The server
    holds every script, so that each operation is one command, EVALSHA.
    """
    for script in _SCRIPTS.values():
        shared.admin.script_load(script)
    with RedisFaultProxy(shared.url) as made:
        yield made


@pytest.mark.asyncio
@pytest.mark.parametrize('handed_on', [False, True])
async def test_flight_claims_three_times_at_most_then_runs_within_its_process(
    shared: Shared, proxy: RedisFaultProxy, handler: Handler, handed_on: bool, coalescing_state: Any
) -> None:
    (a,) = processes(shared, handler, count=1)
    b = Process(shared, handler.endpoint(), backend=shared.backend(url=proxy.url))
    watch_b = Watch(b.wrapper)
    a1 = await leading(handler, a, 'a1')
    (active,) = (text(name) for name in shared.admin.keys(f'{shared.prefix}coalesce:*:active'))
    gen = int(active_gen(shared))
    b1 = await following(b, 'b1')
    b2 = named('b2', b.send())
    await watch_b.joined_by('b2')
    for round_ in (1, 2, 3):
        shared.admin.delete(active)  # the owner of the generation that the flight follows released it
        claim = b.hold('claim') if round_ < 3 else None
        assert await poll_once(b) == 'lost'
        if claim is None:
            break
        await wait_for(claim.entered)
        shared.admin.set(active, f'{gen + round_}.{"c" * 32}', px=3000)  # and another process claimed again
        claim.open()
        await b.polls.holding()
        if handed_on and round_ == 1:
            b1.cancel()
            await ended(b1)
            await b.polls.holding()  # b2 drives, with the rounds that b1 used
    await ended(b1, b2)

    assert b.sent('claim') == ['follower'] * 3 and b.sent('poll') == ['lost'] * 3
    driver = 'b2' if handed_on else 'b1'
    assert handler.calls == ['a1', driver]
    assert b2.result().json() == {'ran': driver}
    assert proxy.count('EVALSHA') == 6  # three claims and three polls reached Redis
    handler.gates['a1'].open()
    await ended_in_redis(a1)


# ------------------------------------------------------------------------------------------------ applying @coalesce


@pytest.mark.parametrize(
    ('options', 'error', 'message'),
    [
        pytest.param({'namespace': 'x'}, TypeError, 'namespace is only for storage_backend', id='namespace-alone'),
        pytest.param({'backend': True}, TypeError, 'namespace is required', id='backend-alone'),
        pytest.param(
            {'backend': True, 'namespace': 1}, TypeError, 'must be a str, got an object of type int', id='int'
        ),
        pytest.param({'backend': True, 'namespace': ''}, ValueError, r'\(empty\)', id='empty'),
        pytest.param({'backend': True, 'namespace': ' \t'}, ValueError, r'\(empty\)', id='blank'),
        pytest.param({'backend': True, 'namespace': '\ud800'}, ValueError, 'UTF-8', id='not-utf8'),
        pytest.param({'backend': True, 'namespace': 'x' * 1025}, ValueError, r'\(too long\)', id='too-long'),
        pytest.param({'storage_backend': object(), 'namespace': 'x'}, TypeError, 'of type object', id='other-backend'),
    ],
)
def test_storage_backend_and_namespace_are_checked_when_applied(
    options: dict[str, Any], error: type[Exception], message: str
) -> None:
    if options.pop('backend', False):
        options['storage_backend'] = RedisBackend(fakeredis.FakeRedis(), prefix='p:')
    with pytest.raises(error, match=message):
        coalesce(**options)


def test_namespace_of_the_largest_size_and_an_in_memory_backend_are_accepted() -> None:
    coalesce(storage_backend=RedisBackend(fakeredis.FakeRedis(socket_timeout=1)), namespace='é' * 512)
    decorated = coalesce(storage_backend=InMemoryBackend(), namespace='tests')(Handler('async').endpoint())
    assert coalescer_of(decorated).ops is None  # within each event loop only


@pytest.mark.asyncio
async def test_sync_client_without_a_socket_timeout_is_warned_about_once_per_backend(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = fakeredis.FakeRedis(socket_timeout=None)  # redis-py 8 sets 5 seconds unless told otherwise
    backend = RedisBackend(client)
    with caplog.at_level(logging.WARNING, logger='idemptx.coalescing'):
        coalesce(storage_backend=backend, namespace='a')
        coalesce(storage_backend=backend, namespace='b')
        coalesce(storage_backend=AsyncRedisBackend(fakeredis.aioredis.FakeRedis()), namespace='c')
        coalesce(storage_backend=RedisBackend(fakeredis.FakeRedis(socket_timeout=1)), namespace='d')
    warnings = [r.getMessage() for r in caplog.records if 'has no socket_timeout' in r.getMessage()]
    assert warnings == [
        '@coalesce: the Redis client of a RedisBackend has no socket_timeout: each event loop has at most 40 calls of '
        '@coalesce to sync backends in progress at once, and a call to a Redis that stops answering is one of them '
        'until the operating system gives up on its connection. Set socket_timeout on the client.'
    ]


def test_identity_map_holds_one_value_for_each_object_while_it_lives() -> None:
    identities: coalescing._IdentityMap[int] = coalescing._IdentityMap()

    class Key:
        pass

    first, second = Key(), Key()
    made: list[int] = []

    def make(value: int) -> int:
        made.append(value)
        return value

    assert identities.get(first, partial(make, 1)) == 1
    assert identities.get(first, partial(make, 2)) == 1
    assert identities.get(second, partial(make, 3)) == 3

    def racing() -> int:
        identities.get(first_again, partial(make, 5))  # another thread makes one for the same object meanwhile
        return make(4)

    first_again = Key()
    assert identities.get(first_again, racing) == 5
    assert made == [1, 3, 5, 4]
    key = id(first)
    entry = identities.entries[key]
    identities._forget(key, weakref.ref(second))  # the callback of an object whose id was reused: nothing goes
    assert identities.entries[key] is entry
    del first
    gc.collect()
    assert key not in identities.entries and len(identities.entries) == 2


class Item:
    pass


class Text(str):
    pass


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        pytest.param(None, ['NoneType', None], id='none'),
        pytest.param(True, ['bool', True], id='bool'),
        pytest.param(3, ['int', 3], id='int'),
        pytest.param('a', ['str', 'a'], id='str'),
        pytest.param({'b', 'a'}, ['set', [['str', 'a'], ['str', 'b']]], id='set'),
        pytest.param(frozenset({2, 1}), ['set', [['int', 1], ['int', 2]]], id='frozenset'),
        pytest.param({'b': 1, 'a': {2}}, ['dict', [[['str', 'a'], ['set', [['int', 2]]]], [['str', 'b'], ['int', 1]]]]),
        pytest.param((1, [None]), ['seq', [['int', 1], ['seq', [['NoneType', None]]]]], id='sequences'),
    ],
)
def test_route_settings_are_put_in_one_canonical_form(value: Any, expected: Any) -> None:
    assert coalescing._canonical_value(value) == expected


@pytest.mark.parametrize('value', [1.5, Text('a'), {1.5}, {'a': object()}, [b'x']])
def test_route_setting_without_a_canonical_form_is_unstable(value: Any) -> None:
    with pytest.raises(coalescing._Unstable):
        coalescing._canonical_value(value)


T, U = TypeVar('T'), TypeVar('U')

# Two models of one name in two modules, as `Item` of two modules of an app.
FirstItem, SecondItem = first_models.Item, second_models.Item


class BothItem(BaseModel):
    a: int
    b: int


class Page(BaseModel, Generic[T]):
    items: list[T]


class NamedPage(BaseModel, Generic[T]):
    """A generic model whose models for an argument are named after the argument's class only: NamedPageItem."""

    items: list[T]

    @classmethod
    def model_parametrized_name(cls, params: tuple[Any, ...]) -> str:
        return f'NamedPage{params[0].__name__}'


class ItemV1(BaseModelV1):
    a: int


class PageV1(GenericModelV1, Generic[T]):
    items: list[T]

    @classmethod
    def __concrete_name__(cls, params: tuple[Any, ...]) -> str:
        return f'PageV1{params[0].__name__}'


# Asked for in this module, which pydantic.v1 then holds it in under its name, PageV1ItemV1.
PageV1ItemV1 = PageV1[ItemV1]


# Asked for in this module, which Pydantic then holds the first one in under its name, NamedPageItem, and the second
# one under NamedPageItem_.
FirstNamedPage = NamedPage[FirstItem]  # type: ignore[valid-type]
SecondNamedPage = NamedPage[SecondItem]  # type: ignore[valid-type]


class Color(enum.Enum):
    RED = 'red'


class Outer:
    class Inner:
        pass


def type_ident(value: object) -> list[Any]:
    """How _type_ident encodes `value`, whatever classes it adds to the list that it is given."""
    return coalescing._type_ident(value, [])


def test_type_is_named_by_its_module_and_qualified_name_and_a_form_of_typing_by_its_parts() -> None:
    item = ['class', __name__, 'Item']
    assert type_ident(Item) == item
    assert type_ident(Outer.Inner) == ['class', __name__, 'Outer.Inner']
    # A generic alias is taken apart into its origin and arguments.
    assert type_ident(list[Item]) == ['generic', ['class', 'builtins', 'list'], [item]]
    assert type_ident(dict[str, list[Item]]) == [
        'generic',
        ['class', 'builtins', 'dict'],
        [['class', 'builtins', 'str'], ['generic', ['class', 'builtins', 'list'], [item]]],
    ]
    assert type_ident(tuple[Item, ...]) == ['generic', ['class', 'builtins', 'tuple'], [item, ['ellipsis']]]
    # Forms of typing that a response model may be written in, the same whatever the version of Python.
    union = ['generic', ['form', 'Union'], [item, ['class', 'builtins', 'NoneType']]]
    assert type_ident(Optional[Item]) == type_ident(Union[Item, None]) == union  # noqa: UP007
    assert type_ident(Item | None) == union
    assert type_ident(Any) == ['form', 'Any']
    assert type_ident(None) == ['none']


def test_generic_model_is_named_by_its_origin_and_arguments_and_not_by_its_name() -> None:
    first, second = Page[FirstItem], Page[SecondItem]  # type: ignore[valid-type]
    assert f'{first.__module__}.{first.__qualname__}' == f'{second.__module__}.{second.__qualname__}'
    # Named after the argument's class only, NamedPageItem: this module holds the first one under that name.
    assert FirstNamedPage.__qualname__ == SecondNamedPage.__qualname__ == 'NamedPageItem'
    assert globals()['NamedPageItem'] is FirstNamedPage
    page = ['class', __name__, 'Page']
    assert type_ident(Page) == page
    assert type_ident(first) == ['generic', page, [['class', 'tests.first_models', 'Item']]]
    assert type_ident(second) == ['generic', page, [['class', 'tests.second_models', 'Item']]]
    assert type_ident(list[first]) != type_ident(list[second])  # type: ignore[valid-type]
    named_page = ['class', __name__, 'NamedPage']
    assert type_ident(FirstNamedPage) == ['generic', named_page, [['class', 'tests.first_models', 'Item']]]
    assert type_ident(SecondNamedPage) == [
        'generic',
        named_page,
        [['class', 'tests.second_models', 'Item']],
    ]


@pytest.mark.parametrize(
    'model',
    [
        pytest.param(lambda: dict[str, PageV1ItemV1], id='value-of-a-dict'),
        pytest.param(lambda: Annotated[PageV1ItemV1, 'rows'], id='annotated'),
        pytest.param(lambda: Page[PageV1ItemV1], id='argument-of-a-generic-model'),
    ],
)
@pytest.mark.filterwarnings('ignore:Mixing V1 models and V2 models:UserWarning')
@pytest.mark.filterwarnings('ignore::pydantic.warnings.PydanticDeprecatedSince20')
def test_generic_model_of_pydantic_v1_that_fastapi_takes_in_a_response_model_is_unstable(model: Any) -> None:
    # FastAPI refuses a model of pydantic.v1 as a response model, but not in these, of which Pydantic only warns: the
    # route is coalesced within each event loop only, although this module holds the model under its name.
    assert coalescing._found_by_name(PageV1ItemV1)
    app = FastAPI()
    app.add_api_route('/a', lambda: {}, response_model=model())
    assert coalescing._route_identity(app.routes[-1], 'm', 'q') is None


def test_generic_model_of_pydantic_1_is_unstable_whatever_its_name() -> None:
    # Told by the module and name of GenericModel, of Pydantic 1 or of pydantic.v1, whatever the class that has them:
    # a model it made for an argument, as this module holds it under its name, a subclass of one, and the generic model.
    for module in ('pydantic.generics', 'pydantic.v1.generics'):
        generic_model = type('GenericModel', (), {'__module__': module})
        made = type('Made', (generic_model,), {'__module__': __name__})
        subclass = type('Subclass', (made,), {'__module__': __name__})
        with pytest.MonkeyPatch.context() as patch:
            patch.setitem(globals(), 'Made', made)
            patch.setitem(globals(), 'Subclass', subclass)
            assert coalescing._found_by_name(made) and coalescing._found_by_name(subclass)
            for model in (made, subclass, generic_model):
                with pytest.raises(coalescing._Unstable):
                    type_ident(model)


def test_literal_is_named_by_its_values() -> None:
    assert type_ident(Literal['a', 1, None, b'x', Color.RED]) == [
        'literal',
        [['str', 'a'], ['int', 1], ['NoneType', None], ['bytes', '78'], ['enum', ['class', __name__, 'Color'], 'RED']],
    ]
    assert type_ident(Literal[1]) != type_ident(Literal['1'])


def metadata(model: Any) -> list[Any]:
    """The identity of the metadata of the Annotated `model`."""
    ident = type_ident(model)
    assert ident[:2] == ['annotated', ['class', __name__, 'Item']]
    return ident[2]  # type: ignore[no-any-return]


def test_metadata_of_annotated_that_holds_values_only_is_named_by_them() -> None:
    assert metadata(Annotated[Item, 'meta', ('rows', 1)]) == [
        ['value', ['str', 'meta']],
        ['value', ['seq', [['str', 'rows'], ['int', 1]]]],
    ]
    (field,) = metadata(Annotated[Item, Field(description='rows')])
    assert field[0] == 'field' and ['description', ['str', 'rows']] in field[1]
    assert ['default', ['undefined']] in field[1]
    assert metadata(Annotated[Item, Field(description='other')]) != [field]
    # A constraint of annotated_types, alone or in a Field, as its class and values.
    (constraint,) = Field(gt=1).metadata
    assert metadata(Annotated[Item, constraint]) == [['constraint', 'Gt', [['gt', ['int', 1]]]]]
    (field,) = metadata(Annotated[Item, Field(gt=1, max_length=3)])
    assert [
        'metadata',
        ['seq', [metadata(Annotated[Item, meta])[0] for meta in Field(gt=1, max_length=3).metadata]],
    ] in field[1]
    assert metadata(Annotated[Item, Field(gt=2)]) != metadata(Annotated[Item, Field(gt=1)])


def test_default_whose_type_takes_the_name_of_the_undefined_type_of_pydantic_1_is_unstable() -> None:
    # The module and qualified name of Pydantic 1's undefined type no longer mark a missing default.
    # This model instance cannot be encoded in the route identity, so requests coalesce only within each event loop.
    undefined_type = create_model('UndefinedType', __module__='pydantic.fields')
    model = Annotated[int, Field(default=undefined_type())]
    with pytest.raises(coalescing._Unstable):
        type_ident(model)
    app = FastAPI()
    app.add_api_route('/a', lambda: 42, response_model=model)
    assert coalescing._route_identity(app.routes[-1], 'm', 'q') is None


def made_in_a_function() -> Any:
    class Local:
        pass

    return Local


def class_given_the_name_of_another(name: str) -> Any:
    """A class whose module and qualified name are those of another one, which its module holds under that name."""
    return type(name, (), {'__module__': __name__, '__qualname__': name})


def unset_description() -> Any:
    field = Field(description='rows')
    del field.description
    return field


@pytest.mark.parametrize(
    'value',
    [
        pytest.param(T, id='type-variable'),
        pytest.param(list[T], id='its-argument'),  # type: ignore[valid-type]
        pytest.param(Page[U], id='generic-model-of-another'),  # type: ignore[valid-type]
        pytest.param(list['Item'], id='forward-reference'),
        pytest.param(ForwardRef('Item'), id='forward-reference-itself'),
        pytest.param(typing_extensions.TypeAliasType('Items', list[Item]), id='type-alias'),
        pytest.param(
            Annotated[typing_extensions.TypeAliasType('Items', list[Item]), 'rows'], id='annotated-type-alias'
        ),
        pytest.param(typing.NewType('ItemId', int), id='new-type'),
        pytest.param(type('Page[Item]', (), {}), id='class-named-after-others'),
        pytest.param(type('Item', (), {'__module__': None}), id='class-of-no-module'),
        pytest.param(type('Item', (), {'__module__': 'tests.no_such_module'}), id='class-of-a-module-not-imported'),
        pytest.param(made_in_a_function(), id='class-made-in-a-function'),
        pytest.param(list[made_in_a_function()], id='its-argument-made-in-a-function'),  # type: ignore[misc]
        pytest.param(class_given_the_name_of_another('Item'), id='class-of-the-name-of-another'),
        pytest.param(class_given_the_name_of_another('Outer.Inner'), id='nested-class-of-the-name-of-another'),
        pytest.param(class_given_the_name_of_another('Outer.Inner.Item'), id='class-in-a-class-of-no-such-name'),
        pytest.param(create_model('Item', a=(int, ...)), id='class-made-by-create-model'),
        pytest.param(Page[page_of(FirstItem)], id='generic-model-of-a-class-made-in-a-function'),  # type: ignore[misc]
        pytest.param(Literal[1.5], id='literal-float'),
        pytest.param(object(), id='object'),
        pytest.param(Annotated[Item, object()], id='metadata-of-unknown-class'),
        pytest.param(Annotated[Item, Field(default_factory=list)], id='field-with-a-function'),
        pytest.param(Annotated[Item, unset_description()], id='field-with-an-unset-attribute'),
    ],
)
def test_type_that_another_one_may_share_the_name_of_is_unstable(value: Any) -> None:
    with pytest.raises(coalescing._Unstable):
        type_ident(value)


@pytest.mark.parametrize('kind', ['serializer', 'validator', 'pattern'])
def test_metadata_that_may_change_the_response_is_unstable(kind: str) -> None:
    # What a serializer or a validator does is in its function, not in a value; Pydantic keeps a pattern in metadata of
    # its own.
    meta = {
        'serializer': lambda: pydantic.PlainSerializer(list, return_type=list[Item]),
        'validator': lambda: pydantic.AfterValidator(lambda value: value),
        'pattern': lambda: Field(pattern='x'),
    }[kind]()
    with pytest.raises(coalescing._Unstable):
        type_ident(Annotated[Item, meta])


def test_class_is_found_by_its_name_in_its_module_and_the_classes_on_the_way() -> None:
    assert coalescing._found_by_name(Item) and coalescing._found_by_name(Outer.Inner)
    assert coalescing._found_by_name(type(None)) is False  # which _type_ident names all the same
    # A module that sys.modules holds as another object, and a function on the way, as made_in_a_function.<locals>.
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(sys.modules, 'tests.not_a_module', object())
        assert not coalescing._found_by_name(type('Item', (), {'__module__': 'tests.not_a_module'}))
    assert not coalescing._found_by_name(made_in_a_function())


def test_route_identity_names_the_classes_it_found_by_their_names() -> None:
    app = FastAPI()
    app.add_api_route('/a', lambda: {}, response_model=Annotated[list[Literal[Color.RED]], Field(description='x')])
    identity = coalescing._route_identity(app.routes[-1], 'm', 'q')
    assert identity is not None and identity.classes == [list, Color, JSONResponse]


def test_route_identity_tells_apart_a_response_class_given_from_the_default_one() -> None:
    app = FastAPI()

    def endpoint(request: Request) -> Any:
        return {}

    app.add_api_route('/a', endpoint)
    app.add_api_route('/a', endpoint, response_class=JSONResponse)
    default, explicit = (coalescing._route_identity(route, 'm', 'q') for route in app.routes[-2:])
    assert default is not None and explicit is not None and default != explicit
    name = coalescing._canonical_value(['class', JSONResponse.__module__, 'JSONResponse'])
    assert default.value[1][4] == ['seq', [['str', 'default'], name]]
    assert explicit.value[1][4] == ['seq', [['str', 'explicit'], name]]


def test_route_identity_holds_the_convertors_of_the_path() -> None:
    app = FastAPI()
    for path in ('/{x:int}', '/{x:str}', '/{x}'):
        app.add_api_route(path, lambda: {})
    as_int, as_str, plain = (coalescing._route_identity(route, 'm', 'q') for route in app.routes[-3:])
    assert as_int is not None and as_str is not None and plain is not None
    assert as_int.value[1][0] == ['str', '/{x:int}']
    assert len({repr(as_int.value), repr(as_str.value), repr(plain.value)}) == 3


def test_route_identity_of_a_route_that_nests_too_deeply_is_unstable(monkeypatch: pytest.MonkeyPatch) -> None:
    app = FastAPI()
    app.add_api_route('/a', lambda: {})
    nested: list[Any] = []
    for _ in range(100_000):
        nested = [nested]
    monkeypatch.setattr(app.routes[-1], 'response_model_include', nested)
    assert coalescing._route_identity(app.routes[-1], 'm', 'q') is None
