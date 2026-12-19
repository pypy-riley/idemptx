"""
Helpers for the tests of @coalesce: requests with names, endpoints that hold the requests that run them until the test
lets them go, cancel sources that cancel one request by its name, and a clock that the test moves by hand.

Races are ordered with events and the seams of `__idemptx_coalesce__.hooks`, never with sleeps.
"""

import asyncio
import contextlib
import threading
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterator
from contextvars import ContextVar
from typing import Any, NamedTuple

import anyio
from fastapi import FastAPI, Request
from httpx import Response
from idemptx import coalesce
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response as StarletteResponse

from tests.helpers import (
    STEP_TIMEOUT,
    CallNextGiveUpOutcome,
    ScopeCancelOutcome,
    TaskCancelOutcome,
    ended,
    stopped,
    wait_for,
    wait_for_abandoned_tasks,
    wait_until,
)

# The name of the request that the current task sends, which the endpoint, the cancel sources and the hooks read: a
# task copies the context it is created in, and so do the tasks and threads that run its request.
REQUEST_NAME: ContextVar[str] = ContextVar('request_name', default='')

# The tasks of the requests that `named` sent, and the gates that the test made, during a test that uses the
# coalescing_state fixture: see holding_requests.
_held: 'set[asyncio.Task[Response]] | None' = None
_gates: 'list[Gate] | None' = None


def named(name: str, send: Callable[[], Awaitable[Response]]) -> 'asyncio.Task[Response]':
    """Sends a request, `send()`, as the request called `name`, in a task of its own."""

    async def run() -> Response:
        REQUEST_NAME.set(name)
        return await send()

    task = asyncio.create_task(run(), name=f'request-{name}')
    if _held is not None:
        _held.add(task)
    return task


@contextlib.contextmanager
def holding_requests(test_failed: Callable[[], bool]) -> Iterator[None]:
    """
    Keeps the tasks sent by named, and the gates that the test makes, until the block ends. During teardown,
    stop_requests can open the gates and cancel pending requests. If the test failed, retrieves exceptions from
    completed requests before releasing the references, so that asyncio does not report them during a later test.
    """
    global _held, _gates
    held: set[asyncio.Task[Response]] = set()
    _held, _gates = held, []
    try:
        yield
    finally:
        _held = _gates = None
        if test_failed():
            for task in held:
                if task.done() and not task.cancelled():
                    task.exception()


async def stop_requests(state: Any) -> None:
    """
    Ends what a test left under way, at its end, while the event loop still runs: opens the gates that the test made,
    cancels its requests (those that `named` sent) and waits until they have ended, then until what was sent to Redis
    in the background has too. Were they cancelled as the loop closes, what they send to Redis then would be left
    pending, which the next test may be blamed for.

    A test that passed must have left no request: one that did fails here. After a test that failed, its own failure
    says what went wrong. `state` is that of the `coalescing_state` fixture.
    """
    for gate in _gates or ():
        gate.open()
    left = [task for task in _held or () if not task.done()]
    for task in left:
        task.cancel()
    if left:  # each may first wait for a step that the test held, for as long as a step may take
        await asyncio.wait(left, timeout=2 * STEP_TIMEOUT)
    try:
        await wait_for_abandoned_tasks()
    finally:
        names = ', '.join(sorted(task.get_name() for task in left))
        assert state.test_failed() or not left, f'the test passed, but left requests under way: {names}'


class Gate:
    """Holds a run of the endpoint until the test opens it: `entered` is set once the run is held."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.entered = asyncio.Event()
        self._open = threading.Event()
        self._opened = asyncio.Event()
        if _gates is not None:
            _gates.append(self)

    def enter(self) -> None:
        """Called by the run, from the event loop or from its worker thread."""
        self.loop.call_soon_threadsafe(self.entered.set)

    def open(self) -> None:
        self._open.set()
        self._opened.set()

    async def wait_async(self) -> None:
        await self._opened.wait()  # an await that a cancellation interrupts

    def wait_sync(self) -> None:
        assert self._open.wait(STEP_TIMEOUT), 'the test never opened the gate'


class Handler:
    """
    The body of an endpoint, `async def` or plain `def` (`kind`), that records the name of each request that runs it,
    holds a request that the test holds until it opens its gate, then raises what the test told it to for that request,
    or returns `respond(request, name)`: by default, a body naming the request that ran it.
    """

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.calls: list[str] = []
        self.gates: dict[str, Gate] = {}
        self.raises: dict[str, BaseException] = {}
        self.respond: Callable[[Request, str], Any] = lambda request, name: {'ran': name}

    def hold(self, name: str) -> Gate:
        gate = self.gates[name] = Gate()
        return gate

    def _start(self) -> tuple[str, Gate | None]:
        name = REQUEST_NAME.get()
        self.calls.append(name)
        gate = self.gates.get(name)
        if gate is not None:
            gate.enter()
        return name, gate

    def _finish(self, request: Request, name: str) -> Any:
        if name in self.raises:
            raise self.raises[name]
        return self.respond(request, name)

    async def run_async(self, request: Request) -> Any:
        name, gate = self._start()
        if gate is not None:
            await gate.wait_async()
        return self._finish(request, name)

    def run_sync(self, request: Request) -> Any:
        name, gate = self._start()
        if gate is not None:
            gate.wait_sync()
        return self._finish(request, name)

    def endpoint(self) -> Callable[..., Any]:
        """An endpoint of this kind that takes the request alone."""
        handler = self
        if self.kind == 'async':

            async def endpoint(request: Request) -> Any:
                return await handler.run_async(request)

            return endpoint

        def sync_endpoint(request: Request) -> Any:
            return handler.run_sync(request)

        return sync_endpoint


def build(
    endpoint: Callable[..., Any],
    *,
    path: str = '/r',
    methods: tuple[str, ...] = ('GET',),
    app: FastAPI | None = None,
    route: dict[str, Any] | None = None,
    **options: Any,
) -> tuple[FastAPI, Any]:
    """An app with `endpoint` under `@coalesce(**options)` at `path`, and the decorated endpoint."""
    app = FastAPI() if app is None else app
    wrapper = coalesce(**options)(endpoint)
    app.add_api_route(path, wrapper, methods=list(methods), **(route or {}))
    return app, wrapper


def adding_header_lines(app: Any, lines: Callable[[str], list[Any]]) -> Any:
    """
    `app` behind a pure ASGI middleware that adds `lines(name)` to the header lines of the request called `name`, as they
    are: names in any case, or lines that are not pairs of bytes. The ASGI transport in httpx lowercases request header
    names.
    """

    async def middleware(scope: Any, receive: Any, send: Any) -> None:
        if scope['type'] == 'http':
            scope = {**scope, 'headers': [*scope['headers'], *lines(REQUEST_NAME.get())]}
        await app(scope, receive, send)

    return middleware


class KeepingHeader(NamedTuple):
    """
    A header of a response that keeps it from a request that waited for it: its name, the options of the route that
    make it count, the headers of two requests that have one key (a's, then b's), and the values of its lines in the
    response of the request called `name` (with one line, the last of them).
    """

    name: str
    options: dict[str, Any]
    requests: tuple[dict[str, str], dict[str, str]]
    values: Callable[[str], list[str]]


# The headers that @coalesce reads in a response whatever the case of their names: a cookie of the request that ran the
# endpoint; a Vary on a header that the key of a public route leaves out, whose value differs between the two requests;
# Cache-Control: private on a public route, whose key leaves out the credentials that differ; a Content-Length that is
# not the size of the body.
KEEPING_HEADERS = {
    'set-cookie': KeepingHeader('Set-Cookie', {}, ({}, {}), lambda name: [f'theme={name}', f'sid={name}']),
    'vary': KeepingHeader(
        'Vary', {'public': True}, ({'x-group': 'red'}, {'x-group': 'blue'}), lambda name: ['Accept-Language', 'X-Group']
    ),
    'cache-control': KeepingHeader(
        'Cache-Control',
        {'public': True},
        ({'authorization': 'Bearer alice'}, {'authorization': 'Bearer bob'}),
        lambda name: ['max-age=60', 'private'],
    ),
    'content-length': KeepingHeader('Content-Length', {}, ({}, {}), lambda name: ['7', '7']),
}


def keeping_lines(header: str, names: list[str], name: str) -> list[tuple[str, str]]:
    """The lines of `header` (see KEEPING_HEADERS), one for each of `names`, in the response of request `name`."""
    values = KEEPING_HEADERS[header].values(name)[-len(names) :]
    return list(zip(names, values, strict=True))


def responding_with(header: str, names: list[str]) -> Callable[[Request, str], Any]:
    """A `respond` of Handler: a body naming the request, with the lines of `header` for it, named `names`."""

    def respond(request: Request, name: str) -> Any:
        response = StarletteResponse(name.encode())
        if header == 'content-length':  # in place of the line that Starlette wrote
            response.raw_headers = [line for line in response.raw_headers if line[0] != b'content-length']
        lines = keeping_lines(header, names, name)
        response.raw_headers.extend((line_name.encode(), value.encode()) for line_name, value in lines)
        return response

    return respond


def hooks_of(wrapper: Any) -> Any:
    return wrapper.__idemptx_coalesce__.hooks


class Watch:
    """Records, by name, the requests that join a flight of `wrapper` (their place in it) and that drive one."""

    def __init__(self, wrapper: Any) -> None:
        self.joined: dict[str, Any] = {}
        self.drove: list[str] = []
        hooks = hooks_of(wrapper)
        hooks.on_join = lambda req: self.joined.__setitem__(REQUEST_NAME.get(), req)
        hooks.on_drive = lambda flight, req: self.drove.append(REQUEST_NAME.get())

    async def joined_by(self, *names: str) -> None:
        await wait_until(lambda: all(name in self.joined for name in names))


class Clock:
    """
    A clock for deadlines that the test moves by hand, and the wait that goes with it (`hooks.wait`): a request waits
    until what it waits for is done, or until the test moves the clock with `wake=True`. With `wake=False`, the time has
    come, but nobody waiting has noticed yet. Reading it is safe from any thread.
    """

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self._tick = asyncio.Event()

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float, *, wake: bool = True) -> None:
        self.now += seconds
        if wake:
            self._tick.set()
            self._tick = asyncio.Event()

    async def wait(self, futures: set[asyncio.Future[Any]], timeout: float | None) -> None:
        tick = asyncio.ensure_future(self._tick.wait())
        try:
            await asyncio.wait({*futures, tick}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            tick.cancel()

    def install(self, wrapper: Any) -> 'Clock':
        hooks = hooks_of(wrapper)
        hooks.clock = self
        hooks.wait = self.wait
        return self


# ------------------------------------------------------------------------------------------------ cancel sources
# How one request, by its name, gets cancelled: by the server's Task.cancel(), once, or by an anyio cancel scope, which
# cancels again at every await until the request leaves it: a timeout middleware's, or the task group in which
# Starlette's BaseHTTPMiddleware runs the app when its dispatch gives up on call_next. A test of @coalesce sends many
# requests, with `named`, and may cancel any of them, or several; the cancel sources of tests/locking_helpers.py cancel
# the first request that the app sees.


class NamedTaskCancel(TaskCancelOutcome):
    """The server cancels the request's task, once."""

    def install(self, app: Any) -> Any:
        return app

    def cancel(self, name: str, task: asyncio.Task[Any]) -> None:
        task.cancel(f'{name} cancelled by the server')

    async def issued(self, name: str) -> None:
        pass


class NamedScopeCancel(ScopeCancelOutcome):
    """A pure ASGI timeout middleware runs each request in an anyio cancel scope, and answers 504 when it expires."""

    def install(self, app: Any) -> Any:
        scopes = self.scopes = {}

        async def timeout_middleware(scope: Any, receive: Any, send: Any) -> None:
            with anyio.CancelScope() as cancel_scope:
                scopes[REQUEST_NAME.get()] = cancel_scope
                await app(scope, receive, send)
            if cancel_scope.cancelled_caught:
                await send({'type': 'http.response.start', 'status': 504, 'headers': []})
                await send({'type': 'http.response.body', 'body': b''})

        return timeout_middleware

    def cancel(self, name: str, task: asyncio.Task[Any]) -> None:
        self.scopes[name].cancel()

    async def issued(self, name: str) -> None:
        pass


class NamedCallNextGiveUp(CallNextGiveUpOutcome):
    """
    A BaseHTTPMiddleware whose dispatch gives up on call_next for a request when the test tells it to, and raises
    TimeoutError, as `asyncio.wait_for(call_next(request), timeout)` does: Starlette then cancels the task that runs the
    app through an anyio task group.
    """

    def install(self, app: FastAPI) -> FastAPI:
        give_up = self.give_up = defaultdict(asyncio.Event)
        gave_up = self.gave_up = defaultdict(asyncio.Event)

        class GiveUpOnCallNext(BaseHTTPMiddleware):
            async def dispatch(self, request: Any, call_next: Any) -> Any:
                name = REQUEST_NAME.get()
                response = asyncio.ensure_future(call_next(request))
                response.add_done_callback(_retrieve)  # also when the server cancels the dispatch itself
                timeout = asyncio.ensure_future(give_up[name].wait())
                try:
                    await asyncio.wait({response, timeout}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    timeout.cancel()
                if response.done():
                    return response.result()
                response.cancel()
                # Starlette's task group cancels the app's task as this exception reaches it, before it next waits.
                gave_up[name].set()
                raise TimeoutError

        app.add_middleware(GiveUpOnCallNext)
        return app

    def cancel(self, name: str, task: asyncio.Task[Any]) -> None:
        self.give_up[name].set()

    async def issued(self, name: str) -> None:
        await wait_for(self.gave_up[name])


def _retrieve(future: asyncio.Future[Any]) -> None:
    if not future.cancelled():
        future.exception()


NAMED_CANCEL_SOURCES = {
    'task-cancel': NamedTaskCancel,
    'cancel-scope': NamedScopeCancel,
    'base-http-middleware': NamedCallNextGiveUp,
}


async def together(handler: Handler, watch: Watch, send_a: Any, send_b: Any) -> tuple[Response, Response]:
    """
    Sends request a, holds it in the endpoint, then sends request b, which joins its flight, and lets a go: returns
    their responses.
    """
    gate = handler.hold('a')
    a = named('a', send_a)
    sent = [a]
    try:
        await wait_for(gate.entered)
        b = named('b', send_b)
        sent.append(b)
        await watch.joined_by('b')
        gate.open()
        await ended(a, b)
    finally:
        gate.open()
        await stopped(*sent)
    return a.result(), b.result()


async def apart(handler: Handler, send_a: Any, send_b: Any) -> tuple[Response, Response]:
    """
    Sends request a and holds it in the endpoint, then sends request b, which must not join a's flight: it runs the
    endpoint itself and gets its response while a is still held. Returns their responses.
    """
    gate = handler.hold('a')
    a = named('a', send_a)
    sent = [a]
    try:
        await wait_for(gate.entered)
        b = named('b', send_b)
        sent.append(b)
        await ended(b)
        response_b = b.result()
        assert not a.done()
        gate.open()
        await ended(a)
    finally:
        gate.open()
        await stopped(*sent)
    assert handler.calls == ['a', 'b']
    return a.result(), response_b
