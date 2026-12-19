"""
Helpers for the tests of what a request does with its lock as its event loop shuts down: an app served by asyncio.run
in a thread of its own, whose shutdown cancels every task that is left, the requests' own tasks included; what happens
there, in order; and a clock for the heartbeat of its locks, which the test moves.

The test itself runs in no event loop: it waits for what happens on the other thread, and lets it go on, with events. A
wait has a limit of time, STEP_TIMEOUT, only so that a test that is broken fails. Run cases that could prevent the loop
from closing or the process from exiting in a child process with a deadline enforced by its parent (see Child).
"""

import asyncio
import concurrent.futures
import contextlib
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NoReturn, cast

import anyio
import fakeredis
import pytest
import redis
import redis.asyncio as aioredis
from fastapi import Request
from idemptx import decorator as decorator_module
from idemptx.backend import AsyncRedisBackend, InMemoryBackend, RedisBackend
from idemptx.backend.base import AsyncStorageBackend, StorageBackend

from tests.helpers import STEP_TIMEOUT, client_for
from tests.locking_helpers import BACKEND_METHODS, build_sync_app, send, status
from tests.redis_compat import aclose_client, close_client

KINDS = ['memory', 'fakeredis', 'fakeredis-async', 'real-redis', 'real-redis-async']
# Seconds by the clock of the test (see Clock). Redis, which has a clock of its own, never expires a lock during a test.
LOCK_TTL = 60.0
BEAT = LOCK_TTL / 3
# How long a process may take in all, from its start to its exit, on a machine that may be busy.
CHILD_TIMEOUT = 30.0


def in_a_thread(work: Callable[[], Any]) -> Any:
    """
    What `work` returns, or raises, in a daemon thread of its own, such as an asyncio.run, which could wait for ever for
    a task that goes on: the test then fails, and does not hang.
    """
    ended: concurrent.futures.Future[Any] = concurrent.futures.Future()

    def run() -> None:
        try:
            ended.set_result(work())
        except BaseException as exc:
            ended.set_exception(exc)

    threading.Thread(target=run, daemon=True).start()
    return ended.result(2 * STEP_TIMEOUT)


class Journal:
    """What happens, in order, whichever thread it happens on."""

    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []
        self._changed = threading.Condition()

    def add(self, *event: Any) -> None:
        with self._changed:
            self.events.append(event)
            self._changed.notify_all()

    def all(self, *start: Any) -> list[tuple[Any, ...]]:
        """The events that start with `start`, in order."""
        with self._changed:
            return [event for event in self.events if event[: len(start)] == start]

    def wait(self, *start: Any, count: int = 1, such_that: Callable[..., bool] | None = None) -> tuple[Any, ...]:
        """
        Waits until `count` events that start with `start`, and whose other items `such_that` accepts, have happened,
        and returns the last of those.
        """

        def matching() -> list[tuple[Any, ...]]:
            found = [event for event in self.events if event[: len(start)] == start]
            return [event for event in found if such_that is None or such_that(*event[len(start) :])]

        with self._changed:
            assert self._changed.wait_for(
                lambda: len(matching()) >= count, STEP_TIMEOUT
            ), f'{start} did not happen {count} times: {self.events}'
            return matching()[count - 1]

    def position(self, *event: Any) -> int:
        with self._changed:
            return self.events.index(event)


class Gate:
    """
    Holds whoever comes to it, a thread or a task, until it is opened, and notes that in the journal as `name`. With
    `error`, it raises that once it is open, and it is open from the start.
    """

    def __init__(
        self,
        journal: Journal,
        name: str,
        *,
        ignores_cancellation: bool = False,
        error: BaseException | None = None,
    ) -> None:
        self.journal = journal
        self.name = name
        self.ignores_cancellation = ignores_cancellation
        self.error = error
        self._lock = threading.Lock()
        self._opened = threading.Event()
        self._waiting: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
        if error is not None:
            self._opened.set()

    def open(self) -> None:
        with self._lock:
            self._opened.set()
            waiting, self._waiting = self._waiting, []
        for loop, event in waiting:
            with contextlib.suppress(RuntimeError):  # its event loop has closed
                loop.call_soon_threadsafe(event.set)

    def hold(self) -> None:
        self.journal.add('held', self.name)
        assert self._opened.wait(4 * STEP_TIMEOUT), f'the test never opened the gate {self.name}'
        if self.error is not None:
            raise self.error

    async def hold_task(self) -> None:
        event = asyncio.Event()
        with self._lock:
            if self._opened.is_set():
                event.set()
            else:
                self._waiting.append((asyncio.get_running_loop(), event))
        self.journal.add('held', self.name)
        while True:
            try:
                await event.wait()
                break
            except asyncio.CancelledError:
                self.journal.add('cancelled', self.name)
                if not self.ignores_cancellation:
                    raise
        if self.error is not None:
            raise self.error


class Clock:
    """The time that leases measure (see Scene), which stands still until the test moves it."""

    def __init__(self) -> None:
        self.now = 1000.0
        self._lock = threading.Lock()
        self._waiting: list[tuple[float, asyncio.AbstractEventLoop, asyncio.Event]] = []

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        with self._lock:
            self.now += seconds
            due = [waiting for waiting in self._waiting if waiting[0] <= self.now]
            self._waiting = [waiting for waiting in self._waiting if waiting[0] > self.now]
        for _, loop, event in due:
            with contextlib.suppress(RuntimeError):  # its event loop has closed
                loop.call_soon_threadsafe(event.set)

    async def reaches(self, when: float) -> None:
        event = asyncio.Event()
        with self._lock:
            if when <= self.now:
                return
            self._waiting.append((when, asyncio.get_running_loop(), event))
        await event.wait()


class Storage:
    """What the "processes" of a test share; each has a backend object of its own on it (`backend`)."""

    def __init__(self, kind: str, url: str | None) -> None:
        self.kind = kind
        self.url = url
        self.prefix = f'idemptx-test:{uuid.uuid4().hex}:'
        self.memory = InMemoryBackend()
        self.server = fakeredis.FakeServer()
        self.clients: list[Any] = []
        self.admin = None if kind == 'memory' else self._client(is_async=False)

    def _client(self, *, is_async: bool) -> Any:
        if self.kind.startswith('fakeredis'):
            client = (fakeredis.aioredis.FakeRedis if is_async else fakeredis.FakeRedis)(server=self.server)
        else:
            client = (aioredis.Redis if is_async else redis.Redis).from_url(self.url, socket_timeout=STEP_TIMEOUT)
        if not is_async:  # an async one is closed on its event loop (see Process)
            self.clients.append(client)
        return client

    def backend(self) -> Any:
        if self.kind == 'memory':
            return self.memory
        is_async = self.kind.endswith('-async')
        return (AsyncRedisBackend if is_async else RedisBackend)(self._client(is_async=is_async), prefix=self.prefix)

    def _lock_names(self) -> list[Any]:
        return list(self.admin.scan_iter(f'{self.prefix}lock:*'))

    def lock(self) -> tuple[str, float] | None:
        """The token that holds the one lock of the test, and how many seconds it has left, or None."""
        if self.kind == 'memory':
            found = [(token, expiry - self.memory._now()) for expiry, token in self.memory._locks.values()]
        else:
            found = [(self.admin.get(name).decode(), self.admin.pttl(name) / 1000) for name in self._lock_names()]
        assert len(found) <= 1
        return found[0] if found else None

    def claims(self) -> int:
        """How many runs of @coalesce are claimed."""
        return len(list(self.admin.scan_iter(f'{self.prefix}coalesce:*:active')))

    def lose_lock(self) -> None:
        """The lock is gone, as when it expired."""
        if self.kind == 'memory':
            self.memory._locks.clear()
        else:
            self.admin.delete(*self._lock_names())

    def close(self) -> None:
        if self.kind.startswith('real-'):
            for name in self.admin.scan_iter(f'{self.prefix}*'):
                self.admin.delete(name)
        for client in self.clients:
            close_client(client)


def observed(inner: Any, journal: Journal, gates: dict[tuple[str, int, str], Gate]) -> Any:
    """
    `inner`, a backend, noting each call of a method in the journal as it comes ('refresh_lock', 'called'), and what it
    returned or raised ('refresh_lock', 'returned', True). The gate at (name, n, 'before'), if there is one, holds the
    nth call of a method before it goes to `inner`, and that at (name, n, 'after') once `inner` has done it.
    """
    is_async = isinstance(inner, AsyncStorageBackend)
    counts: Counter[str] = Counter()

    def method(name: str) -> Any:
        async def call(self: Any, *args: Any, **kwargs: Any) -> Any:
            counts[name] += 1
            number = counts[name]
            journal.add(name, 'called')
            if (gate := gates.get((name, number, 'before'))) is not None:
                await gate.hold_task()
            value = await getattr(inner, name)(*args, **kwargs)
            journal.add(name, 'returned', value)
            if (gate := gates.get((name, number, 'after'))) is not None:
                await gate.hold_task()
            return value

        def call_in_thread(self: Any, *args: Any, **kwargs: Any) -> Any:
            counts[name] += 1
            number = counts[name]
            journal.add(name, 'called')
            if (gate := gates.get((name, number, 'before'))) is not None:
                gate.hold()
            value = getattr(inner, name)(*args, **kwargs)
            journal.add(name, 'returned', value)
            if (gate := gates.get((name, number, 'after'))) is not None:
                gate.hold()
            return value

        return call if is_async else call_in_thread

    base = AsyncStorageBackend if is_async else StorageBackend
    return type('Observed', (base,), {name: method(name) for name in BACKEND_METHODS})()


class Endpoint:
    """
    An endpoint whose first run waits until the test lets it go (`gate`), then does `outcome(run)`: by default, it
    returns the number of the run. `runs` counts them.
    """

    def __init__(self, journal: Journal, outcome: Callable[[int], Any] | None = None) -> None:
        self.journal = journal
        self.gate = Gate(journal, 'endpoint')
        self.outcome = outcome or (lambda run: {'run': run})
        self.runs = 0

    def plain(self) -> Callable[..., Any]:
        def pay(request: Request) -> Any:
            self.runs += 1
            run = self.runs
            if run == 1:
                self.gate.hold()
            self.journal.add('endpoint returns')
            return self.outcome(run)

        return pay

    def cleaning_up(self) -> Callable[..., Any]:
        """
        An `async def` endpoint whose first run waits to be cancelled, then cleans up until the test lets it go, in a
        shielded anyio scope, as cleanup code does: an anyio scope that cancelled it would otherwise cancel it again at
        every turn of its event loop, and keep that loop busy, until it ends. `Task.cancel()`, that of `asyncio.run`
        included, reaches it there all the same, and it ignores that.
        """
        self.gate.ignores_cancellation = True

        async def pay(request: Request) -> Any:
            self.runs += 1
            if self.runs > 1:
                return self.outcome(self.runs)
            self.journal.add('endpoint waits')
            try:
                await asyncio.Event().wait()
            finally:
                with anyio.CancelScope(shield=True):
                    await self.gate.hold_task()
                self.journal.add('endpoint returns')

        return pay


class Sent:
    """A request sent to a Process, and how it ended: its response, or the exception that came out of the app."""

    def __init__(self) -> None:
        self.task: asyncio.Task[None]
        self.ended = threading.Event()
        self.answer: tuple[int, str | None, Any] | None = None
        self.error: BaseException | None = None


async def answer_of(app: Any, key: str = 'k') -> tuple[int, str | None, Any]:
    async with client_for(app) as client:
        response = await send(client, key)
    return response.status_code, status(response), response.json() if response.content else None


class Process:
    """
    One "process": an app with `endpoint` under @idempotent, on a backend object and an event loop of its own, which
    asyncio.run runs in a thread. `shut_down` lets its main coroutine end: asyncio.run then cancels every task.

    The thread is a daemon, as are those that it starts: one that a broken test leaves does not keep pytest from
    exiting.
    """

    def __init__(
        self, scene: 'Scene', storage: Storage, endpoint: Callable[..., Any], journal: Journal, **options: Any
    ) -> None:
        self.journal = journal
        self.clock = scene.clock
        self.gates: dict[tuple[str, int, str], Gate] = {}
        self.inner = storage.backend()
        self.backend = observed(scene.around(self.inner), self.journal, self.gates)
        self.app: Any = build_sync_app(self.backend, endpoint, lock_ttl=LOCK_TTL, **options)
        self.beaten = -1.0
        self.error: BaseException | None = None
        self.loop_errors: list[dict[str, Any]] = []
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def hold(self, method: str, number: int, when: str = 'before', *, ignores_cancellation: bool = False) -> Gate:
        """Holds the call `number` of a method of the backend (see observed)."""
        gate = Gate(self.journal, f'{method} {number}', ignores_cancellation=ignores_cancellation)
        self.gates[method, number, when] = gate
        return gate

    def fail(self, method: str, number: int, error: BaseException) -> None:
        """Has the call `number` of a method of the backend raise `error`, without doing anything."""
        self.gates[method, number, 'before'] = Gate(self.journal, f'{method} {number}', error=error)

    def linger(self) -> Gate:
        """Keeps the event loop running, once every task was cancelled, until the gate that this returns is opened."""
        gate = self.gates['loop', 0, ''] = Gate(self.journal, 'loop', ignores_cancellation=True)

        def start() -> None:
            self.lingering = asyncio.create_task(gate.hold_task())

        self.call(start)
        self.journal.wait('held', 'loop')
        return gate

    def start(self) -> None:
        self._thread.start()
        assert self._ready.wait(STEP_TIMEOUT)

    def _run(self) -> None:
        try:
            asyncio.run(self._main())
        except BaseException as exc:
            self.error = exc
        self.journal.add('loop closed')

    async def _main(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.loop.set_exception_handler(lambda loop, context: self.loop_errors.append(context))
        self._stop = asyncio.Event()
        self._generator = self._last()  # asyncio.run closes it once every task that it cancelled has ended
        await self._generator.__anext__()
        self.own = {asyncio.current_task(), asyncio.create_task(self._witness())}
        self._ready.set()
        await self._stop.wait()

    async def _last(self) -> Any:
        try:
            yield
        finally:
            self.journal.add('every task has ended')
            if isinstance(self.inner, AsyncRedisBackend):
                await aclose_client(self.inner.redis)

    async def _witness(self) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            self.journal.add('every task is cancelled')

    def call(self, func: Callable[[], Any]) -> Any:
        """
        Calls `func` on the event loop, in a step of its own, and returns what it returns. Whatever an earlier call made
        ready to run, such as a task that it cancelled, has run by then: an event loop takes turns in order.
        """
        done, box = threading.Event(), []

        def run() -> None:
            try:
                box.append((func(), None))
            except BaseException as exc:
                box.append((None, exc))
            done.set()

        self.loop.call_soon_threadsafe(run)
        assert done.wait(2 * STEP_TIMEOUT), 'the event loop does not run'
        result, error = box[0]
        if error is not None:
            raise error
        return result

    def send(self, key: str = 'k') -> Sent:
        sent = Sent()

        async def request() -> None:
            try:
                sent.answer = await answer_of(self.app, key)
            except Exception as exc:  # for the test to look at: asyncio.run would report it
                sent.error = exc
            except BaseException as exc:
                sent.error = exc
                raise

        def start() -> None:
            sent.task = asyncio.create_task(request(), name='request')
            sent.task.add_done_callback(lambda task: sent.ended.set())

        self.call(start)
        return sent

    def cancel_everything(self) -> None:
        """Called on the event loop: cancels every task of the application, once, as asyncio.run does."""
        for task in asyncio.all_tasks() - self.own:
            task.cancel()

    def cancel_heartbeat(self) -> None:
        [heartbeat] = self.tasks('idemptx-heartbeat:')
        self.call(heartbeat.cancel)

    def shut_down(self) -> None:
        """Ends the main coroutine, and returns once asyncio.run has cancelled every task that is left."""
        self.loop.call_soon_threadsafe(self._stop.set)
        self.journal.wait('every task is cancelled')

    def tasks(self, name: str) -> list[asyncio.Task[Any]]:
        """The tasks on the event loop whose name starts with `name`."""
        return self.call(lambda: [task for task in asyncio.all_tasks() if task.get_name().startswith(name)])

    def beat(self) -> None:
        """
        Moves the clock to the next beat of the heartbeat, once it waits for it, and waits until its lease has heard
        what became of the refresh (see Scene): the backend's own note of that, 'returned', may come before.
        """
        heard = len(self.journal.all('refresh heard'))
        last = self.beaten
        self.beaten = self.journal.wait('beat due at', such_that=lambda due: due > last)[1]
        self.clock.advance(max(0.0, self.beaten - self.clock()))
        self.journal.wait('refresh heard', count=heard + 1)

    def closes(self) -> None:
        self._thread.join(2 * STEP_TIMEOUT)
        assert not self._thread.is_alive(), f'asyncio.run does not return: {self.journal.events}'

    def ends(self) -> None:
        """Waits until asyncio.run has returned, and checks that it left nothing behind."""
        self.closes()
        reported = f'asyncio.run raised {self.error!r}, and its event loop reported {self.loop_errors}'
        assert self.error is None and self.loop_errors == [], reported
        assert decorator_module._abandoned_tasks == asyncio.all_tasks(self.loop) == set()


class Scene:
    """
    Everything of one test: it makes what the test uses, and, at the end, lets go whatever the test still holds, ends
    every process and deletes the keys. `around(backend)` is put between the processes and their backends, if set.
    """

    def __init__(self, monkeypatch: Any, request: Any) -> None:
        self.request = request
        self.threads = set(threading.enumerate())
        self.journal = Journal()
        self.clock = Clock()
        self.around: Callable[[Any], Any] = lambda backend: backend
        self.storages: list[Storage] = []
        self.processes: list[Process] = []
        self.endpoints: list[Endpoint] = []
        self.idle_loops: list[asyncio.AbstractEventLoop] = []
        scene = self

        class Lease(decorator_module._Lease):
            """
            A lease that measures time with the clock of the test, in a Process, and notes when the next refresh is due
            and what it heard of each, once it has taken it in; elsewhere, one as usual.
            """

            def __init__(self, *args: Any, **kwargs: Any) -> None:
                loop = asyncio.get_running_loop()
                self.process = next((process for process in scene.processes if process.loop is loop), None)
                super().__init__(*args, **({} if self.process is None else {'clock': scene.clock}), **kwargs)

            async def beat_due(self) -> None:
                if self.process is None:
                    return await super().beat_due()
                self.process.journal.add('beat due at', self._next_beat)
                await scene.clock.reaches(self._next_beat)

            async def refresh(self) -> bool:
                renewed = await super().refresh()
                if self.process is not None:
                    self.process.journal.add('refresh heard', renewed)
                return renewed

        monkeypatch.setattr(decorator_module, '_Lease', Lease)

    def storage(self, kind: str) -> Storage:
        url = str(self.request.getfixturevalue('redis_server_url')) if kind.startswith('real-') else None
        self.storages.append(Storage(kind, url))
        return self.storages[-1]

    def endpoint(self, outcome: Callable[[int], Any] | None = None, *, journal: Journal | None = None) -> Endpoint:
        self.endpoints.append(Endpoint(journal or self.journal, outcome))
        return self.endpoints[-1]

    def process(
        self, storage: Storage, endpoint: Callable[..., Any], *, journal: Journal | None = None, **options: Any
    ) -> Process:
        """Starts a Process, with the journal of this scene, unless it gets another."""
        self.processes.append(Process(self, storage, endpoint, journal or self.journal, **options))
        self.processes[-1].start()
        return self.processes[-1]

    def idle_loop(self) -> asyncio.AbstractEventLoop:
        """An event loop that never runs."""
        self.idle_loops.append(asyncio.new_event_loop())
        return self.idle_loops[-1]

    def ask(self, storage: Storage, endpoint: Callable[..., Any]) -> tuple[int, str | None, Any]:
        """What another process, with a backend object of its own, answers to a request with the same key."""
        backend = storage.backend()

        async def one_request() -> tuple[int, str | None, Any]:
            try:
                return await answer_of(build_sync_app(backend, endpoint, lock_ttl=LOCK_TTL))
            finally:
                if isinstance(backend, AsyncRedisBackend):
                    await aclose_client(backend.redis)

        return cast('tuple[int, str | None, Any]', in_a_thread(lambda: asyncio.run(one_request())))

    def close(self) -> None:
        """Lets everything go on and end, so that a failed test leaves no thread and no key behind."""
        for endpoint in self.endpoints:
            endpoint.gate.open()
        processes = [process for process in self.processes if process._thread.ident is not None]  # those that started
        for process in processes:
            for gate in process.gates.values():
                gate.open()
            with contextlib.suppress(RuntimeError):  # its event loop has closed already
                process.loop.call_soon_threadsafe(process._stop.set)
        for process in processes:
            process._thread.join(2 * STEP_TIMEOUT)
        started = set(threading.enumerate()) - self.threads  # worker threads: each ends once its event loop has
        for thread in started:
            thread.join(STEP_TIMEOUT)
        for loop in self.idle_loops:
            loop.close()
        for storage in self.storages:
            storage.close()
        left = [thread.name for thread in started if thread.is_alive()]
        abandoned = set(decorator_module._abandoned_tasks)
        decorator_module._abandoned_tasks.clear()  # those of a closed event loop never end: they fail this test only
        assert (left, abandoned) == ([], set())


class Child:
    """
    tests/loop_shutdown_child.py in a process of its own: what it reports, in order, and the Redis that it uses. `until`
    and `exits` wait for CHILD_TIMEOUT at most, from its start: a process that does not exit by then is ended, and the
    test fails and shows the stack of each of its threads. It starts with `start`, so that `close` can be due before it
    does (see `children`): whatever fails from then on, the process is ended.
    """

    def __init__(self, storage: Storage | None, directory: Path, **spec: Any) -> None:
        self.deadline = time.monotonic() + CHILD_TIMEOUT
        self.events: list[dict[str, Any]] = []
        self.errors = directory / f'{uuid.uuid4().hex}.stderr'
        self.lines: queue.Queue[bytes | None] = queue.Queue()
        self.process: Any = None
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.spec = spec if storage is None else {**spec, 'url': storage.url, 'prefix': storage.prefix}

    def start(self) -> None:
        with self.errors.open('wb') as errors:
            self.process = subprocess.Popen(
                [sys.executable, '-m', 'tests.loop_shutdown_child', json.dumps(self.spec)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=errors,
                cwd=Path(__file__).parent.parent,
                env={**os.environ, 'PYTHONPATH': os.pathsep.join(filter(None, sys.path))},
            )
        self.reader.start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def until(self, event: str | None) -> dict[str, Any]:
        """Reads what the process reports up to `event`, and returns it; with None, up to the end of its output."""
        while True:
            try:
                line = self.lines.get(timeout=max(0.0, self.deadline - time.monotonic()))
            except queue.Empty:
                self.fail(f'no {event or "end"} in {CHILD_TIMEOUT}s')
            if line is None:
                if event is None:
                    return {}
                self.fail(f'ended without {event}')
            self.events.append(json.loads(cast(bytes, line)))
            if self.events[-1]['event'] == event:
                return self.events[-1]

    def names(self) -> list[str]:
        return [found['event'] for found in self.events]

    def let_go(self) -> None:
        """Lets the endpoint that the process holds return."""
        self.process.stdin.write(b'\n')
        self.process.stdin.flush()

    def exits(self) -> None:
        """
        Checks for a zero exit status within the deadline and reports selected diagnostics from standard error: an
        exception that a thread or nobody handled, and a coroutine or an exception that was never awaited or retrieved.
        """
        self.until(None)
        try:
            code = self.process.wait(max(0.0, self.deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            self.fail(f'no exit in {CHILD_TIMEOUT}s')
        errors = self.errors.read_text()
        if code != 0 or 'Exception in thread' in errors or 'never' in errors or 'unhandled' in errors:
            self.fail(f'exit code {code}')

    def fail(self, why: str) -> NoReturn:
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGABRT)  # faulthandler writes the stack of each thread
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.process.wait(STEP_TIMEOUT)
        pytest.fail(f'{why}; reported: {self.events}; standard error:\n{self.errors.read_text()}', pytrace=False)

    def close(self) -> None:
        if self.process is None:
            return
        if self.process.poll() is None:
            self.process.kill()
        try:
            self.process.wait(STEP_TIMEOUT)
        except subprocess.TimeoutExpired:  # its pipes stay open, which closing could wait for too
            pytest.fail(f'process {self.process.pid} goes on although it was killed', pytrace=False)
        if self.reader.ident is not None:  # it was started
            self.reader.join(STEP_TIMEOUT)
        for pipe in (self.process.stdin, self.process.stdout):
            pipe.close()


@contextlib.contextmanager
def children(directory: Path) -> Iterator[Callable[..., Child]]:
    """Starts processes, and ends each of them, whatever went wrong."""
    with contextlib.ExitStack() as made:

        def start(storage: Storage | None = None, **spec: Any) -> Child:
            child = Child(storage, directory, **spec)
            made.callback(child.close)
            child.start()
            return child

        yield start
