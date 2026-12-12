import asyncio
import hashlib
import inspect
import json
import logging
import math
import numbers
import time
import uuid
from collections.abc import Callable, Container, Iterable, Sequence
from functools import partial, wraps
from operator import itemgetter
from typing import Annotated, Any, Literal, TypeVar

import anyio
import anyio.to_thread
from anyio.lowlevel import RunVar
from fastapi import Request, Response
from starlette.concurrency import run_in_threadpool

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

logger = logging.getLogger(__name__)

F = TypeVar('F', bound=Callable)

OnCacheError = Literal['hold_lock', 'release_lock']
_ON_CACHE_ERROR_CHOICES = ('hold_lock', 'release_lock')

# Seconds between cache/lock polls while waiting for another request with the same key.
_WAIT_POLL_INTERVAL = 0.1
# The lock is refreshed every lock_ttl / _HEARTBEAT_DIVISOR seconds while the handler runs.
_HEARTBEAT_DIVISOR = 3
# Worker threads available per event loop to synchronous backend calls. Kept apart from AnyIO's default
# limiter, which Starlette also uses for sync endpoints, so busy endpoints cannot starve lock heartbeats.
_BACKEND_THREAD_LIMIT = 40
_backend_thread_limiter: RunVar[anyio.CapacityLimiter] = RunVar('idemptx_backend_thread_limiter')


# Headers included in the request signature by default: the usual credentials, so that a reused Idempotency-Key
# conflicts instead of replaying another caller's response. Volatile headers (tracing, User-Agent, ...) are left out.
DEFAULT_SIGNATURE_HEADERS: tuple[str, ...] = ('authorization', 'cookie')


def hash_request(request: Request, body: bytes, headers: Iterable[str] = DEFAULT_SIGNATURE_HEADERS) -> str:
    """
    Generates a signature of the request: its method, path, query parameters sorted by name, the values of the
    given headers (names are case-insensitive) and the raw body bytes.
    """
    query = sorted(request.query_params.multi_items(), key=itemgetter(0))
    header_values = [[name, request.headers.getlist(name)] for name in sorted({name.lower() for name in headers})]
    metadata = json.dumps([request.method, request.url.path, query, header_values], separators=(',', ':'))

    digest = hashlib.sha256(metadata.encode())
    digest.update(b'\n')
    digest.update(body)
    return digest.hexdigest()


def _find_request(args: tuple, kwargs: dict[str, Any]) -> Request | None:
    """
    Finds the endpoint's `Request` argument, whatever the parameter is called.
    """
    for value in (*kwargs.values(), *args):
        if isinstance(value, Request):
            return value
    return None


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


def _backend_limiter() -> anyio.CapacityLimiter:
    try:
        return _backend_thread_limiter.get()
    except LookupError:
        limiter = anyio.CapacityLimiter(_BACKEND_THREAD_LIMIT)
        _backend_thread_limiter.set(limiter)
        return limiter


async def _call_backend(storage_backend: StorageBackend | AsyncStorageBackend, method: str, *args, **kwargs) -> Any:
    """
    Calls a storage backend method without blocking the event loop.

    Coroutine methods are awaited directly. Synchronous methods (RedisBackend, InMemoryBackend or a custom
    sync backend) run in a worker thread, so a slow or stalled backend call never stops other requests on
    this loop, including their lock heartbeats, from running. This is separate from _call_endpoint, which
    runs plain-function endpoints in Starlette's threadpool.
    """
    bound = getattr(storage_backend, method)
    if inspect.iscoroutinefunction(bound):
        return await bound(*args, **kwargs)
    result = await anyio.to_thread.run_sync(partial(bound, *args, **kwargs), limiter=_backend_limiter())
    return await _maybe_await(result)


async def _call_endpoint(func: Callable, is_async: bool, args: tuple, kwargs: dict[str, Any]) -> Any:
    """
    Calls the endpoint: coroutine functions on the event loop, plain functions in the threadpool.
    """
    result = func(*args, **kwargs) if is_async else await run_in_threadpool(func, *args, **kwargs)
    return await _maybe_await(result)


async def _get_cached_response(
    storage_backend: StorageBackend | AsyncStorageBackend, cache_key: str, req_signature: str | None, validate: bool
) -> Response | None:
    """
    Internal helper to get cache and validate signature.
    Returns the replayed Response if valid cache exists, else None.
    """
    cached = await _call_backend(storage_backend, 'get', cache_key)
    if not cached:
        return None

    if validate and cached.get('request_signature') != req_signature:
        raise ConflictRequestException('Request payload does not match previous Idempotency-Key usage.')

    response = load_response(cached)
    response.headers['X-Idempotency-Status'] = 'hit'
    return response


def _storage_key(method: str, path: str, idempotency_key: str) -> str:
    """
    Builds the backend key for a request from its HTTP method, path and Idempotency-Key.

    The parts are JSON-encoded as a list (unambiguous, unlike joining them with ':') and hashed,
    so the key has a fixed length and client-supplied values cannot collide across routes or methods.
    """
    material = json.dumps([method.upper(), path, idempotency_key])
    return hashlib.sha256(material.encode()).hexdigest()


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


async def _replay_or_acquire_lock(
    storage_backend: StorageBackend | AsyncStorageBackend,
    cache_key: str,
    lock_token: str,
    lock_ttl: float,
    req_signature: str | None,
    validate: bool,
    timeout: float,
    *,
    interval: float = _WAIT_POLL_INTERVAL,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = asyncio.sleep,
) -> Response | None:
    """
    Returns the cached response for cache_key, or acquires its lock with `lock_token`.

    While another request holds the lock, keeps polling for up to `timeout` seconds: each round
    checks the cache, then retries the lock, so a holder that fails or releases without caching hands
    over to this request instead of leaving it waiting. The deadline is measured with a monotonic clock
    and includes the time spent in backend calls.

    The first round always tries the lock, even with timeout=0. Later rounds only try it while the
    deadline has not passed, also when the cache lookup itself used up the remaining time; once it has
    passed, the round can still replay a cached response but never claims the lock. An acquire sent
    before the deadline is honoured even if its reply arrives after it, since the lock is then ours.

    Returns:
        The cached response if one exists (or appears while waiting), else None once the lock is held.

    Raises:
        RequestInProgressException: if the lock is still held by someone else when the deadline passes.
        ConflictRequestException: if a cached response exists for a different request signature.
    """
    deadline = clock() + timeout
    first_round = True
    while True:
        cached_response = await _get_cached_response(storage_backend, cache_key, req_signature, validate=validate)
        if cached_response:
            return cached_response

        if not first_round and clock() >= deadline:
            raise RequestInProgressException('Request is being processed. Try again later.')
        first_round = False

        if await _call_backend(storage_backend, 'acquire_lock', cache_key, ttl=lock_ttl, token=lock_token):
            return None

        remaining = deadline - clock()
        if remaining <= 0:
            raise RequestInProgressException('Request is being processed. Try again later.')
        await sleep(min(interval, remaining))


async def _keep_lock_alive(
    storage_backend: StorageBackend | AsyncStorageBackend, cache_key: str, lock_token: str, lock_ttl: float
) -> None:
    """
    Refreshes the lock every lock_ttl / 3 seconds so a handler running longer than lock_ttl keeps it.

    Runs until cancelled. Stops early if the lock is no longer owned by this request.
    """
    interval = lock_ttl / _HEARTBEAT_DIVISOR
    while True:
        await asyncio.sleep(interval)
        try:
            still_owner = await _call_backend(
                storage_backend, 'refresh_lock', cache_key, ttl=lock_ttl, token=lock_token
            )
        except Exception:
            logger.exception('Failed to refresh idempotency lock %s; retrying in %.3fs.', cache_key, interval)
            continue
        if not still_owner:
            logger.error(
                'Lost idempotency lock %s before the handler finished; '
                'another request with the same key may be running concurrently.',
                cache_key,
            )
            return


async def _stop_heartbeat(heartbeat: asyncio.Task) -> None:
    heartbeat.cancel()
    # asyncio.wait does not re-raise the heartbeat's CancelledError, but still propagates our own cancellation.
    await asyncio.wait({heartbeat})


async def _release_lock(storage_backend: StorageBackend | AsyncStorageBackend, cache_key: str, lock_token: str) -> None:
    """
    Releases the lock without letting a backend failure replace the handler's result or exception.
    """
    try:
        released = await _call_backend(storage_backend, 'release_lock', cache_key, token=lock_token)
    except Exception:
        logger.exception('Failed to release idempotency lock %s; it will expire after lock_ttl.', cache_key)
        return
    if not released:
        logger.warning(
            'Idempotency lock %s was no longer held by this request on release (it expired or was taken over).',
            cache_key,
        )


async def _hold_lock(
    storage_backend: StorageBackend | AsyncStorageBackend, cache_key: str, lock_token: str, lock_ttl: float
) -> None:
    """
    Keeps the lock for a full lock_ttl from now instead of releasing it, so retries get
    RequestInProgressException rather than running the handler again.
    """
    try:
        await _call_backend(storage_backend, 'refresh_lock', cache_key, ttl=lock_ttl, token=lock_token)
    except Exception:
        logger.exception('Failed to extend idempotency lock %s after a cache write failure.', cache_key)


def idempotent(  # noqa: C901
    storage_backend: Annotated[
        StorageBackend | AsyncStorageBackend, 'Implements the idempotency storage logic (e.g., RedisBackend)'
    ],
    key_ttl: Annotated[float, 'How long a response stays cached for replay, in seconds. Must be > 0.'] = 300,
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
) -> Callable[[F], F]:
    """
    FastAPI decorator that provides idempotency support.

    Raises:
        TypeError: at decoration time if signature_headers is a string.
        ValueError: at decoration time if key_ttl or lock_ttl is not > 0, wait_timeout is not >= 0,
            or on_cache_error is not a supported value.
    """
    if isinstance(signature_headers, str):
        raise TypeError('signature_headers must be a sequence of header names, not a string')
    _validate_options(key_ttl, lock_ttl, wait_timeout, on_cache_error)

    def decorator(func: F) -> F:  # noqa: C901
        is_async = _is_async_callable(func)
        response_capture = ResponseCapture(
            endpoint_name=f'{func.__module__}.{func.__qualname__}', cache_status_codes=cache_status_codes
        )

        @wraps(func)
        async def wrapper(*args, **kwargs):  # noqa: C901
            sub_response = pop_sub_response(kwargs, sub_response_parameter)
            request = _find_request(args, kwargs)
            if request is None:
                raise ValueError(
                    'Missing Request in endpoint parameters. Please add a parameter annotated as "Request" '
                    '(any name, e.g. "request: Request") to your FastAPI route function.'
                )

            idempotency_key = request.headers.get('Idempotency-Key')
            if not idempotency_key:
                if required:
                    raise MissingKeyException('Missing Idempotency-Key')
                return await _call_endpoint(func, is_async, args, kwargs)

            req_signature = (
                hash_request(request, await request.body(), signature_headers) if validate_signature else None
            )
            cache_key = _storage_key(request.method, request.url.path, idempotency_key)

            lock_token = uuid.uuid4().hex
            cached_response = await _replay_or_acquire_lock(
                storage_backend,
                cache_key,
                lock_token,
                lock_ttl,
                req_signature,
                validate=validate_signature,
                timeout=wait_timeout,
            )
            if cached_response:
                return cached_response

            heartbeat = None
            hold_lock = False
            try:
                # Another request may have cached its response between our first check and acquiring the lock.
                cached_response = await _get_cached_response(
                    storage_backend, cache_key, req_signature, validate=validate_signature
                )
                if cached_response:
                    return cached_response

                heartbeat = asyncio.create_task(_keep_lock_alive(storage_backend, cache_key, lock_token, lock_ttl))
                result = await _call_endpoint(func, is_async, args, kwargs)
                response = await render_response(result, request=request, endpoint=wrapper, sub_response=sub_response)
                response.headers['Idempotency-Key'] = idempotency_key
                if req_signature is not None:
                    response.headers['X-Idempotency-Signature'] = req_signature

                # A response that is not cached at all (record is None: status code not in cache_status_codes,
                # streaming or file response) releases the lock normally. A failure to store one that is cached
                # is reported here, so that on_cache_error decides what happens to the lock.
                try:
                    record = response_capture.capture(response, req_signature)
                    if record is not None:
                        await _call_backend(storage_backend, 'set', cache_key, record, ttl=key_ttl)
                except Exception:
                    hold_lock = on_cache_error == 'hold_lock'
                    logger.exception(
                        'Failed to cache idempotent response for %s; %s.',
                        cache_key,
                        'holding the lock until lock_ttl expires' if hold_lock else 'releasing the lock',
                    )

                response.headers['X-Idempotency-Status'] = 'new'
                return response

            finally:
                if heartbeat is not None:
                    await _stop_heartbeat(heartbeat)
                if hold_lock:
                    await _hold_lock(storage_backend, cache_key, lock_token, lock_ttl)
                else:
                    await _release_lock(storage_backend, cache_key, lock_token)

        # Name of the hidden Response parameter added for FastAPI, None if the endpoint declares its own.
        sub_response_parameter = expose_sub_response(wrapper, func)
        return wrapper

    return decorator
