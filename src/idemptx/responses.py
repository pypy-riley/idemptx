"""
Response helpers for the idempotency decorator: turn an endpoint's return value into the final
``Response``, capture it as a JSON-serializable cache record and rebuild it on replay.
"""

from __future__ import annotations

import base64
import inspect
import logging
from collections.abc import Container
from typing import Any, get_type_hints

from fastapi import Request, Response
from fastapi.datastructures import DefaultPlaceholder
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.routing import APIRoute, serialize_response
from fastapi.utils import is_body_allowed_for_status_code

from .exceptions import IdempotencyException

logger: logging.Logger = logging.getLogger(__name__)

# Version of the cache record written by `ResponseCapture`. Records without a version were written by
# idemptx <= 0.2.x and only hold a decoded JSON body (`data`).
CACHE_FORMAT_VERSION = 2

# Every status code except 5xx: server errors are usually transient, so a retry should run again.
DEFAULT_CACHE_STATUS_CODES: Container[int] = range(100, 500)

_SERIALIZE_RESPONSE_PARAMS = frozenset(inspect.signature(serialize_response).parameters)
# FastAPI versions whose serialize_response() accepts `dump_json` serialize a response_model straight to JSON bytes
# with Pydantic (honoring e.g. `ser_json_inf_nan`) when the route keeps the default response_class.
_SUPPORTS_DUMP_JSON = 'dump_json' in _SERIALIZE_RESPONSE_PARAMS


# Keyword-only parameter added to the endpoint's signature, as FastAPI sees it, when the endpoint does not declare a
# `Response` parameter itself: FastAPI then injects its temporary response, the one its dependencies share, so that
# the status code and headers they set can be applied to the response the decorator renders and caches. A numeric
# suffix is added if the endpoint already has a parameter with that name.
SUB_RESPONSE_PARAMETER = '_idemptx_response'


def _is_response_annotation(annotation: Any, globalns: dict[str, Any]) -> bool:
    """
    Whether a parameter annotation is a `Response` class (possibly inside `Annotated`).

    Forward references are resolved with typing.get_type_hints, recursively: with `from __future__ import annotations`
    a quoted annotation is a string holding a string. Each parameter is resolved on its own, so that an unresolvable
    annotation elsewhere in the signature does not prevent recognizing this one.
    """
    if annotation is inspect.Parameter.empty:
        return False

    def holder(): ...

    holder.__annotations__ = {'annotation': annotation}
    try:
        resolved = get_type_hints(holder, globalns=globalns)['annotation']
    except Exception:
        return False
    return inspect.isclass(resolved) and issubclass(resolved, Response)


def expose_sub_response(wrapper: Any, func: Any) -> str | None:
    """
    Make FastAPI pass its temporary `Response` to `wrapper`, unless `func` already declares a `Response` parameter.

    Returns the name of the parameter added to `wrapper`'s signature, or None if none was added.
    """
    signature = inspect.signature(func)
    globalns = getattr(inspect.unwrap(func), '__globals__', {})
    if any(_is_response_annotation(param.annotation, globalns) for param in signature.parameters.values()):
        return None

    name = SUB_RESPONSE_PARAMETER
    suffix = 0
    while name in signature.parameters:
        suffix += 1
        name = f'{SUB_RESPONSE_PARAMETER}_{suffix}'

    parameters = list(signature.parameters.values())
    position = len(parameters)
    if parameters and parameters[-1].kind is inspect.Parameter.VAR_KEYWORD:
        position -= 1
    parameters.insert(position, inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, annotation=Response))
    wrapper.__signature__ = signature.replace(parameters=parameters)
    return name


def pop_sub_response(kwargs: dict[str, Any], parameter: str | None) -> Response | None:
    """
    FastAPI's temporary `Response` among the endpoint's arguments.

    `parameter` is the name `expose_sub_response` added: it is removed from `kwargs`. Without one, the endpoint's own
    `Response` parameter is used and left in place.
    """
    if parameter is not None:
        return kwargs.pop(parameter, None)
    return next((value for value in kwargs.values() if isinstance(value, Response)), None)


def _matching_route(request: Request, endpoint: Any) -> APIRoute | None:
    """
    The FastAPI route that matched this request, provided its endpoint is (or wraps) `endpoint`.
    """
    route = request.scope.get('route')
    if not isinstance(route, APIRoute):
        return None
    candidate = route.endpoint
    while candidate is not None:
        if candidate is endpoint:
            return route
        candidate = getattr(candidate, '__wrapped__', None)
    return None


async def _serialize_for_route(route: APIRoute, field: Any, result: Any, *, dump_json: bool) -> Any:
    """
    Validate and filter `result` with the route's response_model settings, using FastAPI's own serializer.
    """
    options = {
        'field': field,
        'response_content': result,
        'include': route.response_model_include,
        'exclude': route.response_model_exclude,
        'by_alias': route.response_model_by_alias,
        'exclude_unset': route.response_model_exclude_unset,
        'exclude_defaults': route.response_model_exclude_defaults,
        'exclude_none': route.response_model_exclude_none,
        'is_coroutine': True,
        'dump_json': dump_json,
    }
    return await serialize_response(
        **{name: value for name, value in options.items() if name in _SERIALIZE_RESPONSE_PARAMS}
    )


async def render_response(result: Any, *, request: Request, endpoint: Any, sub_response: Response | None) -> Response:
    """
    Turn an endpoint's return value into the `Response` FastAPI would have sent for it.

    A `Response` is returned unchanged. Any other value (dict, list, Pydantic model, ...) is serialized the way
    FastAPI's request handler does it: with the matched route's response_model (and its include/exclude/by_alias
    options), response_class and status_code, plus the status code and headers set on FastAPI's temporary `Response`
    (`sub_response`, shared by the endpoint and its dependencies). Like FastAPI, a response_model on a route with the
    default response_class is dumped to JSON bytes by Pydantic when the installed FastAPI does so. Without a matching
    route the value is rendered with `jsonable_encoder` into a `JSONResponse`.
    """
    if isinstance(result, Response):
        return result

    route = _matching_route(request, endpoint)
    status_code = None
    dump_json = False
    if route is None:
        content = jsonable_encoder(result)
        response_class: type[Response] = JSONResponse
    else:
        field = getattr(route, 'secure_cloned_response_field', None) or getattr(route, 'response_field', None)
        response_class = route.response_class
        dump_json = _SUPPORTS_DUMP_JSON and field is not None and isinstance(response_class, DefaultPlaceholder)
        if isinstance(response_class, DefaultPlaceholder):
            response_class = response_class.value
        content = await _serialize_for_route(route, field, result, dump_json=dump_json)
        status_code = route.status_code

    if sub_response is not None and sub_response.status_code:
        status_code = sub_response.status_code

    status_args = {'status_code': status_code} if status_code else {}
    if dump_json:
        response = Response(content=content, media_type='application/json', **status_args)
    else:
        response = response_class(content, **status_args)
    if not is_body_allowed_for_status_code(response.status_code):
        response.body = b''
    if sub_response is not None:
        response.raw_headers.extend(sub_response.raw_headers)
    return response


def is_replayable(response: Response) -> bool:
    """
    Whether the whole response body is available as bytes (streaming and file responses are not).
    """
    if isinstance(response, StreamingResponse | FileResponse):
        return False
    return isinstance(getattr(response, 'body', None), bytes | bytearray | memoryview)


def dump_response(response: Response, request_signature: str | None) -> dict[str, Any]:
    """
    Build a JSON-serializable cache record holding the exact response bytes.

    `content-length` is left out and recomputed from the cached body on replay.
    """
    return {
        'version': CACHE_FORMAT_VERSION,
        'status_code': response.status_code,
        'media_type': response.media_type,
        'headers': [
            [name.decode('latin-1'), value.decode('latin-1')]
            for name, value in response.raw_headers
            if name.lower() != b'content-length'
        ],
        'body': base64.b64encode(bytes(response.body)).decode('ascii'),
        'request_signature': request_signature,
    }


def load_response(record: dict[str, Any]) -> Response:
    """
    Rebuild the cached response from a record written by `dump_response` (or by idemptx <= 0.2.x).
    """
    version = record.get('version')
    if version is None:
        return _load_legacy_response(record)
    if version != CACHE_FORMAT_VERSION:
        raise IdempotencyException(f'Unsupported cached response format version: {version!r}')

    response = Response(content=base64.b64decode(record['body']), status_code=record['status_code'])
    cached_headers = [(name.encode('latin-1'), value.encode('latin-1')) for name, value in record['headers']]
    # Response() only added content-length, computed from the cached body.
    response.raw_headers = [*cached_headers, *response.raw_headers]
    response.media_type = record.get('media_type')
    return response


def _load_legacy_response(record: dict[str, Any]) -> Response:
    """
    Replay a record of the pre-versioned format: a decoded JSON body and a flat header dict.
    """
    headers = {name: value for name, value in record.get('headers', {}).items() if name.lower() != 'content-length'}
    return JSONResponse(content=record['data'], status_code=record['status_code'], headers=headers)


class ResponseCapture:
    """
    Decides whether an endpoint's response is cached and builds its cache record.

    One instance per decorated endpoint, so the warning about uncacheable responses is logged once per endpoint.
    """

    def __init__(self, endpoint_name: str, cache_status_codes: Container[int] = DEFAULT_CACHE_STATUS_CODES):
        self.endpoint_name = endpoint_name
        self.cache_status_codes = cache_status_codes
        self._warned = False

    def capture(self, response: Response, request_signature: str | None) -> dict[str, Any] | None:
        """
        The cache record for `response`, or None if it must not be cached.
        """
        if response.status_code not in self.cache_status_codes:
            logger.debug(
                'Not caching %s response of %s: status code is not in cache_status_codes',
                response.status_code,
                self.endpoint_name,
            )
            return None
        if not is_replayable(response):
            if not self._warned:
                self._warned = True
                logger.warning(
                    'Not caching %s returned by %s: streaming and file responses cannot be replayed, '
                    'so retries with the same Idempotency-Key will run the endpoint again.',
                    type(response).__name__,
                    self.endpoint_name,
                )
            return None
        return dump_response(response, request_signature)
