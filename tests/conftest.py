import asyncio
import contextlib
import faulthandler
import gc
import logging
import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
import warnings
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import fakeredis
import pytest
import pytest_asyncio
import redis
import redis.asyncio as aioredis
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from idemptx import coalescing
from idemptx import decorator as decorator_module
from idemptx.backend.memory import InMemoryBackend
from idemptx.backend.redis import AsyncRedisBackend, RedisBackend
from idemptx.decorator import idempotent
from idemptx.exceptions import install_exception_handlers

from tests.coalescing_helpers import holding_requests
from tests.helpers import STEP_TIMEOUT
from tests.redis_compat import aclose_client, close_client

# Set IDEMPTX_TEST_REDIS_URL (e.g. redis://127.0.0.1:6379/0) to also run every backend test against a real
# Redis server. Each test gets its own key prefix, and its keys are deleted afterwards. Use a Redis meant for
# testing only, not a shared one: some tests in test_locking.py change the whole server (SCRIPT FLUSH, ACL users).
REDIS_URL = os.environ.get('IDEMPTX_TEST_REDIS_URL')
# Set IDEMPTX_REQUIRE_REAL_REDIS=1, as CI does, to make the run fail instead of leaving out or skipping the real-Redis
# tests when IDEMPTX_TEST_REDIS_URL is not set or no Redis server answers there.
REQUIRE_REAL_REDIS = os.environ.get('IDEMPTX_REQUIRE_REAL_REDIS', '') not in ('', '0')
BACKENDS = ['memory', 'redis', 'async-redis']
if REDIS_URL:
    BACKENDS += ['real-redis', 'real-async-redis']

# Whether the body of a test failed, for what its fixtures check once it has ended.
TEST_FAILED = pytest.StashKey[bool]()


class OutsideTestBodies(logging.Handler):
    """
    Keeps each record of idemptx, WARNING and above, that comes outside the body of a test: in its setup or its
    teardown, or after it, from what it left running. They are printed at the end of the run, with the test and the
    phase each came in, and fail nothing: a test checks what its body logs itself.
    """

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.where: str | None = 'before the first test'
        self.records: list[tuple[str, logging.LogRecord]] = []

    def emit(self, record: logging.LogRecord) -> None:
        where = self.where
        if where is not None:
            self.records.append((where, record))


OUTSIDE_TEST_BODIES = OutsideTestBodies()


def pytest_configure(config):
    logging.getLogger('idemptx').addHandler(OUTSIDE_TEST_BODIES)
    if not REQUIRE_REAL_REDIS:
        return
    if not REDIS_URL:
        raise pytest.UsageError('IDEMPTX_REQUIRE_REAL_REDIS is set, but IDEMPTX_TEST_REDIS_URL is not')
    try:
        client = redis.Redis.from_url(REDIS_URL, socket_timeout=5)
        try:
            client.ping()
        finally:
            close_client(client)
    except (redis.RedisError, ValueError) as exc:
        raise pytest.UsageError(
            f'IDEMPTX_REQUIRE_REAL_REDIS is set, but no Redis server answers at IDEMPTX_TEST_REDIS_URL: {exc}'
        ) from exc


def pytest_unconfigure(config):
    logging.getLogger('idemptx').removeHandler(OUTSIDE_TEST_BODIES)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item):
    OUTSIDE_TEST_BODIES.where = f'setup of {item.nodeid}'
    return (yield)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    OUTSIDE_TEST_BODIES.where = None
    try:
        return (yield)
    finally:
        OUTSIDE_TEST_BODIES.where = f'teardown of {item.nodeid}'


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    OUTSIDE_TEST_BODIES.where = f'teardown of {item.nodeid}'
    try:
        return (yield)
    finally:
        OUTSIDE_TEST_BODIES.where = f'after {item.nodeid}'


def pytest_terminal_summary(terminalreporter):
    if OUTSIDE_TEST_BODIES.records:
        terminalreporter.section('idemptx warnings outside the body of a test')
        for where, record in OUTSIDE_TEST_BODIES.records:
            terminalreporter.line(f'{where}: {record.levelname} {record.name}: {record.getMessage()}')


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.when == 'call':
        item.stash[TEST_FAILED] = report.failed
    return report


@pytest.fixture(scope='module', autouse=True)
def nothing_left_to_collect():
    """
    Collects what the tests of the modules before left, on an event loop of its own: redis-py reports a client that
    still holds a connection to the event loop that runs where it is collected. That could be the loop of a test that
    checks that its own loop reported nothing, which would then fail for what another test left.
    """

    async def collect():
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: None)
        gc.collect()

    with warnings.catch_warnings():
        warnings.simplefilter('ignore')  # a test may make an error of each warning
        asyncio.run(collect())


@pytest_asyncio.fixture(params=BACKENDS)
async def backend(request):
    if request.param == 'memory':
        yield InMemoryBackend()
        return

    prefix = f'idemptx-test:{uuid.uuid4().hex}:'
    if request.param == 'redis':
        client = fakeredis.FakeRedis(decode_responses=True)
        storage = RedisBackend(client)
    elif request.param == 'async-redis':
        client = fakeredis.aioredis.FakeRedis(decode_responses=True)
        storage = AsyncRedisBackend(client)
    elif request.param == 'real-redis':
        client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
        storage = RedisBackend(client, prefix=prefix)
    else:
        client = aioredis.Redis.from_url(REDIS_URL, decode_responses=True)
        storage = AsyncRedisBackend(client, prefix=prefix)
    try:
        yield storage
    finally:
        if isinstance(storage, AsyncRedisBackend):
            await aclose_client(client)
        else:
            close_client(client)
        if request.param.startswith('real-'):
            cleanup_client = redis.Redis.from_url(REDIS_URL)
            try:
                for key in cleanup_client.scan_iter(match=f'{prefix}*'):
                    cleanup_client.delete(key)
            finally:
                close_client(cleanup_client)


def _free_port() -> int:
    try:
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            return sock.getsockname()[1]
    except OSError as exc:  # e.g. EPERM in a sandbox that forbids binding sockets
        pytest.skip(f'cannot bind a local port for redis-server: {exc}')


@pytest.fixture(scope='module')
def redis_server_url():
    """
    A real Redis, for what the tests do not leave to fakeredis: the scripts of @coalesce, the ACL, the script cache and
    each protocol.

    Uses IDEMPTX_TEST_REDIS_URL if set, else starts a throwaway redis-server; skips when neither is available.
    """
    if REDIS_URL:
        yield REDIS_URL
        return
    with throwaway_redis_server() as url:
        yield url


# How long the probe of a throwaway server waits after an attempt that got no answer, before the next.
_PROBE_INTERVAL = 0.05


def _answers(port: int, within: float) -> bool:
    """Try one PING on a new connection, sharing the time left between the connection, write and all reads."""
    deadline = time.monotonic() + within
    expected = b'+PONG\r\n'
    try:
        with socket.socket() as sock:
            sock.settimeout(max(0.0, deadline - time.monotonic()))
            sock.connect(('127.0.0.1', port))
            sock.settimeout(max(0.0, deadline - time.monotonic()))
            sock.sendall(b'*1\r\n$4\r\nPING\r\n')
            while expected:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                sock.settimeout(left)
                part = sock.recv(len(expected))
                if not part or not expected.startswith(part):
                    return False
                expected = expected[len(part) :]
            return time.monotonic() <= deadline
    except OSError:
        return False


@contextlib.contextmanager
def throwaway_redis_server(server: list[str] | None = None, *, timeout: float = STEP_TIMEOUT) -> Iterator[str]:
    """
    Starts `server`, redis-server by default, with the options of a throwaway server on a free port of 127.0.0.1, under
    tests.redis_parent, which stops it once its stdin reaches its end: when this closes that stdin on exit, or when no
    process holds the other end any more, as once this process has ended. Yields the server's URL once it answers a
    PING, and stops it on exit.

    Skips when there is no redis-server or no port to bind, once the server is seen to have exited, and once `timeout`
    seconds have passed without an answer. Each attempt uses the time left for one connection and PING. The answer
    counts only if the parent has not been seen to exit and the deadline has not passed.
    """
    if server is None:
        binary = shutil.which('redis-server')
        if binary is None:
            pytest.skip('redis-server not installed, and IDEMPTX_TEST_REDIS_URL not set')
        server = [binary]

    port = _free_port()
    process = subprocess.Popen(
        [
            sys.executable,
            '-m',
            'tests.redis_parent',
            *server,
            '--port',
            str(port),
            '--bind',
            '127.0.0.1',
            '--save',
            '',
            '--appendonly',
            'no',
        ],
        cwd=Path(__file__).resolve().parents[1],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    late = f'could not start redis-server: it did not answer within {timeout} seconds'
    deadline = time.monotonic() + timeout
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                pytest.skip(late)
            answered = _answers(port, left)
            if process.poll() is not None:
                pytest.skip('could not start redis-server: it exited')
            if time.monotonic() > deadline:
                pytest.skip(late)
            if answered:
                break
            time.sleep(min(_PROBE_INTERVAL, max(0.0, deadline - time.monotonic())))
        yield f'redis://127.0.0.1:{port}/0'
    finally:
        process.stdin.close()
        process.wait(2 * STEP_TIMEOUT)


@pytest.fixture
def app(backend):
    app = FastAPI()
    install_exception_handlers(app)

    @app.post('/echo')
    @idempotent(storage_backend=backend)
    async def echo(request: Request):
        data = await request.json()
        return JSONResponse(content={'echo': data})

    return app


@pytest.fixture
def sync_client(app, backend):
    if isinstance(backend, AsyncRedisBackend):
        return None
    return TestClient(app)


@pytest_asyncio.fixture
async def async_client(app, backend):
    if not isinstance(backend, AsyncRedisBackend):
        yield None
        return
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url='http://test') as client:
        yield client


@pytest.fixture
def coalescing_state(request, monkeypatch):
    """
    Tracks the registries and flights of @coalesce during a test, and checks at its end that every flight was closed and
    unregistered exactly once, that no registry still holds a flight or a place, that no task that a request stopped
    waiting for is left, and that asyncio handed nothing to an event loop's exception handler (an exception never
    retrieved, a callback that failed, such as one that set a Future twice, or a task destroyed while pending). Holds the
    requests that `named` sends until then (see holding_requests). `test_failed()` says, once the body of the test has
    ended, whether it failed (see stop_requests).
    """
    state = SimpleNamespace(registries=[], flights=[], unregistered=Counter(), loop_errors=[])
    state.test_failed = lambda: request.node.stash.get(TEST_FAILED, False)
    create_registry = coalescing._Registry.__init__
    register = coalescing._Registry.register
    unregister = coalescing._Registry.unregister
    handle_exception = asyncio.BaseEventLoop.call_exception_handler

    def tracked_init(registry):
        create_registry(registry)
        state.registries.append(registry)

    def tracked_register(registry, key, after):
        flight = register(registry, key, after)
        state.flights.append(flight)
        return flight

    def tracked_unregister(registry, flight):
        state.unregistered[flight] += 1
        unregister(registry, flight)

    def recorded(loop, context):
        state.loop_errors.append(context)
        handle_exception(loop, context)

    monkeypatch.setattr(coalescing._Registry, '__init__', tracked_init)
    monkeypatch.setattr(coalescing._Registry, 'register', tracked_register)
    monkeypatch.setattr(coalescing._Registry, 'unregister', tracked_unregister)
    monkeypatch.setattr(asyncio.BaseEventLoop, 'call_exception_handler', recorded)
    with holding_requests(state.test_failed):
        yield state
    # A task left behind belongs to a loop that is closed now, and never ends: taken out before any check, it fails
    # this test only, whatever else does.
    left = set(decorator_module._abandoned_tasks)
    decorator_module._abandoned_tasks.clear()
    gc.collect()
    assert [context.get('message') for context in state.loop_errors] == []
    for registry in state.registries:
        assert (registry.flights, registry.finishing, dict(registry.slots)) == ({}, {}, {})
    assert [flight for flight in state.flights if not flight.closed] == []
    assert [state.unregistered[flight] for flight in state.flights] == [1] * len(state.flights)
    assert left == set()


_KEEP_TIMER = pytest.StashKey[bool]()
_DUMP = pytest.StashKey[tuple[float, int]]()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(item):
    if not item.config.pluginmanager.hasplugin('faulthandler'):
        return (yield)
    delay = float(item.config.getini('faulthandler_timeout'))
    if not delay:
        return (yield)
    handle = os.dup(sys.__stderr__.fileno())
    item.stash[_DUMP] = (time.monotonic() + delay, handle)
    try:
        return (yield)
    finally:
        del item.stash[_DUMP]
        os.close(handle)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_exception_interact(node, report):
    # An ordinary failure calls this hook even without a debugger. Both timers would stop before teardown.
    if getattr(report, 'when', None) not in ('setup', 'call') or node.config.getoption('usepdb', False):
        return (yield)
    node.stash[_KEEP_TIMER] = True
    try:
        return (yield)
    finally:
        del node.stash[_KEEP_TIMER]
        if _DUMP in node.stash:
            deadline, handle = node.stash[_DUMP]
            left = deadline - time.monotonic()
            if left > 0:
                faulthandler.dump_traceback_later(
                    left, file=handle, exit=node.config.getini('faulthandler_exit_on_timeout')
                )


@pytest.hookimpl(tryfirst=True, optionalhook=True)
def pytest_timeout_cancel_timer(item):
    if item.stash.get(_KEEP_TIMER, False):
        return True
    return None
