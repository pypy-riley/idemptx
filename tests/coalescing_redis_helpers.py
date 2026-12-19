"""
Helpers for the tests of @coalesce with Redis: the adapter on every kind of client (a real server, sync and async,
replies as bytes and as str, every protocol; fakeredis, made to run no scripts, for what a server that runs none comes
to), what Redis holds for a digest, and two "processes" on one event loop: two apps made by one factory, each with a
backend object of its own, on one Redis.
"""

import asyncio
import contextlib
import threading
import urllib.parse
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any, cast

import fakeredis
import httpx
import pytest
import redis
import redis.asyncio as aioredis
from idemptx.backend._coalescing import (
    _RUN,
    _AsyncRedisCoalescing,
    _CoalesceMalformed,
    _CoalesceUnavailable,
    _next_step,
    _OpBudget,
    _Reply,
    _SyncRedisCoalescing,
)
from idemptx.backend.redis import AsyncRedisBackend, RedisBackend

from tests.coalescing_helpers import NAMED_CANCEL_SOURCES, Handler, build, hooks_of, named
from tests.helpers import STEP_TIMEOUT, ended, resolve, wait_for, wait_for_abandoned_tasks, wait_until
from tests.locking_helpers import REAL_REDIS_PROTOCOLS, backend_of_kind
from tests.redis_compat import aclose_client, close_client, run_no_scripts

# A payload limit larger than anything the tests write.
LIMIT = 1 << 20

# The commands that @coalesce runs, directly or in its scripts (see docs/redis-compatibility.md).
COALESCE_ACL_RULES = (
    '+evalsha',
    '+script|load',
    '+type',
    '+strlen',
    '+get',
    '+pttl',
    '+time',
    '+exists',
    '+set',
    '+pexpire',
    '+del',
)


def with_select(url: str, rules: tuple[str, ...]) -> tuple[str, ...]:
    # redis-py selects a database other than 0 when it connects, as docs/redis-compatibility.md says.
    return (*rules, '+select') if urllib.parse.urlsplit(url).path.strip('/') not in ('', '0') else rules


def digest() -> str:
    """A request digest of its own, 64 hex digits, for one test."""
    return uuid.uuid4().hex + uuid.uuid4().hex


def token() -> str:
    return uuid.uuid4().hex


def succ(gen: str | None) -> str:
    """The generation after `gen`."""
    return str(int(str(gen)) + 1)


def text(value: Any) -> Any:
    """A reply as text, whether the client decodes replies or not."""
    return value.decode('latin-1') if isinstance(value, bytes) else value


def operation_in_thread(adapter: Any, name: str, *args: Any, budget: _OpBudget) -> _Reply:
    """
    Runs operation `name` of a sync adapter, one step after the other with one budget, as _RedisOps.run does but
    without a request that may be cancelled, and returns what it came to. Raises what the adapter raises.
    """
    step: str | None = _RUN
    while True:
        reply: _Reply = getattr(adapter, name)(*args, step=step, budget=budget)
        step = _next_step(cast(str, step), reply)
        if step is None:
            return reply


async def operation(adapter: Any, name: str, *args: Any, budget: _OpBudget) -> _Reply:
    """operation_in_thread, for either adapter, on the event loop."""
    step: str | None = _RUN
    while True:
        reply: _Reply = await resolve(getattr(adapter, name)(*args, step=step, budget=budget))
        step = _next_step(cast(str, step), reply)
        if step is None:
            return reply


def adapter_params(*, every_protocol: bool = True) -> list[Any]:
    """
    (kind, client options) for each adapter on a real server (see tests.conftest.redis_server_url), sync and async,
    with replies as bytes and as str, over every protocol (the first only, unless `every_protocol`).
    """
    params = []
    for kind in ('real-redis', 'real-redis-async'):
        for protocol, options in list(REAL_REDIS_PROTOCOLS.items())[: None if every_protocol else 1]:
            for decode_responses in (False, True):
                test_id = '-'.join(filter(None, [kind, protocol, 'str' if decode_responses else '']))
                params.append(pytest.param((kind, {**options, 'decode_responses': decode_responses}), id=test_id))
    return params


class Side:
    """One adapter, on its own client, and what the tests need around it."""

    def __init__(self, backend: RedisBackend | AsyncRedisBackend) -> None:
        self.backend = backend
        self.client = backend.redis
        self.is_async = isinstance(backend, AsyncRedisBackend)
        kind = _AsyncRedisCoalescing if self.is_async else _SyncRedisCoalescing
        self.adapter: Any = kind(backend.redis, backend.prefix)

    async def op(self, name: str, *args: Any, budget: _OpBudget | None = None) -> _Reply:
        """Runs an operation of the adapter, and returns its reply, or that of what it raised (see _RedisCall._run)."""
        budget = _OpBudget(STEP_TIMEOUT, None) if budget is None else budget
        try:
            return await operation(self.adapter, name, *args, budget=budget)
        except _CoalesceUnavailable as exc:
            return _Reply(exc.kind)
        except _CoalesceMalformed:
            return _Reply('malformed')

    async def redis(self, command: str, *args: Any, **kwargs: Any) -> Any:
        return await resolve(getattr(self.client, command)(*args, **kwargs))

    def key(self, d: str, which: str) -> str:
        active, joined, gen = self.adapter._keys(d)
        if which.startswith('result:'):
            return self.adapter._result(d, which.removeprefix('result:'))
        return {'active': active, 'joined': joined, 'gen': gen}[which]

    async def state(self, d: str) -> dict[str, tuple[Any, int]]:
        """Each key of digest `d` that exists: its value as text (its type, if not a string) and its time to live."""
        found = {}
        base = self.adapter._keys(d)[0].removesuffix('active')
        for name in await self.redis('keys', base + '*'):
            name = text(name)
            kind = text(await self.redis('type', name))
            value = text(await self.redis('get', name)) if kind == 'string' else kind
            found[name.removeprefix(base)] = (value, await self.redis('pttl', name))
        return found

    async def ping_after(self) -> None:
        """The next commands of the same client get their own replies: nothing is left unread on its connection."""
        canary = f'{self.backend.prefix}canary:{uuid.uuid4().hex}'
        assert await self.redis('ping') is True
        await self.redis('set', canary, 'ok', px=60_000)
        assert text(await self.redis('get', canary)) == 'ok'
        await self.redis('delete', canary)


@contextlib.asynccontextmanager
async def side_of(
    request: Any, kind: str, *, url: str | None = None, prefix: str | None = None, **client_options: Any
) -> AsyncIterator[Side]:
    """
    A Side on a fresh backend of `kind` (see tests.locking_helpers.backend_of_kind): fakeredis on its own server, which
    runs no scripts.
    """
    if kind.startswith('fakeredis'):
        server = fakeredis.FakeServer()
        if kind == 'fakeredis':
            client: Any = fakeredis.FakeRedis(server=server, **client_options)
            run_no_scripts(client)
            yield Side(RedisBackend(client, prefix=prefix or 'idempotency:'))
            close_client(client)
        else:
            client = fakeredis.aioredis.FakeRedis(server=server, **client_options)
            run_no_scripts(client)
            yield Side(AsyncRedisBackend(client, prefix=prefix or 'idempotency:'))
            await aclose_client(client)
        return
    async with backend_of_kind(request, kind, url=url, prefix=prefix, **client_options) as backend:
        yield Side(backend)


# A real server, which runs the scripts: the one of IDEMPTX_TEST_REDIS_URL, or one that the tests start (see
# tests.conftest.redis_server_url); the tests that need it are skipped without either. The kinds of fakeredis are for
# what a server that runs no scripts comes to: see run_no_scripts.
REDIS_KINDS = ['real-redis', 'real-redis-async']
FAKE_KINDS = ['fakeredis', 'fakeredis-async']


class Shared:
    """
    The Redis that the "processes" of a test share: a fakeredis server of its own, which runs no scripts, or a real one,
    at `url`, and a key prefix of the test's own, whose keys are deleted at the end.
    """

    def __init__(self, kind: str, url: str | None = None) -> None:
        self.kind = kind
        self.is_async = '-async' in kind
        self.server = fakeredis.FakeServer() if kind.startswith('fakeredis') else None
        self.url = url or ''
        self.prefix = f'idemptx-test:{uuid.uuid4().hex}:'
        self.clients: list[Any] = []
        self.admin = self.client(sync=True)

    @classmethod
    def of(cls, request: Any, kind: str) -> 'Shared':
        """A Shared of `kind`: a real one on the server of the tests, which is skipped without one."""
        if kind.startswith('fakeredis'):
            return cls(kind)
        return cls(kind, str(request.getfixturevalue('redis_server_url')))

    def client(self, *, sync: bool | None = None, url: str | None = None, **options: Any) -> Any:
        """A new client of this Redis: of the test's kind, unless `sync` says which."""
        is_async = self.is_async if sync is None else not sync
        options.setdefault('socket_timeout', STEP_TIMEOUT)
        if self.server is not None:
            client = (fakeredis.aioredis.FakeRedis if is_async else fakeredis.FakeRedis)(server=self.server, **options)
            run_no_scripts(client)
        else:
            client = (aioredis.Redis if is_async else redis.Redis).from_url(url or self.url, **options)
        self.clients.append(client)
        return client

    def backend(self, *, prefix: str | None = None, url: str | None = None, **options: Any) -> Any:
        """A new backend object, on a client of its own."""
        client = self.client(url=url, **options)
        return (AsyncRedisBackend if self.is_async else RedisBackend)(client, prefix=prefix or self.prefix)

    def keys(self, prefix: str | None = None) -> dict[str, tuple[Any, int]]:
        """
        Every coalescing key under `prefix`, by what follows its digest ('active', 'joined', 'gen', 'result:G'), of
        whichever digests there are: its value as text (its type, if not a string), and its time to live.
        """
        found = {}
        for name in self.admin.keys(f'{prefix or self.prefix}coalesce:*'):
            name = text(name)
            kind = text(self.admin.type(name))
            value = text(self.admin.get(name)) if kind == 'string' else kind
            found[name.partition('}:')[2]] = (value, self.admin.pttl(name))
        return found

    async def close(self) -> None:
        for client in self.clients:
            if isinstance(client, aioredis.Redis):
                await aclose_client(client)
            else:
                close_client(client)
        if self.server is None:
            cleanup = redis.Redis.from_url(self.url)
            try:
                for key in cleanup.scan_iter(match=f'{self.prefix}*'):
                    cleanup.delete(key)
            finally:
                close_client(cleanup)


async def forever(flight: Any, seconds: float) -> None:
    """A wait that only stopping the task ends: heartbeats that the test does not run send nothing."""
    await asyncio.Event().wait()


class Polls:
    """
    The waits of a process between polls (`hooks.poll_wait`): each goes on at once (`auto`), or, held, when the test
    lets it go (`release`). `waits` counts them.
    """

    def __init__(self, *, auto: bool = True) -> None:
        self.auto = auto
        self.waits = 0
        self.seconds: list[float] = []
        self.held: list[asyncio.Event] = []
        self.arrived = asyncio.Event()

    async def wait(self, flight: Any, seconds: float) -> None:
        self.waits += 1
        self.seconds.append(seconds)
        if self.auto:
            await asyncio.sleep(0)
            return
        event = asyncio.Event()
        self.held.append(event)
        self.arrived.set()
        await event.wait()

    async def holding(self, count: int = 1) -> None:
        """Waits until `count` polls are held."""
        await wait_until(lambda: len(self.held) >= count)

    def release(self) -> None:
        """Lets every held poll go."""
        held, self.held = self.held, []
        for event in held:
            event.set()


class OpGate:
    """Holds one Redis operation of a process before it reaches the backend: `entered` is set once it is held."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.opened = asyncio.Event()

    def open(self) -> None:
        self.opened.set()


class ReplyGate:
    """
    Holds the reply of one Redis operation of a process, which Redis answered already, until the test opens its gate:
    `entered` is set once the operation has its reply. The operation sends nothing more meanwhile. With a sync adapter,
    `thread` is the thread of the call, which hands the reply over to the event loop once the gate opens, and ends.
    """

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.opened = asyncio.Event()
        self.opened_for_thread = threading.Event()
        self.thread: threading.Thread | None = None

    def open(self) -> None:
        self.opened.set()
        self.opened_for_thread.set()


def open_together(*gates: ReplyGate) -> None:
    """
    Opens `gates`, whose operations have their replies (see ReplyGate.entered), so that the event loop gets the replies
    together, in the order of `gates`: in one step, before anything that one of them wakes runs. The thread of each call
    of a sync adapter hands its reply over by itself, whenever the OS runs it: this keeps the event loop waiting until
    each of them, let go in turn, has handed its reply over and ended.
    """
    for gate in gates:
        gate.open()
        if gate.thread is not None:
            gate.thread.join(STEP_TIMEOUT)
            assert not gate.thread.is_alive(), 'a call of a sync adapter did not hand its reply over'


class Process:
    """
    One "process" of a two-level test: an app with `endpoint` under @coalesce with a Redis backend object of its own,
    which processes made with the same Redis, prefix, namespace and route share generations through, and a client of
    the app. Its polls go on at once, and its heartbeat sends nothing, unless the test changes `polls` or the hooks.
    `replies` records each Redis operation and its reply kind, in order.
    """

    def __init__(
        self,
        shared: Shared,
        endpoint: Callable[..., Any],
        *,
        backend: Any = None,
        namespace: str = 'tests',
        path: str = '/r',
        **options: Any,
    ) -> None:
        self.shared = shared
        self.backend = shared.backend() if backend is None else backend
        self.app, self.wrapper = build(
            endpoint, path=path, storage_backend=self.backend, namespace=namespace, **options
        )
        self.path = path
        self.hooks = hooks_of(self.wrapper)
        self.coalescer = coalescer_of(self.wrapper)
        self.ops: Any = self.coalescer.ops
        self.polls = Polls()
        self.hooks.poll_wait = self.polls.wait
        self.hooks.beat_wait = forever
        self.replies: list[tuple[str, str]] = []
        self.actions: dict[tuple[str, str], list[Callable[[], None]]] = {}
        self.hooks.after_redis = self._after_redis
        self.gates: dict[str, list[OpGate]] = {}
        self.reply_gates: dict[str, list[ReplyGate]] = {}
        self.hooks.before_redis = self._before_redis
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver')

    def hold(self, op: str) -> OpGate:
        """Holds the next operation `op` of this process (after those held already) until the test opens its gate."""
        gate = OpGate()
        self.gates.setdefault(op, []).append(gate)
        return gate

    def hold_reply(self, op: str) -> ReplyGate:
        """
        Holds the reply of the next operation `op` of this process, once Redis answered it, until the test opens its
        gate: what a reply that is on its way back looks like to the request.
        """
        gate = ReplyGate()
        if op not in self.reply_gates:
            self.reply_gates[op] = []
            self._hold_replies_of(op)
        self.reply_gates[op].append(gate)
        return gate

    def _hold_replies_of(self, op: str) -> None:
        adapter, gates, loop = self.ops.adapter, self.reply_gates[op], asyncio.get_running_loop()
        original = getattr(adapter, op)
        if self.ops.sync:

            def sync_operation(*args: Any, **kwargs: Any) -> Any:
                try:
                    return original(*args, **kwargs)
                finally:
                    if gates:
                        gate = gates.pop(0)
                        gate.thread = threading.current_thread()
                        loop.call_soon_threadsafe(gate.entered.set)
                        gate.opened_for_thread.wait(STEP_TIMEOUT)

            setattr(adapter, op, sync_operation)
        else:

            async def async_operation(*args: Any, **kwargs: Any) -> Any:
                try:
                    return await original(*args, **kwargs)
                finally:
                    if gates:
                        gate = gates.pop(0)
                        gate.entered.set()
                        await gate.opened.wait()

            setattr(adapter, op, async_operation)

    def on_reply(self, op: str, kind: str, action: Callable[[], None]) -> None:
        """Calls `action()` once, the next time operation `op` replies `kind`, right before the reply is applied."""
        self.actions.setdefault((op, kind), []).append(action)

    def _after_redis(self, op: str, reply: Any) -> None:
        self.replies.append((op, reply.kind))
        actions = self.actions.get((op, reply.kind))
        if actions:
            actions.pop(0)()

    async def _before_redis(self, op: str) -> None:
        gates = self.gates.get(op)
        if gates:
            gate = gates.pop(0)
            gate.entered.set()
            await gate.opened.wait()

    def install(self, source: Any) -> None:
        """Sends the requests of this process through the app as a cancel source installs it (see NAMED_CANCEL_SOURCES)."""
        app = source.install(self.app)
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver')

    def send(self, path: str | None = None, **kwargs: Any) -> Callable[[], Any]:
        """What `named` sends: a GET of this process's route."""
        return lambda: self.http.get(path or self.path, **kwargs)

    def sent(self, op: str) -> list[str]:
        """The reply kinds of each operation `op` this process ran."""
        return [kind for name, kind in self.replies if name == op]


def coalescer_of(wrapper: Any) -> Any:
    """The _Coalescer behind a decorated endpoint."""
    return wrapper.__idemptx_coalesce__.call_raw.__self__


TWO_SOURCES = {name: NAMED_CANCEL_SOURCES[name] for name in ('task-cancel', 'cancel-scope')}


def processes(shared: Shared, handler: Handler, count: int = 2, **options: Any) -> list[Process]:
    return [Process(shared, handler.endpoint(), **options) for _ in range(count)]


def bodies(*responses: Any) -> list[Any]:
    return [response.json() for response in responses]


async def ended_in_redis(*tasks: 'asyncio.Task[Any]') -> None:
    """Waits until `tasks` have ended, then until what their flights send to Redis in the background has too."""
    await ended(*tasks)
    await wait_for_abandoned_tasks()


async def leading(handler: Handler, process: Process, name: str, *, check_owner: bool = True) -> 'asyncio.Task[Any]':
    """
    Sends `name` to `process`, where it runs the endpoint, held. Checks that it claimed a new generation as its owner,
    unless `check_owner` is false: for a request whose claim may not make it the owner, as when Redis fails.
    """
    gate = handler.hold(name)
    task = named(name, process.send())
    await wait_for(gate.entered)
    if check_owner:
        assert process.sent('claim')[-1] == 'owner'
    return task


async def following(process: Process, name: str) -> 'asyncio.Task[Any]':
    """Sends `name` to `process`, whose polls the test holds, where it follows the generation of another process."""
    process.polls.auto = False
    held = len(process.polls.held)
    task = named(name, process.send())
    await process.polls.holding(held + 1)
    assert process.sent('claim')[-1] == 'follower'
    return task


async def poll_once(process: Process) -> str:
    """Lets the held polls of `process` go, and returns the reply of the next one, once it has one."""
    count = len(process.sent('poll'))
    process.polls.release()
    await wait_until(lambda: len(process.sent('poll')) > count)
    return process.sent('poll')[count]


async def cancelled(source: Any, name: str, task: 'asyncio.Task[Any]') -> None:
    """Cancels request `name` and waits until it has ended cancelled."""
    source.cancel(name, task)
    await source.issued(name)
    await ended(task)
    await source.ended_cancelled(task)
