**English** | [繁體中文](https://github.com/pypy-riley/idemptx/blob/main/README.zh-TW.md) | [简体中文](https://github.com/pypy-riley/idemptx/blob/main/README.zh-CN.md) | [Español](https://github.com/pypy-riley/idemptx/blob/main/README.es.md) | [日本語](https://github.com/pypy-riley/idemptx/blob/main/README.ja.md) | [한국어](https://github.com/pypy-riley/idemptx/blob/main/README.ko.md) | [Deutsch](https://github.com/pypy-riley/idemptx/blob/main/README.de.md)

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Python versions](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)](https://github.com/pypy-riley/idemptx/blob/main/.github/workflows/ci.yml)
[![Typed](https://img.shields.io/badge/types-typed-blue)](https://peps.python.org/pep-0561/)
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
key with the same request every time they retry that operation. See *Isolation between users* under Limitations for
why the key must not be predictable.

---

## 💡 Examples

[`examples/payments`](https://github.com/pypy-riley/idemptx/tree/main/examples/payments) is a payment API that runs
with Redis in Docker Compose, with the settings this README recommends for payments. Start it with
`docker compose up --build`, then run its demo, `python3 client.py`: the demo retries a payment, reuses its key for a
different payment, retries a payment that is still in progress and sends one without a key, and prints each response
and how often each payment was charged. The example's README explains each response and each setting.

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
)
```

The example lists every option in the order of `idempotent()`'s parameters.

- `key_ttl` (default `3600`, i.e. 1 hour): Seconds a completed response stays cached for replay. Must be > 0. See
  [Choosing `key_ttl`](#choosing-key_ttl).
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

### Choosing `key_ttl`

A retry gets the stored response only while it is cached, for `key_ttl` seconds after the first request stored it.
A request sent later with the same `Idempotency-Key` runs the endpoint again, as a new request. Choose a `key_ttl`
longer than the time within which your clients may send a request again:

- The default, 1 hour, covers a client's automatic retries, and a request sent again after a short outage, e.g. by a
  client that lost its connection for a few minutes.
- For operations that must not run twice, such as payments and orders, use 24 hours, and reserve Redis memory for it
  as shown below. For comparison, Stripe's API v1 removes idempotency keys once they are at least 24 hours old
  ([Idempotent requests](https://docs.stripe.com/api/idempotent_requests)), and the idempotency utility of Powertools
  for AWS Lambda keeps its records for 1 hour by default
  ([Adjusting expiration window](https://docs.aws.amazon.com/powertools/python/latest/utilities/idempotency/#adjusting-expiration-window)).

`key_ttl` is set per endpoint, so only the endpoints that need a longer one pay for it in memory:

```python
@app.post('/payments')
@idempotent(storage_backend=redis_backend, key_ttl=24 * 60 * 60)  # 24 hours
async def create_payment(request: Request):
    return {'status': 'paid'}
```

**Memory.** Redis holds every response cached in the last `key_ttl` seconds, so they take about:

```text
memory ≈ responses cached per second × memory per response × key_ttl
```

Count only the requests that store a response: replays, and responses that are not cached (see `cache_status_codes`),
take no memory. If traffic varies, count the responses cached in the busiest `key_ttl`-long period instead of
multiplying a rate by `key_ttl`. A cached response takes more memory than its body: idemptx stores the body
base64-encoded, which makes it 4/3 as large, in a JSON record with the status code, the headers and the request
signature, and Redis adds its own overhead to each key. Measured with Redis 7.4 and 8.12, a response with a body of up
to 4 KB took 4/3 of the body plus up to about 1 KB, e.g. 3.6 to 3.8 KB for a 2 KB JSON body. Larger responses took more
on top of that, because Redis's memory allocator rounds each value up to one of its size classes: 4/3 of the body plus
2.1 KB for a 6 KB body, and plus 10.8 KB for a 64 KB body. To see what your responses take, run `MEMORY USAGE` on a few
of the keys idemptx stores (`idempotency:cache:{...}` with the default prefix).

With 2 KB bodies, counted as 4 KB each (1 KB = 1024 bytes, 1 MB = 1024 KB, 1 GB = 1024 MB):

| Responses cached per second | `key_ttl=300` (5 min) | `key_ttl=3600` (1 h, default) | `key_ttl=86400` (24 h) |
|-----------------------------|-----------------------|-------------------------------|------------------------|
| 1                           | 1.2 MB                | 14 MB                         | 338 MB                 |
| 10                          | 12 MB                 | 141 MB                        | 3.3 GB                 |
| 100                         | 117 MB                | 1.4 GB                        | 33 GB                  |

Locks add little: one small key for each request in progress. Give Redis room to spare above the estimate, and keep it
from evicting idemptx's keys: see *Memory limit and eviction* under [Redis Compatibility](#-redis-compatibility).

> ⚠️ Behavior change in 0.3.0: 0.2.x kept responses for 300 seconds by default, as did the first release candidate,
> 0.3.0rc1. With the new default, Redis holds up to 12 times as many cached responses, within an hour of the upgrade.
> Make sure it has room for them, or pass `key_ttl=300` to keep the old default.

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
  keeps the lock until the endpoint returns, tries to store its response within a time limit (see *Storage
  failures*), and only then lets the cancellation through. A retry replays that response only if it was stored; if
  storing it cannot be confirmed, `on_cache_error` applies.
- Besides the server, which cancels a request once (e.g. when it shuts down), an anyio cancel scope around the
  request can cancel it: a request-timeout middleware built on one, or Starlette's `BaseHTTPMiddleware` when its
  `dispatch` gives up on `call_next` (e.g. `asyncio.wait_for(call_next(request), timeout)` raising `TimeoutError`).
  anyio does not interrupt what runs in a worker thread, `run_in_threadpool` included, but once that work is done,
  an `async def` endpoint is interrupted at its next `await` that checks for cancellation. Only an endpoint that
  returns its value gets its response stored, as above. A timeout middleware that waits for the whole app to finish,
  as one built on a cancel scope does, answers only once the request is done: for a `def` endpoint, once it has
  returned and the request has stored its response or given up on it. When other middleware answers depends on how
  it is built.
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
  response) is never written to the backend, and the lock is released normally. The same goes for a return value that
  cannot be serialized (e.g. it fails `response_model` validation), whose error propagates as the endpoint's would.
- If refreshing the lock fails, the error is logged and the refresh is retried. If releasing the lock fails, the
  error is logged and the response is returned as usual; a lock that is still held expires after `lock_ttl`.
- A request waits at most 5 seconds for settling the lock when it ends (releasing or holding it). If it was cancelled
  while its endpoint ran, it first waits at most 5 seconds for serializing and storing the endpoint's response, so at
  most 10 seconds in all once the endpoint has returned, not counting the time the endpoint itself runs. Then the
  request stops waiting, even if the backend does not give in to being cancelled, and goes on as if storing or settling
  had failed; a lock that is still held expires after `lock_ttl`. These limits hold while the event loop can run other
  work. Code that blocks the event loop, such as a response class whose `render` runs for a long time, delays them: the
  request cannot stop waiting before that code returns, so the response may still be stored once the time is up, and
  the lock is settled that much later. Giving up does not take back a write already sent: it may still complete later,
  but never overwrites a response that another request stored. A call of a sync backend such as `RedisBackend` that
  has not started by then never does, and one that has keeps its worker thread until it returns: it still counts
  toward the 40 threads per event loop, so while that many are stuck, other backend calls, lock refreshes included,
  wait for a thread.

### Logging

idemptx reports what needs attention, such as `Lost idempotency lock ...` or a response it could not store, as
warnings and errors of the `idemptx` logger and the loggers below it (`idemptx.decorator`, ...). If your application
does not configure logging, Python prints them through its last-resort handler: the message alone, without time,
level or logger name. uvicorn's default logging setup only covers uvicorn's own loggers. A minimal setup, run when your
application starts:

```python
import logging

logging.basicConfig(format='%(asctime)s %(levelname)s %(name)s: %(message)s')
```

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

  A missing permission does not always show as an error response. Without `EVALSHA` (or `SCRIPT LOAD`, once the
  server has no scripts loaded, e.g. after a restart), a request takes the lock but can neither refresh nor release
  it: it fails with a `500` before the endpoint runs, retries with the same key get `409` until `lock_ttl` expires,
  and then `500` again. Without `DEL`, responses are stored and replayed as usual, but storing each one logs an error
  (`Could not confirm storing the response ...`) and its lock stays until `lock_ttl` expires.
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

  Retries also matter when Redis restarts or fails over: the connections in the client's pool are closed then, and
  without retries the first command on each of them can fail with `ConnectionError`. For idemptx that is a storage
  failure (see *Storage failures*): the request gets a `500` before the endpoint runs, so nothing runs twice, but
  every process answers a few requests with `500` until its connections are replaced. In a test, this happened with
  the async client of redis-py 4.5.5, 4.6 and 5.3 (5.3 only when created with `Redis(...)`) and with
  `redis.asyncio.Redis.from_url(...)` of redis-py 8.1; the sync client reconnected by itself. Retrying on
  `ConnectionError` and `TimeoutError` avoided it with every redis-py version tested, e.g. twice, 20 to 100 ms apart:

  ```python
  import redis
  import redis.asyncio as aioredis
  from redis.asyncio.retry import Retry as AsyncRetry
  from redis.backoff import ExponentialBackoff
  from redis.retry import Retry

  RETRY_ON: list[type[Exception]] = [redis.ConnectionError, redis.TimeoutError]

  client = redis.Redis(
      host='localhost',
      port=6379,
      socket_connect_timeout=1,
      socket_timeout=1,
      retry=Retry(ExponentialBackoff(cap=0.1, base=0.02), 2),
      retry_on_error=RETRY_ON,
  )
  async_client = aioredis.Redis(
      host='localhost',
      port=6379,
      socket_connect_timeout=1,
      socket_timeout=1,
      retry=AsyncRetry(ExponentialBackoff(cap=0.1, base=0.02), 2),
      retry_on_error=RETRY_ON,
  )
  ```

  The async client needs the `Retry` of `redis.asyncio.retry`, the sync client the one of `redis.retry`, and
  `Redis.from_url(...)` takes the same arguments. Keep `retry_on_error`: with redis-py 4.x, `retry` alone did not
  prevent the failure. Set `socket_connect_timeout` as well: redis-py 8 waits up to 5 s to connect otherwise.

  Retries make a command that fails take longer, and the timeouts do not cap the total: each applies to one step. A
  retry reconnects, which takes up to `socket_connect_timeout` to connect and up to `socket_timeout` for each command
  redis-py sends to set up the connection (such as `HELLO`, `CLIENT SETINFO`, `CLIENT MAINT_NOTIFICATIONS` or `SELECT`,
  depending on the redis-py version and the client's settings), before the command itself waits up to `socket_timeout`
  again. In a test with the settings above and a server that never answered the command (the sync and the async client
  gave the same results), the command failed after 3.1 s with every redis-py version tested (4.5.5, 4.6, 5.3, 6.4, 7.4,
  8.1 and 8.2) when the server answered the setup commands at once. When it answered each of them after 0.9 s, the
  command failed after 3.1 s with redis-py 4.5.5 and 4.6, 8.5 s with 5.3, 6.4 and 7.4, and 14 s with 8.1 and 8.2 (16.7 s
  with `db=1` instead of the default `db=0`): longer than the 10 s between lock refreshes of the default `lock_ttl=30`.
  redis-py 8.1 and 8.2 send `CLIENT MAINT_NOTIFICATIONS ON` by default as well, and wait for the answer even though
  Redis 7.4 and 8.12 answer it with an error; with maintenance notifications turned off in the client, or a server that
  sent that error at once, the command failed after 11.3 s (14 s with `db=1`). Measure how long a failing command takes
  with your client, network and Redis, and choose the timeouts, the retries and `lock_ttl` so that it ends well within
  `lock_ttl / 3`, as described above.
- **Memory limit and eviction**: every key idemptx stores has a TTL (`key_ttl` for a cached response, `lock_ttl` for
  a lock), so once Redis reaches `maxmemory`, any `maxmemory-policy` but `noeviction` can evict them, the `volatile-*`
  policies included. An evicted response lets a retry run the endpoint again. An evicted lock lets a retry run it
  while the first request is still running it; the first request logs `Lost idempotency lock ...` if its endpoint is
  still running at its next refresh. In a test with Redis 7.4 and 8.12 filled past `maxmemory`, every evicting policy
  evicted stored responses, and all but `allkeys-lfu` and `volatile-lfu` also evicted the lock of a request whose
  endpoint was running, so that a retry ran the endpoint a second time.

  With `noeviction`, Redis keeps every key and refuses the commands that may use more memory instead. It answers
  `OOM command not allowed when used memory > 'maxmemory'`, which redis-py raises as an `OutOfMemoryError`, a
  `ResponseError` (redis-py 4.5.5 raises a plain `ResponseError`):

  - A request that needs the lock fails with a `500` and does not run the endpoint. So does a retry of a request that
    still holds its lock: Redis refuses its `SET NX` too, so it gets `500` instead of `409`.
  - Stored responses are still replayed.
  - A request whose endpoint is already running keeps its lock (refreshing it still works), but storing its response
    fails. That is a storage failure (see *Storage failures* above): the client still gets the response, the error is
    logged (`Could not confirm storing the response ...`) and `on_cache_error` applies, so a retry that comes once the
    lock has expired and Redis has room again runs the endpoint again.

  So use `maxmemory-policy noeviction` on the Redis that idemptx uses, ideally a Redis of its own: the policy applies
  to the whole server, so it cannot be shared with a cache that relies on eviction. Set `maxmemory` with room to spare
  above the estimate in [Choosing `key_ttl`](#choosing-key_ttl), and alert well before `used_memory` (in
  `INFO memory`) reaches it; `evicted_keys` (in `INFO stats`) must stay at 0. Redis defaults to `noeviction`, but a
  server set up as a cache may not, and the default parameter group of Amazon ElastiCache uses `volatile-lru`
  ([Engine specific parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html)):
  check `CONFIG GET maxmemory-policy`, or your service's settings.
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
- **Return values**: a `Response` you return is cached as is. Any other value (dict, list, Pydantic model) is serialized by the decorator the way FastAPI would, using the route's `response_model` (with its `response_model_include` / `exclude` / `by_alias` / `exclude_*` options), `response_class` and `status_code`. Status code, headers and cookies set on FastAPI's temporary `Response`, by the endpoint (`response: Response`) or by its dependencies, are applied exactly as FastAPI does, and a 5xx set there is not cached. To get that response even when the endpoint does not declare it, the decorator adds a hidden keyword-only parameter (`_idemptx_response`, with a numeric suffix if the endpoint already has a parameter of that name) to the signature FastAPI inspects; it does not appear in the OpenAPI schema. As in FastAPI, changes made to that temporary response are ignored when the endpoint returns a `Response` itself. The decorated function is always a coroutine function, also when the endpoint is a plain `def`, so calling it directly returns a coroutine. Awaiting it gives the `Response`; if the function is called outside its own route, a value the endpoint returns other than a `Response` is rendered as plain JSON. The exception is `required=False` with a request that has no `Idempotency-Key`: the endpoint then runs with no lock and no caching (see `required`), and awaiting gives the endpoint's own return value as it is, e.g. a `dict`.
- **What is replayed**: the exact body bytes, status code and headers, in their original order (repeated headers such as several `Set-Cookie` included). Only `Content-Length` is not stored: it is recomputed from the body and comes after the stored headers. `StreamingResponse` and `FileResponse` are never cached: they are passed through and a warning is logged once per endpoint, so retries run the endpoint again. Raised exceptions (e.g. `HTTPException`) are not cached either.
- **Status codes**: 5xx responses are not cached by default, so a retry runs again. Use `cache_status_codes` to choose what is cached, e.g. `cache_status_codes=range(200, 300)` or `range(100, 600)` to cache everything. A retry after a response that was not cached, or after the endpoint raised an exception, runs the endpoint again, and so repeats whatever the first attempt did before it failed, e.g. a charge whose confirmation was lost: pass the `Idempotency-Key` on to the service that makes such a change if it supports idempotency keys, or deduplicate where the change is recorded.
- **Request signature**: the method, path, query parameters (sorted by name), the raw body and the headers listed in `signature_headers` (default: `('authorization', 'cookie')`). Other headers (`User-Agent`, tracing IDs, ...) may change between retries. With `validate_signature=False` no signature is computed and new responses get no `X-Idempotency-Signature`.
- **Isolation between users**: the cache key is only the method, the path and the `Idempotency-Key`; it does not include the user. What keeps one user from getting another user's cached response (body and `Set-Cookie` included, replayed as is) when both send the same key is the signature check, which only works if the credentials are in `signature_headers`:
  - `Cookie` is in the default so that cookie-based sessions are isolated the same way as `Authorization`: another user reusing the key gets `ConflictRequestException` (a 422 with `install_exception_handlers`) instead of the first user's response.
  - The cost: a retry whose `Cookie` header changed (for example because the first response set a new cookie, or a tracking cookie changed) also gets `ConflictRequestException` (422). You can narrow the list, e.g. `signature_headers=('authorization',)`, but then you must make sure an `Idempotency-Key` is never shared between users (e.g. clients generate random keys and do not reuse them).
  - `Authorization` has the same cost: a client that renews its access token between two attempts of a request, as OAuth and JWT clients do when a token expires, sends the retry with another `Authorization` header, and that retry also gets `ConflictRequestException` (422), although it comes from the same user. To avoid it, send every attempt of a request with the same token while it is valid, e.g. by renewing a token that is about to expire before the first attempt rather than between attempts. Leaving `authorization` out of `signature_headers` avoids it as well, but then, as with `Cookie`, you must make sure an `Idempotency-Key` is never shared between users.
  - If clients authenticate with another header (an API key, a tenant header, ...), add it to `signature_headers`. An empty list or `validate_signature=False` gives no isolation at all.
  - Clients should generate a random, unpredictable key for each operation, such as a UUID v4. A key that can be predicted, such as an order number, can also be used by another client, with the same method and path. With the default `wait_timeout=0`, the second of two requests with the same key gets `409` while the first runs. Once the first one's response is stored, and until it expires (`key_ttl`), the second gets `422` if their signatures differ and `validate_signature` is on (the default); otherwise the first one's response is replayed to it. In neither case does the second request run. So another client that uses the key first keeps the request it was meant for from running, and one that uses it later can receive that request's response if their signatures match, as when a key is shared between users.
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
  while another request holds the lock or has stored one. To keep Redis from evicting locks, see *Memory limit and
  eviction* under [Redis Compatibility](#-redis-compatibility).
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
  whose reply was lost. Releasing or holding the lock when a request ends is best effort, and the request waits for
  it at most 5 seconds.
- **`key_ttl` counts from the last successful write.** If a Redis client retries a cache write whose reply was lost,
  and the retry reaches Redis after the response that the first attempt stored has expired, it stores the response
  again for a full `key_ttl`, unless another request holds the key or has stored a response by then. That only takes
  a retry delayed by longer than what was left of `key_ttl`, by the client's retries and backoff or a stalled
  process, so it can happen with any `key_ttl`, the default 3600 s included: idemptx does not limit how long a cache
  write takes.
- **Custom backends** must follow the lock contract in `idemptx.backend.base`
  ([source](https://github.com/pypy-riley/idemptx/blob/main/src/idemptx/backend/base.py)): compare the owner token
  atomically, and have `acquire_lock` return `True`, without extending the lock, when the same token already holds
  it. Otherwise a request whose `acquire_lock` command was retried after its reply was lost gets `409` for its own
  lock.

---

## 📄 License

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
