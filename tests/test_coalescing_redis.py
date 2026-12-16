"""
Tests of the Redis side of @coalesce (idemptx.backend._coalescing): its keys, its six operations and its payloads, on a
real server (see tests.test_locking.redis_server_url; skipped without one), sync and async, with replies as bytes and as
str, over every protocol that the installed redis-py speaks; and what a server that runs no scripts comes to, on
fakeredis without lupa. Each step asserts what Redis answers and holds.
"""

import asyncio
import contextlib
import logging
import re
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
import redis
import redis.asyncio
from idemptx.backend import _coalescing
from idemptx.backend._coalescing import (
    _SCRIPTS,
    _SHAS,
    _AsyncRedisCoalescing,
    _CoalesceMalformed,
    _CoalesceUnavailable,
    _decode_payload,
    _encode_bypass,
    _encode_payload,
    _OpBudget,
    _RemoteResponse,
    _Reply,
    _SyncRedisCoalescing,
)

from tests.coalescing_redis_helpers import (
    COALESCE_ACL_RULES,
    FAKE_KINDS,
    LIMIT,
    Side,
    adapter_params,
    digest,
    operation,
    operation_in_thread,
    side_of,
    succ,
    token,
    with_select,
)
from tests.redis_compat import aclose_client, close_client
from tests.redis_fault_proxy import RedisFaultProxy
from tests.test_locking import (  # noqa: F401 (redis_server_url: a fixture of the tests)
    DOCUMENTED_ACL_RULES,
    STEP_TIMEOUT,
    redis_acl_user,
    redis_server_url,
    resolve,
    wait_until,
)

LEASE_MS = 3000


@pytest_asyncio.fixture(params=adapter_params())
async def side(request: Any) -> Any:
    kind, options = request.param
    async with side_of(request, kind, **options) as made:
        yield made


def payload_of(gen: str, body: bytes = b'shared') -> str:
    return _encode_payload(gen, 200, ((b'content-type', b'text/plain'),), body, ())


def assert_every_key_expires(state: dict[str, tuple[Any, int]]) -> None:
    assert [name for name, (_, ttl) in state.items() if ttl < 0] == []


# ------------------------------------------------------------------------------------------------ the protocol


@pytest.mark.asyncio
async def test_a_generation_goes_from_its_claim_to_its_result(side: Side) -> None:
    d, owner, other = digest(), token(), token()
    claimed = await side.op('claim', d, owner)
    gen = claimed.gen
    assert claimed.kind == 'owner'
    assert len(gen) == 16 and gen.isdigit() and gen[0] != '0'  # seconds and microseconds of the server's TIME, plus one
    value = f'{gen}.{owner}'
    state = await side.state(d)
    assert set(state) == {'active', 'gen'}
    assert state['active'][0] == value and 0 < state['active'][1] <= LEASE_MS
    assert state['gen'][0] == gen and LEASE_MS < state['gen'][1] <= 5000

    assert await side.op('poll', d, gen, LIMIT) == _Reply('pending')
    assert await side.op('claim', d, other) == _Reply('follower', gen=gen)
    state = await side.state(d)
    assert state['joined'][0] == gen and 0 < state['joined'][1] <= LEASE_MS
    assert await side.op('refresh', d, value, gen) == _Reply('value', value=1)
    # Somebody joined: FINISH closes G, and leaves the mark of the claim that closed it, which G's followers wait on.
    assert await side.op('finish', d, value, gen) == _Reply('value', value=1)
    state = await side.state(d)
    assert set(state) == {'gen', f'result:{gen}'}
    assert state[f'result:{gen}'][0] == value and 0 < state[f'result:{gen}'][1] <= LEASE_MS
    assert await side.op('poll', d, gen, LIMIT) == _Reply('closed')
    assert await side.op('refresh', d, value, gen) == _Reply('value', value=0)  # the claim is gone

    payload = payload_of(gen)
    assert await side.op('publish', d, value, gen, payload) == _Reply('value', value=1)
    state = await side.state(d)
    assert set(state) == {'gen', f'result:{gen}'}
    assert state[f'result:{gen}'][0] == payload and 0 < state[f'result:{gen}'][1] <= 2000
    assert await side.op('poll', d, gen, LIMIT) == _Reply('ready', payload=payload)
    assert await side.op('poll', d, gen, len(payload)) == _Reply('ready', payload=payload)
    assert await side.op('poll', d, gen, len(payload) - 1) == _Reply('too_large')

    # G ended: what its owner sends from now on changes nothing.
    assert await side.op('finish', d, value, gen) == _Reply('value', value=-1)
    assert await side.op('publish', d, value, gen, payload_of(gen, b'late')) == _Reply('value', value=-1)
    assert await side.op('refresh', d, value, gen) == _Reply('value', value=0)
    assert await side.op('release', d, value, gen) == _Reply('value', value=0)
    assert (await side.state(d))[f'result:{gen}'][0] == payload

    # The next claim starts the next generation; nobody joins it, so FINISH ends it alone, and leaves no mark: nothing
    # may be written for it.
    second_owner = token()
    second = await side.op('claim', d, second_owner)
    assert second == _Reply('owner', gen=succ(gen))
    second_value = f'{second.gen}.{second_owner}'
    assert await side.op('finish', d, second_value, second.gen) == _Reply('value', value=0)
    assert set(await side.state(d)) == {'gen', f'result:{gen}'}
    assert await side.op('publish', d, second_value, second.gen, payload_of(second.gen)) == _Reply('value', value=-1)
    assert set(await side.state(d)) == {'gen', f'result:{gen}'}

    # RELEASE gives up a claim, its owner's only.
    third_owner = token()
    third = await side.op('claim', d, third_owner)
    assert third == _Reply('owner', gen=succ(second.gen))
    assert await side.op('release', d, f'{third.gen}.{token()}', third.gen) == _Reply('value', value=0)
    assert await side.op('release', d, f'{third.gen}.{third_owner}', third.gen) == _Reply('value', value=1)
    state = await side.state(d)
    assert set(state) == {'gen', f'result:{gen}'} and state['gen'][0] == third.gen
    assert_every_key_expires(state)


def claim_in_thread(side: Side, d: str, budget: _OpBudget) -> _Reply:
    try:
        return operation_in_thread(side.adapter, 'claim', d, token(), budget=budget)
    except _CoalesceUnavailable as exc:
        return _Reply(exc.kind)
    except _CoalesceMalformed:
        return _Reply('malformed')


@pytest.mark.parametrize('case', adapter_params(every_protocol=False))
@pytest.mark.asyncio
async def test_fifty_concurrent_claims_make_one_owner_of_one_generation(request: Any, case: Any) -> None:
    # One protocol only: each case opens fifty connections at once. The budgets' clock stands still: how long fifty
    # scripts take on a busy machine is not for this test to depend on (their time limits are tested with a clock of
    # the test's own).
    kind, options = case
    async with side_of(request, kind, **options) as side:
        d = digest()
        budgets = [_OpBudget(1.0, None, clock=Clock()) for _ in range(50)]
        if side.is_async:
            replies = await asyncio.gather(*(side.op('claim', d, token(), budget=budget) for budget in budgets))
        else:
            with ThreadPoolExecutor(50) as pool:
                replies = await asyncio.to_thread(lambda: list(pool.map(partial(claim_in_thread, side, d), budgets)))
        assert Counter(reply.kind for reply in replies) == {'owner': 1, 'follower': 49}
        assert len({reply.gen for reply in replies}) == 1


@pytest.mark.asyncio
async def test_an_owner_whose_claim_was_lost_writes_nothing_and_its_followers_claim_again(side: Side) -> None:
    d, owner = digest(), token()
    gen = (await side.op('claim', d, owner)).gen
    value = f'{gen}.{owner}'
    assert await side.op('claim', d, token()) == _Reply('follower', gen=gen)
    await side.redis('delete', side.key(d, 'active'))

    assert await side.op('finish', d, value, gen) == _Reply('value', value=-1)
    assert await side.op('publish', d, value, gen, payload_of(gen)) == _Reply('value', value=-1)
    assert await side.op('refresh', d, value, gen) == _Reply('value', value=0)
    assert f'result:{gen}' not in await side.state(d)
    assert await side.op('poll', d, gen, LIMIT) == _Reply('lost')
    assert await side.op('claim', d, token()) == _Reply('owner', gen=succ(gen))


@pytest.mark.asyncio
async def test_a_claim_that_nobody_refreshes_expires_after_the_lease(side: Side, monkeypatch: Any) -> None:
    monkeypatch.setattr(_coalescing, '_REDIS_LEASE', 0.3)
    d = digest()
    gen = (await side.op('claim', d, token())).gen
    assert await side.op('claim', d, token()) == _Reply('follower', gen=gen)
    deadline = time.monotonic() + STEP_TIMEOUT
    while (reply := await side.op('poll', d, gen, LIMIT)).kind == 'pending':  # until the lease runs out
        assert time.monotonic() < deadline
        await asyncio.sleep(0.01)
    assert reply == _Reply('lost')
    assert await side.op('claim', d, token()) == _Reply('owner', gen=succ(gen))


@pytest.mark.asyncio
async def test_a_claim_sent_again_with_its_token_finds_its_own_generation_without_extending_it(side: Side) -> None:
    d, owner = digest(), token()
    first = await side.op('claim', d, owner)
    before = await side.state(d)
    again = await side.op('claim', d, owner)
    after = await side.state(d)
    assert again == first
    assert after['active'][0] == before['active'][0] and after['active'][1] <= before['active'][1]
    assert after['gen'] == (first.gen, after['gen'][1]) and after['gen'][1] <= before['gen'][1]
    assert 'joined' not in after


@pytest.mark.asyncio
async def test_writes_of_an_ended_generation_sent_again_change_nothing(side: Side) -> None:
    d, owner = digest(), token()
    gen = (await side.op('claim', d, owner)).gen
    value, payload = f'{gen}.{owner}', payload_of(gen)
    await side.op('claim', d, token())
    assert await side.op('finish', d, value, gen) == _Reply('value', value=1)
    assert await side.op('publish', d, value, gen, payload) == _Reply('value', value=1)
    next_owner = token()
    next_gen = (await side.op('claim', d, next_owner)).gen

    assert await side.op('publish', d, value, gen, payload_of(gen, b'again')) == _Reply('value', value=-1)
    assert await side.op('finish', d, value, gen) == _Reply('value', value=-1)
    assert await side.op('refresh', d, value, gen) == _Reply('value', value=0)
    assert await side.op('release', d, value, gen) == _Reply('value', value=0)
    state = await side.state(d)
    assert state['active'][0] == f'{next_gen}.{next_owner}'
    assert state[f'result:{gen}'][0] == payload


@pytest.mark.asyncio
async def test_a_closed_generation_is_joined_by_nobody_and_read_by_those_that_joined_it_before(side: Side) -> None:
    d, owner = digest(), token()
    gen = (await side.op('claim', d, owner)).gen
    value = f'{gen}.{owner}'
    assert await side.op('claim', d, token()) == _Reply('follower', gen=gen)
    assert await side.op('finish', d, value, gen) == _Reply('value', value=1)

    # A claim once G closed starts the next generation, and its followers never read G's outcome.
    next_owner = token()
    following = await side.op('claim', d, next_owner)
    assert following == _Reply('owner', gen=succ(gen))
    assert await side.op('claim', d, token()) == _Reply('follower', gen=following.gen)
    assert await side.op('poll', d, following.gen, LIMIT) == _Reply('pending')
    # G's own followers wait for its outcome, which PUBLISH, whenever it comes, writes for them only.
    assert await side.op('poll', d, gen, LIMIT) == _Reply('closed')
    payload = payload_of(gen)
    assert await side.op('publish', d, value, gen, payload) == _Reply('value', value=1)
    assert await side.op('poll', d, gen, LIMIT) == _Reply('ready', payload=payload)
    assert await side.op('poll', d, following.gen, LIMIT) == _Reply('pending')
    assert (await side.state(d))['active'][0] == f'{following.gen}.{next_owner}'


@pytest.mark.asyncio
async def test_release_of_a_closed_generation_takes_its_mark_and_its_followers_claim_again(side: Side) -> None:
    d, owner = digest(), token()
    gen = (await side.op('claim', d, owner)).gen
    value = f'{gen}.{owner}'
    assert await side.op('claim', d, token()) == _Reply('follower', gen=gen)
    assert await side.op('finish', d, value, gen) == _Reply('value', value=1)
    assert await side.op('release', d, f'{gen}.{token()}', gen) == _Reply('value', value=0)  # not its mark
    assert await side.op('release', d, value, gen) == _Reply('value', value=1)
    assert set(await side.state(d)) == {'gen'}
    assert await side.op('poll', d, gen, LIMIT) == _Reply('lost')
    # A PUBLISH that comes once G was released writes nothing.
    assert await side.op('publish', d, value, gen, payload_of(gen)) == _Reply('value', value=-1)
    assert set(await side.state(d)) == {'gen'}
    assert await side.op('claim', d, token()) == _Reply('owner', gen=succ(gen))


@pytest.mark.asyncio
async def test_publish_writes_over_the_mark_of_its_own_claim_only(side: Side) -> None:
    d, owner = digest(), token()
    gen = (await side.op('claim', d, owner)).gen
    value = f'{gen}.{owner}'
    assert await side.op('claim', d, token()) == _Reply('follower', gen=gen)
    # Not closed yet: an outcome would be read by whoever joins G from now on.
    assert await side.op('publish', d, value, gen, payload_of(gen)) == _Reply('value', value=-1)
    assert f'result:{gen}' not in await side.state(d)
    assert await side.op('finish', d, value, gen) == _Reply('value', value=1)
    assert await side.op('publish', d, f'{gen}.{token()}', gen, payload_of(gen)) == _Reply('value', value=-1)
    assert (await side.state(d))[f'result:{gen}'][0] == value


# ------------------------------------------------------------------------------------------------ payloads


@pytest.mark.parametrize(
    'stored',
    [
        pytest.param(b'\xff\xfe', id='not-utf8'),
        pytest.param('café'.encode(), id='not-ascii'),
        pytest.param(b'', id='empty'),
    ],
)
@pytest.mark.asyncio
async def test_a_result_that_is_not_ascii_text_is_malformed(side: Side, stored: bytes) -> None:
    d, owner = digest(), token()
    gen = (await side.op('claim', d, owner)).gen
    await side.redis('set', side.key(d, f'result:{gen}'), stored, px=2000)
    assert await side.op('poll', d, gen, LIMIT) == _Reply('malformed')
    await side.ping_after()


GEN = '1700000000000001'
GOOD = {'v': 1, 'g': GEN, 'kind': 'snapshot', 'status': 200, 'headers': [['YQ==', 'Yg==']], 'body': 'aGk=', 'vary': []}


def encoded(**changes: Any) -> str:
    data = {**GOOD, **changes}
    return _coalescing._json({key: value for key, value in data.items() if value is not _MISSING})


_MISSING = object()


def test_a_payload_decodes_to_the_response_it_holds() -> None:
    vary = (('accept-language', 'a' * 64),)
    payload = _encode_payload(GEN, 203, ((b'x-a', b'\xff\x00'), (b'X-B', b'')), b'\x00body', vary)
    assert payload.isascii()
    assert _decode_payload(payload, GEN) == _RemoteResponse(
        203, ((b'x-a', b'\xff\x00'), (b'X-B', b'')), b'\x00body', vary
    )
    assert _decode_payload(_encode_bypass(GEN), GEN) is None
    assert _decode_payload(encoded(), GEN) == _RemoteResponse(200, ((b'a', b'b'),), b'hi', ())


@pytest.mark.parametrize(
    'payload',
    [
        pytest.param('not json', id='not-json'),
        pytest.param('[]', id='not-an-object'),
        pytest.param(encoded(g='1700000000000002'), id='other-generation'),
        pytest.param(encoded(v=2), id='other-version'),
        pytest.param(encoded(v=True), id='version-bool'),
        pytest.param(encoded(kind='other'), id='other-kind'),
        pytest.param(encoded(body=_MISSING), id='missing-field'),
        pytest.param(encoded(extra=1), id='extra-field'),
        pytest.param(_coalescing._json({'v': 1, 'g': GEN, 'kind': 'bypass', 'body': ''}), id='bypass-extra-field'),
        pytest.param(encoded(status=True), id='status-bool'),
        pytest.param(encoded(status=200.0), id='status-float'),
        pytest.param(encoded(status=99), id='status-below-100'),
        pytest.param(encoded(status=600), id='status-above-599'),
        pytest.param(encoded(headers={}), id='headers-not-a-list'),
        pytest.param(encoded(headers=[['YQ==']]), id='header-not-a-pair'),
        pytest.param(encoded(headers=[['YQ==', 1]]), id='header-not-text'),
        pytest.param(encoded(headers=[['YQ', 'Yg==']]), id='header-not-base64'),
        pytest.param(encoded(headers=[['é', 'Yg==']]), id='header-not-ascii'),
        pytest.param(encoded(body='a b='), id='body-not-base64'),
        pytest.param(encoded(body=1), id='body-not-text'),
        pytest.param(encoded(vary={}), id='vary-not-a-list'),
        pytest.param(encoded(vary=[['Accept', 'a' * 64]]), id='vary-name-not-lowercase'),
        pytest.param(encoded(vary=[['', 'a' * 64]]), id='vary-name-empty'),
        pytest.param(encoded(vary=[['accept', 'a' * 63]]), id='vary-digest-short'),
        pytest.param(encoded(vary=[['accept', 'A' * 64]]), id='vary-digest-not-lowercase-hex'),
        pytest.param('[' * 100_000 + ']' * 100_000, id='nested-too-deep'),
    ],
)
def test_a_payload_that_is_not_what_idemptx_writes_is_malformed(payload: str) -> None:
    with pytest.raises(_CoalesceMalformed):
        _decode_payload(payload, GEN)


# ------------------------------------------------------------------------------------------- sending the scripts


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def recording(side: Side) -> list[str]:
    """Records the name of each command that the client of `side` sends from now on, in order."""
    sent: list[str] = []
    original = side.client.execute_command

    if side.is_async:

        async def execute_command(*args: Any, **options: Any) -> Any:
            sent.append(str(args[0]))
            return await original(*args, **options)

    else:

        def execute_command(*args: Any, **options: Any) -> Any:
            sent.append(str(args[0]))
            return original(*args, **options)

    side.client.execute_command = execute_command
    return sent


@pytest.mark.asyncio
async def test_a_script_that_redis_lost_is_loaded_once_then_run_again(side: Side) -> None:
    d, owner = digest(), token()
    await side.redis('script_flush')  # as a restart would: this affects the whole server
    sent = recording(side)
    claimed = await side.op('claim', d, owner)
    assert claimed.kind == 'owner' and sent == ['EVALSHA', 'SCRIPT LOAD', 'EVALSHA']
    assert await side.redis('script_exists', _SHAS['claim'], _SHAS['poll']) == [True, False]
    sent.clear()
    assert await side.op('claim', d, owner) == claimed and sent == ['EVALSHA']  # held from now on


class Transport:
    """
    The execute_command of a client that reaches no server: it records the name of each command, and answers NOSCRIPT
    to the first EVALSHA, and to the second one too if `twice`; `then(name)`, called before each answer, lets the test
    stop the operation or move its clock meanwhile.
    """

    def __init__(self, then: Any, *, twice: bool = False) -> None:
        self.then = then
        self.twice = twice
        self.sent: list[str] = []

    def __call__(self, *args: Any, **options: Any) -> Any:
        name = str(args[0])
        self.sent.append(name)
        self.then(name)
        if name == 'SCRIPT LOAD':
            return _SHAS['claim']
        if self.sent.count('EVALSHA') == 1 or self.twice:
            raise redis.exceptions.NoScriptError('No matching script. Please use EVAL.')
        return [1, b'1700000000000001']

    async def async_call(self, *args: Any, **options: Any) -> Any:
        return self(*args, **options)


# When the operation is stopped, or its time limit or its request's deadline passes, while Redis answers NOSCRIPT, or
# SCRIPT LOAD: what it sent by then is all it sends, and what it comes to.
STOPS = {
    'stopped-at-noscript': ('EVALSHA', 'stopped', ['EVALSHA']),
    'timeout-at-noscript': ('EVALSHA', 'timeout', ['EVALSHA']),
    'deadline-at-noscript': ('EVALSHA', 'deadline', ['EVALSHA']),
    'parent-stopped-at-noscript': ('EVALSHA', 'stopped', ['EVALSHA']),
    'stopped-at-load': ('SCRIPT LOAD', 'stopped', ['EVALSHA', 'SCRIPT LOAD']),
    'timeout-at-load': ('SCRIPT LOAD', 'timeout', ['EVALSHA', 'SCRIPT LOAD']),
    'deadline-at-load': ('SCRIPT LOAD', 'deadline', ['EVALSHA', 'SCRIPT LOAD']),
    'nothing': (None, 'owner', ['EVALSHA', 'SCRIPT LOAD', 'EVALSHA']),
}


class Parent:
    stopped = False


@pytest.mark.parametrize('is_async', [False, True], ids=['sync', 'async'])
@pytest.mark.parametrize('case', STOPS)
@pytest.mark.asyncio
async def test_an_operation_stopped_or_out_of_time_while_its_script_is_loaded_sends_nothing_more(
    is_async: bool, case: str
) -> None:
    # redis-py's own Script would send SCRIPT LOAD and EVALSHA once NOSCRIPT came, whatever happened meanwhile: the
    # adapter checks its budget before each of the three commands. Its client is redis-py's, without a server.
    at, expected, sent = STOPS[case]
    clock, parent = Clock(), Parent()
    budget = _OpBudget(1.0, clock.now + (0.5 if case.startswith('deadline') else 2.0), parent=parent, clock=clock)

    def then(name: str) -> None:
        if name != at:
            return
        if case.startswith('stopped'):
            budget.stopped = True
        elif case.startswith('parent'):
            parent.stopped = True
        else:
            clock.now += 1.0  # past the request's deadline, or past the operation's own time limit only

    transport = Transport(then)
    client: Any = (redis.asyncio.Redis if is_async else redis.Redis)()
    client.execute_command = transport.async_call if is_async else transport
    adapter = (_AsyncRedisCoalescing if is_async else _SyncRedisCoalescing)(client, 'p:', 'RedisBackend')
    try:
        reply = await operation(adapter, 'claim', digest(), token(), budget=budget)
    except _CoalesceUnavailable as exc:
        reply = _Reply(exc.kind)
    assert reply.kind == expected and transport.sent == sent
    if is_async:
        await aclose_client(client)
    else:
        close_client(client)


@pytest.mark.parametrize('is_async', [False, True], ids=['sync', 'async'])
@pytest.mark.asyncio
async def test_a_script_that_redis_lost_again_once_loaded_is_an_error_and_is_not_loaded_again(is_async: bool) -> None:
    transport = Transport(lambda name: None, twice=True)
    client: Any = (redis.asyncio.Redis if is_async else redis.Redis)()
    client.execute_command = transport.async_call if is_async else transport
    adapter = (_AsyncRedisCoalescing if is_async else _SyncRedisCoalescing)(client, 'p:', 'RedisBackend')
    with pytest.raises(_CoalesceUnavailable) as raised:
        await operation(adapter, 'claim', digest(), token(), budget=_OpBudget(1.0, None, clock=Clock()))
    assert raised.value.kind == 'error' and isinstance(raised.value.__cause__, redis.exceptions.NoScriptError)
    assert transport.sent == ['EVALSHA', 'SCRIPT LOAD', 'EVALSHA'] and adapter.lua is True
    if is_async:
        await aclose_client(client)
    else:
        close_client(client)


@pytest.mark.asyncio
async def test_an_operation_whose_deadline_passed_sends_nothing(side: Side) -> None:
    clock = Clock()
    sent = recording(side)
    budget = _OpBudget(1.0, clock.now, clock=clock)
    assert await side.op('claim', digest(), token(), budget=budget) == _Reply('deadline')
    stopped = _OpBudget(1.0, None)
    stopped.stopped = True
    assert await side.op('claim', digest(), token(), budget=stopped) == _Reply('stopped')
    assert sent == []


# ------------------------------------------------------------------------------------------- what idemptx did not write


MALFORMED_ACTIVE = {
    'generation-only': ('1700000000000001', LEASE_MS),
    'no-time-to-live': ('1700000000000001.' + 'a' * 32, None),
    'trailing-character': ('1700000000000001.' + 'a' * 32 + 'x', LEASE_MS),
    'longer-than-the-lease': ('1700000000000001.' + 'a' * 32, LEASE_MS * 2),
    'uppercase-token': ('1700000000000001.' + 'A' * 32, LEASE_MS),
    'generation-with-leading-zero': ('0700000000000001.' + 'a' * 32, LEASE_MS),
    'long-string': ('1' * 1000, LEASE_MS),
    'not-a-string': (None, LEASE_MS),
}


@pytest.mark.parametrize('case', MALFORMED_ACTIVE)
@pytest.mark.asyncio
async def test_an_active_claim_that_idemptx_did_not_write_is_malformed_and_left_alone(side: Side, case: str) -> None:
    d = digest()
    active = side.key(d, 'active')
    value, ttl = MALFORMED_ACTIVE[case]
    if value is None:
        await side.redis('hset', active, 'field', 'value')
    else:
        await side.redis('set', active, value)
    if ttl is not None:
        await side.redis('pexpire', active, ttl)
    before = await side.state(d)

    assert await side.op('claim', d, token()) == _Reply('malformed')
    assert await side.op('poll', d, '1700000000000001', LIMIT) == _Reply('malformed')  # and no result to read
    after = await side.state(d)
    assert set(after) == {'active'} and after['active'][0] == before['active'][0]
    assert (after['active'][1] < 0) == (ttl is None)
    await side.ping_after()


MALFORMED_MARK = {
    'no-time-to-live': ('{gen}.' + 'a' * 32, None),
    'longer-than-the-lease': ('{gen}.' + 'a' * 32, LEASE_MS * 2),
    'another-generation': ('1700000000000002.' + 'a' * 32, LEASE_MS),
    'short-token': ('{gen}.' + 'a' * 31, LEASE_MS),
    'long-token': ('{gen}.' + 'a' * 33, LEASE_MS),
}


@pytest.mark.parametrize('case', [*MALFORMED_MARK, 'valid'])
@pytest.mark.asyncio
async def test_a_mark_that_idemptx_did_not_write_is_malformed(side: Side, case: str) -> None:
    d, gen = digest(), '1700000000000001'
    value, ttl = MALFORMED_MARK.get(case, ('{gen}.' + 'a' * 32, LEASE_MS))
    result = side.key(d, f'result:{gen}')
    await side.redis('set', result, value.format(gen=gen))
    if ttl is not None:
        await side.redis('pexpire', result, ttl)
    assert await side.op('poll', d, gen, LIMIT) == _Reply('closed' if case == 'valid' else 'malformed')
    await side.ping_after()


@pytest.mark.asyncio
async def test_a_result_that_is_not_a_string_is_malformed(side: Side) -> None:
    d, gen = digest(), '1700000000000001'
    await side.redis('hset', side.key(d, f'result:{gen}'), 'field', 'value')
    assert await side.op('poll', d, gen, LIMIT) == _Reply('malformed')
    await side.ping_after()


@pytest.mark.asyncio
async def test_writes_of_an_owner_beside_keys_that_are_not_strings_are_malformed_and_change_nothing(
    side: Side,
) -> None:
    d, gen = digest(), '1700000000000001'
    value = f'{gen}.{token()}'
    await side.redis('hset', side.key(d, 'active'), 'field', 'value')
    await side.redis('hset', side.key(d, f'result:{gen}'), 'field', 'value')
    for key in ('active', f'result:{gen}'):
        await side.redis('pexpire', side.key(d, key), LEASE_MS)
    before = await side.state(d)
    for op in ('refresh', 'finish', 'release'):
        assert await side.op(op, d, value, gen) == _Reply('malformed')  # WRONGTYPE, from the first GET of the script
    assert await side.op('publish', d, value, gen, payload_of(gen)) == _Reply('malformed')
    assert {k: v for k, (v, _) in (await side.state(d)).items()} == {k: v for k, (v, _) in before.items()}
    await side.ping_after()


# What the scripts never answer, and what the client raises: a server that answers so is reachable, but holds or says
# what idemptx did not write ('malformed'), or failed ('error').
REPLIES = {
    'generation-not-ascii': ('claim', [1, b'\xff'], 'malformed'),
    'generation-not-ascii-text': ('claim', [1, 'é'], 'malformed'),
    'generation-not-canonical': ('claim', [1, b'0700'], 'malformed'),
    'unknown-claim-code': ('claim', [7, b'1'], 'malformed'),
    'unknown-poll-code': ('poll', [9], 'malformed'),
    'payload-not-ascii': ('poll', [2, b'\xff'], 'malformed'),
    'not-decoded': ('poll', UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid start byte'), 'malformed'),
    'wrong-type': ('claim', redis.ResponseError('WRONGTYPE Operation against a key'), 'malformed'),
    'not-a-number': ('refresh', [1], 'error'),
    'other-error': ('claim', redis.ResponseError('ERR something else'), 'error'),
    'connection-lost': ('poll', redis.ConnectionError('gone'), 'error'),
}


@pytest.mark.parametrize('is_async', [False, True], ids=['sync', 'async'])
@pytest.mark.parametrize('case', REPLIES)
@pytest.mark.asyncio
async def test_a_reply_that_the_scripts_do_not_give_is_malformed_or_an_error(is_async: bool, case: str) -> None:
    op, answer, expected = REPLIES[case]

    def evalsha(*args: Any, **options: Any) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def async_evalsha(*args: Any, **options: Any) -> Any:
        return evalsha(*args, **options)

    client: Any = (redis.asyncio.Redis if is_async else redis.Redis)()
    client.execute_command = async_evalsha if is_async else evalsha
    adapter = (_AsyncRedisCoalescing if is_async else _SyncRedisCoalescing)(client, 'p:', 'RedisBackend')
    args = {'claim': (digest(), token()), 'poll': (digest(), '1', LIMIT), 'refresh': (digest(), '1.' + 'a' * 32, '1')}
    try:
        reply = await operation(adapter, op, *args[op], budget=_OpBudget(1.0, None))
    except _CoalesceUnavailable as exc:
        reply = _Reply(exc.kind)
    except _CoalesceMalformed:
        reply = _Reply('malformed')
    assert reply == _Reply(expected) and adapter.lua is True
    if is_async:
        await aclose_client(client)
    else:
        close_client(client)


@pytest.mark.asyncio
async def test_a_valid_claim_with_little_time_left_is_still_joined(side: Side) -> None:
    d, owner = digest(), token()
    await side.redis('set', side.key(d, 'active'), f'1700000000000001.{owner}', px=1000)
    assert await side.op('claim', d, token()) == _Reply('follower', gen='1700000000000001')
    assert await side.op('poll', d, '1700000000000001', LIMIT) == _Reply('pending')
    assert await side.op('poll', d, '1700000000000002', LIMIT) == _Reply('lost')


# ------------------------------------------------------------------------------------------------ generations


@pytest.mark.asyncio
async def test_a_late_copy_of_a_claim_gets_a_new_generation_not_the_one_that_ended(side: Side) -> None:
    d, owner, follower = digest(), token(), token()
    gen = (await side.op('claim', d, owner)).gen
    value, payload = f'{gen}.{owner}', payload_of(gen)
    assert await side.op('claim', d, follower) == _Reply('follower', gen=gen)
    assert await side.op('finish', d, value, gen) == _Reply('value', value=1)
    assert await side.op('publish', d, value, gen, payload) == _Reply('value', value=1)

    late = await side.op('claim', d, owner)  # the same CLAIM, run again on the server once G had ended
    assert late == _Reply('owner', gen=succ(gen))
    assert await side.op('claim', d, token()) == _Reply('follower', gen=late.gen)  # a newcomer joins the new one
    assert await side.op('poll', d, late.gen, LIMIT) == _Reply('pending')  # and never reads G's result
    assert await side.op('poll', d, gen, LIMIT) == _Reply('ready', payload=payload)  # which G's members still can
    assert await side.op('publish', d, value, gen, payload_of(gen, b'late')) == _Reply('value', value=-1)
    assert await side.op('finish', d, value, gen) == _Reply('value', value=-1)
    assert (await side.state(d))['active'][0] == f'{late.gen}.{owner}'


COUNTERS = {
    'missing': (None, 'owner'),
    'leading-zero': ('009', 'malformed'),
    'zero': ('0', 'malformed'),
    'empty': ('', 'malformed'),
    'not-digits': ('abc', 'malformed'),
    'seventeen-digits': ('1' * 17, 'malformed'),
    'last-one': ('9' * 16, 'malformed'),
    'one-before-the-last': ('9' * 15 + '8', 'owner'),
    'not-a-string': ('hash', 'malformed'),
    'two-candidates-taken': ('100', 'owner'),
    'three-candidates-taken': ('100', 'malformed'),
}


@pytest.mark.parametrize('case', COUNTERS)
@pytest.mark.asyncio
async def test_a_generation_comes_from_a_valid_counter_only(side: Side, case: str) -> None:
    d = digest()
    counter, expected = COUNTERS[case]
    gen_key = side.key(d, 'gen')
    if counter == 'hash':
        await side.redis('hset', gen_key, 'field', 'value')
        await side.redis('pexpire', gen_key, 5000)
    elif counter is not None:
        await side.redis('set', gen_key, counter, px=5000)
    taken = {'two-candidates-taken': ['101', '102'], 'three-candidates-taken': ['101', '102', '103']}.get(case, [])
    for gen in taken:
        await side.redis('set', side.key(d, f'result:{gen}'), _encode_bypass(gen), px=2000)
    before = await side.state(d)

    owner = token()
    claimed = await side.op('claim', d, owner)
    state = await side.state(d)
    assert_every_key_expires(state)
    if expected == 'malformed':
        assert claimed == _Reply('malformed')
        assert {name: value for name, (value, _) in state.items()} == {
            name: value for name, (value, _) in before.items()
        }
        assert await side.op('claim', d, token()) == _Reply('malformed')  # for as long as the counter is there
        await side.redis('delete', gen_key)
        reseeded = await side.op('claim', d, token())
        assert reseeded.kind == 'owner' and len(reseeded.gen) == 16
        return
    gen = {'missing': None, 'one-before-the-last': '9' * 16, 'two-candidates-taken': '103'}[case]
    assert claimed.kind == 'owner' and (gen is None or claimed.gen == gen)
    assert state['active'][0] == f'{claimed.gen}.{owner}' and state['gen'][0] == claimed.gen
    assert await side.op('claim', d, token()) == _Reply('follower', gen=claimed.gen)


@pytest.mark.asyncio
async def test_a_counter_that_expired_starts_again_from_the_time_and_never_goes_back(side: Side) -> None:
    d = digest()
    seen = []
    for _ in range(3):
        owner = token()
        gen = (await side.op('claim', d, owner)).gen
        seen.append(int(gen))
        assert await side.op('finish', d, f'{gen}.{owner}', gen) == _Reply('value', value=0)
        await side.redis('delete', side.key(d, 'gen'))  # as if it had expired
    assert seen == sorted(seen) and len(set(seen)) == 3


# ------------------------------------------------------------------------------------ a result, whatever `active` holds


@pytest.mark.asyncio
async def test_a_valid_result_is_read_whatever_active_holds(side: Side) -> None:
    d, gen = digest(), '1700000000000001'
    payload = payload_of(gen)
    await side.redis('set', side.key(d, f'result:{gen}'), payload, px=2000)
    await side.redis('hset', side.key(d, 'active'), 'field', 'value')
    await side.redis('pexpire', side.key(d, 'active'), LEASE_MS)
    assert await side.op('poll', d, gen, LIMIT) == _Reply('ready', payload=payload)
    await side.ping_after()


@pytest.mark.asyncio
async def test_a_valid_result_beside_an_active_claim_that_cannot_be_decoded(side: Side) -> None:
    d, gen = digest(), '1700000000000001'
    payload = payload_of(gen)
    await side.redis('set', side.key(d, f'result:{gen}'), payload, px=2000)
    await side.redis('set', side.key(d, 'active'), b'\xff', px=LEASE_MS)
    assert await side.op('poll', d, gen, LIMIT) == _Reply('ready', payload=payload)
    await side.ping_after()


# ------------------------------------------------------------------------------------------------ scripting


@pytest.mark.parametrize('kind', FAKE_KINDS)
@pytest.mark.asyncio
async def test_a_server_that_runs_no_scripts_makes_each_operation_unsupported_and_is_warned_about_once(
    request: Any, kind: str, caplog: Any
) -> None:
    async with side_of(request, kind) as side:  # fakeredis without lupa: EVALSHA is an unknown command
        assert side.adapter.lua is True
        sent = recording(side)
        with caplog.at_level(logging.WARNING, logger='idemptx.coalescing'):
            assert await side.op('claim', digest(), token()) == _Reply('unsupported')
            assert side.adapter.lua is False
            assert await side.op('poll', digest(), '1', LIMIT) == _Reply('unsupported')
        assert sent == ['EVALSHA', 'EVALSHA'] and await side.redis('keys', '*') == []
        assert side.backend._scripting_supported is True  # the backend's lock finds out for itself
    warnings = [r.getMessage() for r in caplog.records if r.name == 'idemptx.coalescing']
    assert warnings == [
        f'@coalesce: the Redis server of a {type(side.backend).__name__} does not run Lua scripts (it answered that '
        'EVALSHA is an unknown command), so requests are coalesced within each event loop only, for as long as this '
        'backend object is used: a new one, such as the one of a process that starts, tries again.'
    ]


# What Redis, or something in front of it, may answer to the command sent (EVALSHA, or SCRIPT for SCRIPT LOAD): only
# an error that starts by saying that Redis does not know that very command, its name whole and quoted in a pair of '
# or `, means that the server runs no scripts.
ANSWERS = [
    ("unknown command 'evalsha', with args beginning with: ", 'EVALSHA', True),
    ("unknown command 'evalsha'", 'EVALSHA', True),
    ("ERR unknown command 'EVALSHA', with args beginning with: 'abc' '0' ", 'EVALSHA', True),
    ("ERR unknown command 'SCRIPT', with args beginning with: 'LOAD' ", 'SCRIPT', True),
    ("unknown command 'SCRIPT'", 'SCRIPT', True),
    ('ERR unknown command `EVALSHA`, with args beginning with: ', 'EVALSHA', True),
    ("unknown command 'SCRIPT'", 'EVALSHA', False),
    ("unknown command 'evalsha'", 'SCRIPT', False),
    ("ERR unknown command 'evalsha_ro', with args beginning with: ", 'EVALSHA', False),
    ("ERR unknown command 'SCRIPT-HELP'", 'SCRIPT', False),
    ("ERR unknown command 'GET', with args beginning with: ", 'EVALSHA', False),
    ('unknown command "EVALSHA"', 'EVALSHA', False),
    ("unknown command 'EVALSHA`, with args beginning with: ", 'EVALSHA', False),
    ("unknown command 'EVALSHA'x", 'EVALSHA', False),
    ("ERR Error running script: unknown command 'SCRIPT'", 'SCRIPT', False),
    ("ERR Error running script (call to f_0123): @user_script:1: unknown command 'EVALSHA'", 'EVALSHA', False),
    ("ERR unknown subcommand 'LOAD'. Try SCRIPT HELP.", 'SCRIPT', False),
    ("NOPERM User has no permissions to run the 'evalsha' command", 'EVALSHA', False),
    ("NOPERM cannot call 'evalsha'", 'EVALSHA', False),
    ('NOSCRIPT No matching script. Please use EVAL.', 'EVALSHA', False),
    ('ERR Error running script: unknown command', 'EVALSHA', False),
]


@pytest.mark.parametrize(('message', 'sent', 'unsupported'), ANSWERS)
def test_only_an_answer_that_redis_does_not_know_the_command_sent_means_that_it_runs_no_scripts(
    message: str, sent: str, unsupported: bool
) -> None:
    adapter = _SyncRedisCoalescing(None, 'p:', 'RedisBackend')
    failed = adapter._failed(redis.ResponseError(message), sent)
    assert isinstance(failed, _CoalesceUnavailable)
    assert (failed.kind, adapter.lua) == (('unsupported', False) if unsupported else ('error', True))


@pytest.mark.parametrize('is_async', [False, True], ids=['sync', 'async'])
@pytest.mark.parametrize(
    ('answers', 'expected'),
    [
        pytest.param(["unknown command 'EVALSHA'"], 'unsupported', id='evalsha-unknown'),
        pytest.param(['NOSCRIPT No matching script', "unknown command 'SCRIPT'"], 'unsupported', id='script-unknown'),
        pytest.param(["unknown command 'SCRIPT'"], 'error', id='script-unknown-to-evalsha'),
        pytest.param(
            ['NOSCRIPT No matching script', "unknown command 'EVALSHA'"], 'error', id='evalsha-unknown-to-load'
        ),
    ],
)
@pytest.mark.asyncio
async def test_the_answer_is_compared_with_the_command_that_the_adapter_sent(
    is_async: bool, answers: list[str], expected: str
) -> None:
    left = list(answers)

    def execute_command(*args: Any, **options: Any) -> Any:
        answer = left.pop(0)
        raise (redis.exceptions.NoScriptError if answer.startswith('NOSCRIPT') else redis.ResponseError)(answer)

    async def async_execute_command(*args: Any, **options: Any) -> Any:
        return execute_command(*args, **options)

    client: Any = (redis.asyncio.Redis if is_async else redis.Redis)()
    client.execute_command = async_execute_command if is_async else execute_command
    adapter = (_AsyncRedisCoalescing if is_async else _SyncRedisCoalescing)(client, 'p:', 'RedisBackend')
    with pytest.raises(_CoalesceUnavailable) as raised:
        await operation(adapter, 'claim', digest(), token(), budget=_OpBudget(1.0, None))
    assert (raised.value.kind, adapter.lua, left) == (expected, expected != 'unsupported', [])
    if is_async:
        await aclose_client(client)
    else:
        close_client(client)


# ------------------------------------------------------------------------------------------------ ACL


async def scenario(side: Side, d: str) -> list[_Reply]:
    """Every branch of every operation: what a user with every documented permission gets."""
    owner, other = token(), token()
    claimed = await side.op('claim', d, owner)
    gen = claimed.gen or '1'
    value = f'{gen}.{owner}'
    replies = [claimed, await side.op('claim', d, owner), await side.op('claim', d, other)]
    replies += [await side.op('poll', d, gen, LIMIT), await side.op('refresh', d, value, gen)]
    replies += [await side.op('finish', d, value, gen), await side.op('poll', d, gen, LIMIT)]
    replies += [await side.op('publish', d, value, gen, payload_of(gen))]
    replies += [await side.op('poll', d, gen, LIMIT), await side.op('poll', d, gen, 1)]
    second = await side.op('claim', d, owner)
    replies += [second, await side.op('finish', d, f'{second.gen}.{owner}', second.gen or '1')]
    third = await side.op('claim', d, owner)
    third_gen = third.gen or '1'
    replies += [third, await side.op('release', d, f'{third_gen}.{owner}', third_gen)]
    replies += [await side.op('poll', d, gen + '9', LIMIT)]
    fourth = await side.op('claim', d, owner)
    fourth_gen = fourth.gen or '1'
    replies += [fourth, await side.op('claim', d, other)]
    replies += [await side.op('finish', d, f'{fourth_gen}.{owner}', fourth_gen)]
    replies += [await side.op('release', d, f'{fourth_gen}.{owner}', fourth_gen)]
    replies += [await side.op('poll', d, fourth_gen, LIMIT)]
    return replies


EXPECTED_SCENARIO = [
    'owner',
    'owner',
    'follower',
    'pending',
    'value',
    'value',
    'closed',
    'value',
    'ready',
    'too_large',
    'owner',
    'value',
    'owner',
    'value',
    'lost',
    'owner',
    'follower',
    'value',
    'value',
    'lost',
]


def server_url(request: Any) -> str:
    """The URL of the real Redis of the tests (see tests.test_locking.redis_server_url); skips the test without one."""
    return str(request.getfixturevalue('redis_server_url'))


@contextlib.asynccontextmanager
async def acl_side(request: Any, url: str, rules: tuple[str, ...], kind: str, *, prefix: str | None = None) -> Any:
    prefix = prefix or f'idemptx-test:{uuid.uuid4().hex}:'
    with redis_acl_user(url, f'~{prefix}*', *with_select(url, rules)) as user_url:
        async with side_of(request, kind, url=user_url, prefix=prefix) as side:
            yield side


@pytest.mark.parametrize('kind', ['real-redis', 'real-redis-async'])
@pytest.mark.asyncio
async def test_the_documented_acl_permissions_allow_every_operation(request: Any, kind: str) -> None:
    url = server_url(request)
    async with acl_side(request, url, COALESCE_ACL_RULES, kind) as side:
        admin = redis.Redis.from_url(url)
        try:
            admin.script_flush()  # so that SCRIPT LOAD runs too: this affects the whole server
        finally:
            close_client(admin)
        assert [reply.kind for reply in await scenario(side, digest())] == EXPECTED_SCENARIO
        assert side.adapter.lua is True


DOCS_COALESCE_ACL = re.compile(r'also\s+needs\s+`([^`]*)`')


def test_docs_list_the_permissions_that_coalescing_needs_besides_those_of_the_backend() -> None:
    documented = (Path(__file__).resolve().parents[1] / 'docs' / 'redis-compatibility.md').read_text(encoding='utf-8')
    (found,) = DOCS_COALESCE_ACL.findall(documented)
    assert set(found.split()) == set(COALESCE_ACL_RULES) - set(DOCUMENTED_ACL_RULES['lua'])


# For each command that the scripts need: the state to start from, and the operation that needs it, which a user
# without it gets 'error' for, having sent nothing but the script (not a sign that the server runs no scripts, nor a
# way around it), leaving every key as it was; then what a user with every permission claims.
MISSING = [
    ('+evalsha', 'fresh', 'claim', 'owner'),
    ('+script|load', 'fresh-flushed', 'claim', 'owner'),
    ('+type', 'fresh', 'claim', 'owner'),
    ('+strlen', 'owned', 'claim', 'follower'),
    ('+get', 'owned', 'claim', 'follower'),
    ('+pttl', 'owned', 'claim', 'follower'),
    ('+time', 'fresh', 'claim', 'owner'),
    ('+exists', 'fresh', 'claim', 'owner'),
    ('+set', 'fresh', 'claim', 'owner'),
    ('+pexpire', 'owned', 'refresh', 'follower'),
    ('+del', 'owned', 'finish', 'follower'),
]


@pytest.mark.parametrize('kind', ['real-redis', 'real-redis-async'])
@pytest.mark.parametrize(('missing', 'start', 'op', 'then'), [pytest.param(*case, id=case[0][1:]) for case in MISSING])
@pytest.mark.asyncio
async def test_a_command_that_the_acl_denies_is_an_error(
    request: Any, kind: str, missing: str, start: str, op: str, then: str
) -> None:
    url = server_url(request)
    rules = tuple(rule for rule in COALESCE_ACL_RULES if rule != missing)
    prefix = f'idemptx-test:{uuid.uuid4().hex}:'
    async with side_of(request, kind, prefix=prefix) as admin:
        async with acl_side(request, url, rules, kind, prefix=prefix) as side:
            d, owner = digest(), token()
            gen = '1'
            if start == 'owned':
                gen = (await admin.op('claim', d, owner)).gen
            if start == 'fresh-flushed':
                await admin.redis('script_flush')
            else:
                await admin.redis('script_load', _SCRIPTS[op])  # whatever an earlier test flushed
            before = await admin.state(d)
            args = {
                'claim': (d, token()),
                'refresh': (d, f'{gen}.{owner}', gen),
                'finish': (d, f'{gen}.{owner}', gen),
            }[op]
            sent = recording(side)
            reply = await side.op(op, *args)
            assert reply == _Reply('error')
            assert sent == (['EVALSHA', 'SCRIPT LOAD'] if start == 'fresh-flushed' else ['EVALSHA'])
            assert side.adapter.lua is True  # denied is not unsupported
            after = await admin.state(d)
            assert_every_key_expires(after)
            assert {k: v for k, (v, _) in after.items()} == {k: v for k, (v, _) in before.items()}
            assert (await admin.op('claim', d, token())).kind == then


# A FINISH that the ACL stops halfway, once another process joined: what it leaves, a generation that may still be
# joined ('open') or one that is closed ('closed'), never has an outcome to read. Redis runs the commands of the script
# up to the one refused.
FINISH_DENIED = [('+del', 'open'), ('+set', 'closed')]


@pytest.mark.parametrize('kind', ['real-redis', 'real-redis-async'])
@pytest.mark.parametrize(('missing', 'left'), [pytest.param(*case, id=case[0][1:]) for case in FINISH_DENIED])
@pytest.mark.asyncio
async def test_finish_that_the_acl_stops_once_a_process_joined_leaves_no_outcome_to_read(
    request: Any, kind: str, missing: str, left: str
) -> None:
    url = server_url(request)
    rules = tuple(rule for rule in COALESCE_ACL_RULES if rule != missing)
    prefix = f'idemptx-test:{uuid.uuid4().hex}:'
    async with side_of(request, kind, prefix=prefix) as admin:
        async with acl_side(request, url, rules, kind, prefix=prefix) as side:
            d, owner = digest(), token()
            gen = (await admin.op('claim', d, owner)).gen
            value = f'{gen}.{owner}'
            assert await admin.op('claim', d, token()) == _Reply('follower', gen=gen)
            assert await side.op('finish', d, value, gen) == _Reply('error')
            state = await admin.state(d)
            assert_every_key_expires(state)
            if left == 'open':
                assert set(state) == {'active', 'joined', 'gen'} and state['active'][0] == value
                assert await admin.op('poll', d, gen, LIMIT) == _Reply('pending')
                # Its owner does not know that FINISH failed before it wrote anything: it publishes nothing, and an
                # outcome sent all the same would find no mark to write over.
                assert await admin.op('publish', d, value, gen, payload_of(gen)) == _Reply('value', value=-1)
                assert await admin.op('claim', d, token()) == _Reply('follower', gen=gen)
            else:
                assert 'active' not in state
                assert await admin.op('poll', d, gen, LIMIT) in (_Reply('closed'), _Reply('lost'))
                assert await admin.op('claim', d, token()) == _Reply('owner', gen=succ(gen))
            assert await admin.op('poll', d, gen, LIMIT) in (_Reply('pending'), _Reply('closed'), _Reply('lost'))
            # RELEASE, which its owner sends instead, ends G without an outcome: its followers claim again.
            assert (await admin.op('release', d, value, gen)).kind == 'value'
            assert await admin.op('poll', d, gen, LIMIT) == _Reply('lost')


@pytest.mark.parametrize('kind', ['real-redis', 'real-redis-async'])
@pytest.mark.asyncio
async def test_a_user_that_may_write_the_counter_only_leaves_every_key_with_its_time_to_live(
    request: Any, kind: str
) -> None:
    url = server_url(request)
    prefix = f'idemptx-test:{uuid.uuid4().hex}:'
    rules = (f'%R~{prefix}*', f'%W~{prefix}*:gen', *COALESCE_ACL_RULES)
    d = digest()
    async with side_of(request, kind, prefix=prefix) as admin:
        with redis_acl_user(url, *with_select(url, rules)) as user_url:
            async with side_of(request, kind, url=user_url, prefix=prefix) as side:
                assert await side.op('claim', d, token()) == _Reply('error')
        # Redis checks the keys that EVALSHA names before it runs the script: it writes nothing.
        assert await admin.state(d) == {}
        assert (await admin.op('claim', d, token())).kind == 'owner'


@pytest.mark.parametrize('kind', ['real-redis', 'real-redis-async'])
@pytest.mark.asyncio
async def test_claims_need_neither_incr_nor_pexpire(request: Any, kind: str) -> None:
    url = server_url(request)
    rules = (*(rule for rule in COALESCE_ACL_RULES if rule != '+pexpire'), '-incr', '-pexpire')
    async with acl_side(request, url, rules, kind) as side:
        d = digest()
        assert (await side.op('claim', d, token())).kind == 'owner'
        assert (await side.op('claim', d, token())).kind == 'follower'


@pytest.fixture
def proxy(request: pytest.FixtureRequest) -> Any:
    with RedisFaultProxy(server_url(request)) as made:
        yield made


@pytest.mark.asyncio
@pytest.mark.parametrize('op', ['claim', 'finish'])
@pytest.mark.parametrize(
    ('kind', 'options'), [pytest.param(*param.values[0], id=param.id) for param in adapter_params(every_protocol=False)]
)
async def test_a_script_whose_reply_the_network_loses_is_an_error_and_is_not_sent_again(
    request: pytest.FixtureRequest, proxy: RedisFaultProxy, kind: str, options: dict[str, Any], op: str
) -> None:
    async with (
        side_of(request, kind, **options) as direct,
        side_of(request, kind, url=proxy.url, prefix=direct.backend.prefix, **options) as side,
    ):
        d, owner = digest(), token()
        args: tuple[Any, ...] = (d, owner)
        if op == 'finish':
            gen = (await direct.op('claim', d, owner)).gen  # nobody joined: FINISH deletes the claim
            args = (d, f'{gen}.{owner}', gen)
        await direct.redis('script_load', _SCRIPTS[op])
        sha = _SHAS[op].encode()
        lost = proxy.lose_reply(lambda command: command[0].upper() == b'EVALSHA' and command[1] == sha)
        reply = await side.op(op, *args)
        assert reply == _Reply('error')
        assert lost.wait() and proxy.count('EVALSHA') == 1  # tried once: what it did is not known
        state = await direct.state(d)
        if op == 'claim':
            assert state['active'][0].endswith(owner) and 0 < state['active'][1] <= LEASE_MS  # it did run
        else:
            assert 'active' not in state
        assert all(ttl > 0 for _, ttl in state.values())
        await side.ping_after()
