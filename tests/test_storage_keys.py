"""
The keys idemptx 0.3.0 stores requests under, pinned byte for byte.

A deployment that upgrades must find the responses and locks that 0.3.0 stored: a different key for the same request
would run its endpoint again. The digests and the Redis key names below were computed with idemptx 0.3.0, and the
record in LEGACY_V2_RECORD was stored by idemptx 0.3.0's RedisBackend. Without key_scope, whether left out or passed as
None, idemptx must keep using exactly these keys.
"""

import asyncio
import hashlib
import inspect
import json
from collections import Counter

import fakeredis
import pytest
from fastapi import FastAPI, Request, Response
from httpx import ASGITransport, AsyncClient
from idemptx import decorator as decorator_module
from idemptx import idempotent, install_exception_handlers
from idemptx.backend import AsyncRedisBackend, RedisBackend

STEP_TIMEOUT = 5

# (method, path, Idempotency-Key, the bytes 0.3.0 hashed, the SHA-256 digest 0.3.0 passed to the backend)
LEGACY_KEYS = [
    (
        'POST',
        '/orders',
        'k',
        b'["POST", "/orders", "k"]',
        'a02509e626379646f81a6a070ec50043efbe68d7fa9e2205c0b0b177a2892c74',
    ),
    (
        'post',
        '/orders',
        '6f1c1d6e-0b1a-4b9e-8d3e-4b8f0b7f9e2a',
        b'["POST", "/orders", "6f1c1d6e-0b1a-4b9e-8d3e-4b8f0b7f9e2a"]',
        '4abc6891ee180b11764382f91e8934edef23207da8f079450352b71420245ba1',
    ),
    (
        'PUT',
        '/tenants/acme/orders/1',
        'key with spaces, "quotes" and \\ backslash',
        b'["PUT", "/tenants/acme/orders/1", "key with spaces, \\"quotes\\" and \\\\ backslash"]',
        '478942684bbd0a6649118a4aff03d78ac498f60d2f32360ba013900832a8e85b',
    ),
    (
        'PATCH',
        '/ünïcödé',
        '鍵-🔑',
        b'["PATCH", "/\\u00fcn\\u00efc\\u00f6d\\u00e9", "\\u9375-\\ud83d\\udd11"]',
        '1b0619aa85b890d1c23d9e12ff6267743cc8263b39afbb840297716b8b888338',
    ),
    (
        'DELETE',
        '/a',
        'a", "b',
        b'["DELETE", "/a", "a\\", \\"b"]',
        '21be316b5b1d16e501a8c568d2870301f2bd7ad4475ad48925a27b8da97ac6de',
    ),
    (
        'POST',
        '/payments',
        '["user-v1:42"]',
        b'["POST", "/payments", "[\\"user-v1:42\\"]"]',
        '72426c766d100f706864435ae4f42d53fd28f97fd8e8d4497450942c1651cdcf',
    ),
]
# The ones a client can send over HTTP: an upper-case method and an ASCII Idempotency-Key.
SENDABLE_KEYS = [case for case in LEGACY_KEYS if case[0].isupper() and case[2].isascii()]

# A response that idemptx 0.3.0 stored with RedisBackend for POST /orders with the body and headers below: the raw
# value of its Redis key, and the body of the response.
LEGACY_V2_REQUEST_BODY = b'{"amount":1999}'
LEGACY_V2_REQUEST_HEADERS = {
    'Idempotency-Key': 'legacy-v2-record',
    'Content-Type': 'application/json',
    'Authorization': 'Bearer t',
}
LEGACY_V2_DIGEST = '8d370e086353d7cbe6179a1cc20e03df3f20f25e57e190aba59596b71f9c5c9f'
LEGACY_V2_REDIS_KEY = f'idempotency:cache:{{{LEGACY_V2_DIGEST}}}'
LEGACY_V2_RECORD = (
    '{"version": 2, "status_code": 201, "media_type": "application/json", "headers": [["content-type", '
    '"application/json"], ["x-order", "o-1"], ["idempotency-key", "legacy-v2-record"], ["x-idempotency-signature", '
    '"634001caac3ed78e3de5d34a808ec1588b4eb8407b1507a2f8d3dbc855b2e73d"]], "body": '
    '"eyJvcmRlcl9pZCI6Im8tMSIsImNoYXJnZWQiOjE5OTl9", "request_signature": '
    '"634001caac3ed78e3de5d34a808ec1588b4eb8407b1507a2f8d3dbc855b2e73d"}'
)
LEGACY_V2_BODY = b'{"order_id":"o-1","charged":1999}'

# @idempotent options that must leave the keys as they were in 0.3.0.
UNSCOPED_OPTIONS = pytest.mark.parametrize('options', [{}, {'key_scope': None}], ids=['no-key-scope', 'key-scope-none'])
BACKEND_METHODS = ('get', 'acquire_lock', 'release_lock', 'refresh_lock', 'commit_result')


def spy_on(storage) -> list[tuple[str, str]]:
    """Records (method, key) for every call idemptx makes to `storage`, keeping each method sync or async."""
    calls: list[tuple[str, str]] = []
    for name in BACKEND_METHODS:
        method = getattr(storage, name)
        if inspect.iscoroutinefunction(method):

            async def recorded(key, *args, _name=name, _method=method, **kwargs):
                calls.append((_name, key))
                return await _method(key, *args, **kwargs)

        else:

            def recorded(key, *args, _name=name, _method=method, **kwargs):
                calls.append((_name, key))
                return _method(key, *args, **kwargs)

        setattr(storage, name, recorded)
    return calls


def client_for(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url='http://test')


def raw_redis_client(storage):
    return getattr(storage, 'redis', None)


async def resolve(result):
    if inspect.isawaitable(result):
        return await result
    return result


@pytest.mark.parametrize(('method', 'path', 'key', 'material', 'digest'), LEGACY_KEYS)
def test_storage_key_is_the_one_of_0_3_0(method, path, key, material, digest):
    assert json.dumps([method.upper(), path, key]).encode() == material
    assert hashlib.sha256(material).hexdigest() == digest
    assert decorator_module._storage_key(method, path, key) == digest


@pytest.mark.parametrize(('method', 'path', 'key', 'material', 'digest'), LEGACY_KEYS)
def test_redis_key_names_are_the_ones_of_0_3_0(method, path, key, material, digest):
    storage = RedisBackend(fakeredis.FakeRedis())

    assert storage._key(decorator_module._storage_key(method, path, key)) == f'idempotency:cache:{{{digest}}}'
    assert storage._lock_key(decorator_module._storage_key(method, path, key)) == f'idempotency:lock:{{{digest}}}'


@pytest.mark.asyncio
@UNSCOPED_OPTIONS
@pytest.mark.parametrize(('method', 'path', 'key', 'material', 'digest'), SENDABLE_KEYS)
async def test_every_backend_call_of_a_request_uses_the_key_of_0_3_0(
    backend, method, path, key, material, digest, options
):
    calls = spy_on(backend)
    app = FastAPI()

    @app.api_route(path, methods=[method])
    @idempotent(backend, **options)
    async def endpoint(request: Request):
        return {'ok': True}

    async with client_for(app) as http:
        first = await http.request(method, path, headers={'Idempotency-Key': key})
        second = await http.request(method, path, headers={'Idempotency-Key': key})

    assert (first.headers['X-Idempotency-Status'], second.headers['X-Idempotency-Status']) == ('new', 'hit')
    assert {name for name, _ in calls} == {'get', 'acquire_lock', 'refresh_lock', 'commit_result'}
    assert {called_key for _, called_key in calls} == {digest}


@pytest.mark.asyncio
@UNSCOPED_OPTIONS
@pytest.mark.parametrize('kind', ['sync', 'async'])
async def test_redis_key_names_written_are_the_ones_of_0_3_0(kind, options):
    method, path, key, _, digest = SENDABLE_KEYS[0]
    if kind == 'sync':
        client = fakeredis.FakeRedis(decode_responses=True)
        storage = RedisBackend(client)
    else:
        client = fakeredis.aioredis.FakeRedis(decode_responses=True)
        storage = AsyncRedisBackend(client)
    entered, release = asyncio.Event(), asyncio.Event()
    app = FastAPI()

    @app.api_route(path, methods=[method])
    @idempotent(storage, **options)
    async def endpoint(request: Request):
        entered.set()
        await asyncio.wait_for(release.wait(), STEP_TIMEOUT)
        return {'ok': True}

    async with client_for(app) as http:
        task = asyncio.create_task(http.request(method, path, headers={'Idempotency-Key': key}))
        await asyncio.wait_for(entered.wait(), STEP_TIMEOUT)
        keys_while_running = set(await resolve(client.keys('*')))
        release.set()
        await task
    keys_after = set(await resolve(client.keys('*')))

    assert keys_while_running == {f'idempotency:lock:{{{digest}}}'}
    assert keys_after == {f'idempotency:cache:{{{digest}}}'}


@pytest.mark.asyncio
@UNSCOPED_OPTIONS
async def test_response_stored_by_0_3_0_is_replayed(backend, options):
    runs = Counter()
    app = FastAPI()
    install_exception_handlers(app)

    @app.post('/orders', status_code=201)
    @idempotent(backend, **options)
    async def create_order(request: Request, response: Response):
        runs['create_order'] += 1
        response.headers['X-Order'] = 'o-2'
        return {'order_id': 'o-2', 'charged': 1999}

    client = raw_redis_client(backend)
    if client is None:
        assert await resolve(
            backend.commit_result(LEGACY_V2_DIGEST, json.loads(LEGACY_V2_RECORD), ttl=60, token='0.3.0')
        )
    else:
        # The raw value 0.3.0 wrote, under the Redis key 0.3.0 used (with this test's prefix, for a real Redis).
        await resolve(client.set(LEGACY_V2_REDIS_KEY.replace('idempotency:', backend.prefix, 1), LEGACY_V2_RECORD))

    async with client_for(app) as http:
        replayed = await http.post('/orders', content=LEGACY_V2_REQUEST_BODY, headers=LEGACY_V2_REQUEST_HEADERS)

    assert runs['create_order'] == 0
    assert replayed.status_code == 201
    assert replayed.content == LEGACY_V2_BODY
    assert replayed.headers['X-Order'] == 'o-1'
    assert replayed.headers['X-Idempotency-Status'] == 'hit'
    assert replayed.headers['Idempotency-Key'] == 'legacy-v2-record'
