import asyncio
import hashlib
import inspect
import json
import logging
from collections.abc import Container, Iterable, Sequence
from functools import partial, wraps
from operator import itemgetter
from typing import Annotated, Any, Callable, TypeVar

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


async def _call_endpoint(func: Callable, is_async: bool, args: tuple, kwargs: dict[str, Any]) -> Any:
    """
    Calls the endpoint: coroutine functions on the event loop, plain functions in the threadpool.
    """
    result = func(*args, **kwargs) if is_async else await run_in_threadpool(func, *args, **kwargs)
    return await _maybe_await(result)


async def _store_response(
    storage_backend: StorageBackend | AsyncStorageBackend, cache_key: str, record: dict | None, ttl: int
) -> None:
    """
    Stores the cache record, if the response could be cached. Storage errors are logged, not raised.
    """
    if record is None:
        return
    try:
        await _maybe_await(storage_backend.set(cache_key, record, ttl=ttl))
    except Exception as e:
        logger.error(f'Failed to cache response: {e}')


async def _get_cached_response(
    storage_backend: StorageBackend | AsyncStorageBackend, cache_key: str, req_signature: str | None, validate: bool
) -> Response | None:
    """
    Internal helper to get cache and validate signature.
    Returns the replayed Response if valid cache exists, else None.
    """
    cached = await _maybe_await(storage_backend.get(cache_key))
    if not cached:
        return None

    if validate and cached.get('request_signature') != req_signature:
        raise ConflictRequestException('Request payload does not match previous Idempotency-Key usage.')

    response = load_response(cached)
    response.headers['X-Idempotency-Status'] = 'hit'
    return response


async def _wait_for_cached_response(
    storage_backend, cache_key: str, req_signature: str | None, validate: bool, timeout: float, interval: float = 0.1
) -> Response | None:
    """
    Waits until a valid cached response is available or timeout is reached.

    Returns:
        Response if found within timeout, else None
    """
    waited = 0.0
    while waited < timeout:
        await asyncio.sleep(interval)
        waited += interval

        cached_response = await _get_cached_response(
            storage_backend=storage_backend, cache_key=cache_key, req_signature=req_signature, validate=validate
        )
        if cached_response:
            return cached_response

    return None


def idempotent(  # noqa: C901
    storage_backend: Annotated[
        StorageBackend | AsyncStorageBackend, 'Implements the idempotency storage logic (e.g., RedisBackend)'
    ],
    key_ttl: Annotated[int, 'TTL for the cache and lock, in seconds'] = 300,
    required: Annotated[bool, 'Whether Idempotency-Key header is required'] = True,
    wait_timeout: Annotated[
        float, 'Maximum time to wait (in seconds) for the first request to complete. Set to 0 to disable waiting.'
    ] = 0,
    validate_signature: Annotated[bool, 'Whether to validate request signature against cached one'] = True,
    signature_headers: Annotated[
        Sequence[str], 'Request headers (case-insensitive) included in the request signature'
    ] = DEFAULT_SIGNATURE_HEADERS,
    cache_status_codes: Annotated[
        Container[int], 'Status codes whose responses are cached and replayed (default: everything but 5xx)'
    ] = DEFAULT_CACHE_STATUS_CODES,
) -> Callable[[F], F]:
    """
    FastAPI decorator that provides idempotency support.
    """
    if isinstance(signature_headers, str):
        raise TypeError('signature_headers must be a sequence of header names, not a string')

    def decorator(func: F) -> F:
        is_async = _is_async_callable(func)
        response_capture = ResponseCapture(
            endpoint_name=f'{func.__module__}.{func.__qualname__}', cache_status_codes=cache_status_codes
        )

        @wraps(func)
        async def wrapper(*args, **kwargs):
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
            cache_key = f'idempotency:{request.url.path}:{idempotency_key}'

            # Check if already cached
            cached_response = await _get_cached_response(
                storage_backend, cache_key, req_signature, validate=validate_signature
            )
            if cached_response:
                return cached_response

            lock_acquired = await _maybe_await(storage_backend.acquire_lock(cache_key, ttl=key_ttl))
            if not lock_acquired:
                if wait_timeout > 0:
                    cached_response = await _wait_for_cached_response(
                        storage_backend,
                        cache_key,
                        req_signature,
                        validate=validate_signature,
                        timeout=wait_timeout,
                    )
                    if cached_response:
                        return cached_response

                    # timeout or still no cached value
                raise RequestInProgressException('Request is being processed. Try again later.')

            try:
                result = await _call_endpoint(func, is_async, args, kwargs)
                response = await render_response(result, request=request, endpoint=wrapper, sub_response=sub_response)
                response.headers['Idempotency-Key'] = idempotency_key
                if req_signature is not None:
                    response.headers['X-Idempotency-Signature'] = req_signature

                record = response_capture.capture(response, req_signature)
                await _store_response(storage_backend, cache_key, record, ttl=key_ttl)

                response.headers['X-Idempotency-Status'] = 'new'
                return response

            finally:
                await _maybe_await(storage_backend.release_lock(cache_key))

        # Name of the hidden Response parameter added for FastAPI, None if the endpoint declares its own.
        sub_response_parameter = expose_sub_response(wrapper, func)
        return wrapper

    return decorator
