[← Documentation](README.md) · [idemptx README](../README.md)

# 🔧 Advanced Usage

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
[Isolating keys per user or tenant (`key_scope`)](key-scope.md#isolating-keys-per-user-or-tenant-key_scope).

- `key_ttl` (default `3600`, i.e. 1 hour): Seconds a completed response stays cached for replay. Must be > 0. See
  [Choosing `key_ttl`](#choosing-key_ttl).
- `wait_timeout` (default `0`): When another request holds the lock for the same key, wait up to this many seconds
  (checked every 0.1 s): its cached response is replayed as soon as it appears, and if that request releases the key
  without caching one (it failed, or its response is not cached), this request can take over the key and run the
  endpoint (it gives up once it has lost the lock three times before the endpoint started: see
  [Lock and concurrency](#lock-and-concurrency)). `0` answers immediately with `RequestInProgressException` (409), and
  so does a wait that ends while the other request still holds the lock.
- `validate_signature` (default `True`): Compare a hash of the request with the one stored for the key, and raise
  `ConflictRequestException` (422) when they differ. The hash covers the method, the path, the query parameters sorted
  by name, the raw body bytes and the headers listed in `signature_headers`. With `False`, no hash is computed and any
  request that reuses a key gets the cached response, whoever sends it (with `key_scope`, any request with the same
  scope).
- `signature_headers` (default `('authorization', 'cookie')`): Request headers (case-insensitive) included in the
  signature. With the default, a request that reuses a key with other credentials (another user's token or session
  cookie) gets a 422 instead of the first response, unless `key_scope` gives the two requests different scopes: the
  second one then runs as a new request. Users who send the same credentials, such as an API key that a team shares,
  have the same signature. Read [*Isolation between users*](limitations.md) under Limitations before narrowing it, and add any
  other header your clients authenticate with. It must be a sequence of names, not a single string.
- `cache_status_codes` (default `range(100, 500)`, i.e. everything but 5xx): Status codes whose responses are cached
  and replayed. A response with another status is still returned, but not cached, so a retry with the same key runs
  the endpoint again. For example `range(200, 300)` caches only successes and `range(100, 600)` caches everything.
- `lock_ttl` (default `30`): Lifetime of the lock a request holds on its key while the endpoint runs, in seconds (> 0).
  The lock is refreshed every `lock_ttl / 3` seconds for as long as the request works on it, so the endpoint may run
  longer than `lock_ttl`. A process that stops refreshing a lock, e.g. because it crashed or stalls, may leave it
  behind. If the lock remains, retries may be blocked until it expires, measured from the last successful acquisition or
  renewal. A retry can run the endpoint again if no lock or stored response remains.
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
  [Isolating keys per user or tenant (`key_scope`)](key-scope.md#isolating-keys-per-user-or-tenant-key_scope).

## Choosing `key_ttl`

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
from evicting idemptx's keys: see *Memory limit and eviction* under [Redis Compatibility](redis-compatibility.md#-redis-compatibility).

> ⚠️ Behavior change in 0.3.0: 0.2.x kept responses for 300 seconds by default, as did the first release candidate,
> 0.3.0rc1. With the new default, Redis holds up to 12 times as many cached responses, within an hour of the upgrade.
> Make sure it has room for them, or pass `key_ttl=300` to keep the old default.

## Lock and concurrency

- A request takes a lock on its key (the method, the path and the `Idempotency-Key`, and its scope with `key_scope`)
  before it runs the endpoint, and checks the cache once more after taking it, so a response stored in the meantime is
  replayed instead.
- The lock belongs to the request that took it: a request whose lock expired cannot release or refresh the lock of
  the request that took over the key, and never overwrites the response that request stores.
- If the lock turns out to have expired before the endpoint started, the endpoint does not run: the request replays
  a stored response or, until its `wait_timeout` has passed, claims the key again, up to three times in all, and
  otherwise answers with `RequestInProgressException` (409). This is checked again when a plain `def` endpoint gets
  its worker thread, since it may have waited for one.
- If the request is cancelled after the endpoint returned but before its response was stored, `on_cache_error` applies
  as for a storage error. If a cancellation interrupts an `async def` endpoint, the request goes on trying to refresh
  the lock while the endpoint cleans up (in a `finally` block, say), then tries to release it; once it is released, a
  retry runs the endpoint again. Work that the endpoint started in another thread may still be running then. An endpoint
  that catches the cancellation and returns a value is handled as any other that returns. A plain `def` endpoint cannot
  be interrupted in its worker thread: the request goes on trying to refresh the lock until the endpoint returns, tries
  to store its response within a time limit (see *Storage failures*), and only then lets the cancellation through. A
  retry replays that response only if it was stored; if storing it cannot be confirmed, `on_cache_error` applies.
- Besides the server, which may cancel a request (e.g. when it shuts down), an anyio cancel scope around the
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
- When an event loop shuts down, `asyncio.run` cancels every task that is left: the requests still in progress, e.g.
  once a server's graceful shutdown ran out of time, and the tasks that idemptx runs for them. For a request with an
  `Idempotency-Key`, as long as the event loop runs and the backend answers:
  - A plain `def` endpoint that has started in a worker thread goes on. The request waits for the thread to return and
    tries to renew its lock meanwhile, then tries to store a cacheable response, as above. An endpoint that still waits
    for a thread does not start.
  - If the endpoint returns an awaitable, such as a coroutine, after shutdown has cancelled the task that waits for its
    thread, the request does not start awaiting it, since shutdown would not cancel that work any more. It closes a
    coroutine, leaves a task or another future to the code that owns it, and tries to release the lock. Shutdown
    interrupts an awaitable that is being awaited already, as it does an `async def` endpoint. In both cases, a retry
    may repeat work already done.
  - Shutdown may also interrupt a request that is storing its response or settling its lock: see *Storage failures*.

  During normal shutdown, `asyncio.run` waits for the tasks it cancelled. It may close the loop with tasks started later
  still pending. Other tasks can delay shutdown, and non-daemon worker threads can delay process exit. A process that
  ends sooner stops refreshing the lock and may leave it behind: see `lock_ttl` above.
- The lock is a lease, not a guarantee that the endpoint's side effects happen exactly once: see
  [Known limitations of the lock](limitations.md#known-limitations-of-the-lock).

## Storage failures

This is what happens when the storage backend raises (e.g. Redis is unreachable). A call that raised may still have
taken effect: the connection can break after Redis ran the command but before its reply arrived. So idemptx treats
the outcome of such a call as unknown, not as failed.

`RedisBackend` and `AsyncRedisBackend` also raise, `redis.InvalidResponse`, when redis-py returns a value that it does
not return for a reply of Redis to the command sent, e.g. because something else is at the other end of the connection.
Such a value counts neither as a lock held or a response stored, nor as a lock that another request holds. The backends
only see what redis-py returns: they cannot tell an invalid reply that redis-py turned into a valid value, or the reply
to another command that happens to look right. See *What is at the other end must be Redis* under
[Redis Compatibility](redis-compatibility.md#-redis-compatibility).

- If reading the cache, taking the lock, or confirming it right before the endpoint starts fails, the exception
  propagates (a `500`) and the endpoint does not run.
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
- If refreshing the lock while the endpoint runs fails, the error is logged (`Failed to refresh idempotency lock ...`),
  and the request tries again `lock_ttl / 3` seconds later if it still needs the lock then: the refreshes stop when the
  request ends. Until one succeeds, the request counts on the lock only for what its last successful refresh left. If
  none succeeds before the lock expires, a retry can run the endpoint at the same time.
- If releasing the lock fails, the error is logged and the response is returned as usual; a lock that is still held
  expires after `lock_ttl`.
- A request waits at most 5 seconds for settling the lock when it ends (releasing or holding it). When the request
  observes cancellation while the endpoint runs and receives a cacheable result, it waits up to 5 seconds to render and
  store it and up to 5 more seconds for lock cleanup, while the event loop can run. Then the request stops waiting, even
  if the backend does not give in to being cancelled, and goes on as if storing or settling had failed; a lock that is
  still held expires after `lock_ttl`. These limits are those of the request's own waits: other tasks and worker threads
  may delay the shutdown of the event loop and the exit of the process further. Code that blocks the event loop, such as
  a response class whose `render` runs for a long time, delays them: the request cannot stop waiting before that code
  returns, so the response may still be stored once the time is up, and the lock is settled that much later.
- If shutdown of the event loop (see *Lock and concurrency*) interrupts the storing of a response, the request does not
  try that again, and `on_cache_error` applies. If shutdown interrupts both the request and its lock cleanup while the
  request is waiting, the request retries cleanup at most once, only if the cleanup ended as cancelled and time remains
  in the original 5-second budget. If the retry also ends as cancelled, idemptx logs a warning. A lock that remains may
  block retries until it expires.
- Giving up, or being interrupted, does not take back a write already sent: it may still complete later, but never
  overwrites a response that another request stored. A call of a sync backend such as `RedisBackend` that has not
  started by then never does, and one that has keeps its worker thread until it returns: it still counts toward the 40
  threads per event loop, so while that many are stuck, other backend calls, lock refreshes included, wait for a thread.

## Logging

idemptx reports what needs attention, such as `Lost idempotency lock ...`, a response it could not store or a
`key_scope` that failed, as warnings and errors of the `idemptx` logger and the loggers below it (`idemptx.decorator`,
...). If your application does not configure logging, Python prints them through its last-resort handler: the message
alone, without time, level or logger name. uvicorn's default logging setup only covers uvicorn's own loggers. A minimal
setup, run when your application starts:

```python
import logging

logging.basicConfig(format='%(asctime)s %(levelname)s %(name)s: %(message)s')
```
