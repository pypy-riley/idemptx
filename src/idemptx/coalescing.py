"""
Request coalescing: `@coalesce()` lets concurrent identical GET and HEAD requests without an Idempotency-Key share one
run of the endpoint, within each event loop.

The requests that arrive while one of them runs the endpoint wait for its response and each get a copy of it, if it can
be shared (see _Coalescer._classify); otherwise each runs the endpoint itself. Nothing is cached: a request that arrives
once the response has been handed out runs the endpoint again. Requests are matched on a key made of the whole request
(see _Coalescer._key): its method, path, query, headers and body, and its scope with key_scope.

The requests with one key share a flight (_Flight) in the registry of the endpoint for the event loop (_Registry). Only
code on the event loop changes a registry, each change in one step with no await, so that no request ever sees a change
half made. A flight has one driver at a time: the request that runs the endpoint, or is about to. The first request
drives; a driver that leaves before the endpoint gives a result (it was cancelled, or its deadline passed before the
endpoint started) hands the role to the next request that waits (_pass_drive). Only the current driver closes the flight,
once (_retire): it hands its outcome, a response to share or a reason not to share one, to every request still waiting.

With a RedisBackend or AsyncRedisBackend (`storage_backend`), the driver of a flight also speaks for its event loop to
Redis (see idemptx.backend._coalescing): it claims the request's digest, which makes it the owner of a new generation or
lets it follow the generation that another process runs, polls for that one's outcome, and, as an owner, keeps its claim
alive and closes it once the endpoint has given a result, so that nobody joins it any more, then hands that out, and
only then publishes it for the processes that joined it before it closed. Every Redis call goes through _RedisOps.run,
which never raises: a Redis that fails, or is slow, makes the flight run the endpoint itself, within the event loop, as
without Redis. Each operation is a Lua script: a server that does not run scripts makes every flight of its backend
object run within the event loop from then on (see _Coalescer._remote). The requests that wait never call Redis. Once a
request is seen to be cancelled, it starts no Redis command from then on but RELEASE, or the PUBLISH of a generation
whose FINISH it had sent already, and the heartbeat of a generation that no other request can take on stops (see
_RedisOps.run, _Coalescer._cancelled and _Coalescer._finalize). A cancellation that arrives while the request waits here
is seen before the request goes on, whether it has reached the request yet or not, and, for an async endpoint, which
runs in the request's task, once it comes out of the endpoint; an endpoint that cancels its own task and returns, or
turns the cancellation into another exception, is handled as what it returns or raises. The heartbeat runs in a task of
its own, which a cancellation of the request does not reach: it stops once the request sees the cancellation, and a
REFRESH that it starts before then, or the SCRIPT LOAD of one, can still reach Redis (see _Coalescer._stop_heartbeat).
Once a cancelled driver stops renewing a plain-function endpoint's claim, the claim may expire before the endpoint
returns. If shutdown of the event loop cancels the heartbeat, no task replaces it. Unless released or closed sooner, the
claim expires _REDIS_LEASE seconds after the last successful claim or renewal, including a renewal already in transit
that succeeds later.
"""

import asyncio
import collections
import contextlib
import enum
import hashlib
import itertools
import json
import logging
import math
import numbers
import random
import re
import sys
import threading
import time
import types
import typing
import uuid
import weakref
from collections.abc import Awaitable, Callable, Collection, Container, Coroutine
from contextvars import Context, copy_context
from dataclasses import dataclass, fields, is_dataclass
from functools import partial, wraps
from operator import itemgetter
from typing import Annotated, Any, Generic, NamedTuple, NoReturn, ParamSpec, TypeAlias, TypeVar, cast, overload

import anyio
from anyio.lowlevel import RunVar, checkpoint, checkpoint_if_cancelled
from fastapi import Request, Response
from fastapi.datastructures import DefaultPlaceholder
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException

from ._key_scope_check import check_key_scope, key_scope_name
from .backend._coalescing import (
    _REDIS_LEASE,
    _RUN,
    _AsyncRedisCoalescing,
    _CoalesceMalformed,
    _CoalesceUnavailable,
    _decode_payload,
    _encode_bypass,
    _encode_payload,
    _next_step,
    _OpBudget,
    _RemoteResponse,
    _Reply,
    _SyncRedisCoalescing,
)
from .backend.memory import InMemoryBackend
from .backend.redis import AsyncRedisBackend, RedisBackend
from .decorator import (
    _COALESCE_MARKER,
    _HEARTBEAT_DIVISOR,
    _IDEMPOTENT_MARKER,
    _STACKING,
    KeyScope,
    _abandon,
    _BackendCall,
    _BackendLimiter,
    _call_endpoint,
    _call_endpoint_to_completion,
    _call_key_scope,
    _current_detached,
    _Detached,
    _DetachedState,
    _dispose,
    _find_request,
    _from,
    _is_async_callable,
    _keep_until_done,
    _key_scope_problem,
    _LeaseLostBeforeStart,
    _own_attribute,
    _resolve_key_scope,
    _route_template,
    _take_pending_cancellation,
    _type_name,
    _wait_shielded,
    _WaitFailed,
    _wrapped_chain,
)
from .responses import _matching_route, expose_sub_response, pop_sub_response, render_response

logger: logging.Logger = logging.getLogger(__name__)

_P = ParamSpec('_P')
_V = TypeVar('_V')

# The backends @coalesce accepts: InMemoryBackend coalesces within each event loop, as no backend does; a Redis backend
# also coalesces across processes.
_CoalesceBackend: TypeAlias = InMemoryBackend | RedisBackend | AsyncRedisBackend

CoalesceKeyFunc: TypeAlias = Callable[[Request], str | None | Awaitable[str | None]]
"""
The type of `key_func`: a function that takes the request and returns what stands for its query in its key, or None.

`@coalesce(key_func=...)` calls it once for each request that it may coalesce (a GET or HEAD request without an
Idempotency-Key, Range or conditional headers), before key_scope. The string it returns replaces the raw query string in
the request's key, and nothing else: the method, the path, the headers, the body and the scope stay in it. Two requests
whose queries differ only in what the string leaves out, such as the order of their parameters, can then share a
response: a credential passed in the query must stay in the string. None means that the request is not coalesced: it
runs the endpoint by itself.

It takes the request the same way as a key_scope (see KeyScope), and is checked the same way when the decorator is
applied: a coroutine function runs on the event loop, a plain function in a worker thread, and an awaitable it returns is
awaited once. An HTTPException that it raises is passed on as it is. If it raises anything else, or returns anything but
None or a string that is not blank, can be encoded as UTF-8 and takes at most 4096 bytes in UTF-8, the request fails
with a RuntimeError (a 500) before the endpoint runs, and the reason is logged as an error, without the value.
"""

# 2xx but 206, and 5xx: what @coalesce shares by default. 1xx and 206 are never shared, nor 3xx with public=True.
_DEFAULT_SHARE_STATUS_CODES: frozenset[int] = frozenset(range(200, 300)) - {206} | frozenset(range(500, 600))

# A request whose body is larger is not coalesced. Only what may be shared: request.body() reads the whole body first.
_MAX_REQUEST_BODY = 65_536
# The largest string, in UTF-8, that key_func may return.
_MAX_KEY_FUNC_BYTES = 4_096
# How often a flight's driver may hand its role on after the endpoint started: it runs at most 1 + this many times.
_MAX_HANDOFFS = 3
# A response with more header lines, or a Vary naming more headers, is not shared.
_MAX_SHARED_HEADERS = 64
_MAX_VARY_NAMES = 16
# Upper bound, in seconds, for how long a driver that was cancelled once its endpoint ran to its end waits for the steps
# that hand its response out (see _Coalescer._conclude_cancelled). The requests waiting for it then run the endpoint
# themselves.
_CLEANUP_TIMEOUT = 5.0

# The largest namespace, in UTF-8.
_MAX_NAMESPACE_BYTES = 1_024

# Redis. Upper bound, in seconds, for how long one Redis operation of a flight is waited for: a claim, a poll, a refresh
# (and no longer than until the next one), the FINISH that closes a generation before its response is handed out, and
# each of what is sent in the background once it was (PUBLISH, RELEASE). A request with an earlier deadline waits
# until then only.
_REDIS_OP_TIMEOUT = 0.1
# How long, in seconds, a breaker keeps claims and polls of a backend from Redis once one of them failed.
_BREAKER_OPEN = 5.0
# How many times a flight claims its digest: it then runs the endpoint within its event loop.
_MAX_REDIS_ROUNDS = 3
# How many calls of a sync Redis backend for @coalesce may be in progress at once per event loop, each in a thread of
# its own (see _run_in_own_thread), apart from those of @idempotent (see idemptx.decorator._backend_limiter): a call
# that has started counts until it returns. Its thread ends a moment later, so that there may be more threads than that.
_COALESCE_THREAD_LIMIT = 40
_coalesce_thread_limiter: RunVar[_BackendLimiter] = RunVar('idemptx_coalesce_backend_limiter')
# How long, in seconds, an async Redis call that its caller stopped waiting for may go on before its task is asked to
# stop: the lease, after which what it may have claimed has expired anyway.
_REAP_AFTER = _REDIS_LEASE
# How long a flight that follows another process's generation waits between polls, by how long it has followed it:
# (followed for less than this many seconds, wait about this many), each times a random factor in _POLL_JITTER.
_POLL_INTERVALS = ((0.5, 0.010), (5.0, 0.050), (math.inf, 0.100))
_POLL_JITTER = (0.8, 1.2)
# How the outcome of each kind of reply settles the breaker's ticket: Redis answered ('ok'), nothing was learned of it
# ('unsent': a probe may be tried again), or it failed ('failed').
_SETTLE = {
    'owner': 'ok',
    'follower': 'ok',
    'ready': 'ok',
    'closed': 'ok',
    'pending': 'ok',
    'lost': 'ok',
    'value': 'ok',
    'malformed': 'ok',
    'too_large': 'ok',
    'unsupported': 'ok',
    'deadline': 'unsent',
    'stopped': 'unsent',
    'open': 'unsent',
    'timeout': 'failed',
    'error': 'failed',
}

# What ignore_headers may never leave out of the key: credentials and the host.
_PROTECTED_HEADERS = frozenset({'authorization', 'proxy-authorization', 'cookie', 'host', 'x-api-key'})
# The only headers in the key of a route with public=True.
_PUBLIC_HEADERS = frozenset({'host', 'accept', 'accept-encoding', 'accept-language'})
# A request with any of these asks for part of a resource, or for it under a condition: it is not coalesced.
_CONDITIONAL_HEADERS = (
    b'range',
    b'if-match',
    b'if-none-match',
    b'if-modified-since',
    b'if-unmodified-since',
    b'if-range',
)
# A header name: one or more token characters (RFC 9110).
_HEADER_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")

_MISSING_REQUEST = (
    'Missing Request in endpoint parameters. Please add a parameter annotated as "Request" '
    '(any name, e.g. "request: Request") to your FastAPI route function.'
)
_APPLIED_TWICE = '@coalesce is applied twice to the same endpoint: a request would wait for itself.'
_KEY_FUNC_FAILED = (
    'key_func did not return a valid key for this request, so it was not processed; '
    'idemptx logged the reason as an error.'
)
# What the error that a key_scope or key_func that failed logs says the request did not do.
_BEFORE = 'it ran the endpoint'

# The reasons not to share a response that come from the endpoint's code rather than from the request: each is logged as
# a warning, once per endpoint. The other reasons are logged at DEBUG level, every time. A response is only checked when
# requests wait for it (see _Coalescer._conclude): one that nobody waits for is neither checked nor logged.
_UNSHARED_WARNINGS = {
    'streaming': 'it returned a streaming or file response, which cannot be shared',
    'custom_call': 'it returned a response whose class overrides __call__, which cannot be shared',
    'body_type': 'it returned a response whose body is not bytes, a bytearray or a memoryview, which cannot be shared',
    'background': 'it returned a response with a background task of its own, which is never shared',
    'set_cookie': 'it returned a response that sets a cookie, which is never shared',
    'private': 'it returned a response with Cache-Control: private, which public=True never shares',
}

# Names for the RunVar of each decorated endpoint: anyio 3 stores a RunVar's value under its name.
_registry_ids = itertools.count()


@dataclass(frozen=True)
class _Snapshot:
    """A response to share, as immutable copies: every request that gets it builds a Response of its own from it."""

    status_code: int
    raw_headers: tuple[tuple[bytes, bytes], ...]
    body: bytes
    # The headers that the response's Vary names and the key leaves out, with the digest of their values in the request
    # of the driver: a request whose values differ does not get the response (see _vary_matches).
    vary: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class _Bypass:
    """Why a flight's response is not shared: each request that waited for it runs the endpoint itself."""

    reason: str


_Outcome: TypeAlias = _Snapshot | _Bypass

# The outcome of a flight that ended with nobody waiting: its response was not looked at.
_NO_WAITERS = _Bypass('no_waiters')
_EXCEPTION = _Bypass('exception')


class _Req:
    """One request that @coalesce handles, and, once it joins a flight, its place there."""

    __slots__ = (
        'args',
        'cancelled',
        'confirmed',
        'deadline',
        'flight',
        'headers',
        'kwargs',
        'request',
        'seq',
        'sub_response',
        'waiter',
    )

    def __init__(
        self, args: tuple[Any, ...], kwargs: dict[str, Any], request: Request, sub_response: Response | None
    ) -> None:
        self.args = args
        self.kwargs = kwargs
        self.request = request
        self.sub_response = sub_response
        # Its header lines as they were when @coalesce got it (see _Coalescer._route), which its key is made of and the
        # Vary of a response is checked against.
        self.headers: tuple[tuple[bytes, bytes], ...] = ()
        # When it stops waiting for the response of another request, on the clock of the hooks, or None.
        self.deadline: float | None = None
        # The flight it belongs to now: the one it joined, or drives, or the next round of it (see _settle_remote).
        self.flight: _Flight | None = None
        # How many claims and polls its flight had sent when it joined it, and the generation that a reply to one sent
        # after that showed still running (see _Flight.confirm): only then may it get that generation's result.
        self.seq = 0
        self.confirmed: str | None = None
        # Settled once, when it leaves the queue of its flight: ('shared', _Snapshot), ('bypass', reason) or
        # ('drive', _Flight). Only set while it waits.
        self.waiter: asyncio.Future[tuple[str, Any]] | None = None
        # Whether it was cancelled while it ran the endpoint, which ran to its end: from then on it sends no Redis
        # command but RELEASE (see _Coalescer._cancelled).
        self.cancelled = False


class _Flight:
    """The requests with one key on one event loop that share a run of the endpoint, and that run."""

    __slots__ = (
        'after',
        'closed',
        'digest',
        'done',
        'driver',
        'finalized',
        'followed',
        'gen',
        'handoffs',
        'heartbeat',
        'identity',
        'joined',
        'key',
        'opened',
        'ops',
        'payload',
        'registry',
        'request',
        'rounds',
        'sealed',
        'sends',
        'shared',
        'starts',
        'state',
        'value',
        'waiting',
    )

    def __init__(self, registry: '_Registry', key: str, after: 'asyncio.Future[None] | None') -> None:
        self.registry = registry
        self.key = key
        # Redis: the digest of its requests, the identity of their route, which each claim checks again (see _claim),
        # and the operations on the backend, or None without Redis (see _open).
        self.digest: str | None = None
        self.identity: '_RouteIdentity | None' = None
        self.ops: _RedisOps | None = None
        # 'local': the endpoint runs within the event loop. With Redis, first 'claiming', then 'owning' (this process
        # runs generation `gen`, claimed as `value`, 'G.T', and keeps it alive with `heartbeat`), or 'following'
        # (another process runs `gen`, polled for since `followed`, on time.monotonic), or 'local' when Redis fails.
        self.state = 'local'
        self.gen: str | None = None
        self.value: str | None = None
        self.heartbeat: _Detached | None = None
        self.followed = 0.0
        # How many times it tried to claim its digest (at most _MAX_REDIS_ROUNDS), and how many claims and polls it
        # tried (see _Req.seq).
        self.rounds = 0
        self.sends = 0
        # Whether FINISH, which closes its generation in Redis, came to a known end, and, if another process joined the
        # generation, the payload of its outcome, which _retire publishes over the mark that FINISH left (see
        # _Coalescer._finalize).
        self.finalized = False
        self.payload: str | None = None
        # The request of the driver it was opened for: for the log.
        self.request: Request | None = None
        # Set while the flight before it with the same key is still handing its response out: the driver waits for it
        # to be done before it runs the endpoint, so that the two never run at once.
        self.after = after
        self.driver: _Req | None = None
        self.waiting: collections.deque[_Req] = collections.deque()
        # How often the endpoint started for this flight, a run that its driver left included, and how often the drive
        # role was handed on.
        self.starts = 0
        self.handoffs = 0
        # How many requests waited, and how many of them got the response: for the log.
        self.joined = 0
        self.shared = 0
        # Sealed once the endpoint has given a result: requests that arrive then start another flight.
        self.sealed = False
        # Closed by _retire, once: nothing changes the flight afterwards.
        self.closed = False
        self.done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self.opened = time.monotonic()

    def confirm(self, sent: int) -> None:
        """
        A reply to claim or poll number `sent` showed its generation still running: each request that joined before
        that was sent may get its result.
        """
        for req in (self.driver, *self.waiting):
            if req is not None and req.seq < sent:
                req.confirmed = self.gen


class _Registry:
    """The flights of one decorated endpoint on one event loop."""

    def __init__(self) -> None:
        # The flights that requests with their key join.
        self.flights: dict[str, _Flight] = {}
        # The sealed flights that still hand their response out, one per key at most.
        self.finishing: dict[str, _Flight] = {}
        # The flights of each key, in either table: max_in_flight counts the keys, so a flight and the one after it
        # with the same key take one place.
        self.slots: collections.Counter[str] = collections.Counter()

    def register(self, key: str, after: 'asyncio.Future[None] | None') -> _Flight:
        flight = self.flights[key] = _Flight(self, key, after)
        self.slots[key] += 1
        return flight

    def seal(self, flight: _Flight) -> None:
        """
        Moves `flight` from the flights that requests join to those that finish. Only an open flight that is still
        registered moves: work that its request stopped waiting for may seal it late, once another flight took its key.
        """
        if flight.closed or self.flights.get(flight.key) is not flight:
            return
        del self.flights[flight.key]
        self.finishing[flight.key] = flight
        flight.sealed = True

    def unregister(self, flight: _Flight) -> None:
        """Removes `flight` from either table, if it is still the one there, and frees its place."""
        for table in (self.flights, self.finishing):
            if table.get(flight.key) is flight:
                del table[flight.key]
        self.slots[flight.key] -= 1
        if not self.slots[flight.key]:
            del self.slots[flight.key]


async def _wait_for_any(futures: set['asyncio.Future[Any]'], timeout: float | None) -> None:
    await asyncio.wait(futures, timeout=timeout)


async def _sleep(flight: '_Flight', seconds: float) -> None:
    await asyncio.sleep(seconds)


class _Hooks:
    """
    Seams for tests, which order the steps of a race and replace the clock: in production, `clock` is time.monotonic,
    `wait` waits for a future with a time limit, `poll_wait` and `beat_wait` sleep, and the others are unset. `clock` is
    also called in worker threads: that of a plain-function endpoint, right before the endpoint starts (see
    _Run.may_start), and those of a sync Redis backend (see _OpBudget), so it must be safe to call from any thread; the
    others are called on the event loop.
    """

    __slots__ = (
        'after_redis',
        'beat_wait',
        'before_redis',
        'before_seal',
        'before_terminal',
        'clock',
        'on_drive',
        'on_join',
        'poll_wait',
        'wait',
    )

    def __init__(self) -> None:
        # The clock that deadlines are measured with.
        self.clock: Callable[[], float] = time.monotonic
        # Waits until one of the futures is done or `timeout` seconds have passed on that clock (None: no limit).
        self.wait: Callable[[set[asyncio.Future[Any]], float | None], Awaitable[None]] = _wait_for_any
        # Called when a request joins a flight, and when one becomes its driver.
        self.on_join: Callable[[_Req], None] | None = None
        self.on_drive: Callable[[_Flight, _Req], None] | None = None
        # Awaited once the endpoint has given a result: before the flight is sealed, and before it is closed.
        self.before_seal: Callable[[_Flight], Awaitable[None]] | None = None
        self.before_terminal: Callable[[_Flight], Awaitable[None]] | None = None
        # Redis: awaited in the task of each operation (see _RedisCall) before it calls the backend, with the name of
        # the operation; called with the name and the reply once _RedisOps.run has it, before it returns.
        self.before_redis: Callable[[str], Awaitable[None]] | None = None
        self.after_redis: Callable[[str, _Reply], None] | None = None
        # Awaited by a flight that follows another process between polls, and by its heartbeat between refreshes, with
        # the number of seconds to wait.
        self.poll_wait: Callable[[_Flight, float], Awaitable[None]] = _sleep
        self.beat_wait: Callable[[_Flight, float], Awaitable[None]] = _sleep


@dataclass(frozen=True)
class _CoalesceInfo:
    """What @coalesce sets on its wrapper, as `__idemptx_coalesce__`, for @idempotent above it and for tests."""

    wrapper: Callable[..., Coroutine[Any, Any, Response]]
    endpoint_is_async: bool
    # The parameter that @coalesce adds for FastAPI's temporary response, or None if the endpoint declares its own.
    sub_response_parameter: str | None
    # Awaits the endpoint itself with the arguments of the wrapper, without that parameter: @idempotent calls it for a
    # request with an Idempotency-Key, which @coalesce never handles.
    call_raw: Callable[[tuple[Any, ...], dict[str, Any]], Coroutine[Any, Any, Any]]
    hooks: _Hooks


@dataclass(frozen=True)
class _Settings:
    """The options of one @coalesce(...), checked when it was called."""

    key_scope: KeyScope | None
    key_scope_is_async: bool
    key_func: CoalesceKeyFunc | None
    key_func_is_async: bool
    ignore_headers: frozenset[str]
    public: bool
    share_status_codes: Container[int]
    wait_timeout: float | None
    max_in_flight: int | None
    max_response_bytes: int
    storage_backend: _CoalesceBackend | None
    namespace: str | None

    def in_key(self, name: str) -> bool:
        """Whether the key holds the request header `name` (lowercase)."""
        if self.public:
            return name in _PUBLIC_HEADERS
        return name not in self.ignore_headers

    def shares_status(self, status: int) -> bool:
        if status < 200 or status == 206 or (self.public and 300 <= status < 400):
            return False
        return status in self.share_status_codes


def _settings(
    key_scope: object,
    key_func: object,
    ignore_headers: object,
    public: object,
    share_status_codes: object,
    wait_timeout: object,
    max_in_flight: object,
    max_response_bytes: object,
    storage_backend: object,
    namespace: object,
) -> _Settings:
    key_scope_is_async = check_key_scope(key_scope)
    key_func_is_async = check_key_scope(key_func, option='key_func')
    if not isinstance(public, bool):
        raise TypeError(f'public must be True or False, got an object of type {_type_name(public)}')
    if public and key_scope is not None:
        raise TypeError(
            'public=True and key_scope are mutually exclusive: public=True says that the response is the same for '
            'every caller, key_scope that it depends on who calls.'
        )
    ignored = _checked_ignore_headers(ignore_headers)
    if public and ignored:
        raise TypeError(
            'public=True and ignore_headers are mutually exclusive: with public=True, the key only holds the Host, '
            'Accept, Accept-Encoding and Accept-Language headers.'
        )
    _check_share_status_codes(share_status_codes, public)
    return _Settings(
        key_scope=cast('KeyScope | None', key_scope),
        key_scope_is_async=key_scope_is_async,
        key_func=cast('CoalesceKeyFunc | None', key_func),
        key_func_is_async=key_func_is_async,
        ignore_headers=ignored,
        public=public,
        share_status_codes=cast('Container[int]', share_status_codes),
        wait_timeout=_checked_wait_timeout(wait_timeout),
        max_in_flight=_checked_count('max_in_flight', max_in_flight, optional=True),
        max_response_bytes=cast(int, _checked_count('max_response_bytes', max_response_bytes, optional=False)),
        storage_backend=cast('_CoalesceBackend | None', storage_backend),
        namespace=_checked_namespace(storage_backend, namespace),
    )


def _checked_namespace(storage_backend: object, namespace: object) -> str | None:
    """The namespace, which must be given with a backend, and only with one."""
    if storage_backend is None:
        if namespace is not None:
            raise TypeError(
                'namespace is only for storage_backend: without a backend, requests are coalesced within each event '
                'loop only.'
            )
        return None
    if not isinstance(storage_backend, InMemoryBackend | RedisBackend | AsyncRedisBackend):
        raise TypeError(
            'storage_backend of @coalesce must be an InMemoryBackend, a RedisBackend or an AsyncRedisBackend, got an '
            f'object of type {_type_name(storage_backend)}'
        )
    if namespace is None:
        raise TypeError(
            'namespace is required with storage_backend: a string that tells apart the logical app, its data source '
            "and the version of its responses, such as 'catalog/eu-west/prod/v3'."
        )
    problem = _key_scope_problem(namespace)
    if problem == 'wrong type':
        raise TypeError(f'namespace must be a str, got an object of type {_type_name(namespace)}')
    if problem is None and len(str.encode(cast(str, namespace), 'utf-8')) > _MAX_NAMESPACE_BYTES:
        problem = 'too long'
    if problem is not None:
        raise ValueError(
            f'namespace must be a str that is not blank, can be encoded as UTF-8 and takes at most '
            f'{_MAX_NAMESPACE_BYTES} bytes in it ({problem})'
        )
    return str.__str__(cast(str, namespace))


def _checked_ignore_headers(ignore_headers: object) -> frozenset[str]:
    """The names in ignore_headers, lowercase, in a set of their own: changing the collection later changes nothing."""
    if isinstance(ignore_headers, str | bytes) or not isinstance(ignore_headers, Collection):
        raise TypeError('ignore_headers must be a collection of header names, such as a tuple, not a single string')
    names = set()
    for name in ignore_headers:
        if not isinstance(name, str) or not _HEADER_NAME.fullmatch(name):
            got = repr(name) if isinstance(name, str) else f'an object of type {_type_name(name)}'
            raise ValueError(
                "each name in ignore_headers must be a header name: a non-empty str of letters, digits and !#$%&'*+-.^_`|~,"
                f' got {got}'
            )
        lowered = name.lower()
        if lowered in _PROTECTED_HEADERS:
            raise ValueError(
                f'ignore_headers cannot leave {name!r} out of the key: requests with different credentials or for '
                'another host must never share a response. Use public=True for a response that is the same for everyone.'
            )
        names.add(lowered)
    return frozenset(names)


def _check_share_status_codes(share_status_codes: object, public: bool) -> None:
    if isinstance(share_status_codes, str | bytes) or not isinstance(share_status_codes, Container):
        raise TypeError('share_status_codes must be a container of status codes, such as a set or a range')
    never = [*range(100, 200), 206, *(range(300, 400) if public else ())]
    if any(code in share_status_codes for code in never):
        logger.warning(
            'share_status_codes of @coalesce lists status codes that are never shared: 1xx and 206%s.',
            ', and 3xx with public=True' if public else '',
        )


def _checked_wait_timeout(wait_timeout: object) -> float | None:
    if wait_timeout is None:
        return None
    if isinstance(wait_timeout, bool) or not isinstance(wait_timeout, numbers.Real):
        raise TypeError(
            f'wait_timeout must be a number of seconds or None, got an object of type {_type_name(wait_timeout)}'
        )
    if not math.isfinite(wait_timeout) or wait_timeout <= 0:
        raise ValueError(f'wait_timeout must be a finite number > 0, or None, got {wait_timeout!r}')
    return float(wait_timeout)


def _checked_count(name: str, value: object, *, optional: bool) -> int | None:
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        kind = 'an int or None' if optional else 'an int'
        raise TypeError(f'{name} must be {kind}, got an object of type {_type_name(value)}')
    if value < 1:
        raise ValueError(f'{name} must be at least 1, got {value!r}')
    return value


# Two overloads: without a backend and a namespace, or with both. Keep their parameters in step with the
# implementation's, whose defaults and descriptions are the reference.
@overload
def coalesce(
    *,
    key_scope: KeyScope | None = ...,
    key_func: CoalesceKeyFunc | None = ...,
    ignore_headers: Collection[str] = ...,
    public: bool = ...,
    share_status_codes: Container[int] = ...,
    wait_timeout: float | None = ...,
    max_in_flight: int | None = ...,
    max_response_bytes: int = ...,
    storage_backend: None = ...,
    namespace: None = ...,
) -> Callable[[Callable[_P, Any]], Callable[_P, Coroutine[Any, Any, Response]]]: ...


@overload
def coalesce(
    *,
    key_scope: KeyScope | None = ...,
    key_func: CoalesceKeyFunc | None = ...,
    ignore_headers: Collection[str] = ...,
    public: bool = ...,
    share_status_codes: Container[int] = ...,
    wait_timeout: float | None = ...,
    max_in_flight: int | None = ...,
    max_response_bytes: int = ...,
    storage_backend: InMemoryBackend | RedisBackend | AsyncRedisBackend,
    namespace: str,
) -> Callable[[Callable[_P, Any]], Callable[_P, Coroutine[Any, Any, Response]]]: ...


def coalesce(
    *,
    key_scope: Annotated[
        KeyScope | None,
        'A function that takes the Request as its only parameter and returns the scope of the request, as for '
        '@idempotent(key_scope=...): requests with different scopes never share a response. It partitions requests; it '
        'does not authorize them. Cannot be combined with public=True. Default: None.',
    ] = None,
    key_func: Annotated[
        CoalesceKeyFunc | None,
        'A function that takes the Request as its only parameter and returns what stands for its query in its key, or '
        'None not to coalesce the request. It replaces the raw query string and nothing else. Default: None.',
    ] = None,
    ignore_headers: Annotated[
        Collection[str],
        'Request headers (case-insensitive) left out of the key, such as tracing headers that differ on every request. '
        'Authorization, Proxy-Authorization, Cookie, Host and X-API-Key cannot be. Must be empty with public=True. '
        'Default: none.',
    ] = (),
    public: Annotated[
        bool,
        'Declares that the response does not depend on who asks: the key holds only the Host, Accept, Accept-Encoding '
        'and Accept-Language headers, so that requests with different credentials share it. A 3xx response, or one '
        'with Cache-Control: private, is then never shared. Default: False.',
    ] = False,
    share_status_codes: Annotated[
        Container[int],
        'Status codes whose responses are shared, if they pass the other checks. 1xx and 206 never are, nor 3xx with '
        'public=True. Default: 2xx but 206, and 5xx.',
    ] = _DEFAULT_SHARE_STATUS_CODES,
    wait_timeout: Annotated[
        float | None,
        'How long, in seconds (> 0), a request waits for the response of another one before it runs the endpoint '
        'itself, without sharing its response. It never stops an endpoint that runs. Default: None, no limit.',
    ] = None,
    max_in_flight: Annotated[
        int | None,
        'How many different keys may be coalesced at once, per endpoint and event loop: a request with another key '
        'then runs the endpoint by itself. Requests with a key already coalesced always wait. Default: 1024; None: '
        'no limit.',
    ] = 1024,
    max_response_bytes: Annotated[
        int,
        'The largest response that is shared: its body and all its header names and values, in bytes. Default: '
        '262144 (256 KiB).',
    ] = 262_144,
    storage_backend: Annotated[
        InMemoryBackend | RedisBackend | AsyncRedisBackend | None,
        'A RedisBackend or AsyncRedisBackend to also coalesce requests across workers and pods, through its Redis, '
        'or an InMemoryBackend, which coalesces within each event loop only, as None does. Requires namespace. '
        'Default: None.',
    ] = None,
    namespace: Annotated[
        str | None,
        'With storage_backend, and only with it: a string that tells apart the logical app, its data source and the '
        "version of its responses, such as 'catalog/eu-west/prod/v3'. Requests in different namespaces never share "
        'a response. At most 1024 bytes in UTF-8, not blank. Default: None.',
    ] = None,
) -> Callable[[Callable[_P, Any]], Callable[_P, Coroutine[Any, Any, Response]]]:
    """
    FastAPI decorator that coalesces concurrent identical requests: while one of them runs the endpoint, others can wait
    for its response and get a copy of it, instead of running the endpoint again.

    Only GET and HEAD requests without an ``Idempotency-Key`` header are coalesced, and among them neither those with a
    ``Range`` or conditional header (``If-Match``, ``If-None-Match``, ``If-Modified-Since``, ``If-Unmodified-Since``,
    ``If-Range``), nor those whose body is larger than 64 KiB or of unknown size (``Transfer-Encoding``), nor those
    whose temporary ``Response`` a dependency changed. Every other request runs the endpoint as it would without the
    decorator. Without ``storage_backend``, or with an ``InMemoryBackend``, requests are coalesced within each event
    loop (each worker process, usually): requests that arrive at other workers run the endpoint there.

    With a ``RedisBackend`` or an ``AsyncRedisBackend``, requests are also coalesced across the workers and pods that
    use the same Redis, the same prefix of the backend, the same ``namespace`` and the same route: once the endpoint has
    given a result, the request that ran it closes its run in Redis, so that no request joins it any more, and only then
    hands the response out; then, in the background, if closing it succeeded within 100 ms and requests of other
    processes joined the run before it closed, it publishes the response there for 2 seconds, for those requests only. A
    request that arrives once the response was handed out never gets it, as long as the state of Redis does not go back
    in time (see "Freshness and scope", docs/coalescing.md). ``namespace`` must tell apart what idemptx cannot see: the
    logical app, its data source, the deployment and the version of its responses (two apps made by one factory, a
    region, staging and production), as the route alone does not; it goes into the Redis keys hashed, never as it is.
    idemptx adds the route's path as declared (its parameters' convertors included), the endpoint's module and qualified
    name, and the route's response model (a generic one with its arguments) and settings; a route whose settings cannot
    be encoded the same way in every process (say, a response model that is a class that its module does not hold under
    its name, such as one that a ``class`` statement defines in a function, or one that ``create_model`` made, in a
    function or not, held under another name, a type alias, or has a serializer in its ``Annotated`` metadata) is
    coalesced within each event loop only, and a warning is logged once. Whether a module holds a class under its name
    is checked again for each request and before each claim in Redis; a class swapped for another under the same name
    while other processes still use the old one needs a new ``namespace``. Once it sees that a request was cancelled (a
    cancellation that arrives while it waits itself, before the request goes on, whether the cancellation has reached
    the request yet or not, or, for an ``async def`` endpoint, once the cancellation comes out of the endpoint), it
    starts no Redis command for it but the release of a run it claimed (or the publish of a response whose run it closed
    already), and stops renewing a claim that no other request can take on: the response of a plain-function endpoint
    that ran to its end once its request was cancelled goes to the requests of its event loop only, and once its claim
    expired, another process may run the endpoint while it still runs. The claim is renewed in a task of its own, which
    stops once idemptx sees the cancellation: a renewal, or the ``SCRIPT LOAD`` that one needs, that this task starts in
    between can still reach Redis, and the claim is then released, or closed, as usual. An endpoint that cancels its own
    task and returns, or catches the cancellation and raises another exception, is handled as what it returns or raises.
    Coalescing across processes runs Lua scripts in Redis: a server that answers that it does not know ``EVALSHA`` or
    ``SCRIPT`` makes the requests of that backend object coalesced within each event loop only, with a warning logged
    once, until a new backend object (the one of a process that starts, say) tries again. Redis never makes a request
    fail: when it fails or is slow, requests are coalesced within each event loop, as without it, and once a claim or a
    poll failed, a circuit breaker keeps new claims and polls from Redis for 5 seconds. A sync ``RedisBackend`` whose
    client has no ``socket_timeout`` logs a warning when the decorator is applied: a call that hangs is, until it
    returns, one of the 40 that each event loop may have in progress at once. The backend may be the one of
    ``@idempotent``, whose connection pool it then shares. The adapter reads the backend's client and prefix only, and
    calls none of its methods.

    This is not idempotency: it never keeps a response for a request that arrives once it was handed out, which then
    runs the endpoint again, and it cannot keep a write from happening twice. It is best effort: a request may run the
    endpoint itself when the response cannot be shared, when the endpoint raises, when its own ``wait_timeout`` runs
    out, or when it has a new key while ``max_in_flight`` keys are coalesced already; @coalesce itself never answers
    with an error.

    Two requests are identical when they have the same method, route, path, raw query string (or what ``key_func``
    returns instead), headers (all of them, but ``ignore_headers``; with ``public=True``, only ``Host``, ``Accept``,
    ``Accept-Encoding`` and ``Accept-Language``), body, and, with ``key_scope``, scope. Identity that is not in the
    headers, such as a client certificate or the client's address, must be in the scope.

    A response is shared if its status code is in ``share_status_codes`` (not 1xx or 206, nor 3xx with ``public=True``),
    its whole body is ``bytes``, a ``bytearray`` or a ``memoryview`` (not a streaming or file response, nor a class that
    overrides ``__call__``), it has no background task of its own, sets no cookie, has at most 64 header lines, is not
    ``Cache-Control: private`` with ``public=True``, and is no larger than ``max_response_bytes``. A ``Vary`` header, if
    there is one, must not hold ``*`` nor name more than 16 headers; a ``Content-Length``, if there is one, must be a
    single number of at most 18 digits and, but for HEAD, the length of the body. A request whose values of the headers
    that ``Vary`` names, and that the key leaves out, differ from those of the request that ran the endpoint does not
    get it. An exception is never shared. When nothing is shared, each request that waited in the same event loop runs
    the endpoint itself, and those of other processes do so too, or go on to a new run if no word of it reached them. A
    response is checked only when requests wait for it; the first reason found not to share it, if it comes from the
    endpoint's code (a streaming response, a cookie, ...), is logged as a warning, once per endpoint and reason.

    The decorated function is a coroutine function with the endpoint's parameters, whether the endpoint is
    ``async def`` or plain ``def``, and returns the ``Response`` sent to the client, rendered from the endpoint's return
    value the way FastAPI does it. With ``@idempotent``, the only supported order is the route decorator, then
    ``@idempotent(..., required=False)``, then ``@coalesce(...)``, then an ``async def`` endpoint: a request with an
    ``Idempotency-Key`` then goes to ``@idempotent`` alone. @coalesce looks for itself and ``@idempotent`` below it
    through the decorators that name the function they wrap as ``__wrapped__``, as ``functools.wraps`` does, and
    through a bound method (``obj.method``), to the function it binds.

    Raises:
        TypeError: when the decorator is applied, if it is applied twice or above ``@idempotent``, if ``key_scope`` or
            ``key_func`` is not a function that takes the request as its only parameter (as for
            ``@idempotent(key_scope=...)``), if ``public`` is not a bool, or is True with ``key_scope`` or a non-empty
            ``ignore_headers``, if ``ignore_headers`` is a string or not a collection, or ``share_status_codes`` not a
            container, or if ``wait_timeout``, ``max_in_flight`` or ``max_response_bytes`` is not a number of the right
            type, if ``storage_backend`` is not an ``InMemoryBackend``, a ``RedisBackend`` or an ``AsyncRedisBackend``
            (or a subclass), if it is given without ``namespace``, or ``namespace`` without it, or if ``namespace`` is
            not a str.
        ValueError: when the decorator is applied, if a name in ``ignore_headers`` is not a header name, or is one of
            ``Authorization``, ``Proxy-Authorization``, ``Cookie``, ``Host`` and ``X-API-Key``, if ``wait_timeout``
            is not a finite number > 0, or ``max_in_flight`` or ``max_response_bytes`` is less than 1, or if
            ``namespace`` is blank, cannot be encoded as UTF-8 or takes more than 1024 bytes in it.

    For a request it may coalesce, an ``HTTPException`` that ``key_scope`` or ``key_func`` raises reaches FastAPI as it
    is; if either raises anything else or returns an invalid value, the decorated function raises RuntimeError, which
    FastAPI answers with a 500, and the reason is logged as an error, without the value or the exception's message.
    """
    settings = _settings(
        key_scope,
        key_func,
        ignore_headers,
        public,
        share_status_codes,
        wait_timeout,
        max_in_flight,
        max_response_bytes,
        storage_backend,
        namespace,
    )
    layer = _redis_layer(settings.storage_backend)

    def decorator(func: Callable[_P, Any]) -> Callable[_P, Coroutine[Any, Any, Response]]:
        for below in _wrapped_chain(func):  # func, and what functools.wraps says it wraps
            if _own_attribute(below, _IDEMPOTENT_MARKER) is not None:
                raise TypeError(f'@coalesce must be applied below @idempotent, not above it: {_STACKING}.')
            if _own_attribute(below, _COALESCE_MARKER) is not None:
                raise TypeError(_APPLIED_TWICE)
        coalescer = _Coalescer(func, settings, layer)

        @wraps(func)
        async def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> Response:
            return await coalescer.handle(args, kwargs)

        # Name of the hidden Response parameter added for FastAPI, None if the endpoint declares its own.
        coalescer.sub_response_parameter = expose_sub_response(wrapper, func)
        info = _CoalesceInfo(
            wrapper=wrapper,
            endpoint_is_async=coalescer.is_async,
            sub_response_parameter=coalescer.sub_response_parameter,
            call_raw=coalescer.call_raw,
            hooks=coalescer.hooks,
        )
        setattr(wrapper, _COALESCE_MARKER, info)
        return wrapper

    return decorator


class _Coalescer:
    """What @coalesce does for one endpoint: the requests it handles go through `handle`."""

    def __init__(
        self, func: Callable[..., Any], settings: _Settings, layer: 'tuple[_RedisAdapter, _Breaker] | None'
    ) -> None:
        self.func = func
        self.settings = settings
        self.is_async = _is_async_callable(func)
        self.name = f'{func.__module__}.{func.__qualname__}'
        self.key_scope_name = key_scope_name(settings.key_scope)
        self.key_func_name = key_scope_name(settings.key_func)
        self.hooks = _Hooks()
        self.sub_response_parameter: str | None = None
        self.registries: RunVar[_Registry] = RunVar(f'idemptx_coalesce_registry_{next(_registry_ids)}')
        self.warned: set[str] = set()
        # Redis: the operations on the backend, the namespace as it goes into digests, the identity of each route (see
        # _route_identity), and the largest payload this endpoint reads.
        self.ops = None if layer is None else _RedisOps(*layer, self.hooks)
        self.namespace = hashlib.sha256(str.encode(settings.namespace or '', 'utf-8')).hexdigest()
        self.identities: _IdentityMap[_RouteIdentity | None] = _IdentityMap()
        self.payload_limit = _payload_limit(settings.max_response_bytes)

    async def call_raw(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        if self.sub_response_parameter is not None:
            kwargs = {name: value for name, value in kwargs.items() if name != self.sub_response_parameter}
        return await self.func(*args, **kwargs)

    # ------------------------------------------------------------------------------------------------ a request

    async def handle(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Response:
        sub_response = pop_sub_response(kwargs, self.sub_response_parameter)
        request = _find_request(args, kwargs)
        if request is None:
            raise ValueError(_MISSING_REQUEST)
        req = _Req(args, kwargs, request, sub_response)
        route = self._route(req)
        keys = None if route is None else await self._key(req, route)
        if keys is None:
            return await self.direct(req)
        return await self._enter(*keys, req)

    def _route(self, req: _Req) -> APIRoute | None:
        """
        The route of a request that may be coalesced, or None, from what can be told without calling anything: its
        method, its headers, and whether a dependency changed FastAPI's temporary response, which the response that is
        shared would not carry to the others. Copies the request's header lines into `req.headers`.

        Header names are matched whatever their case, as HTTP has them: a middleware may add a line whose name is not
        lowercase, which Starlette's `request.headers` would not find. Header lines that are not pairs of bytes leave
        the request out.
        """
        request, sub_response = req.request, req.sub_response
        if request.method not in ('GET', 'HEAD'):
            return None
        lines = _header_lines(request.scope.get('headers'))
        if lines is None:
            return None
        names = {name.lower() for name, _ in lines}
        if b'idempotency-key' in names:
            return None  # a key, even an empty one: @idempotent above, if any, deals with it
        route = _matching_route(request, self.func)
        if route is None:
            return None
        if sub_response is not None and (sub_response.status_code is not None or sub_response.raw_headers):
            self._warn_once(
                'sub_response',
                'a dependency set the status code or a header of the response, which each request has its own of, so '
                'requests to it are not coalesced',
            )
            return None
        if not names.isdisjoint(_CONDITIONAL_HEADERS) or not _body_size_known(lines):
            return None
        req.headers = lines
        return route

    async def _key(self, req: _Req, route: APIRoute) -> tuple[str, str | None, '_RouteIdentity | None'] | None:
        """
        The key of a request that may be coalesced, within the process, its digest in Redis, or None if it is coalesced
        within the event loop only (see _remote), and the identity of its route; or None if it is not coalesced after
        all: key_func returned None, or its body could not be read whole, or is too large. key_func and key_scope are
        called once each, in that order.
        """
        settings, request = self.settings, req.request
        query = await self._query(request)
        if query is None:
            return None
        scope: list[str] = ['no_scope']
        if settings.key_scope is not None:
            scope = [
                'scope',
                await _resolve_key_scope(
                    settings.key_scope, settings.key_scope_is_async, self.key_scope_name, request, before=_BEFORE
                ),
            ]
        body = await _read_body(request)
        if body is None:
            return None
        headers = sorted(
            ((name.decode('latin-1').lower(), value.decode('latin-1')) for name, value in req.headers),
            key=itemgetter(0),
        )
        asgi = request.scope
        digest = _digest(
            [
                'idemptx-coalesce-request-v1',
                request.method,
                asgi.get('scheme', 'http'),
                asgi.get('root_path', ''),
                asgi['path'],
                _text(asgi.get('raw_path')),
                query,
                ['public' if settings.public else 'all', [pair for pair in headers if settings.in_key(pair[0])]],
                scope,
                hashlib.sha256(body).hexdigest(),
            ]
        )
        identity = None
        if self.ops is not None and self.ops.adapter.lua:
            identity = self.identities.get(
                route, partial(_route_identity, route, self.func.__module__, self.func.__qualname__)
            )
        remote = None
        if self._remote(identity):
            # Across processes, the namespace and what tells the route apart in each of them alike (see
            # _route_identity) stand for the app and the route.
            remote = _digest(['idemptx-coalesce-v1', self.namespace, cast('_RouteIdentity', identity).value, digest])
        # Within the process, the app and the route themselves: a request to another app or route never matches, even
        # with the same path. The request holds both while it is in a flight, so neither id is reused meanwhile.
        local = _digest(['idemptx-coalesce-local-v1', id(asgi.get('app')), id(route), digest])
        return local, remote, identity

    def _remote(self, identity: '_RouteIdentity | None') -> bool:
        """
        Whether requests to a route with `identity` may be coalesced across processes now: there is a Redis, not found
        to run no scripts (see idemptx.backend._coalescing._RedisCoalescing), and the route can be told apart alike in
        every process (see _route_identity), each class in it still found under its name, which its module may have
        bound to another object since the identity was made. Checked for each request (see _key), and again before
        each claim of a flight (see _claim), which a round that follows another one makes too.
        """
        if self.ops is None or not self.ops.adapter.lua:  # without Redis, or with one that runs no scripts
            return False
        if identity is None or not all(_found_by_name(kind) for kind in identity.classes):
            self._warn_once(
                'route_identity',
                'its route has a setting that cannot be encoded the same way in every process, such as a class made in '
                'a function, a type alias or a serializer in its response model, so its requests are coalesced within '
                'each event loop only',
            )
            return False
        return True

    async def _query(self, request: Request) -> list[str] | None:
        if self.settings.key_func is None:
            return ['raw', request.scope.get('query_string', b'').decode('latin-1')]
        custom = await _resolve_key_func(
            self.settings.key_func, self.settings.key_func_is_async, self.key_func_name, request
        )
        return None if custom is None else ['custom', custom]

    def _registry(self) -> _Registry:
        try:
            return self.registries.get()
        except LookupError:
            registry = _Registry()
            self.registries.set(registry)
            return registry

    async def _enter(self, key: str, digest: str | None, identity: '_RouteIdentity | None', req: _Req) -> Response:
        settings, hooks = self.settings, self.hooks
        req.deadline = None if settings.wait_timeout is None else hooks.clock() + settings.wait_timeout
        registry = self._registry()
        flight = registry.flights.get(key)
        if flight is not None and not _may_join(flight, digest):
            # The flight claims, or follows, a generation in Redis that this request may not get the outcome of: it goes
            # to a flight beside it, with the requests like it.
            key = _digest(['idemptx-coalesce-apart-v1', key, digest])
            flight = registry.flights.get(key)
        if flight is not None:
            return await self._wait(flight, req)
        limit = settings.max_in_flight
        if limit is not None and key not in registry.slots and len(registry.slots) >= limit:
            return await self.direct(req)
        predecessor = registry.finishing.get(key)
        after = None if predecessor is None else predecessor.done
        return await self._drive(self._open(registry, key, digest, identity, after, req.request), req)

    def _open(
        self,
        registry: _Registry,
        key: str,
        digest: str | None,
        identity: '_RouteIdentity | None',
        after: 'asyncio.Future[None] | None',
        request: Request,
    ) -> _Flight:
        """Registers a flight for `key`, which claims `digest` in Redis first, if there is one."""
        flight = registry.register(key, after)
        flight.request = request
        if digest is not None:
            flight.digest, flight.identity, flight.ops, flight.state = digest, identity, self.ops, 'claiming'
        return flight

    async def direct(self, req: _Req) -> Response:
        """
        Runs the endpoint for this request alone, as it would run without the decorator, but that it does not start for
        a request cancelled already (see _drive), and that a plain-function endpoint whose thread started runs to its
        end even if the request is cancelled meanwhile, as when a flight's driver runs it, so that no dependency it uses
        closes while it runs. Its response is then not rendered: nobody gets it.
        """
        if self.is_async:
            await checkpoint_if_cancelled()  # see _drive
            result = await _call_endpoint(self.func, True, req.args, req.kwargs)
        else:
            result, cancellation = await _call_endpoint_to_completion(
                self.func, False, req.args, req.kwargs, _may_always_start
            )
            if cancellation is not None:
                raise cancellation
        return await self._render(req, result)

    async def _render(self, req: _Req, result: Any) -> Response:
        return await render_response(result, request=req.request, endpoint=self.func, sub_response=req.sub_response)

    # ------------------------------------------------------------------------------------------------ waiting

    async def _wait(self, flight: _Flight, req: _Req) -> Response:
        """Waits in `flight` for its outcome, then gets the response, runs the endpoint alone, or drives."""
        req.flight = flight
        req.seq = flight.sends
        req.waiter = asyncio.get_running_loop().create_future()
        flight.waiting.append(req)
        flight.joined += 1
        kind, value = await self._queued(req)
        # The request left the queue: whatever happens from here on, an exception or a cancellation, is its own, and
        # there is nothing to undo.
        if kind == 'shared':
            return _follower_response(value)
        if kind == 'bypass':
            return await self.direct(req)
        return await self._drive(_flight_of(req), req)

    async def _queued(self, req: _Req) -> tuple[str, Any]:
        """
        Waits while `req` is in the queue of its flight, and returns what it left with. The only part of waiting that
        undoes anything: a request that leaves because of an exception or a cancellation takes itself out of the queue,
        or, if it was just handed the drive role, hands it on, then lets the exception go on.
        """
        waiter = cast('asyncio.Future[tuple[str, Any]]', req.waiter)
        try:
            if self.hooks.on_join is not None:
                self.hooks.on_join(req)
            if not await self._until(waiter, req):
                self._leave(req)
        except BaseException:
            if not waiter.done():
                self._leave(req)
            elif waiter.result()[0] == 'drive':
                self._pass_drive(cast(_Flight, req.flight), req, budgeted=False)
            raise
        return waiter.result()

    def _leave(self, req: _Req) -> None:
        """Takes `req` out of the queue of its flight and settles its waiter, in one step."""
        cast(_Flight, req.flight).waiting.remove(req)
        cast('asyncio.Future[tuple[str, Any]]', req.waiter).set_result(
            ('bypass', 'timeout' if self._expired(req) else 'left')
        )

    async def _until(self, future: 'asyncio.Future[Any]', req: _Req) -> bool:
        """Waits until `future` is done, and returns True, or until the deadline of `req` passes, and returns False."""
        while not future.done():
            if self._expired(req):
                return False
            deadline = req.deadline
            await self.hooks.wait({future}, None if deadline is None else max(0.0, deadline - self.hooks.clock()))
        return True

    def _expired(self, req: _Req) -> bool:
        return req.deadline is not None and self.hooks.clock() >= req.deadline

    def _give(self, req: _Req, kind: str, value: Any) -> bool:
        """
        Settles the waiter of `req`, which has just left its queue, with (kind, value), unless its deadline has passed by
        now: it then runs the endpoint itself, whatever it was to get. Returns whether it got (kind, value).
        """
        waiter = cast('asyncio.Future[tuple[str, Any]]', req.waiter)
        if self._expired(req):
            waiter.set_result(('bypass', 'timeout'))
            return False
        waiter.set_result((kind, value))
        return True

    # ------------------------------------------------------------------------------------------------ driving

    async def _drive(self, flight: _Flight, req: _Req) -> Response:
        """
        Drives `flight` once the flight before it with the same key, if any, is done: with Redis, claims its digest,
        follows the generation that another process runs, or runs the endpoint as the owner of a new one; without, or
        once Redis failed, runs the endpoint within the event loop. If the deadline of `req` passes before the endpoint
        starts, it hands the drive role on, with the state of the flight, and runs the endpoint alone.

        A request cancelled before the endpoint starts hands the drive role on, for free, and lets the cancellation go
        on. anyio 4 does not cancel a task whose wait is already over, such as for its body, its turn or the flight
        before it: it delivers the cancellation of its scope at the next await that checks for it, which is taken at the
        top of each step, right before the endpoint starts, and in `direct`. A claim or poll that was sent when the
        cancellation came sends nothing more, but its reply is waited for, shielded, and applied to the flight first
        (see _RedisOps.run).
        """
        flight.driver, req.flight = req, flight
        try:
            if self.hooks.on_drive is not None:
                self.hooks.on_drive(flight, req)
        except BaseException:
            self._pass_drive(flight, req, budgeted=False)
            raise
        while True:
            try:
                if flight.after is not None and await self._until(flight.after, req):
                    flight.after = None
                await checkpoint_if_cancelled()
            except BaseException:
                # The endpoint did not start: the next request drives, and waits for the flight before it in turn.
                self._pass_drive(flight, req, budgeted=False)
                raise
            if self._expired(req):
                self._pass_drive(flight, req, budgeted=False)
                return await self.direct(req)
            if flight.state == 'claiming':
                await self._claim(flight, req)
            elif flight.state == 'following':
                response = await self._follow(flight, req)
                if response is not None:
                    return response
                flight = _flight_of(req)  # the next round, which it drives (see _settle_remote)
            else:
                return await self._lead(flight, req)

    def _driving(self, flight: _Flight, req: _Req) -> Callable[[], bool]:
        """Whether `req` still drives `flight`: a Redis operation of anybody else is not sent."""
        return lambda: not flight.closed and flight.driver is req

    async def _claim(self, flight: _Flight, req: _Req) -> None:
        """
        Claims the digest of `flight` in Redis, with a new token, unless it did _MAX_REDIS_ROUNDS times already, or its
        route can no longer be coalesced across processes (see _remote): it then runs the endpoint within the event
        loop. A cancellation is raised once the reply is applied.

        What made the requests of a flight fit to be coalesced across processes when they joined it is checked again
        here, before each claim, as it may no longer hold: for a round that follows another one, which the requests
        that joined too late to get the outcome of the first go on in (see _settle_remote), and for a claim after one
        that came to nothing.
        """
        if flight.rounds >= _MAX_REDIS_ROUNDS or not self._remote(flight.identity):
            flight.state = 'local'
            return
        ops = cast(_RedisOps, flight.ops)
        digest = cast(str, flight.digest)
        flight.rounds += 1
        flight.sends += 1
        sent, token = flight.sends, uuid.uuid4().hex
        result = await ops.run(
            'claim',
            partial(ops.adapter.claim, digest, token),
            admit=True,
            guard=self._driving(flight, req),
            deadline=req.deadline,
            on_late=partial(self._release_late_owner, ops, digest, token),
        )
        if result.cancellation is None or result.reply.kind != 'stopped':
            self._apply_claim(flight, sent, token, result.reply)
        # else: stopped by the cancellation before the script ran: the request it hands the role to claims anew
        if result.cancellation is not None:
            self._pass_drive(flight, req, budgeted=False)  # the request it hands the role to runs the endpoint
            raise result.cancellation

    def _apply_claim(self, flight: _Flight, sent: int, token: str, reply: _Reply) -> None:
        if reply.kind == 'owner':
            flight.state, flight.gen, flight.value = 'owning', reply.gen, f'{reply.gen}.{token}'
            flight.heartbeat = _Detached(self._keep_alive(flight))
        elif reply.kind == 'follower':
            flight.state, flight.gen, flight.followed = 'following', reply.gen, self.hooks.clock()
            flight.confirm(sent)
        elif reply.kind != 'deadline':  # the request's deadline: the next driver claims, with a token of its own
            # Redis failed, is slow or runs no scripts, the breaker did not let the claim through, or Redis holds what
            # idemptx did not write.
            flight.state = 'local'

    @staticmethod
    def _release_late_owner(ops: '_RedisOps', digest: str, token: str, reply: _Reply) -> None:
        """A claim that was given up on made this process the owner after all: it gives that generation up."""
        if reply.kind == 'owner':
            gen = cast(str, reply.gen)
            ops.later(ops.run('release', partial(ops.adapter.release, digest, f'{gen}.{token}', gen)))

    async def _follow(self, flight: _Flight, req: _Req) -> Response | None:
        """
        Waits a while, then polls the generation that `flight` follows: returns the response of `req` once it has one,
        or None for the driver to go on with the flight, or with the next round of it, which `req.flight` then is.
        """
        try:
            waited = await self._poll_wait(flight, req)
        except BaseException:
            self._pass_drive(flight, req, budgeted=False)
            raise
        if not waited:
            return None
        ops = cast(_RedisOps, flight.ops)
        flight.sends += 1
        sent, gen = flight.sends, cast(str, flight.gen)
        result = await ops.run(
            'poll',
            partial(ops.adapter.poll, cast(str, flight.digest), gen, self.payload_limit),
            admit=True,
            guard=self._driving(flight, req),
            deadline=req.deadline,
        )
        reply = result.reply
        if result.cancellation is None or reply.kind != 'stopped':
            self._apply_poll(flight, sent, reply)
        # else: stopped by the cancellation before the script ran: the request it hands the role to polls on
        if result.cancellation is not None:
            self._pass_drive(flight, req, budgeted=False)
            raise result.cancellation
        if reply.kind not in ('ready', 'too_large', 'malformed'):
            return None
        return await self._settle_remote(flight, req, self._remote_outcome(reply, gen, req))

    def _apply_poll(self, flight: _Flight, sent: int, reply: _Reply) -> None:
        # 'closed': the generation's owner may have handed its response out already, so the reply confirms nobody; the
        # flight polls on for the outcome, which goes to the requests that an earlier reply confirmed.
        if reply.kind == 'pending':
            flight.confirm(sent)
        elif reply.kind == 'lost':
            flight.state = 'claiming'
        elif reply.kind not in ('ready', 'closed', 'too_large', 'malformed', 'deadline'):
            flight.state = 'local'

    async def _poll_wait(self, flight: _Flight, req: _Req) -> bool:
        """
        Waits until the next poll, the longer the flight has followed its generation (see _POLL_INTERVALS), or until
        the deadline of `req`, if that comes first. Returns whether the deadline has not passed.
        """
        followed = self.hooks.clock() - flight.followed
        interval = next(base for below, base in _POLL_INTERVALS if followed < below) * random.uniform(*_POLL_JITTER)
        if req.deadline is not None:
            interval = max(0.0, min(interval, req.deadline - self.hooks.clock()))
        await self.hooks.poll_wait(flight, interval)
        return not self._expired(req)

    async def _keep_alive(self, flight: _Flight) -> None:
        """
        The heartbeat of a generation that `flight` owns: refreshes its claim every _REDIS_LEASE / _HEARTBEAT_DIVISOR
        seconds, until the flight closes, or the claim is lost. A refresh is waited for until the next beat at most; a
        beat comes and goes without one while the last one has not returned. It belongs to the flight, not to the
        request that drives it: handing the drive role on does not stop it, but a driver cancelled while a
        plain-function endpoint runs does (see _cancelled), or while it closes the flight, which nobody can take on then
        (see _finalize), once it sees the cancellation: a refresh that it starts before then can still reach Redis (see
        _stop_heartbeat). If shutdown of the event loop cancels this task, no task replaces it, unlike the heartbeat of
        an idempotency lock: unless released or closed sooner, the claim expires _REDIS_LEASE seconds after the last
        successful claim or renewal, including a renewal already in transit that succeeds later.
        """
        ops = cast(_RedisOps, flight.ops)
        hooks = self.hooks
        refresh = partial(ops.adapter.refresh, cast(str, flight.digest), cast(str, flight.value), cast(str, flight.gen))
        state = cast(_DetachedState, _current_detached.get())
        period = _REDIS_LEASE / _HEARTBEAT_DIVISOR
        beat = hooks.clock()
        while True:
            beat = max(beat + period, hooks.clock())
            await hooks.beat_wait(flight, beat - hooks.clock())
            if state.calls:
                continue  # the last refresh has not returned
            result = await ops.run('refresh', refresh, guard=lambda: not flight.closed, deadline=beat + period)
            if result.cancellation is not None:
                raise result.cancellation
            if result.reply.kind == 'value' and result.reply.value != 1:
                logger.debug(
                    '@coalesce on %s: the claim of a generation in Redis was lost; the requests that wait for it in '
                    'this process still get its response.',
                    self.name,
                )
                return
            if result.reply.kind == 'stopped':
                return  # the flight closed

    async def _lead(self, flight: _Flight, req: _Req) -> Response:
        """Runs the endpoint for `flight`, if the deadline of `req` has not passed when it starts, and shares its result."""
        run = _Run(lambda: self._expired(req))
        endpoint = run.watch(self.func, self.is_async)
        error: BaseException | None = None
        try:
            result, cancellation = await _call_endpoint_to_completion(
                endpoint,
                self.is_async,
                req.args,
                req.kwargs,
                run.may_start,
                on_cancelled=partial(self._cancelled, flight, req),
            )
        except _LeaseLostBeforeStart:
            # The deadline passed while a plain-function endpoint waited for a worker thread: it never started.
            self._pass_drive(flight, req, budgeted=False)
            return await self.direct(req)
        except asyncio.CancelledError as exc:
            flight.starts += run.started
            if not run.raised:
                # Its result is lost, if it started: the next request runs it, as many times as _MAX_HANDOFFS allows.
                # With Redis, the generation the flight owns stays its own: its heartbeat goes on.
                self._pass_drive(flight, req, budgeted=run.started)
                raise
            # The endpoint ran to its end, and raised, after the cancellation reached the request: an exception is
            # never shared.
            self._cancelled(flight, req)
            error = exc
        except BaseException as exc:
            flight.starts += run.started
            error = exc
        if error is not None:
            await self._fail(flight, req, error)
        flight.starts += 1
        if cancellation is None:
            return await self._conclude(flight, req, result)
        self._cancelled(flight, req)
        await self._conclude_cancelled(flight, req, result, cancellation)

    @staticmethod
    def _cancelled(flight: _Flight, req: _Req) -> None:
        """
        The driver `req` of `flight` was cancelled while the endpoint ran, and lets it run to its end (see
        _call_endpoint_to_completion): its response still goes to the requests that wait in this process, but from then
        on it starts no Redis command but RELEASE. If the flight owns a generation, it stops keeping it alive there and
        then, and never closes it to publish an outcome (see _finalize): RELEASE gives it up once the flight closed, or
        its claim expires first, and the processes that joined it claim again. Called the moment the cancellation
        arrives while the endpoint runs, and again once the endpoint has given a result (first then, for a cancellation
        that arrived as it returned).
        """
        req.cancelled = True
        _Coalescer._stop_heartbeat(flight)

    @staticmethod
    def _stop_heartbeat(flight: _Flight) -> None:
        """
        Stops the heartbeat of the generation that `flight` owns, if it has one: a cancelled driver keeps it alive no
        more (see _cancelled and _finalize).

        This happens once the driver sees its cancellation, not the moment the cancellation is issued: the heartbeat
        runs in a task of its own, which a cancellation of the driver does not reach, and which may run first, when the
        driver's wait was over already as the cancellation came. A REFRESH that the heartbeat started before then, or
        the SCRIPT LOAD of its next step, can still reach Redis, and a REFRESH that runs while the claim is still held
        renews it. This is an accepted boundary, which harms nobody: the driver then releases the generation, or closes
        it, as it would have, and the processes that joined it claim again, or get its outcome.
        """
        if flight.heartbeat is not None:
            _abandon(flight.heartbeat)
            flight.heartbeat = None

    async def _conclude(self, flight: _Flight, req: _Req, result: Any) -> Response:
        """
        Renders the response of the driver `req`, then seals `flight`, closes its generation in Redis if it owns one
        (see _finalize), and closes it with what the others get of it. Returns the driver's own response, background
        tasks included; a cancellation received while the generation closed is raised once the others have what they
        get.
        """
        hooks = self.hooks
        error: BaseException | None = None
        try:
            response = await self._render(req, result)
            if hooks.before_seal is not None:
                await hooks.before_seal(flight)
            outcome = self._classify(response, req) if flight.waiting else _NO_WAITERS
        except asyncio.CancelledError:
            self._pass_drive(flight, req, budgeted=True)  # the result is lost
            raise
        except BaseException as exc:
            error = exc
        if error is not None:
            await self._fail(flight, req, error)
        flight.registry.seal(flight)
        cancellation = None
        try:
            if hooks.before_terminal is not None:
                await hooks.before_terminal(flight)
            outcome, cancellation = await self._finalize(flight, req, outcome, response)
        finally:
            self._retire(flight, req, outcome)
        if cancellation is not None:
            raise cancellation
        return response

    async def _fail(self, flight: _Flight, req: _Req, error: BaseException) -> NoReturn:
        """
        The endpoint, or rendering its result, raised `error`, which is never shared: seals `flight`, tells the
        processes that joined its generation, if it owns one, to run the endpoint themselves (see _finalize), closes it,
        and raises `error`, or a cancellation received meanwhile, caused by it. For a BaseException that is neither an
        Exception nor a cancellation, such as KeyboardInterrupt, nothing more goes to Redis: its claim expires.
        """
        flight.registry.seal(flight)
        cancellation = None
        if isinstance(error, Exception | asyncio.CancelledError):
            _, cancellation = await self._finalize(flight, req, _EXCEPTION, None)
        else:
            flight.finalized = True
        self._retire(flight, req, _EXCEPTION)
        if cancellation is not None and not isinstance(error, asyncio.CancelledError):
            raise _from(cancellation, error)
        raise error

    async def _finalize(
        self, flight: _Flight, req: _Req, outcome: _Outcome, response: Response | None
    ) -> tuple[_Outcome, BaseException | None]:
        """
        Closes the generation that a sealed `flight` owns in Redis, if it owns one, before anybody gets its response, so
        that no request that arrives once somebody has it can join that generation: FINISH, within _REDIS_OP_TIMEOUT.
        If another process joined it, FINISH leaves a mark that its followers wait on, and the payload of the outcome is
        kept for _retire, which publishes it in the background once the flight closed: only the processes that joined
        the generation before it closed can read it. Returns the outcome, now classified if nobody waited locally but
        another process joined, and the cancellation received meanwhile.

        Records whether FINISH came to a known end (`finalized`). If not, nothing is published, as a FINISH that
        reaches Redis late could not close the generation before the response was handed out: closing the flight
        releases the generation instead, and the processes that joined it claim again. A driver that was cancelled
        while the endpoint ran (see _cancelled) sends no FINISH, which is then not even prepared: the generation is
        released the same way.

        A driver cancelled while it closes the generation, as FINISH is sent or while its reply is on its way, stops the
        heartbeat once it sees the cancellation (`on_cancelled`; a refresh that the heartbeat started before then can
        still reach Redis, see _stop_heartbeat): the flight is sealed, and nobody can take the drive role on. The reply
        to a FINISH sent already is still waited for, and applied: an outcome is published as above, if FINISH came to a
        known end and another process joined, or the generation released.
        """
        if flight.state != 'owning' or req.cancelled:
            return outcome, None
        ops = cast(_RedisOps, flight.ops)
        digest, value, gen = cast(str, flight.digest), cast(str, flight.value), cast(str, flight.gen)
        result = await ops.run(
            'finish',
            partial(ops.adapter.finish, digest, value, gen),
            guard=self._driving(flight, req),
            on_cancelled=partial(self._stop_heartbeat, flight),
        )
        reply = result.reply
        flight.finalized = reply.kind == 'value'
        if reply.kind == 'value' and reply.value == 1:
            if outcome is _NO_WAITERS:
                outcome = self._classify(cast(Response, response), req)
            flight.payload = self._payload(gen, outcome)
        return outcome, result.cancellation

    def _payload(self, gen: str, outcome: _Outcome) -> str:
        """The payload of `outcome` in Redis: a bypass marker for anything but a snapshot that fits."""
        if isinstance(outcome, _Snapshot):
            payload = _encode_payload(gen, outcome.status_code, outcome.raw_headers, outcome.body, outcome.vary)
            if len(payload) <= self.payload_limit:
                return payload
        return _encode_bypass(gen)

    async def _conclude_cancelled(
        self, flight: _Flight, req: _Req, result: Any, cancellation: BaseException
    ) -> NoReturn:
        """
        Hands out the result of an endpoint that ran to its end although its driver was cancelled (see
        _call_endpoint_to_completion), then re-raises that cancellation, the same exception.

        The steps run in a task of their own (see _conclude), which neither this cancellation nor a later one
        interrupts, and which the request waits for for at most _CLEANUP_TIMEOUT seconds: they render the response and
        hand it to the requests that wait in this process, and send no Redis command but the RELEASE of the generation
        that the flight owns, if it does (see _cancelled). If they have not finished by then, the request stops waiting
        for them (see _abandon) and closes the flight itself: the requests waiting for it run the endpoint themselves,
        and the steps, if they go on, change nothing (see _Registry.seal and _retire) and send nothing to Redis (see
        _RedisOps.run).
        """
        work = _Detached(self._conclude(flight, req, result))
        await _wait_shielded(work.task, _CLEANUP_TIMEOUT)  # a later cancellation adds nothing: this one is re-raised
        if not work.task.done():
            _abandon(work)
            self._retire(flight, req, _Bypass('cleanup_timeout'))
            logger.warning(
                '@coalesce on %s: handing out the response of a cancelled request did not finish within %.1fs; the '
                'requests that waited for it ran the endpoint themselves.',
                self.name,
                _CLEANUP_TIMEOUT,
            )
            raise cancellation
        try:
            work.task.result()
        except BaseException as caught:  # also a CancelledError of its own
            error = caught
        else:
            raise cancellation
        raise _from(cancellation, error)

    def _pass_drive(self, flight: _Flight, req: _Req | None, *, budgeted: bool) -> None:
        """
        Called by the driver `req` of `flight` as it leaves, or with None for the next round of a flight, which nobody
        drives yet (see _settle_remote): hands the drive role, with the flight's state, to the first request in the
        queue that can take it, one whose generation was confirmed first if the flight follows one, or closes the flight
        if none can, or if the endpoint started 1 + _MAX_HANDOFFS times already and `budgeted` says that this counts. No
        await: the request leaves right after. Does nothing if `req` is not the flight's driver any more, or the flight
        is closed.
        """
        if flight.closed or flight.driver is not req:
            return
        if budgeted and flight.starts >= 1 + _MAX_HANDOFFS:
            self._retire(flight, req, _Bypass('exhausted'))
            return
        while flight.waiting:
            other = self._next_driver(flight)
            if self._give(other, 'drive', flight):
                flight.driver = other  # it was the driver until here, so that _retire above could close the flight
                flight.handoffs += 1
                return
        self._retire(flight, req, _Bypass('alone'))

    @staticmethod
    def _next_driver(flight: _Flight) -> _Req:
        """Takes the request to hand the drive role to out of the queue."""
        if flight.state == 'following':
            for other in flight.waiting:
                if other.confirmed == flight.gen:
                    flight.waiting.remove(other)
                    return other
        return flight.waiting.popleft()

    def _retire(self, flight: _Flight, req: _Req | None, outcome: _Outcome) -> None:
        """
        Closes `flight` and hands `outcome` to every request still waiting, in one step: only its driver `req` can, and
        only once. Every way a flight ends goes through here. With Redis, it stops the heartbeat, then, if the flight
        owns a generation, sends what is left of ending it in the background (see _end_later).
        """
        if flight.closed or flight.driver is not req:
            return
        flight.closed = True
        flight.registry.unregister(flight)
        if flight.heartbeat is not None:
            _abandon(flight.heartbeat)
        waiting = list(flight.waiting)
        flight.waiting.clear()
        for other in waiting:
            if isinstance(outcome, _Snapshot):
                self._give_snapshot(flight, other, outcome)
            else:
                self._give(other, 'bypass', outcome.reason)
        flight.driver = None
        flight.done.set_result(None)
        if flight.state == 'owning' and (flight.payload is not None or not flight.finalized):
            cast(_RedisOps, flight.ops).later(self._end_later(flight, flight.payload))
        if logger.isEnabledFor(logging.DEBUG):
            self._log_flight(flight, outcome)

    @staticmethod
    async def _end_later(flight: _Flight, payload: str | None) -> None:
        """
        What a closed flight still sends to Redis for the generation it owns, in the background, each operation within
        _REDIS_OP_TIMEOUT: `payload`, its outcome, over the mark that FINISH left, if another process joined the
        generation (see _finalize); if there is none (FINISH did not come to a known end, or was never sent, as when
        its driver was cancelled, or the drive role was handed on too many times before the endpoint gave a result),
        or the outcome could not be published, a RELEASE, which ends the generation without an outcome, so that its
        followers claim again.
        """
        ops = cast(_RedisOps, flight.ops)
        digest, value, gen = cast(str, flight.digest), cast(str, flight.value), cast(str, flight.gen)
        if payload is not None:
            reply = (await ops.run('publish', partial(ops.adapter.publish, digest, value, gen, payload))).reply
            if reply.kind == 'value':
                return
        await ops.run('release', partial(ops.adapter.release, digest, value, gen))

    def _give_snapshot(self, flight: _Flight, req: _Req, snapshot: _Snapshot) -> None:
        if not _vary_matches(snapshot, req):
            self._give(req, 'bypass', 'vary')
        elif self._give(req, 'shared', snapshot):
            flight.shared += 1

    def _log_flight(self, flight: _Flight, outcome: _Outcome) -> None:
        """
        One DEBUG line for `flight`, once it is closed, whether requests waited for it or not: one for each group of
        requests with one key, which counts every time the endpoint started for it, not one for each run.
        """
        if isinstance(outcome, _Snapshot):
            label = 'shared'
        else:
            label = 'exhausted' if outcome.reason == 'exhausted' else f'bypass:{outcome.reason}'
        request = cast(Request, flight.request)
        if flight.digest is None:
            logger.debug(
                '@coalesce %s %s (local): %d requests waited, %d got the shared response, outcome %s; the endpoint '
                'started %d times, the drive role was handed on %d times, in %.3fs.',
                request.method,
                _route_template(request),
                flight.joined,
                flight.shared,
                label,
                flight.starts,
                flight.handoffs,
                time.monotonic() - flight.opened,
            )
            return
        # An attempt to claim the digest is counted whether the claim reached Redis or not (the breaker, a deadline or a
        # stop may keep it back): not the commands sent, which polls make more of, and a script that Redis lost too.
        logger.debug(
            '@coalesce %s %s (redis): %d requests waited, %d got the shared response, outcome %s; the endpoint started '
            '%d times, the drive role was handed on %d times, %d attempts to claim the run in Redis, in %.3fs.',
            request.method,
            _route_template(request),
            flight.joined,
            flight.shared,
            label,
            flight.starts,
            flight.handoffs,
            flight.rounds,
            time.monotonic() - flight.opened,
        )

    # ------------------------------------------------------------------------------------------------ Redis outcomes

    async def _settle_remote(self, flight: _Flight, req: _Req, outcome: _Outcome) -> Response | None:
        """
        Hands out the outcome of the generation that `flight` followed, which its driver `req` polled, in one step: a
        snapshot to each request that a reply showed that generation still running to after it joined (see
        _Flight.confirm), or whose deadline passed (which then runs the endpoint itself); anything else to all of them.
        The others, which joined too late to get it, go on in the next round of the flight, with their deadlines: a new
        flight with the same key, registered in the same step, which `req` drives if it is one of them, or else the
        first of them that can (see _pass_drive).

        Returns the response of `req`, or None if it drives the next round.
        """
        if isinstance(outcome, _Bypass):
            self._retire(flight, req, outcome)
            return await self.direct(req)
        gen = flight.gen
        later = [other for other in flight.waiting if other.confirmed != gen and not self._expired(other)]
        for other in flight.waiting:
            if other not in later:
                self._give_snapshot(flight, other, outcome)
        flight.waiting.clear()
        expired = self._expired(req)
        mine = req.confirmed == gen and not expired and _vary_matches(outcome, req)
        flight.shared += mine
        driver_next = req.confirmed != gen and not expired
        self._retire(flight, req, outcome)
        if later or driver_next:
            fresh = self._open(
                flight.registry, flight.key, flight.digest, flight.identity, None, cast(Request, flight.request)
            )
            for other in later:
                other.flight, other.seq, other.confirmed = fresh, 0, None
                fresh.waiting.append(other)
            fresh.joined = len(later)
            if driver_next:
                fresh.driver, req.flight, req.seq, req.confirmed = req, fresh, 0, None
                return None
            self._pass_drive(fresh, None, budgeted=False)
        if mine:
            return _follower_response(outcome)
        return await self.direct(req)

    def _remote_outcome(self, reply: _Reply, gen: str, req: _Req) -> _Outcome:
        """
        What a poll that did not say 'pending' or 'lost' came to: a snapshot of the response that the owner shared, if
        this endpoint would share it too (see _classify), or a reason for the requests that wait to run the endpoint
        themselves: the owner said so, or its payload was too large, not what idemptx writes, or not to share here.
        """
        if reply.kind != 'ready':
            return _Bypass(reply.kind)
        try:
            remote = _decode_payload(cast(str, reply.payload), gen)
            if remote is None:
                return _Bypass('remote')
            vary = _vary_of_payload(remote)
        except _CoalesceMalformed:
            self._warn_once(
                'payload',
                'a response that another process shared through Redis was not in the format that idemptx writes, so '
                'the requests that waited for it ran the endpoint themselves',
            )
            return _Bypass('malformed')
        raw_headers, body = remote.raw_headers, remote.body
        if (
            not self.settings.shares_status(remote.status_code)
            or self._header_refusal(raw_headers, vary, req.request.method, len(body)) is not None
            or not {name for name in vary if not self.settings.in_key(name)} <= {name for name, _ in remote.vary}
        ):
            return _Bypass('remote_policy')
        return _Snapshot(remote.status_code, raw_headers, body, remote.vary)

    # ------------------------------------------------------------------------------------------------ sharing

    def _classify(self, response: Response, leader: _Req) -> _Outcome:
        """What can be shared of the driver's response: a snapshot of it, or why it cannot be."""
        reason, body = self._body_refusal(response)
        if reason is None:
            raw_headers = tuple((bytes(name), bytes(value)) for name, value in response.raw_headers)
            vary = _vary_names(raw_headers)
            reason = self._header_refusal(raw_headers, vary, leader.request.method, memoryview(body).nbytes)
        if reason is not None:
            self._note_unshared(reason)
            return _Bypass(reason)
        digests = tuple((name, _vary_digest(name, leader.headers)) for name in vary if not self.settings.in_key(name))
        return _Snapshot(response.status_code, raw_headers, bytes(body), digests)

    def _body_refusal(self, response: Response) -> tuple[str | None, Any]:
        if not self.settings.shares_status(response.status_code):
            return 'status', None
        if isinstance(response, StreamingResponse | FileResponse):
            return 'streaming', None
        if type(response).__call__ is not Response.__call__:
            return 'custom_call', None
        body = getattr(response, 'body', None)
        if not isinstance(body, bytes | bytearray | memoryview):
            return 'body_type', None
        if getattr(response, 'background', None) is not None:
            return 'background', None
        return None, body

    def _header_refusal(
        self, raw_headers: tuple[tuple[bytes, bytes], ...], vary: list[str], method: str, body_size: int
    ) -> str | None:
        if any(name.lower() == b'set-cookie' for name, _ in raw_headers):
            return 'set_cookie'
        if '*' in vary or len(vary) > _MAX_VARY_NAMES:
            return 'vary'
        if len(raw_headers) > _MAX_SHARED_HEADERS:
            return 'headers'
        if not _content_length_matches(raw_headers, method, body_size):
            return 'content_length'
        if self.settings.public and _is_private(raw_headers):
            return 'private'
        if body_size + sum(len(name) + len(value) for name, value in raw_headers) > self.settings.max_response_bytes:
            return 'too_large'
        return None

    def _note_unshared(self, reason: str) -> None:
        message = _UNSHARED_WARNINGS.get(reason)
        if message is None:
            logger.debug('@coalesce on %s: the response was not shared (%s).', self.name, reason)
        else:
            self._warn_once(reason, message + '; the requests that waited for it ran the endpoint themselves')

    def _warn_once(self, reason: str, message: str) -> None:
        if reason not in self.warned:
            self.warned.add(reason)
            logger.warning('@coalesce on %s: %s. This is logged once per endpoint.', self.name, message)


class _Run:
    """
    One run of the endpoint by the driver of a flight: whether it started, and whether it raised an exception of its own
    (a cancellation is not one). For a plain-function endpoint, its worker thread records them before the request reads
    them.
    """

    __slots__ = ('_expired', 'raised', 'started')

    def __init__(self, expired: Callable[[], bool]) -> None:
        self._expired = expired
        self.started = False
        self.raised = False

    def may_start(self) -> bool:
        """
        Whether the endpoint may start now: its driver's deadline has not passed. Checked right before it starts, in its
        worker thread for a plain function, which may have waited for a thread past the deadline.
        """
        if self._expired():
            return False
        self.started = True
        return True

    def watch(self, func: Callable[..., Any], is_async: bool) -> Callable[..., Any]:
        """`func`, recording whether it raises."""
        if is_async:

            async def run_async(*args: Any, **kwargs: Any) -> Any:
                try:
                    return await func(*args, **kwargs)
                except asyncio.CancelledError:
                    raise
                except BaseException:
                    self.raised = True
                    raise

            return run_async

        def run_sync(*args: Any, **kwargs: Any) -> Any:
            try:
                return func(*args, **kwargs)
            except BaseException:
                self.raised = True
                raise

        return run_sync


def _may_join(flight: _Flight, digest: str | None) -> bool:
    """
    Whether a request whose digest in Redis is `digest` (None if it is coalesced within the event loop only) may wait
    for `flight`, which has its key: if the flight runs the endpoint within the event loop, for good, or claims, or
    follows, the very digest in Redis that the request would. A request whose route could be coalesced across
    processes when the flight opened, and no longer can (see _Coalescer._remote), or whose Redis was found to run no
    scripts since, must not get the outcome of a generation of another process.
    """
    return flight.state == 'local' or flight.digest == digest


def _flight_of(req: _Req) -> _Flight:
    """The flight that `req` belongs to now: it may have gone on to the next round of the one it joined."""
    return cast(_Flight, req.flight)


def _may_always_start() -> bool:
    return True


def _header_lines(raw: object) -> tuple[tuple[bytes, bytes], ...] | None:
    """
    The header lines of a request's ASGI scope, copied, in their order, each name with its case: None if they are not a
    list or tuple of (name, value) pairs of bytes, which ASGI servers give and middlewares must keep to.
    """
    if not isinstance(raw, list | tuple):
        return None
    lines: list[tuple[bytes, bytes]] = []
    for line in raw:
        if not isinstance(line, list | tuple) or len(line) != 2:
            return None
        name, value = line
        if not isinstance(name, bytes) or not isinstance(value, bytes):
            return None
        lines.append((name, value))
    return tuple(lines)


def _body_size_known(lines: tuple[tuple[bytes, bytes], ...]) -> bool:
    """Whether the request says how large its body is, and no larger than _MAX_REQUEST_BODY."""
    if any(name.lower() == b'transfer-encoding' for name, _ in lines):
        return False
    lengths = [value for name, value in lines if name.lower() == b'content-length']
    if not lengths:
        return True
    length = _decimal(lengths[0].decode('latin-1')) if len(lengths) == 1 else None
    return length is not None and length <= _MAX_REQUEST_BODY


def _decimal(text: str) -> int | None:
    """A Content-Length, if it is one: ASCII digits, few enough for int() never to refuse them."""
    if text.isascii() and text.isdigit() and len(text) <= 18:
        return int(text)
    return None


async def _read_body(request: Request) -> bytes | None:
    """The request's body, or None if it is larger than _MAX_REQUEST_BODY, or a dependency read it as a stream."""
    try:
        body = await request.body()
    except RuntimeError:  # the stream was consumed: what would be read now is not the request's body
        return None
    return body if len(body) <= _MAX_REQUEST_BODY else None


def _digest(value: object) -> str:
    """SHA-256 of `value` as JSON, ASCII only: every part of a key is a str, an int, None or a list of those."""
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, separators=(',', ':')).encode('ascii')).hexdigest()


def _text(value: bytes | None) -> str | None:
    """Bytes as text, one character for each byte (latin-1), or None."""
    return None if value is None else value.decode('latin-1')


def _vary_names(raw_headers: tuple[tuple[bytes, bytes], ...]) -> list[str]:
    """The header names that the Vary lines of a response name, lowercase, once each, sorted."""
    names = {
        part.strip().lower()
        for name, value in raw_headers
        if name.lower() == b'vary'
        for part in value.decode('latin-1').split(',')
    }
    names.discard('')
    return sorted(names)


def _vary_of_payload(remote: _RemoteResponse) -> list[str]:
    """
    The names that the Vary header of a response shared through Redis holds. Raises _CoalesceMalformed unless its
    digests are what a writer makes (see _Coalescer._classify): at most _MAX_VARY_NAMES, each name once, each named by
    that header.
    """
    vary = _vary_names(remote.raw_headers)
    names = [name for name, _ in remote.vary]
    if len(names) > _MAX_VARY_NAMES or len(set(names)) < len(names) or not set(names) <= set(vary):
        raise _CoalesceMalformed('vary')
    return vary


def _vary_digest(name: str, headers: tuple[tuple[bytes, bytes], ...]) -> str:
    """
    A digest of the values of the request header `name`, in their order: a list with its length and that of each value,
    so that ('ab', 'c') never matches ('a', 'bc'), nor no header one with an empty value.
    """
    wanted = name.encode('latin-1')
    values = [value.decode('latin-1') for key, value in headers if key.lower() == wanted]
    return _digest(['idemptx-vary-v1', name, values])


def _vary_matches(snapshot: _Snapshot, req: _Req) -> bool:
    return all(_vary_digest(name, req.headers) == digest for name, digest in snapshot.vary)


def _content_length_matches(raw_headers: tuple[tuple[bytes, bytes], ...], method: str, body_size: int) -> bool:
    """At most one Content-Length, a number, and, but for HEAD, the size of the body."""
    values = [value for name, value in raw_headers if name.lower() == b'content-length']
    if not values:
        return True
    length = _decimal(values[0].decode('latin-1')) if len(values) == 1 else None
    return length is not None and (method == 'HEAD' or length == body_size)


def _is_private(raw_headers: tuple[tuple[bytes, bytes], ...]) -> bool:
    """Whether a Cache-Control line of a response has the private directive."""
    return any(
        directive.split('=', 1)[0].strip().lower() == 'private'
        for name, value in raw_headers
        if name.lower() == b'cache-control'
        for directive in value.decode('latin-1').split(',')
    )


def _follower_response(snapshot: _Snapshot) -> Response:
    """A Response of its own for a request that gets a shared response: its headers are a list of its own."""
    response = Response(content=b'', status_code=snapshot.status_code)
    response.raw_headers = list(snapshot.raw_headers)  # before anything reads response.headers, which wraps the list
    response.body = snapshot.body
    return response


def _key_func_problem(value: object) -> str | None:
    """What is wrong with a value that key_func returned, as a fixed category, or None if it is a valid key."""
    problem = _key_scope_problem(value)
    if problem is None and len(str.encode(cast(str, value), 'utf-8')) > _MAX_KEY_FUNC_BYTES:
        return 'too long'
    return problem


async def _resolve_key_func(key_func: CoalesceKeyFunc, is_async: bool, name: str, request: Request) -> str | None:
    """
    Calls key_func(request) once and returns its result, as a plain str, if it is valid, or None if it returned None.

    The same steps as _resolve_key_scope, in the same order, but for what a valid result is: a cancellation that the call
    or what it returned held back is taken first, and raised instead of the result, which is disposed of (see _dispose);
    an HTTPException is passed on; anything else that it raises, or returns but None or a non-blank str that can be
    encoded as UTF-8 in at most _MAX_KEY_FUNC_BYTES, is logged as an error, without the value or the exception's
    message, and raised as a RuntimeError with a fixed message.
    """
    result, error = await _call_key_scope(cast(KeyScope, key_func), is_async, request)
    cancellation = await _take_pending_cancellation()
    if cancellation is not None:
        _dispose(result)
        raise cancellation
    try:
        await checkpoint()  # yields, even when nothing cancelled the request: a Task.cancel() is delivered there
    except asyncio.CancelledError:
        _dispose(result)
        raise
    if error is not None:
        if issubclass(type(error), StarletteHTTPException):
            raise error
        problem: str | None = 'raised'
        type_name = cast(_WaitFailed, error).type_name if type(error) is _WaitFailed else _type_name(error)
    else:
        if result is None:
            return None
        type_name = _type_name(result)
        try:
            problem = _key_func_problem(result)
            if problem is None:
                return str.__str__(cast(str, result))
        except Exception:
            problem = 'invalid result'
        _dispose(result)
    logger.error(
        'key_func %s failed for %s %s: %s (%s). The request was answered with an error before ' + _BEFORE + '.',
        name,
        request.method,
        _route_template(request),
        problem,
        type_name,
    )
    raise RuntimeError(_KEY_FUNC_FAILED) from None


# ------------------------------------------------------------------------------------------------ Redis

_RedisAdapter: TypeAlias = _SyncRedisCoalescing | _AsyncRedisCoalescing


class _Result(NamedTuple):
    """
    What _RedisOps.run came to: the reply, and the first cancellation that the request received while it waited for
    it, which the caller raises once it has applied the reply.
    """

    reply: _Reply
    cancellation: BaseException | None


_STOPPED = _Reply('stopped')
_OPEN = _Reply('open')


class _Breaker:
    """
    The circuit breaker of one backend object, which every event loop of the process shares: closed, then, once a claim
    or poll failed, open for _BREAKER_OPEN seconds, during which claims and polls do not go to Redis; then half-open,
    when one of them at a time goes through, as a probe, whose outcome closes or opens it again.

    A ticket (see admit) says what the operation it was given to was let through as: ('closed', epoch) or ('probe', n).
    The epoch changes with every change of state, so that only a ticket of the current epoch, or the current probe,
    changes anything: an operation let through before the breaker opened, whose failure arrives once a probe closed it
    again, does not open it once more. An operation that sent nothing hands its probe back.
    """

    def __init__(self, name: str) -> None:
        self.name = name  # the class of the backend, for the log
        self.clock: Callable[[], float] = time.monotonic
        self.lock = threading.Lock()
        self.state = 'closed'
        self.epoch = 0
        self.until = 0.0
        self.probe: tuple[str, int] | None = None
        self.probes = 0

    def admit(self) -> tuple[str, int] | None:
        """A ticket for one claim or poll, or None if it must not go to Redis."""
        with self.lock:
            if self.state == 'closed':
                return ('closed', self.epoch)
            if self.clock() < self.until or self.probe is not None:
                return None
            self.probes += 1
            self.probe = ('probe', self.probes)
            return self.probe

    def done(self, ticket: tuple[str, int], settled: str, kind: str) -> None:
        """Settles `ticket`, once: 'ok' (Redis answered), 'unsent' (nothing was learned of it) or 'failed'."""
        with self.lock:
            if ticket[0] == 'closed':
                change = 'open' if settled == 'failed' and self.state == 'closed' and ticket[1] == self.epoch else None
            elif ticket != self.probe:
                change = None
            elif settled == 'unsent':
                self.probe = None
                change = None
            else:
                change = 'closed' if settled == 'ok' else 'open'
            if change is not None:
                self.state, self.epoch, self.probe = change, self.epoch + 1, None
                self.until = self.clock() + _BREAKER_OPEN
        if change == 'open':
            logger.warning(
                '@coalesce: Redis of a %s failed (%s); for the next %.0fs, requests are coalesced within each event '
                'loop only.',
                self.name,
                kind,
                _BREAKER_OPEN,
            )
        elif change == 'closed':
            logger.info(
                '@coalesce: Redis of a %s answered again; requests are coalesced across processes again.', self.name
            )


def _nothing() -> None:
    """Does nothing: what a request that was cancelled has to do but stop, by default."""


async def _taking_cancellation(on_cancelled: Callable[[], None]) -> BaseException | None:
    """_take_pending_cancellation, which calls `on_cancelled` if it takes one."""
    cancellation = await _take_pending_cancellation()
    if cancellation is not None:
        on_cancelled()
    return cancellation


async def _wait_stopping_once_cancelled(
    task: 'asyncio.Future[Any]', timeout: float, stop: Callable[[], None]
) -> BaseException | None:
    """
    _wait_shielded, but that the first cancellation, of either kind, calls `stop` the moment it arrives: the wait goes
    on, shielded, for what is left of `timeout`. Until then it does not wait shielded, so that the cancellation of an
    anyio scope reaches it, which a shield would hold back until it ends. Returns that cancellation, or None.
    """
    deadline = time.monotonic() + timeout
    try:
        await asyncio.wait({task}, timeout=timeout)
    except asyncio.CancelledError as exc:
        stop()
        await _wait_shielded(task, max(0.0, deadline - time.monotonic()))  # a later cancellation adds nothing
        return exc
    return None


class _RedisCall:
    """
    One step of an operation of _RedisOps.run, one command (see idemptx.backend._coalescing._next_step), in a _Detached
    of its own, so that waiting for it and seeing its reply are apart: the request waits for it for a time only (see
    wait), and gives up on it then (see give_up), whereas the step goes on until it returns, and its reply, if it comes
    late, goes to `on_late`. Whatever the adapter raises is a reply of the task (see _run): the wait never raises it.
    Once the request is cancelled, the step sends nothing if it has not yet, but its reply to what it sent already is
    still waited for, and applied.

    It is registered with the work it is made in (`parent`, see _DetachedState) until its task ends, so that stopping
    that work gives up on it (see drop), and the heartbeat sees that its last refresh has not returned.
    """

    __slots__ = ('budget', 'consumer', 'on_late', 'parent', 'reaper', 'sync', 'work')

    def __init__(
        self,
        op: str,
        operation: Callable[..., Any],
        step: str,
        budget: _OpBudget,
        *,
        sync: bool,
        hooks: _Hooks,
        on_late: Callable[[_Reply], None] | None,
        parent: _DetachedState | None,
    ) -> None:
        self.budget = budget
        self.sync = sync
        self.on_late = on_late
        self.parent = parent
        self.consumer = 'waiting'  # then 'taken' or 'given_up', on the event loop only: one of the two, once
        self.reaper: asyncio.TimerHandle | None = None
        self.work = _Detached(self._run(op, partial(operation, step=step, budget=budget), step, hooks))
        self.work.task.add_done_callback(self._ended)
        if parent is not None:
            parent.calls.add(self)

    async def _run(self, op: str, send: Callable[[], Any], step: str, hooks: _Hooks) -> _Reply:
        try:
            if step == _RUN and hooks.before_redis is not None:  # once for each operation
                await hooks.before_redis(op)
            if self.sync:
                reply = await _run_in_own_thread(send, _coalesce_limiter())
            else:
                reply = await send()
        except _CoalesceUnavailable as exc:
            return _Reply(exc.kind)
        except _CoalesceMalformed:
            return _Reply('malformed')
        except Exception:
            return _Reply('error')  # anything else the adapter raises: a failure, as a reply
        # None: the call was dropped before its thread started it (see _BackendCall.run).
        return _STOPPED if reply is None else cast(_Reply, reply)

    async def wait(
        self, limit: float, gave_up: str, on_cancelled: Callable[[], None] = _nothing
    ) -> tuple[_Reply, BaseException | None]:
        """
        Waits for the reply for at most `limit` seconds, and returns it, or _Reply(gave_up) if it did not come in time,
        and the first cancellation received meanwhile, or None. Never raises. A cancellation keeps the step from sending
        its command there and then, if it has not yet (see _OpBudget.check), and calls `on_cancelled`, and the wait goes
        on, shielded, for the reply to the one it sent already.
        """
        task = self.work.task
        cancellation = await _wait_stopping_once_cancelled(task, limit, partial(self._stop_sending, on_cancelled))
        if self.consumer == 'waiting' and task.done() and not task.cancelled():
            self.consumer = 'taken'
            if cancellation is not None and isinstance(task.exception(), KeyboardInterrupt | SystemExit):
                # asyncio raised it out of the event loop already, from the step's own task. Raised again by a request
                # that is cancelled as the loop ends, it would cut that end short, and nobody would retrieve it.
                return _STOPPED, cancellation
            return task.result(), cancellation
        kind = 'stopped' if self.consumer == 'given_up' else gave_up  # given up on by its parent meanwhile
        self.give_up()
        return _Reply(kind), cancellation

    def _stop_sending(self, on_cancelled: Callable[[], None]) -> None:
        """The request was cancelled: the step sends nothing if it has not yet, but its reply is still waited for."""
        self.budget.stopped = True
        on_cancelled()

    def drop(self) -> None:
        """Gives up on it: its parent was stopped (see _Detached.stop)."""
        self.give_up()

    def give_up(self) -> None:
        """
        Stops waiting for the operation, once: it sends nothing more (see _OpBudget.check). A sync call that has not
        started in its worker thread never does, and its task ends then; one that has goes on until it returns. An async
        one is asked to stop after _REAP_AFTER seconds, which does not mean that Redis did not run what it sent.
        """
        if self.consumer != 'waiting':
            return
        self.consumer = 'given_up'
        self.budget.stopped = True
        if self.sync:
            calls = list(self.work.state.calls)
            for call in calls:
                call.drop()
            # After drop(), a call that had not started is 'dropped' for good: none started if none is anything else.
            if not any(isinstance(call, _BackendCall) and call.state != 'dropped' for call in calls):
                self.work.stop()
        else:
            self.reaper = asyncio.get_running_loop().call_later(_REAP_AFTER, self._reap)
        _keep_until_done(self.work.task)

    def _reap(self) -> None:
        if not self.work.task.done():
            self.work.stop()

    def _ended(self, task: 'asyncio.Future[_Reply]') -> None:
        if self.parent is not None:
            self.parent.calls.discard(self)
        if self.reaper is not None:
            self.reaper.cancel()
        if self.consumer != 'given_up' or task.cancelled() or task.exception() is not None:
            return
        if self.on_late is not None:
            self.on_late(task.result())  # a reply that came late: to on_late only, never to the breaker


class _RedisOps:
    """
    The Redis operations of one decorated endpoint: on the adapter and the breaker of its backend object, which it
    shares with every endpoint that uses that object. `run` is the only way to Redis, and `later` runs it in the
    background.
    """

    def __init__(self, adapter: _RedisAdapter, breaker: _Breaker, hooks: _Hooks) -> None:
        self.adapter = adapter
        self.breaker = breaker
        self.hooks = hooks
        self.sync = isinstance(adapter, _SyncRedisCoalescing)

    async def run(
        self,
        op: str,
        operation: Callable[..., Any],
        *,
        admit: bool = False,
        guard: Callable[[], bool] | None = None,
        deadline: float | None = None,
        on_late: Callable[[_Reply], None] | None = None,
        on_cancelled: Callable[[], None] = _nothing,
    ) -> _Result:
        """
        Runs `operation(step=..., budget=...)` of the adapter, named `op`, one step after the other (see
        idemptx.backend._coalescing._next_step), and returns what it came to with the first cancellation that the
        request received meanwhile. Never raises.

        With `admit` (claims and polls), the breaker's ticket is taken, and settled once, as the reply says (see
        _SETTLE). Nothing is created or sent if the request was cancelled already, the work this runs in was stopped,
        or `guard()` is false ('stopped'), or `deadline` has passed ('deadline').

        Each step is one command, which the request starts, there and then, only if it was not cancelled (see below),
        and which the adapter sends only if the operation's budget, the same for every step, lets it (see _OpBudget):
        the adapter never goes on to the next step itself. A request that was cancelled, by Task.cancel() or by an anyio
        cancel scope, starts no step from then on, even while the cancellation has not reached it yet: asyncio raises it
        where the request waits for the reply of a step, and anyio 4, which does not cancel a task whose wait is already
        over, at the await that checks for it before each step (see _take_pending_cancellation). The reply to a command
        sent already is still waited for, and applied. `on_cancelled` is called once, the moment the cancellation is
        seen: where the reply of a step is waited for, or where a pending one is taken. This is about the operations of
        the request itself: those of the heartbeat run in a task of its own, which the driver's cancellation does not
        reach, and stop once the driver sees it (see _Coalescer._stop_heartbeat).

        Three limits apply, each to its own part. This waits for the replies until the earlier of _REDIS_OP_TIMEOUT from
        now and `deadline`, and then gives up on the operation: no step starts once either has passed, once the
        operation was given up on, or once the request was cancelled. A command that the adapter handed to redis-py
        before is redis-py's, which may still send it, and send it again as the client's retries say, on a connection of
        its pool: Redis may run it late.
        """
        ticket = None
        reply = _STOPPED
        try:
            cancellation = await _taking_cancellation(on_cancelled)
            if cancellation is not None:
                return _Result(reply, cancellation)
            if admit:
                ticket = self.breaker.admit()
                if ticket is None:
                    reply = _OPEN
                    return _Result(reply, None)
            parent = _current_detached.get()
            if (parent is not None and parent.stopped) or (guard is not None and not guard()):
                return _Result(reply, None)
            reply, cancellation = await self._steps(op, operation, deadline, on_late, parent, on_cancelled)
            if cancellation is None:
                cancellation = await _taking_cancellation(on_cancelled)
            return _Result(reply, cancellation)
        finally:
            if ticket is not None:
                self.breaker.done(ticket, _SETTLE[reply.kind], reply.kind)
            if self.hooks.after_redis is not None:
                self.hooks.after_redis(op, reply)

    async def _steps(
        self,
        op: str,
        operation: Callable[..., Any],
        deadline: float | None,
        on_late: Callable[[_Reply], None] | None,
        parent: _DetachedState | None,
        on_cancelled: Callable[[], None],
    ) -> tuple[_Reply, BaseException | None]:
        """
        The steps of one operation of `run`, one after the other, with one budget: what the operation came to, and the
        first cancellation that the request received meanwhile. The request starts each step, one command, unless the
        operation's time is up or it was cancelled: a cancellation of an anyio scope that is pending for it is taken
        right before (see _take_pending_cancellation). Never raises.
        """
        clock = self.hooks.clock
        budget = _OpBudget(_REDIS_OP_TIMEOUT, deadline, parent=parent, clock=clock)
        end, gave_up = budget.earliest()
        step: str | None = _RUN
        while True:
            limit = end - clock()
            if limit <= 0:
                return _Reply(gave_up), None
            call = _RedisCall(
                op, operation, step, budget, sync=self.sync, hooks=self.hooks, on_late=on_late, parent=parent
            )
            reply, cancellation = await call.wait(limit, gave_up, on_cancelled)
            step = _next_step(step, reply)
            if step is None:
                return reply, cancellation
            if cancellation is None:
                cancellation = await _taking_cancellation(on_cancelled)
            if cancellation is not None:
                return _STOPPED, cancellation  # the script did not run, and runs no more: no next step starts

    @staticmethod
    def later(steps: Coroutine[Any, Any, Any]) -> None:
        """Runs `steps`, operations that `run` sends, in a _Detached of its own that nothing waits for."""
        work = _Detached(steps)
        _keep_until_done(work.task)


def _coalesce_limiter() -> _BackendLimiter:
    try:
        return _coalesce_thread_limiter.get()
    except LookupError:
        limiter = _BackendLimiter(_COALESCE_THREAD_LIMIT)
        _coalesce_thread_limiter.set(limiter)
        return limiter


class _ThreadOutcome(NamedTuple):
    """What a call in a thread of its own came to: its result, or the exception it raised."""

    value: Any = None
    error: BaseException | None = None


async def _run_in_own_thread(func: Callable[[], Any], limiter: _BackendLimiter) -> Any:
    """
    Runs `func` in a new thread, which ends once `func` has returned, holding a token of `limiter` until then, and
    returns its result or raises its exception: idemptx.decorator._run_in_backend_thread, but for the thread.

    anyio.to_thread.run_sync keeps its worker threads for later calls until the event loop tells them to end, in a
    callback of the task that anyio takes for the root task, or of the current task if it finds none. It finds none once
    the main coroutine of asyncio.run has ended and asyncio.run cancels the tasks that are left: a thread started then,
    for the RELEASE that a cancelled request leaves behind (see _RedisOps.later) or a FINISH that it stopped waiting
    for, is to be told by a task that asyncio.run does not wait for. If the loop closes first, the thread waits for its
    next call for ever, and so does Python, which waits for its threads as it exits, but for daemons. A thread that ends
    with its call needs nobody to tell it.

    Whether the thread is a daemon is left to threading, which gives it what the thread of the event loop is, as it does
    anyio's worker threads: don't set it. An application whose loop runs in a daemon thread does not wait for the loop
    as it exits, so it must not wait for a Redis that does not answer either: a call may be cut short there. Any other
    waits, as it exits, for each call that has started, as long as that takes. Once the loop has closed, nothing that it
    had to do with a reply is done, such as the next step of an operation.

    As with anyio, the wait is shielded from anyio cancel scopes, whereas a native Task.cancel() ends it at once,
    although the thread goes on, and `func` runs in a copy of the context (see _thread_context). But the thread is none
    of anyio's: what looks for the worker thread that it is called in raises an error there, as anyio.from_thread.run
    and run_sync do without a `token`, and check_cancelled. And it is a new one for each call: what `func` leaves in a
    threading.local is gone with it.
    """
    call = _BackendCall(func, limiter)
    work = _current_detached.get()
    if work is not None:
        work.calls.add(call)
    try:
        await checkpoint()
        async with call:
            returned: asyncio.Future[_ThreadOutcome] = call.loop.create_future()
            threading.Thread(
                target=_thread_context().run, args=(_deliver, call, returned), name='idemptx-coalesce'
            ).start()
            with anyio.CancelScope(shield=True):
                outcome = await returned
    finally:
        if work is not None:
            work.calls.discard(call)
    if outcome.error is None:
        return outcome.value
    try:
        raise outcome.error  # Python makes a RuntimeError of a StopIteration that leaves a coroutine
    finally:
        del outcome, returned  # they hold the exception, whose traceback holds this frame


def _thread_context() -> Context:
    """
    A copy of the context for a thread of its own, without the name of the async library that runs, which sniffio keeps
    in the context: none runs in the thread, and code that asks sniffio there, as anyio.run does, would take it for the
    event loop's. anyio does the same for its worker threads. Nobody can have set the name unless sniffio, which is
    optional, was imported.
    """
    context = copy_context()
    sniffio = sys.modules.get('sniffio')
    if sniffio is not None:
        context.run(sniffio.current_async_library_cvar.set, None)
    return context


def _deliver(call: _BackendCall, returned: 'asyncio.Future[_ThreadOutcome]') -> None:
    """
    Runs `call`, in its thread, and has the event loop settle `returned` with what it came to. An exception is handed
    over as a value, never set on the Future: some of the supported versions of Python, such as 3.10, refuse a
    StopIteration there (the Future would never be done), and nobody may be left to retrieve it, once the loop has
    closed, say, so that asyncio would report it.
    """
    outcome = _outcome_of(call)
    try:
        with contextlib.suppress(RuntimeError):  # the event loop is closed: nothing waits for it any more
            call.loop.call_soon_threadsafe(_settle, returned, outcome)
    finally:
        del outcome, returned  # they hold the exception, whose traceback leads to this frame, through _outcome_of's


def _outcome_of(call: _BackendCall) -> _ThreadOutcome:
    try:
        return _ThreadOutcome(value=call.run())
    except BaseException as exc:  # a KeyboardInterrupt or a SystemExit too: raised where the call is waited for
        return _ThreadOutcome(error=exc)


def _settle(returned: 'asyncio.Future[_ThreadOutcome]', outcome: _ThreadOutcome) -> None:
    if not returned.done():  # cancelled: the call was given up on
        returned.set_result(outcome)


class _IdentityMap(Generic[_V]):
    """
    A value for each object, by the object's identity, not by __eq__ and __hash__: an APIRoute cannot be hashed, and two
    backends may be equal with other prefixes. Holds each object weakly: its entry goes once it is collected.
    """

    def __init__(self) -> None:
        # Reentrant: a weakref callback may run in the thread that holds it, when the garbage collector runs.
        self.lock = threading.RLock()
        self.entries: dict[int, tuple[weakref.ref[Any], _V]] = {}

    def get(self, obj: object, make: Callable[[], _V]) -> _V:
        """The value for `obj`, made by `make()`, outside the lock, the first time."""
        found = self._find(obj)
        if found is not None:
            return found[0]
        value = make()
        with self.lock:
            found = self._find(obj)
            if found is not None:  # another thread made one meanwhile: the first one stays
                return found[0]
            self.entries[id(obj)] = (weakref.ref(obj, partial(self._forget, id(obj))), value)
        return value

    def _find(self, obj: object) -> tuple[_V] | None:
        with self.lock:
            entry = self.entries.get(id(obj))
        if entry is not None and entry[0]() is obj:
            return (entry[1],)
        return None

    def _forget(self, key: int, ref: 'weakref.ref[Any]') -> None:
        with self.lock:
            entry = self.entries.get(key)
            if entry is not None and entry[0] is ref:
                del self.entries[key]


# The adapter and the breaker of each Redis backend object.
_layers: _IdentityMap[tuple[_RedisAdapter, _Breaker]] = _IdentityMap()


def _redis_layer(storage_backend: _CoalesceBackend | None) -> tuple[_RedisAdapter, _Breaker] | None:
    """The adapter and the breaker of a Redis backend, made the first time it is seen; None for any other backend."""
    if not isinstance(storage_backend, RedisBackend | AsyncRedisBackend):
        return None
    return _layers.get(storage_backend, partial(_new_layer, storage_backend))


def _new_layer(storage_backend: RedisBackend | AsyncRedisBackend) -> tuple[_RedisAdapter, _Breaker]:
    client, prefix, name = storage_backend.redis, storage_backend.prefix, type(storage_backend).__name__
    adapter: _RedisAdapter
    if isinstance(storage_backend, RedisBackend):
        adapter = _SyncRedisCoalescing(client, prefix, name)
        if _no_socket_timeout(client):
            logger.warning(
                '@coalesce: the Redis client of a %s has no socket_timeout: each event loop has at most %d calls of '
                '@coalesce to sync backends in progress at once, and a call to a Redis that stops answering is one of '
                'them until the operating system gives up on its connection. Set socket_timeout on the client.',
                type(storage_backend).__name__,
                _COALESCE_THREAD_LIMIT,
            )
    else:
        adapter = _AsyncRedisCoalescing(client, prefix, name)
    return adapter, _Breaker(name)


def _no_socket_timeout(client: object) -> bool:
    options = getattr(getattr(client, 'connection_pool', None), 'connection_kwargs', None)
    return isinstance(options, dict) and options.get('socket_timeout') is None


def _payload_limit(max_response_bytes: int) -> int:
    """
    The largest payload of a response of at most `max_response_bytes`: its body and header lines in base64, the JSON
    around them, and the Vary digests.
    """
    return 4 * -(-max_response_bytes // 3) + 16 * _MAX_SHARED_HEADERS + 160 * _MAX_VARY_NAMES + 256


class _Unstable(Exception):
    """A part of a route's identity that would not be the same in every process."""


_SCALARS = {type(None): 'NoneType', bool: 'bool', int: 'int', str: 'str'}


class _RouteIdentity(NamedTuple):
    """What tells a route apart in every process alike, and the classes it names, each found under its name."""

    value: list[Any]
    classes: list[type]


def _route_identity(route: APIRoute, module: object, qualname: object) -> _RouteIdentity | None:
    """
    What tells a route apart in every process alike: its path as declared, with the convertors of its parameters (the
    path template alone is the same for /{x:int} and /{x:str}), the module and qualified name of its endpoint, its
    response model and class (see _type_ident), and its settings, in a canonical form (see _canonical_value); or None if
    a part of them cannot be put in one.
    """
    classes: list[type] = []
    try:
        response_class = route.response_class
        default = isinstance(response_class, DefaultPlaceholder)
        if isinstance(response_class, DefaultPlaceholder):
            response_class = response_class.value
        value = _canonical_value(
            [
                route.path,
                module,
                qualname,
                _type_ident(route.response_model, classes),
                ['default' if default else 'explicit', _type_ident(response_class, classes)],
                route.status_code,
                route.response_model_include,
                route.response_model_exclude,
                route.response_model_by_alias,
                route.response_model_exclude_unset,
                route.response_model_exclude_defaults,
                route.response_model_exclude_none,
            ]
        )
    except (_Unstable, RecursionError):
        return None
    return _RouteIdentity(value, classes)


def _canonical_value(value: object) -> list[Any]:
    """
    `value` as JSON that is the same in every process: [type name, value] for None, a bool, an int or a str; a set, a
    dict, a list or a tuple tagged, a set's items and a dict's pairs sorted by their JSON. Raises _Unstable for anything
    else, a subclass of those included.
    """
    kind = type(value)
    name = _SCALARS.get(kind)
    if name is not None:
        return [name, value]
    if kind in (set, frozenset):
        return ['set', sorted((_canonical_value(item) for item in cast(Collection[Any], value)), key=_json_text)]
    if kind is dict:
        pairs = cast(dict[Any, Any], value).items()
        return ['dict', sorted(([_canonical_value(k), _canonical_value(v)] for k, v in pairs), key=_json_text)]
    if kind in (list, tuple):
        return ['seq', [_canonical_value(item) for item in cast(Collection[Any], value)]]
    raise _Unstable


# The forms of typing that a response model may name besides classes and generic aliases, each in the same form whatever
# the version of Python: Any and Union are classes in some, and X | Y is a types.UnionType before Python 3.14.
_SPECIAL_FORMS = ((typing.Any, 'Any'), (typing.Union, 'Union'), (types.UnionType, 'Union'))

# The metadata of Annotated that a response model may hold, by the module and qualified name of its class: the
# constraints of annotated_types, dataclasses of values, which validate the response but do not change what it is
# turned into, and the FieldInfo that pydantic's Field returns (_FIELD_INFO), whose attributes are such values and
# constraints. Anything else may change the response in a way that no value of it shows, as a serializer does, or hold
# what has no form that is the same in every process.
_CONSTRAINTS = frozenset(
    ('annotated_types', name) for name in ('Gt', 'Ge', 'Lt', 'Le', 'Interval', 'MultipleOf', 'MinLen', 'MaxLen', 'Len')
)
_FIELD_INFO = ('pydantic.fields', 'FieldInfo')
# What a FieldInfo holds as its default when it has none: in Pydantic 2, then in Pydantic 1.
_UNDEFINED = frozenset(
    {('pydantic_core._pydantic_core', 'PydanticUndefinedType'), ('pydantic.fields', 'UndefinedType')}
)
_MISSING = object()


# The generic model of Pydantic 1, and of pydantic.v1 in Pydantic 2: the models it makes for arguments, such as
# Page[Item], are told apart by their names only, which the arguments may share, or which __concrete_name__ gives them,
# and it puts them in the module that asked for them under such names, in the order they were asked for.
_GENERIC_MODELS_V1 = frozenset({('pydantic.generics', 'GenericModel'), ('pydantic.v1.generics', 'GenericModel')})


def _type_ident(value: object, classes: list[type] | None = None) -> list[Any]:
    """
    A response model or class in a form that is the same in every process and tells apart any two that are not the
    same, built from what is known to be so only: None, Any and Union; a class as its module and qualified name, if its
    module holds it under that name (see _found_by_name), unless Pydantic 2 made it for a generic model and its
    arguments, such as Page[Item], whose name holds the names of the arguments only: then as that model and those
    arguments, each in turn; a generic alias (list[Item], Item | None, a generic class with its arguments) as its origin
    and its arguments, each in turn, the values of a Literal as such, and Annotated as its type and its metadata (see
    _metadata_ident). On Python 3.10, list[Item] is also an instance of type. Each class named by its name is added to
    `classes`.

    Raises _Unstable for anything else, which another type may share the name or the repr of: a type variable, a
    reference by name, a type alias (of typing or typing_extensions), a class that its module does not hold under its
    name (see _found_by_name), a generic model of Pydantic 1, or metadata that is not known to be a value only.
    """
    for form, name in _SPECIAL_FORMS:
        if value is form:
            return ['form', name]
    if value is None:
        return ['none']
    if value is type(None):  # in Optional[Item]; builtins does not hold it under its name
        return ['class', 'builtins', 'NoneType']
    if value is Ellipsis:  # tuple[Item, ...]
        return ['ellipsis']
    origin = typing.get_origin(value)
    if origin is not None:
        args = typing.get_args(value)
        if origin is typing.Literal:
            return ['literal', [_literal_ident(arg, classes) for arg in args]]
        if origin is typing.Annotated:
            return [
                'annotated',
                _type_ident(args[0], classes),
                [_metadata_ident(meta, classes) for meta in args[1:]],
            ]
        return ['generic', _type_ident(origin, classes), [_type_ident(arg, classes) for arg in args]]
    if not isinstance(value, type):
        raise _Unstable
    return _class_ident(value, classes)


def _class_ident(kind: type, classes: list[type] | None) -> list[Any]:
    """A class, for _type_ident: a generic model of Pydantic 2 by its parts, any other class by its name."""
    generic = kind.__dict__.get('__pydantic_generic_metadata__')
    if isinstance(generic, dict) and generic.get('origin') is not None:
        return [
            'generic',
            _type_ident(generic['origin'], classes),
            [_type_ident(arg, classes) for arg in generic.get('args', ())],
        ]
    if any((base.__module__, base.__qualname__) in _GENERIC_MODELS_V1 for base in kind.__mro__):
        raise _Unstable
    if not _found_by_name(kind):
        raise _Unstable
    if classes is not None:
        classes.append(kind)
    return ['class', kind.__module__, kind.__qualname__]


def _found_by_name(kind: type) -> bool:
    """
    Whether the module of `kind` holds it under its qualified name: the module that its __module__ names, then each name
    of its __qualname__ in turn, read from the __dict__ of that module and of each class on the way (which runs no
    code), lead to `kind` itself. It says what the module holds now, not how the class was made: a class written at the
    top level of a module is found, and so is one that a factory, such as pydantic's create_model, made, at the top
    level or in a function that returns it, and the module holds under the name it was made with (Page =
    create_model('Page', ...), or Page = make()); one that a class statement defines in a function (whose qualified name
    holds <locals>), or held under another name, or whose name the module gave to another class since, is not: other
    classes may have its name. That every process holds the same class under that name, it cannot tell.
    """
    module, qualname = kind.__module__, kind.__qualname__
    if not isinstance(module, str) or not isinstance(qualname, str):
        return False
    found: object = sys.modules.get(module)
    for name in qualname.split('.'):
        if not name.isidentifier() or not issubclass(type(found), types.ModuleType | type):
            return False
        found = found.__dict__.get(name)
    return found is kind


def _metadata_ident(meta: object, classes: list[type] | None = None) -> list[Any]:
    """
    A piece of the metadata of Annotated: a constraint of annotated_types as its class and fields, a FieldInfo as its
    attributes, and a value that Pydantic ignores, such as a str, as such (see _canonical_value). Raises _Unstable for
    anything else.
    """
    kind = type(meta)
    name = (kind.__module__, kind.__qualname__)
    if name in _CONSTRAINTS and is_dataclass(meta):
        return [
            'constraint',
            name[1],
            [[item.name, _canonical_value(getattr(meta, item.name))] for item in fields(meta)],
        ]
    if name == _FIELD_INFO:
        slots = [slot for klass in kind.__mro__ for slot in klass.__dict__.get('__slots__', ()) if slot[:1] != '_']
        return ['field', [[slot, _field_value(slot, getattr(meta, slot, _MISSING), classes)] for slot in slots]]
    return ['value', _canonical_value(meta)]


def _field_value(slot: str, value: object, classes: list[type] | None = None) -> list[Any]:
    """
    An attribute of a FieldInfo: its annotation as a type, its constraints as metadata, and the others as values. Raises
    _Unstable for one that is not set.
    """
    if value is _MISSING:
        raise _Unstable
    if (type(value).__module__, type(value).__qualname__) in _UNDEFINED:
        return ['undefined']
    if slot == 'annotation':
        return _type_ident(value, classes)
    if slot == 'metadata' and isinstance(value, list):
        return ['seq', [_metadata_ident(meta, classes) for meta in value]]
    return _canonical_value(value)


def _literal_ident(value: object, classes: list[type] | None = None) -> list[Any]:
    """A value of a Literal: None, a bool, an int, a str or bytes as such, a member of an enum with its class."""
    if isinstance(value, enum.Enum):
        return ['enum', _type_ident(type(value), classes), value.name]
    if isinstance(value, bytes):
        return ['bytes', value.hex()]
    return _canonical_value(value)


def _json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(',', ':'))
