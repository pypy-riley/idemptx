**English** | [繁體中文](https://github.com/pypy-riley/idemptx/blob/main/README.zh-TW.md) | [简体中文](https://github.com/pypy-riley/idemptx/blob/main/README.zh-CN.md) | [Español](https://github.com/pypy-riley/idemptx/blob/main/README.es.md) | [日本語](https://github.com/pypy-riley/idemptx/blob/main/README.ja.md) | [한국어](https://github.com/pypy-riley/idemptx/blob/main/README.ko.md) | [Deutsch](https://github.com/pypy-riley/idemptx/blob/main/README.de.md)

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
- 🧠 Request signature validation (method + path + sorted query + body, plus the `Authorization` and `Cookie` headers
  by default)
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

Requires Python 3.10+, and installs redis-py `>=4.5.5,<9`. See [Redis Compatibility](#-redis-compatibility) for the
supported Redis servers and the client settings that matter.

pip installs a pre-release, such as the release candidate `0.3.0rc1`, only when asked to: `pip install --pre idemptx`
for the newest one, or `pip install idemptx==0.3.0rc1`.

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

A request is compared with the response stored for its key, so a different request sent while the first one with
that key is still running gets `409` (or waits, with `wait_timeout`), not `422`. It gets `422` once the first response
is stored; if that response is not cached (see `cache_status_codes`), it runs as a new request instead.

> ⚠️ Behavior change in 0.3.0: a reused key with a different request is a **422**. 0.2.x shipped no handler, and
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
    required=True,
    wait_timeout=3.0,
    validate_signature=True,
    signature_headers=('authorization', 'cookie', 'x-api-key'),
    cache_status_codes=range(200, 500),
    lock_ttl=30,
    on_cache_error='hold_lock',
)
```

The example lists every option in the order of `idempotent()`'s parameters.

- `key_ttl` (default `3600`, i.e. 1 hour): Seconds a completed response stays cached for replay. Must be > 0.
- `wait_timeout` (default `0`): When another request holds the lock for the same key, wait up to this many seconds
  (checked every 0.1 s): its cached response is replayed as soon as it appears, and if that request releases the key
  without caching one (it failed, or its response is not cached), this request takes over the key and runs the
  endpoint. `0` answers immediately with `RequestInProgressException` (409), and so does a wait that ends while the
  other request still holds the lock.
- `validate_signature` (default `True`): Compare a hash of the request with the one stored for the key, and raise
  `ConflictRequestException` (422) when they differ. The hash covers the method, the path, the query parameters sorted
  by name, the raw body bytes and the headers listed in `signature_headers`. With `False`, no hash is computed and any
  request that reuses a key gets the cached response, whoever sends it.
- `signature_headers` (default `('authorization', 'cookie')`): Request headers (case-insensitive) included in the
  signature. With the default, another user who reuses a key gets a 422 instead of the first user's response. Read
  *Isolation between users* under Limitations below before narrowing it, and add any other header your clients
  authenticate with. It must be a sequence of names, not a single string.
- `cache_status_codes` (default `range(100, 500)`, i.e. everything but 5xx): Status codes whose responses are cached
  and replayed. A response with another status is still returned, but not cached, so a retry with the same key runs
  the endpoint again. For example `range(200, 300)` caches only successes and `range(100, 600)` caches everything.
- `lock_ttl` (default `30`): Lifetime of the lock a request holds on its key while the endpoint runs, in seconds
  (> 0). The lock is refreshed every `lock_ttl / 3` seconds for as long as the request works on it, so the endpoint
  may run longer than `lock_ttl`; `lock_ttl` only bounds how long a crashed or stalled process keeps the key blocked.
  After that, a retry with the same key runs the endpoint again.
- `on_cache_error` (default `'hold_lock'`): What happens to the lock when the endpoint returned a response to cache
  but storing it was not confirmed, because the backend raised or the request was cancelled meanwhile (see *Storage
  failures* below). `'hold_lock'` tries to keep the lock until `lock_ttl` expires, so retries in that window get
  `RequestInProgressException` (409) instead of running the endpoint again. `'release_lock'` tries to release it at
  once (fail-open: unless the response did get stored, a retry runs the endpoint again). Either one only acts on a
  lock that this request still holds.
- `required` (default `True`): With `False`, a request without an `Idempotency-Key` header runs the endpoint
  normally, with no lock and no caching, instead of raising `MissingKeyException` (400).

### Lock and concurrency

- A request takes a lock on its key (the method, the path and the `Idempotency-Key`) before it runs the endpoint, and
  checks the cache once more after taking it, so a response stored in the meantime is replayed instead.
- The lock belongs to the request that took it: a request whose lock expired cannot release or refresh the lock of
  the request that took over the key, and never overwrites the response that request stores.
- If the lock turns out to have expired before the endpoint started, the endpoint does not run: the request replays
  a stored response or, until its `wait_timeout` has passed, claims the key again, and otherwise answers with
  `RequestInProgressException` (409). This is checked again when a plain `def` endpoint gets its worker thread,
  since it may have waited for one.
- If the request is cancelled after the endpoint returned but before its response was stored, `on_cache_error`
  applies as for a storage error. An `async def` endpoint cancelled while it runs is interrupted and the lock is
  released, so a retry runs it again. A plain `def` endpoint cannot be interrupted in its worker thread: the request
  keeps the lock until the endpoint returns and stores its response, and only then lets the cancellation through.
- A client that disconnects does not cancel the request under uvicorn: the endpoint runs to the end and its response
  is stored, so the client's retry gets `409` while the endpoint runs and the replayed response afterwards.
- The lock is a lease, not a guarantee that the endpoint's side effects happen exactly once: see
  [Known limitations of the lock](#known-limitations-of-the-lock).

### Storage failures

This is what happens when the storage backend raises (e.g. Redis is unreachable). A call that raised may still have
taken effect: the connection can break after Redis ran the command but before its reply arrived. So idemptx treats
the outcome of such a call as unknown, not as failed:

- If reading the cache or taking the lock fails, the exception propagates (a `500`) and the endpoint does not run.
  When taking the lock fails, the request also tries to release it with its own token, in case the backend took it
  before the error; this cannot release a lock that another request holds.
- If storing the response fails, the error is logged with its traceback and the client still gets the response with
  `X-Idempotency-Status: new`. Whether the response was stored is not confirmed: it may have been, and then retries
  replay it. If it was not, then with `on_cache_error='hold_lock'` (the default) the request tries to keep its lock
  until `lock_ttl` expires, so retries in that window get `RequestInProgressException` (409); after that, or right
  away with `'release_lock'`, which tries to release the lock instead, a retry with the same key runs the endpoint
  again. Holding or releasing only acts on a lock that this request still holds.
- A response that is not cached anyway (its status is not in `cache_status_codes`, or it is a streaming or file
  response) is never written to the backend, and the lock is released normally.
- If refreshing the lock fails, the error is logged and the refresh is retried. If releasing the lock fails, the
  error is logged and the response is returned as usual; a lock that is still held expires after `lock_ttl`.
- Settling the lock when a request ends (releasing or holding it) is given at most 5 seconds; after that the request
  goes on, and a lock that is still held expires after `lock_ttl`.

---

## 🔀 Async Redis Backend

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

---

## 🧩 Redis Compatibility

| Supported             | Tested in CI                                                                |
|-----------------------|-----------------------------------------------------------------------------|
| redis-py `>=4.5.5,<9` | 4.5.5, the newest 5.x, 6.x and 7.x, and the newest release the range allows |
| Redis server 7.x, 8.x | `redis:7-alpine` and `redis:8-alpine`, standalone                           |
| Backends              | `RedisBackend` (sync) and `AsyncRedisBackend` (`redis.asyncio`)             |
| Client settings       | RESP2 and RESP3 (`protocol=2` / `3`), `decode_responses` on or off          |

idemptx uses the client you pass in as it is: it never changes its protocol, retries, timeouts or pool. What
follows is what those settings mean for it.

- **Why 4.5.5**: idemptx cancels Redis commands in flight in normal operation, e.g. a lock refresh still waiting for
  its reply when the request ends. In earlier redis-py versions, cancelling an async command can let a later command
  on the same connection read its reply, so that a request gets another request's cached response (4.2.0 to 4.4.3
  and 4.5.0 to 4.5.3, [CVE-2023-28858](https://github.com/advisories/GHSA-24wv-mv5m-xv4h) and
  [CVE-2023-28859](https://github.com/advisories/GHSA-8fww-64cx-x8p5)), or leave the connection unusable (4.4.4 and
  4.5.4, on the `WATCH`/`MULTI` fallback described below).
- **Lua scripting**: lock operations run as Lua scripts (`EVALSHA`, and `SCRIPT LOAD` when the server
  answers `NOSCRIPT`, e.g. after `SCRIPT FLUSH` or a restart). Only a server that does not know these commands at
  all gets the fallback: a warning is logged once and equivalent `WATCH`/`MULTI`/`EXEC` transactions run instead. An
  ACL that denies them (`NOPERM`) is not worked around: the operation raises. *ACL permissions* below lists what a
  Redis user needs.
- **ACL permissions**: idemptx only uses keys that start with its `prefix` (`idempotency:` by default). It runs
  `GET`, `SET`, `DEL`, `PEXPIRE` and `EXISTS`, some of them inside its Lua scripts (Redis checks the commands a script
  runs against the user's permissions too), and `EVALSHA` and `SCRIPT LOAD` to run the scripts. A Redis user for
  idemptx needs these permissions and no others (with your own password, and your `prefix` in the key pattern):

  ```text
  ACL SETUSER idemptx on >password ~idempotency:* +get +set +del +pexpire +exists +evalsha +script|load
  ```

  On a server without Lua scripting, the fallback runs `WATCH`, `MULTI`, `EXEC` and `UNWATCH` instead of the
  scripts, so it needs `+watch +multi +exec +unwatch` in place of `+evalsha +script|load`. These are the commands of
  idemptx itself. To connect, redis-py needs no further permission (`AUTH` and `HELLO` need none). redis-py 5 and
  later also send `CLIENT SETINFO`, and ignore it if it is refused; Redis then records the refusal in `ACL LOG`,
  which `+client|setinfo` avoids. A client created with a database other than 0, a `client_name` or a
  `health_check_interval` needs `+select`, `+client|setname` or `+ping` as well. Anything else your application
  does with the same client needs its own permissions.
- **Servers and proxies without `HELLO`**: redis-py 8 speaks RESP3 by default, which opens every connection with
  `HELLO`. Redis before 6 and some proxies and Redis-compatible services do not support it: redis-py 8.2 then falls
  back to RESP2 with a warning, but 8.0 and 8.1 fail with `unknown command 'HELLO'`, and 8.1 is what pip installs on
  Python 3.10 (8.2 needs Python 3.11). Create the client with `protocol=2` for such a server:
  `redis.Redis(host='localhost', port=6379, protocol=2)` (redis-py 5+).
- **Connection limit of redis-py 8**: a redis-py 8 client opens at most 100 connections (`max_connections`; earlier
  versions have no limit), and a command that needs one more fails at once with `MaxConnectionsError`, a storage
  failure for idemptx (see *Storage failures*). `AsyncRedisBackend` does not limit how many requests use the client
  at the same time (`RedisBackend` runs its calls in at most 40 worker threads per event loop). If more than 100
  commands can be in flight on one client, your application's own included, raise `max_connections`, or use a
  `BlockingConnectionPool` so that extra commands wait for a connection, with a `timeout` so they do not wait
  forever:

  ```python
  pool = aioredis.BlockingConnectionPool.from_url('redis://localhost:6379/0', max_connections=100, timeout=2)
  async_client = aioredis.Redis(connection_pool=pool)
  ```

- **Retries and timeouts** depend on the redis-py version and on how the client is created (sync and async alike;
  the timeouts are `socket_connect_timeout` and `socket_timeout`):

  | redis-py  | Retries, `Redis(...)`                 | Retries, `Redis.from_url(...)` | Connect and read timeout |
  |-----------|---------------------------------------|--------------------------------|--------------------------|
  | 4.5.5–5.x | none (1 with `retry_on_timeout=True`) | none                           | none (wait forever)      |
  | 6.x, 7.x  | 3                                     | none                           | none (wait forever)      |
  | 8.x       | 10                                    | none                           | 5 s                      |

  A request refreshes its lock every `lock_ttl / 3` seconds (10 s with the default `lock_ttl=30`). Choose
  `socket_timeout` so that a command, with all its retries, ends well within that: otherwise a stalled connection can
  hold up the refreshes until the lock expires, and a retry with the same key then runs the endpoint a second time.
  Retries also make a call to an unreachable Redis take longer before it fails, and `wait_timeout` does not cut a
  call short. Rather than rely on defaults that change between versions, set `retry` and `socket_timeout` on the
  client yourself.
- **Not tested and not supported**: Redis Cluster, Redis Sentinel, TLS (`rediss://`), the hiredis parser and
  client-side caching. On Redis Cluster in particular, the `WATCH`/`MULTI` fallback does not work, and the lock
  scripts need a request's cache entry and lock in the same slot: keys put the idempotency key in a `{...}` hash tag
  for that, which a `prefix` containing `{` or `}` breaks. Keep braces out of `prefix`.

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

- **Request parameter**: the endpoint needs a parameter annotated as `Request`; its name does not matter. Both `async def` and plain `def` endpoints are supported (plain functions run in the threadpool, as in FastAPI).
- **Return values**: a `Response` you return is cached as is. Any other value (dict, list, Pydantic model) is serialized by the decorator the way FastAPI would, using the route's `response_model` (with its `response_model_include` / `exclude` / `by_alias` / `exclude_*` options), `response_class` and `status_code`. Status code, headers and cookies set on FastAPI's temporary `Response`, by the endpoint (`response: Response`) or by its dependencies, are applied exactly as FastAPI does, and a 5xx set there is not cached. To get that response even when the endpoint does not declare it, the decorator adds a hidden keyword-only parameter (`_idemptx_response`, with a numeric suffix if the endpoint already has a parameter of that name) to the signature FastAPI inspects; it does not appear in the OpenAPI schema. As in FastAPI, changes made to that temporary response are ignored when the endpoint returns a `Response` itself. If the decorated function is called outside its own route, the value is rendered as plain JSON.
- **What is replayed**: the exact body bytes, status code and headers, in their original order (repeated headers such as several `Set-Cookie` included). Only `Content-Length` is not stored: it is recomputed from the body and comes after the stored headers. `StreamingResponse` and `FileResponse` are never cached: they are passed through and a warning is logged once per endpoint, so retries run the endpoint again. Raised exceptions (e.g. `HTTPException`) are not cached either.
- **Status codes**: 5xx responses are not cached by default, so a retry runs again. Use `cache_status_codes` to choose what is cached, e.g. `cache_status_codes=range(200, 300)` or `range(100, 600)` to cache everything.
- **Request signature**: the method, path, query parameters (sorted by name), the raw body and the headers listed in `signature_headers` (default: `('authorization', 'cookie')`). Other headers (`User-Agent`, tracing IDs, ...) may change between retries. With `validate_signature=False` no signature is computed and new responses get no `X-Idempotency-Signature`.
- **Isolation between users**: the cache key is only the method, the path and the `Idempotency-Key`; it does not include the user. What keeps one user from getting another user's cached response (body and `Set-Cookie` included, replayed as is) when both send the same key is the signature check, which only works if the credentials are in `signature_headers`:
  - `Cookie` is in the default so that cookie-based sessions are isolated the same way as `Authorization`: another user reusing the key gets `ConflictRequestException` (a 422 with `install_exception_handlers`) instead of the first user's response.
  - The cost: a retry whose `Cookie` header changed (for example because the first response set a new cookie, or a tracking cookie changed) also gets `ConflictRequestException` (422). You can narrow the list, e.g. `signature_headers=('authorization',)`, but then you must make sure an `Idempotency-Key` is never shared between users (e.g. clients generate random keys and do not reuse them).
  - If clients authenticate with another header (an API key, a tenant header, ...), add it to `signature_headers`. An empty list or `validate_signature=False` gives no isolation at all.
  - Complete isolation, independent of the signature, needs the cache key to be scoped per user or tenant, which is planned as a separate feature.
- **Upgrading from 0.2.x**: 0.3.0 does not read the responses and locks that 0.2.x stored, so the two must not serve the same requests at the same time. Follow the [upgrade steps in the changelog](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x).

### Known limitations of the lock

The lock is a lease: it lives for `lock_ttl` unless the request that holds it refreshes it in time. idemptx starts the
endpoint only while its request's lease is valid, but a lease cannot make the endpoint's side effects happen exactly
once. If something must never happen twice (charging a card, shipping an order), enforce it also in the system that
stores that side effect, for example with a unique constraint on the idempotency key in the same database
transaction, or with fencing tokens checked by that system.

- **A lost lock lets a second request run.** If the lock disappears while the endpoint runs, a retry with the same
  key runs the endpoint again, at the same time. This happens when Redis loses the lock (a restart without
  persistence, a failover to a replica that had not received it, eviction under `maxmemory`), when Redis is
  unreachable for longer than the lock has left to live, when something else deletes the lock, or when the process
  stalls (a long pause, a blocked event loop, a stalled Redis connection) for longer than it can refresh the lease.
  idemptx logs the lost lock (`Lost idempotency lock ...`), and the request that lost it does not store its response
  while another request holds the lock or has stored one.
- **The last check before the endpoint starts is local.** A request confirms its lock with the backend before it
  starts the endpoint. A plain `def` endpoint that then waits for a worker thread is checked again when it gets one,
  but only against what the request knows itself: when its last refresh succeeded, and whether a refresh found the
  lock gone. A lock deleted from Redis in between is not noticed there.
- **`wait_timeout=0` (the default) never claims a key a second time.** If the lease is lost before the endpoint
  starts, the request replays a stored response or answers `409`. `wait_timeout` only bounds how long a request waits
  for another one; it does not cut a backend call short (see *Retries and timeouts* under
  [Redis Compatibility](#-redis-compatibility)).
- **A lost reply leaves the outcome unknown.** A cache write or a release that raises, or that reports it changed
  nothing, does not prove that nothing was changed: the response may be stored, or the lock released, by the command
  whose reply was lost. Releasing or holding the lock when a request ends is best effort and takes at most 5 seconds.
- **`key_ttl` counts from the last successful write.** If a Redis client retries a cache write whose reply was lost,
  and the retry reaches Redis after the response that the first attempt stored has expired, it stores the response
  again for a full `key_ttl`, unless another request holds the key or has stored a response by then. That only takes
  a retry delayed by longer than what was left of `key_ttl`, by the client's retries and backoff or a stalled
  process, so it can happen with any `key_ttl`, the default 3600 s included: idemptx does not limit how long a cache
  write takes.
- **Custom backends** must follow the lock contract in `src/idemptx/backend/base.py`: compare the owner token
  atomically, and have `acquire_lock` return `True`, without extending the lock, when the same token already holds
  it. Otherwise a request whose `acquire_lock` command was retried after its reply was lost gets `409` for its own
  lock.

---

## 📄 License

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
