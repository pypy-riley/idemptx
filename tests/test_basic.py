import functools
from typing import Any

import pytest
from fastapi import Depends, FastAPI, Request
from httpx import ASGITransport, AsyncClient
from idemptx import coalesce, idempotent
from idemptx.backend import InMemoryBackend

PLACEHOLDER = getattr(functools, 'Placeholder', None)


@pytest.mark.asyncio
@pytest.mark.parametrize('headers', [{'Idempotency-Key': 'abc123'}])
async def test_basic_idempotency(backend, sync_client, async_client, headers):
    payload = {'message': 'hello'}

    if async_client:
        resp1 = await async_client.post('/echo', json=payload, headers=headers)
        resp2 = await async_client.post('/echo', json=payload, headers=headers)
    else:
        resp1 = sync_client.post('/echo', json=payload, headers=headers)
        resp2 = sync_client.post('/echo', json=payload, headers=headers)

    assert resp1.status_code == 200
    assert resp1.json() == {'echo': payload}
    assert resp2.status_code == 200
    assert resp2.json() == {'echo': payload}


@pytest.mark.asyncio
async def test_missing_idempotency_key(backend, sync_client, async_client):
    payload = {'message': 'no key'}

    if async_client:
        resp = await async_client.post('/echo', json=payload)
    else:
        resp = sync_client.post('/echo', json=payload)

    assert resp.status_code == 400
    assert resp.json()['detail'] == 'Missing Idempotency-Key'


@pytest.mark.asyncio
async def test_same_key_different_payload_raises_conflict(backend, sync_client, async_client):
    headers = {'Idempotency-Key': 'same-key'}
    payload1 = {'x': 1}
    payload2 = {'x': 999}

    if async_client:
        resp1 = await async_client.post('/echo', json=payload1, headers=headers)
        resp2 = await async_client.post('/echo', json=payload2, headers=headers)
    else:
        resp1 = sync_client.post('/echo', json=payload1, headers=headers)
        resp2 = sync_client.post('/echo', json=payload2, headers=headers)

    assert resp1.status_code == 200
    assert resp2.status_code == 422
    assert 'does not match' in resp2.json()['detail']


@pytest.mark.asyncio
@pytest.mark.skipif(PLACEHOLDER is None, reason='functools.Placeholder needs Python 3.14')
@pytest.mark.parametrize(
    ('decorate', 'headers'),
    [(idempotent(InMemoryBackend()), {'Idempotency-Key': 'k'}), (coalesce(), {})],
    ids=['idempotent', 'coalesce'],
)
async def test_placeholder_of_functools_reaches_a_def_endpoint_as_any_other_value(decorate, headers):
    # To functools.partial it is an instruction, not a value.
    app = FastAPI()

    def dependency() -> Any:
        return PLACEHOLDER

    @app.get('/value')
    @decorate
    def endpoint(request: Request, value: Any = Depends(dependency)) -> dict[str, bool]:
        return {'as it was': value is PLACEHOLDER}

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/value', headers=headers)

    assert (response.status_code, response.json()) == (200, {'as it was': True})
