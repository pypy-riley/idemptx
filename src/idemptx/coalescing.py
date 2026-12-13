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
"""

import asyncio
import collections
import hashlib
import itertools
import json
import logging
import math
import numbers
import re
import time
from collections.abc import Awaitable, Callable, Collection, Container, Coroutine
from dataclasses import dataclass
from functools import wraps
from operator import itemgetter
from typing import Annotated, Any, NoReturn, ParamSpec, TypeAlias, cast

from anyio.lowlevel import RunVar, checkpoint, checkpoint_if_cancelled
from fastapi import Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException

from ._key_scope_check import check_key_scope, key_scope_name
from .decorator import (
    _COALESCE_MARKER,
    _IDEMPOTENT_MARKER,
    _STACKING,
    KeyScope,
    _abandon,
    _call_endpoint,
    _call_endpoint_to_completion,
    _call_key_scope,
    _Detached,
    _dispose,
    _find_request,
    _from,
    _is_async_callable,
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


class _Req:
    """One request that @coalesce handles, and, once it joins a flight, its place there."""

    __slots__ = ('args', 'deadline', 'flight', 'headers', 'kwargs', 'request', 'sub_response', 'waiter')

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
        # The flight it joined, or that it drives.
        self.flight: _Flight | None = None
        # Settled once, when it leaves the queue of its flight: ('shared', _Snapshot), ('bypass', reason) or
        # ('drive', _Flight). Only set while it waits.
        self.waiter: asyncio.Future[tuple[str, Any]] | None = None


class _Flight:
    """The requests with one key on one event loop that share a run of the endpoint, and that run."""

    __slots__ = (
        'after',
        'closed',
        'done',
        'driver',
        'handoffs',
        'joined',
        'key',
        'opened',
        'registry',
        'sealed',
        'shared',
        'starts',
        'waiting',
    )

    def __init__(self, registry: '_Registry', key: str, after: 'asyncio.Future[None] | None') -> None:
        self.registry = registry
        self.key = key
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


class _Hooks:
    """
    Seams for tests, which order the steps of a race and replace the clock: in production, `clock` is time.monotonic,
    `wait` waits for a future with a time limit, and the others are unset. `clock` is also called in the worker thread
    of a plain-function endpoint, right before the endpoint starts (see _Run.may_start), so it must be safe to call from
    any thread; the others are called on the event loop.
    """

    __slots__ = ('before_seal', 'before_terminal', 'clock', 'on_drive', 'on_join', 'wait')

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
    )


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
) -> Callable[[Callable[_P, Any]], Callable[_P, Coroutine[Any, Any, Response]]]:
    """
    FastAPI decorator that coalesces concurrent identical requests: while one of them runs the endpoint, the others wait
    for its response and each get a copy of it, instead of running the endpoint again.

    Only GET and HEAD requests without an ``Idempotency-Key`` header are coalesced, and among them neither those with a
    ``Range`` or conditional header (``If-Match``, ``If-None-Match``, ``If-Modified-Since``, ``If-Unmodified-Since``,
    ``If-Range``), nor those whose body is larger than 64 KiB or of unknown size (``Transfer-Encoding``), nor those
    whose temporary ``Response`` a dependency changed. Every other request runs the endpoint as it would without the
    decorator. Requests are coalesced within each event loop (each worker process, usually): requests that arrive at
    other workers run the endpoint there.

    This is not idempotency: it never keeps a response for a request that arrives once it was handed out, which then
    runs the endpoint again, and it cannot keep a write from happening twice. It is best effort: when a response cannot
    be shared, the endpoint raises, the request's ``wait_timeout`` runs out or ``max_in_flight`` keys are coalesced
    already, a request runs the endpoint itself; @coalesce itself never answers with an error.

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
    get it. An exception is never shared: each request that waited runs the endpoint itself. A response is checked only
    when requests wait for it; a reason not to share it that comes from the endpoint's code (a streaming response, a
    cookie, ...) is logged as a warning, once per endpoint and reason.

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
            type.
        ValueError: when the decorator is applied, if a name in ``ignore_headers`` is not a header name, or is one of
            ``Authorization``, ``Proxy-Authorization``, ``Cookie``, ``Host`` and ``X-API-Key``, or if ``wait_timeout``
            is not a finite number > 0, or ``max_in_flight`` or ``max_response_bytes`` is less than 1.

    For a request it may coalesce, an ``HTTPException`` that ``key_scope`` or ``key_func`` raises reaches FastAPI as it
    is; if either raises anything else or returns an invalid value, the decorated function raises RuntimeError, which
    FastAPI answers with a 500, and the reason is logged as an error, without the value or the exception's message.
    """
    settings = _settings(
        key_scope, key_func, ignore_headers, public, share_status_codes, wait_timeout, max_in_flight, max_response_bytes
    )

    def decorator(func: Callable[_P, Any]) -> Callable[_P, Coroutine[Any, Any, Response]]:
        for below in _wrapped_chain(func):  # func, and what functools.wraps says it wraps
            if _own_attribute(below, _IDEMPOTENT_MARKER) is not None:
                raise TypeError(f'@coalesce must be applied below @idempotent, not above it: {_STACKING}.')
            if _own_attribute(below, _COALESCE_MARKER) is not None:
                raise TypeError(_APPLIED_TWICE)
        coalescer = _Coalescer(func, settings)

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

    def __init__(self, func: Callable[..., Any], settings: _Settings) -> None:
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
        key = None if route is None else await self._key(req, route)
        if key is None:
            return await self.direct(req)
        return await self._enter(key, req)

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

    async def _key(self, req: _Req, route: APIRoute) -> str | None:
        """
        The key of a request that may be coalesced, or None if it is not after all: key_func returned None, or its body
        could not be read whole, or is too large. key_func and key_scope are called once each, in that order.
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
        # Within the process, the app and the route themselves: a request to another app or route never matches, even
        # with the same path. The request holds both while it is in a flight, so neither id is reused meanwhile.
        return _digest(['idemptx-coalesce-local-v1', id(asgi.get('app')), id(route), digest])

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

    async def _enter(self, key: str, req: _Req) -> Response:
        settings, hooks = self.settings, self.hooks
        req.deadline = None if settings.wait_timeout is None else hooks.clock() + settings.wait_timeout
        registry = self._registry()
        flight = registry.flights.get(key)
        if flight is not None:
            return await self._wait(flight, req)
        limit = settings.max_in_flight
        if limit is not None and key not in registry.slots and len(registry.slots) >= limit:
            return await self.direct(req)
        predecessor = registry.finishing.get(key)
        return await self._drive(registry.register(key, None if predecessor is None else predecessor.done), req)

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
        return await self._drive(cast(_Flight, req.flight), req)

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
        Runs the endpoint for `flight` as its driver, once the flight before it with the same key, if any, is done; or,
        if the deadline of `req` passes first, hands the drive role on and runs the endpoint alone.

        A request cancelled before the endpoint starts hands the drive role on, for free, and lets the cancellation go
        on. anyio 4 does not cancel a task whose wait is already over, such as for its body, its turn or the flight
        before it: it delivers the cancellation of its scope at the next await that checks for it, which is taken here,
        right before the endpoint starts, and in `direct`.
        """
        flight.driver, req.flight = req, flight
        try:
            if self.hooks.on_drive is not None:
                self.hooks.on_drive(flight, req)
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
        return await self._lead(flight, req)

    async def _lead(self, flight: _Flight, req: _Req) -> Response:
        """Runs the endpoint for `flight`, if the deadline of `req` has not passed when it starts, and shares its result."""
        run = _Run(lambda: self._expired(req))
        endpoint = run.watch(self.func, self.is_async)
        try:
            result, cancellation = await _call_endpoint_to_completion(
                endpoint, self.is_async, req.args, req.kwargs, run.may_start
            )
        except _LeaseLostBeforeStart:
            # The deadline passed while a plain-function endpoint waited for a worker thread: it never started.
            self._pass_drive(flight, req, budgeted=False)
            return await self.direct(req)
        except asyncio.CancelledError:
            flight.starts += run.started
            if run.raised:
                # The endpoint raised before the cancellation reached the request: an exception is never shared.
                self._close(flight, req, _Bypass('exception'))
            else:
                # Its result is lost, if it started: the next request runs it, as many times as _MAX_HANDOFFS allows.
                self._pass_drive(flight, req, budgeted=run.started)
            raise
        except BaseException:
            flight.starts += run.started
            self._close(flight, req, _Bypass('exception'))
            raise
        flight.starts += 1
        if cancellation is None:
            return await self._conclude(flight, req, result)
        await self._conclude_cancelled(flight, req, result, cancellation)

    async def _conclude(self, flight: _Flight, req: _Req, result: Any) -> Response:
        """
        Renders the response of the driver `req`, then seals `flight` and closes it with what the others get of it.
        Returns the driver's own response, background tasks included.
        """
        hooks = self.hooks
        try:
            response = await self._render(req, result)
            if hooks.before_seal is not None:
                await hooks.before_seal(flight)
            outcome = self._classify(response, req) if flight.waiting else _NO_WAITERS
        except asyncio.CancelledError:
            self._pass_drive(flight, req, budgeted=True)  # the result is lost
            raise
        except BaseException:
            self._close(flight, req, _Bypass('exception'))
            raise
        flight.registry.seal(flight)
        try:
            if hooks.before_terminal is not None:
                await hooks.before_terminal(flight)
        finally:
            self._retire(flight, req, outcome)
        return response

    async def _conclude_cancelled(
        self, flight: _Flight, req: _Req, result: Any, cancellation: BaseException
    ) -> NoReturn:
        """
        Hands out the result of an endpoint that ran to its end although its driver was cancelled (see
        _call_endpoint_to_completion), then re-raises that cancellation, the same exception.

        The steps run in a task of their own (see _conclude), which neither this cancellation nor a later one
        interrupts, and which the request waits for for at most _CLEANUP_TIMEOUT seconds. If they have not finished by
        then, the request stops waiting for them (see _abandon) and closes the flight itself: the requests waiting for
        it run the endpoint themselves, and the steps, if they go on, change nothing (see _Registry.seal and _retire).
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

    def _close(self, flight: _Flight, req: _Req, outcome: _Bypass) -> None:
        flight.registry.seal(flight)
        self._retire(flight, req, outcome)

    def _pass_drive(self, flight: _Flight, req: _Req, *, budgeted: bool) -> None:
        """
        Called by the driver `req` of `flight` as it leaves: hands the drive role to the first request in the queue that
        can take it, or closes the flight if none can, or if the endpoint started 1 + _MAX_HANDOFFS times already and
        `budgeted` says that this counts. No await: the request leaves right after. Does nothing if `req` is not the
        flight's driver any more, or the flight is closed.
        """
        if flight.closed or flight.driver is not req:
            return
        if budgeted and flight.starts >= 1 + _MAX_HANDOFFS:
            self._retire(flight, req, _Bypass('exhausted'))
            return
        while flight.waiting:
            other = flight.waiting.popleft()
            if self._give(other, 'drive', flight):
                flight.driver = other  # it was the driver until here, so that _retire above could close the flight
                flight.handoffs += 1
                return
        self._retire(flight, req, _Bypass('alone'))

    def _retire(self, flight: _Flight, req: _Req, outcome: _Outcome) -> None:
        """
        Closes `flight` and hands `outcome` to every request still waiting, in one step: only its driver `req` can, and
        only once. Every way a flight ends goes through here.
        """
        if flight.closed or flight.driver is not req:
            return
        flight.closed = True
        flight.registry.unregister(flight)
        waiting = list(flight.waiting)
        flight.waiting.clear()
        for other in waiting:
            if isinstance(outcome, _Snapshot):
                self._give_snapshot(flight, other, outcome)
            else:
                self._give(other, 'bypass', outcome.reason)
        flight.driver = None
        flight.done.set_result(None)
        if logger.isEnabledFor(logging.DEBUG):
            self._log_flight(flight, req, outcome)

    def _give_snapshot(self, flight: _Flight, req: _Req, snapshot: _Snapshot) -> None:
        if not _vary_matches(snapshot, req):
            self._give(req, 'bypass', 'vary')
        elif self._give(req, 'shared', snapshot):
            flight.shared += 1

    def _log_flight(self, flight: _Flight, req: _Req, outcome: _Outcome) -> None:
        """
        One DEBUG line for `flight`, once it is closed, whether requests waited for it or not: one for each group of
        requests with one key, which counts every time the endpoint started for it, not one for each run.
        """
        if isinstance(outcome, _Snapshot):
            label = 'shared'
        else:
            label = 'exhausted' if outcome.reason == 'exhausted' else f'bypass:{outcome.reason}'
        logger.debug(
            '@coalesce %s %s (local): %d requests waited, %d got the shared response, outcome %s; the endpoint started '
            '%d times, the drive role was handed on %d times, in %.3fs.',
            req.request.method,
            _route_template(req.request),
            flight.joined,
            flight.shared,
            label,
            flight.starts,
            flight.handoffs,
            time.monotonic() - flight.opened,
        )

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
