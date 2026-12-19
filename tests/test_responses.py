import asyncio
import base64
import inspect
import json
import logging
import threading
from collections import Counter
from functools import wraps
from typing import Annotated

import pytest
import pytest_asyncio
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from httpx import ASGITransport, AsyncClient
from idemptx.decorator import _storage_key, idempotent
from idemptx.exceptions import IdempotencyException, RequestInProgressException, install_exception_handlers
from idemptx.responses import SUB_RESPONSE_PARAMETER, dump_response, expose_sub_response, load_response
from pydantic import BaseModel, ConfigDict, Field

from tests import future_annotations
from tests.helpers import STEP_TIMEOUT, client_for, resolve

pytestmark = pytest.mark.asyncio


class Item(BaseModel):
    name: str
    calls: int


class PublicUser(BaseModel):
    name: str
    calls: int
    nickname: str | None = None


class Profile(BaseModel):
    display_name: str = Field(alias='displayName')
    role: str = 'member'
    team: str | None = None
    secret: str = 'hidden'


# Each option of a route's response model that FastAPI applies to the result, with a value that changes the output of
# Profile(displayName='ann', team=None), and none.
RESPONSE_MODEL_OPTIONS = {
    'none': {},
    'include': {'response_model_include': {'display_name'}},
    'exclude': {'response_model_exclude': {'secret'}},
    'by-alias-off': {'response_model_by_alias': False},
    'exclude-unset': {'response_model_exclude_unset': True},
    'exclude-defaults': {'response_model_exclude_defaults': True},
    'exclude-none': {'response_model_exclude_none': True},
}


class Metrics(BaseModel):
    value: float


class ConstantMetrics(BaseModel):
    model_config = ConfigDict(ser_json_inf_nan='constants')

    value: float


FLOATS = {
    'nan': float('nan'),
    'inf': float('inf'),
    'negative-inf': float('-inf'),
    'large': 1e16,
    'sum': 0.1 + 0.2,
}


async def named_response(req: Request, _idemptx_response: Response):
    _idemptx_response.status_code = 201
    _idemptx_response.headers['X-Named'] = 'response'
    return {'ok': True}


async def named_request(_idemptx_response: Request):
    return {'method': _idemptx_response.method}


async def named_query(request: Request, response: Response, _idemptx_response: str = 'default'):
    response.headers['X-Named'] = 'query'
    return {'value': _idemptx_response}


async def named_query_only(request: Request, _idemptx_response: str = 'default'):
    return {'value': _idemptx_response}


class PrettyJSONResponse(JSONResponse):
    def render(self, content) -> bytes:
        return json.dumps(content, indent=2).encode()


def passthrough(func):
    @wraps(func)
    async def wrapper(*args, **kwargs):
        return await func(*args, **kwargs)

    return wrapper


def storage_key(path: str) -> str:
    """The backend key the decorator uses for a POST to `path` with the Idempotency-Key 'key-1'."""
    return _storage_key('POST', path, 'key-1')


@pytest.fixture
def calls():
    return Counter()


@pytest.fixture
def threads():
    return []


@pytest.fixture
def responses_app(backend, calls, threads, tmp_path):  # noqa: C901
    app = FastAPI()
    download = tmp_path / 'download.txt'
    download.write_text('file body')

    install_exception_handlers(app)

    @app.post('/dict')
    @idempotent(storage_backend=backend)
    async def return_dict(request: Request):
        calls['dict'] += 1
        return {'ok': True, 'calls': calls['dict']}

    @app.post('/list')
    @idempotent(storage_backend=backend)
    async def return_list(request: Request):
        calls['list'] += 1
        return [1, 2, calls['list']]

    @app.post('/model')
    @idempotent(storage_backend=backend)
    async def return_model(request: Request):
        calls['model'] += 1
        return Item(name='widget', calls=calls['model'])

    @app.post('/filtered', response_model=PublicUser, status_code=201, response_model_exclude_none=True)
    @idempotent(storage_backend=backend)
    async def filtered(request: Request):
        calls['filtered'] += 1
        return {'name': 'alice', 'password': 'secret', 'calls': calls['filtered'], 'nickname': None}

    @app.post('/annotated')
    @idempotent(storage_backend=backend)
    async def annotated(request: Request) -> PublicUser:
        calls['annotated'] += 1
        return {'name': 'bob', 'password': 'secret', 'calls': calls['annotated']}

    @app.post('/stacked', response_model=PublicUser)
    @passthrough
    @idempotent(storage_backend=backend)
    async def stacked(request: Request):
        calls['stacked'] += 1
        return {'name': 'carol', 'password': 'secret', 'calls': calls['stacked']}

    @app.post('/text-class', response_class=PlainTextResponse)
    @idempotent(storage_backend=backend)
    async def text_class(request: Request):
        calls['text-class'] += 1
        return f'plain #{calls["text-class"]}'

    @app.post('/no-content', status_code=204)
    @idempotent(storage_backend=backend)
    async def no_content(request: Request):
        calls['no-content'] += 1

    @idempotent(storage_backend=backend)
    async def called_directly(request: Request):
        calls['called-directly'] += 1
        return Item(name='direct', calls=calls['called-directly'])

    @app.post('/outer', response_model=PublicUser)
    async def outer(request: Request):
        return await called_directly(request)

    def add_float_routes(name, model, **route_options):
        """The same endpoint with and without the decorator, to compare their output."""

        @app.post(f'/native/{name}/{{case}}', response_model=model, **route_options)
        async def native(case: str):
            return model(value=FLOATS[case])

        @app.post(f'/{name}/{{case}}', response_model=model, **route_options)
        @idempotent(storage_backend=backend)
        async def decorated(request: Request, case: str):
            calls[name] += 1
            return model(value=FLOATS[case])

    def add_option_routes(option, route_options):
        """The same endpoint with and without the decorator, with one option of the response model."""

        @app.post(f'/native/options/{option}', response_model=Profile, **route_options)
        async def native():
            return Profile(displayName='ann', team=None)

        @app.post(f'/options/{option}', response_model=Profile, **route_options)
        @idempotent(storage_backend=backend)
        async def decorated(request: Request):
            calls[f'options/{option}'] += 1
            return Profile(displayName='ann', team=None)

    for option, route_options in RESPONSE_MODEL_OPTIONS.items():
        add_option_routes(option, route_options)

    add_float_routes('metrics', Metrics)
    add_float_routes('constants', ConstantMetrics)
    add_float_routes('json-class', Metrics, response_class=JSONResponse)

    @app.post('/sub-response')
    @idempotent(storage_backend=backend)
    async def sub_response(request: Request, response: Response):
        calls['sub-response'] += 1
        response.status_code = 202
        response.headers['X-Custom'] = 'yes'
        response.set_cookie('session', 'abc')
        return {'calls': calls['sub-response']}

    def set_dependency_header(response: Response):
        response.headers['X-From-Dependency'] = 'yes'

    @app.post('/dependency-header', dependencies=[Depends(set_dependency_header)])
    @idempotent(storage_backend=backend)
    async def dependency_header(request: Request, response: Response, background_tasks: BackgroundTasks):
        calls['dependency-header'] += 1
        background_tasks.add_task(calls.update, ['background'])
        return {'calls': calls['dependency-header']}

    def unavailable(response: Response):
        response.status_code = 503
        response.headers['Retry-After'] = '10'
        response.set_cookie('session', 'renewed')

    def created(response: Response):
        response.status_code = 201
        response.headers['X-From-Dependency'] = 'yes'
        response.set_cookie('session', 'renewed')
        response.set_cookie('tracking', 't1')

    def add_dependency_routes(name, dependency):
        """Endpoints without a Response parameter whose dependency changes the response, with a native twin."""

        @app.post(f'/native/{name}', dependencies=[Depends(dependency)])
        async def native(request: Request):
            return {'ok': True}

        @app.post(f'/{name}', dependencies=[Depends(dependency)])
        @idempotent(storage_backend=backend)
        async def decorated(request: Request):
            calls[name] += 1
            return {'ok': True}

        @app.post(f'/{name}-sync', dependencies=[Depends(dependency)])
        @idempotent(storage_backend=backend)
        def decorated_sync(request: Request):
            calls[f'{name}-sync'] += 1
            return {'ok': True}

        @app.post(f'/{name}-optional', dependencies=[Depends(dependency)])
        @idempotent(storage_backend=backend, required=False)
        async def decorated_optional(request: Request):
            calls[f'{name}-optional'] += 1
            return {'ok': True}

    add_dependency_routes('dependency-unavailable', unavailable)
    add_dependency_routes('dependency-created', created)

    for name, endpoint in future_annotations.ENDPOINTS.items():
        app.post(f'/native/future/{name}')(endpoint)
        app.post(f'/future/{name}')(idempotent(storage_backend=backend)(endpoint))

    @app.post('/quoted', dependencies=[Depends(created)])
    @idempotent(storage_backend=backend)
    async def quoted(request: 'Request', response: 'Response'):
        calls['quoted'] += 1
        response.headers['X-Quoted'] = 'yes'
        return {'calls': calls['quoted']}

    @app.post('/sync-dict')
    @idempotent(storage_backend=backend)
    def sync_dict(request: Request):
        calls['sync-dict'] += 1
        threads.append(threading.get_ident())
        return {'calls': calls['sync-dict']}

    @app.post('/sync-json')
    @idempotent(storage_backend=backend)
    def sync_json(request: Request):
        calls['sync-json'] += 1
        threads.append(threading.get_ident())
        return JSONResponse({'calls': calls['sync-json']})

    @app.post('/sync-optional')
    @idempotent(storage_backend=backend, required=False)
    def sync_optional(request: Request):
        calls['sync-optional'] += 1
        return {'calls': calls['sync-optional']}

    @app.post('/cookies')
    @idempotent(storage_backend=backend)
    async def cookies(request: Request):
        calls['cookies'] += 1
        response = JSONResponse({'calls': calls['cookies']})
        response.set_cookie('a', '1')
        response.set_cookie('b', '2')
        return response

    @app.post('/pretty')
    @idempotent(storage_backend=backend)
    async def pretty(request: Request):
        calls['pretty'] += 1
        return PrettyJSONResponse({'calls': calls['pretty'], 'nested': {'x': [1, 2]}})

    @app.post('/text')
    @idempotent(storage_backend=backend)
    async def text(request: Request):
        calls['text'] += 1
        return PlainTextResponse(f'charged #{calls["text"]}', status_code=201)

    @app.post('/bytes')
    @idempotent(storage_backend=backend)
    async def raw_bytes(request: Request):
        calls['bytes'] += 1
        return Response(content=b'\x00\xff' + bytes([calls['bytes']]), media_type='application/octet-stream')

    @app.post('/stream')
    @idempotent(storage_backend=backend)
    async def stream(request: Request):
        calls['stream'] += 1
        return StreamingResponse(iter([b'chunk-1 ', b'chunk-2']), media_type='text/plain')

    @app.post('/file')
    @idempotent(storage_backend=backend)
    async def file(request: Request):
        calls['file'] += 1
        return FileResponse(download)

    @app.post('/binary-body')
    @idempotent(storage_backend=backend)
    async def binary_body(request: Request):
        calls['binary-body'] += 1
        return {'size': len(await request.body()), 'calls': calls['binary-body']}

    @app.post('/binary-body-no-validation')
    @idempotent(storage_backend=backend, validate_signature=False)
    async def binary_body_no_validation(request: Request):
        calls['binary-body-no-validation'] += 1
        return {'size': len(await request.body()), 'calls': calls['binary-body-no-validation']}

    @app.post('/echo')
    @idempotent(storage_backend=backend)
    async def echo(request: Request):
        calls['echo'] += 1
        return {'query': sorted(request.query_params.multi_items()), 'calls': calls['echo']}

    @app.post('/private')
    @idempotent(storage_backend=backend)
    async def private(request: Request):
        calls['private'] += 1
        owner = request.cookies.get('session') or request.headers.get('Authorization')
        response = JSONResponse({'owner': owner})
        response.set_cookie('session', f'{owner}-renewed', httponly=True)
        return response

    @app.post('/authorization-only')
    @idempotent(storage_backend=backend, signature_headers=('Authorization',))
    async def authorization_only(request: Request):
        calls['authorization-only'] += 1
        return {'calls': calls['authorization-only']}

    @app.post('/tenant')
    @idempotent(storage_backend=backend, signature_headers=('X-Tenant',))
    async def tenant(request: Request):
        calls['tenant'] += 1
        return {'calls': calls['tenant']}

    @app.post('/no-signature-headers')
    @idempotent(storage_backend=backend, signature_headers=())
    async def no_signature_headers(request: Request):
        calls['no-signature-headers'] += 1
        return {'calls': calls['no-signature-headers']}

    @app.post('/flaky')
    @idempotent(storage_backend=backend)
    async def flaky(request: Request):
        calls['flaky'] += 1
        if calls['flaky'] == 1:
            return JSONResponse({'detail': 'unavailable'}, status_code=503)
        return {'calls': calls['flaky']}

    @app.post('/flaky-cached')
    @idempotent(storage_backend=backend, cache_status_codes=range(100, 600))
    async def flaky_cached(request: Request):
        calls['flaky-cached'] += 1
        if calls['flaky-cached'] == 1:
            return JSONResponse({'detail': 'unavailable'}, status_code=503)
        return {'calls': calls['flaky-cached']}

    @app.post('/only-2xx')
    @idempotent(storage_backend=backend, cache_status_codes=range(200, 300))
    async def only_2xx(request: Request):
        calls['only-2xx'] += 1
        return JSONResponse({'detail': 'bad request', 'calls': calls['only-2xx']}, status_code=400)

    @app.post('/renamed')
    @idempotent(storage_backend=backend)
    async def renamed(req: Request):
        calls['renamed'] += 1
        return {'path': req.url.path, 'calls': calls['renamed']}

    @app.post('/no-request')
    @idempotent(storage_backend=backend)
    async def no_request():
        return {'ok': True}

    return app


@pytest_asyncio.fixture
async def client(responses_app):
    transport = ASGITransport(app=responses_app)
    async with AsyncClient(transport=transport, base_url='http://test') as client:
        yield client


async def post_twice(client, url, **kwargs):
    headers = {'Idempotency-Key': 'key-1', **kwargs.pop('headers', {})}
    first = await client.post(url, headers=headers, **kwargs)
    # Send the retry exactly like the first request, without cookies picked up from the first response.
    client.cookies.clear()
    second = await client.post(url, headers=headers, **kwargs)
    return first, second


def assert_replayed(first, second):
    assert first.headers['X-Idempotency-Status'] == 'new'
    assert second.headers['X-Idempotency-Status'] == 'hit'
    assert second.status_code == first.status_code
    assert second.content == first.content
    assert second.headers['content-type'] == first.headers['content-type']
    assert int(second.headers['content-length']) == len(second.content)


@pytest.mark.parametrize(
    ('url', 'expected'),
    [
        ('/dict', {'ok': True, 'calls': 1}),
        ('/list', [1, 2, 1]),
        ('/model', {'name': 'widget', 'calls': 1}),
    ],
)
async def test_plain_return_values_are_cached_and_replayed(client, calls, url, expected):
    first, second = await post_twice(client, url)

    assert first.status_code == 200
    assert first.json() == expected
    assert_replayed(first, second)
    assert calls[url.lstrip('/')] == 1


@pytest.mark.parametrize(
    ('url', 'status_code', 'expected'),
    [
        ('/filtered', 201, {'name': 'alice', 'calls': 1}),
        ('/annotated', 200, {'name': 'bob', 'calls': 1, 'nickname': None}),
    ],
)
async def test_response_model_filtering_is_respected(client, calls, url, status_code, expected):
    first, second = await post_twice(client, url)

    assert first.status_code == status_code
    assert first.json() == expected
    assert 'password' not in first.text
    assert_replayed(first, second)
    assert calls[url.lstrip('/')] == 1


@pytest.mark.parametrize(
    ('url', 'status_code', 'content_type', 'content'),
    [
        ('/stacked', 200, 'application/json', b'{"name":"carol","calls":1,"nickname":null}'),
        ('/text-class', 200, 'text/plain; charset=utf-8', b'plain #1'),
        ('/no-content', 204, 'application/json', b''),
    ],
)
async def test_route_options_are_respected(client, calls, url, status_code, content_type, content):
    first, second = await post_twice(client, url)

    assert first.status_code == status_code
    assert first.headers.get('content-type') == content_type
    assert first.content == content
    assert second.headers['X-Idempotency-Status'] == 'hit'
    assert second.status_code == first.status_code
    assert second.content == first.content
    assert second.headers.get('content-type') == content_type
    assert calls[url.lstrip('/')] == 1


def without_idempotency_headers(response):
    return sorted(
        (name, value)
        for name, value in response.headers.multi_items()
        if name not in ('idempotency-key', 'x-idempotency-signature', 'x-idempotency-status')
    )


def assert_same_as_native(response, native):
    assert response.status_code == native.status_code
    assert response.content == native.content
    assert without_idempotency_headers(response) == without_idempotency_headers(native)


@pytest.mark.parametrize('case', FLOATS)
@pytest.mark.parametrize('name', ['metrics', 'constants'])
async def test_response_model_serialization_matches_fastapi(client, calls, name, case):
    native = await client.post(f'/native/{name}/{case}')
    first, second = await post_twice(client, f'/{name}/{case}')

    assert native.status_code == 200
    assert_same_as_native(first, native)
    assert_replayed(first, second)
    assert calls[name] == 1


@pytest.mark.parametrize('option', RESPONSE_MODEL_OPTIONS)
async def test_response_model_options_match_fastapi(client, calls, option):
    native = await client.post(f'/native/options/{option}')
    first, second = await post_twice(client, f'/options/{option}')

    assert native.status_code == 200
    if option != 'none':  # the option changes the output
        assert native.content != (await client.post('/native/options/none')).content
    assert_same_as_native(first, native)
    assert_replayed(first, second)
    assert calls[f'options/{option}'] == 1


@pytest.mark.parametrize('case', ['large', 'sum'])
async def test_custom_response_class_serialization_matches_fastapi(client, calls, case):
    native = await client.post(f'/native/json-class/{case}')
    first, second = await post_twice(client, f'/json-class/{case}')

    assert native.status_code == 200
    assert_same_as_native(first, native)
    assert_replayed(first, second)
    assert calls['json-class'] == 1


async def test_custom_response_class_rejects_nan_like_fastapi(client):
    with pytest.raises(ValueError, match='Out of range float values'):
        await client.post('/native/json-class/nan')
    with pytest.raises(ValueError, match='Out of range float values'):
        await client.post('/json-class/nan', headers={'Idempotency-Key': 'key-1'})


async def test_endpoint_called_outside_its_route_renders_plain_json(client, calls):
    # The matched route belongs to /outer, so its response_model does not apply to the inner endpoint's result.
    first, second = await post_twice(client, '/outer')

    assert first.json() == {'name': 'direct', 'calls': 1}
    assert_replayed(first, second)
    assert calls['called-directly'] == 1


async def test_injected_response_parameter_is_applied_and_replayed(client, calls):
    first, second = await post_twice(client, '/sub-response')

    assert first.status_code == 202
    assert first.headers['X-Custom'] == 'yes'
    assert first.headers['set-cookie'].startswith('session=abc')
    assert_replayed(first, second)
    assert second.headers['X-Custom'] == 'yes'
    assert second.headers.get_list('set-cookie') == first.headers.get_list('set-cookie')
    assert calls['sub-response'] == 1


async def test_dependency_headers_and_background_tasks(client, calls):
    first, second = await post_twice(client, '/dependency-header')

    assert first.json() == {'calls': 1}
    assert first.headers['X-From-Dependency'] == 'yes'
    assert_replayed(first, second)
    assert second.headers['X-From-Dependency'] == 'yes'
    assert calls['dependency-header'] == 1
    assert calls['background'] == 1


@pytest.mark.parametrize('variant', ['', '-sync'])
async def test_response_changes_made_by_dependencies_are_applied_like_fastapi(client, calls, variant):
    native = await client.post('/native/dependency-created')
    client.cookies.clear()
    first, second = await post_twice(client, f'/dependency-created{variant}')

    assert native.status_code == 201
    assert native.headers['X-From-Dependency'] == 'yes'
    assert len(native.headers.get_list('set-cookie')) == 2
    assert_same_as_native(first, native)
    assert_replayed(first, second)
    assert without_idempotency_headers(second) == without_idempotency_headers(native)
    assert calls[f'dependency-created{variant}'] == 1


@pytest.mark.parametrize('variant', ['', '-sync'])
async def test_server_error_status_set_by_a_dependency_is_not_cached(client, calls, variant):
    native = await client.post('/native/dependency-unavailable')
    client.cookies.clear()
    first, second = await post_twice(client, f'/dependency-unavailable{variant}')

    assert native.status_code == 503
    assert native.headers['Retry-After'] == '10'
    for response in (first, second):
        assert_same_as_native(response, native)
        assert response.headers['X-Idempotency-Status'] == 'new'
    assert calls[f'dependency-unavailable{variant}'] == 2


async def test_dependency_changes_without_idempotency_key(client, calls):
    native = await client.post('/native/dependency-created')
    client.cookies.clear()
    response = await client.post('/dependency-created-optional')

    assert_same_as_native(response, native)
    assert calls['dependency-created-optional'] == 1


@pytest.mark.parametrize('name', future_annotations.ENDPOINTS)
async def test_response_parameter_is_recognized_with_postponed_annotations(client, name):
    native = await client.post(f'/native/future/{name}')
    first, second = await post_twice(client, f'/future/{name}')

    assert native.status_code == 201
    assert_same_as_native(first, native)
    assert_replayed(first, second)
    assert second.headers['X-Endpoint'] == native.headers['X-Endpoint']


async def test_endpoint_with_a_postponed_response_annotation_keeps_its_parameter(client, calls):
    first, second = await post_twice(client, '/quoted')

    assert first.status_code == 201
    assert first.headers['X-Quoted'] == 'yes'
    assert first.headers['X-From-Dependency'] == 'yes'
    assert_replayed(first, second)
    assert calls['quoted'] == 1


async def test_hidden_response_parameter_is_added_only_when_needed():
    def annotated_response(request: Request, response: Annotated[Response, 'temporary']): ...

    def var_keyword(request: Request, **extra): ...

    def unresolvable(request: Request, other: 'DoesNotExist'): ...  # noqa: F821

    def taken_names(_idemptx_response: Request, _idemptx_response_1: str): ...

    def wrapper(*args, **kwargs): ...

    assert expose_sub_response(wrapper, annotated_response) is None
    assert not hasattr(wrapper, '__signature__')

    assert expose_sub_response(wrapper, var_keyword) == SUB_RESPONSE_PARAMETER
    assert list(inspect.signature(wrapper).parameters) == ['request', SUB_RESPONSE_PARAMETER, 'extra']

    assert expose_sub_response(wrapper, unresolvable) == SUB_RESPONSE_PARAMETER
    hidden = inspect.signature(wrapper).parameters[SUB_RESPONSE_PARAMETER]
    assert hidden.kind is inspect.Parameter.KEYWORD_ONLY
    assert hidden.annotation is Response

    assert expose_sub_response(wrapper, taken_names) == f'{SUB_RESPONSE_PARAMETER}_2'
    parameters = inspect.signature(wrapper).parameters
    assert list(parameters) == [SUB_RESPONSE_PARAMETER, f'{SUB_RESPONSE_PARAMETER}_1', f'{SUB_RESPONSE_PARAMETER}_2']
    assert parameters[SUB_RESPONSE_PARAMETER].annotation is Request


@pytest.mark.parametrize(
    ('endpoint', 'params', 'expected'),
    [
        (named_response, {}, {'ok': True}),
        (named_request, {}, {'method': 'POST'}),
        (named_query, {'_idemptx_response': 'abc'}, {'value': 'abc'}),
        (named_query_only, {'_idemptx_response': 'abc'}, {'value': 'abc'}),
    ],
    ids=lambda value: getattr(value, '__name__', None),
)
async def test_parameters_named_like_the_hidden_parameter_are_kept(backend, endpoint, params, expected):
    app = FastAPI()
    app.post('/native')(endpoint)
    app.post('/decorated')(idempotent(storage_backend=backend)(endpoint))

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        native = await client.post('/native', params=params)
        first, second = await post_twice(client, '/decorated', params=params)

    assert native.json() == expected
    assert_same_as_native(first, native)
    assert_replayed(first, second)


async def test_hidden_response_parameter_is_not_documented(responses_app):
    operation = responses_app.openapi()['paths']['/dependency-created']['post']

    assert 'parameters' not in operation
    assert 'requestBody' not in operation


async def direct_item(request: Request, item: Item) -> Item:
    return item


def sync_direct_item(request: Request, item: Item) -> Item:
    return item


def direct_request(headers: list[tuple[bytes, bytes]]) -> Request:
    """A request to call a decorated endpoint with directly, outside any route."""

    async def receive():
        return {'type': 'http.request', 'body': b'', 'more_body': False}

    scope = {'type': 'http', 'method': 'POST', 'path': '/direct', 'query_string': b'', 'headers': headers}
    return Request(scope, receive)


@pytest.mark.parametrize('endpoint', [direct_item, sync_direct_item], ids=['async', 'sync'])
async def test_decorated_endpoint_is_a_coroutine_function_that_returns_a_response(backend, endpoint):
    # What the annotations of idempotent() declare, and tests/typing checks: the decorated function is a coroutine
    # function, a plain def endpoint's too, and returns a Response, except with required=False for a request without
    # an Idempotency-Key, which gets the endpoint's own return value.
    item = Item(name='direct', calls=1)
    decorated = idempotent(storage_backend=backend)(endpoint)
    optional = idempotent(storage_backend=backend, required=False)(endpoint)

    assert inspect.iscoroutinefunction(decorated)
    assert inspect.iscoroutinefunction(optional)
    first = await decorated(direct_request([(b'idempotency-key', b'key-1')]), item)
    second = await decorated(direct_request([(b'idempotency-key', b'key-1')]), item)
    assert isinstance(first, Response)
    assert json.loads(first.body) == {'name': 'direct', 'calls': 1}
    assert isinstance(second, Response)
    assert second.body == first.body
    assert second.headers['X-Idempotency-Status'] == 'hit'
    assert await optional(direct_request([]), item) is item


@pytest.mark.parametrize('url', ['/sync-dict', '/sync-json'])
async def test_sync_endpoint_runs_in_threadpool_and_is_replayed(client, calls, threads, url):
    first, second = await post_twice(client, url)

    assert first.status_code == 200
    assert first.json() == {'calls': 1}
    assert_replayed(first, second)
    assert calls[url.lstrip('/')] == 1
    assert threads and threading.get_ident() not in threads


async def test_sync_endpoint_without_key_when_not_required(client, calls):
    first = await client.post('/sync-optional')
    second = await client.post('/sync-optional')

    assert first.json() == {'calls': 1}
    assert second.json() == {'calls': 2}
    assert 'X-Idempotency-Status' not in second.headers


async def test_multiple_set_cookie_headers_are_replayed(client, calls):
    first, second = await post_twice(client, '/cookies')

    assert len(first.headers.get_list('set-cookie')) == 2
    assert second.headers.get_list('set-cookie') == first.headers.get_list('set-cookie')
    assert_replayed(first, second)
    assert calls['cookies'] == 1


# Headers in no order of their names, with two lines of one name apart from each other, and a Location.
UNSORTED_HEADERS = [
    (b'x-zebra', b'1'),
    (b'set-cookie', b'first=1; Path=/'),
    (b'location', b'/orders/1'),
    (b'set-cookie', b'second=2; Path=/'),
    (b'x-alpha', b'2'),
]


def created() -> Response:
    """A 201 with UNSORTED_HEADERS, and the content-length that Response() set among them."""
    response = Response(b'created', status_code=201)
    response.raw_headers = [*UNSORTED_HEADERS[:2], *response.raw_headers, *UNSORTED_HEADERS[2:]]
    return response


async def test_loaded_response_has_the_stored_headers_in_their_order_and_its_content_length_last():
    loaded = load_response(dump_response(created(), None))

    assert (loaded.status_code, loaded.body) == (201, b'created')
    assert loaded.raw_headers == [*UNSORTED_HEADERS, (b'content-length', b'7')]


async def test_replayed_201_has_the_headers_of_the_first_response_in_their_order(backend, calls):
    app = FastAPI()
    install_exception_handlers(app)

    @app.post('/orders')
    @idempotent(storage_backend=backend)
    async def create_order(request: Request):
        calls['orders'] += 1
        return created()

    async with client_for(app) as client, asyncio.timeout(STEP_TIMEOUT):
        first, second = await post_twice(client, '/orders')

    def headers_but(response, *names: str) -> list[tuple[str, str]]:
        return [(name, value) for name, value in response.headers.multi_items() if name not in names]

    assert (first.status_code, first.headers['X-Idempotency-Status']) == (201, 'new')
    assert (second.status_code, second.headers['X-Idempotency-Status'], second.content) == (201, 'hit', b'created')
    assert first.headers['location'] == '/orders/1'
    # Header for header, but for its status, which says that it is a replay, and its content-length, which it computes
    # again and puts after the headers that were stored.
    assert headers_but(second, 'x-idempotency-status') == [
        *headers_but(first, 'x-idempotency-status', 'content-length'),
        ('content-length', '7'),
    ]
    assert calls['orders'] == 1


async def test_custom_json_response_subclass_is_replayed_byte_for_byte(client, calls):
    first, second = await post_twice(client, '/pretty')

    assert b'\n' in first.content
    assert_replayed(first, second)
    assert calls['pretty'] == 1


@pytest.mark.parametrize(
    ('url', 'status_code', 'content'),
    [
        ('/text', 201, b'charged #1'),
        ('/bytes', 200, b'\x00\xff\x01'),
    ],
)
async def test_non_json_responses_are_replayed(client, calls, url, status_code, content):
    first, second = await post_twice(client, url)

    assert first.status_code == status_code
    assert first.content == content
    assert_replayed(first, second)
    assert calls[url.lstrip('/')] == 1


@pytest.mark.parametrize(
    ('url', 'content'),
    [
        ('/stream', b'chunk-1 chunk-2'),
        ('/file', b'file body'),
    ],
)
async def test_streaming_and_file_responses_are_not_cached_and_warn_once(client, calls, caplog, url, content):
    caplog.set_level(logging.WARNING, logger='idemptx')
    headers = {'Idempotency-Key': 'key-1'}

    responses = [await client.post(url, headers=headers) for _ in range(3)]

    assert [response.content for response in responses] == [content] * 3
    assert [response.headers['X-Idempotency-Status'] for response in responses] == ['new'] * 3
    assert calls[url.lstrip('/')] == 3
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and r.name == 'idemptx.responses']
    assert len(warnings) == 1
    assert 'cannot be replayed' in warnings[0].getMessage()


@pytest.mark.parametrize('url', ['/binary-body', '/binary-body-no-validation'])
async def test_non_utf8_body(client, calls, url):
    first, second = await post_twice(client, url, content=b'\xff\xfe\xfd')

    assert first.status_code == 200
    assert first.json() == {'size': 3, 'calls': 1}
    assert_replayed(first, second)
    assert calls[url.lstrip('/')] == 1


async def test_signature_is_not_computed_without_validation(client, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError('hash_request must not be called when validate_signature=False')

    monkeypatch.setattr('idemptx.decorator.hash_request', fail)

    first, second = await post_twice(client, '/binary-body-no-validation', content=b'payload')

    assert 'X-Idempotency-Signature' not in first.headers
    assert_replayed(first, second)


async def test_volatile_headers_do_not_conflict(client, calls):
    headers = {'Idempotency-Key': 'key-1'}
    first = await client.post(
        '/echo', json={'x': 1}, headers={**headers, 'X-Request-ID': 'one', 'User-Agent': 'a', 'traceparent': 't1'}
    )
    second = await client.post(
        '/echo', json={'x': 1}, headers={**headers, 'X-Request-ID': 'two', 'User-Agent': 'b', 'traceparent': 't2'}
    )

    assert_replayed(first, second)
    assert calls['echo'] == 1


async def test_query_parameter_order_does_not_conflict(client, calls):
    headers = {'Idempotency-Key': 'key-1'}
    first = await client.post('/echo?a=1&b=2', headers=headers)
    second = await client.post('/echo?b=2&a=1', headers=headers)

    assert_replayed(first, second)
    assert calls['echo'] == 1


async def test_query_parameter_values_still_conflict(client):
    headers = {'Idempotency-Key': 'key-1'}
    first = await client.post('/echo?a=1&a=2', headers=headers)
    other_order = await client.post('/echo?a=2&a=1', headers=headers)
    other_value = await client.post('/echo?a=1&a=3', headers=headers)

    assert first.status_code == 200
    assert other_order.status_code == 422
    assert other_value.status_code == 422


async def test_missing_key_and_request_in_progress_status_codes(client, backend, calls):
    missing = await client.post('/dict')
    assert missing.status_code == 400
    assert missing.json() == {'detail': 'Missing Idempotency-Key'}

    assert await resolve(backend.acquire_lock(storage_key('/dict'), ttl=60, token='another-request'))
    in_progress = await client.post('/dict', headers={'Idempotency-Key': 'key-1'})
    assert in_progress.status_code == 409
    assert in_progress.headers['Retry-After'] == str(RequestInProgressException.default_retry_after)
    assert calls['dict'] == 0


async def test_conflict_status_code_and_detail(client):
    headers = {'Idempotency-Key': 'key-1'}
    await client.post('/echo', json={'x': 1}, headers=headers)
    conflict = await client.post('/echo', json={'x': 2}, headers=headers)

    assert conflict.status_code == 422
    assert conflict.json() == {'detail': 'Request payload does not match previous Idempotency-Key usage.'}


async def test_authorization_is_part_of_the_signature_by_default(client, calls):
    headers = {'Idempotency-Key': 'key-1'}
    first = await client.post('/echo', headers={**headers, 'Authorization': 'Bearer user-a'})
    second = await client.post('/echo', headers={**headers, 'Authorization': 'Bearer user-b'})

    assert first.status_code == 200
    assert second.status_code == 422
    assert calls['echo'] == 1


@pytest.mark.parametrize(
    ('alice', 'bob'),
    [
        ({'Cookie': 'session=alice'}, {'Cookie': 'session=bob'}),
        ({'Authorization': 'Bearer alice'}, {'Authorization': 'Bearer bob'}),
    ],
    ids=['cookie', 'authorization'],
)
async def test_users_sharing_a_key_do_not_get_each_others_response(client, calls, alice, bob):
    headers = {'Idempotency-Key': 'shared-key'}

    async def post(credentials):
        client.cookies.clear()
        return await client.post('/private', json={'amount': 10}, headers={**headers, **credentials})

    first = await post(alice)
    retry = await post(alice)
    other_user = await post(bob)

    assert 'alice' in first.json()['owner']
    assert_replayed(first, retry)
    assert other_user.status_code == 422
    assert 'alice' not in other_user.text
    assert 'set-cookie' not in other_user.headers
    assert calls['private'] == 1


async def test_signature_headers_are_configurable(client, calls):
    headers = {'Idempotency-Key': 'key-1'}

    first = await client.post('/tenant', headers={**headers, 'X-Tenant': 'a', 'Authorization': 'Bearer user-a'})
    same_tenant = await client.post('/tenant', headers={**headers, 'x-tenant': 'a', 'Authorization': 'Bearer user-b'})
    other_tenant = await client.post('/tenant', headers={**headers, 'X-Tenant': 'b', 'Authorization': 'Bearer user-a'})
    assert_replayed(first, same_tenant)
    assert other_tenant.status_code == 422
    assert calls['tenant'] == 1

    first = await client.post('/authorization-only', headers={**headers, 'Cookie': 'session=a; tracking=1'})
    second = await client.post('/authorization-only', headers={**headers, 'Cookie': 'session=a; tracking=2'})
    assert_replayed(first, second)
    assert calls['authorization-only'] == 1

    first = await client.post('/no-signature-headers', headers={**headers, 'Authorization': 'Bearer user-a'})
    second = await client.post('/no-signature-headers', headers={**headers, 'Authorization': 'Bearer user-b'})
    assert_replayed(first, second)
    assert calls['no-signature-headers'] == 1


async def test_signature_headers_rejects_a_plain_string(backend):
    with pytest.raises(TypeError, match='signature_headers must be a sequence'):
        idempotent(storage_backend=backend, signature_headers='Authorization')


async def test_server_errors_are_not_cached_by_default(client, calls):
    headers = {'Idempotency-Key': 'key-1'}
    failed = await client.post('/flaky', headers=headers)
    retried = await client.post('/flaky', headers=headers)
    replayed = await client.post('/flaky', headers=headers)

    assert failed.status_code == 503
    assert failed.headers['X-Idempotency-Status'] == 'new'
    assert retried.status_code == 200
    assert retried.json() == {'calls': 2}
    assert_replayed(retried, replayed)
    assert calls['flaky'] == 2


async def test_cache_status_codes_is_configurable(client, calls):
    first, second = await post_twice(client, '/flaky-cached')
    assert first.status_code == 503
    assert_replayed(first, second)
    assert calls['flaky-cached'] == 1

    first, second = await post_twice(client, '/only-2xx')
    assert first.status_code == 400
    assert second.status_code == 400
    assert second.headers['X-Idempotency-Status'] == 'new'
    assert calls['only-2xx'] == 2


CLIENT_ERRORS = pytest.mark.parametrize('status_code', [409, 422])
# What cache_status_codes says of a status code: nothing (the default, which caches every status code but 5xx), that
# it is cached, or that it is not.
CACHE_STATUS_CODES = {
    'default': lambda status_code: {},
    'included': lambda status_code: {'cache_status_codes': (200, status_code)},
    'excluded': lambda status_code: {'cache_status_codes': [code for code in range(100, 600) if code != status_code]},
}


def client_error_app(backend, calls: Counter, status_code: int, **options) -> FastAPI:
    """An app whose endpoint returns a response with `status_code` at /returns, and raises an HTTPException at /raises."""
    app = FastAPI()
    install_exception_handlers(app)

    @app.post('/returns')
    @idempotent(storage_backend=backend, **options)
    async def returns(request: Request):
        calls['returns'] += 1
        return JSONResponse({'calls': calls['returns']}, status_code=status_code)

    @app.post('/raises')
    @idempotent(storage_backend=backend, **options)
    async def raises(request: Request):
        calls['raises'] += 1
        raise HTTPException(status_code, detail=f'call {calls["raises"]}')

    return app


@CLIENT_ERRORS
@pytest.mark.parametrize('cache_status_codes', CACHE_STATUS_CODES)
async def test_client_error_that_the_endpoint_returns_is_cached_unless_its_status_code_is_left_out(
    backend, calls, status_code, cache_status_codes
):
    app = client_error_app(backend, calls, status_code, **CACHE_STATUS_CODES[cache_status_codes](status_code))
    async with client_for(app) as client, asyncio.timeout(STEP_TIMEOUT):
        first, second = await post_twice(client, '/returns')

    assert (first.status_code, first.json()) == (status_code, {'calls': 1})
    if cache_status_codes == 'excluded':
        assert (second.status_code, second.headers['X-Idempotency-Status']) == (status_code, 'new')
        assert second.json() == {'calls': 2}
        assert calls['returns'] == 2
    else:
        assert_replayed(first, second)
        assert calls['returns'] == 1


@CLIENT_ERRORS
@pytest.mark.parametrize('cache_status_codes', ['default', 'included'])
async def test_client_error_that_the_endpoint_raises_is_never_cached(backend, calls, status_code, cache_status_codes):
    app = client_error_app(backend, calls, status_code, **CACHE_STATUS_CODES[cache_status_codes](status_code))
    async with client_for(app) as client, asyncio.timeout(STEP_TIMEOUT):
        first, second = await post_twice(client, '/raises')

    assert [(response.status_code, response.json()) for response in (first, second)] == [
        (status_code, {'detail': 'call 1'}),
        (status_code, {'detail': 'call 2'}),
    ]
    assert calls['raises'] == 2


async def test_request_parameter_can_have_any_name(client, calls):
    first, second = await post_twice(client, '/renamed')

    assert first.json() == {'path': '/renamed', 'calls': 1}
    assert_replayed(first, second)
    assert calls['renamed'] == 1


async def test_missing_request_parameter_raises(client):
    with pytest.raises(ValueError, match='Request'):
        await client.post('/no-request', headers={'Idempotency-Key': 'key-1'})


async def test_cache_record_is_versioned_and_json_serializable(client, backend):
    await client.post('/cookies', headers={'Idempotency-Key': 'key-1'})

    record = await resolve(backend.get(storage_key('/cookies')))

    assert record['version'] == 2
    assert record['status_code'] == 200
    assert record['media_type'] == 'application/json'
    assert base64.b64decode(record['body']) == b'{"calls":1}'
    assert ['content-type', 'application/json'] in record['headers']
    assert [name for name, _ in record['headers']].count('set-cookie') == 2
    assert 'content-length' not in [name for name, _ in record['headers']]
    assert json.loads(json.dumps(record)) == record


# A record of idemptx 0.2.x, which had no version: a decoded JSON body and a flat header dict.
UNVERSIONED_RECORD = {
    'data': {'legacy': True},
    'status_code': 201,
    'headers': {'content-type': 'application/json'},
    'request_signature': None,
}
OTHER_VERSION_RECORD = {'version': 99, 'status_code': 200, 'headers': [], 'body': '', 'request_signature': None}
# What no version of idemptx stores, but a backend may hold: a dict, so a record, not a miss (only None is one).
EMPTY_RECORD: dict = {}
OTHER_FORMATS = pytest.mark.parametrize(
    'record', [UNVERSIONED_RECORD, OTHER_VERSION_RECORD, EMPTY_RECORD], ids=['no-version', 'other-version', 'empty']
)


@OTHER_FORMATS
async def test_record_of_another_format_fails_the_request_without_running_the_endpoint(client, backend, calls, record):
    """A stored record that this version cannot read is an error, never a miss that would run the endpoint again."""
    key = storage_key('/binary-body-no-validation')
    assert await resolve(backend.commit_result(key, record, ttl=60, token='another-request')) is True

    response = await client.post('/binary-body-no-validation', headers={'Idempotency-Key': 'key-1'}, content=b'x')

    assert response.status_code == 500
    assert response.json() == {'detail': f'Unsupported cached response format version: {record.get("version")!r}'}
    assert calls['binary-body-no-validation'] == 0


@OTHER_FORMATS
async def test_record_of_another_format_with_another_signature_conflicts_without_running_the_endpoint(
    client, backend, calls, record
):
    """With validation enabled, a missing or mismatched signature gives a 422 before the format is checked."""
    key = storage_key('/binary-body')
    assert await resolve(backend.commit_result(key, record, ttl=60, token='another-request')) is True

    response = await client.post('/binary-body', headers={'Idempotency-Key': 'key-1'}, content=b'x')

    assert response.status_code == 422
    assert response.json() == {'detail': 'Request payload does not match previous Idempotency-Key usage.'}
    assert calls['binary-body'] == 0


@OTHER_FORMATS
async def test_record_of_another_format_is_refused(record):
    with pytest.raises(IdempotencyException, match='Unsupported cached response format version'):
        load_response(record)
