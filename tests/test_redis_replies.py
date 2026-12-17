"""
Which values the Redis backends accept from redis-py for each of their commands, and what they do with any other.

A lock counts as held or extended, and a response as stored, only on what redis-py's own response callback makes of the
reply that Redis gives to that command, or on that reply as it is, of exactly the built-in type. Anything else raises
redis.InvalidResponse, which @idempotent handles as any storage failure. EchoServer stands for the case in which this
was found: a TCP connection whose other end sends each command back, as one that connected to itself does.
"""

import asyncio
import contextlib
import logging
import re
import socketserver
import threading
from unittest.mock import Mock

import pytest
import redis
import redis.asyncio as aioredis
from idemptx import decorator as decorator_module
from idemptx.backend.redis import AsyncRedisBackend, RedisBackend

from tests.redis_compat import aclose_client, close_client
from tests.test_locking import (  # noqa: F401 (redis_server_url: a fixture of the tests)
    REAL_REDIS_PROTOCOLS,
    REDIS_KINDS,
    STEP_TIMEOUT,
    FakeClock,
    Handler,
    HookedBackend,
    backend_of_kind,
    build_app,
    client_for,
    connections_in_use,
    force_expire_lock,
    is_in_progress,
    lock_seconds_left,
    logged,
    redis_server_url,
    resolve,
    run_decorator_on_clock,
    send,
    status,
    wait_for,
)

TOKEN = 'secret-token'
ECHOED = [b'SET', b'secret-key', b'secret-token']

# --------------------------------------------------------------------------- the reply to each command


def get(storage):
    return storage.get('k')


def store(storage):
    return storage.set('k', {'v': 1}, ttl=10)


def acquire(storage):
    return storage.acquire_lock('k', ttl=10, token=TOKEN)


def release(storage):
    return storage.release_lock('k', token=TOKEN)


def refresh(storage):
    return storage.refresh_lock('k', ttl=10, token=TOKEN)


def commit(storage):
    return storage.commit_result('k', {'v': 1}, ttl=10, token=TOKEN)


# Each operation: what it does, who holds the lock before it, and the command whose reply it reads.
COMMANDS = {
    'get': (get, None, 'GET'),
    'set': (store, None, 'SET'),
    'acquire': (acquire, None, 'EVALSHA'),
    'release': (release, TOKEN, 'EVALSHA'),
    'refresh': (refresh, TOKEN, 'EVALSHA'),
    'commit': (commit, TOKEN, 'EVALSHA'),
}
# What the message of the error says that was expected.
EXPECTED = {'GET': 'bytes, str or None', 'SET': 'True or OK', 'EVALSHA': '1 or 0'}


class TrueInt(int):
    """An int that is true whatever its value: a subclass may say so of a 0 of Redis."""

    def __bool__(self) -> bool:
        return True


class EqualStr(str):
    """A str that is equal to anything: to OK, or to the token of the lock."""

    def __eq__(self, other: object) -> bool:
        return True

    __hash__ = str.__hash__


class EqualBytes(bytes):
    """The same for bytes."""

    def __eq__(self, other: object) -> bool:
        return True

    __hash__ = bytes.__hash__


NOT_A_VALUE = [ECHOED, True, False, 1, EqualStr('other'), EqualBytes(b'other'), bytearray(b'{}'), Mock(spec=str)]
NOT_OK = [ECHOED, False, 1, 0, 'ok', b'ok', b'', 'QUEUED', EqualStr('ok'), EqualBytes(b'OK'), Mock(spec=bool)]
NOT_A_FLAG = [ECHOED, None, 2, -1, 1.0, b'1', '0', True, False, TrueInt(0), TrueInt(1), Mock(spec=int)]

# For each command, values that redis-py does not return for a reply of Redis to it, nor are such a reply.
INVALID_REPLIES = {'GET': NOT_A_VALUE, 'SET': [*NOT_OK, None], 'EVALSHA': NOT_A_FLAG}

# And each value that it can have, as redis-py's own callback makes it and as Redis sends it, with what the operation
# then returns.
VALID_REPLIES = {
    'GET': [(None, None), (b'', None), ('', None), (b'{"v": 2}', {'v': 2}), ('{"v": 2}', {'v': 2})],
    'SET': [(True, None), (b'OK', None), ('OK', None)],
    'EVALSHA': [(1, True), (0, False)],
}


def reply_params(replies: dict) -> list:
    """(kind, name, reply) for each reply of `replies` to the command of each operation."""
    return [
        pytest.param(kind, name, reply, id=f'{kind}-{name}-{number}')
        for name, (_, _, command) in COMMANDS.items()
        for number, reply in enumerate(replies[command])
        for kind in REDIS_KINDS
    ]


@contextlib.asynccontextmanager
async def backend_before(request, kind: str, name: str, **client_options):
    """A backend of `kind` in the state that COMMANDS[name] starts from."""
    async with backend_of_kind(request, kind, **client_options) as storage:
        owner = COMMANDS[name][1]
        if owner is not None:
            assert await resolve(storage.acquire_lock('k', ttl=10, token=owner)) is True
        yield storage


def message_of(command: str, expected: str) -> str:
    """The whole message of the error: it depends on the command only, never on what redis-py returned."""
    return (
        f'invalid reply to {command}: expected {expected}. Whether the command ran is unknown. The other end of the '
        'connection may not be a Redis server, or a response callback of the client may have changed the reply'
    )


def replace_replies(storage, command: str, value) -> list:
    """
    Makes the client of `storage` return `value` for each `command`, which runs as usual, through a response callback,
    as an application can set one. Returns the list of the replies it replaced.
    """
    return convert_replies(storage, command, lambda reply: value)


def convert_replies(storage, command: str, convert) -> list:
    """The same with what `convert` makes of each reply, as it is before redis-py's own callback."""
    converted = []

    def callback(reply, **options):
        converted.append(reply)
        return convert(reply)

    storage.redis.set_response_callback(command, callback)
    return converted


@contextlib.contextmanager
def response_callbacks_restored(storage):
    """Puts the response callbacks of the client back at the end."""
    callbacks = storage.redis.response_callbacks
    before = dict(callbacks)
    try:
        yield
    finally:
        callbacks.clear()
        callbacks.update(before)


@pytest.mark.asyncio
@pytest.mark.parametrize(('kind', 'name', 'reply'), reply_params(INVALID_REPLIES))
async def test_reply_that_redis_cannot_have_given_raises(request, kind, name, reply):
    """
    It raises InvalidResponse, once: nothing is sent again. The error names the command and what it expected, never what
    it got, and carries no other exception along.
    """
    operation, _, command = COMMANDS[name]
    async with backend_before(request, kind, name) as storage:
        replaced = replace_replies(storage, command, reply)

        with pytest.raises(redis.InvalidResponse) as raised:
            await resolve(operation(storage))

        assert raised.value.args == (message_of(command, EXPECTED[command]),)
        assert raised.value.__cause__ is None
        # A CancelledError can be there when the task of the test still handles a read that was cancelled: redis-py 4.5.5
        # cancels one before it sends a command, and on Python 3.10 the tasks of pytest-asyncio then go on inside the
        # `except` that caught it, until they wait again. It holds nothing of the reply, nor a key or a token.
        assert type(raised.value.__context__) in (type(None), asyncio.CancelledError)
        assert len(replaced) == 1
        assert connections_in_use(storage) == 0
        assert await resolve(storage.redis.ping()) is True


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REDIS_KINDS)
@pytest.mark.parametrize('operation', [acquire, release, refresh, commit])
async def test_subclass_of_int_cannot_turn_a_no_of_redis_into_a_success(request, kind, operation):
    """The lock stays with the request that holds it, and the one that asks for it is not told that it has it."""
    async with backend_of_kind(request, kind) as storage:
        assert await resolve(storage.acquire_lock('k', ttl=10, token='other')) is True
        assert await resolve(operation(storage)) is False

        with response_callbacks_restored(storage):
            converted = convert_replies(storage, 'EVALSHA', TrueInt)
            with pytest.raises(redis.InvalidResponse):
                await resolve(operation(storage))

        assert converted == [0]
        assert await resolve(storage.redis.get(storage._lock_key('k'))) == b'other'
        assert await resolve(storage.get('k')) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(('kind', 'name', 'reply'), reply_params(VALID_REPLIES))
async def test_reply_that_redis_gives_is_taken_as_redis_py_converts_it_and_as_it_is(request, kind, name, reply):
    operation, _, command = COMMANDS[name]
    value, expected = reply
    async with backend_before(request, kind, name) as storage:
        replaced = replace_replies(storage, command, value)

        result = await resolve(operation(storage))

        assert result == expected
        assert type(result) is type(expected)
        assert len(replaced) == 1
        assert connections_in_use(storage) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REDIS_KINDS)
@pytest.mark.parametrize('name', COMMANDS)
async def test_invalid_reply_is_not_retried_by_a_client_that_retries_every_exception(request, kind, name):
    """The reply is checked once redis-py returned it: whatever the client retries, the command is sent once."""
    operation, _, command = COMMANDS[name]
    retry = (aioredis.retry.Retry if kind.endswith('-async') else redis.retry.Retry)(redis.backoff.NoBackoff(), 3)
    async with backend_before(request, kind, name, retry=retry, retry_on_error=[Exception]) as storage:
        replaced = replace_replies(storage, command, ECHOED)

        with pytest.raises(redis.InvalidResponse):
            await resolve(operation(storage))

        assert len(replaced) == 1


# Every branch of every operation.
BRANCHES = [
    ('get, nothing stored', lambda storage: storage.get('k'), None),
    ('acquire', lambda storage: storage.acquire_lock('k', ttl=10, token='a'), True),
    ('acquire, same token', lambda storage: storage.acquire_lock('k', ttl=10, token='a'), True),
    ('acquire, other token', lambda storage: storage.acquire_lock('k', ttl=10, token='b'), False),
    ('refresh', lambda storage: storage.refresh_lock('k', ttl=10, token='a'), True),
    ('refresh, other token', lambda storage: storage.refresh_lock('k', ttl=10, token='b'), False),
    ('commit, other token', lambda storage: storage.commit_result('k', {'v': 0}, ttl=10, token='b'), False),
    ('commit', lambda storage: storage.commit_result('k', {'v': 1}, ttl=10, token='a'), True),
    ('get', lambda storage: storage.get('k'), {'v': 1}),
    ('commit, response stored', lambda storage: storage.commit_result('k', {'v': 2}, ttl=10, token='a'), False),
    ('commit, no lock', lambda storage: storage.commit_result('k2', {'v': 3}, ttl=10, token='a'), True),
    ('acquire another key', lambda storage: storage.acquire_lock('k3', ttl=10, token='c'), True),
    ('release, other token', lambda storage: storage.release_lock('k3', token='d'), False),
    ('release', lambda storage: storage.release_lock('k3', token='c'), True),
    ('release, no lock', lambda storage: storage.release_lock('k3', token='c'), False),
    ('set', lambda storage: storage.set('k4', {'v': 4}, ttl=10), None),
    ('get what was set', lambda storage: storage.get('k4'), {'v': 4}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize('decode_responses', [False, True], ids=['bytes', 'str'])
@pytest.mark.parametrize('kind', REDIS_KINDS)
async def test_response_callback_that_returns_the_reply_as_it_is_changes_nothing(request, kind, decode_responses):
    """An application may replace redis-py's response callbacks with ones that return what Redis replied."""
    async with backend_of_kind(request, kind, decode_responses=decode_responses) as storage:
        replies = {name: [] for name in EXPECTED}
        for name, seen in replies.items():

            def as_it_is(reply, seen=seen, **options):
                seen.append(reply)
                return reply

            storage.redis.set_response_callback(name, as_it_is)

        results = {name: await resolve(run(storage)) for name, run, _ in BRANCHES}

        assert results == {name: expected for name, _, expected in BRANCHES}
        assert set(replies['SET']) == {'OK' if decode_responses else b'OK'}
        assert set(replies['EVALSHA']) == {0, 1}
        assert replies['GET'] != []


# --------------------------------------------------------------------------- a peer that sends each command back


class EchoServer:
    """
    Sends back each byte it receives, on 127.0.0.1, on a port of its own: what a client reads on a TCP connection that
    connected to itself, without depending on the port that the system picks. redis-py reads each command it sent as
    the reply to it, a list. Use it as a context manager.
    """

    def __init__(self) -> None:
        self.received = bytearray()
        echo = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                with contextlib.suppress(OSError):  # the client closed the connection
                    while data := self.request.recv(65536):
                        echo.received += data
                        self.request.sendall(data)

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True

        self._server = Server(('127.0.0.1', 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)

    def __enter__(self) -> 'EchoServer':
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(STEP_TIMEOUT)

    def take_commands(self) -> list:
        """The names of the commands received since the last call, those that set up a connection included."""
        names = re.findall(rb'\*\d+\r\n\$\d+\r\n([A-Z]+)\r\n', bytes(self.received))
        self.received.clear()
        return [name.decode() for name in names]


@contextlib.asynccontextmanager
async def echoed_backend(*, is_async: bool, prefix: str = 'idempotency:', **client_options):
    """A Redis backend whose client is connected to an EchoServer, and that server."""
    with EchoServer() as server:
        options = {'host': '127.0.0.1', 'port': server.port, 'socket_timeout': STEP_TIMEOUT, **client_options}
        client = aioredis.Redis(**options) if is_async else redis.Redis(**options)
        storage = (AsyncRedisBackend if is_async else RedisBackend)(client, prefix=prefix)
        try:
            yield storage, server
        finally:
            if is_async:
                await aclose_client(client)
            else:
                close_client(client)


# What redis-py raises for a reply to HELLO that is not a map: the AttributeError of reading the list as one, or an
# error of its own.
HANDSHAKE_ERRORS = (AttributeError, redis.RedisError)


@pytest.mark.asyncio
@pytest.mark.parametrize('is_async', [False, True], ids=['sync', 'async'])
@pytest.mark.parametrize('protocol', ['default', *REAL_REDIS_PROTOCOLS])
@pytest.mark.parametrize('decode_responses', [False, True], ids=['bytes', 'str'])
@pytest.mark.parametrize('name', COMMANDS)
async def test_no_operation_succeeds_nor_says_no_when_the_peer_sends_each_command_back(
    is_async, protocol, decode_responses, name
):
    """
    Every operation raises, on a new connection and on one in use: InvalidResponse, unless redis-py refuses the HELLO
    that comes back when it connects with RESP3. It then raises an error of its own, and does not send the command.
    """
    run, _, command = COMMANDS[name]
    options = {**REAL_REDIS_PROTOCOLS.get(protocol, {}), 'decode_responses': decode_responses}
    async with echoed_backend(is_async=is_async, **options) as (storage, server):
        for _ in range(2):
            with pytest.raises(HANDSHAKE_ERRORS) as raised:
                await resolve(run(storage))

            received = server.take_commands()
            sent = [name for name in received if name not in ('HELLO', 'CLIENT')]
            if sent:
                assert type(raised.value) is redis.InvalidResponse
                assert sent == [command]
            else:
                assert 'HELLO' in received
                assert type(raised.value) is not redis.InvalidResponse
        assert connections_in_use(storage) == 0


# --------------------------------------------------------------------------- requests that get such a connection


class SomeCallsEchoed(HookedBackend):
    """
    `inner`, as if its client's pool also held a connection whose other end sends each command back: the calls for
    which `on_echo(name, index)` is true, the index counted from 1 for each method, go to `echoing`, which has one.
    """

    def __init__(self, inner, echoing, on_echo) -> None:
        super().__init__(inner)
        self.echoing = echoing
        self.on_echo = on_echo

    async def _call(self, name, *args, **kwargs):
        if self.on_echo(name, self.counts[name] + 1):
            self.counts[name] += 1
            return await resolve(getattr(self.echoing, name)(*args, **kwargs))
        return await super()._call(name, *args, **kwargs)


@contextlib.asynccontextmanager
async def some_calls_echoed(request, kind: str, on_echo):
    """
    A SomeCallsEchoed around a backend of `kind`. The echoed connection speaks RESP2, so that redis-py sends no HELLO, whose own reply it may refuse, before the first command.
    """
    options = {'is_async': kind.endswith('-async'), **REAL_REDIS_PROTOCOLS['resp2']}
    async with backend_of_kind(request, kind) as storage:
        async with echoed_backend(prefix=storage.prefix, **options) as (echoing, _):
            yield SomeCallsEchoed(storage, echoing, on_echo)


def logged_invalid_reply(caplog, text: str) -> bool:
    """Whether `text` was logged with the traceback of an InvalidResponse."""
    return any(
        text in record.getMessage() and record.exc_info and isinstance(record.exc_info[1], redis.InvalidResponse)
        for record in caplog.records
    )


KEY = decorator_module._storage_key('POST', '/pay', 'k')


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REDIS_KINDS)
@pytest.mark.parametrize('on_cache_error', ['hold_lock', 'release_lock'])
async def test_response_whose_write_was_echoed_is_reported_as_unconfirmed(request, caplog, kind, on_cache_error):
    """The write never reached Redis: it is logged, and on_cache_error applies, instead of passing for stored."""
    caplog.set_level(logging.WARNING, logger='idemptx')
    handler = Handler()
    async with some_calls_echoed(request, kind, lambda *call: call == ('commit_result', 1)) as storage:
        async with client_for(build_app(storage, handler, on_cache_error=on_cache_error)) as client:
            first = await send(client, 'k')

            assert (status(first), first.json()) == ('new', {'call': 1})
            assert logged_invalid_reply(caplog, 'Could not confirm storing the response')
            assert await resolve(storage.inner.get(KEY)) is None

            retry = await send(client, 'k')
            if on_cache_error == 'hold_lock':
                assert logged(caplog, 'attempting to hold the lock')
                assert is_in_progress(retry)
                assert handler.calls == 1
                assert await lock_seconds_left(storage.inner, KEY) > 20  # the default lock_ttl is 30
                await force_expire_lock(storage.inner, KEY)
                retry = await send(client, 'k')
            else:
                assert logged(caplog, 'attempting to release the lock')

            assert (status(retry), retry.json()) == ('new', {'call': 2})
            replay = await send(client, 'k')
            assert (status(replay), replay.json()) == ('hit', {'call': 2})


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REDIS_KINDS)
async def test_refresh_that_was_echoed_is_logged_and_does_not_extend_the_lease(request, monkeypatch, caplog, kind):
    """The heartbeat's refreshes never reached Redis: the request must not count on a lock that nothing extended."""
    caplog.set_level(logging.WARNING, logger='idemptx')
    clock = FakeClock()
    leases = run_decorator_on_clock(monkeypatch, clock)
    confirmed_at = clock.now
    three_beats = asyncio.Event()
    valid_until = []

    def on_echo(name, index):
        if name != 'refresh_lock' or index == 1:  # the first refresh confirms the lock before the endpoint starts
            return False
        valid_until.append(leases[0]._valid_until)
        clock.advance(0.01)  # a refresh taken for a success would move the end of the lease
        if len(valid_until) == 3:
            three_beats.set()
        return True

    handler = Handler()
    gate = handler.block(1)
    async with some_calls_echoed(request, kind, on_echo) as storage:
        async with client_for(build_app(storage, handler, lock_ttl=0.3)) as client:
            task = asyncio.create_task(send(client, 'k'))
            await wait_for(three_beats)
            storage.on_echo = lambda name, index: False

            # As the confirmation left it: lock_ttl, less its safety margin of a tenth.
            assert valid_until == pytest.approx([confirmed_at + 0.27] * len(valid_until), rel=0, abs=1e-6)
            assert logged_invalid_reply(caplog, 'Failed to refresh idempotency lock')
            assert not leases[0].lost  # what a refresh that Redis answered with "no" would have made it
            clock.advance(0.3)
            assert not leases[0].valid
            gate.set()
            response = await task

        assert (status(response), response.json()) == ('new', {'call': 1})
        assert handler.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REDIS_KINDS)
@pytest.mark.parametrize('taken_over', [False, True], ids=['lock-held', 'lock-lost'])
async def test_endpoint_does_not_start_when_the_check_of_its_lock_was_echoed(request, kind, taken_over):
    """
    The refresh that confirms the lock before the endpoint starts never reached Redis: the request fails, and runs
    nothing, whether it still has its lock or another request took the key over and stored its response meanwhile.
    """
    handler, other = Handler(), Handler()
    async with some_calls_echoed(request, kind, lambda *call: call == ('refresh_lock', 1)) as storage:

        async def take_over(info):
            if info.index == 2 and taken_over:  # the cache was read again under the lock: nothing stored
                await force_expire_lock(storage.inner, KEY)
                async with client_for(build_app(storage.inner, other)) as another:
                    assert status(await send(another, 'k')) == 'new'

        storage.after['get'] = take_over
        async with client_for(build_app(storage, handler)) as client:
            with pytest.raises(redis.InvalidResponse):
                await send(client, 'k')
            assert handler.calls == 0

            retry = await send(client, 'k')

        assert status(retry) == ('hit' if taken_over else 'new')
        assert (handler.calls, other.calls) == ((0, 1) if taken_over else (1, 0))


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REDIS_KINDS)
@pytest.mark.parametrize('call', ['get', 'acquire_lock'])
async def test_endpoint_does_not_start_when_reading_the_cache_or_taking_the_lock_was_echoed(request, kind, call):
    """The request fails, where it used to answer 409 for a lock that nobody held, and leaves no lock behind."""
    handler = Handler()
    async with some_calls_echoed(request, kind, lambda *made: made == (call, 1)) as storage:
        async with client_for(build_app(storage, handler)) as client:
            with pytest.raises(redis.InvalidResponse):
                await send(client, 'k')

            assert handler.calls == 0
            assert storage.counts['release_lock'] == (1 if call == 'acquire_lock' else 0)
            assert status(await send(client, 'k')) == 'new'
            assert handler.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', REDIS_KINDS)
async def test_release_that_was_echoed_is_logged_and_leaves_the_error_of_the_endpoint(request, caplog, kind):
    """The release never reached Redis: it is logged, and the lock stays until lock_ttl ends."""
    caplog.set_level(logging.WARNING, logger='idemptx')
    handler = Handler()
    handler.errors[1] = RuntimeError('the endpoint failed')
    async with some_calls_echoed(request, kind, lambda *call: call == ('release_lock', 1)) as storage:
        async with client_for(build_app(storage, handler)) as client:
            with pytest.raises(RuntimeError, match='the endpoint failed'):
                await send(client, 'k')

            assert logged_invalid_reply(caplog, 'Failed to release idempotency lock')
            assert is_in_progress(await send(client, 'k'))
            assert handler.calls == 1
