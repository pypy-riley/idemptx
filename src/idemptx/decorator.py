import asyncio
import collections
import contextlib
import hashlib
import inspect
import json
import logging
import math
import numbers
import threading
import time
import types
import uuid
from collections.abc import Awaitable, Callable, Container, Coroutine, Iterable, Sequence
from contextvars import ContextVar, copy_context
from functools import partial, wraps
from operator import itemgetter
from typing import Annotated, Any, Literal, NoReturn, ParamSpec, Protocol, TypeAlias, cast, overload

import anyio
import anyio.to_thread
from anyio.lowlevel import RunVar, checkpoint, checkpoint_if_cancelled
from fastapi import Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ._key_scope_check import _METHOD_FUNCTION, _MISSING, _entry, _own_dict, check_key_scope, key_scope_name
from .backend.base import AsyncStorageBackend, StorageBackend
from .exceptions import ConflictRequestException, MissingKeyException, RequestInProgressException
from .responses import (
    DEFAULT_CACHE_STATUS_CODES,
    ResponseCapture,
    expose_sub_response,
    load_response,
    pop_sub_response,
    render_response,
)

logger: logging.Logger = logging.getLogger(__name__)

_P = ParamSpec('_P')

OnCacheError = Literal['hold_lock', 'release_lock']
_ON_CACHE_ERROR_CHOICES = ('hold_lock', 'release_lock')

KeyScope: TypeAlias = Callable[[Request], str | Awaitable[str]]
"""
The type of `key_scope`: a function that takes the request and returns its scope, a string.

`@idempotent(..., key_scope=...)` calls it with the request, once for each request that has an Idempotency-Key, before
the request reads the cache or takes the lock, and adds the string it returns to the key the request is stored under,
so that requests with different scopes never share a lock or a cached response. It is not called for a request without
an Idempotency-Key. FastAPI does not resolve its parameters: it gets the Request and nothing else, so it reads an
identity that a dependency or a middleware has already authenticated, from ``request.state`` or ``request.user``. It
must take the Request as its only parameter (``*args`` and ``**kwargs`` aside), or `@idempotent` raises TypeError when
it is applied, whatever the defaults or annotations of the other parameters: give it other values through a closure, or
bind them with ``functools.partial``, leaving one position, for the Request: by keyword, e.g. ``partial(scope,
prefix='user-v1')`` for ``def scope(request, prefix)``, by position those before the Request, e.g. ``partial(scope,
'user-v1')`` for ``def scope(prefix, request)``, and, on Python 3.14 and later, by position those after a
``functools.Placeholder`` that holds the Request's place, e.g. ``partial(scope, Placeholder, 'user-v1')`` for ``def
scope(request, prefix)``.

A coroutine function, or a callable whose call ends in one (a ``partial`` or a bound method of one, an object whose
``__call__`` is one), runs on the event loop: idemptx reads that from the code of the function that the call ends in,
when the decorator is applied. A plain function runs in a worker thread, at most 40 at a time per event loop, apart from
the threadpool that Starlette runs plain-function endpoints and dependencies in; a function that only reads
``request.state`` is best written as ``async def``. If the function returns an awaitable, it is awaited once. A Task or
a Future it returns stays the application's: idemptx never cancels it, even when its request is cancelled, and retrieves
an exception it raises, even once the request has stopped waiting for it, so that asyncio never hands it to the event
loop's exception handler; a Future of another event loop fails the request. A coroutine it returns that has not started
when its request is cancelled is closed.

The scope must be a string that is not blank (empty or whitespace only) and that can be encoded as UTF-8: the same
string for every attempt of a request, e.g. ``f'user-v1:{user.id}'`` for a user that a dependency verified and put in
``request.state``. An HTTPException that the function, or the awaitable it returns, raises is passed on as it is (a
401 or 403, say). If it raises anything else, or returns anything but such a string, the request fails with a
RuntimeError (a 500), and so it does if waiting for a Future that it returns fails, which only methods that a subclass
of Future overrides can make it do, whatever that raises. Either way it fails before its signature is computed, the
backend is called or the endpoint runs.
"""

# Seconds between cache/lock polls while waiting for another request with the same key.
_WAIT_POLL_INTERVAL = 0.1
# The lock is refreshed every lock_ttl / _HEARTBEAT_DIVISOR seconds from the moment it is acquired.
_HEARTBEAT_DIVISOR = 3
# A lease is trusted until lock_ttl * (1 - _LEASE_SAFETY_FRACTION) after its last acquire/refresh was sent.
_LEASE_SAFETY_FRACTION = 0.1
# How many times in all a request claims the key, when it finds its lease lost each time before the handler started.
_MAX_CLAIM_ATTEMPTS = 3
# Upper bound, in seconds, for how long a request waits for each of the steps that end it: storing the response of an
# endpoint that ran to its end although the request was cancelled, then settling the lock (stop heartbeat, release or
# hold). The request then stops waiting, although what the step already sent to the backend may still complete. It can
# stop only once the event loop runs it: code that blocks the loop, such as a response's slow `render`, delays that.
_CLEANUP_TIMEOUT = 5.0
# Worker threads available per event loop to synchronous backend calls (see _BackendLimiter). Kept apart from AnyIO's
# default limiter, which Starlette also uses for sync endpoints, so busy endpoints cannot starve lock heartbeats. A
# call keeps its thread until it returns, even once its request stopped waiting for it (see _run_in_backend_thread).
_BACKEND_THREAD_LIMIT = 40
_backend_thread_limiter: RunVar['_BackendLimiter'] = RunVar('idemptx_backend_limiter')
# Worker threads available per event loop to plain-function key_scope calls, apart from both: neither busy endpoints
# nor a slow backend can hold up resolving a scope, and a slow scope cannot hold up lock heartbeats. Handed out like
# those of the backend, by a limiter of its own: a call keeps its thread until it returns (see _run_key_scope_in_thread).
_KEY_SCOPE_THREAD_LIMIT = 40
_key_scope_thread_limiter: RunVar['_BackendLimiter'] = RunVar('idemptx_key_scope_thread_limiter')
# Tasks that nothing waits for any more, referenced here until they finish (see _keep_until_done): the event loop
# itself only keeps weak references to tasks.
_abandoned_tasks: set[asyncio.Future[Any]] = set()
# The state of the work that a request runs in the current task and may stop (see _Detached), if any.
_current_detached: ContextVar['_DetachedState | None'] = ContextVar('idemptx_detached', default=None)


# Headers included in the request signature by default: the usual credentials, so that a reused Idempotency-Key
# conflicts instead of replaying another caller's response. Volatile headers (tracing, User-Agent, ...) are left out.
DEFAULT_SIGNATURE_HEADERS: tuple[str, ...] = ('authorization', 'cookie')


def _header_values(request: Request, name: str) -> list[str]:
    """
    The values of the request header `name`, one for each of its lines, in their order, whatever the case of the names
    of those lines.

    ASGI asks for lowercase request header names but does not require them, so a server or a middleware may give a line
    whose name is not lowercase, and the lookups of Starlette's `request.headers` match lowercase names only. Lines are
    read from `request.headers.raw`, the lines `request.headers` reads, and each line it finds is found here as well, so
    a request whose header names are all lowercase gets exactly what `request.headers.getlist(name)` gives.
    """
    wanted = name.lower().encode('latin-1')
    return [
        value.decode('latin-1')
        for line_name, value in request.headers.raw
        # `line_name == wanted` is how request.headers matches a line.
        if line_name == wanted or (isinstance(line_name, bytes) and line_name.lower() == wanted)
    ]


def hash_request(request: Request, body: bytes, headers: Iterable[str] = DEFAULT_SIGNATURE_HEADERS) -> str:
    """
    Generates a signature of the request: its method, path, query parameters sorted by name, the values of the
    given headers (names are case-insensitive, in `headers` and in the request's header lines alike; each header's
    values in the order of its lines) and the raw body bytes.
    """
    query = sorted(request.query_params.multi_items(), key=itemgetter(0))
    header_values = [[name, _header_values(request, name)] for name in sorted({name.lower() for name in headers})]
    metadata = json.dumps([request.method, request.url.path, query, header_values], separators=(',', ':'))

    digest = hashlib.sha256(metadata.encode())
    digest.update(b'\n')
    digest.update(body)
    return digest.hexdigest()


def _find_request(args: tuple[Any, ...], kwargs: dict[str, Any]) -> Request:
    """
    Finds the endpoint's `Request` argument, whatever the parameter is called. Raises ValueError if it has none.
    """
    for value in (*kwargs.values(), *args):
        if isinstance(value, Request):
            return value
    raise ValueError(
        'Missing Request in endpoint parameters. Please add a parameter annotated as "Request" '
        '(any name, e.g. "request: Request") to your FastAPI route function.'
    )


def _is_async_callable(func: Any) -> bool:
    while isinstance(func, partial):
        func = func.func
    return inspect.iscoroutinefunction(func) or inspect.iscoroutinefunction(getattr(func, '__call__', None))


async def _maybe_await(result: Any) -> Any:
    """
    Awaits the result if it's awaitable, otherwise returns it directly.
    """
    if inspect.isawaitable(result):
        return await result
    return result


class _BackendLimiter:
    """
    The worker threads that sync backend calls may use on one event loop, as tokens handed out first come, first served
    (see _BackendCall). Plain-function key_scope calls have another instance, with threads of their own (see
    _key_scope_limiter). A token that is given back goes straight to the call that has waited longest, so a call that
    comes later cannot take it first, and a call that is cancelled just as it is handed one passes it on to the next.
    anyio's CapacityLimiter in 4.10 counts a token as taken only once the call it wakes resumes: a call that asks for
    one in between, such as the next call of the task that gave it back, takes it first, and one call more than the
    limit runs.

    A call that waited for its token starts only if its request is still not cancelled once it has it: anyio does not
    cancel a task whose wait is over, so a cancel scope cancelled as the token was handed over is checked for then.
    """

    def __init__(self, total_tokens: int) -> None:
        self.total_tokens = total_tokens
        self.borrowed_tokens = 0
        self._waiters: collections.deque[asyncio.Future[None]] = collections.deque()

    async def acquire(self) -> None:
        """Takes a token, waiting while none is free or other calls wait for one. Any cancellation ends the wait."""
        if self.borrowed_tokens < self.total_tokens and not self._waiters:
            self.borrowed_tokens += 1
            return
        waiter = asyncio.get_running_loop().create_future()
        self._waiters.append(waiter)
        try:
            await waiter
            await checkpoint_if_cancelled()
        except BaseException:
            if waiter.done() and not waiter.cancelled():
                self.release()  # it was handed a token as it was cancelled: the next call gets it
            else:
                waiter.cancel()
                with contextlib.suppress(ValueError):  # release() may have dropped it already
                    self._waiters.remove(waiter)
            raise

    def release(self) -> None:
        """Gives a token back, to the call that has waited longest if any still waits."""
        while self._waiters:
            waiter = self._waiters.popleft()
            if not waiter.done():  # a cancelled call may not have left the queue yet
                waiter.set_result(None)
                return
        self.borrowed_tokens -= 1

    def waiting(self) -> int:
        """How many calls wait for a token: a cancelled call that has not left the queue yet does not count."""
        return sum(not waiter.done() for waiter in self._waiters)


def _limiter_of(var: RunVar[_BackendLimiter], total_tokens: int) -> _BackendLimiter:
    """The limiter that `var` holds for the running event loop, made with `total_tokens` the first time it is asked."""
    try:
        return var.get()
    except LookupError:
        limiter = _BackendLimiter(total_tokens)
        var.set(limiter)
        return limiter


def _backend_limiter() -> _BackendLimiter:
    return _limiter_of(_backend_thread_limiter, _BACKEND_THREAD_LIMIT)


def _key_scope_limiter() -> _BackendLimiter:
    return _limiter_of(_key_scope_thread_limiter, _KEY_SCOPE_THREAD_LIMIT)


async def _call_backend(storage_backend: StorageBackend | AsyncStorageBackend, method: str, *args, **kwargs) -> Any:
    """
    Calls a storage backend method without blocking the event loop.

    Coroutine methods are awaited directly. Synchronous methods (RedisBackend, InMemoryBackend or a custom
    sync backend) run in a worker thread, so a slow or stalled backend call never stops other requests on
    this loop, including their lock heartbeats, from running. This is separate from _call_endpoint, which
    runs plain-function endpoints in Starlette's threadpool.
    """
    work = _current_detached.get()
    if work is not None and work.stopped:
        # The work went on although stopping it cancelled it: it calls the backend no more (see _Detached.stop).
        raise asyncio.CancelledError
    bound = getattr(storage_backend, method)
    if inspect.iscoroutinefunction(bound):
        return await bound(*args, **kwargs)
    result = await _run_in_backend_thread(partial(bound, *args, **kwargs))
    return await _maybe_await(result)


async def _run_in_backend_thread(func: Callable[[], Any]) -> Any:
    """
    Runs `func` in a worker thread with anyio.to_thread.run_sync, holding a token of the backend limiter (see
    _backend_limiter) until `func` returns, and returns its result.

    anyio.to_thread.run_sync gives its limiter's token back as soon as it stops waiting, which a native Task.cancel()
    makes it do although the thread still runs `func`: a thread cannot be interrupted. A backend that stalls would then
    get one more thread, and connection, for every request that stopped waiting for it, from the server or because a
    time limit ran out (see _abandon). So the call stands in for the limiter that run_sync enters (see _BackendCall):
    a call that has started keeps its token until it returns, and one that had not started never does.

    If the current task runs work that its request may stop (see _Detached), the call is registered with it until it
    ends (see _DetachedState), so that stopping the work drops the call at once if it has not started.
    """
    call = _BackendCall(func, _backend_limiter())
    work = _current_detached.get()
    if work is not None:
        work.calls.add(call)
    try:
        # run_sync only enters its limiter, with `async with`, around the call.
        return await anyio.to_thread.run_sync(call.run, limiter=cast(anyio.CapacityLimiter, call))
    finally:
        if work is not None:
            work.calls.discard(call)


class _BackendCall:
    """
    One call of a sync backend, and the limiter that anyio.to_thread.run_sync enters around it (see
    _run_in_backend_thread): entering takes a token of the backend limiter (see _BackendLimiter), and leaving gives it
    back, or, if the call is still running in its thread, has the thread give it back once the call has returned. A
    call that is dropped before its thread starts it never starts: run_sync stopped waiting for it, or the work that
    made it was stopped (see _Detached.stop). A plain-function key_scope call is made the same way, with the key_scope
    limiter (see _run_key_scope_in_thread), and @coalesce enters it around a call that it runs in a thread of its own,
    with a limiter of its own (see idemptx.coalescing._run_in_own_thread).
    """

    def __init__(self, func: Callable[[], Any], limiter: _BackendLimiter) -> None:
        self.func = func
        self.limiter = limiter
        self.loop = asyncio.get_running_loop()
        self.guard = threading.Lock()
        self.state = 'waiting'  # for its thread; then 'running' and 'returned', or 'dropped'
        self.release_on_return = False

    async def __aenter__(self) -> None:
        await self.limiter.acquire()  # any cancellation ends this wait: nothing has started

    async def __aexit__(self, *exc_info: object) -> None:
        with self.guard:
            if self.state == 'running':
                self.release_on_return = True
                return
            if self.state == 'waiting':
                self.state = 'dropped'
        self.limiter.release()

    def drop(self) -> None:
        """Makes sure that the call never starts, unless its thread has started it already."""
        with self.guard:
            if self.state == 'waiting':
                self.state = 'dropped'

    def run(self) -> Any:
        with self.guard:
            if self.state == 'dropped':
                return None
            self.state = 'running'
        try:
            return self.func()
        finally:
            with self.guard:
                self.state = 'returned'
                release = self.release_on_return
            if release:
                with contextlib.suppress(RuntimeError):  # the event loop is closed: there is no limiter left to free
                    self.loop.call_soon_threadsafe(self.limiter.release)


_NOTHING = object()


class _KeyScopeHandoff:
    """
    What a plain-function key_scope returned in its worker thread, on its way to its request (see
    _run_key_scope_in_thread). If the request stops waiting for it, what the function returned is disposed of (see
    _dispose) by whichever comes second: the request giving up, if the function had returned, or the worker thread, once
    the function returns. Either order, it is disposed of once.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.guard = threading.Lock()
        self.value: object = _NOTHING
        self.abandoned = False

    def deliver(self, value: object) -> None:
        """Called in the worker thread with what key_scope returned."""
        with self.guard:
            if not self.abandoned:
                self.value = value
                return
        try:
            self.loop.call_soon_threadsafe(_dispose, value)
        except RuntimeError:  # the event loop is closed: there is no request or loop left to dispose of it on
            _dispose(value)

    def take(self) -> object:
        """What key_scope returned, once its call has returned (None if it never ran)."""
        with self.guard:
            value, self.value = self.value, _NOTHING
        return None if value is _NOTHING else value

    def abandon(self) -> None:
        """Called on the event loop when the request stops waiting for the call."""
        with self.guard:
            self.abandoned = True
            value, self.value = self.value, _NOTHING
        if value is not _NOTHING:
            _dispose(value)


def _deliver_key_scope(handoff: _KeyScopeHandoff, func: Callable[[], object]) -> None:
    handoff.deliver(func())


async def _run_key_scope_in_thread(func: Callable[[], object]) -> object:
    """
    Runs `func`, a call of a plain-function key_scope, in a worker thread, holding a token of the key_scope limiter
    (see _key_scope_limiter) until it returns, as _run_in_backend_thread does for backend calls, and returns its result
    or raises its exception.

    A native Task.cancel() stops the wait at once, although the thread still runs `func`, which keeps its token, and
    what `func` returns then is disposed of (see _KeyScopeHandoff). A cancel scope's cancellation does not interrupt the
    call (run_sync waits for it shielded): the caller takes it once the call has returned (see _resolve_key_scope).
    """
    handoff = _KeyScopeHandoff(asyncio.get_running_loop())
    call = _BackendCall(partial(_deliver_key_scope, handoff, func), _key_scope_limiter())
    try:
        # run_sync only enters its limiter, with `async with`, around the call.
        await anyio.to_thread.run_sync(call.run, limiter=cast(anyio.CapacityLimiter, call))
    except BaseException:
        handoff.abandon()
        raise
    return handoff.take()


def _is_awaitable(value: object) -> bool:
    """
    Whether `await value` awaits it, from its actual type: never through `__class__`, which an object can override to
    claim another type or to raise. False if that cannot be told: the value is then checked as a scope, and refused.
    """
    try:
        cls = type(value)
        if cls is types.CoroutineType or issubclass(cls, asyncio.Future):
            return True
        if cls is types.GeneratorType:
            return bool(
                cast('types.GeneratorType[Any, Any, Any]', value).gi_code.co_flags & inspect.CO_ITERABLE_COROUTINE
            )
        return any('__await__' in vars(base) for base in type.__dict__['__mro__'].__get__(cls))
    except Exception:
        return False


def _dispose(value: object) -> None:
    """
    Disposes of what key_scope returned, or what that returned in turn, when its request does not use it, and of what a
    plain-function endpoint returned when nobody awaits it any more (see _ThreadRun): a coroutine that is not running is
    closed (always on the event loop but for a closed one), so that it does not warn that it was never awaited, and a
    Future (a Task, say) of the running event loop is left to run, not cancelled, since other code may share it and owns
    it, but its outcome is retrieved once it is done, so that asyncio never hands an exception it raises to the loop's
    exception handler, which would log it. A Future of another event loop, which idemptx never waits for, and anything
    else are left as they are. The Future's own methods are not called: those of asyncio.Future are, whatever a subclass
    overrides.
    """
    try:
        cls = type(value)
        if cls is types.CoroutineType:
            coroutine = cast('types.CoroutineType[Any, Any, Any]', value)
            if inspect.getcoroutinestate(coroutine) in (inspect.CORO_CREATED, inspect.CORO_SUSPENDED):
                coroutine.close()
        elif issubclass(cls, asyncio.Future) and not _of_another_loop(value):
            asyncio.Future.add_done_callback(cast('asyncio.Future[Any]', value), _retrieve_outcome)
    except Exception:
        pass  # its own cleanup failed: it is not what the request ends with


def _retrieve_outcome(future: 'asyncio.Future[Any]') -> None:
    if not asyncio.Future.cancelled(future):
        asyncio.Future.exception(future)


def _of_another_loop(value: object) -> bool:
    """Whether value is a Future of another event loop than the running one, which it cannot be awaited from."""
    if not issubclass(type(value), asyncio.Future):
        return False
    try:
        return asyncio.Future.get_loop(cast('asyncio.Future[Any]', value)) is not asyncio.get_running_loop()
    except Exception:
        return True


class _WaitFailed(Exception):
    """
    What _await_once gives instead of an exception that waiting for a Future raised, rather than the Future itself:
    only methods that a subclass of asyncio.Future overrides can make asyncio.wait raise. The request fails with the
    fixed error whatever it is, an HTTPException included, which is not the application answering the request. Only the
    name of its type is kept, for the log.
    """

    def __init__(self, type_name: str) -> None:
        super().__init__()
        self.type_name = type_name


async def _await_once(awaitable: object) -> tuple[object, BaseException | None]:
    """
    Awaits what key_scope returned once, and returns its result and None, or None and the exception it raised.

    A Future (a Task, say) of the running event loop may be shared with other code, which owns it: the request waits
    for it with asyncio.wait, which never cancels it, then reads its outcome, which marks an exception as retrieved; a
    Future that other code cancelled counts as raising CancelledError, which is not the request's cancellation. A
    request cancelled while it waits stops waiting, leaves the Future running and has its outcome retrieved once it is
    done (see _dispose), then raises the cancellation it caught. Either way, asyncio never hands an exception of the
    Future to the loop's exception handler, which would log it, and the Future's own methods are not called to read its
    outcome: those of asyncio.Future are. An exception that the Future raised, an HTTPException say, is returned as
    key_scope's own. If asyncio.wait raises anything else, which only methods that a subclass overrides can make it do,
    a _WaitFailed is returned instead: the request fails with the fixed error. A coroutine or another awaitable is the
    request's own, and gets the cancellation.
    """
    if not issubclass(type(awaitable), asyncio.Future):
        try:
            return await cast(Awaitable[object], awaitable), None
        except Exception as exc:
            return None, exc
    future = cast('asyncio.Future[object]', awaitable)
    try:
        await asyncio.wait({future})
    except Exception as exc:
        _dispose(future)
        return None, _WaitFailed(_type_name(exc))
    except BaseException:
        _dispose(future)
        raise
    if asyncio.Future.cancelled(future):
        return None, asyncio.CancelledError()
    error = asyncio.Future.exception(future)
    if error is not None:
        return None, error
    return asyncio.Future.result(future), None


async def _call_endpoint(func: Callable, is_async: bool, args: tuple, kwargs: dict[str, Any]) -> Any:
    """
    Calls the endpoint: coroutine functions on the event loop, plain functions in the threadpool.
    """
    result = func(*args, **kwargs) if is_async else await run_in_threadpool(func, *args, **kwargs)
    return await _maybe_await(result)


class _LeaseLostBeforeStart(Exception):
    """Raised instead of starting an endpoint whose lease was lost before it could start."""


async def _wait_shielded(task: asyncio.Future[Any], timeout: float | None = None) -> BaseException | None:
    """
    Waits until `task`, which runs apart from this request, is done, even if the request is cancelled meanwhile; if
    `timeout` is given, for at most that many seconds (the caller checks task.done()). Returns the first cancellation
    that arrived while waiting, for the caller to re-raise, or None.

    The wait is shielded from anyio cancel scopes, such as a timeout middleware's or the task group in which Starlette's
    BaseHTTPMiddleware runs the app: anyio cancels a task again at every await for as long as it is in a cancelled
    scope, so a wait that only caught the cancellation would wake up on every iteration of the event loop. anyio
    delivers a cancellation of the scope again after the shield, but only at an await that checks for it (see
    _take_pending_cancellation). A native Task.cancel() is not held back by the shield: it is caught here, and
    returned.

    The time limit is measured with a monotonic clock, however often the request is cancelled meanwhile, and does not
    depend on `task` giving in to a cancellation: the wait itself ends then.
    """
    deadline = None if timeout is None else time.monotonic() + timeout
    cancellation: BaseException | None = None
    with anyio.CancelScope(shield=True):
        while not task.done():
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                break
            try:
                await asyncio.wait({task}, timeout=remaining)
            except asyncio.CancelledError as exc:
                if cancellation is None:
                    cancellation = exc
    return cancellation


class _Droppable(Protocol):
    """A call that stopping the work it was made in drops (see _Detached.stop): _BackendCall, or another of the kind."""

    def drop(self) -> None: ...


class _DetachedState:
    """
    The sync backend calls that the task of a _Detached makes, registered while they run (see _run_in_backend_thread),
    or other calls that stopping it drops, and whether the work was stopped. The task's context holds this, so it holds
    nothing that holds the task: the context, and whatever the request's context variables hold, is freed with the
    task, without the cycle collector.
    """

    def __init__(self) -> None:
        self.stopped = False
        self.calls: set[_Droppable] = set()


class _Detached:
    """
    Work that a request runs in a task of its own and may stop before it ends: storing its response after a
    cancellation or settling its lock, which the request stops waiting for after a time limit (see _abandon), and
    keeping its lock alive (see _settle_lock). The sync backend calls made in the task are registered with its state
    while they run (see _DetachedState).
    """

    def __init__(self, work: Coroutine[Any, Any, Any], name: str | None = None) -> None:
        self.state = _DetachedState()
        # A task runs in a copy of the context that it is created in: only the work sees its state as current.
        context = copy_context()
        context.run(_current_detached.set, self.state)
        self.task: asyncio.Task[Any] = context.run(asyncio.create_task, work, name=name)

    def stop(self) -> None:
        """
        Cancels the task, after dropping each of its sync backend calls that has not started in its worker thread yet
        (see _BackendCall.drop): the cancellation alone would drop such a call only once the task runs next, and the
        thread may start it before that. None of them starts afterwards, nor does any backend call that the work makes
        from then on (see _call_backend). A call that has started goes on until it returns.
        """
        self.state.stopped = True
        for call in self.state.calls:
            call.drop()
        self.task.cancel()


def _abandon(work: _Detached) -> None:
    """
    Stops `work`, which the request stopped waiting for (see _Detached.stop), and keeps its task until it finishes (see
    _keep_until_done): a backend call may not give in to the cancellation.
    """
    work.stop()
    _keep_until_done(work.task)


def _keep_until_done(task: asyncio.Future[Any]) -> None:
    """
    Keeps `task`, which nothing waits for any more, referenced until it finishes, whenever that is, then retrieves its
    outcome, so that asyncio neither destroys it while it is pending nor reports an exception that was never retrieved.
    """
    _abandoned_tasks.add(task)
    task.add_done_callback(_forget_abandoned)


def _forget_abandoned(task: asyncio.Future[Any]) -> None:
    _abandoned_tasks.discard(task)
    if not task.cancelled():
        task.exception()


async def _take_pending_cancellation() -> BaseException | None:
    """
    Returns the cancellation of an anyio cancel scope that the request is in, delivered here, if one was cancelled.

    anyio delivers a cancellation at an await, and not inside work it shields, such as run_in_threadpool, so an async
    endpoint can run to its end although its request was cancelled meanwhile. Taking the cancellation right after the
    endpoint returned lets its response be stored first. A native Task.cancel() would have interrupted the endpoint.
    """
    try:
        await checkpoint_if_cancelled()
    except asyncio.CancelledError as exc:
        return exc
    return None


class _ThreadRun:
    """
    One run of a plain-function endpoint in a worker thread, and the task that waits for it (see `run`).

    That task can be cancelled apart from its request: as an event loop shuts down, asyncio.run cancels every task that
    is left. A cancelled wait for a thread ends at once, although the endpoint goes on, so that the end of the wait
    alone does not say that the endpoint is over. The thread says so itself, through `returned`: a plain Future, which
    is no task, so that nothing cancels it.
    """

    def __init__(self, func: Callable[[], Any], may_start: Callable[[], bool]) -> None:
        self.func = func
        self.may_start = may_start
        self.loop = asyncio.get_running_loop()
        self.guard = threading.Lock()
        self.state = 'waiting'  # for its thread; then 'started', or 'dropped'
        self.returned: asyncio.Future[None] = self.loop.create_future()
        self.result: Any = None
        self.error: BaseException | None = None

    def drop(self) -> bool:
        """Makes sure that the endpoint never starts. Returns False if its thread has started it already."""
        with self.guard:
            if self.state == 'waiting':
                self.state = 'dropped'
            return self.state == 'dropped'

    def _run(self) -> None:
        """Called in the worker thread. Keeps what the endpoint returns or raises for `run`, and raises it as well."""
        with self.guard:
            if self.state == 'dropped':
                raise asyncio.CancelledError
            if not self.may_start():
                raise _LeaseLostBeforeStart
            self.state = 'started'
        try:
            self.result = self.func()
        except BaseException as exc:
            self.error = exc
            raise
        finally:
            try:
                self.loop.call_soon_threadsafe(self.returned.set_result, None)
            except RuntimeError:  # the event loop is closed: there is no request left to take it
                result, self.result, self.error = self.result, None, None
                _dispose(result)

    async def run(self) -> tuple[Any, BaseException | None]:
        """
        Runs the endpoint in the threadpool, awaits what it returns if that is awaitable, and returns the result and
        None. An exception, whatever it is, is raised as anyio and the event loop pass it on: a KeyboardInterrupt or a
        SystemExit ends the event loop.

        Meant for a task of its own. If that task is cancelled once the endpoint has started, it waits on until the
        endpoint is over, and then returns what the thread kept: its result and None, or None and the exception it
        raised. That one is not raised, since asyncio.run would report it as unhandled, for a task that it cancelled. An
        awaitable that the endpoint returns then is not awaited, as if the cancellation had interrupted the endpoint
        there: asyncio.run, which cancels a task once, would not stop that work any more. A coroutine is closed, a Task
        or a Future is left to whoever runs it (see _dispose), and the cancellation is raised. One that arrives while
        the awaitable is awaited interrupts it, as it does an async endpoint.
        """
        try:
            try:
                await _call_endpoint(self._run, False, (), {})
            except asyncio.CancelledError as exc:
                if self.drop() or self.error is exc:  # it never started, or it raised this one itself
                    raise
                await _wait_shielded(self.returned)
                error = self.error
                if isinstance(error, StopIteration):  # which no coroutine can raise: anyio converts it the same way
                    error = RuntimeError('coroutine raised StopIteration')
                    error.__cause__ = self.error
                if error is not None:
                    return None, error
                if inspect.isawaitable(self.result):
                    _dispose(self.result)
                    raise
                return self.result, None
            result, self.result = self.result, None
            return await _maybe_await(result), None
        finally:
            self.result = self.error = None  # the traceback of an exception holds this object


async def _call_endpoint_to_completion(
    func: Callable,
    is_async: bool,
    args: tuple,
    kwargs: dict[str, Any],
    may_start: Callable[[], bool],
    *,
    on_cancelled: Callable[[], None] | None = None,
) -> tuple[Any, BaseException | None]:
    """
    Calls the endpoint like _call_endpoint, but only while `may_start()` holds when it starts, and does not let a
    cancellation abandon a plain-function endpoint that is already running.

    A plain-function endpoint may wait for a worker thread for a long time (all threads busy) after the request
    confirmed its lease. `may_start()` is therefore checked in the worker thread, right before the endpoint is
    called: if it is false (the lease was lost meanwhile), the endpoint is not called and _LeaseLostBeforeStart is
    raised. An async endpoint starts on the event loop right after the check.

    A worker thread cannot be interrupted: cancelling the call would only stop waiting for it, and the endpoint
    would keep running while its request gives up the idempotency key. So once the endpoint has started in its
    thread, a cancellation is noted and the call is waited for (see _wait_shielded), and so it is if the task of the
    call is cancelled too, as asyncio.run does when the event loop shuts down (see _ThreadRun). A cancellation that
    arrives before the thread starts (e.g. while it waits for a free worker) cancels the call as usual, and the
    endpoint never runs.

    Returns the endpoint's result and the cancellation that the request received while the endpoint ran to its end,
    or None: for a plain-function endpoint, the first cancellation received after its thread started; for either
    kind, one that an anyio cancel scope has pending when the endpoint returns (see _take_pending_cancellation). The
    caller re-raises it, the same exception, once it has dealt with the result: anyio only lets the cancel scope it
    came from catch its own CancelledError, so a new one would not end there (no 504 from a timeout middleware). If
    the endpoint raised after such a cancellation, even a CancelledError of its own, the cancellation is raised from
    its exception.

    `on_cancelled`, if given, is called on the event loop the moment the request is cancelled while a plain-function
    endpoint runs in its thread, before the endpoint returns; a cancellation found pending once it returned does not
    call it, and is returned (or raised) as above.
    """
    if is_async:
        if not may_start():
            raise _LeaseLostBeforeStart
        result = await _call_endpoint(func, is_async, args, kwargs)
        return result, await _take_pending_cancellation()

    # Not functools.partial, for which an argument may be functools.Placeholder (Python 3.14) instead of a value.
    run = _ThreadRun(lambda: func(*args, **kwargs), may_start)
    call = asyncio.ensure_future(run.run())
    cancellation: BaseException | None
    try:
        await asyncio.wait({call})
    except asyncio.CancelledError as exc:
        if run.drop():
            call.cancel()
            raise
        cancellation = exc
        if on_cancelled is not None:
            on_cancelled()
        await _wait_shielded(call)  # a later cancellation adds nothing: this one is re-raised
    else:
        # anyio does not cancel a task whose wait is already over: a cancel scope cancelled just as the endpoint
        # returned reaches the request only at its next await.
        cancellation = await _take_pending_cancellation()
    return _outcome(call, cancellation)


def _outcome(
    call: asyncio.Future[tuple[Any, BaseException | None]], cancellation: BaseException | None
) -> tuple[Any, BaseException | None]:
    """
    Returns the result of the finished endpoint `call` (see _ThreadRun.run) and the request's `cancellation`, or None.
    If the endpoint raised, raises its exception as it is, or, after a cancellation, the cancellation from it: also if
    the endpoint raised a CancelledError of its own in its thread, which would otherwise replace the request's
    cancellation.
    """
    error: BaseException | None
    try:
        result, error = call.result()
    except BaseException as caught:
        if cancellation is None:
            raise
        error = caught
    if error is None:
        return result, cancellation
    raise error if cancellation is None else _from(cancellation, error)


def _from(cancellation: BaseException, error: BaseException) -> BaseException:
    """
    Returns `cancellation` with `error` as its cause, to be raised outside the except clause that caught `error`.
    Raised inside it, it would also get `error` as its context, and anyio follows the CancelledErrors of that chain, not
    the cause, to tell whether a CancelledError is the cancellation of one of its cancel scopes: a CancelledError that
    the endpoint raised itself would then decide it.
    """
    cancellation.__cause__ = error
    cancellation.__suppress_context__ = True  # as `raise ... from` does
    return cancellation


async def _get_cached_response(
    storage_backend: StorageBackend | AsyncStorageBackend, cache_key: str, req_signature: str | None, validate: bool
) -> Response | None:
    """
    Internal helper to get cache and validate signature.
    Returns the replayed Response if valid cache exists, else None.
    """
    cached = await _call_backend(storage_backend, 'get', cache_key)
    if cached is None:  # only None is a miss: a record of another format, even {}, is refused below, never run again
        return None

    if validate and cached.get('request_signature') != req_signature:
        raise ConflictRequestException()

    response = load_response(cached)
    response.headers['X-Idempotency-Status'] = 'hit'
    return response


def _storage_key(method: str, path: str, idempotency_key: str, *, scope: str | None = None) -> str:
    """
    Builds the backend key for a request from its HTTP method, path and Idempotency-Key, and its scope if it has one.

    The parts are JSON-encoded as a list (unambiguous, unlike joining them with ':') and hashed,
    so the key has a fixed length and client-supplied values cannot collide across routes or methods.

    Without a scope the list has three items, exactly as in idemptx 0.3.0, so that keys stored before key_scope existed
    are still found. With a scope it has four, so a scoped key never equals an unscoped one. The fourth item is the
    scope's own; nothing else may ever be put there. The scope must be valid Unicode (see _key_scope_problem): JSON
    escapes a lone surrogate the same way as part of a pair, so two different strings could otherwise encode alike.
    """
    parts = [method.upper(), path, idempotency_key]
    if scope is not None:
        parts.append(scope)
    material = json.dumps(parts)
    return hashlib.sha256(material.encode()).hexdigest()


def _key_scope_problem(scope: object) -> str | None:
    """Returns what is wrong with a value returned by key_scope, as a fixed category, or None if it is a valid scope."""
    # The actual type, never isinstance(): an object can claim to be a str through __class__ (Mock(spec=str), say), or
    # make __class__ raise.
    if not issubclass(type(scope), str):
        return 'wrong type'
    # The methods of str itself, not those a subclass may override.
    if not str.strip(cast(str, scope)):
        return 'empty'
    try:
        str.encode(cast(str, scope), 'utf-8')
    except UnicodeEncodeError:
        return 'invalid unicode'
    return None


_KEY_SCOPE_FAILED = (
    'key_scope did not return a valid scope for this request, so it was not processed; '
    'idemptx logged the reason as an error.'
)
# What the error that _resolve_key_scope logs says the request did not do: @coalesce, which takes no lock, says its own.
_KEY_SCOPE_BEFORE = 'it took the lock or ran the endpoint'


async def _resolve_key_scope(
    key_scope: KeyScope, is_async: bool, name: str, request: Request, *, before: str = _KEY_SCOPE_BEFORE
) -> str:
    """
    Calls key_scope(request) once and returns the scope, as a plain str, if it is valid.

    A coroutine function runs on the event loop. A plain function runs in a worker thread, under a limiter of its own
    (see _run_key_scope_in_thread). A returned awaitable (a coroutine or a Future returned by a plain function, say) is
    awaited once (see _await_once). Once the call and the awaitable have returned, and before anything else is done with
    what they gave, a cancel scope's cancellation that shielded work held back, such as a worker thread that key_scope
    or what it returned waited for, is taken; then the request yields to the event loop once: a native Task.cancel() is
    delivered only at an await that suspends, and key_scope may have run to its end without one since the server asked
    for it (key_scope may even ask for it itself), as may the backend calls that come next. Either cancellation is
    raised instead of what key_scope gave, without key_scope's exception, which may hold user data; nothing is logged
    then. What key_scope returned and the request does not use is disposed of (see _dispose). Either way, nothing has
    been read or locked yet: there is nothing to store or give back.

    An HTTPException that key_scope, or what it returned, raises is passed on: the application raised it to answer the
    request with it. One that waiting for a Future that key_scope returned raises is not (see _WaitFailed). If
    key_scope raises anything else, or its result is not a non-blank str that can be encoded as UTF-8, one error is
    logged and RuntimeError is raised with a fixed message, outside the except clause and without the original
    exception, so that neither the scope nor the exception's message or traceback (which may hold user data) reaches
    idemptx's log or the RuntimeError. The log line holds the function's name (`name`), the route's path template, a
    fixed category ('raised', or what is wrong with the result) and the name of the actual type of the exception or the
    result, and ends with what the request was answered before (`before`, a fixed phrase that is part of the logged
    format, not one of its arguments: with the default, the line and its format are those of idemptx 0.4.0). The result
    is checked from its actual type alone: whatever it overrides, `__class__` included, the request fails the same way.
    """
    scope, problem, type_name = await _call_and_check(key_scope, is_async, request, _key_scope_problem)
    if problem is None:
        return cast(str, scope)
    logger.error(
        'key_scope %s failed for %s %s: %s (%s). The request was answered with an error before ' + before + '.',
        name,
        request.method,
        _route_template(request),
        problem,
        type_name,
    )
    raise RuntimeError(_KEY_SCOPE_FAILED) from None


async def _call_and_check(
    func: KeyScope, is_async: bool, request: Request, problem_of: Callable[[object], str | None]
) -> tuple[str | None, str | None, str]:
    """
    Calls func(request) once (see _call_key_scope) and checks what it gave, for _resolve_key_scope and for the key_func
    of @coalesce, in this order: a cancel scope's cancellation that the call or what it returned held back is taken, the
    request yields once, and either cancellation is raised instead of what func gave, which is disposed of (see
    _dispose); an HTTPException that func, or what it returned, raised is passed on. The result is checked separately,
    with `problem_of`, so that an exception reported by _call_key_scope, other than an HTTPException passed through
    above, is classified as 'raised' even if result validation could raise the same exception.

    Returns the result, as a plain str whatever a subclass of str overrides, or None if `problem_of` takes None as
    valid, with None as the problem; otherwise None, what is wrong ('raised', what `problem_of` says, or 'invalid
    result' if it raises) and the name of the actual type of the exception or of the result, which is disposed of. The
    caller logs it and fails the request.
    """
    result, error = await _call_key_scope(func, is_async, request)
    cancellation = await _take_pending_cancellation()  # a cancel scope's, which it delivers here once it is cancelled
    if cancellation is not None:
        _dispose(result)
        raise cancellation
    try:
        await checkpoint()  # yields, even when nothing cancelled the request: a Task.cancel() is delivered there
    except asyncio.CancelledError:
        _dispose(result)
        raise
    if error is not None:
        error_cls = type(error)
        if issubclass(error_cls, StarletteHTTPException):
            raise error
        type_name = cast(_WaitFailed, error).type_name if error_cls is _WaitFailed else _type_name(error)
        return None, 'raised', type_name
    type_name = _type_name(result)
    try:
        problem = problem_of(result)
        if problem is None:
            return (None if result is None else str.__str__(cast(str, result))), None, type_name
    except Exception:
        problem = 'invalid result'
    _dispose(result)
    return None, problem, type_name


async def _call_key_scope(key_scope: KeyScope, is_async: bool, request: Request) -> tuple[object, BaseException | None]:
    """
    Calls key_scope(request), and awaits what it returns once if that is awaitable (see _await_once), but only if the
    request is still not cancelled by then: a coroutine that has not started is then closed instead (see _dispose).
    Returns the result and None, or None and the exception that the call or the awaitable raised. A Future of another
    event loop is not awaited, which could only fail or never end: it is returned as the result, of the wrong type. A
    cancellation propagates.
    """
    try:
        result: object = key_scope(request) if is_async else await _run_key_scope_in_thread(partial(key_scope, request))
    except Exception as exc:
        return None, exc
    if not _is_awaitable(result) or _of_another_loop(result):
        return result, None
    cancellation = await _take_pending_cancellation()
    if cancellation is not None:
        _dispose(result)
        raise cancellation
    return await _await_once(result)


def _type_name(value: object) -> str:
    """The name of the actual type of value, read from the type itself, which neither the value nor a metaclass sets."""
    try:
        return str.__str__(type.__dict__['__name__'].__get__(type(value)))
    except Exception:
        return '<unknown>'


def _route_template(request: Request) -> str:
    """
    The path template of the route a request matched (`/users/{user_id}/payments`), for log messages, or '<unknown>'
    when the request did not come through a route.

    Only the route's own template: never the path or anything taken from it, whose parameters may hold personal data.
    That includes `root_path`, to which Starlette appends the part of the path that a Mount matched, its parameters'
    actual values included: under `app.mount('/tenants/{tenant}', ...)`, it holds the tenant's actual name.
    """
    path = getattr(request.scope.get('route'), 'path', None)
    return path if isinstance(path, str) else '<unknown>'


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, numbers.Real) and not isinstance(value, bool) and math.isfinite(value)


def _validate_options(key_ttl: Any, lock_ttl: Any, wait_timeout: Any, on_cache_error: Any) -> None:
    for name, value in (('key_ttl', key_ttl), ('lock_ttl', lock_ttl)):
        if not _is_finite_number(value) or value <= 0:
            raise ValueError(f'{name} must be a finite number > 0, got {value!r}')
    if not _is_finite_number(wait_timeout) or wait_timeout < 0:
        raise ValueError(f'wait_timeout must be a finite number >= 0, got {wait_timeout!r}')
    if on_cache_error not in _ON_CACHE_ERROR_CHOICES:
        raise ValueError(f'on_cache_error must be one of {_ON_CACHE_ERROR_CHOICES}, got {on_cache_error!r}')


async def _run_cleanup(cleanup: Callable[[], Coroutine[Any, Any, object]], leaving_with: BaseException | None) -> None:
    """
    Runs lock cleanup on the way out of a request, even if the request is cancelled meanwhile, then lets the request's
    cancellation go on. `cleanup()` makes the coroutine that does it, and is called in the first step of the task that
    runs it: one that never starts leaves no coroutine behind. `leaving_with` is the exception that the request is
    leaving with, or None.

    The cleanup runs in a task of its own, which the request waits for for at most _CLEANUP_TIMEOUT seconds (see
    _wait_shielded): if it has not finished by then, the request stops waiting for it (see _abandon: a release or hold
    that has not started by then never does) and logs that, and a lock still held expires after lock_ttl. An error of
    the cleanup is logged, not raised.

    A cancellation of the request does not reach that task, but asyncio.run cancels every task as the event loop shuts
    down, so it may interrupt the cleanup together with the request. If the request is cancelled while it waits, and the
    cleanup ended as cancelled, the request retries it at most once, within what is left of the same time limit; if the
    retry ends as cancelled too, or no time is left for one, this is logged. It does not matter who ended the cleanup: a
    backend that raises CancelledError itself, while the request is cancelled, is called again too. Both attempts use
    the same token, so neither can release or extend another owner's lock. A second successful renewal extends the same
    owner's lease from the time of that renewal.

    If the request is leaving with a cancellation, that one goes on, the same exception: a cancellation that arrives
    during the cleanup would only replace it, and is dropped (the task stays cancelled either way, see
    Task.cancelling()). Otherwise the first cancellation that arrived during the cleanup is raised; if none did, but
    an anyio cancel scope was cancelled meanwhile, its cancellation is taken and raised (see
    _take_pending_cancellation): the request might otherwise send its response without reaching another await at
    which anyio delivers it, so a timeout middleware would not know that its scope caught it.
    """
    deadline = time.monotonic() + _CLEANUP_TIMEOUT
    cancellation, interrupted = await _try_cleanup(cleanup, deadline)
    if interrupted and cancellation is not None:
        if time.monotonic() < deadline:
            _, interrupted = await _try_cleanup(cleanup, deadline)  # a later cancellation adds nothing to the first
        if interrupted:
            logger.warning(
                'Idempotency lock cleanup was cancelled before it finished; a lock still held expires after lock_ttl.'
            )
    if isinstance(leaving_with, asyncio.CancelledError):
        return
    if cancellation is None:
        cancellation = await _take_pending_cancellation()
    if cancellation is not None:
        raise cancellation


async def _try_cleanup(
    cleanup: Callable[[], Coroutine[Any, Any, object]], deadline: float
) -> tuple[BaseException | None, bool]:
    """
    Runs lock cleanup once, for _run_cleanup, and waits for it until `deadline`. Returns the first cancellation of the
    request that arrived meanwhile, or None, and whether the cleanup ended as cancelled.
    """

    async def logged() -> None:
        try:
            await cleanup()
        except Exception:
            logger.exception(
                'Idempotency lock cleanup failed. If this request still holds the lock, it will expire when its TTL '
                'runs out.'
            )

    cleaning = _Detached(logged())
    cancellation = await _wait_shielded(cleaning.task, deadline - time.monotonic())
    if not cleaning.task.done():
        _abandon(cleaning)
        logger.error(
            'Idempotency lock cleanup did not finish within %.1fs; the request stopped waiting for it, and a lock '
            'still held expires after lock_ttl.',
            _CLEANUP_TIMEOUT,
        )
        return cancellation, False
    return cancellation, cleaning.task.cancelled()


async def _release_lock(storage_backend: StorageBackend | AsyncStorageBackend, key: str, token: str) -> bool | None:
    """
    Releases the lock, logging instead of raising if the backend fails.

    Returns whether the lock was held by `token` and released, or None if the backend call failed.
    """
    try:
        return bool(await _call_backend(storage_backend, 'release_lock', key, token=token))
    except Exception:
        logger.exception(
            'Failed to release idempotency lock %s. If this request still holds it, it will expire when its TTL runs '
            'out.',
            key,
        )
        return None


async def _replay_or_acquire_lock(
    lease: '_Lease',
    req_signature: str | None,
    validate: bool,
    timeout: float,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = asyncio.sleep,
    reclaim: bool = False,
) -> Response | None:
    """
    Returns the cached response for the key of `lease`, or acquires its lock with the lease's token, and then renews the
    lease from the clock() time at which the successful acquire was sent.

    While another request holds the lock, keeps polling every _WAIT_POLL_INTERVAL seconds for up to `timeout` seconds:
    each round checks the cache, then retries the lock, so a holder that fails or releases without caching hands over to
    this request instead of leaving it waiting. The deadline is measured with a monotonic clock and includes the time
    spent in backend calls.

    The first round always tries the lock, even with timeout=0. Later rounds only try it while the
    deadline has not passed, also when the cache lookup itself used up the remaining time; once it has
    passed, the round can still replay a cached response but never claims the lock. An acquire sent
    before the deadline is honoured even if its reply arrives after it, since the lock is then ours.

    `reclaim=True` is for a request that already claimed the key once and lost its lease before its endpoint
    started: its first round gets no exemption from the deadline either, so a request never takes the lock
    after its wait deadline, however often it has to claim the key again.

    Returns:
        The cached response if one exists (or appears while waiting), else None once the lock is held.

    Raises:
        RequestInProgressException: if the lock is still held by someone else when the deadline passes.
        ConflictRequestException: if a cached response exists for a different request signature.
    """
    storage_backend, cache_key = lease.storage_backend, lease.key
    deadline = clock() + timeout
    first_round = not reclaim
    while True:
        cached_response = await _get_cached_response(storage_backend, cache_key, req_signature, validate=validate)
        if cached_response:
            return cached_response

        if not first_round and clock() >= deadline:
            raise RequestInProgressException()
        first_round = False

        sent_at = clock()
        try:
            acquired = await _call_backend(storage_backend, 'acquire_lock', cache_key, ttl=lease.ttl, token=lease.token)
        except (Exception, asyncio.CancelledError) as error:
            # The lock may have been granted although we never heard back: the request was cancelled, or the call
            # failed after the backend took the lock (e.g. the connection broke before the reply arrived). Give it
            # back instead of blocking the key until lock_ttl; releasing with our own token is harmless if it was
            # not granted, and a failed release is only logged, so the original error propagates.
            await _run_cleanup(partial(_release_lock, storage_backend, cache_key, lease.token), error)
            raise
        if acquired:
            lease.renewed(sent_at)
            return None

        remaining = deadline - clock()
        if remaining <= 0:
            raise RequestInProgressException()
        await sleep(min(_WAIT_POLL_INTERVAL, remaining))


class _Lease:
    """
    This request's hold on the lock, managed from the moment it is acquired until it is released.

    The lock is trusted until `sent_at + ttl - margin`, where sent_at is when the last successful acquire
    or refresh was sent: the backend cannot have set an earlier expiry than that. The margin (ttl / 10)
    covers clock drift between this process and the backend. The lease is lost for good as soon as a
    refresh reports that the lock is gone or belongs to another request.
    """

    def __init__(
        self,
        storage_backend: StorageBackend | AsyncStorageBackend,
        key: str,
        ttl: float,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.storage_backend = storage_backend
        self.key = key
        self.ttl = ttl
        self.token = uuid.uuid4().hex
        self.lost = False
        # Set once the request settles the lock, so that its heartbeat stops even if a backend call swallows the
        # cancellation that stops it.
        self.settled = False
        self._clock = clock
        self._margin = ttl * _LEASE_SAFETY_FRACTION
        self._valid_until = -math.inf
        self._next_beat = -math.inf

    def renewed(self, sent_at: float) -> None:
        """Records a successful acquire or refresh that was sent at `sent_at`."""
        self._valid_until = max(self._valid_until, sent_at + self.ttl - self._margin)

    @property
    def valid(self) -> bool:
        return not self.lost and self._clock() < self._valid_until

    def schedule_beat(self) -> None:
        """Makes the next refresh of the heartbeat due lock_ttl / _HEARTBEAT_DIVISOR seconds from now."""
        self._next_beat = self._clock() + self.ttl / _HEARTBEAT_DIVISOR

    async def beat_due(self) -> None:
        """Waits until the next refresh of the heartbeat is due (see _keep_lock_alive)."""
        await asyncio.sleep(max(0.0, self._next_beat - self._clock()))

    async def refresh(self) -> bool:
        """Extends the lock if this request still owns it; marks the lease lost otherwise."""
        sent_at = self._clock()
        if await _call_backend(self.storage_backend, 'refresh_lock', self.key, ttl=self.ttl, token=self.token):
            self.renewed(sent_at)
            return True
        self.lost = True
        return False

    async def confirm(self) -> bool:
        """Checks with the backend that the lock is still ours and that the lease has not run out locally."""
        return await self.refresh() and self.valid

    async def release(self) -> None:
        """Releases the lock without letting a backend failure replace the handler's result or exception."""
        if await _release_lock(self.storage_backend, self.key, self.token) is False:
            logger.warning(
                'Could not confirm the release of idempotency lock %s: the backend found no lock held by this '
                'request. It may have been released already (e.g. by a command retried after its reply was lost), '
                'have expired, or be held by another request.',
                self.key,
            )

    async def hold(self) -> None:
        """
        Keeps the lock for a full lock_ttl from now instead of releasing it, so retries get
        RequestInProgressException rather than running the handler again.
        """
        try:
            held = await self.refresh()
        except Exception:
            logger.exception(
                'Failed to extend idempotency lock %s. If this request still holds it, it will expire when its TTL '
                'runs out.',
                self.key,
            )
            return
        if not held:
            logger.warning(
                'Could not hold idempotency lock %s: it is no longer held by this request, '
                'so a retry may run the handler again.',
                self.key,
            )


async def _keep_lock_alive(lease: _Lease) -> None:
    """
    Refreshes the lease every lock_ttl / 3 seconds, so a request keeps the lock for as long as it works on it.

    Runs until cancelled, or until the request settles the lock. A refresh error is logged and retried on the next
    beat (the lease keeps its last known expiry); a refresh that finds the lock gone marks the lease lost and stops
    the heartbeat.

    When the next refresh is due is kept in the lease, so that a heartbeat that takes over from this one (see
    _Heartbeat) goes on where it stopped. A refresh that is cancelled before its reply arrived counts as one that
    failed, whoever cancelled it, the backend itself included: its outcome is unknown, it is logged, and the next one is
    due lock_ttl / 3 seconds after it was sent.
    """
    interval = lease.ttl / _HEARTBEAT_DIVISOR
    while not lease.settled:  # a refresh may swallow the cancellation that stops the heartbeat
        await lease.beat_due()
        lease.schedule_beat()
        try:
            renewed = await lease.refresh()
        except asyncio.CancelledError:
            if not lease.settled:
                logger.warning(
                    'Refreshing idempotency lock %s was cancelled, so the lock may or may not have been refreshed; '
                    'retrying %.3fs after it was sent.',
                    lease.key,
                    interval,
                )
            raise
        except Exception:
            logger.exception('Failed to refresh idempotency lock %s; retrying in %.3fs.', lease.key, interval)
            lease.schedule_beat()
            continue
        lease.schedule_beat()
        if not renewed:
            logger.error(
                'Lost idempotency lock %s before the request finished; '
                'another request with the same key may be running concurrently.',
                lease.key,
            )
            return


class _Heartbeat:
    """
    Keeps a lease alive (see _keep_lock_alive) until its request stops it or it finds the lock lost, even if somebody
    else cancels its task, as asyncio.run does with every task when the event loop shuts down, while the request still
    waits for a plain-function endpoint in its worker thread, or an async one still cleans up.

    The cancelled task ends, and another takes over, from its done callback, which runs even if the task was cancelled
    before its first step. A task that ignored the cancellation instead would keep asyncio.run, which waits for the
    tasks that it cancelled, waiting until somebody settled the lease. The task that takes over is not one of those:
    only its request waits for it, once it has stopped it (see _settle_lock), within the time limit of _run_cleanup. If
    an async backend does not give in to the cancellation of a refresh by then, the event loop may close while that task
    is still pending: it never runs again, so it refreshes nothing, but it stays referenced (see _keep_until_done).
    """

    def __init__(self, lease: _Lease) -> None:
        self.lease = lease
        lease.schedule_beat()  # here, since a task that is cancelled before its first step schedules nothing
        self._start()

    def _start(self) -> None:
        self._work = _Detached(_keep_lock_alive(self.lease), name=f'idemptx-heartbeat:{self.lease.key}')
        self._work.task.add_done_callback(self._ended)

    def _ended(self, task: asyncio.Future[Any]) -> None:
        if task.cancelled() and not self.lease.settled and not self.lease.lost:
            self._start()

    @property
    def task(self) -> asyncio.Task[Any]:
        return self._work.task

    def stop(self) -> None:
        """Stops the task (see _Detached.stop). No other takes over once the lease is settled, which comes first."""
        self._work.stop()


def _settle_lock(
    heartbeat: _Heartbeat | _Detached, lease: _Lease, lock_action: str
) -> Callable[[], Coroutine[Any, Any, None]]:
    """
    Stops the heartbeat, at once, and returns a function that makes the coroutine that does what is left to settle the
    lock (see _finish_settling), for _run_cleanup. The request calls this itself: the task that runs that coroutine may
    be cancelled before its first step, and nothing would then stop a heartbeat that keeps the lock although its request
    is over.

    A refresh of a sync backend that has not started in its worker thread never does (see _Detached.stop). One in
    progress that does not give in to the cancellation keeps the heartbeat waiting for it, but it starts no other (see
    _keep_lock_alive).
    """
    lease.settled = True
    heartbeat.stop()
    return partial(_finish_settling, heartbeat.task, lease, lock_action)


async def _finish_settling(heartbeat: asyncio.Task[Any], lease: _Lease, lock_action: str) -> None:
    """
    Waits for the stopped heartbeat, then releases or holds the lock as `lock_action` says ('none' leaves it). If the
    request stops waiting for this meanwhile (see _run_cleanup), the heartbeat is kept until it ends (see
    _keep_until_done).
    """
    try:
        # asyncio.wait does not re-raise the heartbeat's CancelledError.
        await asyncio.wait({heartbeat})
    finally:
        if not heartbeat.done():
            _keep_until_done(heartbeat)
    if lock_action == 'hold':
        await lease.hold()
    elif lock_action == 'release':
        await lease.release()


async def _commit_response(lease: _Lease, record: dict[str, Any], key_ttl: float) -> None:
    """
    Stores the response record with the backend's commit_result, which releases the lock in the same step, and logs
    what it cannot confirm. Raises if the backend raises.
    """
    if not lease.valid:
        logger.warning(
            'Idempotency lock %s was lost while the handler ran; its response is stored only if no '
            'other request holds the lock and no response is stored for the key.',
            lease.key,
        )
    stored = await _call_backend(
        lease.storage_backend, 'commit_result', lease.key, record, ttl=key_ttl, token=lease.token
    )
    if not stored:
        logger.warning(
            'Could not confirm that the response for %s was stored: the backend found a response already '
            'stored or the key locked by another request, and changed nothing. The stored response may '
            'be this one (e.g. if the command was retried after its reply was lost), or another request '
            'may own the key.',
            lease.key,
        )


class _LockDecision:
    """
    What a request does with its lock when it leaves (see _settle_lock): 'release' it, 'hold' it until lock_ttl, or
    'none' when commit_result already released it (or it belongs to another request by now). It is final once the
    request leaves, so that a store task that the request stopped waiting for cannot change it afterwards.
    """

    def __init__(self) -> None:
        self.action = 'release'
        self.final = False

    def set(self, action: str) -> None:
        if not self.final:
            self.action = action

    def settling(self) -> str:
        """Says, for a log message, what is done with the lock once its request ends."""
        if self.action == 'hold':
            return 'attempting to hold the lock until lock_ttl expires, if this request still holds it'
        return 'attempting to release the lock, if this request still holds it'


async def _store_response(
    result: Any,
    *,
    lease: _Lease,
    lock: _LockDecision,
    render: Callable[[Any], Awaitable[Response]],
    response_capture: ResponseCapture,
    idempotency_key: str,
    req_signature: str | None,
    key_ttl: float,
) -> Response:
    """
    Renders the endpoint's return value `result` into the final Response and stores it with commit_result, deciding
    on the way what `lock` does with the lock: until then, what on_cache_error says (see _run_under_lease). A storage
    error is logged, not raised.

    If the request stopped waiting for this while the response was rendered (see _store_after_cancellation), it has
    dealt with the lock as on_cache_error says, and the response is not stored any more.
    """
    try:
        response = await render(result)
    except Exception:
        # The return value cannot be turned into a response (e.g. it fails response_model validation): there is
        # nothing to store, and the error propagates as the endpoint's would, so the lock is released.
        lock.set('release')
        raise
    if lock.final:
        return response
    response.headers['Idempotency-Key'] = idempotency_key
    if req_signature is not None:
        response.headers['X-Idempotency-Signature'] = req_signature

    # A response that is not cached at all (record is None) releases the lock normally.
    try:
        record = response_capture.capture(response, req_signature)
        if record is None:
            lock.set('release')
        else:
            await _commit_response(lease, record, key_ttl)
            lock.set('none')
    except Exception:
        # The write may have gone through although it raised (e.g. the connection broke before the reply
        # arrived), so this is logged as unconfirmed, and the lock is settled only if it is still ours.
        logger.exception(
            'Could not confirm storing the response for %s: the backend raised, so it may or may not be stored; %s.',
            lease.key,
            lock.settling(),
        )

    response.headers['X-Idempotency-Status'] = 'new'
    return response


async def _store_after_cancellation(
    store: Coroutine[Any, Any, Response], cancellation: BaseException, cache_key: str, lock: _LockDecision
) -> NoReturn:
    """
    Stores the response of an endpoint that ran to its end although its request was cancelled, then re-raises that
    cancellation (the same exception, see _call_endpoint_to_completion).

    `store` renders and stores the response. It runs in a task of its own, which neither this cancellation of the
    request nor a later one interrupts, and which the request waits for for at most _CLEANUP_TIMEOUT seconds (see
    _wait_shielded). If it has not finished by then, the request stops waiting for it (see _abandon) and logs that,
    saying what `lock` does with the lock instead. A write that has not started by then never does (see _store_response
    and _Detached.stop). One that it already sent may still complete, but commit_result checks the lock token: it stores
    the response only while the lock is still this request's, or once the key has neither a lock nor a stored response,
    so it never overwrites the response of a request that took over the key. If `store` raises, whatever it raises, the
    cancellation is raised from its exception.

    Somebody who cancels that task itself interrupts it, as asyncio.run does with every task when the event loop shuts
    down. It is not started again: the lock is treated as on_cache_error says.
    """
    storing = _Detached(store)
    await _wait_shielded(storing.task, _CLEANUP_TIMEOUT)  # a later cancellation adds nothing: this one is re-raised
    if not storing.task.done():
        _abandon(storing)
        logger.error(
            'Could not store the response for %s within %.1fs after its request was cancelled; the request stopped '
            'waiting for it, so it may or may not be stored; %s.',
            cache_key,
            _CLEANUP_TIMEOUT,
            lock.settling(),
        )
        raise cancellation
    try:
        storing.task.result()
    except BaseException as caught:  # also a CancelledError or a TimeoutError of its own
        error = caught
    else:
        raise cancellation
    raise _from(cancellation, error)


async def _run_under_lease(
    lease: _Lease,
    call: Callable[[Callable[[], bool]], Awaitable[tuple[Any, BaseException | None]]],
    *,
    render: Callable[[Any], Awaitable[Response]],
    response_capture: ResponseCapture,
    idempotency_key: str,
    req_signature: str | None,
    validate: bool,
    key_ttl: float,
    on_cache_error: OnCacheError,
) -> Response | None:
    """
    Runs the endpoint while holding `lease` and caches its response.

    `call(may_start)` runs the endpoint, starting it only if `may_start()` (here: the lease is still valid) holds at
    that moment, and raises _LeaseLostBeforeStart otherwise. It returns the endpoint's return value and the
    cancellation that the request received while the endpoint ran to its end anyway, or None (see
    _call_endpoint_to_completion). `render(result)` turns the return value into the final Response.

    The response is stored with the backend's commit_result, which checks the lock token atomically, so a
    request whose lease ran out never overwrites the response of a request that claimed the key after it.

    Responses that are not cached at all (record is None: status code not in cache_status_codes, streaming or
    file response) release the lock normally, as does a return value that cannot be rendered. Otherwise, once the
    endpoint has returned, any way out before its response is confirmed stored, a storage error, a cancellation or
    the request no longer waiting for it, treats the lock as `on_cache_error` says ('hold_lock' keeps it until
    lock_ttl). If a cancellation propagates
    out of an async endpoint, its outcome is unknown and nothing can be stored: the request tries to release its lock
    after the endpoint finishes cleaning up, and a retry may run the endpoint again. A plain-function endpoint cannot be
    interrupted in its worker thread: the request keeps trying to refresh the lock until the endpoint returns, handles
    its response like any other, and only then re-raises the cancellation. So does an async endpoint that returns
    although an anyio cancel scope cancelled its request, which anyio does not deliver inside work it shields, such as
    run_in_threadpool. Such a response is rendered and stored in a task that no further cancellation of the request
    interrupts, which the request waits for for at most _CLEANUP_TIMEOUT seconds (see _store_after_cancellation); if it
    stops waiting, the lock is treated as `on_cache_error` says. Either way, the request waits for at most
    _CLEANUP_TIMEOUT seconds for lock cleanup before propagating the cancellation, even if it is cancelled again
    meanwhile (see _run_cleanup). What is done with the lock is final once the request leaves (see _LockDecision).

    When asyncio.run cancels every task as the event loop shuts down, it cancels the tasks that the request waits for
    too. As long as the event loop runs, the request then still waits for a plain-function endpoint and refreshes the
    lock meanwhile (see _ThreadRun and _Heartbeat), but a store that is interrupted is not started again (see
    _store_after_cancellation), and settling the lock is tried twice at most (see _run_cleanup). The time limits are
    those of the request's own waits. asyncio.run waits for the tasks that it cancelled, and may close the loop with
    tasks started later still pending. Other tasks can delay that, and non-daemon worker threads can delay the exit of
    the process.

    Returns None, without running the endpoint, if the lease turns out to be lost before it could start: when it is
    confirmed with the backend after the cache re-check, or, for a plain-function endpoint, when its worker thread
    starts (the heartbeat may have found the lock gone, or the lease may have run out, while it waited for a thread).
    """
    storage_backend, cache_key = lease.storage_backend, lease.key
    heartbeat = _Heartbeat(lease)
    lock = _LockDecision()
    store = partial(
        _store_response,
        lease=lease,
        lock=lock,
        render=render,
        response_capture=response_capture,
        idempotency_key=idempotency_key,
        req_signature=req_signature,
        key_ttl=key_ttl,
    )
    leaving_with: BaseException | None = None
    try:
        # Another request may have cached its response between our first check and acquiring the lock.
        cached_response = await _get_cached_response(storage_backend, cache_key, req_signature, validate=validate)
        if cached_response:
            return cached_response

        # The lock may have expired while we were acquiring it or checking the cache, and another request
        # may have taken it over: only start the endpoint while the lease is confirmed.
        if not await lease.confirm():
            logger.warning(
                'Idempotency lock %s expired before the handler started; the handler did not run.', cache_key
            )
            return None

        try:
            result, cancellation = await call(lambda: lease.valid)
        except _LeaseLostBeforeStart:
            logger.warning(
                'Idempotency lock %s was lost while the handler waited to start; the handler did not run.', cache_key
            )
            return None
        # From here the endpoint has had its effects: until its response is confirmed stored, any way out (a storage
        # error, a cancellation, or the request no longer waiting for it) treats the lock as on_cache_error says. Set
        # before the task that stores the response is made, which may be cancelled before its first step.
        lock.set('hold' if on_cache_error == 'hold_lock' else 'release')
        if cancellation is None:
            return await store(result)
        await _store_after_cancellation(store(result), cancellation, cache_key, lock)
    except BaseException as error:
        leaving_with = error
        raise
    finally:
        lock.final = True
        await _run_cleanup(_settle_lock(heartbeat, lease, lock.action), leaving_with)


# Set by @coalesce on its wrapper, to what @idempotent right above it needs (see idemptx.coalescing._CoalesceInfo), and
# by @idempotent on its own, so that @coalesce can refuse to be applied above it. A decorator between them is seen
# through what functools.wraps leaves on its wrapper: a copy of both, or `__wrapped__` (see _wrapped_chain); a method
# bound from a wrapper, through the function it binds (see _own_attribute).
_COALESCE_MARKER = '__idemptx_coalesce__'
_IDEMPOTENT_MARKER = '__idemptx_idempotent__'
_STACKING = '@app.get(...), then @idempotent(..., required=False), then @coalesce(...), then the async def endpoint'
# How many functions _wrapped_chain looks at: the one a decorator is applied to and those that it wraps.
_MAX_WRAPPED = 64


def _own_attribute(func: object, name: str) -> Any:
    """
    The attribute `name` that `func` holds itself, in its __dict__, or None: never one that a class computes, such as
    any attribute of a Mock. A bound method (a types.MethodType, exactly) holds none itself: Python reads them on the
    function it binds, its `__func__`, and so they are read here, through the slot of types.MethodType. The __dict__ is
    read as _own_dict reads it, without running code of the application.
    """
    kind = type(func)  # not isinstance, which reads __class__, as a Mock with a spec answers it
    while kind is types.MethodType:
        func = _METHOD_FUNCTION.__get__(func)
        kind = type(func)
    own = _own_dict(func)
    value = _MISSING if own is None else _entry(own, name)
    return None if value is _MISSING else value


def _wrapped_chain(func: object) -> list[object]:
    """
    `func`, then the function that its `__wrapped__` names, as functools.wraps sets it, then the one that this one's
    names, and so on: each read as _own_attribute reads it (a bound method's on the function it binds, while the method
    itself stands in the chain), each once, at most _MAX_WRAPPED in all.
    """
    chain = [func]
    while len(chain) < _MAX_WRAPPED:
        below = _own_attribute(chain[-1], '__wrapped__')
        if below is None or any(below is seen for seen in chain):
            break
        chain.append(below)
    return chain


def _coalesce_below(func: object) -> Any:
    """What the @coalesce that `func` is, or that a decorator `func` is wraps, set on its wrapper, or None."""
    for below in _wrapped_chain(func):
        info = _own_attribute(below, _COALESCE_MARKER)
        if info is not None:
            return info
    return None


def _endpoint_below(func: Callable[..., Any], info: Any, required: bool) -> Callable[..., Any]:
    """
    For @idempotent applied to `func`, a @coalesce wrapper (`info` is what it set): the endpoint that @coalesce wraps,
    called without it, which @idempotent runs for a request with an Idempotency-Key. Such a request never goes through
    @coalesce, and @idempotent stores and replays the endpoint's own result, as without @coalesce. Nothing that
    @coalesce set is changed: the same @coalesce wrapper may serve another route by itself.
    """
    kind = type(func)
    if kind is types.MethodType:  # bound from a @coalesce wrapper, or from what wraps one
        raise TypeError(
            '@idempotent cannot be applied to a method bound from @coalesce: it would call the endpoint without the '
            'object the method is bound to. Apply both decorators in the class, or both to the bound method: '
            f'{_STACKING}.'
        )
    if info.wrapper is not func:  # a copy of what @coalesce set, or one that a __wrapped__ leads to
        raise TypeError(
            f'@idempotent must be applied right above @coalesce, with no decorator between them: {_STACKING}.'
        )
    if not info.endpoint_is_async:
        raise TypeError(
            '@idempotent above @coalesce supports only an async def endpoint: with a plain def endpoint, a cancelled '
            'request could give up its Idempotency-Key while the endpoint still runs in its thread.'
        )
    if required:
        logger.warning(
            '@idempotent(required=True) is applied above @coalesce on %s.%s: every request without an Idempotency-Key '
            'is refused, so @coalesce never coalesces any. Pass required=False.',
            func.__module__,
            func.__qualname__,
        )
    call_raw = info.call_raw

    async def endpoint(*args: Any, **kwargs: Any) -> Any:
        return await call_raw(args, kwargs)

    return endpoint


# For type checkers: the decorated function returns a Response, unless required=False lets a request without an
# Idempotency-Key through to the endpoint, whose own return value it then returns. Keep the parameters of both
# overloads in step with the implementation's, whose defaults and descriptions are the reference.
@overload
def idempotent(
    storage_backend: StorageBackend | AsyncStorageBackend,
    key_ttl: float = ...,
    required: Literal[True] = ...,
    wait_timeout: float = ...,
    validate_signature: bool = ...,
    signature_headers: Sequence[str] = ...,
    cache_status_codes: Container[int] = ...,
    lock_ttl: float = ...,
    on_cache_error: OnCacheError = ...,
    *,
    key_scope: KeyScope | None = ...,
) -> Callable[[Callable[_P, Any]], Callable[_P, Coroutine[Any, Any, Response]]]: ...


@overload
def idempotent(
    storage_backend: StorageBackend | AsyncStorageBackend,
    key_ttl: float = ...,
    required: bool = ...,
    wait_timeout: float = ...,
    validate_signature: bool = ...,
    signature_headers: Sequence[str] = ...,
    cache_status_codes: Container[int] = ...,
    lock_ttl: float = ...,
    on_cache_error: OnCacheError = ...,
    *,
    key_scope: KeyScope | None = ...,
) -> Callable[[Callable[_P, Any]], Callable[_P, Coroutine[Any, Any, Any]]]: ...


def idempotent(
    storage_backend: Annotated[
        StorageBackend | AsyncStorageBackend, 'Implements the idempotency storage logic (e.g., RedisBackend)'
    ],
    key_ttl: Annotated[
        float, 'How long a response stays cached for replay, in seconds (> 0). Default: 3600 (1 hour).'
    ] = 3600,
    required: Annotated[bool, 'Whether Idempotency-Key header is required'] = True,
    wait_timeout: Annotated[
        float,
        'Maximum time (in seconds, >= 0) to wait for an in-flight request with the same key: '
        'replays its response if it gets cached, or takes over the lock if it is released. '
        'Set to 0 to fail immediately with RequestInProgressException.',
    ] = 0,
    validate_signature: Annotated[bool, 'Whether to validate request signature against cached one'] = True,
    signature_headers: Annotated[
        Sequence[str], 'Request headers (case-insensitive) included in the request signature'
    ] = DEFAULT_SIGNATURE_HEADERS,
    cache_status_codes: Annotated[
        Container[int], 'Status codes whose responses are cached and replayed (default: everything but 5xx)'
    ] = DEFAULT_CACHE_STATUS_CODES,
    lock_ttl: Annotated[
        float,
        'Lifetime of the processing lock, in seconds (> 0). The lock is refreshed every lock_ttl / 3 seconds '
        'while the handler runs, so lock_ttl only bounds how long a crashed or stalled holder blocks the key.',
    ] = 30,
    on_cache_error: Annotated[
        OnCacheError,
        "What to do when storing the response fails after the handler succeeded. 'hold_lock' (default): "
        'keep the lock until lock_ttl expires, so retries in that window get RequestInProgressException '
        "instead of running the handler again. 'release_lock': release it immediately (fail-open; retries re-run "
        'the handler). Either way the response is returned and the error is logged with its traceback. '
        'Responses that are not cached at all (see cache_status_codes; streaming and file responses) release '
        'the lock normally.',
    ] = 'hold_lock',
    *,
    key_scope: Annotated[
        KeyScope | None,
        'Keyword-only. A function that takes the Request as its only parameter and returns the scope of a request '
        'with an Idempotency-Key: a string derived from an identity the application has already authenticated (e.g. '
        'a user or tenant ID that a dependency put in request.state). Requests with different scopes never share a '
        'lock or a cached response. A coroutine function runs on the event loop, a plain function in a worker thread. '
        'An HTTPException it raises is passed on; if it raises anything else, or returns anything but a str that is '
        'not blank and can be encoded as UTF-8, the request fails with a 500. Either way the backend and the endpoint '
        'are not called. Default: None, no scope: keys are computed as in idemptx 0.3.0.',
    ] = None,
) -> Callable[[Callable[_P, Any]], Callable[_P, Coroutine[Any, Any, Any]]]:
    """
    FastAPI decorator that provides idempotency support.

    The decorated function is a coroutine function with the endpoint's parameters, whether the endpoint is
    ``async def`` or plain ``def``. It returns the ``Response`` sent to the client, rendered from the endpoint's
    return value the way FastAPI does it, except with ``required=False`` for a request without an
    ``Idempotency-Key``: the endpoint's own return value is then passed through to FastAPI.

    A request is stored under its HTTP method, path and ``Idempotency-Key``, and with ``key_scope`` also under the
    scope that ``key_scope(request)`` returns (see ``KeyScope``), so that two users or tenants who send the same key
    each run the endpoint and get their own response. ``key_scope`` is called once per request that has an
    ``Idempotency-Key``, after the check for a missing key and before the request signature is computed. The key is the
    value of the request's first ``Idempotency-Key`` line, and the signature has the value of each line of the headers
    in ``signature_headers``, whatever the case of their names. Without ``key_scope``, the storage key of a method,
    path and key is byte for byte that of idemptx 0.3.0. idemptx 0.3.x and 0.4.0 found these headers under lowercase
    names only: after an upgrade from them, a request whose header names are all lowercase keeps its key and signature,
    and finds the responses and locks stored before, but one with a name in another case may not (see the changelog).

    Applied right above ``@coalesce(...)``, over an ``async def`` endpoint, a request with an ``Idempotency-Key`` runs
    the endpoint itself, without ``@coalesce``, and one without a key goes to ``@coalesce`` (with ``required=False``;
    ``required=True`` refuses it, and logs a warning when applied). A decorator between them is seen if its wrapper
    names the function it wraps as ``__wrapped__``, as ``functools.wraps`` does, or holds a copy of its attributes; a
    method bound from a wrapper (``obj.method``) is seen through the function it binds.

    Raises:
        TypeError: at decoration time if signature_headers is a string, or if key_scope is not None and not a function
            that takes the request as its only parameter: ``Depends(...)`` or ``Security(...)``, a class, an object that
            is not callable, or a callable that the request cannot be passed to by position, or that has another
            parameter (``*args``, ``**kwargs`` and those that a ``functools.partial`` binds aside, as long as it leaves
            one position, for the request: by keyword, or by position those before the request and, on Python 3.14 and
            later, those after a ``functools.Placeholder`` that holds its place), whatever its default or annotation, so
            that a FastAPI marker such as ``Depends(...)``, ``Header()`` or a pydantic ``Field()``, which idemptx would
            not resolve, cannot be among them. Annotations are neither read nor evaluated, and no other code of the
            application runs, such as a ``property``, a ``__repr__`` or a ``__hash__``. The call is followed to the code
            that runs, through ``partial`` objects, bound methods and their ``__call__`` method-wrappers, the
            ``__call__`` of objects and ``staticmethod``, and must end in a Python function, whose parameters are read
            from its code, or in an ``operator.attrgetter``, ``itemgetter`` or ``methodcaller``; each function that
            ``functools.wraps`` names and each Signature set as ``__signature__`` on the way must take the request alone
            too, as read through the slots of ``inspect.Signature``. Also if what it cannot follow is on the way: a
            ``__signature__`` that can be called, which idemptx does not run to get a signature, whether set on an
            object (a builtin, a Signature whose class defines ``__call__``) or defined by its class (a method, a
            ``staticmethod`` or a ``classmethod``), or a Signature of a subclass that defines its parameters; a builtin
            or another callable written in C, such as ``len``, an ``lru_cache`` wrapper, ``operator.call`` or
            ``Context.run``; a ``__call__`` that a ``property`` or another descriptor computes; a subclass of
            ``partial`` that overrides ``__call__``; a ``partial`` set as a class's ``__call__``
            (``staticmethod(partial(...))`` is followed); or a call that leads back to itself, takes more than 64 steps
            (each partial, method, object, wrapper and function on the way, the one it ends in included) or binds more
            than 256 arguments. Or if a ``partial`` or a method binds such a marker, by position or by keyword. Also
            if it is applied above ``@coalesce`` with another decorator between them that can be seen, to a method
            bound from ``@coalesce``, or above ``@coalesce`` over a plain ``def`` endpoint.
        ValueError: at decoration time if key_ttl or lock_ttl is not > 0, wait_timeout is not >= 0,
            or on_cache_error is not a supported value.

    For a request with an ``Idempotency-Key``, an ``HTTPException`` raised by ``key_scope``, or by the awaitable it
    returns, reaches FastAPI as it is. If ``key_scope`` raises anything else, or returns anything but a ``str`` that is
    not blank and can be encoded as UTF-8, or if waiting for a Future that it returns fails, the decorated function
    raises RuntimeError, which FastAPI answers with a 500; the reason is logged as an error, with the function's name,
    the HTTP method, the route's own path template, what went wrong and the type name of the exception or of the value
    returned, but without the scope, the exception's message, its traceback or the request's actual path.
    """
    # One resolution of key_scope's call says both whether it is accepted and whether it runs a coroutine function.
    key_scope_is_async = check_key_scope(key_scope)
    if isinstance(signature_headers, str):
        raise TypeError('signature_headers must be a sequence of header names, not a string')
    _validate_options(key_ttl, lock_ttl, wait_timeout, on_cache_error)
    scope_name = key_scope_name(key_scope)

    def decorator(func: Callable[_P, Any]) -> Callable[_P, Coroutine[Any, Any, Any]]:
        is_async = _is_async_callable(func)
        # What runs for a request with an Idempotency-Key: the endpoint, or, right above @coalesce, the one it wraps.
        coalesced = _coalesce_below(func)
        endpoint = func if coalesced is None else _endpoint_below(func, coalesced, required)
        response_capture = ResponseCapture(
            endpoint_name=f'{func.__module__}.{func.__qualname__}', cache_status_codes=cache_status_codes
        )

        @wraps(func)
        async def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> Any:
            sub_response = pop_sub_response(kwargs, sub_response_parameter)
            request = _find_request(args, kwargs)

            # The first line, whatever the case of its name: with lowercase names only, what request.headers.get gives.
            keys = _header_values(request, 'Idempotency-Key')
            idempotency_key = keys[0] if keys else None
            if not idempotency_key:
                if required:
                    raise MissingKeyException()
                return await _call_endpoint(func, is_async, args, kwargs)

            # Resolved once, before the signature is computed or the backend called, and outside the loop below:
            # waiting for the key or claiming it again never calls key_scope a second time.
            scope = (
                await _resolve_key_scope(key_scope, key_scope_is_async, scope_name, request)
                if key_scope is not None
                else None
            )
            req_signature = (
                hash_request(request, await request.body(), signature_headers) if validate_signature else None
            )
            cache_key = _storage_key(request.method, request.url.path, idempotency_key, scope=scope)

            # One deadline for the whole request, however often it has to claim the key again.
            deadline = time.monotonic() + wait_timeout
            for attempt in range(_MAX_CLAIM_ATTEMPTS):
                lease = _Lease(storage_backend, cache_key, lock_ttl)
                cached_response = await _replay_or_acquire_lock(
                    lease,
                    req_signature,
                    validate=validate_signature,
                    timeout=max(0.0, deadline - time.monotonic()),
                    reclaim=attempt > 0,
                )
                if cached_response:
                    return cached_response

                response = await _run_under_lease(
                    lease,
                    partial(_call_endpoint_to_completion, endpoint, is_async, args, kwargs),
                    render=partial(render_response, request=request, endpoint=wrapper, sub_response=sub_response),
                    response_capture=response_capture,
                    idempotency_key=idempotency_key,
                    req_signature=req_signature,
                    validate=validate_signature,
                    key_ttl=key_ttl,
                    on_cache_error=on_cache_error,
                )
                if response is not None:
                    return response

            raise RequestInProgressException()

        # Name of the hidden Response parameter added for FastAPI, None if the endpoint declares its own.
        sub_response_parameter = expose_sub_response(wrapper, func)
        setattr(wrapper, _IDEMPOTENT_MARKER, True)
        return wrapper

    return decorator
