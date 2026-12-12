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

Currently, only `JSONResponse` is supported for caching.

If your endpoint uses `response_model`, the return value is typically a Pydantic model, which FastAPI wraps *after* the decorator has executed. This means the idempotency decorator cannot cache the final serialized response or set headers reliably in this case.

To enable caching, please return a `JSONResponse` explicitly from your endpoint.

Support for `response_model` and automatic response wrapping may be added in a future version.

---

## 📄 License

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
