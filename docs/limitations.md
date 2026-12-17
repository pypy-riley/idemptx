[← Documentation](README.md) · [idemptx README](../README.md)

# ❗️Limitations

- **Request parameter**: the endpoint needs a parameter annotated as `Request`; its name does not matter. Both `async def` and plain `def` endpoints are supported (plain functions run in the threadpool, as in FastAPI).
- **Return values**: a `Response` you return is cached as is. Any other value (dict, list, Pydantic model) is serialized by the decorator the way FastAPI would, using the route's `response_model` (with its `response_model_include` / `exclude` / `by_alias` / `exclude_*` options), `response_class` and `status_code`. Status code, headers and cookies set on FastAPI's temporary `Response`, by the endpoint (`response: Response`) or by its dependencies, are applied exactly as FastAPI does, and a 5xx set there is not cached by default. To get that response even when the endpoint does not declare it, the decorator adds a hidden keyword-only parameter (`_idemptx_response`, with a numeric suffix if the endpoint already has a parameter of that name) to the signature FastAPI inspects; it does not appear in the OpenAPI schema. As in FastAPI, changes made to that temporary response are ignored when the endpoint returns a `Response` itself. The decorated function is always a coroutine function, also when the endpoint is a plain `def`, so calling it directly returns a coroutine. Awaiting it gives the `Response`; if the function is called outside its own route, a value the endpoint returns other than a `Response` is rendered as plain JSON. The exception is `required=False` with a request that has no `Idempotency-Key`: the endpoint then runs with no lock and no caching (see [`required`](advanced-usage.md)), and awaiting gives the endpoint's own return value as it is, e.g. a `dict`.
- **What is replayed**: the exact body bytes, status code and headers, in their original order (repeated headers such as several `Set-Cookie` included). Only `Content-Length` is not stored: it is recomputed from the body and comes after the stored headers. `StreamingResponse` and `FileResponse` are never cached: they are passed through and a warning is logged once per endpoint, so retries run the endpoint again. Raised exceptions (e.g. `HTTPException`) are not cached either.
- **Status codes**: 5xx responses are not cached by default, so a retry runs again. Use `cache_status_codes` to choose what is cached, e.g. `cache_status_codes=range(200, 300)` or `range(100, 600)` to cache everything. A retry after a response that was not cached, or after the endpoint raised an exception, runs the endpoint again, and so repeats whatever the first attempt did before it failed, e.g. a charge whose confirmation was lost: pass the `Idempotency-Key` on to the service that makes such a change if it supports idempotency keys, or deduplicate where the change is recorded. With `key_scope`, pass the key on as it is only if that service keeps keys apart by the same identity as the scope (see [*Turning `key_scope` on, changing it or turning it off*](key-scope.md)).
- **Request signature**: the method, path, query parameters (sorted by name), the raw body and the headers listed in `signature_headers` (default: `('authorization', 'cookie')`). Other headers (`User-Agent`, tracing IDs, ...) may change between retries. With `validate_signature=False` no signature is computed and new responses get no `X-Idempotency-Signature`.
- **Isolation between users**: without `key_scope`, the cache key is only the method, the path and the `Idempotency-Key`; it does not include the user. What keeps one user from getting another user's cached response (body and `Set-Cookie` included, replayed as is) when both send the same key is then the signature check, which only works if the credentials are in `signature_headers`. With `key_scope`, requests with different scopes never share a cached response, and what follows applies only to requests with the same scope (see [Isolating keys per user or tenant (`key_scope`)](key-scope.md#isolating-keys-per-user-or-tenant-key_scope)):
  - `Cookie` is in the default so that cookie-based sessions are isolated the same way as `Authorization`: another user reusing the key gets `ConflictRequestException` (a 422 with `install_exception_handlers`) instead of the first user's response.
  - The cost: a retry whose `Cookie` header changed (for example because the first response set a new cookie, or a tracking cookie changed) also gets `ConflictRequestException` (422). You can narrow the list, e.g. `signature_headers=('authorization',)`, but then you must make sure an `Idempotency-Key` is never shared between users (e.g. clients generate random keys and do not reuse them), or that different users always have different scopes with `key_scope`.
  - `Authorization` has the same cost: a client that renews its access token between two attempts of a request, as OAuth and JWT clients do when a token expires, sends the retry with another `Authorization` header, and that retry also gets `ConflictRequestException` (422), although it comes from the same user. To avoid it, send every attempt of a request with the same token while it is valid, e.g. by renewing a token that is about to expire before the first attempt rather than between attempts. Leaving `authorization` out of `signature_headers` avoids it as well, but then, as with `Cookie`, you must make sure an `Idempotency-Key` is never shared between users. With `key_scope` set to the authenticated user, different users never share a key, and you can leave `authorization` out if a stored response may go to every token and session of the same user: the retry receives it exactly as it was stored, `Set-Cookie` included, whatever the permissions of its own token or session (see [*`signature_headers` with `key_scope`*](key-scope.md)).
  - If clients authenticate with another header (an API key, a tenant header, ...), add it to `signature_headers`. Without `key_scope`, an empty list or `validate_signature=False` gives no isolation at all.
  - Clients should generate a random, unpredictable key for each operation, such as a UUID v4. A key that can be predicted, such as an order number, can also be used by another client, with the same method and path. With the default `wait_timeout=0`, the second of two requests with the same key gets `409` while the first runs. Once the first one's response is stored, and until it expires (`key_ttl`), the second gets `422` if their signatures differ and `validate_signature` is on (the default); otherwise the first one's response is replayed to it. In neither case does the second request run. So another client that uses the key first keeps the request it was meant for from running, and one that uses it later can receive that request's response if their signatures match, as when a key is shared between users. With `key_scope`, only a client with the same scope can do this: a client with another scope that uses the key runs a request of its own.
  - For isolation that does not depend on the signature, set `key_scope` to an identity that your application authenticates, such as the user or the tenant: requests with different scopes then never share a lock or a cached response, even with an empty `signature_headers` or `validate_signature=False`.
- **Upgrading from 0.2.x**: 0.3.0 does not read the responses and locks that 0.2.x stored, so the two must not serve the same requests at the same time. Follow the [upgrade steps in the changelog](../CHANGELOG.md#upgrading-from-02x).

## Known limitations of the lock

The lock is a lease: it lives for `lock_ttl` unless the request that holds it refreshes it in time. idemptx starts the
endpoint only while its request's lease is valid, but a lease cannot make the endpoint's side effects happen exactly
once. If something must never happen twice (charging a card, shipping an order), enforce it also in the system that
stores that side effect, for example with a unique constraint on the idempotency key (with `key_scope`, on the key
together with the identity in the scope, such as the tenant ID) in the same database transaction, or with fencing
tokens checked by that system.

- **A lost lock lets a second request run.** If the lock disappears while the endpoint runs, a retry with the same
  key runs the endpoint again, at the same time. This happens when Redis loses the lock (a restart without
  persistence, a failover to a replica that had not received it, eviction under `maxmemory`), when Redis is
  unreachable, or the refreshes fail for another reason (see [Storage failures](advanced-usage.md#storage-failures)),
  for longer than the lock has left to live, when something else deletes the lock, or when the process stalls (a long
  pause, a blocked event loop, a stalled Redis connection) for longer than it can refresh the lease.
  It also happens when the event loop is stopped or closed by force while a plain `def` endpoint still runs in its
  worker thread, if the endpoint then runs for longer than the lock has left to live: nothing refreshes the lock any
  more.
  What idemptx logs depends on what the request sees. When a refresh finds that the request no longer holds the lock, it
  logs `Lost idempotency lock ...`, and the refreshes stop. When the refreshes raise instead, it logs
  `Failed to refresh idempotency lock ...` for each, which does not say whether the lock is still there; if the lock
  has then run out by the request's own clock when its response is to be stored, it also logs
  `Idempotency lock ... was lost while the handler ran ...`. In both cases, the request does not store its response
  while another request holds the lock or has stored one. To keep Redis from evicting locks, see *Memory limit and
  eviction* under [Redis Compatibility](redis-compatibility.md#-redis-compatibility).
- **The lock does not cover work that the endpoint does not wait for.** A task or a thread that an endpoint starts, and
  that still runs once the endpoint has ended, may overlap with a retry. This includes a thread that an `async def`
  endpoint waits for when the request is cancelled: the server's `Task.cancel()` can interrupt that wait, e.g. of
  `await run_in_threadpool(...)`, and the request then tries to release the lock while the thread may still run. (A
  cancel scope of anyio does not interrupt `run_in_threadpool`.) For a plain `def` endpoint, the request tries to keep
  the lock while the function runs and may keep it longer while storing the response or handling a storage failure. This
  does not protect work that outlives the request.
- **The last check before the endpoint starts is local.** A request confirms its lock with the backend before it
  starts the endpoint. A plain `def` endpoint that then waits for a worker thread is checked again when it gets one,
  but only against what the request knows itself: when its last refresh succeeded, and whether a refresh found the
  lock gone. A lock deleted from Redis in between is not noticed there.
- **`wait_timeout=0` (the default) never claims a key a second time.** If the lease is lost before the endpoint
  starts, the request replays a stored response or answers `409`. `wait_timeout` only bounds how long a request waits
  for another one; it does not cut a backend call short (see *Retries and timeouts* under
  [Redis Compatibility](redis-compatibility.md#-redis-compatibility)).
- **A lost reply leaves the outcome unknown.** A cache write or a release that raises, or that reports it changed
  nothing, does not prove that nothing was changed: the response may be stored, or the lock released, by the command
  whose reply was lost. Releasing or holding the lock when a request ends is best effort, and the request waits for
  it at most 5 seconds. If the request still holds the lock after that, or if the process ends first, a retry may get
  `409`, or wait if `wait_timeout` is set, until the lock expires. A command that was sent already may still take effect
  later.
- **`key_ttl` counts from the last successful write.** If a Redis client retries a cache write whose reply was lost,
  and the retry reaches Redis after the response that the first attempt stored has expired, it stores the response
  again for a full `key_ttl`, unless another request holds the key or has stored a response by then. That only takes
  a retry delayed by longer than what was left of `key_ttl`, by the client's retries and backoff or a stalled
  process, so it can happen with any `key_ttl`, the default 3600 s included: idemptx does not limit how long a cache
  write takes.
- **Custom backends** must follow the lock contract in `idemptx.backend.base`
  ([source](../src/idemptx/backend/base.py)): compare the owner token
  atomically, and have `acquire_lock` return `True`, without extending the lock, when the same token already holds
  it. Otherwise a request whose `acquire_lock` command was retried after its reply was lost gets `409` for its own
  lock. Return `True` only once the storage confirmed what it stands for, and raise when the storage gives no answer, or
  one that it cannot have given: idemptx takes `True` at its word, and starts the endpoint or ends the request on it.
