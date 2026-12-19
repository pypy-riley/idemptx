import asyncio

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from idemptx import (
    ConflictRequestException,
    IdempotencyConflictException,
    IdempotencyException,
    MissingKeyException,
    RequestInProgressException,
    idempotent,
    install_exception_handlers,
)

from tests.helpers import STEP_TIMEOUT, response_to


def make_app(backend, release: asyncio.Event | None = None, entered: asyncio.Event | None = None) -> FastAPI:
    """An app that relies on install_exception_handlers only: no handler is registered by hand."""
    app = FastAPI()
    install_exception_handlers(app)

    @app.post('/orders')
    @idempotent(storage_backend=backend)
    async def create_order(request: Request):
        if entered is not None:
            entered.set()
        if release is not None:
            await release.wait()
        return JSONResponse(content={'order': await request.json()})

    return app


def make_client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url='http://test')


@pytest.mark.asyncio
async def test_missing_key_returns_400(backend):
    async with make_client(make_app(backend)) as client:
        resp = await client.post('/orders', json={'item': 1})

    assert resp.status_code == 400
    assert resp.json() == {'detail': 'Missing Idempotency-Key'}


@pytest.mark.asyncio
async def test_payload_mismatch_returns_422(backend):
    headers = {'Idempotency-Key': 'mismatch'}

    async with make_client(make_app(backend)) as client:
        first = await client.post('/orders', json={'item': 1}, headers=headers)
        second = await client.post('/orders', json={'item': 2}, headers=headers)

    assert first.status_code == 200
    assert second.status_code == 422
    assert second.json() == {'detail': 'Request payload does not match previous Idempotency-Key usage.'}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('detail', 'default_retry_after'),
    [
        pytest.param(None, None, id='None'),
        pytest.param('Order is still running.', None, id='Order is still running.'),
        pytest.param(None, 7, id='default-retry-after-7'),
    ],
)
async def test_request_in_progress_returns_409_with_retry_after(backend, monkeypatch, detail, default_retry_after):
    if detail is not None:
        monkeypatch.setattr(RequestInProgressException, 'default_detail', detail)
    if default_retry_after is not None:
        monkeypatch.setattr(RequestInProgressException, 'default_retry_after', default_retry_after)
    headers = {'Idempotency-Key': 'in-progress'}
    entered = asyncio.Event()
    release = asyncio.Event()

    async with make_client(make_app(backend, release=release, entered=entered)) as client:
        first = asyncio.create_task(client.post('/orders', json={'item': 1}, headers=headers))
        await asyncio.wait_for(entered.wait(), timeout=5)

        try:
            second = await response_to(client.post('/orders', json={'item': 1}, headers=headers))
        finally:
            release.set()
        first_resp = await response_to(first)

    assert second.status_code == 409
    assert second.headers['Retry-After'] == ('1' if default_retry_after is None else str(default_retry_after))
    assert second.json() == {'detail': detail or 'Request is being processed. Try again later.'}
    assert first_resp.status_code == 200


@pytest.mark.asyncio
async def test_retry_after_given_to_the_exception_takes_precedence_over_the_default(monkeypatch):
    monkeypatch.setattr(RequestInProgressException, 'default_retry_after', 7)
    app = FastAPI()
    install_exception_handlers(app)

    @app.post('/given')
    async def given():
        raise RequestInProgressException(retry_after=30)

    @app.post('/default')
    async def default():
        raise RequestInProgressException()

    async with make_client(app) as client, asyncio.timeout(STEP_TIMEOUT):
        responses = [await client.post('/given'), await client.post('/default')]

    assert [(response.status_code, response.headers['Retry-After']) for response in responses] == [
        (409, '30'),
        (409, '7'),
    ]


@pytest.mark.asyncio
async def test_default_detail_of_each_class_is_what_the_decorator_answers_with(backend, monkeypatch):
    monkeypatch.setattr(MissingKeyException, 'default_detail', 'Send an Idempotency-Key header.')
    monkeypatch.setattr(ConflictRequestException, 'default_detail', 'This key was used for another request.')
    headers = {'Idempotency-Key': 'changed-detail'}

    async with make_client(make_app(backend)) as client:
        missing = await client.post('/orders', json={'item': 1})
        await client.post('/orders', json={'item': 1}, headers=headers)
        mismatch = await client.post('/orders', json={'item': 2}, headers=headers)

    assert (missing.status_code, missing.json()) == (400, {'detail': 'Send an Idempotency-Key header.'})
    assert (mismatch.status_code, mismatch.json()) == (422, {'detail': 'This key was used for another request.'})


@pytest.mark.asyncio
async def test_handler_registered_for_subclass_takes_precedence(backend):
    app = make_app(backend)

    @app.exception_handler(MissingKeyException)
    async def handle_missing_key(request: Request, exc: MissingKeyException):
        return JSONResponse(status_code=428, content={'error': 'send an Idempotency-Key'})

    async with make_client(app) as client:
        resp = await client.post('/orders', json={'item': 1})

    assert resp.status_code == 428
    assert resp.json() == {'error': 'send an Idempotency-Key'}


@pytest.mark.parametrize(
    ('exc', 'status_code', 'headers'),
    [
        (IdempotencyException(), 500, {}),
        (MissingKeyException(), 400, {}),
        (IdempotencyConflictException(), 409, {}),
        (ConflictRequestException(), 422, {}),
        (RequestInProgressException(), 409, {'Retry-After': '1'}),
        (RequestInProgressException(retry_after=30), 409, {'Retry-After': '30'}),
    ],
)
def test_exception_status_codes_and_headers(exc, status_code, headers):
    assert exc.status_code == status_code
    assert exc.headers == headers
    assert str(exc) == exc.detail


def test_custom_detail_is_kept():
    exc = MissingKeyException('custom message')

    assert exc.detail == 'custom message'
    assert str(exc) == 'custom message'
