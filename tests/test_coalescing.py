"""
@coalesce within one event loop: which requests share one run of the endpoint, what they get, and what happens when
the request that runs it is cancelled, fails or runs out of time.

Every test runs with both an `async def` and a plain `def` endpoint unless it is about one of them, and checks at its end
(see the coalescing_state fixture) that every flight was closed and unregistered exactly once, that nothing is left in
the registries, and that asyncio reported no error. Races are ordered with events and the seams of
`__idemptx_coalesce__.hooks`, never with sleeps.
"""

import array
import asyncio
import functools
import gc
import inspect
import logging
import os
import sys
import tempfile
import threading
import types
from collections.abc import AsyncIterator
from contextvars import Context, ContextVar, copy_context
from typing import Any

import anyio.lowlevel
import anyio.to_thread
import pytest
import pytest_asyncio
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from httpx import ASGITransport, AsyncClient
from idemptx import coalesce, coalescing
from idemptx import decorator as decorator_module
from idemptx._key_scope_check import key_scope_name
from pydantic import BaseModel
from starlette.background import BackgroundTask
from starlette.requests import ClientDisconnect
from starlette.testclient import TestClient

from tests.coalescing_helpers import (
    KEEPING_HEADERS,
    NAMED_CANCEL_SOURCES,
    REQUEST_NAME,
    Clock,
    Handler,
    Watch,
    adding_header_lines,
    apart,
    build,
    hooks_of,
    keeping_lines,
    named,
    responding_with,
    stop_requests,
    together,
)
from tests.coalescing_redis_helpers import coalescer_of, text
from tests.helpers import STEP_TIMEOUT, client_for, ended, wait_for, wait_for_abandoned_tasks, wait_until
from tests.locking_helpers import RecordLeaving

pytestmark = [
    pytest.mark.usefixtures('coalescing_state'),
    pytest.mark.filterwarnings('error:coroutine .* was never awaited:RuntimeWarning'),
    pytest.mark.filterwarnings('error::pytest.PytestUnraisableExceptionWarning'),
]

KINDS = ['async', 'def']


@pytest_asyncio.fixture(autouse=True)
async def requests_end_with_their_test(coalescing_state: Any) -> AsyncIterator[None]:
    """Ends what a test left under way, held or waiting, while its event loop still runs (see stop_requests)."""
    yield
    await stop_requests(coalescing_state)


@pytest.fixture(params=KINDS)
def handler(request: pytest.FixtureRequest) -> Handler:
    return Handler(request.param)


def recording(wrapper: Any, responses: list) -> Any:
    """`wrapper`, recording each Response object it returns."""

    @functools.wraps(wrapper)
    async def recorded(*args: Any, **kwargs: Any) -> Response:
        response = await wrapper(*args, **kwargs)
        responses.append(response)
        return response

    return recorded


def records_of(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == 'idemptx.coalescing' and r.levelno == level]


# ------------------------------------------------------------------------------------------------ sharing one run


@pytest.mark.asyncio
async def test_concurrent_identical_requests_share_one_run_with_responses_of_their_own(handler):
    responses: list[Response] = []
    app = FastAPI()
    wrapper = coalesce()(handler.endpoint())
    app.add_api_route('/r', recording(wrapper, responses), methods=['GET'])
    watch = Watch(wrapper)
    gate = handler.hold('a')
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        others = [named(name, lambda: client.get('/r')) for name in 'bcd']
        await watch.joined_by('b', 'c', 'd')
        gate.open()
        await ended(a, *others)
        replies = [a.result()] + [task.result() for task in others]

    assert handler.calls == ['a']
    assert [reply.json() for reply in replies] == [{'ran': 'a'}] * 4
    assert len({id(response) for response in responses}) == 4
    assert len({id(response.raw_headers) for response in responses}) == 4
    assert len({id(response.headers) for response in responses}) == 4


@pytest.mark.asyncio
async def test_request_arriving_once_the_response_was_handed_out_runs_the_endpoint_again(handler):
    app, wrapper = build(handler.endpoint())
    sending, send_on = asyncio.Event(), asyncio.Event()

    async def slow_first_send(scope, receive, send):
        async def held(message):
            if message['type'] == 'http.response.start' and REQUEST_NAME.get() == 'a':
                sending.set()
                await send_on.wait()
            await send(message)

        await app(scope, receive, held)

    async with client_for(slow_first_send) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(sending)  # a's response was handed out, and its client has not got it yet
        b = await asyncio.wait_for(named('b', lambda: client.get('/r')), STEP_TIMEOUT)
        send_on.set()
        await ended(a)
        assert a.result().json() == {'ran': 'a'}

    assert b.json() == {'ran': 'b'}
    assert handler.calls == ['a', 'b']


@pytest.mark.asyncio
async def test_requests_with_different_keys_do_not_wait_for_each_other(handler):
    app, _ = build(handler.endpoint())
    async with client_for(app) as client:
        a, b = await apart(handler, lambda: client.get('/r?x=1'), lambda: client.get('/r?x=2'))
    assert (a.json(), b.json()) == ({'ran': 'a'}, {'ran': 'b'})


@pytest.mark.asyncio
async def test_new_key_runs_alone_once_max_in_flight_keys_are_coalesced(handler, coalescing_state):
    app, wrapper = build(handler.endpoint(), max_in_flight=1)
    watch = Watch(wrapper)
    gate = handler.hold('a')
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r?k=1'))
        await wait_for(gate.entered)
        b = await asyncio.wait_for(named('b', lambda: client.get('/r?k=2')), STEP_TIMEOUT)
        c = named('c', lambda: client.get('/r?k=1'))  # a key that is coalesced already always joins
        await watch.joined_by('c')
        (registry,) = coalescing_state.registries
        assert len(registry.flights) == 1 and len(registry.slots) == 1
        gate.open()
        await ended(a, c)
        assert [a.result().json(), c.result().json()] == [{'ran': 'a'}, {'ran': 'a'}]

    assert b.json() == {'ran': 'b'}
    assert handler.calls == ['a', 'b']
    assert len(coalescing_state.flights) == 1  # b never registered


# ------------------------------------------------------------------------------------------------ the key


@pytest.mark.asyncio
@pytest.mark.parametrize('header', ['Authorization', 'Cookie', 'X-API-Key', 'Host', 'Accept-Language'])
async def test_requests_differing_in_a_header_do_not_share(handler, header):
    handler.respond = lambda request, name: {'ran': name, 'value': request.headers.get(header)}
    app, _ = build(handler.endpoint())
    async with client_for(app) as client:
        a, b = await apart(
            handler,
            lambda: client.get('/r', headers={header: 'one'}),
            lambda: client.get('/r', headers={header: 'two'}),
        )
    assert (a.json(), b.json()) == ({'ran': 'a', 'value': 'one'}, {'ran': 'b', 'value': 'two'})


@pytest.mark.asyncio
@pytest.mark.parametrize('same_value', [True, False], ids=['same-value', 'other-value'])
async def test_header_line_is_in_the_key_whatever_the_case_of_its_name(handler, same_value):
    lines = {'a': [(b'AUTHORIZATION', b'one')], 'b': [(b'Authorization', b'one' if same_value else b'two')]}
    app, wrapper = build(handler.endpoint())
    async with client_for(adding_header_lines(app, lines.__getitem__)) as client:
        if same_value:
            a, b = await together(handler, Watch(wrapper), lambda: client.get('/r'), lambda: client.get('/r'))
            assert a.json() == b.json() == {'ran': 'a'}
        else:
            await apart(handler, lambda: client.get('/r'), lambda: client.get('/r'))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('first', 'second'),
    [
        ({'url': '/r?a=1&b=2'}, {'url': '/r?b=2&a=1'}),
        ({'url': '/r?a=%41'}, {'url': '/r?a=A'}),
        ({'url': '/r', 'content': b'one'}, {'url': '/r', 'content': b'two'}),
        ({'url': '/r'}, {'url': '/r', 'method': 'HEAD'}),
    ],
    ids=['query-order', 'query-encoding', 'body', 'get-and-head'],
)
async def test_requests_differing_in_their_query_body_or_method_do_not_share(handler, first, second):
    app, _ = build(handler.endpoint(), methods=('GET', 'HEAD'))

    def send(client, options):
        return lambda: client.request(options.get('method', 'GET'), options['url'], content=options.get('content'))

    async with client_for(app) as client:
        await apart(handler, send(client, first), send(client, second))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('second', 'differs'),
    [
        ({'url': 'https://test/r'}, 'scheme'),
        ({'url': '/r', 'root_path': '/v1'}, 'root_path'),
        ({'url': '/%72'}, 'raw_path'),
    ],
    ids=['scheme', 'root-path', 'raw-path'],
)
async def test_requests_differing_only_in_their_scheme_root_path_or_raw_path_do_not_share(handler, second, differs):
    parts = ('scheme', 'root_path', 'path', 'raw_path')
    handler.respond = lambda request, name: {part: text(request.scope.get(part)) for part in parts}
    app, _ = build(handler.endpoint())
    transport = ASGITransport(app=app, root_path=second.get('root_path', ''))
    async with client_for(app) as client, AsyncClient(transport=transport, base_url='http://test') as other:
        a, b = await apart(handler, lambda: client.get('/r'), lambda: other.get(second['url']))
    assert [part for part in parts if a.json()[part] != b.json()[part]] == [differs]


@pytest.mark.asyncio
async def test_same_endpoint_in_two_apps_with_different_response_models_does_not_share(handler):
    class Short(BaseModel):
        ran: str

    class Long(BaseModel):
        ran: str
        extra: str = 'long'

    endpoint = coalesce()(handler.endpoint())
    first, second = FastAPI(), FastAPI()
    first.add_api_route('/r', endpoint, methods=['GET'], response_model=Short)
    second.add_api_route('/r', endpoint, methods=['GET'], response_model=Long)
    async with client_for(first) as client_a, client_for(second) as client_b:
        a, b = await apart(handler, lambda: client_a.get('/r'), lambda: client_b.get('/r'))
    assert (a.json(), b.json()) == ({'ran': 'a'}, {'ran': 'b', 'extra': 'long'})


@pytest.mark.asyncio
async def test_apps_that_share_a_route_do_not_share(handler):
    # The second app holds the very route objects of the first: only the app tells their requests apart.
    handler.respond = lambda request, name: {'ran': name, 'app': request.app.title}
    first, wrapper = build(handler.endpoint(), app=FastAPI(title='first'))
    second = FastAPI(title='second', routes=first.router.routes)
    watch = Watch(wrapper)
    gate = handler.hold('a')
    async with client_for(first) as client_a, client_for(second) as client_b:
        a = named('a', lambda: client_a.get('/r'))
        await wait_for(gate.entered)
        b = named('b', lambda: client_b.get('/r'))
        try:
            await wait_until(lambda: 'b' in watch.drove or 'b' in watch.joined)
            assert 'b' not in watch.joined  # b drives a flight of its own, and gets its response while a is held
            await ended(b)
            assert not a.done()
        finally:
            gate.open()
        await ended(a)
    assert (a.result().json(), b.result().json()) == ({'ran': 'a', 'app': 'first'}, {'ran': 'b', 'app': 'second'})
    assert handler.calls == ['a', 'b']


@pytest.mark.asyncio
async def test_each_endpoint_has_a_registry_of_its_own_in_an_event_loop(handler, coalescing_state):
    # Two endpoints at the same path, in one event loop: the flight of x, on the first, takes no place among the
    # max_in_flight=1 of the second, whose requests a and b are still coalesced.
    other = Handler(handler.kind)
    first, _ = build(handler.endpoint())
    second, wrapper = build(other.endpoint(), max_in_flight=1)
    watch = Watch(wrapper)
    gate = handler.hold('x')
    async with client_for(first) as client_x, client_for(second) as client:
        x = named('x', lambda: client_x.get('/r'))
        await wait_for(gate.entered)
        a, b = await together(other, watch, lambda: client.get('/r'), lambda: client.get('/r'))
        assert not x.done()
        gate.open()
        await ended(x)
    assert (x.result().json(), a.json(), b.json()) == ({'ran': 'x'}, {'ran': 'a'}, {'ran': 'a'})
    assert (handler.calls, other.calls) == (['x'], ['a'])
    assert len(coalescing_state.registries) == 2


@pytest.mark.asyncio
async def test_same_app_mounted_twice_does_not_share_across_mounts(handler):
    inner, _ = build(handler.endpoint())
    outer = FastAPI()
    outer.mount('/v1', inner)
    outer.mount('/v2', inner)
    async with client_for(outer) as client:
        await apart(handler, lambda: client.get('/v1/r'), lambda: client.get('/v2/r'))


@pytest.mark.asyncio
async def test_ignored_header_does_not_keep_requests_apart(handler):
    app, wrapper = build(handler.endpoint(), ignore_headers=('Traceparent',))
    async with client_for(app) as client:
        a, b = await together(
            handler,
            Watch(wrapper),
            lambda: client.get('/r', headers={'traceparent': '00-1'}),
            lambda: client.get('/r', headers={'traceparent': '00-2'}),
        )
    assert (a.json(), b.json()) == ({'ran': 'a'}, {'ran': 'a'})
    assert handler.calls == ['a']


@pytest.mark.asyncio
async def test_values_of_a_repeated_header_in_another_order_do_not_share(handler):
    app, _ = build(handler.endpoint())
    async with client_for(app) as client:
        await apart(
            handler,
            lambda: client.get('/r', headers=[('x-tag', '1'), ('x-tag', '2')]),
            lambda: client.get('/r', headers=[('x-tag', '2'), ('x-tag', '1')]),
        )


def tenant_of(request: Request) -> str:
    return f'tenant:{request.headers["x-tenant"]}'


@pytest.mark.asyncio
async def test_requests_with_different_scopes_do_not_share(handler):
    app, wrapper = build(handler.endpoint(), key_scope=tenant_of, ignore_headers=('X-Tenant',))
    async with client_for(app) as client:
        await apart(
            handler,
            lambda: client.get('/r', headers={'x-tenant': 'red'}),
            lambda: client.get('/r', headers={'x-tenant': 'blue'}),
        )
        handler.calls.clear()
        a, b = await together(
            handler,
            Watch(wrapper),
            lambda: client.get('/r', headers={'x-tenant': 'red'}),
            lambda: client.get('/r', headers={'x-tenant': 'red'}),
        )
    assert handler.calls == ['a']
    assert b.json() == {'ran': 'a'}


@pytest.mark.asyncio
async def test_public_route_keys_only_on_listed_headers(handler):
    app, wrapper = build(handler.endpoint(), public=True)
    async with client_for(app) as client:
        await apart(
            handler,
            lambda: client.get('/r', headers={'accept': 'text/plain'}),
            lambda: client.get('/r', headers={'accept': 'application/json'}),
        )
        handler.calls.clear()
        a, b = await together(
            handler,
            Watch(wrapper),
            lambda: client.get('/r', headers={'authorization': 'Bearer alice', 'x-other': '1'}),
            lambda: client.get('/r', headers={'authorization': 'Bearer bob', 'x-other': '2'}),
        )
    assert handler.calls == ['a']
    assert b.json() == {'ran': 'a'}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('header', 'values'),
    [
        ('Host', ('red.example', 'blue.example')),
        ('Accept', ('text/plain', 'application/json')),
        ('Accept-Encoding', ('gzip', 'br')),
        ('Accept-Language', ('en', 'fr')),
    ],
    ids=['host', 'accept', 'accept-encoding', 'accept-language'],
)
async def test_public_route_keeps_requests_differing_in_a_listed_header_apart(handler, header, values):
    handler.respond = lambda request, name: {'ran': name, 'value': request.headers.get(header)}
    app, _ = build(handler.endpoint(), public=True)
    async with client_for(app) as client:
        a, b = await apart(
            handler,
            lambda: client.get('/r', headers={header: values[0]}),
            lambda: client.get('/r', headers={header: values[1]}),
        )
    assert (a.json(), b.json()) == ({'ran': 'a', 'value': values[0]}, {'ran': 'b', 'value': values[1]})


@pytest.mark.asyncio
async def test_public_response_varying_on_an_unlisted_header_goes_only_to_requests_with_its_value(handler):
    def respond(request, name):
        return JSONResponse({'ran': name, 'group': request.headers.get('x-group')}, headers={'Vary': 'X-Group'})

    handler.respond = respond
    app, wrapper = build(handler.endpoint(), public=True)
    watch = Watch(wrapper)
    gate = handler.hold('a')
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r', headers={'x-group': 'red'}))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r', headers={'x-group': 'blue'}))
        c = named('c', lambda: client.get('/r', headers={'x-group': 'red'}))
        await watch.joined_by('b', 'c')
        gate.open()
        await ended(a, b, c)
        replies = [task.result().json() for task in (a, b, c)]

    assert replies == [
        {'ran': 'a', 'group': 'red'},
        {'ran': 'b', 'group': 'blue'},
        {'ran': 'a', 'group': 'red'},
    ]
    assert handler.calls == ['a', 'b']


# ------------------------------------------------------------------------------------------------ requests left out


@pytest.mark.asyncio
@pytest.mark.parametrize('value', ['k-1', ''])
async def test_request_with_an_idempotency_key_runs_alone(handler, value):
    app, _ = build(handler.endpoint())
    async with client_for(app) as client:
        await apart(
            handler,
            lambda: client.get('/r', headers={'Idempotency-Key': value}),
            lambda: client.get('/r', headers={'Idempotency-Key': value}),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['status', 'header'])
async def test_request_whose_dependency_changed_the_response_runs_alone_with_one_warning(handler, caplog, change):
    def changes_response(response: Response) -> None:
        if change == 'status':
            response.status_code = 202
        else:
            response.headers['x-dependency'] = '1'

    app, _ = build(handler.endpoint(), route={'dependencies': [Depends(changes_response)]})
    async with client_for(app) as client:
        a, b = await apart(handler, lambda: client.get('/r'), lambda: client.get('/r'))
    if change == 'status':
        assert (a.status_code, b.status_code) == (202, 202)
    else:
        assert a.headers['x-dependency'] == b.headers['x-dependency'] == '1'
    warnings = records_of(caplog, logging.WARNING)
    assert len(warnings) == 1
    assert 'a dependency set the status code or a header of the response' in warnings[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'header',
    [
        ('Range', 'bytes=0-1'),
        ('If-Match', '"x"'),
        ('If-None-Match', '"x"'),
        ('If-Modified-Since', 'Wed, 21 Oct 2015 07:28:00 GMT'),
        ('If-Unmodified-Since', 'Wed, 21 Oct 2015 07:28:00 GMT'),
        ('If-Range', '"x"'),
    ],
    ids=lambda header: header[0],
)
async def test_partial_or_conditional_request_runs_alone(handler, header):
    app, _ = build(handler.endpoint())
    async with client_for(app) as client:
        await apart(handler, lambda: client.get('/r', headers=[header]), lambda: client.get('/r', headers=[header]))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'headers',
    [
        [('Transfer-Encoding', 'chunked')],
        [('Content-Length', 'abc')],
        [('Content-Length', b'\xb2')],  # '²' in latin-1: a digit to str.isdigit(), but not to int()
        [('Content-Length', '0'), ('Content-Length', '0')],
        [('Content-Length', '65537')],
        [('Content-Length', '9' * 5000)],  # more digits than int() takes
    ],
    ids=['transfer-encoding', 'not-a-number', 'not-ascii', 'repeated', 'too-large', 'too-many-digits'],
)
async def test_request_whose_body_size_is_unknown_or_too_large_runs_alone(handler, headers):
    app, _ = build(handler.endpoint())
    async with client_for(app) as client:
        await apart(handler, lambda: client.get('/r', headers=headers), lambda: client.get('/r', headers=headers))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'lines',
    [
        [(b'Idempotency-Key', b'k-1')],
        [(b'IDEMPOTENCY-KEY', b'')],
        [(b'Range', b'bytes=0-1')],
        [(b'If-None-Match', b'"x"')],
        [(b'Transfer-Encoding', b'chunked')],
        [(b'Content-Length', b'0'), (b'content-length', b'0')],
    ],
    ids=['idempotency-key', 'empty-idempotency-key', 'range', 'if-none-match', 'transfer-encoding', 'content-length'],
)
async def test_header_line_that_leaves_a_request_out_does_whatever_the_case_of_its_name(handler, lines):
    app, _ = build(handler.endpoint())
    async with client_for(adding_header_lines(app, lambda name: lines)) as client:
        await apart(handler, lambda: client.get('/r'), lambda: client.get('/r'))


@pytest.mark.asyncio
@pytest.mark.parametrize('line', [('x-text', 'value'), (bytearray(b'x-buffer'), b'1')], ids=['str', 'bytearray'])
async def test_request_whose_header_lines_are_not_pairs_of_bytes_runs_alone(handler, line):
    app, _ = build(handler.endpoint())
    async with client_for(adding_header_lines(app, lambda name: [line])) as client:
        await apart(handler, lambda: client.get('/r'), lambda: client.get('/r'))


@pytest.mark.parametrize(
    'raw',
    [None, iter([(b'x-a', b'1')]), [(b'x-a', b'1', b'2')], [b'ab'], [(b'x-a', '1')]],
    ids=['missing', 'iterator', 'three-items', 'not-a-sequence', 'str-value'],
)
def test_header_lines_that_are_not_a_list_of_pairs_of_bytes_are_not_read(raw):
    # Starlette itself fails on most of these before the endpoint is called.
    assert coalescing._header_lines(raw) is None


def test_header_lines_are_copied_in_their_order_with_the_case_of_their_names():
    assert coalescing._header_lines([[b'X-A', b'1'], (b'x-a', b'2')]) == ((b'X-A', b'1'), (b'x-a', b'2'))


@pytest.mark.asyncio
async def test_request_with_a_body_larger_than_its_limit_and_no_content_length_runs_alone(handler):
    app, _ = build(handler.endpoint())

    async def send_large(client):
        request = client.build_request('GET', '/r', content=b'x' * (coalescing._MAX_REQUEST_BODY + 1))
        del request.headers['content-length']
        return await client.send(request)

    async with client_for(app) as client:
        await apart(handler, lambda: send_large(client), lambda: send_large(client))


@pytest.mark.asyncio
async def test_request_with_a_body_up_to_its_limit_is_coalesced(handler):
    app, wrapper = build(handler.endpoint())
    body = b'x' * coalescing._MAX_REQUEST_BODY
    async with client_for(app) as client:
        await together(
            handler,
            Watch(wrapper),
            lambda: client.request('GET', '/r', content=body),
            lambda: client.request('GET', '/r', content=body),
        )
    assert handler.calls == ['a']


@pytest.mark.asyncio
async def test_endpoint_called_outside_its_route_runs_alone(handler):
    inner = coalesce()(handler.endpoint())
    app = FastAPI()

    @app.get('/outer')
    async def outer(request: Request):
        return await inner(request=request)

    async with client_for(app) as client:
        a, b = await apart(handler, lambda: client.get('/outer'), lambda: client.get('/outer'))
    assert (a.json(), b.json()) == ({'ran': 'a'}, {'ran': 'b'})


@pytest.mark.asyncio
async def test_request_whose_body_a_dependency_read_as_a_stream_runs_alone(handler):
    async def reads_stream(request: Request) -> None:
        async for _ in request.stream():
            pass

    app, _ = build(handler.endpoint(), route={'dependencies': [Depends(reads_stream)]})
    async with client_for(app) as client:
        await apart(
            handler,
            lambda: client.request('GET', '/r', content=b'one'),
            lambda: client.request('GET', '/r', content=b'two'),
        )


@pytest.mark.asyncio
async def test_client_disconnect_while_the_body_is_read_is_passed_on(handler):
    app, _ = build(handler.endpoint())
    leaving: list[BaseException] = []

    async def disconnected(scope, receive, send):
        async def disconnect():
            return {'type': 'http.disconnect'}

        try:
            await app(scope, disconnect, send)
        except BaseException as exc:
            leaving.append(exc)
            raise

    async with client_for(disconnected) as client:
        with pytest.raises(ClientDisconnect):
            await client.request('GET', '/r', content=b'body')
    assert [type(exc) for exc in leaving] == [ClientDisconnect]
    assert handler.calls == []


@pytest.mark.asyncio
async def test_endpoint_without_a_request_parameter_fails_when_called():
    app = FastAPI()

    @app.get('/r')
    @coalesce()
    async def endpoint():
        return {}

    async with client_for(app) as client:
        with pytest.raises(ValueError, match='Missing Request in endpoint parameters'):
            await client.get('/r')


# ------------------------------------------------------------------------------------------------ key_scope and key_func


def errors_logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name.startswith('idemptx') and r.levelno >= logging.ERROR]


def query_of(request: Request) -> str | None:
    return request.query_params.get('q')


async def async_query_of(request: Request) -> str | None:
    return request.query_params.get('q')


def deferred_query_of(request: Request) -> Any:
    return async_query_of(request)  # a plain function that returns a coroutine


async def async_tenant_of(request: Request) -> str:
    return tenant_of(request)


def deferred_tenant_of(request: Request) -> Any:
    return async_tenant_of(request)


def takes_two(request: Request, extra: str) -> str:
    return extra


class NotAFunction:
    def __init__(self, request: Request) -> None:
        self.request = request


@pytest.mark.parametrize('option', ['key_scope', 'key_func'])
def test_option_must_be_a_function_that_takes_the_request_alone(option):
    coalesce(**{option: functools.partial(takes_two, extra='bound')})  # a plain value bound by keyword
    refused = [
        takes_two,
        functools.partial(takes_two, extra=Depends(query_of)),
        functools.partial(takes_two, extra=Header()),
        NotAFunction,
        Depends(query_of),
        'not callable',
    ]
    messages = []
    for value in refused:
        with pytest.raises(TypeError) as raised:
            coalesce(**{option: value})
        messages.append(str(raised.value))
    assert all(message.startswith(option) or f' {option} ' in message for message in messages)
    if option == 'key_func':
        assert not any('key_scope' in message for message in messages)
        assert messages[-1] == (
            'key_func must be a function that receives the Request and returns what stands for the query in its key, '
            'got an object of type str.'
        )


@pytest.mark.asyncio
@pytest.mark.parametrize('form', [query_of, async_query_of, deferred_query_of], ids=['def', 'async', 'awaitable'])
async def test_key_func_replaces_the_query_in_the_key(handler, form):
    app, wrapper = build(handler.endpoint(), key_func=form)
    async with client_for(app) as client:
        a, b = await together(
            handler, Watch(wrapper), lambda: client.get('/r?q=1&trace=1'), lambda: client.get('/r?trace=2&q=1')
        )
    assert handler.calls == ['a']


@pytest.mark.asyncio
@pytest.mark.parametrize('form', [tenant_of, async_tenant_of, deferred_tenant_of], ids=['def', 'async', 'awaitable'])
async def test_key_scope_of_each_form_scopes_the_key(handler, form):
    app, wrapper = build(handler.endpoint(), key_scope=form, ignore_headers=('x-tenant', 'x-trace'))
    async with client_for(app) as client:
        await together(
            handler,
            Watch(wrapper),
            lambda: client.get('/r', headers={'x-tenant': 'red', 'x-trace': '1'}),
            lambda: client.get('/r', headers={'x-tenant': 'red', 'x-trace': '2'}),
        )
        assert handler.calls == ['a']
        handler.calls.clear()
        await apart(
            handler,
            lambda: client.get('/r', headers={'x-tenant': 'red'}),
            lambda: client.get('/r', headers={'x-tenant': 'blue'}),
        )


class ClaimsToBeStr:
    """An object whose __class__ claims str: isinstance() believes it, the actual type does not."""

    @property  # type: ignore[misc]
    def __class__(self):
        return str


INVALID_SCOPES = [
    ('', 'empty', 'str'),
    ('   ', 'empty', 'str'),
    (None, 'wrong type', 'NoneType'),
    (1, 'wrong type', 'int'),
    (ClaimsToBeStr(), 'wrong type', 'ClaimsToBeStr'),
    ('\ud800', 'invalid unicode', 'str'),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(('value', 'category', 'type_name'), INVALID_SCOPES, ids=lambda v: repr(v)[:12])
async def test_invalid_scope_fails_the_request_before_the_endpoint_runs(handler, caplog, value, category, type_name):
    def scope(request: Request) -> Any:
        return value

    app, _ = build(handler.endpoint(), key_scope=scope)
    async with client_for(app) as client:
        with pytest.raises(RuntimeError) as failed:
            await client.get('/r')
    assert str(failed.value) == decorator_module._KEY_SCOPE_FAILED
    assert errors_logged(caplog) == [
        f'key_scope {key_scope_name(scope)} failed for GET /r: {category} ({type_name}). The request was answered '
        'with an error before it ran the endpoint.'
    ]
    assert handler.calls == []


INVALID_KEYS = [
    ('x' * (coalescing._MAX_KEY_FUNC_BYTES + 1), 'too long', 'str'),
    ('é' * (coalescing._MAX_KEY_FUNC_BYTES // 2 + 1), 'too long', 'str'),  # few characters, too many bytes in UTF-8
    ('  ', 'empty', 'str'),
    (1, 'wrong type', 'int'),
    (b'q', 'wrong type', 'bytes'),
    ('\ud800', 'invalid unicode', 'str'),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(('value', 'category', 'type_name'), INVALID_KEYS, ids=lambda v: repr(v)[:12])
async def test_invalid_key_func_result_fails_the_request_before_the_endpoint_runs(
    handler, caplog, value, category, type_name
):
    def key(request: Request) -> Any:
        return value

    app, _ = build(handler.endpoint(), key_func=key)
    async with client_for(app) as client:
        with pytest.raises(RuntimeError) as failed:
            await client.get('/r')
    assert str(failed.value) == coalescing._KEY_FUNC_FAILED
    assert errors_logged(caplog) == [
        f'key_func {key_scope_name(key)} failed for GET /r: {category} ({type_name}). The request was answered '
        'with an error before it ran the endpoint.'
    ]
    assert handler.calls == []


@pytest.mark.asyncio
async def test_key_func_result_of_the_largest_size_is_a_key(handler):
    app, wrapper = build(handler.endpoint(), key_func=lambda request: 'é' * (coalescing._MAX_KEY_FUNC_BYTES // 2))
    async with client_for(app) as client:
        await together(handler, Watch(wrapper), lambda: client.get('/r?x=1'), lambda: client.get('/r?x=2'))
    assert handler.calls == ['a']


@pytest.mark.asyncio
async def test_key_func_result_that_cannot_be_checked_fails_the_request(handler, caplog, monkeypatch):
    def unreadable(value: object) -> str | None:
        raise ValueError('alice@example.com')

    monkeypatch.setattr(coalescing, '_key_func_problem', unreadable)
    app, _ = build(handler.endpoint(), key_func=query_of)
    async with client_for(app) as client:
        with pytest.raises(RuntimeError):
            await client.get('/r?q=1')
    assert errors_logged(caplog) == [
        f'key_func {key_scope_name(query_of)} failed for GET /r: invalid result (str). The request was answered with '
        'an error before it ran the endpoint.'
    ]


class FailingWait(asyncio.Future):
    """A Future whose add_done_callback, which asyncio.wait calls, raises: what the application overrides may fail."""

    def add_done_callback(self, fn, *, context=None) -> None:
        raise LookupError('alice@example.com')


@pytest.mark.asyncio
async def test_key_func_returning_a_future_that_cannot_be_waited_for_fails_the_request(handler, caplog):
    future = FailingWait(loop=asyncio.get_running_loop())
    app, _ = build(handler.endpoint(), key_func=lambda request: future)
    async with client_for(app) as client:
        with pytest.raises(RuntimeError):
            await client.get('/r')
    (error,) = errors_logged(caplog)
    assert ': raised (LookupError).' in error
    assert 'alice' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('option', ['key_scope', 'key_func'])
async def test_http_exception_of_key_function_is_the_response_and_any_other_fails_without_its_message(
    handler, caplog, option
):
    def refuses(request: Request) -> str:
        if request.query_params.get('as') == 'http':
            raise HTTPException(status_code=403, detail='not yours')
        raise LookupError('no session for alice@example.com')

    app, _ = build(handler.endpoint(), **{option: refuses})
    async with client_for(app) as client:
        forbidden = await client.get('/r?as=http')
        assert errors_logged(caplog) == []
        with pytest.raises(RuntimeError):
            await client.get('/r?as=other')
    assert (forbidden.status_code, forbidden.json()) == (403, {'detail': 'not yours'})
    (error,) = errors_logged(caplog)
    assert error.startswith(f'{option} ') and ': raised (LookupError).' in error
    assert 'alice' not in caplog.text
    assert handler.calls == []


@pytest.mark.asyncio
async def test_request_cancelled_while_key_func_runs_without_yielding_never_runs_the_endpoint(handler):
    async def cancels_its_request(request: Request) -> str:
        asyncio.current_task().cancel()  # as the server may, while key_func runs without yielding
        return 'q'

    app, _ = build(handler.endpoint(), key_func=cancels_its_request)
    async with client_for(app) as client:
        with pytest.raises(asyncio.CancelledError):
            await named('a', lambda: client.get('/r'))
    assert handler.calls == []


@pytest.mark.asyncio
async def test_key_func_returning_none_runs_the_request_alone_without_calling_key_scope(handler):
    scopes: list[str] = []

    def scope(request: Request) -> str:
        scopes.append(REQUEST_NAME.get())
        return 'tenant'

    app, _ = build(handler.endpoint(), key_func=lambda request: None, key_scope=scope)
    async with client_for(app) as client:
        await apart(handler, lambda: client.get('/r'), lambda: client.get('/r'))
    assert scopes == []


@pytest.mark.asyncio
async def test_key_func_and_key_scope_are_called_once_for_each_request_that_gets_to_them(handler):
    keys: list[str] = []
    scopes: list[str] = []

    def key(request: Request) -> str:
        keys.append(REQUEST_NAME.get())
        return 'q'

    def scope(request: Request) -> str:
        scopes.append(REQUEST_NAME.get())
        return 'tenant'

    app, wrapper = build(handler.endpoint(), key_func=key, key_scope=scope, methods=('GET', 'POST'))
    watch = Watch(wrapper)
    gate = handler.hold('a')
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b, c = named('b', lambda: client.get('/r')), named('c', lambda: client.get('/r'))
        await watch.joined_by('b', 'c')
        for name, send in [
            ('range', lambda: client.get('/r', headers={'range': 'bytes=0-1'})),
            ('post', lambda: client.post('/r')),
            ('keyed', lambda: client.get('/r', headers={'idempotency-key': 'k'})),
        ]:
            await asyncio.wait_for(named(name, send), STEP_TIMEOUT)
        gate.open()
        await ended(a, b, c)
        for task in (a, b, c):
            task.result()
    assert sorted(keys) == sorted(scopes) == ['a', 'b', 'c']
    assert handler.calls == ['a', 'range', 'post', 'keyed']


def blocking(then: Any) -> Any:
    """
    A plain-function key_func or key_scope that holds its call in its worker thread until `release` is set, then returns
    `then()` or raises what it raises.
    """
    started, release, returned = threading.Event(), threading.Event(), threading.Event()

    def held(request: Request) -> Any:
        started.set()
        assert release.wait(STEP_TIMEOUT)
        try:
            return then()
        finally:
            returned.set()

    held.started, held.release, held.returned = started, release, returned  # type: ignore[attr-defined]
    return held


async def later_scope() -> str:
    raise AssertionError('a coroutine returned after its request was cancelled must never run')


def raise_lookup() -> str:
    raise LookupError('no session for alice@example.com')


@pytest.mark.asyncio
@pytest.mark.parametrize('result', ['scope', 'none', 'raises', 'coroutine', 'future'])
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
@pytest.mark.parametrize('option', ['key_scope', 'key_func'])
async def test_request_cancelled_while_its_plain_key_function_runs_never_runs_the_endpoint(
    caplog, option, source, result
):
    loop = asyncio.get_running_loop()
    handler = Handler('async')
    future: asyncio.Future[str] = loop.create_future()
    coroutines: list[Any] = []

    def coroutine() -> Any:
        coroutines.append(later_scope())
        return coroutines[-1]

    then = {
        'scope': lambda: 'tenant',
        'none': lambda: None,
        'raises': raise_lookup,
        'coroutine': coroutine,
        'future': lambda: future,
    }[result]
    key = blocking(then)
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, _ = build(handler.endpoint(), **{option: key})
    limiter = decorator_module._key_scope_limiter()
    async with client_for(cancel.install(app)) as client:
        task = named('a', lambda: client.get('/r'))
        assert await asyncio.to_thread(key.started.wait, STEP_TIMEOUT)
        cancel.cancel('a', task)
        await cancel.issued('a')
        if source == 'task-cancel':
            await ended(task)  # the request stops waiting at once; the thread keeps its token until it returns
        assert limiter.borrowed_tokens == 1
        key.release.set()
        await ended(task)
        await cancel.ended_cancelled(task)
        assert await asyncio.to_thread(key.returned.wait, STEP_TIMEOUT)
        await wait_until(lambda: limiter.borrowed_tokens == 0)

    assert handler.calls == []
    assert errors_logged(caplog) == []
    if result == 'coroutine':
        await wait_until(lambda: inspect.getcoroutinestate(coroutines[0]) == inspect.CORO_CLOSED)
    if result == 'future':
        assert not future.done()  # left running: other code may own it
        future.set_exception(LookupError('alice@example.com'))
        await asyncio.wait({future})  # waits without retrieving its exception
        del future
        gc.collect()  # an exception never retrieved would reach the loop's exception handler now


# ------------------------------------------------------------------------------------------------ what is shared


async def outcome(handler: Handler, respond: Any, *, method: str = 'GET', route: Any = None, **options: Any) -> Any:
    """Runs request a with `respond`, while request b waits for it; returns both responses."""
    handler.respond = respond
    app, wrapper = build(handler.endpoint(), methods=('GET', 'HEAD'), route=route, **options)
    async with client_for(app) as client:
        return await together(
            handler, Watch(wrapper), lambda: client.request(method, '/r'), lambda: client.request(method, '/r')
        )


def shared(handler: Handler) -> bool:
    assert handler.calls in (['a'], ['a', 'b'])
    return handler.calls == ['a']


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [200, 201, 204, 503])
async def test_success_and_server_error_responses_are_shared(handler, status):
    a, b = await outcome(handler, lambda request, name: Response(b'' if status == 204 else name.encode(), status))
    assert shared(handler)
    assert (b.status_code, b.content, b.headers.raw) == (a.status_code, a.content, a.headers.raw)


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [301, 302, 400, 404, 409])
async def test_redirects_and_client_errors_are_not_shared_and_each_request_waiting_runs_at_once(handler, status):
    def respond(request, name):
        return RedirectResponse('/elsewhere', status) if status < 400 else Response(name.encode(), status)

    handler.respond = respond
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    gate_a, gate_b, gate_c = handler.hold('a'), handler.hold('b'), handler.hold('c')
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r', follow_redirects=False))
        await wait_for(gate_a.entered)
        b = named('b', lambda: client.get('/r', follow_redirects=False))
        c = named('c', lambda: client.get('/r', follow_redirects=False))
        await watch.joined_by('b', 'c')
        gate_a.open()
        await wait_for(gate_b.entered)
        await wait_for(gate_c.entered)  # both run at once, neither waits for the other
        gate_b.open()
        gate_c.open()
        await ended(a, b, c)
        replies = [task.result() for task in (a, b, c)]
    assert [reply.status_code for reply in replies] == [status] * 3
    assert sorted(handler.calls) == ['a', 'b', 'c']


@pytest.mark.asyncio
async def test_partial_content_is_never_shared(handler, caplog):
    a, b = await outcome(handler, lambda request, name: Response(b'x', 206), share_status_codes={200, 206})
    assert not shared(handler)
    assert any('never shared: 1xx and 206.' in m for m in records_of(caplog, logging.WARNING))


@pytest.mark.asyncio
async def test_status_codes_left_out_of_share_status_codes_are_not_shared(handler):
    await outcome(handler, lambda request, name: Response(b'x', 201), share_status_codes=range(200, 201))
    assert not shared(handler)


@pytest.mark.asyncio
async def test_response_setting_a_cookie_is_not_shared_with_one_warning(handler, caplog):
    async def respond_with_cookie(request: Request, response: Response) -> Any:
        response.set_cookie('session', REQUEST_NAME.get())
        return await handler.run_async(request)

    def respond_with_cookie_sync(request: Request, response: Response) -> Any:
        response.set_cookie('session', REQUEST_NAME.get())
        return handler.run_sync(request)

    endpoint = respond_with_cookie if handler.kind == 'async' else respond_with_cookie_sync
    app, wrapper = build(endpoint)
    async with client_for(app) as client:
        for _ in range(2):
            handler.calls.clear()
            a, b = await together(handler, Watch(wrapper), lambda: client.get('/r'), lambda: client.get('/r'))
            assert handler.calls == ['a', 'b']
            assert (a.cookies['session'], b.cookies['session']) == ('a', 'b')
    (warning,) = records_of(caplog, logging.WARNING)
    assert 'sets a cookie' in warning and 'logged once per endpoint' in warning


@pytest.mark.asyncio
async def test_cookie_set_by_a_dependency_keeps_the_request_out(handler):
    def sets_cookie(response: Response) -> None:
        response.set_cookie('session', REQUEST_NAME.get())

    app, _ = build(handler.endpoint(), route={'dependencies': [Depends(sets_cookie)]})
    async with client_for(app) as client:
        a, b = await apart(handler, lambda: client.get('/r'), lambda: client.get('/r'))
    assert (a.cookies['session'], b.cookies['session']) == ('a', 'b')


# The names of the lines of a header in a response, from the name of the header (see KEEPING_HEADERS): an application
# or a middleware may write them in any case in its raw headers.
NAME_FORMS = {
    'lowercase': lambda name: [name.lower()],
    'capitalized': lambda name: [name],
    'uppercase': lambda name: [name.upper()],
    'two-lines': lambda name: [name, name.upper()],
}


@pytest.mark.asyncio
@pytest.mark.parametrize('form', NAME_FORMS)
@pytest.mark.parametrize('header', KEEPING_HEADERS)
async def test_response_header_that_keeps_the_response_from_others_counts_whatever_the_case_of_its_name(
    handler, header, form
):
    kept = KEEPING_HEADERS[header]
    names = NAME_FORMS[form](kept.name)
    handler.respond = responding_with(header, names)
    app, wrapper = build(handler.endpoint(), **kept.options)
    first, second = kept.requests
    async with client_for(app) as client:
        a, b = await together(
            handler, Watch(wrapper), lambda: client.get('/r', headers=first), lambda: client.get('/r', headers=second)
        )
    assert handler.calls == ['a', 'b']
    for response, name in ((a, 'a'), (b, 'b')):
        assert response.content == name.encode()
        assert response.headers.get_list(kept.name) == [value for _, value in keeping_lines(header, names, name)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'headers',
    [
        [('vary', '*')],
        [('vary', ', '.join(f'x-h{i}' for i in range(coalescing._MAX_VARY_NAMES + 1)))],
        [(f'x-h{i}', '1') for i in range(coalescing._MAX_SHARED_HEADERS)],  # with content-length, one too many
    ],
    ids=['vary-star', 'vary-too-many', 'too-many-headers'],
)
async def test_response_with_unsupported_vary_or_too_many_headers_is_not_shared(handler, caplog, headers):
    caplog.set_level(logging.DEBUG, logger='idemptx.coalescing')

    def respond(request, name):
        response = Response(name.encode())
        response.raw_headers.extend((k.encode(), v.encode()) for k, v in headers)
        return response

    await outcome(handler, respond)
    assert not shared(handler)
    assert records_of(caplog, logging.WARNING) == []
    assert any('the response was not shared (' in m for m in records_of(caplog, logging.DEBUG))


@pytest.mark.asyncio
async def test_response_with_the_most_headers_and_vary_names_is_shared(handler):
    def respond(request, name):
        response = Response(name.encode())  # one content-length line
        response.raw_headers.append((b'vary', ', '.join(f'x-h{i}' for i in range(coalescing._MAX_VARY_NAMES)).encode()))
        response.raw_headers.extend((f'x-h{i}'.encode(), b'1') for i in range(coalescing._MAX_SHARED_HEADERS - 2))
        return response

    await outcome(handler, respond)
    assert shared(handler)


class CustomCall(Response):
    async def __call__(self, scope, receive, send):
        await super().__call__(scope, receive, send)


class Upper(Response):
    def render(self, content: Any) -> bytes:
        return str(content).upper().encode()


def file_response(request, name):
    fd, path = tempfile.mkstemp()
    os.write(fd, name.encode())
    os.close(fd)
    return FileResponse(path, background=None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('respond', 'reason'),
    [
        (lambda request, name: StreamingResponse(iter([name.encode()])), 'a streaming or file response'),
        (file_response, 'a streaming or file response'),
        (lambda request, name: CustomCall(name.encode()), 'overrides __call__'),
        (lambda request, name: Response(name.encode(), background=BackgroundTask(lambda: None)), 'background task'),
    ],
    ids=['streaming', 'file', 'custom-call', 'background'],
)
async def test_response_that_cannot_be_copied_is_not_shared_with_one_warning(handler, caplog, respond, reason):
    a, b = await outcome(handler, respond)
    assert not shared(handler)
    assert (a.content, b.content) == (b'a', b'b')
    (warning,) = records_of(caplog, logging.WARNING)
    assert reason in warning


@pytest.mark.asyncio
async def test_response_class_overriding_only_render_is_shared(handler):
    a, b = await outcome(handler, lambda request, name: Upper(f'ran {name}'))
    assert shared(handler)
    assert a.content == b.content == b'RAN A'


@pytest.mark.asyncio
async def test_background_tasks_run_once_for_the_endpoint_and_once_for_each_dependency(handler):
    ran: list[str] = []

    def dependency(background_tasks: BackgroundTasks) -> None:
        background_tasks.add_task(ran.append, f'dependency:{REQUEST_NAME.get()}')

    async def endpoint(request: Request, background_tasks: BackgroundTasks) -> Any:
        background_tasks.add_task(ran.append, f'endpoint:{REQUEST_NAME.get()}')
        return await handler.run_async(request)

    def sync_endpoint(request: Request, background_tasks: BackgroundTasks) -> Any:
        background_tasks.add_task(ran.append, f'endpoint:{REQUEST_NAME.get()}')
        return handler.run_sync(request)

    app, wrapper = build(
        endpoint if handler.kind == 'async' else sync_endpoint, route={'dependencies': [Depends(dependency)]}
    )
    async with client_for(app) as client:
        await together(handler, Watch(wrapper), lambda: client.get('/r'), lambda: client.get('/r'))
    assert handler.calls == ['a']
    assert sorted(ran) == ['dependency:a', 'dependency:b', 'endpoint:a']


@pytest.mark.asyncio
async def test_head_response_keeps_its_content_length(handler):
    a, b = await outcome(handler, lambda request, name: Response(b'12345'), method='HEAD')
    assert shared(handler)
    assert a.headers['content-length'] == b.headers['content-length'] == '5'


@pytest.mark.asyncio
async def test_shared_response_is_the_one_its_response_model_filtered(handler):
    class Public(BaseModel):
        ran: str

    a, b = await outcome(handler, lambda request, name: {'ran': name, 'secret': 's'}, route={'response_model': Public})
    assert shared(handler)
    assert a.json() == b.json() == {'ran': 'a'}


@pytest.mark.asyncio
@pytest.mark.parametrize('length', ['7', '3, 3', 'x'], ids=['wrong', 'repeated', 'not-a-number'])
async def test_get_response_whose_content_length_is_not_that_of_its_body_is_not_shared(handler, length):
    def respond(request, name):
        response = Response(b'abc')
        response.raw_headers = [(b'content-length', value.encode()) for value in length.split(', ')]
        return response

    await outcome(handler, respond)
    assert not shared(handler)


@pytest.mark.asyncio
async def test_head_response_whose_content_length_differs_from_its_empty_body_is_shared(handler):
    def respond(request, name):
        response = Response(b'')
        response.raw_headers = [(b'content-length', b'7')]
        return response

    a, b = await outcome(handler, respond, method='HEAD')
    assert shared(handler)
    assert b.headers['content-length'] == '7'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('status', 'listed'),
    [(307, False), (302, True), (307, True)],
    ids=['307-left-out-of-share-status-codes', '302-in-share-status-codes', '307-in-share-status-codes'],
)
async def test_public_route_never_shares_a_redirect(handler, caplog, status, listed):
    caplog.set_level(logging.DEBUG, logger='idemptx.coalescing')
    options = {'share_status_codes': {200, status}} if listed else {}

    def respond(request, name):
        return RedirectResponse(f'/for/{name}', status)

    a, b = await outcome(handler, respond, public=True, **options)
    assert not shared(handler)
    assert (a.status_code, b.status_code) == (status, status)
    assert (a.headers['location'], b.headers['location']) == ('/for/a', '/for/b')
    assert any('(status)' in m for m in records_of(caplog, logging.DEBUG))
    warning = (
        'share_status_codes of @coalesce lists status codes that are never shared: 1xx and 206, and 3xx with '
        'public=True.'
    )
    assert records_of(caplog, logging.WARNING) == ([warning] if listed else [])


def test_share_status_codes_holding_codes_never_shared_warns_when_applied(caplog):
    coalesce(share_status_codes={200, 302}, public=True)
    coalesce(share_status_codes={200, 302})
    coalesce(share_status_codes={100, 200})
    assert records_of(caplog, logging.WARNING) == [
        'share_status_codes of @coalesce lists status codes that are never shared: 1xx and 206, and 3xx with '
        'public=True.',
        'share_status_codes of @coalesce lists status codes that are never shared: 1xx and 206.',
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize('cache_control', ['private', 'max-age=60, Private="set-cookie"'])
async def test_public_route_never_shares_a_private_response(handler, caplog, cache_control):
    await outcome(handler, lambda request, name: Response(b'x', headers={'cache-control': cache_control}), public=True)
    assert not shared(handler)
    (warning,) = records_of(caplog, logging.WARNING)
    assert 'Cache-Control: private' in warning


@pytest.mark.asyncio
async def test_private_response_is_shared_on_a_route_that_is_not_public(handler):
    await outcome(handler, lambda request, name: Response(b'x', headers={'cache-control': 'private'}))
    assert shared(handler)


def size_of(response: Response) -> int:
    return len(response.body) + sum(len(name) + len(value) for name, value in response.raw_headers)


@pytest.mark.asyncio
@pytest.mark.parametrize(('slack', 'is_shared'), [(0, True), (-1, False)], ids=['at-the-limit', 'one-byte-over'])
async def test_response_up_to_max_response_bytes_is_shared(handler, slack, is_shared):
    sample = PlainTextResponse('x' * 1000)
    await outcome(
        handler, lambda request, name: PlainTextResponse('x' * 1000), max_response_bytes=size_of(sample) + slack
    )
    assert shared(handler) is is_shared


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['bytearray', 'memoryview'])
async def test_response_whose_body_is_a_buffer_is_shared_as_a_copy(handler, kind):
    buffers: list[bytearray] = []

    def respond(request, name):
        response = Response(b'abcd')
        buffers.append(bytearray(b'abcd'))
        response.body = buffers[-1] if kind == 'bytearray' else memoryview(buffers[-1]).cast('B', (2, 2))
        return response

    async def change_the_buffer(flight):
        buffers[0][:] = b'zzzz'  # once the response was copied, before it is handed out

    handler.respond = respond
    app, wrapper = build(handler.endpoint(), max_response_bytes=len(b'content-length') + 1 + 4)
    hooks_of(wrapper).before_terminal = change_the_buffer
    async with client_for(app) as client:
        a, b = await together(handler, Watch(wrapper), lambda: client.get('/r'), lambda: client.get('/r'))
    assert shared(handler)
    assert (a.content, b.content) == (b'zzzz', b'abcd')


@pytest.mark.asyncio
async def test_response_whose_body_is_another_buffer_is_not_shared(handler, caplog):
    def respond(request, name):
        response = Response(name.encode())
        response.body = array.array('B', name.encode())
        return response

    a, b = await outcome(handler, respond)
    assert not shared(handler)
    (warning,) = records_of(caplog, logging.WARNING)
    assert 'body is not bytes' in warning


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('first', 'second', 'is_shared'),
    [
        ([('x-group', 'ab'), ('x-group', 'c')], [('x-group', 'a'), ('x-group', 'bc')], False),
        ([], [('x-group', '')], False),
        ([('x-group', 'a, b')], [('x-group', 'a'), ('x-group', 'b')], False),
        ([('x-group', 'a'), ('x-group', 'b')], [('x-group', 'a'), ('x-group', 'b')], True),
        ([], [], True),
    ],
    ids=['split-differently', 'absent-or-empty', 'joined-or-repeated', 'same-values', 'both-absent'],
)
async def test_response_varying_on_an_ignored_header_goes_only_to_requests_with_the_same_values(
    handler, first, second, is_shared
):
    handler.respond = lambda request, name: Response(name.encode(), headers={'vary': 'Accept, , X-Group'})
    app, wrapper = build(handler.endpoint(), ignore_headers=('x-group',))
    async with client_for(app) as client:
        await together(
            handler, Watch(wrapper), lambda: client.get('/r', headers=first), lambda: client.get('/r', headers=second)
        )
    assert shared(handler) is is_shared


@pytest.mark.asyncio
@pytest.mark.parametrize('same_value', [True, False], ids=['same-value', 'other-value'])
async def test_vary_check_reads_header_lines_whatever_the_case_of_their_names(handler, same_value):
    handler.respond = lambda request, name: Response(name.encode(), headers={'vary': 'X-Group'})
    lines = {'a': [(b'X-GROUP', b'one')], 'b': [(b'x-Group', b'one' if same_value else b'two')]}
    app, wrapper = build(handler.endpoint(), ignore_headers=('x-group',))
    async with client_for(adding_header_lines(app, lines.__getitem__)) as client:
        await together(handler, Watch(wrapper), lambda: client.get('/r'), lambda: client.get('/r'))
    assert shared(handler) is same_value


@pytest.mark.asyncio
async def test_headers_that_the_endpoint_changes_are_not_those_the_vary_check_reads(handler):
    def respond(request, name):
        request.scope['headers'].append((b'x-group', b'changed'))
        return Response(name.encode(), headers={'vary': 'X-Group'})

    handler.respond = respond
    app, wrapper = build(handler.endpoint(), ignore_headers=('x-group',))
    async with client_for(app) as client:
        await together(
            handler,
            Watch(wrapper),
            lambda: client.get('/r', headers={'x-group': 'red'}),
            lambda: client.get('/r', headers={'x-group': 'red'}),
        )
    assert shared(handler)


# ------------------------------------------------------------------------------------------------ exceptions


class Refused(Exception):
    pass


@pytest.mark.asyncio
@pytest.mark.parametrize('error', ['http-exception', 'custom-exception'])
async def test_exception_is_never_shared_each_request_waiting_runs_and_gets_its_own(handler, error):
    handled: dict[str, BaseException] = {}

    def respond(request, name):
        raise HTTPException(status_code=418, detail=name) if error == 'http-exception' else Refused(name)

    handler.respond = respond
    app, wrapper = build(handler.endpoint())

    @app.exception_handler(Refused)
    async def refused(request: Request, exc: Refused) -> JSONResponse:
        handled[str(exc)] = exc
        return JSONResponse({'refused': str(exc)}, status_code=422)

    watch = Watch(wrapper)
    async with client_for(app) as client:
        a, b = await together(handler, watch, lambda: client.get('/r'), lambda: client.get('/r'))
        later = await client.get('/r')  # the flight is gone: the next request runs the endpoint again
    assert handler.calls == ['a', 'b', '']
    if error == 'http-exception':
        assert [r.json() for r in (a, b)] == [{'detail': 'a'}, {'detail': 'b'}]
        assert later.status_code == 418
    else:
        assert [r.json() for r in (a, b)] == [{'refused': 'a'}, {'refused': 'b'}]
        assert handled['b'] is not handled['a']
        assert handled['b'].__cause__ is None and handled['b'].__context__ is None


@pytest.mark.asyncio
async def test_response_that_fails_to_render_is_not_shared(handler):
    class Counted(BaseModel):
        ran: int

    handler.respond = lambda request, name: {'ran': 'not a number' if name == 'a' else 1}
    app, wrapper = build(handler.endpoint(), route={'response_model': Counted})
    leaving: list[BaseException] = []
    async with client_for(RecordLeaving(app, leaving)) as client:
        gate = handler.hold('a')
        watch = Watch(wrapper)
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        gate.open()
        await ended(a, b)
        with pytest.raises(Exception) as failed:
            a.result()
        assert b.result().json() == {'ran': 1}
    assert leaving == [failed.value]
    assert handler.calls == ['a', 'b']


# ------------------------------------------------------------------------------------------------ cancellation


def flight_of(state: Any) -> Any:
    (flight,) = state.flights
    return flight


# A cancellation that comes the moment a request is handed what it waited for, before it wakes up to act on it, as when
# its time runs out right then. The server's Task.cancel() reaches it as it wakes up. anyio does not cancel a task whose
# wait is over: the cancellation of its scope waits for the next await that checks for it, and nothing awaits on the way
# from the wait to the endpoint. Starlette's BaseHTTPMiddleware cancels through an anyio cancel scope too, but only once
# its dispatch has run, which the test cannot place at that moment: the cancel-scope source stands for it.
CANCELLED_AS_HANDED = ['task-cancel', 'cancel-scope']


def cancel_once_settled(future: asyncio.Future[Any], cancel: Any, name: str, task: asyncio.Task[Any]) -> None:
    """
    Cancels request `name` the moment `future`, which it waits for, is done, with nothing in between: it has not woken up
    yet. The wait of the request added its callback to `future` first, so the request wakes up one turn of the event loop
    after this one runs.
    """
    future.add_done_callback(lambda _: cancel.cancel(name, task))


def cancel_once_handed(watch: Watch, cancel: Any, name: str, task: asyncio.Task[Any]) -> None:
    """Cancels request `name`, which waits in a flight, the moment it is handed its outcome (see cancel_once_settled)."""
    cancel_once_settled(watch.joined[name].waiter, cancel, name, task)


@pytest.mark.asyncio
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_request_cancelled_while_it_waits_leaves_alone(handler, source, coalescing_state):
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    gate = handler.hold('a')
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b, c = named('b', lambda: client.get('/r')), named('c', lambda: client.get('/r'))
        await watch.joined_by('b', 'c')
        cancel.cancel('b', b)
        await cancel.issued('b')
        await ended(b)
        await cancel.ended_cancelled(b)
        assert list(flight_of(coalescing_state).waiting) == [watch.joined['c']]
        gate.open()
        await ended(a, c)
        assert [a.result().json(), c.result().json()] == [{'ran': 'a'}, {'ran': 'a'}]
    assert handler.calls == ['a']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', CANCELLED_AS_HANDED)
async def test_request_cancelled_as_it_is_handed_the_response_never_runs_the_endpoint(handler, source):
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    gate = handler.hold('a')
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        cancel_once_handed(watch, cancel, 'b', b)
        gate.open()
        await ended(a, b)
        assert a.result().json() == {'ran': 'a'}
        # b ends cancelled, or sends the response it was handed before anything checks for the cancellation of its
        # scope: either way, it never runs the endpoint.
        if source == 'cancel-scope' and b.result().status_code == 200:
            assert b.result().json() == {'ran': 'a'}
        else:
            await cancel.ended_cancelled(b)
    assert handler.calls == ['a']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_async_driver_cancelled_while_its_endpoint_runs_hands_the_run_on(source, coalescing_state):
    handler = Handler('async')
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    gate = handler.hold('a')
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        others = [named(name, lambda: client.get('/r')) for name in 'bcde']
        await watch.joined_by(*'bcde')
        cancel.cancel('a', a)
        await ended(a)
        await cancel.ended_cancelled(a)
        await ended(*others)
        replies = [task.result().json() for task in others]
    assert handler.calls == ['a', 'b']
    assert replies == [{'ran': 'b'}] * 4
    flight = flight_of(coalescing_state)
    assert (flight.starts, flight.handoffs, flight.shared) == (2, 1, 3)


@pytest.mark.asyncio
async def test_request_that_handed_the_drive_role_on_can_no_longer_close_the_flight(coalescing_state):
    # Only the driver of a flight closes it: once a has handed the drive role to b, closing the flight in a's name
    # changes nothing, and c, which waits in it, still gets b's response.
    handler = Handler('async')
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    hooks, drivers = hooks_of(wrapper), {}
    record_drive = hooks.on_drive

    def on_drive(flight, req):
        drivers[REQUEST_NAME.get()] = req
        record_drive(flight, req)

    hooks.on_drive = on_drive
    gate_a, gate_b = handler.hold('a'), handler.hold('b')
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate_a.entered)
        b, c = named('b', lambda: client.get('/r')), named('c', lambda: client.get('/r'))
        await watch.joined_by('b', 'c')
        a.cancel()  # the server cancels the driver while its endpoint runs: b, the first in line, is handed the run
        await ended(a)
        await wait_for(gate_b.entered)
        flight = flight_of(coalescing_state)
        assert flight.driver is drivers['b']
        coalescer_of(wrapper)._retire(flight, drivers['a'], coalescing._Bypass('closed by a'))
        assert not flight.closed and flight.driver is drivers['b'] and len(flight.waiting) == 1
        gate_b.open()
        await ended(b, c)
    assert a.cancelled()
    assert handler.calls == ['a', 'b']
    assert [b.result().json(), c.result().json()] == [{'ran': 'b'}] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize('next_in_line', [True, False], ids=['to-the-next', 'nobody-left'])
@pytest.mark.parametrize('source', CANCELLED_AS_HANDED)
async def test_request_cancelled_as_it_is_handed_the_run_hands_it_on_for_free(source, next_in_line, coalescing_state):
    handler = Handler('async')  # b's run would not await anything: it would run to its end, cancelled or not
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    gate = handler.hold('a')
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        if next_in_line:
            c = named('c', lambda: client.get('/r'))
            await watch.joined_by('c')
        cancel_once_handed(watch, cancel, 'b', b)
        a.cancel()  # the server cancels the driver while its endpoint runs: b is handed the run
        await ended(b)
        await cancel.ended_cancelled(b)
        await ended(a)
        with pytest.raises(asyncio.CancelledError):
            a.result()
        flight = flight_of(coalescing_state)
        if next_in_line:
            await ended(c)
            assert c.result().json() == {'ran': 'c'}
            assert (flight.starts, flight.handoffs) == (2, 2)  # the run that b never started is not counted
        else:
            assert flight.closed
            assert coalescing_state.registries[0].slots == {}
    assert handler.calls == (['a', 'c'] if next_in_line else ['a'])


@pytest.mark.asyncio
@pytest.mark.parametrize('source', CANCELLED_AS_HANDED)
async def test_request_cancelled_as_it_is_told_to_run_alone_never_runs_the_endpoint(handler, source, coalescing_state):
    handler.respond = lambda request, name: JSONResponse({'ran': name}, status_code=404 if name == 'a' else 200)
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    gate = handler.hold('a')
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        c = named('c', lambda: client.get('/r'))
        await watch.joined_by('c')
        cancel_once_handed(watch, cancel, 'b', b)
        gate.open()  # a's 404 is not shared: each request that waited runs the endpoint itself
        await ended(a, b, c)
        assert a.result().status_code == 404
        await cancel.ended_cancelled(b)
        assert c.result().json() == {'ran': 'c'}
    assert handler.calls == ['a', 'c']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', CANCELLED_AS_HANDED)
async def test_request_cancelled_as_its_body_arrives_never_runs_the_endpoint(handler, source, coalescing_state):
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint())
    asked, body = asyncio.Event(), asyncio.get_running_loop().create_future()
    sent: list[Any] = []

    async def receive() -> Any:
        asked.set()
        return await body

    async def send(message: Any) -> None:
        sent.append(message)

    scope = {
        'type': 'http',
        'asgi': {'version': '3.0'},
        'http_version': '1.1',
        'method': 'GET',
        'scheme': 'http',
        'path': '/r',
        'raw_path': b'/r',
        'root_path': '',
        'query_string': b'',
        'headers': [(b'host', b'test')],
        'client': ('127.0.0.1', 50000),
        'server': ('test', 80),
    }
    a = named('a', lambda: cancel.install(app)(scope, receive, send))
    await wait_for(asked)  # a is the first request with its key: it reads its body before it drives a flight
    body.set_result({'type': 'http.request', 'body': b'', 'more_body': False})
    cancel.cancel('a', a)  # before a wakes up with its body
    await ended(a)
    if source == 'task-cancel':
        with pytest.raises(asyncio.CancelledError):
            await a
    else:
        await a
        assert sent[0]['status'] == 504
    assert handler.calls == []


class ThreadPool:
    """Starlette's threadpool, narrowed to one thread that the test holds: endpoints then wait for a thread."""

    def __init__(self) -> None:
        self.limiter = anyio.to_thread.current_default_thread_limiter()
        self.total_tokens = self.limiter.total_tokens
        self.blocker = threading.Event()

    async def __aenter__(self) -> 'ThreadPool':
        self.limiter.total_tokens = 1
        self.occupant = asyncio.ensure_future(anyio.to_thread.run_sync(self.blocker.wait, STEP_TIMEOUT))
        await wait_until(lambda: self.limiter.borrowed_tokens == 1)
        return self

    async def waiting(self, count: int) -> None:
        await wait_until(lambda: self.limiter.statistics().tasks_waiting == count)

    async def free(self) -> None:
        self.blocker.set()
        await self.occupant

    async def __aexit__(self, *exc_info: Any) -> None:
        self.blocker.set()
        await asyncio.wait({self.occupant}, timeout=STEP_TIMEOUT)
        self.limiter.total_tokens = self.total_tokens


@pytest.mark.asyncio
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_def_driver_cancelled_before_its_thread_starts_hands_the_run_on_for_free(source, coalescing_state):
    handler = Handler('def')
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    async with client_for(cancel.install(app)) as client, ThreadPool() as pool:
        a = named('a', lambda: client.get('/r'))
        await pool.waiting(1)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        cancel.cancel('a', a)
        await ended(a)
        await cancel.ended_cancelled(a)
        await pool.waiting(1)  # b drives now, and waits for the thread
        await pool.free()
        await ended(b)
        assert b.result().json() == {'ran': 'b'}
    assert handler.calls == ['b']
    flight = flight_of(coalescing_state)
    assert (flight.starts, flight.handoffs) == (1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize('source', CANCELLED_AS_HANDED)
async def test_def_request_cancelled_as_it_is_handed_the_run_hands_it_on_for_free(source, coalescing_state):
    handler = Handler('def')
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    async with client_for(cancel.install(app)) as client, ThreadPool() as pool:
        a = named('a', lambda: client.get('/r'))
        await pool.waiting(1)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        c = named('c', lambda: client.get('/r'))
        await watch.joined_by('c')
        cancel_once_handed(watch, cancel, 'b', b)
        a.cancel()  # a waits for a thread: its endpoint never started, and b is handed the run for free
        await ended(a, b)
        await cancel.ended_cancelled(b)
        with pytest.raises(asyncio.CancelledError):
            a.result()
        await pool.waiting(1)  # c drives now, and waits for the thread
        await pool.free()
        await ended(c)
        assert c.result().json() == {'ran': 'c'}
    assert handler.calls == ['c']
    flight = flight_of(coalescing_state)
    assert (flight.starts, flight.handoffs) == (1, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize('render_waits', [False, True], ids=['render', 'render-with-checkpoint'])
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_def_driver_cancelled_once_its_thread_started_shares_its_result(monkeypatch, source, render_waits):
    if render_waits:
        render = coalescing.render_response

        async def render_after_a_checkpoint(*args: Any, **kwargs: Any) -> Response:
            await anyio.lowlevel.checkpoint()
            return await render(*args, **kwargs)

        monkeypatch.setattr(coalescing, 'render_response', render_after_a_checkpoint)
    handler = Handler('def')
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    gate = handler.hold('a')
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        cancel.cancel('a', a)
        await cancel.issued('a')
        gate.open()
        await ended(a, b)
        await cancel.ended_cancelled(a)
        assert b.result().json() == {'ran': 'a'}
    assert handler.calls == ['a']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_run_is_handed_on_at_most_three_times_then_each_request_runs_alone(source, caplog, coalescing_state):
    caplog.set_level(logging.DEBUG, logger='idemptx.coalescing')
    handler = Handler('async')
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    gates = {name: handler.hold(name) for name in 'abcd'}
    async with client_for(cancel.install(app)) as client:
        tasks = {'a': named('a', lambda: client.get('/r'))}
        await wait_for(gates['a'].entered)
        tasks.update({name: named(name, lambda: client.get('/r')) for name in 'bcde'})
        await watch.joined_by(*'bcde')
        for name in 'abcd':
            await wait_for(gates[name].entered)
            cancel.cancel(name, tasks[name])
            await ended(tasks[name])
            await cancel.ended_cancelled(tasks[name])
        await ended(tasks['e'])
        assert tasks['e'].result().json() == {'ran': 'e'}
        assert coalescing_state.registries[0].slots == {}
        later = await client.get('/r')
    assert handler.calls == ['a', 'b', 'c', 'd', 'e', '']
    assert later.json() == {'ran': ''}
    first = coalescing_state.flights[0]
    assert (first.starts, first.handoffs) == (4, 3)
    assert any(
        'outcome exhausted; the endpoint started 4 times, the drive role was handed on 3 times' in message
        for message in records_of(caplog, logging.DEBUG)
    )


class Interrupted(BaseException):
    """A BaseException that is not a cancellation, as KeyboardInterrupt is."""


@pytest.mark.asyncio
async def test_driver_interrupted_otherwise_than_by_a_cancellation_hands_nothing_on(handler, coalescing_state):
    handler.raises['a'] = Interrupted()
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    gate = handler.hold('a')
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        gate.open()
        await ended(a, b)
        with pytest.raises(Interrupted):
            a.result()
        assert b.result().json() == {'ran': 'b'}
    assert handler.calls == ['a', 'b']
    assert flight_of(coalescing_state).handoffs == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('order', ['cancel-first', 'finish-first'])
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_cancellation_and_end_of_the_endpoint_at_once(handler, source, order):
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    gate = handler.hold('a')
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        if order == 'cancel-first':
            cancel.cancel('a', a)
            gate.open()
        else:
            gate.open()
            cancel.cancel('a', a)
        await ended(a)
        if source == 'base-http-middleware' and a.exception() is None:
            assert (await a).json() == {'ran': 'a'}  # its middleware got its response before it gave up
        else:
            await cancel.ended_cancelled(a)
        await ended(b)
        reply = b.result().json()
    # The endpoint ran to its end and its result was shared, or it was interrupted and b ran it: never both.
    assert (handler.calls, reply) in ((['a'], {'ran': 'a'}), (['a', 'b'], {'ran': 'b'}))
    if handler.kind == 'def':
        assert handler.calls == ['a']  # its thread had started: it runs to its end
    elif source == 'task-cancel':
        assert handler.calls == ['a', 'b']  # a native cancellation interrupts the endpoint, which has not resumed yet
    elif source == 'cancel-scope':
        # anyio does not cancel a task whose wait is already over: the request takes the cancellation once the endpoint
        # returned.
        assert handler.calls == (['a'] if order == 'finish-first' else ['a', 'b'])


def waiting_for_its_thread(monkeypatch: pytest.MonkeyPatch, name: str) -> asyncio.Event:
    """An event set once request `name`, cancelled while its def endpoint runs, waits for its thread to return."""
    waiting = asyncio.Event()
    wait_shielded = decorator_module._wait_shielded

    async def spied(task: Any, timeout: float | None = None) -> Any:
        if REQUEST_NAME.get() == name:
            waiting.set()
        return await wait_shielded(task, timeout)

    monkeypatch.setattr(decorator_module, '_wait_shielded', spied)
    return waiting


@pytest.mark.asyncio
@pytest.mark.parametrize('reason', ['idempotency-key', 'max-in-flight', 'timeout', 'not-shared'])
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_def_endpoint_run_alone_keeps_its_dependencies_until_its_thread_returns(monkeypatch, source, reason):
    order: list[str] = []

    async def dependency():
        try:
            yield
        finally:
            order.append(f'closed:{REQUEST_NAME.get()}')

    def respond(request, name):
        order.append(f'returned:{name}')
        return Response(name.encode(), headers={'set-cookie': 's=1'} if reason == 'not-shared' else None)

    handler = Handler('def')
    handler.respond = respond
    cancel = NAMED_CANCEL_SOURCES[source]()
    options: dict[str, Any] = {'max_in_flight': 1} if reason == 'max-in-flight' else {}
    if reason == 'timeout':
        options['wait_timeout'] = 1
    app, wrapper = build(handler.endpoint(), route={'dependencies': [Depends(dependency)]}, **options)
    watch = Watch(wrapper)
    clock = Clock().install(wrapper)
    in_thread = waiting_for_its_thread(monkeypatch, 'b')
    gate_a, gate_b = handler.hold('a'), handler.hold('b')
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate_a.entered)
        url, headers = '/r', {}
        if reason == 'idempotency-key':
            headers = {'idempotency-key': 'k'}
        elif reason == 'max-in-flight':
            url = '/r?other=1'
        b = named('b', lambda: client.get(url, headers=headers))
        if reason == 'timeout':
            await watch.joined_by('b')
            clock.advance(2)
        elif reason == 'not-shared':
            await watch.joined_by('b')
            gate_a.open()
        await wait_for(gate_b.entered)  # b runs the endpoint alone, in its thread
        cancel.cancel('b', b)
        await wait_for(in_thread)
        assert 'closed:b' not in order
        gate_b.open()
        await ended(b)
        await cancel.ended_cancelled(b)
        gate_a.open()
        await ended(a)
        a.result()
    assert order.index('returned:b') < order.index('closed:b')
    assert sorted(handler.calls) == ['a', 'b']


@pytest.mark.asyncio
@pytest.mark.parametrize('second', ['task-cancel', 'cancel-scope'])
async def test_driver_cancelled_twice_keeps_the_first_cancellation(monkeypatch, second):
    handler = Handler('def')
    in_thread = waiting_for_its_thread(monkeypatch, 'a')
    leaving: list[BaseException] = []
    app, wrapper = build(handler.endpoint())
    scopes = NAMED_CANCEL_SOURCES['cancel-scope']()
    watch = Watch(wrapper)
    gate = handler.hold('a')
    async with client_for(scopes.install(RecordLeaving(app, leaving))) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        a.cancel('first')
        await wait_for(in_thread)  # a caught the first cancellation, and waits for its thread
        if second == 'task-cancel':
            a.cancel('second')
        else:
            scopes.cancel('a', a)
        gate.open()
        await ended(a, b)
        assert b.result().json() == {'ran': 'a'}
    assert [exc.args for exc in leaving] == [('first',)]
    assert handler.calls == ['a']


@pytest.mark.asyncio
@pytest.mark.parametrize('when_stopped', ['swallows-it', 'gives-in'])
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_hand_out_that_outlives_its_time_limit_is_abandoned_and_changes_nothing_once_it_resumes(
    monkeypatch, caplog, source, when_stopped, coalescing_state
):
    monkeypatch.setattr(coalescing, '_CLEANUP_TIMEOUT', 0.05)  # how long the driver waits: the order holds either way
    handler = Handler('def')
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    stopped, resume = asyncio.Event(), asyncio.Event()

    async def stalls_until_resumed(flight):
        if REQUEST_NAME.get() != 'a':
            return
        try:
            await resume.wait()
        except asyncio.CancelledError:
            stopped.set()
            if when_stopped == 'gives-in':
                raise
            # Else swallows the stop, as code that cleans up after a cancellation may. It ends if it is cancelled again, as
            # the event loop of a test that failed closes.
            await resume.wait()

    hooks_of(wrapper).before_seal = stalls_until_resumed
    gate_a, gate_c = handler.hold('a'), handler.hold('c')
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate_a.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        cancel.cancel('a', a)
        await cancel.issued('a')
        gate_a.open()
        await ended(a)
        await cancel.ended_cancelled(a)
        await wait_for(stopped)
        await ended(b)
        assert b.result().json() == {'ran': 'b'}  # handed nothing: it ran the endpoint alone

        c = named('c', lambda: client.get('/r'))  # the next flight with the same key
        await wait_for(gate_c.entered)
        registry = coalescing_state.registries[0]
        successor = coalescing_state.flights[1]
        resume.set()
        await wait_for_abandoned_tasks()
        assert list(registry.flights.values()) == [successor] and dict(registry.slots) == {successor.key: 1}
        gate_c.open()
        await ended(c)
        assert c.result().json() == {'ran': 'c'}
    assert handler.calls == ['a', 'b', 'c']
    assert any('did not finish within 0.1s' in m for m in records_of(caplog, logging.WARNING))


@pytest.mark.asyncio
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_driver_cancelled_while_the_flight_before_it_finishes_hands_its_place_on(
    handler, source, coalescing_state
):
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    terminal, finish = asyncio.Event(), asyncio.Event()

    async def holds_the_first_flight(flight):
        if flight is coalescing_state.flights[0]:
            terminal.set()
            await finish.wait()

    hooks_of(wrapper).before_terminal = holds_the_first_flight
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(terminal)  # a's flight is sealed: a request now starts the next one, and waits for it
        b = named('b', lambda: client.get('/r'))
        await wait_until(lambda: watch.drove == ['a', 'b'])
        c = named('c', lambda: client.get('/r'))
        await watch.joined_by('c')
        cancel.cancel('b', b)
        await ended(b)
        await cancel.ended_cancelled(b)
        assert watch.drove == ['a', 'b', 'c'] and handler.calls == ['a']  # c still waits for the first flight
        finish.set()
        await ended(a, c)
        assert [a.result().json(), c.result().json()] == [{'ran': 'a'}, {'ran': 'c'}]
    assert handler.calls == ['a', 'c']
    assert coalescing_state.flights[1].starts == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('source', CANCELLED_AS_HANDED)
async def test_driver_cancelled_as_the_flight_before_it_finishes_hands_its_place_on_for_free(
    handler, source, coalescing_state
):
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    terminal, finish = asyncio.Event(), asyncio.Event()

    async def holds_the_first_flight(flight):
        if flight is coalescing_state.flights[0]:
            terminal.set()
            await finish.wait()

    hooks_of(wrapper).before_terminal = holds_the_first_flight
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(terminal)  # a's flight is sealed: a request now starts the next one, and waits for it
        b = named('b', lambda: client.get('/r'))
        await wait_until(lambda: watch.drove == ['a', 'b'])
        c = named('c', lambda: client.get('/r'))
        await watch.joined_by('c')
        cancel_once_settled(coalescing_state.flights[0].done, cancel, 'b', b)
        finish.set()
        await ended(a)
        assert a.result().json() == {'ran': 'a'}
        await ended(b)
        await cancel.ended_cancelled(b)
        await ended(c)
        assert c.result().json() == {'ran': 'c'}
    assert watch.drove == ['a', 'b', 'c'] and handler.calls == ['a', 'c']
    assert (coalescing_state.flights[1].starts, coalescing_state.flights[1].handoffs) == (1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize('source', ['task-cancel', 'cancel-scope'])
async def test_async_driver_cancelled_while_its_response_renders_hands_the_run_on(
    monkeypatch, source, coalescing_state
):
    rendering, never = asyncio.Event(), asyncio.Event()
    render = coalescing.render_response

    async def slow_render(*args: Any, **kwargs: Any) -> Response:
        if REQUEST_NAME.get() == 'a':
            rendering.set()
            await never.wait()
        return await render(*args, **kwargs)

    monkeypatch.setattr(coalescing, 'render_response', slow_render)
    handler = Handler('async')
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint())
    watch = Watch(wrapper)
    gate = handler.hold('a')
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        gate.open()
        await wait_for(rendering)
        cancel.cancel('a', a)
        await ended(a)
        await cancel.ended_cancelled(a)
        await ended(b)
        assert b.result().json() == {'ran': 'b'}
    assert handler.calls == ['a', 'b']
    assert flight_of(coalescing_state).starts == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('fails', ['endpoint', 'render'])
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_def_driver_cancelled_while_its_endpoint_runs_and_then_fails_shares_nothing(source, fails):
    class Counted(BaseModel):
        ran: int

    handler = Handler('def')
    if fails == 'endpoint':
        handler.raises['a'] = LookupError('alice@example.com')
    handler.respond = lambda request, name: {'ran': 'not a number' if name == 'a' else 1}
    leaving: list[BaseException] = []
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, wrapper = build(handler.endpoint(), route={'response_model': Counted})
    watch = Watch(wrapper)
    gate = handler.hold('a')
    app.add_middleware(RecordLeaving, leaving=leaving)  # inside the cancel source's middleware, if it has one
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        cancel.cancel('a', a)
        await cancel.issued('a')
        gate.open()
        await ended(a)
        if not a.cancelled():
            a.exception()
        await ended(b)
        assert b.result().json() == {'ran': 1}
    assert handler.calls == ['a', 'b']
    (cancellation,) = leaving
    assert isinstance(cancellation, asyncio.CancelledError)  # the request's own cancellation, from what failed
    assert isinstance(cancellation.__cause__, LookupError if fails == 'endpoint' else Exception)


# ------------------------------------------------------------------------------------------------ deadlines


@pytest.mark.asyncio
async def test_each_waiting_request_runs_alone_once_its_own_deadline_passes(handler):
    app, wrapper = build(handler.endpoint(), wait_timeout=10)
    watch = Watch(wrapper)
    clock = Clock().install(wrapper)
    gate = handler.hold('a')
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        clock.advance(5)
        c = named('c', lambda: client.get('/r'))
        await watch.joined_by('c')
        clock.advance(6)  # past b's deadline, not c's
        assert (await asyncio.wait_for(b, STEP_TIMEOUT)).json() == {'ran': 'b'}
        gate.open()
        await ended(a, c)
        replies = [a.result(), c.result()]
    assert [reply.status_code for reply in replies] == [200, 200]
    assert [reply.json() for reply in replies] == [{'ran': 'a'}, {'ran': 'a'}]
    assert handler.calls == ['a', 'b']


@pytest.mark.asyncio
@pytest.mark.parametrize('order', ['deadline-first', 'response-first'])
async def test_response_handed_out_once_a_deadline_passed_goes_to_the_request_running_alone(handler, order):
    app, wrapper = build(handler.endpoint(), wait_timeout=10)
    watch = Watch(wrapper)
    clock = Clock().install(wrapper)
    gate = handler.hold('a')
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        if order == 'deadline-first':
            clock.advance(11, wake=False)  # the time has come, and b has not noticed yet
            gate.open()
        else:
            gate.open()
            clock.advance(11)
        await ended(a, b)
        assert [a.result().json(), b.result().json()] == [{'ran': 'a'}, {'ran': 'b'}]
    assert handler.calls == ['a', 'b']


@pytest.mark.asyncio
async def test_request_whose_deadline_passed_is_never_handed_the_run(coalescing_state):
    handler = Handler('async')
    app, wrapper = build(handler.endpoint(), wait_timeout=10)
    watch = Watch(wrapper)
    clock = Clock().install(wrapper)
    gate = handler.hold('a')
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        clock.advance(5, wake=False)
        c = named('c', lambda: client.get('/r'))
        await watch.joined_by('c')
        clock.advance(6, wake=False)  # past b's deadline: b has not noticed
        a.cancel()
        await ended(b, c)
        assert [b.result().json(), c.result().json()] == [{'ran': 'b'}, {'ran': 'c'}]
        await ended(a)
    assert watch.drove == ['a', 'c']
    assert sorted(handler.calls) == ['a', 'b', 'c']


@pytest.mark.asyncio
async def test_driver_whose_endpoint_runs_is_not_held_to_its_deadline(handler):
    app, wrapper = build(handler.endpoint(), wait_timeout=10)
    watch = Watch(wrapper)
    clock = Clock().install(wrapper)
    gate = handler.hold('a')
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        clock.advance(20)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        gate.open()
        await ended(a, b)
        assert [a.result().json(), b.result().json()] == [{'ran': 'a'}, {'ran': 'a'}]
    assert handler.calls == ['a']


@pytest.mark.asyncio
@pytest.mark.parametrize('next_in_line', [True, False], ids=['to-the-next', 'nobody-left'])
async def test_driver_whose_deadline_passed_before_it_started_hands_the_run_on_and_runs_alone(
    next_in_line, coalescing_state
):
    handler = Handler('async')
    app, wrapper = build(handler.endpoint(), wait_timeout=10)
    watch = Watch(wrapper)
    clock = Clock().install(wrapper)

    def deadline_passes_as_b_takes_over(flight, req):
        watch.drove.append(REQUEST_NAME.get())
        if REQUEST_NAME.get() == 'b':
            clock.advance(6, wake=False)

    hooks_of(wrapper).on_drive = deadline_passes_as_b_takes_over
    gate = handler.hold('a')
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        clock.advance(5, wake=False)
        if next_in_line:
            c = named('c', lambda: client.get('/r'))
            await watch.joined_by('c')
        a.cancel()
        await ended(b)
        assert b.result().json() == {'ran': 'b'}
        if next_in_line:
            await ended(c)
            assert c.result().json() == {'ran': 'c'}
        await ended(a)
    assert watch.drove == (['a', 'b', 'c'] if next_in_line else ['a', 'b'])
    assert sorted(handler.calls) == (['a', 'b', 'c'] if next_in_line else ['a', 'b'])
    assert flight_of(coalescing_state).starts == (2 if next_in_line else 1)


@pytest.mark.asyncio
async def test_driver_whose_deadline_passes_while_the_flight_before_it_finishes_runs_alone(handler, coalescing_state):
    app, wrapper = build(handler.endpoint(), wait_timeout=10)
    watch = Watch(wrapper)
    clock = Clock().install(wrapper)
    terminal, finish = asyncio.Event(), asyncio.Event()

    async def holds_the_first_flight(flight):
        if flight is coalescing_state.flights[0]:
            terminal.set()
            await finish.wait()

    hooks_of(wrapper).before_terminal = holds_the_first_flight
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(terminal)
        b = named('b', lambda: client.get('/r'))
        await wait_until(lambda: watch.drove == ['a', 'b'])
        clock.advance(5)
        c = named('c', lambda: client.get('/r'))
        await watch.joined_by('c')
        clock.advance(6)  # past b's deadline: b hands the run to c and runs alone
        assert (await asyncio.wait_for(b, STEP_TIMEOUT)).json() == {'ran': 'b'}
        await wait_until(lambda: watch.drove == ['a', 'b', 'c'])  # c waits for the first flight in turn
        assert handler.calls == ['a', 'b']
        finish.set()
        await ended(a, c)
        assert [a.result().json(), c.result().json()] == [{'ran': 'a'}, {'ran': 'c'}]
    assert handler.calls == ['a', 'b', 'c']


@pytest.mark.asyncio
async def test_def_driver_whose_deadline_passes_while_it_waits_for_a_thread_never_starts(coalescing_state):
    handler = Handler('def')
    app, wrapper = build(handler.endpoint(), wait_timeout=10)
    watch = Watch(wrapper)
    clock = Clock().install(wrapper)
    async with client_for(app) as client, ThreadPool() as pool:
        a = named('a', lambda: client.get('/r'))
        await pool.waiting(1)  # a drives, and waits for a thread
        clock.advance(5, wake=False)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        clock.advance(6, wake=False)  # past a's deadline, not b's
        await pool.free()
        await ended(a, b)
        assert sorted([a.result().json()['ran'], b.result().json()['ran']]) == ['a', 'b']
    assert sorted(handler.calls) == ['a', 'b']
    assert watch.drove == ['a', 'b']
    assert flight_of(coalescing_state).starts == 1  # only b's run: a's never started


@pytest.mark.asyncio
async def test_async_driver_whose_deadline_passes_right_before_its_endpoint_starts_runs_alone(
    monkeypatch, coalescing_state
):
    handler = Handler('async')
    app, wrapper = build(handler.endpoint(), wait_timeout=10)
    watch = Watch(wrapper)
    clock = Clock().install(wrapper)
    may_start = coalescing._Run.may_start

    def deadline_passes_first(run: Any) -> bool:
        if REQUEST_NAME.get() == 'a':
            clock.advance(11, wake=False)
        return may_start(run)

    monkeypatch.setattr(coalescing._Run, 'may_start', deadline_passes_first)
    async with client_for(app) as client:
        assert (await client.get('/r')).json() == {'ran': ''}
        a = named('a', lambda: client.get('/r'))
        await ended(a)
        assert a.result().json() == {'ran': 'a'}
    assert handler.calls == ['', 'a']
    assert [flight.starts for flight in coalescing_state.flights] == [1, 0]
    assert watch.drove == ['', 'a']


@pytest.mark.asyncio
@pytest.mark.parametrize('ending', ['returns', 'raises', 'task-cancel', 'cancel-scope'])
async def test_request_running_alone_once_its_deadline_passed_ends_as_its_own_run_does(handler, ending):
    error = RuntimeError('own failure')
    if ending == 'raises':
        handler.raises['b'] = error
    cancel = NAMED_CANCEL_SOURCES[ending]() if ending in NAMED_CANCEL_SOURCES else NAMED_CANCEL_SOURCES['task-cancel']()
    leaving: list[BaseException] = []
    app, wrapper = build(handler.endpoint(), wait_timeout=10)
    app.add_middleware(RecordLeaving, leaving=leaving)
    watch = Watch(wrapper)
    clock = Clock().install(wrapper)
    gate_a, gate_b = handler.hold('a'), handler.hold('b')
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r'))
        await wait_for(gate_a.entered)
        b = named('b', lambda: client.get('/r'))
        await watch.joined_by('b')
        clock.advance(11)
        await wait_for(gate_b.entered)  # b left the queue, and runs the endpoint alone
        if ending in NAMED_CANCEL_SOURCES:
            cancel.cancel('b', b)
        gate_b.open()
        await ended(b)
        if ending == 'returns':
            assert (await b).json() == {'ran': 'b'}
        elif ending == 'raises':
            with pytest.raises(RuntimeError) as raised:
                await b
            assert raised.value is error
            assert leaving == [error] and error.__context__ is None and error.__cause__ is None
        else:
            await cancel.ended_cancelled(b)
            assert [type(exc) for exc in leaving] == [asyncio.CancelledError]
        gate_a.open()
        await ended(a)
        assert a.result().json() == {'ran': 'a'}
    assert handler.calls == ['a', 'b']


# ------------------------------------------------------------------------------------------------ where it runs


SEEN: ContextVar[str] = ContextVar('seen', default='unset')


@pytest.mark.asyncio
@pytest.mark.parametrize('decorated', [True, False])
async def test_endpoint_runs_in_the_task_and_context_it_runs_in_without_the_decorator(handler, decorated):
    seen: dict[str, Any] = {}

    def respond(request, name):
        SEEN.set('set by the endpoint')
        seen['task'] = asyncio.current_task() if handler.kind == 'async' else None
        return {'ran': name}

    handler.respond = respond
    endpoint = handler.endpoint()
    app = FastAPI()
    app.add_api_route('/r', coalesce()(endpoint) if decorated else endpoint, methods=['GET'])

    async def outside(scope, receive, send):
        seen['outer task'] = asyncio.current_task()
        await app(scope, receive, send)
        seen['after'] = SEEN.get()

    async with client_for(outside) as client:
        await client.get('/r')
    # A plain-function endpoint runs in a copy of the context, with or without the decorator.
    assert seen['after'] == ('set by the endpoint' if handler.kind == 'async' else 'unset')
    if handler.kind == 'async':
        assert seen['task'] is seen['outer task']


def test_copy_of_the_context_for_a_thread_leaves_out_the_async_library_that_sniffio_keeps(monkeypatch):
    """
    sniffio keeps the name of the async library that runs in a ContextVar, which a copy of the context would take into a
    thread of @coalesce: the copy has None there, once sniffio is imported, and all the rest as it was.
    """
    library: ContextVar[str | None] = ContextVar('library', default=None)
    other: ContextVar[str] = ContextVar('other')
    sniffio = types.ModuleType('sniffio')
    sniffio.current_async_library_cvar = library  # type: ignore[attr-defined]

    def without(context: Context, left_out: ContextVar[Any]) -> dict[ContextVar[Any], Any]:
        return {var: value for var, value in context.items() if var is not left_out}

    def check() -> None:
        library.set('asyncio')
        other.set('kept')
        with monkeypatch.context() as patch:  # around the copy only: no other code sees the stand-in
            patch.setitem(sys.modules, 'sniffio', sniffio)
            copy = coalescing._thread_context()
        assert copy.run(library.get) is None
        assert library.get() == 'asyncio'
        assert without(copy, library) == without(copy_context(), library)
        with monkeypatch.context() as patch:
            patch.delitem(sys.modules, 'sniffio', raising=False)
            copy = coalescing._thread_context()
        assert dict(copy) == dict(copy_context())
        assert copy.run(library.get) == 'asyncio' and copy.run(other.get) == 'kept'

    Context().run(check)  # a context of its own, which the test's own never sees


def test_app_served_by_one_event_loop_then_another(coalescing_state):
    handler = Handler('def')
    app, _ = build(handler.endpoint())
    for _ in range(2):
        with TestClient(app) as client:
            assert client.get('/r').json() == {'ran': ''}
    assert handler.calls == ['', '']
    assert len(coalescing_state.registries) == 2  # one per event loop


# ------------------------------------------------------------------------------------------------ options


@pytest.mark.parametrize(
    ('options', 'error', 'message'),
    [
        ({'public': 'yes'}, TypeError, 'public must be True or False'),
        ({'public': True, 'key_scope': tenant_of}, TypeError, 'public=True and key_scope are mutually exclusive'),
        ({'public': True, 'ignore_headers': ('x-trace',)}, TypeError, 'public=True and ignore_headers'),
        ({'ignore_headers': 'x-trace'}, TypeError, 'not a single string'),
        ({'ignore_headers': b'x-trace'}, TypeError, 'not a single string'),
        ({'ignore_headers': 3}, TypeError, 'collection of header names'),
        ({'ignore_headers': ('',)}, ValueError, "got ''"),
        ({'ignore_headers': ('x trace',)}, ValueError, "got 'x trace'"),
        ({'ignore_headers': (b'x-trace',)}, ValueError, 'got an object of type bytes'),
        ({'ignore_headers': ('X-API-Key',)}, ValueError, "cannot leave 'X-API-Key' out of the key"),
        ({'ignore_headers': ('authorization',)}, ValueError, 'cannot leave'),
        ({'ignore_headers': ('Cookie',)}, ValueError, 'cannot leave'),
        ({'ignore_headers': ('Proxy-Authorization',)}, ValueError, 'cannot leave'),
        ({'ignore_headers': ('host',)}, ValueError, 'cannot leave'),
        ({'share_status_codes': 200}, TypeError, 'container of status codes'),
        ({'share_status_codes': '200'}, TypeError, 'container of status codes'),
        ({'wait_timeout': True}, TypeError, 'wait_timeout must be a number of seconds or None'),
        ({'wait_timeout': '1'}, TypeError, 'wait_timeout must be a number of seconds or None'),
        ({'wait_timeout': 0}, ValueError, 'wait_timeout must be a finite number > 0'),
        ({'wait_timeout': -1}, ValueError, 'wait_timeout must be a finite number > 0'),
        ({'wait_timeout': float('inf')}, ValueError, 'wait_timeout must be a finite number > 0'),
        ({'wait_timeout': float('nan')}, ValueError, 'wait_timeout must be a finite number > 0'),
        ({'max_in_flight': 0}, ValueError, 'max_in_flight must be at least 1'),
        ({'max_in_flight': True}, TypeError, 'max_in_flight must be an int or None'),
        ({'max_in_flight': 1.5}, TypeError, 'max_in_flight must be an int or None'),
        ({'max_response_bytes': None}, TypeError, 'max_response_bytes must be an int,'),
        ({'max_response_bytes': 0}, ValueError, 'max_response_bytes must be at least 1'),
    ],
)
def test_invalid_options_are_refused_when_applied(options, error, message):
    with pytest.raises(error, match=None) as raised:
        coalesce(**options)
    assert message in str(raised.value)


class Plain:
    pass


def test_type_whose_name_cannot_be_read_is_named_unknown_in_an_error(monkeypatch):
    """
    The name of a static type of a C extension is decoded from UTF-8 each time it is read, which fails if the extension
    gave it bytes that are not valid UTF-8: the error then names the type '<unknown>', and is still the one raised.
    """

    class UndecodableName:
        """Takes the place of `type` where idemptx reads the name of a type, which fails as that of such a type does."""

        def __init__(self, value: object) -> None:
            pass

        @property
        def __name__(self) -> str:
            raise UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid start byte')

    with pytest.raises(TypeError, match='^public must be True or False, got an object of type Plain$'):
        coalesce(public=Plain())
    with monkeypatch.context() as patch:
        patch.setattr(decorator_module, 'type', UndecodableName, raising=False)
        with pytest.raises(TypeError, match='^public must be True or False, got an object of type <unknown>$'):
            coalesce(public=Plain())


def test_valid_options_are_accepted():
    coalesce(wait_timeout=0.5, max_in_flight=None, max_response_bytes=1, share_status_codes=range(200, 300))
    coalesce(public=True, ignore_headers=())
    coalesce(ignore_headers=['X-Trace', 'traceparent'])


@pytest.mark.asyncio
async def test_ignore_headers_changed_after_applying_changes_nothing(handler):
    ignored = ['x-trace']
    app, wrapper = build(handler.endpoint(), ignore_headers=ignored)
    ignored.append('x-other')
    async with client_for(app) as client:
        await apart(
            handler,
            lambda: client.get('/r', headers={'x-other': '1'}),
            lambda: client.get('/r', headers={'x-other': '2'}),
        )


def test_applying_it_twice_is_refused():
    with pytest.raises(TypeError, match='applied twice'):
        coalesce()(coalesce()(Handler('async').endpoint()))


# ------------------------------------------------------------------------------------------------ logging


@pytest.mark.asyncio
async def test_each_flight_logs_one_debug_line_without_anything_from_the_request(handler, caplog, coalescing_state):
    caplog.set_level(logging.DEBUG, logger='idemptx.coalescing')
    app, _ = build(handler.endpoint())
    gate = handler.hold('a')
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r?secret=alice', headers={'x-token': 'alice'}))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r?secret=alice', headers={'x-token': 'alice'}))
        await wait_until(lambda: len(flight_of(coalescing_state).waiting) == 1)  # no hook set on this endpoint
        gate.open()
        await ended(a, b)
        for task in (a, b):
            task.result()
    (line,) = (m for m in records_of(caplog, logging.DEBUG) if m.startswith('@coalesce GET'))
    assert line.startswith(
        '@coalesce GET /r (local): 1 requests waited, 1 got the shared response, outcome shared; the endpoint started '
        '1 times, the drive role was handed on 0 times, in '
    )
    assert 'alice' not in caplog.text
