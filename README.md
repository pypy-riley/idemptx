# 🧹 idemptx

[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

> A minimal, pluggable idempotency decorator for FastAPI, designed for payment and retry-safe APIs.

Supports Redis as backend for deduplication, distributed locking, and response caching.

---

## ✨ Features

- ✅ Supports `Idempotency-Key` header out of the box
- 🔒 Redis-backed lock to prevent double execution
- ⚡️ Sync & Async backends with auto-detection
- 🧠 Request signature validation (method + URL + headers + body)
- ⏳ Configurable `wait_timeout` behavior
- 🔁 Response replay from cache (with headers)
- 🔢 In-memory backend for testing/local use

---

## 📦 Installation

```bash
pip install idemptx
```

Requires Python 3.10+.

---

## 🚀 Quick Start

```python
import redis
from fastapi import FastAPI, Request
from idemptx import idempotent, install_exception_handlers
from idemptx.backend import RedisBackend

app = FastAPI()
install_exception_handlers(app)  # turn idempotency errors into 400/409/422 responses instead of 500
client = redis.Redis(host='localhost', port=6379, db=0)
redis_backend = RedisBackend(client)

@app.post('/orders')
@idempotent(storage_backend=redis_backend)
async def create_order(request: Request):
    return {'status': 'created'}
```

> ⚠️ You must include `request: Request` in your endpoint parameters!

---

## 🚦 Error Responses

`@idempotent` reports problems by raising exceptions. `install_exception_handlers(app)` registers a handler that
answers them with the status codes recommended by the IETF draft
[The Idempotency-Key HTTP Header Field](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/).
Without it, FastAPI treats them as unhandled errors and the client gets a `500 Internal Server Error`.

| Situation                                              | Exception                    | Status | Extra headers    |
|--------------------------------------------------------|------------------------------|--------|------------------|
| `Idempotency-Key` header missing (and `required=True`) | `MissingKeyException`        | `400`  |                  |
| Key reused with a different request                    | `ConflictRequestException`   | `422`  |                  |
| Key still being processed by another request           | `RequestInProgressException` | `409`  | `Retry-After: 1` |

The body has FastAPI's usual error shape, e.g. `{"detail": "Missing Idempotency-Key"}`. Every exception also exposes
`status_code`, `detail` and `headers`, so you can build your own response from them.

> ⚠️ Behavior change: a reused key with a different request is now a **422**. Earlier versions shipped no handler, and
> this project's own tests mapped it to 409. To keep 409, register your own handler for `ConflictRequestException`.

A handler you register yourself for one of these exceptions takes precedence over the one from
`install_exception_handlers`. To change the `Retry-After` value, set `RequestInProgressException.default_retry_after`
(in seconds).

---

## 🔧 Advanced Usage

```python
@idempotent(
    storage_backend=redis_backend,
    key_ttl=60,
    wait_timeout=3.0,
    validate_signature=True,
)
```

- `key_ttl` (default `300`): Seconds a completed response stays cached for replay. The same value is the lifetime of
  the lock taken while the first request runs, so the lock expires on its own if that request never releases it.
  Keep it longer than your slowest request: once the lock expires, a retry with the same key runs the endpoint again.
- `wait_timeout` (default `0`): When another request holds the lock for the same key, wait up to this many seconds for
  its cached response to appear (checked every 0.1 s). `0` answers immediately with `RequestInProgressException`
  (409), and so does a wait that ends without a cached response, for example because the first request failed.
- `validate_signature` (default `True`): Compare a hash of the request (method + URL + headers + body) with the one
  stored for the key, and raise `ConflictRequestException` (422) when they differ. With `False`, any request that
  reuses a key gets the cached response.
- `required` (default `True`): With `False`, a request without an `Idempotency-Key` header runs the endpoint
  normally, with no lock and no caching, instead of raising `MissingKeyException` (400).

### Storage failures

This is what currently happens when the storage backend raises (e.g. Redis is unreachable):

- If reading the cache or taking the lock fails, the exception propagates (a `500`) and the endpoint does not run.
- If storing the response fails, the error is logged and the client still gets the response with
  `X-Idempotency-Status: new`, but nothing is cached: a retry with the same key runs the endpoint again.
- If releasing the lock fails, the exception propagates (a `500`) even though the endpoint already ran, and the
  lock stays until `key_ttl` expires.

---

## 🔀 Async Redis Backend

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

---

## 🔖 In-memory Backend (for testing only)

```python
from idemptx.backend import InMemoryBackend

backend = InMemoryBackend()

@app.post('/example')
@idempotent(storage_backend=backend)
async def create_something(request: Request):
    return {'ok': True}
```

> Note: Not suitable for multi-process or production environments.

---

## 🔐 Response Headers

| Header                    | Description                            |
|---------------------------|----------------------------------------|
| `Idempotency-Key`         | Echoed back to client                  |
| `X-Idempotency-Signature` | Hash of request for conflict detection |
| `X-Idempotency-Status`    | `"hit"` or `"new"`                     |

---

## ❗️Limitations

- **Request parameter**: the endpoint needs a parameter annotated as `Request`; its name does not matter. Both `async def` and plain `def` endpoints are supported (plain functions run in the threadpool, as in FastAPI).
- **Return values**: a `Response` you return is cached as is. Any other value (dict, list, Pydantic model) is serialized by the decorator the way FastAPI would, using the route's `response_model` (with its `response_model_include` / `exclude` / `by_alias` / `exclude_*` options), `response_class` and `status_code`. Status code, headers and cookies set on FastAPI's temporary `Response`, by the endpoint (`response: Response`) or by its dependencies, are applied exactly as FastAPI does, and a 5xx set there is not cached. To get that response even when the endpoint does not declare it, the decorator adds a hidden keyword-only parameter (`_idemptx_response`, with a numeric suffix if the endpoint already has a parameter of that name) to the signature FastAPI inspects; it does not appear in the OpenAPI schema. As in FastAPI, changes made to that temporary response are ignored when the endpoint returns a `Response` itself. If the decorated function is called outside its own route, the value is rendered as plain JSON.
- **What is replayed**: the exact body bytes, status code and headers (repeated headers such as several `Set-Cookie` included). `StreamingResponse` and `FileResponse` are never cached: they are passed through and a warning is logged once per endpoint, so retries run the endpoint again. Raised exceptions (e.g. `HTTPException`) are not cached either.
- **Status codes**: 5xx responses are not cached by default, so a retry runs again. Use `cache_status_codes` to choose what is cached, e.g. `cache_status_codes=range(200, 300)` or `range(100, 600)` to cache everything.
- **Request signature**: the method, path, query parameters (sorted by name), the raw body and the headers listed in `signature_headers` (default: `('authorization', 'cookie')`). Other headers (`User-Agent`, tracing IDs, ...) may change between retries. With `validate_signature=False` no signature is computed and `X-Idempotency-Signature` is not sent.
- **Isolation between users**: the cache key is only the path and the `Idempotency-Key`; it does not include the user. What keeps one user from getting another user's cached response (body and `Set-Cookie` included, replayed as is) when both send the same key is the signature check, which only works if the credentials are in `signature_headers`:
  - `Cookie` is in the default so that cookie-based sessions are isolated the same way as `Authorization`: another user reusing the key gets `ConflictRequestException` instead of the first user's response.
  - The cost: a retry whose `Cookie` header changed (for example because the first response set a new cookie, or a tracking cookie changed) also gets `ConflictRequestException`. You can narrow the list, e.g. `signature_headers=('authorization',)`, but then you must make sure an `Idempotency-Key` is never shared between users (e.g. clients generate random keys and do not reuse them).
  - If clients authenticate with another header (an API key, a tenant header, ...), add it to `signature_headers`. An empty list or `validate_signature=False` gives no isolation at all.
  - Complete isolation, independent of the signature, needs the cache key to be scoped per user or tenant, which is planned as a separate feature.
- **Upgrading from 0.2.x**: cache entries written by older versions are still replayed when `validate_signature=False`; with signature validation they no longer match and raise `ConflictRequestException` until they expire (`key_ttl`).

---

## 📄 License

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
