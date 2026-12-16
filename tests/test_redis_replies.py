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
    REAL_REDIS_KINDS,
    REAL_REDIS_PROTOCOLS,
    STEP_TIMEOUT,
    WATCH_FALLBACK_KINDS,
    FakeClock,
    Handler,
    HookedBackend,
    backend_of_kind,
    build_app,
    client_for,
    client_retrying_every_exception,
    connections_in_use,
    force_expire_lock,
    guard_left_on,
    interfere_with_watch_attempts,
    is_in_progress,
    lock_seconds_left,
    logged,
    other_client,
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


# Each command whose reply an operation reads: the operation, who holds the lock before it, and the command.
COMMANDS = {
    'get': (get, None, 'GET'),
    'set': (store, None, 'SET'),
    'acquire-set-nx': (acquire, None, 'SET'),
    'acquire-get': (acquire, 'other', 'GET'),
    'release-script': (release, TOKEN, 'EVALSHA'),
    'refresh-script': (refresh, TOKEN, 'EVALSHA'),
    'commit-script': (commit, TOKEN, 'EVALSHA'),
    'release-watch': (release, TOKEN, 'WATCH'),
    'refresh-watch': (refresh, TOKEN, 'WATCH'),
    'commit-watch': (commit, TOKEN, 'WATCH'),
    'release-get': (release, TOKEN, 'GET'),
    'refresh-get': (refresh, TOKEN, 'GET'),
    'commit-get': (commit, TOKEN, 'GET'),
    'release-del': (release, TOKEN, 'DEL'),
    'refresh-pexpire': (refresh, TOKEN, 'PEXPIRE'),
    'commit-exists': (commit, None, 'EXISTS'),
    'commit-set-without-lock': (commit, None, 'SET'),
    'commit-set': (commit, TOKEN, 'SET'),
    'commit-del': (commit, TOKEN, 'DEL'),
}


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


class SomeList(list):
    """A list, but not exactly one."""


NOT_A_VALUE = [ECHOED, True, False, 1, EqualStr('other'), EqualBytes(b'other'), bytearray(b'{}'), Mock(spec=str)]
NOT_OK = [ECHOED, False, 1, 0, 'ok', b'ok', b'', 'QUEUED', EqualStr('ok'), EqualBytes(b'OK'), Mock(spec=bool)]
NOT_A_FLAG = [ECHOED, None, 2, -1, 1.0, b'1', '0', TrueInt(0), TrueInt(1), Mock(spec=bool), Mock(spec=int)]
NOT_A_FLAG_NOR_A_BOOL = [*NOT_A_FLAG, True, False]

# For each of COMMANDS, values that redis-py does not return for a reply of Redis to it, nor are such a reply.
INVALID_REPLIES = {
    'get': NOT_A_VALUE,
    'set': [*NOT_OK, None],
    'acquire-set-nx': NOT_OK,
    'acquire-get': NOT_A_VALUE,
    'release-script': NOT_A_FLAG_NOR_A_BOOL,
    'refresh-script': NOT_A_FLAG_NOR_A_BOOL,
    'commit-script': NOT_A_FLAG_NOR_A_BOOL,
    'release-watch': [*NOT_OK, None],
    'refresh-watch': [*NOT_OK, None],
    'commit-watch': [*NOT_OK, None],
    'release-get': NOT_A_VALUE,
    'refresh-get': NOT_A_VALUE,
    'commit-get': NOT_A_VALUE,
    'release-del': NOT_A_FLAG_NOR_A_BOOL,
    'refresh-pexpire': NOT_A_FLAG,
    'commit-exists': NOT_A_FLAG_NOR_A_BOOL,
    'commit-set-without-lock': [*NOT_OK, None],
    'commit-set': [*NOT_OK, None],
    'commit-del': [*NOT_A_FLAG_NOR_A_BOOL, 0],  # the lock was ours when EXEC ran: DEL found it
}

# And each value that it can have, as redis-py's own callback makes it and as Redis sends it, with what the operation
# then returns.
OK = [(True, True), (b'OK', True), ('OK', True)]
FLAG = [(1, True), (0, False)]
VALID_REPLIES = {
    'get': [(None, None), (b'', None), ('', None), (b'{"v": 2}', {'v': 2}), ('{"v": 2}', {'v': 2})],
    'set': [(reply, None) for reply, _ in OK],
    'acquire-set-nx': [*OK, (None, True)],  # None: the GET that follows finds the lock of this token
    'acquire-get': [(None, False), (b'other', False), ('other', False), (TOKEN.encode(), True), (TOKEN, True)],
    'release-script': FLAG,
    'refresh-script': FLAG,
    'commit-script': FLAG,
    'release-watch': OK,
    'refresh-watch': OK,
    'commit-watch': OK,
    'release-get': [(None, False), (b'other', False), ('other', False), (TOKEN.encode(), True), (TOKEN, True)],
    'refresh-get': [(None, False), (b'other', False), ('other', False), (TOKEN.encode(), True), (TOKEN, True)],
    'commit-get': [(None, True), (b'other', False), ('other', False), (TOKEN.encode(), True), (TOKEN, True)],
    'release-del': FLAG,
    'refresh-pexpire': [*FLAG, (True, True), (False, False)],
    'commit-exists': [(0, True), (1, False)],
    'commit-set-without-lock': OK,
    'commit-set': OK,
    'commit-del': [(1, True)],
}


def reply_params(replies: dict) -> list:
    """(kind, name, reply) for each reply of `replies`: only a real Redis runs the scripts."""
    return [
        pytest.param(kind, name, reply, id=f'{kind}-{name}-{number}')
        for name, listed in replies.items()
        for number, reply in enumerate(listed)
        for kind in (REAL_REDIS_KINDS if name.endswith('-script') else WATCH_FALLBACK_KINDS)
    ]


@contextlib.asynccontextmanager
async def backend_before(request, kind: str, name: str, **client_options):
    """A backend of `kind` in the state that COMMANDS[name] starts from, and on its path: the scripts, or WATCH."""
    async with backend_of_kind(request, kind, **client_options) as storage:
        storage._scripting_supported = name.endswith('-script')
        owner = COMMANDS[name][1]
        if owner is not None:
            assert await resolve(storage.acquire_lock('k', ttl=10, token=owner)) is True
        yield storage


# What the message of the error says that was expected, for each name of the command in it.
EXPECTED = {
    'GET': 'bytes, str or None',
    'SET': 'True or OK',
    'SET NX': 'True, OK or None',
    'WATCH': 'True or OK',
    'EVALSHA': '1 or 0',
    'EXISTS': '1 or 0',
    'DEL': '1 or 0',
    'PEXPIRE': '1 or 0, or True or False',
}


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


def assert_connections_were_given_back(storage) -> None:
    assert connections_in_use(storage) == 0
    assert all(
        guard_left_on(connection) == set() for connection in storage.redis.connection_pool._available_connections
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(('kind', 'name', 'reply'), reply_params(INVALID_REPLIES))
async def test_reply_that_redis_cannot_have_given_raises(request, kind, name, reply):
    """
    It raises InvalidResponse, once: nothing is sent again, the transaction does not start over, and a server that runs
    scripts is not taken for one without. The error names the command and what it expected, never what it got, and
    carries no other exception along.
    """
    operation, _, command = COMMANDS[name]
    async with backend_before(request, kind, name) as storage:
        on_scripts = storage._scripting_supported
        watches = interfere_with_watch_attempts(storage, [])
        replaced = replace_replies(storage, command, reply)

        with pytest.raises(redis.InvalidResponse) as raised:
            await resolve(operation(storage))

        named = 'SET NX' if name == 'acquire-set-nx' else command
        lock_not_deleted = name == 'commit-del' and reply == 0 and not isinstance(reply, bool | TrueInt)
        assert raised.value.args == (message_of(named, '1' if lock_not_deleted else EXPECTED[named]),)
        assert raised.value.__cause__ is None
        # A CancelledError can be there when the task of the test still handles a read that was cancelled: redis-py 4.5.5
        # cancels one before it sends a command, and on Python 3.10 the tasks of pytest-asyncio then go on inside the
        # `except` that caught it, until they wait again. It holds nothing of the reply, nor a key or a token.
        assert type(raised.value.__context__) in (type(None), asyncio.CancelledError)
        assert len(replaced) == 1
        in_transaction = operation in (release, refresh, commit) and not on_scripts
        assert watches == (['watch'] if in_transaction else [])
        assert storage._scripting_supported is on_scripts
        assert_connections_were_given_back(storage)
        assert await resolve(storage.redis.ping()) is True


# Conversions to a subclass of the type of the reply, with which a "no" of Redis would pass for a success if a subclass
# were accepted: the name in COMMANDS of the command whose replies they convert, and the conversion. Another request
# holds the lock all along.
CONVERSIONS_TO_A_SUBCLASS = {
    'refresh-script-int': ('refresh-script', TrueInt),
    'release-script-int': ('release-script', TrueInt),
    'commit-script-int': ('commit-script', TrueInt),
    'acquire-set-nx-str': ('acquire-set-nx', lambda reply: EqualStr('ok')),
    'acquire-get-str': ('acquire-get', lambda reply: EqualStr(reply.decode())),
    'release-get-str': ('release-get', lambda reply: EqualStr(reply.decode())),
    'refresh-get-str': ('refresh-get', lambda reply: EqualStr(reply.decode())),
    'commit-get-str': ('commit-get', lambda reply: EqualStr(reply.decode())),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('kind', 'conversion'),
    [
        (kind, conversion)
        for conversion, (name, _) in CONVERSIONS_TO_A_SUBCLASS.items()
        for kind in (REAL_REDIS_KINDS if name.endswith('-script') else WATCH_FALLBACK_KINDS)
    ],
)
async def test_subclass_of_a_built_in_type_cannot_turn_a_no_of_redis_into_a_success(request, kind, conversion):
    """The lock stays with the request that holds it, and the one that asks for it is not told that it has it."""
    name, convert = CONVERSIONS_TO_A_SUBCLASS[conversion]
    operation, _, command = COMMANDS[name]
    async with backend_of_kind(request, kind) as storage:
        storage._scripting_supported = name.endswith('-script')
        assert await resolve(storage.acquire_lock('k', ttl=10, token='other')) is True
        assert await resolve(operation(storage)) is False

        with response_callbacks_restored(storage):
            converted = convert_replies(storage, command, convert)
            with pytest.raises(redis.InvalidResponse):
                await resolve(operation(storage))

        assert converted == [{'EVALSHA': 0, 'SET': None, 'GET': b'other'}[command]]
        assert await resolve(storage.redis.get(storage._lock_key('k'))) == b'other'
        assert await resolve(storage.get('k')) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
async def test_mock_of_a_bool_is_not_a_reply_to_pexpire(request, kind):
    """
    An object that isinstance() takes for a bool, and that is true, does not confirm that the lock was extended: the
    operation raises, although PEXPIRE may have run by the time the callback returns it.
    """
    async with backend_before(request, kind, 'refresh-pexpire') as storage:
        mock = Mock(spec=bool)
        assert isinstance(mock, bool) and mock

        replace_replies(storage, 'PEXPIRE', mock)

        with pytest.raises(redis.InvalidResponse):
            await resolve(refresh(storage))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('kind', 'name'),
    [(kind, name) for name in COMMANDS if COMMANDS[name][0] in (release, refresh, commit) for kind in REAL_REDIS_KINDS],
)
async def test_connection_is_as_usual_after_an_invalid_reply(request, kind, name):
    """
    The client keeps the connection, the same one for Redis, with no WATCH or MULTI left on it: the next operation, on a
    key that the failed one watched and that changed since, runs once and does what it should.
    """
    operation, _, command = COMMANDS[name]
    async with backend_before(request, kind, name, max_connections=1) as storage:
        watches = interfere_with_watch_attempts(storage, [])
        client_id = await resolve(storage.redis.client_id())
        other = other_client(storage)
        try:
            with response_callbacks_restored(storage):
                replace_replies(storage, command, ECHOED)
                with pytest.raises(redis.InvalidResponse):
                    await resolve(operation(storage))
            connection = next(row for row in other.client_list() if int(row['id']) == client_id)
            assert connection['flags'] == 'N'
            assert connection['multi'] == '-1'

            lock_key = storage._lock_key('k')
            other.set(lock_key, 'next', px=10_000)
            del watches[:]
            assert await resolve(storage.refresh_lock('k', ttl=10, token='next')) is True
            assert await resolve(storage.release_lock('k', token='next')) is True

            assert watches == ([] if storage._scripting_supported else ['watch', 'watch'])
            assert other.exists(lock_key) == 0
            assert await resolve(storage.redis.client_id()) == client_id
        finally:
            close_client(other)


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
        assert replaced != []
        assert_connections_were_given_back(storage)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
@pytest.mark.parametrize('operation', [release, refresh, commit])
@pytest.mark.parametrize(
    'replies', [None, True, [], [1, 1, 1], (1,), (True, 1), SomeList([1]), SomeList([True, 1])], ids=repr
)
async def test_exec_reply_of_another_shape_raises(request, kind, operation, replies):
    """MULTI ... EXEC gives a list with one reply for each of its commands, and nothing else."""
    async with backend_before(request, kind, 'release-watch') as storage:
        make_pipeline = storage.redis.pipeline

        def pipeline(*args, **kwargs):
            pipe = make_pipeline(*args, **kwargs)
            execute = pipe.execute

            def executed():
                execute()
                return replies

            async def executed_async():
                await execute()
                return replies

            pipe.execute = executed_async if isinstance(storage, AsyncRedisBackend) else executed
            return pipe

        storage.redis.pipeline = pipeline

        with pytest.raises(redis.InvalidResponse) as raised:
            await resolve(operation(storage))

        # The two of a commit that releases the lock: SET and DEL.
        assert raised.value.args == (message_of('EXEC', 'a list of 2' if operation is commit else 'a list of 1'),)
        assert raised.value.__cause__ is None
        # A CancelledError as in test_reply_that_redis_cannot_have_given_raises: it holds nothing of the reply.
        assert type(raised.value.__context__) in (type(None), asyncio.CancelledError)

        assert_connections_were_given_back(storage)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', WATCH_FALLBACK_KINDS)
@pytest.mark.parametrize('name', ['get', 'acquire-set-nx', 'release-watch', 'refresh-pexpire', 'commit-del'])
async def test_invalid_reply_is_not_retried_by_a_client_that_retries_every_exception(request, kind, name):
    """The reply is checked once redis-py returned it: whatever the client retries, the command is sent once."""
    operation, _, command = COMMANDS[name]
    async with backend_before(request, kind, name, **client_retrying_every_exception(kind)) as storage:
        replaced = replace_replies(storage, command, ECHOED)

        with pytest.raises(redis.InvalidResponse):
            await resolve(operation(storage))

        assert len(replaced) == 1


# The commands of each path, and every branch of every operation on it.
COMMANDS_OF_PATH = {
    'scripts': ('GET', 'SET', 'EVALSHA'),
    'watch-fallback': ('GET', 'SET', 'WATCH', 'EXISTS', 'DEL', 'PEXPIRE'),
}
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
@pytest.mark.parametrize(
    ('kind', 'path', 'command'),
    [
        (kind, path, command)
        for path, commands in COMMANDS_OF_PATH.items()
        for kind in (REAL_REDIS_KINDS if path == 'scripts' else WATCH_FALLBACK_KINDS)
        for command in (*commands, 'every command')
    ],
)
async def test_response_callback_that_returns_the_reply_as_it_is_changes_nothing(
    request, kind, path, command, decode_responses
):
    """An application may replace redis-py's response callbacks with ones that return what Redis replied."""
    async with backend_of_kind(request, kind, decode_responses=decode_responses) as storage:
        storage._scripting_supported = path == 'scripts'
        replies = {name: [] for name in (COMMANDS_OF_PATH[path] if command == 'every command' else [command])}
        for name, seen in replies.items():

            def as_it_is(reply, seen=seen, **options):
                seen.append(reply)
                return reply

            storage.redis.set_response_callback(name, as_it_is)

        results = {name: await resolve(run(storage)) for name, run, _ in BRANCHES}

        assert results == {name: expected for name, _, expected in BRANCHES}
        ok = 'OK' if decode_responses else b'OK'
        as_redis_sends_them = {
            'SET': {ok, None},
            'WATCH': {ok},
            'EVALSHA': {0, 1},
            'EXISTS': {0, 1},
            'DEL': {1},
            'PEXPIRE': {1},
        }
        for name, seen in replies.items():
            assert seen != []
            assert not any(isinstance(reply, bool) for reply in seen)
            if name != 'GET':
                assert set(seen) == as_redis_sends_them[name]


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
async def echoed_backend(*, is_async: bool, path: str, prefix: str = 'idempotency:', **client_options):
    """A Redis backend whose client is connected to an EchoServer, and that server."""
    with EchoServer() as server:
        options = {'host': '127.0.0.1', 'port': server.port, 'socket_timeout': STEP_TIMEOUT, **client_options}
        client = aioredis.Redis(**options) if is_async else redis.Redis(**options)
        storage = (AsyncRedisBackend if is_async else RedisBackend)(client, prefix=prefix)
        storage._scripting_supported = path == 'scripts'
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

# Each operation, with the commands it sends to such a peer on each path: the reply to the first ends it.
ECHOED_OPERATIONS = {
    'get': (get, ['GET'], ['GET']),
    'set': (store, ['SET'], ['SET']),
    'acquire_lock': (acquire, ['SET'], ['SET']),
    'release_lock': (release, ['EVALSHA'], ['WATCH', 'UNWATCH']),
    'refresh_lock': (refresh, ['EVALSHA'], ['WATCH', 'UNWATCH']),
    'commit_result': (commit, ['EVALSHA'], ['WATCH', 'UNWATCH']),
}


@pytest.mark.asyncio
@pytest.mark.parametrize('is_async', [False, True], ids=['sync', 'async'])
@pytest.mark.parametrize('protocol', ['default', *REAL_REDIS_PROTOCOLS])
@pytest.mark.parametrize('decode_responses', [False, True], ids=['bytes', 'str'])
@pytest.mark.parametrize('path', COMMANDS_OF_PATH)
@pytest.mark.parametrize('operation', ECHOED_OPERATIONS)
async def test_no_operation_succeeds_nor_says_no_when_the_peer_sends_each_command_back(
    is_async, protocol, decode_responses, path, operation
):
    """
    Every operation raises, on a new connection and on one in use: InvalidResponse, unless redis-py refuses the HELLO
    that comes back when it connects with RESP3. It then raises an error of its own, and does not send the command.
    """
    run, *commands = ECHOED_OPERATIONS[operation]
    options = {**REAL_REDIS_PROTOCOLS.get(protocol, {}), 'decode_responses': decode_responses}
    async with echoed_backend(is_async=is_async, path=path, **options) as (storage, server):
        for _ in range(2):
            with pytest.raises(HANDSHAKE_ERRORS) as raised:
                await resolve(run(storage))

            received = server.take_commands()
            sent = [name for name in received if name not in ('HELLO', 'CLIENT')]
            if sent:
                assert type(raised.value) is redis.InvalidResponse
                assert sent == commands[0 if path == 'scripts' else 1]
            else:
                assert 'HELLO' in received
                assert type(raised.value) is not redis.InvalidResponse
        assert storage._scripting_supported is (path == 'scripts')
        assert_connections_were_given_back(storage)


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
async def some_calls_echoed(request, kind: str, path: str, on_echo):
    """
    A SomeCallsEchoed around a backend of `kind`; the lock operations that are echoed take `path`. The echoed connection
    speaks RESP2, so that redis-py sends no HELLO, whose own reply it may refuse, before the first command.
    """
    options = {'is_async': kind.endswith('-async'), 'path': path, **REAL_REDIS_PROTOCOLS['resp2']}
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

echoed_calls = pytest.mark.parametrize(
    ('kind', 'path'), [(kind, path) for kind in WATCH_FALLBACK_KINDS for path in COMMANDS_OF_PATH]
)


@pytest.mark.asyncio
@echoed_calls
@pytest.mark.parametrize('on_cache_error', ['hold_lock', 'release_lock'])
async def test_response_whose_write_was_echoed_is_reported_as_unconfirmed(request, caplog, kind, path, on_cache_error):
    """The write never reached Redis: it is logged, and on_cache_error applies, instead of passing for stored."""
    caplog.set_level(logging.WARNING, logger='idemptx')
    handler = Handler()
    async with some_calls_echoed(request, kind, path, lambda *call: call == ('commit_result', 1)) as storage:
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
@echoed_calls
async def test_refresh_that_was_echoed_is_logged_and_does_not_extend_the_lease(
    request, monkeypatch, caplog, kind, path
):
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
    async with some_calls_echoed(request, kind, path, on_echo) as storage:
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
@echoed_calls
@pytest.mark.parametrize('taken_over', [False, True], ids=['lock-held', 'lock-lost'])
async def test_endpoint_does_not_start_when_the_check_of_its_lock_was_echoed(request, kind, path, taken_over):
    """
    The refresh that confirms the lock before the endpoint starts never reached Redis: the request fails, and runs
    nothing, whether it still has its lock or another request took the key over and stored its response meanwhile.
    """
    handler, other = Handler(), Handler()
    async with some_calls_echoed(request, kind, path, lambda *call: call == ('refresh_lock', 1)) as storage:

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
@echoed_calls
@pytest.mark.parametrize('call', ['get', 'acquire_lock'])
async def test_endpoint_does_not_start_when_reading_the_cache_or_taking_the_lock_was_echoed(request, kind, path, call):
    """The request fails, where it used to answer 409 for a lock that nobody held, and leaves no lock behind."""
    handler = Handler()
    async with some_calls_echoed(request, kind, path, lambda *made: made == (call, 1)) as storage:
        async with client_for(build_app(storage, handler)) as client:
            with pytest.raises(redis.InvalidResponse):
                await send(client, 'k')

            assert handler.calls == 0
            assert storage.counts['release_lock'] == (1 if call == 'acquire_lock' else 0)
            assert status(await send(client, 'k')) == 'new'
            assert handler.calls == 1


@pytest.mark.asyncio
@echoed_calls
async def test_release_that_was_echoed_is_logged_and_leaves_the_error_of_the_endpoint(request, caplog, kind, path):
    """The release never reached Redis: it is logged, and the lock stays until lock_ttl ends."""
    caplog.set_level(logging.WARNING, logger='idemptx')
    handler = Handler()
    handler.errors[1] = RuntimeError('the endpoint failed')
    async with some_calls_echoed(request, kind, path, lambda *call: call == ('release_lock', 1)) as storage:
        async with client_for(build_app(storage, handler)) as client:
            with pytest.raises(RuntimeError, match='the endpoint failed'):
                await send(client, 'k')

            assert logged_invalid_reply(caplog, 'Failed to release idempotency lock')
            assert is_in_progress(await send(client, 'k'))
            assert handler.calls == 1
