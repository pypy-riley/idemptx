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
  request that reuses a key gets the cached response, whoever sends it (with `key_scope`, any request with the same
  scope).
- `signature_headers` (default `('authorization', 'cookie')`): Request headers (case-insensitive) included in the
  signature. With the default, a request that reuses a key with other credentials (another user's token or session
  cookie) gets a 422 instead of the first response, unless `key_scope` gives the two requests different scopes: the
  second one then runs as a new request. Users who send the same credentials, such as an API key that a team shares,
  have the same signature. Read *Isolation between users* under Limitations below before narrowing it, and add any
  other header your clients authenticate with. It must be a sequence of names, not a single string.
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
- `key_scope` (default `None`, keyword-only): A function that takes the request and returns its scope: a string that
  is not blank and can be encoded as UTF-8, such as the ID of the authenticated user or tenant. Requests with
  different scopes never share a lock or a cached response. It is called once for each request with an
  `Idempotency-Key`. With `None`, keys are the same as without this option. See
  [Isolating keys per user or tenant (`key_scope`)](#isolating-keys-per-user-or-tenant-key_scope).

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

### Isolating keys per user or tenant (`key_scope`)

Without `key_scope`, a request is stored under its method, its path and its `Idempotency-Key`, so the requests of two
users who send the same key share one lock and one cached response: only the signature check keeps the second user
from receiving the first one's response (see *Isolation between users* under Limitations). With `key_scope`, each
request is also stored under its scope, a string that a function of yours returns for it, such as the ID of the
authenticated user or tenant. Requests with different scopes never share a lock or a cached response, whatever their
signatures: each user or tenant runs the endpoint once for each of its keys, and gets its own responses.

The function takes the `Request` and nothing else. idemptx calls it once for each request with an `Idempotency-Key`,
after the middleware and the endpoint's dependencies have run, and before it reads the cache or takes the lock.
FastAPI does not resolve the function's parameters, so it cannot declare dependencies of its own: it reads an identity
that your authentication has already verified, from `request.state` or `request.user`. FastAPI gives what a
dependency returns to the endpoint only, so a dependency has to put the identity in `request.state` as well. To leave
your authentication dependency as it is, wrap it in one that does:

```python
from dataclasses import dataclass

from fastapi import Depends, Request
from idemptx import idempotent


@dataclass(frozen=True)
class User:
    id: str  # stable, unique and never reused, e.g. the user's primary key


def get_current_user(request: Request) -> User:
    ...  # your authentication: verify the token or session, or raise HTTPException(status_code=401)


def payment_user(request: Request, user: User = Depends(get_current_user)) -> User:
    # Share the user that get_current_user verified with user_scope.
    request.state.payment_user = user
    return user


async def user_scope(request: Request) -> str:
    user = getattr(request.state, 'payment_user', None)
    if not isinstance(user, User):
        raise LookupError('payment_user did not run for this request')
    if not isinstance(user.id, str) or not user.id.strip():
        raise ValueError('the user has no valid ID')
    return f'user-v1:{user.id}'


@app.post('/payments')
@idempotent(storage_backend=redis_backend, key_ttl=24 * 60 * 60, key_scope=user_scope)
async def create_payment(request: Request, user: User = Depends(payment_user)):
    return {'status': 'paid', 'user': user.id}
```

`get_current_user` could set `request.state` itself, but tests that replace it with
`app.dependency_overrides[get_current_user]` would then skip that step, and their requests with a key would get a
`500`. A dependency that wraps it, such as `payment_user`, keeps working with those overrides. If the endpoint asks for
the user with `Security(get_current_user, scopes=[...])` (OAuth2 scopes, which have nothing to do with `key_scope`),
have the wrapping dependency use `Security` with the same scopes, and don't add another dependency on
`get_current_user` without them: FastAPI would then authenticate each request twice.

The function must take the `Request` as its only parameter (it may also take `*args` and `**kwargs`), or `@idempotent`
raises `TypeError` when it is applied. Any other parameter is refused, whatever its default or annotation, unless a
`functools.partial` binds it: FastAPI does not resolve it, so a `Depends(...)`, a `Header()` or a pydantic `Field()` in
it would stay the same for every request, and so would the scope. The same goes for a function behind `functools.wraps`,
a bound method and its `__call__`, and the `__call__` of an object: idemptx follows the call to the function that runs
and reads its parameters from its code, without reading or evaluating annotations or running any other code of yours,
such as a `property` or a `__repr__`. It refuses what it cannot follow: a function or another callable object written in
C, such as `len`, an `lru_cache` wrapper, or `operator.call` and `Context.run`, which would pass the `Request` on to
code that idemptx cannot check (`operator.attrgetter`, `itemgetter` and `methodcaller` aside, which take the `Request`
alone); a `__call__` that a `property` computes; a subclass of `partial` that overrides `__call__`; a `partial` set as a
class's `__call__` (write `staticmethod(partial(...))` instead); and a call that leads back to itself, takes more than
64 steps (each partial, method, object and wrapper on the way, and the function it ends in) or binds more than 256
arguments. To call a function through one of these, make the call in a function of your own. To give the function
another value, such as a prefix, don't make it a parameter with a default: `def user_scope(request, prefix='user-v1')`
is refused. Define the function in a closure instead, e.g. in a `def make_scope(prefix)` that returns it, or bind the
value with `functools.partial`, leaving one position, for the `Request`: by keyword, such as
`partial(scope, prefix='user-v1')` for `def scope(request, prefix)`; by position, such as `partial(scope, 'user-v1')`
for `def scope(prefix, request)` (a parameter before the `Request` can only be bound by position); or, on Python 3.14
and later, by position after a `functools.Placeholder` that holds the `Request`'s place, such as
`partial(scope, Placeholder, 'user-v1')` for `def scope(request, prefix)`. The `partial` must bind every parameter but
the `Request`, and none of them to a `Depends(...)`, a `Header()` or any other value that FastAPI would resolve.

With Starlette's `AuthenticationMiddleware`, the function can read `request.user`. Check that the user is
authenticated and has an ID: an anonymous request has an `UnauthenticatedUser`, whose `display_name` is `''`, so
`f'user-v1:{request.user.display_name}'` would give every anonymous request the same scope, `'user-v1:'`.

```python
from fastapi import HTTPException
from starlette.authentication import SimpleUser


def require_user(request: Request) -> None:
    if not request.user.is_authenticated:
        raise HTTPException(status_code=401)


async def user_scope(request: Request) -> str:
    user = request.user
    if not user.is_authenticated or not isinstance(user, SimpleUser) or not user.username.strip():
        raise LookupError('no authenticated user')
    return f'user-v1:{user.username}'  # the user's ID, as your AuthenticationBackend sets it


@app.post('/orders', dependencies=[Depends(require_user)])
@idempotent(storage_backend=redis_backend, key_scope=user_scope)
async def create_order(request: Request):
    return {'status': 'created'}
```

With the default signature check (`validate_signature=True`) and `install_exception_handlers(app)`, a request goes as
follows:

| Request                                                     | What happens                                                                                                                                                                                                       |
|-------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| No `Idempotency-Key`                                        | `key_scope` is not called. With `required=True`, a `400`; with `required=False`, the endpoint runs, with no lock and no caching.                                                                                   |
| `key_scope` raises an `HTTPException`                       | That exception's response, e.g. a `401` with its `WWW-Authenticate` header, and nothing in idemptx's log. The request does not read the cache, take the lock or run the endpoint.                                  |
| `key_scope` raises anything else, or returns no valid scope | A `500` (a `RuntimeError`, whether `install_exception_handlers` is used or not), and an error in the log. The request does not read the cache, take the lock or run the endpoint.                                  |
| Cancelled while `key_scope` runs                            | The cancellation goes through, and nothing in idemptx's log. The request does not read the cache, take the lock or run the endpoint.                                                                               |
| Same scope and key as a stored response                     | The stored response is replayed (`X-Idempotency-Status: hit`), or a `422` if the request's signature differs from the stored one's. While the first request runs: a `409`, or a wait with `wait_timeout`.          |
| Another scope, same key                                     | A new request (`new`): it does not wait for, conflict with or replay the other scope's request.                                                                                                                    |

A valid scope is a string that is neither empty nor whitespace only, and that can be encoded as UTF-8: a string with
a lone surrogate, for example, is not one. Without `install_exception_handlers`, the `400`, `409` and `422` are `500`s
(see [Error Responses](#-error-responses)). With `validate_signature=False`, a request with the same scope and key as
a stored response gets that response, whatever its signature.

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
- **The same scope for every attempt.** A retry must get the scope of the first attempt, or it runs the endpoint
  again: don't derive it from anything that changes between attempts, such as the token, a session ID or the time.
- **Say what the scope identifies, with a version.** Start it with the kind of identity and a version, such as
  `user-v1:<id>` or `tenant-v1:<id>`, so that IDs of different kinds, or of an ID scheme you replace, never give the
  same scope. If the scope combines several values, validate each one, then combine them unambiguously, e.g.
  `json.dumps(['user-v1', tenant_id, user_id])`.
- **`request.state`, not a `ContextVar`.** A plain `def` dependency runs in a worker thread, and a `ContextVar` that it
  sets is lost when it returns. Pass the identity in `request.state`.
- **Leave the body alone.** Don't read the request with `request.stream()` or `request.form()` in the function: idemptx
  could not read the body again for the request signature.
- **A `Request` parameter.** As with any endpoint of `@idempotent`, the endpoint needs a parameter annotated as
  `Request`; the function gets that request.
- **Mounted applications.** A sub-application mounted with `app.mount(...)` does not run the dependencies of the
  application it is mounted in (`FastAPI(dependencies=[...])`): declare the dependency that sets `request.state` on the
  sub-application or on its routes, or each of its requests with a key gets a `500`. Middleware does cover mounted
  applications.
- **`async def`, unless it blocks.** An `async def` function runs on the event loop, and so do a `partial` or a bound
  method of one and an object whose `__call__` is one: idemptx reads that from the code of the function that the call
  ends in. A plain `def` function runs in a worker thread, at most 40 at a time per event loop, apart from the
  threadpool that runs plain `def` endpoints and dependencies. It cannot be interrupted: it keeps its thread until it
  returns, even once its request is cancelled, and a request that an anyio cancel scope cancels ends only then. A
  function that only reads `request.state` or `request.user` is best written as `async def`. If the function returns an
  awaitable, idemptx awaits it once. A `Task` or a `Future` that it returns stays the application's: idemptx never
  cancels it, even when the request is cancelled. A coroutine that it returns and that has not started when the request
  is cancelled is closed. It runs for each request with a key, replays included, so keep it fast and free of side
  effects.
- **Privacy.** idemptx only hashes the scope into the key: it neither logs nor stores it. When the function fails
  (raises anything but an `HTTPException`, which reaches the client as it is and is not logged, or returns no valid
  scope), idemptx logs one error with the function's name, the HTTP method, the route's own path template, what went
  wrong and the type of the exception or of the value returned, e.g.
  `key_scope user_scope failed for POST /payments: raised (LookupError)`, but not the scope, the request's actual path,
  the exception's message or its traceback. The path template is that of the route in its own application: for an
  application mounted with `app.mount('/tenants/{tenant}', ...)`, the part of the path that the mount matched, such as
  the tenant's name, is not logged.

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

- A request takes a lock on its key (the method, the path and the `Idempotency-Key`, and its scope with `key_scope`)
  before it runs the endpoint, and checks the cache once more after taking it, so a response stored in the meantime is
  replayed instead.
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

idemptx reports what needs attention, such as `Lost idempotency lock ...`, a response it could not store or a
`key_scope` that failed, as warnings and errors of the `idemptx` logger and the loggers below it (`idemptx.decorator`,
...). If your application does not configure logging, Python prints them through its last-resort handler: the message
alone, without time, level or logger name. uvicorn's default logging setup only covers uvicorn's own loggers. A minimal
setup, run when your application starts:

```python
import logging

logging.basicConfig(format='%(asctime)s %(levelname)s %(name)s: %(message)s')
```

---

## 🤝 Coalescing concurrent requests without an Idempotency-Key

### What it does, and what it does not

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

To see how much it saves, set the `idemptx.coalescing` logger to `DEBUG`: it logs one line for each group of requests
with the same key (a request that no other joined is a group of its own), once the group closes, with the method, the
route's path template, how many requests waited, how many got the shared response and how many times the endpoint
started for the group (more than once if the request running it was cancelled), but nothing of the requests themselves.
With a Redis `storage_backend`, it also says how many times the group tried to claim its run in Redis, whether the claim
reached Redis or not: that is not the number of commands sent. The share of requests that got the shared response, among
those that could be coalesced, is what it saved; watch the p95 and p99 latency as well.

### Example

```python
from fastapi import FastAPI, Request
from idemptx import coalesce

app = FastAPI()


@app.get('/reports/{report_id}')
@coalesce(ignore_headers=('traceparent', 'tracestate', 'x-request-id'))
async def report(request: Request, report_id: int) -> dict[str, int]:
    return await build_report(report_id)
```

Concurrent requests for the same report, with the same credentials and the same headers but for those three tracing
headers, run `build_report` once. As with `@idempotent`, the endpoint needs a parameter annotated as `Request`, and it
may be `async def` or plain `def`.

### Which requests are the same

Only `GET` and `HEAD` requests are coalesced, and among them not those that:

- have an `Idempotency-Key` header, even an empty one;
- have a `Range` header, or a conditional one: `If-Match`, `If-None-Match`, `If-Modified-Since`, `If-Unmodified-Since`
  or `If-Range`;
- have a body of unknown size (`Transfer-Encoding`) or larger than 64 KiB, or whose body a dependency read as a stream;
- whose dependencies changed FastAPI's temporary `Response`, e.g. set a cookie or a status code: each request has its
  own, which a shared response would not carry (a warning is logged once per endpoint);
- call the endpoint outside its route.

These run the endpoint as they would without the decorator. Neither `key_func` nor `key_scope` is called for them,
except when it is the body that keeps a request apart: the body is read after both are called. Two requests that may be
coalesced are the same when they have the same key: the method (`GET` and `HEAD` apart), the URL's scheme, root path,
path and raw path, the raw query string, every request header with its values in their order, the scope that `key_scope`
returns, and the body, within the same application and route. So by default, requests with different credentials
(`Authorization`, `Cookie`, an API key, ...) never share a response, and neither do requests whose other headers differ,
such as `User-Agent` or `Accept-Language`.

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

### Which responses are shared

The request that runs the endpoint gets its own response, as without the decorator. The others get a copy of it only if
it passes every check below; otherwise each of them runs the endpoint itself, all at once. A response is checked only
when requests wait for it: one that nobody waited for is sent as it is, without a warning.

| Response                                                                               | Shared                     |
|----------------------------------------------------------------------------------------|----------------------------|
| Status code in `share_status_codes` (default: `2xx` but `206`, and `5xx`)              | Yes, if it passes the rest |
| `1xx` or `206`, whatever `share_status_codes` says; `3xx` with `public=True`           | Never                      |
| `StreamingResponse`, `FileResponse` or a response class that overrides `__call__`      | No, with a warning         |
| A body that is not `bytes`, `bytearray` or `memoryview`                                | No, with a warning         |
| A `background` task set on the response itself                                         | No, with a warning         |
| `Set-Cookie`                                                                           | No, with a warning         |
| `Cache-Control: private` with `public=True`                                            | No, with a warning         |
| `Vary: *`, or a `Vary` that names more than 16 headers                                 | No                         |
| More than 64 header lines                                                              | No                         |
| A repeated or invalid `Content-Length`, or for `GET` one that is not the body's length | No                         |
| Body and headers larger than `max_response_bytes` (default: 256 KiB)                   | No                         |
| An exception, `HTTPException` included                                                 | Never                      |

A warning is logged once per endpoint and reason. `Vary` and `Content-Length` are checked only if the response has
them; a `Content-Length` of more than 18 digits counts as invalid. A response class that only overrides `render` is
shared. Each request gets a `Response` of its own with the same status code, headers and body, so middleware handles
each response as usual; a `HEAD` response keeps its `Content-Length`. Background tasks that the endpoint adds through
an injected `BackgroundTasks` run once, with its run; those that each request's own dependencies add run for that
request. If the response has a `Vary` header that names headers left out of the key (with `ignore_headers` or
`public=True`), a request whose values of those headers differ from those of the request that ran the endpoint does not
get it, and runs the endpoint itself.

An exception is never shared: each request that waited runs the endpoint itself, and gets its own exception if it fails
again. To keep a failing upstream service from being called by every waiting request, catch its error in the endpoint
and return the error response yourself: a `503` is shared by default.

```python
@app.get('/rates')
@coalesce()
async def rates(request: Request) -> Response:
    try:
        return JSONResponse(await fetch_rates())
    except UpstreamUnavailable:
        return JSONResponse({'detail': 'Rates are unavailable'}, status_code=503)
```

### Waiting, deadlines and cancellation

- **`wait_timeout`** (default `None`, no limit) is how long each request waits for the response of another one, counted
  from when it joins the requests with its key. Each request has its own deadline. A request whose deadline passes runs
  the endpoint itself, and its response goes to no one else. Running out of time makes no error of its own, such as a
  `503`: the request gets what its own run returns. The deadline only limits waiting: it never stops an endpoint that
  runs. It is checked again when the response is handed out, so a request whose deadline passed just before runs the
  endpoint itself rather than get it.
- **The request that runs the endpoint may be cancelled**, by the server or by an anyio cancel scope (a timeout
  middleware, or `BaseHTTPMiddleware` giving up on `call_next`). An `async def` endpoint is then interrupted as without
  the decorator, and the next waiting request runs it, with its own dependencies. This happens at most three times once
  the endpoint has started, so the endpoint runs at most four times for one group of requests; after that, each request
  still waiting runs it itself, and, with a Redis `storage_backend`, the run is released, so that the processes whose
  requests waited for it claim it again. A request cancelled before the endpoint started hands its place on without
  counting.
- **A plain `def` endpoint** cannot be interrupted in its worker thread: a request cancelled once the thread has started
  waits for the endpoint to return, hands its response out to the requests waiting for it (within 5 seconds; past that,
  they run the endpoint themselves), and only then ends. With a Redis `storage_backend`, the response goes to the
  requests of its worker only: see *When Redis fails or is slow*. A request whose deadline passes while it waits for a
  worker thread, before the endpoint started, does not start it: it hands the run on and runs the endpoint itself.
- **`max_in_flight`** (default `1024`, per endpoint and event loop) is how many different keys may be coalesced at once,
  a group of requests that is still handing its response out included. A request with another key then runs the endpoint
  by itself; requests with a key that is coalesced already always wait. It does not limit how many requests wait for one
  key.

### With `@idempotent`

To replay retries that have an `Idempotency-Key` and coalesce concurrent requests without one, stack the two in this
order, and only this one: the route, then `@idempotent(..., required=False)`, then `@coalesce(...)`, then an `async def`
endpoint.

```python
async def tenant_scope(request: Request) -> str:
    return f'tenant-v1:{request.state.tenant_id}'


@app.get('/orders')
@idempotent(storage_backend=redis_backend, required=False, key_scope=tenant_scope)
@coalesce(key_scope=tenant_scope)
async def orders(request: Request) -> list[Order]:
    return await list_orders(request.state.tenant_id)
```

- A request with an `Idempotency-Key` gets `@idempotent` alone, exactly as without `@coalesce`: the lock, the cache,
  `key_scope` and the `409` and `422` responses. A request without one gets `@coalesce` alone, without any lock or cache
  operation. At most one of the two `key_scope` functions is called for each request.
- With `required=True`, every request without a key gets a `400`, so `@coalesce` never coalesces any: a warning is
  logged when the decorators are applied.
- An empty `Idempotency-Key` header counts as no key for `@idempotent` and as a key for `@coalesce`: with
  `required=True` the request gets a `400`; with `required=False` it is neither cached nor coalesced.
- `@coalesce` above `@idempotent`, another decorator between them, or a plain `def` endpoint under both raise
  `TypeError` when applied. A decorator between them is detected if its wrapper names the function it wraps as
  `__wrapped__`, as `functools.wraps` does; one that does not cannot be, and is not supported either. On a method,
  apply both decorators in the class, or both to the method once bound (`obj.method`): `@idempotent` applied to a
  method bound from `@coalesce` raises `TypeError` too, since it would call the endpoint without the object the method
  is bound to.

### Freshness and scope

| Case                                 | What a request gets                                                     |
|--------------------------------------|-------------------------------------------------------------------------|
| Within one event loop                | Never a response that was handed out before the request arrived         |
| Across processes, while Redis works  | The same, unless Redis's data goes back in time (see below)             |
| Across processes, when Redis fails   | The same within each worker; across workers, as without Redis           |
| On a Redis that runs no Lua scripts  | The same within each worker; across workers, as without Redis           |
| A write while an identical read runs | The response of that read, which may have read before the write         |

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

### Limitations of coalescing

- **Waiting requests keep their dependencies.** FastAPI resolves an endpoint's dependencies before the decorator runs,
  so each waiting request holds what its `yield` dependencies opened, such as a database connection, until it ends, and
  still holds it if it runs the endpoint itself once its deadline passed. Many waiting requests can use up a connection
  pool. If the endpoint takes a connection from that pool besides the one its own dependency holds, it may wait for one
  that the waiting requests hold while they wait for it: nothing moves until the pool's timeout or a `wait_timeout`.
  Limit how many requests reach the worker at once, set `wait_timeout`, or take the connection in the endpoint rather
  than in a dependency.
- **Dependencies that change the response.** A request whose dependencies set a status code, a header or a cookie on
  FastAPI's temporary `Response` is not coalesced.
- **Streaming and file responses** are never shared.
- **`Range` and conditional requests** are never coalesced.
- **Request bodies.** 64 KiB only decides whether a request may be coalesced; it does not limit memory. The body of a
  request without a `Content-Length` (over HTTP/2, for one) is read whole into memory by `request.body()` before its
  size is known. Limit the size of request bodies where requests enter, at a proxy you trust.
- **Several workers.** Without a Redis `storage_backend`, each worker coalesces its own requests only: with N workers,
  the endpoint may run N times for one burst of identical requests.

### Across workers and pods

```python
import redis.asyncio as aioredis
from idemptx import coalesce
from idemptx.backend import AsyncRedisBackend

redis_backend = AsyncRedisBackend(aioredis.Redis(host='localhost', port=6379, socket_timeout=1))


@app.get('/reports/{report_id}')
@coalesce(storage_backend=redis_backend, namespace='reports/eu-west/prod/v3', ignore_headers=('traceparent',))
async def report(request: Request, report_id: int) -> dict[str, int]:
    return await build_report(report_id)
```

With a `RedisBackend` or an `AsyncRedisBackend` as `storage_backend`, requests are also coalesced across the workers and
pods that use the same Redis database, the same `prefix` of the backend, the same `namespace` and the same route. The
request that runs the endpoint closes the run in Redis, so that no other request joins it, hands its response out, then
publishes it in Redis, and each process whose requests joined the run before it closed hands it out to them, after
checking it against its own settings, as it checks a response of its own. A response that cannot be shared, or an
exception, reaches the other processes as a sign to run the endpoint themselves. `namespace` is required with
`storage_backend`, and allowed only with it. An `InMemoryBackend` coalesces within each event loop only, as without
`storage_backend`.

**Lua scripts.** Each step in Redis is a Lua script, which Redis runs with no other command in between: coalescing
across processes has no other way to Redis. A server that answers that it does not know `EVALSHA` or `SCRIPT` (one
where they are renamed or disabled) runs none: a warning is logged once for the backend object, which from then on
coalesces its requests within each worker only, as without Redis, for as long as it is used; a new backend object, such
as the one of a process that starts, tries again. A permission that the ACL refuses (`NOPERM`), or any other error, is a
failure like any other (see below), never taken for a server without scripts. The lock of `@idempotent` finds out on
its own whether the same backend runs scripts, and neither finding changes the other.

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

idemptx encodes a response model only from what it knows to be the same in every process: a class, by its module and
qualified name, as long as that module holds that same class under that name (see below); `None`, `Any`, `Union` and
`Literal`; generic aliases such as `list[Item]` or `Item | None`, and generic models of Pydantic 2, by their parts; and
`Annotated` whose metadata it can encode: `None`, bools, ints and strings, and lists, tuples, sets and dicts of them;
the constraints `Gt`, `Ge`, `Lt`, `Le`, `Interval`, `MultipleOf`, `MinLen`, `MaxLen` and `Len` of `annotated_types`
with such values; and pydantic's `Field` whose arguments are such values, and whose constraints are among `gt`, `ge`,
`lt`, `le`, `multiple_of`, `min_length` and `max_length` (with Pydantic 2, other constraints, such as `pattern` or
`strict`, are not encoded, nor is a float, a function or an `AliasPath`). A route whose response model or settings it
cannot encode that way is coalesced within each event loop only, and a warning is logged once: say, one whose response
model is a class defined in a function, a type alias (`TypeAliasType`, or `type Items = ...`), a type variable, a
reference by name or a generic model of Pydantic 1, or holds other metadata in `Annotated`, such as a serializer or a
validator.

A class is found by what its module holds, not by how it was made. One defined at the top level of a module is found,
and so is one that pydantic's `create_model` made, if the module holds it under the name it was made with:
`Page = create_model('Page', ...)`, or `Page = make()` where the function `make` returns `create_model('Page', ...)`
(with Pydantic 1, pass `__module__=__name__`: its classes name `pydantic.main` as their module otherwise). One held
under another name, such as `Rows = create_model('Page', ...)` or `Rows = make()`, is not, nor is a class that a `class`
statement defines in the body of a function (its qualified name holds `<locals>`), even once the function returned it
and the module holds it under its name: its route is coalesced within each event loop only. idemptx checks this again
for each request and before each claim in Redis: from the moment the module holds another class under that name, or
none, the route's requests are coalesced within each event loop only, and never join a group that waits for a run of
another process. What it cannot check is that a name stands for the same class in every process: each process that takes
part in a run, from its claim to the last response handed out, must hold the same class under that name. To change the
class behind a name while other processes still run the old one, as in a rolling deploy, change `namespace` with it (see
above).

|               | `@idempotent`                             | `@coalesce` with Redis                                |
|---------------|-------------------------------------------|-------------------------------------------------------|
| Purpose       | One run per key, replayed to its retries  | One run shared by concurrent identical requests       |
| Redis fails   | The request gets a `500`                  | Coalesced within each worker, no error                |
| Redis is slow | The request waits for it                  | Up to 100 ms an operation, then as a failure          |
| Redis holds   | The response (`key_ttl`) and a lock       | A claim (3 s, renewed), a counter, the response (2 s) |
| Promise       | No second run for a key while Redis works | Best effort (see *Freshness and scope*)               |

**When Redis fails or is slow.** Coalescing fails open: a Redis error, or an operation that takes longer than 100 ms,
never makes a request fail, and the request is coalesced within its worker instead. Each operation has its own 100 ms,
for all its round trips: a claim, a poll, the step that closes a run before its response is handed out, and, in the
background once it was, the publish of that response or the release of the run. Three things are apart here. The 100 ms
is how long the request waits for the operation, which it then gives up on. Once it gave up on it, or once the work the
operation belongs to stopped, idemptx sends no new command for it, such as the `SCRIPT LOAD` and the second `EVALSHA`
that follow a `NOSCRIPT` reply. Once idemptx sees that a request was cancelled, it starts no Redis command for it from
then on, but the release of a run it claimed, or the publish of the response of a run whose closing step it had sent
already, and it stops renewing the claim of a run that no other request of its group can take on: it still waits, within
the 100 ms, for the reply to a command it sent, and applies it, so that a run its claim started goes to another request
of its group, or is released. A cancellation that arrives while idemptx waits itself, for Redis, for the worker thread
of a plain `def` endpoint, or to close a run or hand it on, is seen before the request goes on: from then on, no claim,
poll or closing step starts, nor the `SCRIPT LOAD` and the second `EVALSHA` that follow a `NOSCRIPT` reply, whether the
cancellation has reached the request yet or not. The claim of a run is renewed apart, in a task of its own, which stops
once idemptx sees the cancellation, not the moment the request is cancelled: a renewal, or the `SCRIPT LOAD` that one
needs, that this task starts in between can still reach Redis, and renew the claim, which the request then releases, or
closes, as it would have; the processes whose requests wait for the run claim it again, or get its response. An
`async def` endpoint runs in the request's own task: a cancellation goes into the endpoint's code, and idemptx sees it
only once it comes out of the endpoint; until then, the endpoint still runs, a clean-up in a `finally` block say, and
its claim is renewed as usual. Two cases are left as they are: an endpoint that cancels its own task and then returns
normally, whose run may still be closed and published, and an endpoint that catches the cancellation and raises another
exception, such as an `HTTPException`, which is all idemptx sees, and which it handles as any exception of the endpoint
(a cancellation of an anyio cancel scope that is still pending is taken before the run is closed). A plain `def`
endpoint that a cancelled request was running goes on to its end, and its response still goes to the requests of its
group in its worker, but not to other processes: its run is neither closed nor published, its claim is no longer
renewed, and it is released once the endpoint returned, if it has not expired by then. The processes whose requests
waited for it claim it again once it expired or was released, whichever comes first: another worker may then run the
endpoint while the cancelled request is still running it. A command already handed to redis-py is the client's: it goes
out on a connection of the client's pool, may be sent again as the client's `retry` settings say, and may reach Redis
after the request gave up on it, which the scripts allow for (a claim that comes late starts a new run, never one that
closed, and a write of an owner whose run ended changes nothing). A claim or a poll that fails or takes too long opens a
circuit breaker, which keeps new claims and polls from Redis for 5 seconds (a warning is logged as it opens, and an info
message as it closes again), and lets one through to probe Redis after that. What a run sends to renew, close, publish
or release its claim never opens it, and still goes to Redis while it is open, so that the processes that wait for the
run stop waiting. A process that dies while it runs the endpoint stops renewing its claim, which it renews every second:
3 seconds after the last renewal that reaches Redis, which may be one still on its way as the process died, the claim
expires, and a process whose requests waited claims the run, and runs the endpoint. A group of requests tries to claim a
run in Redis 3 times at most; after that, it runs the endpoint within its worker.

**The client.** Give the client of a sync `RedisBackend` a `socket_timeout`: a call to a Redis that stops answering
keeps one of 40 worker threads per event loop until it times out, and a warning is logged when the decorator is applied
to a client without one. The backend may be the one of `@idempotent`, whose connection pool coalescing then shares; the
keys of the two stay apart (`coalesce:` after the `prefix`). With a `BlockingConnectionPool`, the polls of coalescing
and the lock refreshes of `@idempotent` then wait for the same connections: give coalescing a backend on a client of its
own.

**When it pays off.** A request that nobody else joins costs two Redis round trips (a claim, and the step that closes
the run, which it waits for before it gets its response), and one more each second while its endpoint runs; a run that
other processes joined costs one more, the publish of its response, which the requests of its own process do not wait
for, but those of the other processes do: they get it at their first poll after it; two more for each script that Redis
has to load again, after a restart or a `SCRIPT FLUSH`. A request that waits for a run in another process polls every 10
ms for half a second, then every 50 ms up to 5 seconds, then every 100 ms. An endpoint that takes 50 to 100 ms or more
is where to start measuring, not a threshold: compare the latency with and without, and the share of requests that got
the shared response in the `DEBUG` log.

**One slow pod slows down the others.** Requests that join a run in another pod wait for that pod. Give the endpoint
deadlines of its own for what it calls, since one that never returns keeps its claim alive and the other processes
waiting, and set `wait_timeout`.

**Redis.** Coalescing needs Redis 7 or 8, and one that runs Lua scripts: the claim script reads `TIME` before it writes,
which Redis replicates as the script's effects since Redis 7. *Redis Compatibility* lists the permissions it needs. For
each group of requests, Redis holds a few short keys: the claim of the run (up to 3 seconds, renewed while it runs), a
counter of runs (5 seconds after its last write), and, once a run that other processes joined has closed, a mark that
its response replaces (up to 3 seconds), then the response, about a third larger than its body and headers, for 2
seconds. Plan memory for the largest responses of your routes in flight at once, and alert on eviction as for
`@idempotent`.

If coalescing at the edge suits you better, proxies and CDNs offer it too, such as `proxy_cache_lock` in nginx.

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
  4.5.4, on the `WATCH`/`MULTI` fallback of the lock described below).
- **Lua scripting**: lock operations run as Lua scripts (`EVALSHA`, and `SCRIPT LOAD` when the server
  answers `NOSCRIPT`, e.g. after `SCRIPT FLUSH` or a restart). Only a server that does not know these commands at
  all gets the fallback, for the lock only: a warning is logged once and equivalent `WATCH`/`MULTI`/`EXEC`
  transactions run instead. An ACL that denies them (`NOPERM`) is not worked around: the operation raises. *ACL
  permissions* below lists what a Redis user needs. `@coalesce` has no fallback: see its item below.

  The fallback sends the reads and commands of each transaction on the connection that its `WATCH` was sent on, or not
  at all. When that connection has to connect again in between (the application called `disconnect()` on the client's
  connection pool, say), idemptx refuses, so that nothing it refused is sent on a new connection, and starts the
  operation over from the `WATCH`. It starts it over as well when the connection fails during the transaction (a
  connection error or a timeout, which redis-py raises `WatchError` for while watching). These connection problems count
  together, three restarts at most: the fourth makes the operation raise `redis.ConnectionError`, a storage failure (see
  *Storage failures*). A watched key that changed, or a `WatchError` that a response callback of the application raised,
  does not count: it starts the operation over as often as it happens, as before. That `redis.ConnectionError` does not
  mean that nothing was written: each `MULTI` ... `EXEC` sent before may have run, under its own `WATCH` and on the
  connection of that `WATCH`, and only its reply been lost (up to four, one per `WATCH`, when every reply is lost), so
  the outcome is unknown.

  For the time of a transaction, idemptx sets `connect`, `connect_check_health` and `retry` on its connection object:
  the connection refuses to connect, and the client's retry policy takes no part, so that redis-py sends no command of
  the transaction again on its own (from redis-py 5.0.2 on, a client that retries on `WatchError`, or on any exception,
  sends `MULTI` ... `EXEC` again without the `WATCH` once `EXEC` found a watched key changed). This also changes which
  errors redis-py turns into a `WatchError` during the transaction: a connection error or a timeout while watching,
  whatever errors the client's policy lists, so that a reply lost then is a connection problem, which makes the
  operation start over, even when the client retries on `TimeoutError` only, say. How other errors come out is up to
  redis-py: a `ValueError` that a response callback of the application raises once `MULTI` ... `EXEC` ran comes out
  once, and the transaction took effect once. The rest is left to redis-py: the commands that set up a new connection,
  those of the application's connect callbacks, the `UNWATCH` that ends the transaction, and the client's retry policy
  once the connection is back in the pool. A `connection_class` of your own must connect through `connect` and
  `connect_check_health` only, as redis-py's connections do, and let these and `retry` be set on its objects. If they
  cannot be set, the operation raises `TypeError` before anything of the transaction is sent; a request may hold its
  lock by then (taken with `SET NX`, which needs no transaction) and fail when it confirms or releases it, and the lock
  then stays until its `lock_ttl` ends, as for any storage failure.

  Changing the client's retry policy during a transaction is not supported: call `set_retry()` on the client when no
  lock operation is in progress. `set_retry()` sets the policy on the connections in use too, so that one called during
  a transaction applies to the rest of it, and stays once it is over. Each refusal still counts, even when the new
  policy turns it into a `WatchError`, and a watched key that changed may then count as well: the new policy may run
  into several refusals before it gives control back, each of which counts, so that the operation may give up sooner. A
  connection that fails (a connection error or a timeout) during the transaction in which the policy changed may not
  count, though, so that the operation may start over more than three times: the limit of three restarts holds only
  while the client's settings stay as they are. A new policy that retries every exception without end may keep the
  operation in the client's own retries, out of idemptx's reach, as that setting does for any command.
- **ACL permissions**: idemptx only uses keys that start with its `prefix` (`idempotency:` by default). It runs
  `GET`, `SET`, `DEL`, `PEXPIRE` and `EXISTS`, some of them inside its Lua scripts (Redis checks the commands a script
  runs against the user's permissions too), and `EVALSHA` and `SCRIPT LOAD` to run the scripts. A Redis user for
  idemptx needs these permissions and no others (with your own password, and your `prefix` in the key pattern):

  ```text
  ACL SETUSER idemptx on >password ~idempotency:* +get +set +del +pexpire +exists +evalsha +script|load
  ```

  On a server without Lua scripting, the fallback of the lock runs `WATCH`, `MULTI`, `EXEC` and `UNWATCH` instead of
  the scripts, so it needs `+watch +multi +exec +unwatch` in place of `+evalsha +script|load`. These are the commands of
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
- **`@coalesce` with a Redis `storage_backend`** runs Lua scripts as well, and nothing else: no transaction, and no
  fallback on a server without Lua scripting, where it coalesces within each worker only (a warning is logged once; see
  *Across workers and pods*). It uses only keys under the backend's `prefix`, and runs `EVALSHA`, `SCRIPT LOAD`
  (when the server answers `NOSCRIPT`), and in its scripts `GET`, `SET`, `DEL`, `PEXPIRE`, `EXISTS`, `TYPE`, `STRLEN`,
  `PTTL` and `TIME`: a Redis user for it also needs `+type +strlen +pttl +time`, besides those above. It needs no
  `INCR`, nor `WATCH`, `MULTI` or `EXEC`. A refused command makes the operation fail, which coalescing handles as any
  Redis failure, never as a server without scripts: without `SCRIPT LOAD`, say, coalescing works until the server loses
  its scripts (a restart, a `SCRIPT FLUSH`), then fails at each operation whose script it has to load again.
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

- **Request parameter**: the endpoint needs a parameter annotated as `Request`; its name does not matter. Both `async def` and plain `def` endpoints are supported (plain functions run in the threadpool, as in FastAPI).
- **Return values**: a `Response` you return is cached as is. Any other value (dict, list, Pydantic model) is serialized by the decorator the way FastAPI would, using the route's `response_model` (with its `response_model_include` / `exclude` / `by_alias` / `exclude_*` options), `response_class` and `status_code`. Status code, headers and cookies set on FastAPI's temporary `Response`, by the endpoint (`response: Response`) or by its dependencies, are applied exactly as FastAPI does, and a 5xx set there is not cached. To get that response even when the endpoint does not declare it, the decorator adds a hidden keyword-only parameter (`_idemptx_response`, with a numeric suffix if the endpoint already has a parameter of that name) to the signature FastAPI inspects; it does not appear in the OpenAPI schema. As in FastAPI, changes made to that temporary response are ignored when the endpoint returns a `Response` itself. The decorated function is always a coroutine function, also when the endpoint is a plain `def`, so calling it directly returns a coroutine. Awaiting it gives the `Response`; if the function is called outside its own route, a value the endpoint returns other than a `Response` is rendered as plain JSON. The exception is `required=False` with a request that has no `Idempotency-Key`: the endpoint then runs with no lock and no caching (see `required`), and awaiting gives the endpoint's own return value as it is, e.g. a `dict`.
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

The lock is a lease: it lives for `lock_ttl` unless the request that holds it refreshes it in time. idemptx starts the
endpoint only while its request's lease is valid, but a lease cannot make the endpoint's side effects happen exactly
once. If something must never happen twice (charging a card, shipping an order), enforce it also in the system that
stores that side effect, for example with a unique constraint on the idempotency key (with `key_scope`, on the key
together with the identity in the scope, such as the tenant ID) in the same database transaction, or with fencing
tokens checked by that system.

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
