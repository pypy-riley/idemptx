**English** | [繁體中文](https://github.com/pypy-riley/idemptx/blob/main/README.zh-TW.md) | [简体中文](https://github.com/pypy-riley/idemptx/blob/main/README.zh-CN.md) | [Español](https://github.com/pypy-riley/idemptx/blob/main/README.es.md) | [日本語](https://github.com/pypy-riley/idemptx/blob/main/README.ja.md) | [한국어](https://github.com/pypy-riley/idemptx/blob/main/README.ko.md) | [Deutsch](https://github.com/pypy-riley/idemptx/blob/main/README.de.md)

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![Coverage](https://img.shields.io/codecov/c/github/pypy-riley/idemptx)](https://app.codecov.io/gh/pypy-riley/idemptx)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Downloads](https://img.shields.io/pepy/dt/idemptx?label=downloads)](https://pepy.tech/projects/idemptx)
[![Python versions](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)](https://github.com/pypy-riley/idemptx/blob/main/.github/workflows/ci.yml)
[![Typed](https://img.shields.io/badge/types-typed-blue)](https://peps.python.org/pep-0561/)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

> Idempotency keys and request coalescing for FastAPI: `@idempotent` replays the stored response of a write, such as
> a payment, to retries with the same `Idempotency-Key`, and `@coalesce` lets concurrent identical `GET` requests share
> one run of the endpoint.

Both take Redis as backend, on a server that runs Lua scripts: `@idempotent` keeps its locks and cached responses
there, and `@coalesce` uses it to coalesce across workers and pods. Without Redis, or when Redis fails, `@coalesce`
coalesces within each worker.

---

## ✨ Features

- ✅ Supports `Idempotency-Key` header out of the box
- 🤝 Optional `@coalesce` that lets concurrent identical `GET` requests without an `Idempotency-Key` share one run
  of the endpoint, within each worker or, through a Redis that runs Lua scripts, across workers and pods
- 🔒 Redis-backed lock to prevent double execution
- ⚡️ Sync & Async backends with auto-detection
- 🧠 Request signature validation (method + path + sorted query + body, plus the `Authorization` and `Cookie` headers
  by default)
- 👥 Optional `key_scope` that keeps the keys of different users or tenants apart
- ⏳ Configurable `wait_timeout` behavior
- 🔁 Exact response replay from cache (body bytes, status code and headers) for dicts, lists, Pydantic models,
  `response_model` routes and any non-streaming `Response`
- 🚫 5xx responses are not cached by default, so a retry can succeed after a transient error
- 🧵 Works with `async def` and plain `def` endpoints
- 🔢 In-memory backend for testing/local use

---

## 📦 Installation

```bash
pip install idemptx
```

Requires Python 3.11+ and FastAPI 0.130.0+ (and with it Pydantic 2), and installs redis-py `>=4.5.5,<9` and AnyIO
`>=4.10.0,<5`. See [Redis Compatibility](#-redis-compatibility) for the supported Redis servers and the client settings
that matter.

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

> ⚠️ Your endpoint needs a parameter annotated as `Request`. Any name works (e.g. `req: Request`).

Clients send an `Idempotency-Key` header with a new, random value for each operation, such as a UUID v4, and the same
key with the same request every time they retry that operation. See *Isolation between users* in
[Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md) for why the key must not be
predictable.

The client above is created with redis-py's defaults. In production, set its connect timeout, its read timeout and a
limit on its retries yourself: see [Redis Compatibility](#-redis-compatibility).

---

## 💡 Examples

[`examples/payments`](https://github.com/pypy-riley/idemptx/tree/main/examples/payments) is a payment API that runs with
Redis in Docker Compose, with the settings that the documentation recommends for payments. Start it with
`docker compose up --build`, then run its demo, `python3 client.py`: the demo retries a payment, reuses its key for a
different payment, retries a payment that is still in progress and sends one without a key, and prints each response and
how often each payment was charged. The example's README explains each response and each setting.

---

## 📚 Documentation

This README is an overview. The details are in the pages of
[`docs/`](https://github.com/pypy-riley/idemptx/blob/main/docs/README.md), which are in English only:

| Page | What it covers |
|---|---|
| [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md) | Every option of `@idempotent`, choosing `key_ttl`, the lock, storage failures, logging |
| [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md) | Keeping the keys of different users or tenants apart |
| [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md) | `@coalesce`: sharing one run between concurrent identical requests |
| [Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md) | Supported versions, ACL permissions, client timeouts and retries, memory and eviction |
| [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md) | What is cached and replayed, isolation between users, what the lock does not guarantee |

---

## 🚦 Error Responses

`@idempotent` reports problems by raising exceptions. `install_exception_handlers(app)` registers a handler that
answers them with the status codes recommended by the IETF draft
[The Idempotency-Key HTTP Header Field](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/).
Without it, FastAPI treats them as unhandled errors and the client gets a `500 Internal Server Error`.

| Situation                                                                 | Exception                    | Status | Extra headers    |
|---------------------------------------------------------------------------|------------------------------|--------|------------------|
| `Idempotency-Key` header missing (and `required=True`)                    | `MissingKeyException`        | `400`  |                  |
| Key reused with another request signature (and `validate_signature=True`) | `ConflictRequestException`   | `422`  |                  |
| Key still being processed by another request                              | `RequestInProgressException` | `409`  | `Retry-After: 1` |

The body has FastAPI's usual error shape, e.g. `{"detail": "Missing Idempotency-Key"}`. Every exception also exposes
`status_code`, `detail` and `headers`, so you can build your own response from them.

An `HTTPException` that `key_scope` raises reaches the client as it is. Any other exception it raises, or a value it
returns that is not a valid scope (a string that is not blank and can be encoded as UTF-8), makes the request fail with
a `RuntimeError`, a `500` whether the handler is installed or not: see
[Isolating keys per user or tenant (`key_scope`)](#isolating-keys-per-user-or-tenant-key_scope).

A request is compared with the response stored for its key, so a different request sent while the first one with
that key is still running gets `409` (or waits, with `wait_timeout`), not `422`. It gets `422` once the first response
is stored; if that response is not cached (see `cache_status_codes`), it runs as a new request instead.

> ⚠️ Behavior change in 0.3.0: a reused key with a different request is a **422**. 0.2.x shipped no handler, and
> this project's own tests mapped it to 409. To keep 409, register your own handler for `ConflictRequestException`.

A handler you register yourself for one of these exceptions takes precedence over the one from
`install_exception_handlers`. A handler for their base class, `IdempotencyException`, does so only if you register it
after calling `install_exception_handlers(app)`: registered before, it is replaced. To change the `Retry-After` value,
set `RequestInProgressException.default_retry_after` (in seconds).

---

## 🔧 Advanced Usage

```python
@idempotent(
    storage_backend=redis_backend,
    key_ttl=86400,
    required=True,
    wait_timeout=3.0,
    validate_signature=True,
    signature_headers=('authorization', 'cookie', 'x-api-key'),
    cache_status_codes=range(200, 500),
    lock_ttl=30,
    on_cache_error='hold_lock',
    key_scope=user_scope,
)
```

The example lists every option in the order of `idempotent()`'s parameters. The last one, `key_scope`, can only be
passed by name; `user_scope` stands for a function such as the one in
[Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md).

`storage_backend` is required. The other options, each with its default (the example above sets some of them to other
values):

| Option | Default | What it controls |
|---|---|---|
| `key_ttl` | `3600` | The time to live of a cached response, in seconds. |
| `required` | `True` | Whether a request must have an `Idempotency-Key`. With `False`, `@idempotent` takes no lock and caches no response for a request without one. |
| `wait_timeout` | `0` | How long a request waits, at most, for another request that holds the lock for its key, in seconds. `0` does not wait. |
| `validate_signature` | `True` | Whether a hash of the request (its method, path, query parameters, body and `signature_headers`) is compared with the one stored for its key. |
| `signature_headers` | `('authorization', 'cookie')` | The request headers that the hash includes. |
| `cache_status_codes` | `range(100, 500)` | The status codes whose responses are eligible for caching. The default excludes 5xx. |
| `lock_ttl` | `30` | The lifetime of the lock that a request holds on its key, in seconds. The request tries to refresh it, so the endpoint may run longer than `lock_ttl`. |
| `on_cache_error` | `'hold_lock'` | What a request does with its lock when storing its response was not confirmed: `'hold_lock'` tries to keep it until `lock_ttl` expires, `'release_lock'` tries to release it at once. |
| `key_scope` | `None` | A function that returns the scope of a request, such as the ID of the authenticated user or tenant. With `None`, requests have no scope. |

[Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md) describes each option in full.

### Choosing `key_ttl`

`key_ttl` is the time to live of a cached response. A request that reuses the `Idempotency-Key` once the response is no
longer cached may run the endpoint again, so choose a `key_ttl` longer than the time within which your clients may send
a request again. The default is 1 hour; for operations that must not run twice, such as payments and orders, 24 hours is
recommended.
[Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl) gives the
reasons, and estimates the Redis memory that a `key_ttl` takes.

### Isolating keys per user or tenant (`key_scope`)

Without `key_scope`, requests with the same method, path and `Idempotency-Key` share one lock and one cached response,
whoever sends them. `key_scope` takes a function that returns the scope of a request, a string such as `user-v1:<id>`
for the authenticated user: requests with different scopes never share a lock or a cached response.

- **Return an authenticated, stable identity.** Derive the scope from what your authentication verified, never from
  something that the client can set as it likes, and use an ID that is the same for every retry and is never given to
  someone else. If a request has no identity, raise: don't fall back to a shared value.
- **Authenticate and authorize each request in a dependency or a middleware**, not in the endpoint's body: the endpoint
  does not run for a request that gets a replayed response, nor for one that gets a response shared by `@coalesce`. A
  scope only groups requests; it does not authorize them.

[Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md) has
an example, every rule for the function, and what to do before you turn `key_scope` on, change it or turn it off.

### Lock and concurrency

A request takes a lock on its key before it runs the endpoint, and tries to refresh it periodically while the endpoint
runs, so the endpoint may run longer than `lock_ttl`.
[Lock and concurrency](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#lock-and-concurrency)
describes what happens when the lock expires, when a request is cancelled and when its client disconnects. The lock is a
lease, not a guarantee that the endpoint's side effects happen exactly once: see
[Known limitations of the lock](#known-limitations-of-the-lock).

### Storage failures

When a call to the storage backend raises, idemptx treats its outcome as unknown, not as failed: the command may have
run before its reply was lost. When storing a response is not confirmed, the client may still get the response, and
`on_cache_error` only controls what the request tries to do with its lock, if it still holds it.
[Storage failures](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#storage-failures) describes
each case.

### Logging

idemptx reports what needs attention, such as a lock it found lost, a cache write it could not confirm or an invalid
scope, as warnings and errors of the `idemptx` logger and the loggers below it:
[Logging](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#logging) has a minimal setup for an
application that does not configure logging.

---

## 🤝 Coalescing concurrent requests without an Idempotency-Key

With `@coalesce()`, concurrent identical `GET` and `HEAD` requests without an `Idempotency-Key` can share one run of the
endpoint: while one of them runs it, others with the same key can wait for it and get a copy of its response, instead of
running the endpoint again. It is meant for an endpoint that is slow or expensive to run, such as a report or a call to
another service, when many clients ask for the same thing at the same time. It is opt-in, per route.

- **It is neither a cache nor a way to deduplicate writes.** It cannot keep a write, such as a payment, from happening
  twice: for retries of a write, use `@idempotent`.
- **It is best effort.** A waiting request may run the endpoint itself if the response cannot be shared, the run it
  waited for raised an exception, or its `wait_timeout` expires. None of these cases produces an error of its own from
  `@coalesce`.
- **It works within each event loop**, that is within each worker process, usually. With a Redis `storage_backend` whose
  server runs Lua scripts, coalescing can extend across workers and pods: see
  [Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods).
- **A read can miss a write that overlaps it.** To read what a client has just written, send a request that is not
  coalesced.
- **Keep in the key everything that changes the response.** By default, the key includes every request header and the
  query string. Don't leave out a header (`ignore_headers`) or a query parameter (`key_func`) that your responses depend
  on, credentials in the query included; put an identity that is not in the headers into the key with `key_scope`; and
  use `public=True` only for responses that are the same for everyone, error responses included.
- **Across processes, `namespace` must tell apart what idemptx cannot see**: the application, its data source, the
  region and environment of the deployment, and the version of the response format.

[Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md)
has the rest, section by section:

- <a name="what-it-does-and-what-it-does-not"></a>[What it does, and what it does not](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#what-it-does-and-what-it-does-not)
- <a name="example"></a>[Example](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#example)
- <a name="which-requests-are-the-same"></a>[Which requests are the same](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-requests-are-the-same)
- <a name="which-responses-are-shared"></a>[Which responses are shared](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-responses-are-shared)
- <a name="waiting-deadlines-and-cancellation"></a>[Waiting, deadlines and cancellation](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#waiting-deadlines-and-cancellation)
- <a name="with-idempotent"></a>[With `@idempotent`](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#with-idempotent)
- <a name="freshness-and-scope"></a>[Freshness and scope](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#freshness-and-scope)
- <a name="limitations-of-coalescing"></a>[Limitations of coalescing](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#limitations-of-coalescing)
- <a name="across-workers-and-pods"></a>[Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods)

---

## 🔀 Async Redis Backend

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

This client is created with redis-py's defaults as well: see [Redis Compatibility](#-redis-compatibility) for what to
set in production.

---

## 🧩 Redis Compatibility

| Supported                                   | Tested in CI                                                                |
|---------------------------------------------|-----------------------------------------------------------------------------|
| redis-py `>=4.5.5,<9`                       | 4.5.5, the newest 5.x, 6.x and 7.x, and the newest release the range allows |
| Redis server 7.x, 8.x that runs Lua scripts | `redis:7-alpine` and `redis:8-alpine`, standalone                           |
| Backends                                    | `RedisBackend` (sync) and `AsyncRedisBackend` (`redis.asyncio`)             |
| Client settings                             | RESP2 and RESP3 (`protocol=2` / `3`), `decode_responses` on or off          |

idemptx does not configure the client that you pass in: its protocol, retries, timeouts and pool are up to you. So the
following is yours to set up:

- **Timeouts and retries.** Set `socket_connect_timeout`, `socket_timeout` and a `retry` with a limited number of
  retries on the client yourself, and choose them so that a command that fails ends, with all its retries, well within
  `lock_ttl / 3` (10 s with the default `lock_ttl`): redis-py's defaults differ between versions, and with some of them
  a command can wait forever. The clients in *Quick Start* and *Async Redis Backend* use those defaults.
- **Memory.** Use `maxmemory-policy noeviction` on the Redis that idemptx uses: any other policy can evict locks and
  cached responses once Redis reaches `maxmemory`. Set `maxmemory` with room to spare and alert well before memory runs
  out: with `noeviction`, a Redis that is full refuses new locks and responses instead.
- **Not tested and not supported**: Redis Cluster, Redis Sentinel, TLS (`rediss://`), the hiredis parser and client-side
  caching. Keep `{` and `}` out of the backend's `prefix`.

Redis stores response bodies and headers, which can include `Set-Cookie`, so restrict access to Redis.
[Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md) has the details of
each point, an example of such a client and the ACL permissions that idemptx needs;
[Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl) estimates
the memory to reserve; and
[Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock)
has the contract for a storage backend of your own.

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

| Header                    | Description                                                                        |
|---------------------------|------------------------------------------------------------------------------------|
| `Idempotency-Key`         | Echoed back to client                                                              |
| `X-Idempotency-Signature` | Hash of request for conflict detection (not added when `validate_signature=False`) |
| `X-Idempotency-Status`    | `"hit"` (replayed from cache) or `"new"`                                           |

A replayed response has the headers it was stored with, so it can carry `X-Idempotency-Signature` if it was stored
before `validate_signature` was turned off.

---

## ❗️Limitations

- **Not every retry gets the first response.** 5xx responses are not cached by default, and a raised exception, a
  `StreamingResponse` or a `FileResponse` is never cached, whatever `cache_status_codes` says. If no response was
  cached, be prepared for a retry to repeat the operation and its side effects.
- **Without `key_scope`, requests with the same method, path and `Idempotency-Key` share one lock and one cached
  response, whoever sends them.** Keep the signature check on (`validate_signature=True`, the default), and list in
  `signature_headers` every header that says who is asking or that the response depends on: the default has only
  `authorization` and `cookie`.
- **An upgrade, or a change to `key_scope`, can change storage keys or signatures.** 0.2.x must not serve the same
  requests at the same time as a later version: follow the
  [upgrade steps in the changelog](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x). If
  a server or a middleware gives your application header names that are not all lowercase, read
  [Upgrading from 0.4.0](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040) before you
  upgrade from a version before 0.4.1. And before you set `key_scope` on an endpoint, change what it returns or remove
  it, read
  [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md).

[Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md) has the rest.

### Known limitations of the lock

An `Idempotency-Key` does not make an endpoint's side effects happen exactly once. The lock is a lease: it lives for
`lock_ttl` unless the request that holds it refreshes it in time, and it can be lost while the endpoint runs (when Redis
restarts, fails over or evicts it, or when the process or its connection stalls). A retry can then run the endpoint
again, even while the first request is still running. If something must never happen twice (charging a card, shipping an
order), enforce it also in the system that records it, for example with a unique constraint on the ID of the operation
in the same database transaction.
[Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock)
lists the cases.

---

## 📄 License

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
