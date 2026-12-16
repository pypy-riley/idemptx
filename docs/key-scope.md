[← Documentation](README.md) · [idemptx README](../README.md)

# Isolating keys per user or tenant (`key_scope`)

Without `key_scope`, a request is stored under its method, its path and its `Idempotency-Key`, so the requests of two
users who send the same key share one lock and one cached response: only the signature check keeps the second user
from receiving the first one's response (see [*Isolation between users*](limitations.md) under Limitations). With `key_scope`, each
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
such as a `property` or a `__repr__`. If one of these has an `inspect.Signature` as its `__signature__`, that must take
the `Request` alone too, and a `__signature__` that can be called is refused, without calling it.
idemptx also refuses what it cannot follow: a function or another callable object written in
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
(see [Error Responses](../README.md#-error-responses)). With `validate_signature=False`, a request with the same scope and key as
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
steps in the changelog](../CHANGELOG.md#upgrading-from-02x) before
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
  [Known limitations of the lock](limitations.md#known-limitations-of-the-lock), so that a retry that runs the endpoint again cannot
  repeat its side effect: record a unique ID of the operation in the same database transaction, or give a payment
  provider that supports idempotency keys an ID of the operation. Pass it the `Idempotency-Key` as it is only if the
  provider keeps keys apart by the same identity as your scope, e.g. each tenant has a provider account of its own:
  through an account that several tenants share, two tenants that send the same key would get one operation's result.
  Otherwise, pass an ID that differs between tenants and between operations and stays the same for every attempt,
  such as `json.dumps([tenant_id, idempotency_key])` or the ID of an order that the client sends with each attempt.
- Operations started before the change keep their downstream ID: if what you pass to the provider changes with the
  setting, keep passing the earlier ID for the retries of those operations, whether you turn `key_scope` on or turn it
  off again.
