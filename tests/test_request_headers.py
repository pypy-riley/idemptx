"""
@idempotent reads the Idempotency-Key, and the headers of the request signature, from the request's header lines,
whatever the case of their names. ASGI asks for lowercase request header names but does not require them: a server or
a middleware may give a line whose name is not lowercase, and the lookups of Starlette's request.headers match lowercase
names only. Such a key must not count as missing, and such credentials must not be left out of the signature, or a
response stored for one caller could be replayed to a caller with other credentials.

When a header has several lines, the key is the value of the first one, and the signature has the value of each, in
their order. A request whose header names are all lowercase gets the storage key and the signature that idemptx 0.4.0
gave it, byte for byte (COMPATIBLE_REQUESTS).

Races are ordered with events, never with sleeps.
"""

import asyncio
import json
import threading
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any

import pytest
from fastapi import FastAPI, Request
from httpx import Response
from idemptx import decorator as decorator_module
from idemptx import idempotent, install_exception_handlers

from tests.test_locking import STEP_TIMEOUT, HookedBackend, client_for, wait_for
from tests.test_storage_keys import spy_on

KINDS = pytest.mark.parametrize('kind', ['async', 'sync'])
RAW_LINES = 'x-raw-lines'
# The name of the request that the current task sends, which the endpoint reads: a task copies the context it is
# created in, and so do the tasks and threads that run its request.
REQUEST_NAME: ContextVar[str] = ContextVar('request_name', default='')


def named(name: str, send: Callable[[], Awaitable[Response]]) -> 'asyncio.Task[Response]':
    """Sends a request, `send()`, as the request called `name`, in a task of its own."""

    async def run() -> Response:
        REQUEST_NAME.set(name)
        return await send()

    return asyncio.create_task(run(), name=f'request-{name}')


class Gate:
    """Holds a run of the endpoint until the test opens it: `entered` is set once the run is held."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.entered = asyncio.Event()
        self._open = threading.Event()
        self._opened = asyncio.Event()

    def enter(self) -> None:
        """Called by the run, from the event loop or from its worker thread."""
        self.loop.call_soon_threadsafe(self.entered.set)

    def open(self) -> None:
        self._open.set()
        self._opened.set()

    async def wait_async(self) -> None:
        await self._opened.wait()

    def wait_sync(self) -> None:
        assert self._open.wait(STEP_TIMEOUT), 'the test never opened the gate'


class Handler:
    """
    The body of an endpoint, `async def` or plain `def` (`kind`), that records the name of each request that runs it,
    holds a request that the test holds until it opens its gate, then returns a body naming the request that ran it.
    """

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.calls: list[str] = []
        self.gates: dict[str, Gate] = {}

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

    async def run_async(self) -> Any:
        name, gate = self._start()
        if gate is not None:
            await gate.wait_async()
        return {'ran': name}

    def run_sync(self) -> Any:
        name, gate = self._start()
        if gate is not None:
            gate.wait_sync()
        return {'ran': name}

    def endpoint(self) -> Callable[..., Any]:
        """An endpoint of this kind that takes the request alone."""
        handler = self
        if self.kind == 'async':

            async def endpoint(request: Request) -> Any:
                return await handler.run_async()

            return endpoint

        def sync_endpoint(request: Request) -> Any:
            return handler.run_sync()

        return sync_endpoint


def raw(*lines: tuple[str, str]) -> dict[str, str]:
    """Request headers that make the middleware of `app_for` put `lines` in the request's header lines, as given."""
    return {RAW_LINES: json.dumps(lines)}


def adding_raw_lines(app: Any) -> Any:
    """
    `app` behind a pure ASGI middleware that replaces the request's x-raw-lines header with the lines it lists, in their
    order, names in the case given: the ASGI transport of httpx gives lowercase names only.
    """

    async def middleware(scope: Any, receive: Any, send: Any) -> None:
        if scope['type'] == 'http':
            lines = []
            for name, value in scope['headers']:
                if name == RAW_LINES.encode():
                    lines += [(n.encode('latin-1'), v.encode('latin-1')) for n, v in json.loads(value)]
                else:
                    lines.append((name, value))
            scope = {**scope, 'headers': lines}
        await app(scope, receive, send)

    return middleware


def app_for(storage: Any, handler: Handler, **options: Any) -> Any:
    """An app with the endpoint of `handler` at POST /orders under @idempotent(storage, **options)."""
    app = FastAPI()
    install_exception_handlers(app)
    app.add_api_route('/orders', idempotent(storage, **options)(handler.endpoint()), methods=['POST'])
    return adding_raw_lines(app)


def statuses(*responses: Any) -> list[tuple[int, str | None]]:
    return [(response.status_code, response.headers.get('x-idempotency-status')) for response in responses]


def request_with(lines: list[Any]) -> Request:
    return Request({'type': 'http', 'method': 'POST', 'path': '/orders', 'query_string': b'', 'headers': lines})


# ------------------------------------------------------------------------------------------------ the key


@pytest.mark.asyncio
@KINDS
@pytest.mark.parametrize('required', [True, False])
@pytest.mark.parametrize('name', ['Idempotency-Key', 'IDEMPOTENCY-KEY'])
async def test_key_whose_name_is_not_lowercase_is_found(backend, kind, required, name):
    handler = Handler(kind)
    async with client_for(app_for(backend, handler, required=required)) as client:
        first = await named('a', lambda: client.post('/orders', headers=raw((name, 'k-1'))))
        retry = await named('b', lambda: client.post('/orders', headers=raw((name, 'k-1'))))
        lowercase = await named('c', lambda: client.post('/orders', headers={'Idempotency-Key': 'k-1'}))
    assert statuses(first, retry, lowercase) == [(200, 'new'), (200, 'hit'), (200, 'hit')]
    assert first.headers['idempotency-key'] == 'k-1'
    assert retry.json() == lowercase.json() == {'ran': 'a'}
    assert handler.calls == ['a']


@pytest.mark.asyncio
@KINDS
@pytest.mark.parametrize('wait_timeout', [0, STEP_TIMEOUT], ids=['no-wait', 'wait'])
async def test_request_with_the_key_of_a_running_one_in_another_case_does_not_run(backend, kind, wait_timeout):
    storage = HookedBackend(backend)
    refused = asyncio.Event()

    async def on_acquire(info: Any) -> None:
        if not info.result:
            refused.set()

    storage.after['acquire_lock'] = on_acquire
    handler = Handler(kind)
    gate = handler.hold('a')
    async with client_for(app_for(storage, handler, wait_timeout=wait_timeout)) as client:
        a = named('a', lambda: client.post('/orders', headers=raw(('Idempotency-Key', 'k-1'))))
        await wait_for(gate.entered)
        try:
            b = named('b', lambda: client.post('/orders', headers={'idempotency-key': 'k-1'}))
            await wait_for(refused)  # b found the lock that a holds
            if wait_timeout == 0:
                await b
        finally:
            gate.open()
        first, second = await a, await b
        later = await named('c', lambda: client.post('/orders', headers=raw(('IDEMPOTENCY-KEY', 'k-1'))))
    expected = (200, 'hit') if wait_timeout else (409, None)
    assert statuses(first, second, later) == [(200, 'new'), expected, (200, 'hit')]
    assert later.json() == {'ran': 'a'}
    assert handler.calls == ['a']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'lines',
    [
        [('Idempotency-Key', 'first'), ('idempotency-key', 'second')],
        [('idempotency-key', 'first'), ('IDEMPOTENCY-KEY', 'second')],
        [('idempotency-key', 'first'), ('idempotency-key', 'second')],
    ],
    ids=['mixed-then-lowercase', 'lowercase-then-mixed', 'lowercase'],
)
async def test_key_is_the_value_of_its_first_line(backend, lines):
    handler = Handler('async')
    async with client_for(app_for(backend, handler)) as client:
        first = await named('a', lambda: client.post('/orders', headers=raw(*lines)))
        same = await named('b', lambda: client.post('/orders', headers={'Idempotency-Key': 'first'}))
        other = await named('c', lambda: client.post('/orders', headers={'Idempotency-Key': 'second'}))
    assert first.headers['idempotency-key'] == 'first'
    assert statuses(first, same, other) == [(200, 'new'), (200, 'hit'), (200, 'new')]
    assert handler.calls == ['a', 'c']


@pytest.mark.asyncio
@pytest.mark.parametrize('required', [True, False])
@pytest.mark.parametrize('name', ['idempotency-key', 'Idempotency-Key'])
async def test_empty_first_key_line_counts_as_no_key(backend, required, name):
    # As request.headers.get gives the first line, an empty one counts as no key, as in 0.4.0 with lowercase names.
    handler = Handler('async')
    lines = [(name, ''), ('idempotency-key', 'k-1')]
    async with client_for(app_for(backend, handler, required=required)) as client:
        first = await named('a', lambda: client.post('/orders', headers=raw(*lines)))
        second = await named('b', lambda: client.post('/orders', headers=raw(*lines)))
    if required:
        assert statuses(first, second) == [(400, None), (400, None)]
        assert handler.calls == []
    else:
        assert statuses(first, second) == [(200, None), (200, None)]
        assert handler.calls == ['a', 'b']


# ------------------------------------------------------------------------------------------------ the signature


@pytest.mark.asyncio
@KINDS
@pytest.mark.parametrize(
    ('name', 'options'),
    [('Authorization', {}), ('COOKIE', {}), ('X-Api-Key', {'signature_headers': ('X-API-KEY',)})],
    ids=['authorization', 'cookie', 'custom'],
)
async def test_credentials_whose_name_is_not_lowercase_are_in_the_signature(backend, kind, name, options):
    handler = Handler(kind)
    key = ('idempotency-key', 'k-1')
    async with client_for(app_for(backend, handler, **options)) as client:
        alice = await named('alice', lambda: client.post('/orders', headers=raw(key, (name, 'alice'))))
        bob = await named('bob', lambda: client.post('/orders', headers=raw(key, (name, 'bob'))))
        retry = await named('retry', lambda: client.post('/orders', headers=raw(key, (name.lower(), 'alice'))))
    assert statuses(alice, bob, retry) == [(200, 'new'), (422, None), (200, 'hit')]
    assert retry.json() == {'ran': 'alice'}
    assert handler.calls == ['alice']


@pytest.mark.asyncio
async def test_signature_has_the_value_of_each_line_of_a_header_in_their_order(backend):
    handler = Handler('async')
    key = ('idempotency-key', 'k-1')
    async with client_for(app_for(backend, handler)) as client:

        async def send(*lines: tuple[str, str]) -> Any:
            return await client.post('/orders', headers=raw(key, *lines))

        first = await send(('Authorization', 'a'), ('authorization', 'b'))
        same = await send(('authorization', 'a'), ('AUTHORIZATION', 'b'))
        swapped = await send(('authorization', 'b'), ('Authorization', 'a'))
        first_only = await send(('authorization', 'a'))
        second_only = await send(('Authorization', 'b'))
    assert statuses(first, same) == [(200, 'new'), (200, 'hit')]
    assert [response.status_code for response in (swapped, first_only, second_only)] == [422, 422, 422]
    assert len(handler.calls) == 1


@pytest.mark.parametrize(
    'lines',
    [
        [(b'Authorization', b'Bearer a'), (b'COOKIE', b'a=1'), (b'cookie', b'b=2')],
        [(b'cookie', b'b=2'), (b'Authorization', b''), (b'Cookie', b'a=1'), (b'X-Other', b'x')],
    ],
)
def test_signature_does_not_depend_on_the_case_of_header_names(lines):
    lowercase = [(name.lower(), value) for name, value in lines]
    assert decorator_module.hash_request(request_with(lines), b'{}') == decorator_module.hash_request(
        request_with(lowercase), b'{}'
    )


def test_every_header_line_that_request_headers_finds_is_found_as_it_finds_it():
    # Lines that do not keep to ASGI: one whose name is not bytes but equal to them, one that is not bytes at all.
    lines = [
        (b'authorization', b'a'),
        (bytearray(b'authorization'), b'b'),
        ('authorization', 'c'),
        (b'Authorization', b'd'),
        (b'x-other', b'e'),
    ]
    request = request_with(lines)
    assert request.headers.getlist('authorization') == ['a', 'b']
    assert decorator_module._header_values(request, 'Authorization') == ['a', 'b', 'd']
    assert decorator_module._header_values(request, 'idempotency-key') == []


# ------------------------------------------------------------------------------------------------ 0.4.0's keys


async def tenant_scope(request: Request) -> str:
    return 'tenant-v1:acme'


# Requests whose header names are all lowercase, and the storage key and the signature that idemptx 0.4.0 gave each,
# computed with idemptx 0.4.0 through the same app: processes of 0.4.0 and of this version must share locks and stored
# responses for them. (id, @idempotent options, header lines, query string, body, storage key, signature)
COMPATIBLE_REQUESTS = [
    (
        'default-credentials',
        {},
        [('idempotency-key', 'k-1'), ('authorization', 'Bearer t'), ('cookie', 'a=1'), ('cookie', 'b=2')],
        'b=2&a=1&a=0',
        b'{"amount":1999}',
        '5ce9c1e95befedb94e6020c6e0fdb530d205f2bcfd9732145f33d9ce93216b03',
        'ee30f8fb844dc9556254202538cbe5bed67580b4bc4fb2fa2e853bd184479883',
    ),
    (
        'repeated-key-lines',
        {},
        [('idempotency-key', 'first'), ('authorization', 'Bearer t'), ('idempotency-key', 'second')],
        '',
        b'',
        'a5256b7c84378f56467fdf108fdcceb00bcc20c1dd2be598f08dde758ca00bde',
        '3f480d2bafcc54b890aec158be9ece140870a436f142ab04a56e4b97afb133cd',
    ),
    (
        'empty-values',
        {},
        [('idempotency-key', 'k-2'), ('authorization', ''), ('cookie', '')],
        '',
        b'{}',
        '9094a208317b3a860b27dbb0e6034db71681aff7e7a98c12394a5832b6d342eb',
        '2e7fa9b3ad1e84becb61b76e05020d3c4b0fbf0e4bef94a9ab5ca4dd31b697dc',
    ),
    (
        'no-credentials',
        {},
        [('idempotency-key', 'k-3')],
        '',
        b'',
        '6b8ce1577e07398b60d2980e85848921c83212216b8c03f4a5a0a049e1f21fc7',
        '7948f39da3c72fc397f1decd554a52f7cbc6f528fed5ac8a07bd4ca1d029ea54',
    ),
    (
        'custom-signature-headers',
        {'signature_headers': ('X-Tenant', 'authorization', 'x-tenant', 'Cookie')},
        [('idempotency-key', 'clé-1'), ('x-tenant', 'acme'), ('authorization', 'Bearer t'), ('x-tenant', 'café')],
        'x=1',
        b'\x00\xff',
        '76d8855f92848b5919f84ea5c81bf6e9ad7311b09e7a7a56e49be1f5100ec768',
        '5441760e74c2c8f221204aec9bad8dbab575d3f919cac6a9617ce0c3e148c159',
    ),
    (
        'no-signature-headers',
        {'signature_headers': ()},
        [('idempotency-key', 'k-4'), ('authorization', 'Bearer t')],
        '',
        b'{}',
        '62dd5015feea5d480b499f4dfa81ab068c64d6eb94abef6aff08deab9ec3183a',
        '7270a172b8630eedb6df87f2a062b13b3b2680bcd3d2f671a744d62e8582334d',
    ),
    (
        'key-scope',
        {'key_scope': tenant_scope},
        [('idempotency-key', 'k-5'), ('authorization', 'Bearer t')],
        '',
        b'{}',
        '909efc8e1c2cbfa0dbb95eab54dfd7bd0306502d08e7c64489c9eec419e008ec',
        '980ae21c09b035f6290bcbe89df7f1627664d974e256294532bd66553849b357',
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('options', 'lines', 'query', 'body', 'storage_key', 'signature'),
    [pytest.param(*case[1:], id=case[0]) for case in COMPATIBLE_REQUESTS],
)
async def test_request_with_lowercase_header_names_gets_the_storage_key_and_signature_of_0_4_0(
    backend, options, lines, query, body, storage_key, signature
):
    calls = spy_on(backend)
    handler = Handler('async')
    async with client_for(app_for(backend, handler, **options)) as client:
        response = await client.post(f'/orders?{query}', content=body, headers=raw(*lines))
    assert statuses(response) == [(200, 'new')]
    assert response.headers['x-idempotency-signature'] == signature
    assert {key for _, key in calls} == {storage_key}
