**English** | [繁體中文](https://github.com/pypy-riley/idemptx/blob/main/README.zh-TW.md) | [简体中文](https://github.com/pypy-riley/idemptx/blob/main/README.zh-CN.md) | [Español](https://github.com/pypy-riley/idemptx/blob/main/README.es.md) | [日本語](https://github.com/pypy-riley/idemptx/blob/main/README.ja.md) | [한국어](https://github.com/pypy-riley/idemptx/blob/main/README.ko.md) | [Deutsch](https://github.com/pypy-riley/idemptx/blob/main/README.de.md)

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![Coverage](https://img.shields.io/codecov/c/github/pypy-riley/idemptx)](https://app.codecov.io/gh/pypy-riley/idemptx)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Downloads](https://img.shields.io/pepy/dt/idemptx?label=downloads)](https://pepy.tech/projects/idemptx)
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
- 👥 Optional `key_scope` that keeps the keys of different users or tenants apart
- 🤝 Optional `@coalesce` that lets concurrent identical `GET` requests without an `Idempotency-Key` share one run
  of the endpoint, within each worker or, through a Redis that runs Lua scripts, across workers and pods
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

See [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md).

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
[Isolating keys per user or tenant (`key_scope`)](#isolating-keys-per-user-or-tenant-key_scope).

### Choosing `key_ttl`

See [Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl).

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

**Memory.** Redis holds every response cached in the last `key_ttl` seconds, so they take about:

```text
memory ≈ responses cached per second × memory per response × key_ttl
```

### Isolating keys per user or tenant (`key_scope`)

See [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md).

What to keep in mind:

- **The endpoint does not run for a replay**, so neither does a check in its body. Authenticate and authorize each
  request in a dependency or a middleware, which run for replays too. Otherwise a request whose permissions have been
  reduced since, e.g. one with a token that may no longer make payments and `signature_headers=()`, still receives the
  response stored for its scope.
- **Use an authenticated identity, and a stable one.** The scope decides whose responses a request can receive.
  Derive it from what your authentication verified, never from a header or a parameter that the client can set as it
  likes (a tenant header is fine once your application has checked that the user belongs to that tenant). Don't use the
  token, an email address or a display name, which change or can be reused: use stable IDs that are never given to
  someone else.
- **Fail rather than share.** If a request has no identity, raise. Don't format `None` or an empty ID into the string
  (`f'user-v1:{None}'` is a valid scope, the same for every such request), and don't fall back to a shared value such
  as `'anonymous'`.

**`signature_headers` with `key_scope`.** Within a scope, the signature check still applies, so keep the default,
`('authorization', 'cookie')`, unless you have a reason to change it. With the default, a retry sent with a renewed
access token gets a `422`, as without `key_scope`. If the scope is the authenticated user, you can leave
`authorization` out, `signature_headers=('cookie',)`, so that such a retry gets the stored response instead, but only
if a response may go to every token and session of that user: the retry receives it exactly as it was stored, its body
and `Set-Cookie` headers included, so a session with fewer permissions, or on another device, would receive what the
first one got. Leave `cookie` out only on the same condition, and keep any other header that your responses depend on.

**Turning `key_scope` on, changing it or turning it off.** When upgrading from 0.3.x or 0.4.0 to 0.4.1 with `key_scope`
unset and other options unchanged, requests whose header names are all lowercase keep their storage keys and signatures:
processes with and without the upgrade share locks and stored responses for such requests, so you can upgrade them one
at a time. Before 0.4.1, idemptx found the `Idempotency-Key` and the headers in `signature_headers` under lowercase
names only: if a server or a middleware gives your application names in another case, read [Upgrading from
0.4.0](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040) before you upgrade. An upgrade
from 0.2.x is different: 0.3.0 and later do not read the responses and locks that 0.2.x stored, so follow the [upgrade
steps in the changelog](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x) before
deploying. Setting `key_scope` on an endpoint, changing what it returns or removing it changes the keys of that
endpoint's requests: an attempt sent before the change and its retry after it no longer share a lock or a stored
response, so the retry runs the endpoint again, even while the first attempt is still running. idemptx never looks a
request up under both keys (no dual reads): it cannot check both atomically, and a response stored without a scope does
not record whose it was. Waiting for `lock_ttl` or `key_ttl` to pass does not make the change safe either: a request
keeps its lock for as long as it runs, and a client may retry later than `key_ttl`. So:

- Change every process that serves the endpoint together, or route requests so that all attempts of an operation reach
  processes with the same setting: processes with different settings do not see each other's locks.
- Make the change while no request of the endpoint is in progress, or keep sending the requests of operations started
  before the change to processes with the old setting, for as long as clients may retry them.
- Protect what must not happen twice in the system that records it as well, as described under
  [Known limitations of the lock](#known-limitations-of-the-lock), so that a retry that runs the endpoint again cannot
  repeat its side effect: record a unique ID of the operation in the same database transaction, or give a payment
  provider that supports idempotency keys an ID of the operation. Pass it the `Idempotency-Key` as it is only if the
  provider keeps keys apart by the same identity as your scope, e.g. each tenant has a provider account of its own:
  through an account that several tenants share, two tenants that send the same key would get one operation's result.
  Otherwise, pass an ID that differs between tenants and between operations and stays the same for every attempt,
  such as `json.dumps([tenant_id, idempotency_key])` or the ID of an order that the client sends with each attempt.
- Operations started before the change keep their downstream ID: if what you pass to the provider changes with the
  setting, keep passing the earlier ID for the retries of those operations, whether you turn `key_scope` on or turn it
  off again.

### Lock and concurrency

See [Lock and concurrency](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#lock-and-concurrency).

### Storage failures

See [Storage failures](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#storage-failures).

### Logging

See [Logging](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#logging).

---

## 🤝 Coalescing concurrent requests without an Idempotency-Key

See [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md).

### What it does, and what it does not

See [What it does, and what it does not](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#what-it-does-and-what-it-does-not).

`@coalesce()` makes concurrent identical `GET` and `HEAD` requests without an `Idempotency-Key` share one run of the
endpoint: while one of them runs it, the others with the same key wait, and each gets a copy of its response, instead of
running the endpoint again. It helps an endpoint that is slow or expensive to run, such as a report or a call to another
service, when many clients ask for the same thing at the same time. It is opt-in, per route.

- **It is not idempotency.** Nothing is cached: a request that arrives once the response has been handed out runs the
  endpoint again. It cannot keep a write, such as a payment, from happening twice; use `@idempotent` for that.
- **It is best effort.** When a response cannot be shared, the endpoint raises, a request's `wait_timeout` runs out or
  `max_in_flight` keys are coalesced already, the request runs the endpoint itself. `@coalesce` never answers with an
  error of its own.
- **Requests are coalesced within each event loop**, that is within each worker process, usually: a request that arrives
  at another worker runs the endpoint there. With a Redis `storage_backend` whose server runs Lua scripts, they are also
  coalesced across workers and pods: see [Across workers and pods](#across-workers-and-pods).

- <a name="example"></a>[Example](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#example)

### Which requests are the same

See [Which requests are the same](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-requests-are-the-same).

**`ignore_headers`** leaves headers out of the key, such as tracing headers that differ on every request and would keep
any two requests apart: `traceparent`, `tracestate`, `baggage`, `x-request-id`, `x-amzn-trace-id`, `cf-ray`,
`x-cloud-trace-context`, `sentry-trace`. Leave out only headers that your responses do not depend on. `authorization`,
`proxy-authorization`, `cookie`, `host` and `x-api-key` cannot be left out (`ValueError` when the decorator is applied).

**`key_scope`** takes a function with the same contract as `@idempotent(key_scope=...)`, described under
[Isolating keys per user or tenant (`key_scope`)](#isolating-keys-per-user-or-tenant-key_scope): requests with different
scopes never share a response. The scope partitions requests; it does not authorize them. Authenticate and authorize in a dependency,
and have `key_scope` read the identity that the dependency verified. It is called once for each request that may be
coalesced, after `key_func`; an `HTTPException` that it raises reaches the client as it is, and anything else it raises
or returns that is not a valid scope makes the request fail with a `500`, as with `@idempotent`. The headers stay in the
key with a scope: users of one tenant whose credentials differ still do not share a response.

**`key_func`** takes a function of the `Request`, sync or async like `key_scope`, whose result stands for the raw query
string in the key, e.g. the query parameters sorted, without tracking parameters such as `utm_source`. It replaces the
query and nothing else: the method, the path, the headers, the scope and the body stay in the key. If it returns `None`,
the request runs the endpoint itself. It must return a string of at most 4,096 bytes in UTF-8 that is not blank, or
`None`; its errors are handled as those of `key_scope`. If credentials travel in the query (`?api_key=...`), the result
must keep them.

**`public=True`** declares that the response does not depend on who asks: the key holds only the `Host`, `Accept`,
`Accept-Encoding` and `Accept-Language` headers, so requests from different users and with different credentials share
it. Two protections come with it: a `3xx` response, whose `Location` may differ between users, and a response with
`Cache-Control: private` (a warning is logged once per endpoint) are never shared. It cannot be combined with
`key_scope`, nor with `ignore_headers` unless that is empty (`TypeError`). Use it only for responses that are the same
for everyone, such as a public catalog.

**Identity that is not in the headers.** A client certificate (mTLS), the client's address, an identity header that a
proxy adds and that you left out with `ignore_headers`, or a token in the query that `key_func` drops: requests that
differ only there have the same key and share a response. Put such an identity in the scope with `key_scope`. idemptx
cannot tell every way an application identifies its clients. Anonymous requests that are the same in every respect are
coalesced, as intended.

- <a name="which-responses-are-shared"></a>[Which responses are shared](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-responses-are-shared)
- <a name="waiting-deadlines-and-cancellation"></a>[Waiting, deadlines and cancellation](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#waiting-deadlines-and-cancellation)
- <a name="with-idempotent"></a>[With `@idempotent`](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#with-idempotent)

### Freshness and scope

See [Freshness and scope](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#freshness-and-scope).

A group of requests closes when the response of its run is handed out: a request that arrives from then on starts a new
run. So a response is at most one run of the endpoint old. A request that arrives while an identical one runs gets that
one's response, even if a write happened in between: this is what coalescing means. To read what a client has just
written, send a request that is not coalesced, e.g. have `key_func` return `None` for it.

Without a Redis `storage_backend`, or with one whose server runs no Lua scripts, requests are coalesced per event loop.
With several workers, each worker runs the endpoint once for each group of concurrent requests that reaches it.

With one that runs them, a group of requests in several processes closes in Redis, in one script, before any of them
gets the response: a request that arrives from then on, in any process, starts a new run. The run publishes its response
in Redis only once it closed, after handing it out, for 2 seconds, and only if requests of other processes joined it
before it closed: only those get it. If closing the run fails, or takes longer than 100 ms in all (every round trip of
it included, two more when Redis has lost the script), the response is handed out all the same and nothing is published:
the requests of other processes that waited for the run, and a request that joins it in Redis before Redis knows that it
closed, go on to a new run. This holds as long as Redis keeps its data: if its state goes back in time, because its
clock was set back while it lost the counter of a group's runs, it was restored from an older snapshot, or a failover
lost writes it had acknowledged, a run that was handed out already can be started again in Redis, and a request that
joins it gets that response. Keep the clock of the Redis server from stepping back (have NTP slew it), and do not
restore the Redis that coalescing uses from an old snapshot. While Redis fails, each worker coalesces its own requests
only, and two workers may each run the endpoint for the same group of requests.

- <a name="limitations-of-coalescing"></a>[Limitations of coalescing](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#limitations-of-coalescing)

### Across workers and pods

See [Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods).

**What to put in `namespace`.** idemptx tells routes apart by their path as declared (`/{x:int}` and `/{x:str}` are two
routes), the module and qualified name of the endpoint, and the route's response model (a generic one, such as
`Page[Item]` with Pydantic 2, by its model and the module and name of each argument) and settings. It cannot see the
rest of what makes two responses differ: the logical app, its data source, the region and environment of the deployment,
the version of the response format. Put those in `namespace` (at most 1,024 bytes in UTF-8; it goes into the Redis keys
hashed), and change it when old and new processes of a rolling deploy must not share responses. Two apps that one
factory builds with the same routes need a namespace each if they read different data:

```python
def create_app(region: str) -> FastAPI:
    app = FastAPI()

    @app.get('/products')
    @coalesce(storage_backend=redis_backend, namespace=f'catalog/{region}/prod/v3')
    async def products(request: Request) -> list[Product]:
        return await list_products(region)

    return app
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

See [Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md).

| Supported             | Tested in CI                                                                |
|-----------------------|-----------------------------------------------------------------------------|
| redis-py `>=4.5.5,<9` | 4.5.5, the newest 5.x, 6.x and 7.x, and the newest release the range allows |
| Redis server 7.x, 8.x | `redis:7-alpine` and `redis:8-alpine`, standalone                           |
| Backends              | `RedisBackend` (sync) and `AsyncRedisBackend` (`redis.asyncio`)             |
| Client settings       | RESP2 and RESP3 (`protocol=2` / `3`), `decode_responses` on or off          |

idemptx uses the client you pass in as it is: it never changes its protocol, retries, timeouts or pool. What
follows is what those settings mean for it.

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

- **Memory limit and eviction**: every key idemptx stores has a TTL (`key_ttl` for a cached response, `lock_ttl` for
  a lock), so once Redis reaches `maxmemory`, any `maxmemory-policy` but `noeviction` can evict them, the `volatile-*`
  policies included. An evicted response lets a retry run the endpoint again. An evicted lock lets a retry run it
  while the first request is still running it; the first request logs `Lost idempotency lock ...` if its endpoint is
  still running at its next refresh. In a test with Redis 7.4 and 8.12 filled past `maxmemory`, every evicting policy
  evicted stored responses, and all but `allkeys-lfu` and `volatile-lfu` also evicted the lock of a request whose
  endpoint was running, so that a retry ran the endpoint a second time.

  So use `maxmemory-policy noeviction` on the Redis that idemptx uses, ideally a Redis of its own: the policy applies
  to the whole server, so it cannot be shared with a cache that relies on eviction. Set `maxmemory` with room to spare
  above the estimate in [Choosing `key_ttl`](#choosing-key_ttl), and alert well before `used_memory` (in
  `INFO memory`) reaches it; `evicted_keys` (in `INFO stats`) must stay at 0. Redis defaults to `noeviction`, but a
  server set up as a cache may not, and the default parameter group of Amazon ElastiCache uses `volatile-lru`
  ([Engine specific parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html)):
  check `CONFIG GET maxmemory-policy`, or your service's settings.
- **Not tested and not supported**: Redis Cluster, Redis Sentinel, TLS (`rediss://`), the hiredis parser and client-side
  caching, for `@coalesce` as for `@idempotent`. On Redis Cluster in particular, the `WATCH`/`MULTI` fallback of the
  lock does not work, and the lock scripts need a request's cache entry and lock in the same slot: keys put the
  idempotency key in a `{...}` hash tag for that, which a `prefix` containing `{` or `}` breaks. Keep braces out of
  `prefix`.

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

See [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md).

- **What is replayed**: the exact body bytes, status code and headers, in their original order (repeated headers such as several `Set-Cookie` included). Only `Content-Length` is not stored: it is recomputed from the body and comes after the stored headers. `StreamingResponse` and `FileResponse` are never cached: they are passed through and a warning is logged once per endpoint, so retries run the endpoint again. Raised exceptions (e.g. `HTTPException`) are not cached either.
- **Status codes**: 5xx responses are not cached by default, so a retry runs again. Use `cache_status_codes` to choose what is cached, e.g. `cache_status_codes=range(200, 300)` or `range(100, 600)` to cache everything. A retry after a response that was not cached, or after the endpoint raised an exception, runs the endpoint again, and so repeats whatever the first attempt did before it failed, e.g. a charge whose confirmation was lost: pass the `Idempotency-Key` on to the service that makes such a change if it supports idempotency keys, or deduplicate where the change is recorded. With `key_scope`, pass the key on as it is only if that service keeps keys apart by the same identity as the scope (see *Turning `key_scope` on, changing it or turning it off*).
- **Request signature**: the method, path, query parameters (sorted by name), the raw body and the headers listed in `signature_headers` (default: `('authorization', 'cookie')`). Other headers (`User-Agent`, tracing IDs, ...) may change between retries. With `validate_signature=False` no signature is computed and new responses get no `X-Idempotency-Signature`.
- **Isolation between users**: without `key_scope`, the cache key is only the method, the path and the `Idempotency-Key`; it does not include the user. What keeps one user from getting another user's cached response (body and `Set-Cookie` included, replayed as is) when both send the same key is then the signature check, which only works if the credentials are in `signature_headers`. With `key_scope`, requests with different scopes never share a cached response, and what follows applies only to requests with the same scope (see [Isolating keys per user or tenant (`key_scope`)](#isolating-keys-per-user-or-tenant-key_scope)):
  - `Cookie` is in the default so that cookie-based sessions are isolated the same way as `Authorization`: another user reusing the key gets `ConflictRequestException` (a 422 with `install_exception_handlers`) instead of the first user's response.
  - The cost: a retry whose `Cookie` header changed (for example because the first response set a new cookie, or a tracking cookie changed) also gets `ConflictRequestException` (422). You can narrow the list, e.g. `signature_headers=('authorization',)`, but then you must make sure an `Idempotency-Key` is never shared between users (e.g. clients generate random keys and do not reuse them), or that different users always have different scopes with `key_scope`.
  - `Authorization` has the same cost: a client that renews its access token between two attempts of a request, as OAuth and JWT clients do when a token expires, sends the retry with another `Authorization` header, and that retry also gets `ConflictRequestException` (422), although it comes from the same user. To avoid it, send every attempt of a request with the same token while it is valid, e.g. by renewing a token that is about to expire before the first attempt rather than between attempts. Leaving `authorization` out of `signature_headers` avoids it as well, but then, as with `Cookie`, you must make sure an `Idempotency-Key` is never shared between users. With `key_scope` set to the authenticated user, different users never share a key, and you can leave `authorization` out if a stored response may go to every token and session of the same user: the retry receives it exactly as it was stored, `Set-Cookie` included, whatever the permissions of its own token or session (see *`signature_headers` with `key_scope`*).
  - If clients authenticate with another header (an API key, a tenant header, ...), add it to `signature_headers`. Without `key_scope`, an empty list or `validate_signature=False` gives no isolation at all.
  - Clients should generate a random, unpredictable key for each operation, such as a UUID v4. A key that can be predicted, such as an order number, can also be used by another client, with the same method and path. With the default `wait_timeout=0`, the second of two requests with the same key gets `409` while the first runs. Once the first one's response is stored, and until it expires (`key_ttl`), the second gets `422` if their signatures differ and `validate_signature` is on (the default); otherwise the first one's response is replayed to it. In neither case does the second request run. So another client that uses the key first keeps the request it was meant for from running, and one that uses it later can receive that request's response if their signatures match, as when a key is shared between users. With `key_scope`, only a client with the same scope can do this: a client with another scope that uses the key runs a request of its own.
  - For isolation that does not depend on the signature, set `key_scope` to an identity that your application authenticates, such as the user or the tenant: requests with different scopes then never share a lock or a cached response, even with an empty `signature_headers` or `validate_signature=False`.
- **Upgrading from 0.2.x**: 0.3.0 does not read the responses and locks that 0.2.x stored, so the two must not serve the same requests at the same time. Follow the [upgrade steps in the changelog](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x).

### Known limitations of the lock

See [Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock).

The lock is a lease: it lives for `lock_ttl` unless the request that holds it refreshes it in time. idemptx starts the
endpoint only while its request's lease is valid, but a lease cannot make the endpoint's side effects happen exactly
once. If something must never happen twice (charging a card, shipping an order), enforce it also in the system that
stores that side effect, for example with a unique constraint on the idempotency key (with `key_scope`, on the key
together with the identity in the scope, such as the tenant ID) in the same database transaction, or with fencing
tokens checked by that system.

---

## 📄 License

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
