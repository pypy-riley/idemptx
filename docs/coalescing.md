[← Documentation](README.md) · [idemptx README](../README.md)

# 🤝 Coalescing concurrent requests without an Idempotency-Key

## What it does, and what it does not

`@coalesce()` lets concurrent identical `GET` and `HEAD` requests without an `Idempotency-Key` share one run of the
endpoint: while one of them runs it, others with the same key can wait for it and get a copy of its response, instead of
running the endpoint again. It helps an endpoint that is slow or expensive to run, such as a report or a call to another
service, when many clients ask for the same thing at the same time. It is opt-in, per route.

- **It is not idempotency.** Nothing is cached: a request that arrives once the response has been handed out runs the
  endpoint again. It cannot keep a write, such as a payment, from happening twice; use `@idempotent` for that.
- **It is best effort.** A request may run the endpoint itself: when the response cannot be shared, when the endpoint
  raises, when its own `wait_timeout` runs out, or when it has a new key while `max_in_flight` keys are coalesced
  already. `@coalesce` never answers with an error of its own.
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

## Example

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

## Which requests are the same

Only `GET` and `HEAD` requests are coalesced, and among them not those that:

- have an `Idempotency-Key` header, even an empty one;
- have a `Range` header, or a conditional one: `If-Match`, `If-None-Match`, `If-Modified-Since`, `If-Unmodified-Since`
  or `If-Range`;
- have a body of unknown size (`Transfer-Encoding`) or larger than 64 KiB, or whose body a dependency read as a stream;
- whose dependencies changed FastAPI's temporary `Response`, e.g. set a cookie or a status code: each request has its
  own, which a shared response would not carry (a warning is logged once per endpoint);
- call the endpoint outside its route.

These run the endpoint as they would without the decorator. Neither `key_func` nor `key_scope` is called for them,
except when only reading the body, which comes after both, shows that it is too large or was read as a stream: the
headers alone show a `Transfer-Encoding`, or a `Content-Length` that is too large or invalid. Two requests that may be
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
[Isolating keys per user or tenant (`key_scope`)](key-scope.md#isolating-keys-per-user-or-tenant-key_scope): requests with different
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

## Which responses are shared

The request that runs the endpoint gets its own response, as without the decorator. The others get a copy of it only if
it passes every check below; otherwise each of them in the same event loop runs the endpoint itself, all at once, and
those of other processes do so too, or go on to a new run (see [Across workers and pods](#across-workers-and-pods)). A
response is checked only when requests wait for it: one that nobody waited for is sent as it is, without a warning.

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
| Body and headers larger than `max_response_bytes` (an integer > 0; default: 256 KiB)   | No                         |
| An exception, `HTTPException` included                                                 | Never                      |

A warning is logged once per endpoint and reason, for the first reason found only. `Vary` and `Content-Length` are
checked only if the response has them; a `Content-Length` of more than 18 digits counts as invalid. A response class
that only overrides `render` is shared. Each request gets a `Response` of its own with the same status code, headers and
body, so middleware handles each response as usual; a `HEAD` response keeps its `Content-Length`. Background tasks that
the endpoint adds through an injected `BackgroundTasks` run once, with its run; those that each request's own
dependencies add run for that request. If the response has a `Vary` header that names headers left out of the key (with
`ignore_headers` or `public=True`), a request whose values of those headers differ from those of the request that ran
the endpoint does not get it, and runs the endpoint itself.

An exception is never shared: the requests that waited go on as above, and one that runs the endpoint itself gets its
own exception if it fails again. To keep a failing upstream service from being called by every waiting request, catch
its error in the endpoint and return the error response yourself: a `503` is shared by default.

```python
@app.get('/rates')
@coalesce()
async def rates(request: Request) -> Response:
    try:
        return JSONResponse(await fetch_rates())
    except UpstreamUnavailable:
        return JSONResponse({'detail': 'Rates are unavailable'}, status_code=503)
```

## Waiting, deadlines and cancellation

- **`wait_timeout`** (default `None`, no limit; otherwise a finite number of seconds > 0) is how long each request waits
  for the response of another one, counted from when it joins the requests with its key. Each request has its own
  deadline. A request whose deadline passes runs the endpoint itself, and its response goes to no one else. Running out
  of time makes no error of its own, such as a `503`: the request gets what its own run returns. The deadline only
  limits waiting: it never stops an endpoint that runs. It is checked again when the response is handed out, so a
  request whose deadline passed just before runs the endpoint itself rather than get it.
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
  requests of its worker only: see *When Redis fails or is slow*. The request waits for the endpoint in the same way
  when the event loop shuts down and cancels every task, but then does not await an awaitable that the endpoint returns
  after that (see [Lock and concurrency](advanced-usage.md#lock-and-concurrency)). A request whose deadline passes while
  it waits for a worker thread, before the endpoint started, does not start it: it hands the run on and runs the
  endpoint itself.
- **`max_in_flight`** (default `1024`, per endpoint and event loop; an integer > 0, or `None` for no limit) is how many
  different keys may be coalesced at once, a group of requests that is still handing its response out included. A
  request with another key then runs the endpoint by itself; requests with a key that is coalesced already always wait.
  It does not limit how many requests wait for one key.

## With `@idempotent`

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

## Freshness and scope

| Case                                 | What a request gets                                                     |
|--------------------------------------|-------------------------------------------------------------------------|
| Within one event loop                | Never a response that was handed out before the request arrived         |
| Across processes, while Redis works  | The same, unless Redis's data goes back in time (see below)             |
| Across processes, when Redis fails   | The same within each worker; across workers, as without Redis           |
| On a Redis that runs no Lua scripts  | The same within each worker; across workers, as without Redis           |
| A write while an identical read runs | It may get that read's response, which may be from before the write     |

A group of requests closes when the response of its run is handed out: a request that arrives from then on starts a new
run. What counts is when a request arrives, not when it gets its response: while it waits, newer runs of the endpoint
may start and end. A request that arrives while an identical one runs may get that one's response, even if a write
happened in between: this is what coalescing means. To read what a client has just written, send a request that is not
coalesced, e.g. have `key_func` return `None` for it.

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

## Limitations of coalescing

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

## Across workers and pods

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
exception, reaches those processes as a sign to run the endpoint themselves. If neither a response nor that sign reaches
them, as when the run could not be closed in Redis, their requests go on to a new run, which they may share (see
*Freshness and scope*). `namespace` is required with `storage_backend`, and allowed only with it. An `InMemoryBackend`
coalesces within each event loop only, as without `storage_backend`.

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
the version of the response format. Put those in `namespace` (a string that is not blank, of at most 1,024 bytes in
UTF-8; it goes into the Redis keys hashed), and change it when old and new processes of a rolling deploy must not share
responses. Two apps that one factory builds with the same routes need a namespace each if they read different data:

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

|               | `@idempotent`                                                 | `@coalesce` with Redis                                |
|---------------|---------------------------------------------------------------|-------------------------------------------------------|
| Purpose       | One run per key, replayed to its retries                      | One run shared by concurrent identical requests       |
| Redis fails   | `500` on cache read, lock acquisition or confirmation failure | Coalesced within each worker, no error                |
| Redis is slow | The request waits for it                                      | Up to 100 ms an operation, then as a failure          |
| Redis holds   | The response (`key_ttl`) and a lock                           | A claim (3 s, renewed), a counter, the response (2 s) |
| Promise       | No second run while Redis has the lock or response            | Best effort (see *Freshness and scope*)               |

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
its claim is renewed as usual. If shutdown of the event loop cancels the task that renews the claim, no task replaces
it. Unless released or closed sooner, the claim then expires 3 seconds after the last successful claim or renewal,
including a renewal already in transit that succeeds later. Two cases are left as they are: an endpoint that cancels its
own task and then returns normally, whose run may still be closed and published, and an endpoint that catches the
cancellation and raises another exception, such as an `HTTPException`, which is all idemptx sees, and which it handles
as any exception of the endpoint (a cancellation of an anyio cancel scope that is still pending is taken before the run
is closed). A plain `def` endpoint that a cancelled request was running goes on to its end, and its response still goes
to the requests of its group in its worker, but not to other processes: its run is neither closed nor published, its
claim is no longer renewed, so it may expire before the endpoint returns, and idemptx tries to release it once the
endpoint has returned. The processes whose requests waited for it claim it again once it expired or was released,
whichever comes first: another worker may then run the endpoint while the cancelled request is still running it. A
command already handed to redis-py is the client's: it goes out on a connection of the client's pool, may be sent again
as the client's `retry` settings say, and may reach Redis after the request gave up on it, which the scripts allow for
(a claim that comes late starts a new run, never one that closed, and a write of an owner whose run ended changes
nothing). A claim or a poll that fails or takes too long opens a circuit breaker, which keeps new claims and polls from
Redis for 5 seconds (a warning is logged as it opens, and an info message as it closes again), and lets one through to
probe Redis after that. What a run sends to renew, close, publish or release its claim never opens it, and still goes to
Redis while it is open, so that the processes that wait for the run stop waiting. A process that dies while it runs the
endpoint stops renewing its claim, which it renews every second: 3 seconds after the last renewal that reaches Redis,
which may be one still on its way as the process died, the claim expires, and a process whose requests waited claims the
run, and runs the endpoint. A group of requests tries to claim a run in Redis 3 times at most; after that, it runs the
endpoint within its worker.

**The client.** Give the client of a sync `RedisBackend` a `socket_timeout`: each event loop has at most 40 of these
calls in progress at once, and a call to a Redis that stops answering is one of them until it times out. A warning is
logged when the decorator is applied to a client without one. The 100 ms above only limit how long idemptx waits for an
operation, not how long a call to redis-py takes once it has started. If the event loop does not run in a daemon thread,
a process that exits still waits for the calls that have started: limit the total time that one can take, which
connecting, reading and writing, waiting for a connection of the pool, and the client's retries with their backoff add
up to (`socket_connect_timeout`, `socket_timeout`, the `timeout` of a `BlockingConnectionPool`, `retry`), or the process
may wait for ever for a Redis that does not answer. Each of these options limits one part of a call, and none of them
the whole: the time to resolve a host name, for instance, or that a credential provider or a callback of the application
takes, is in none of them. If the event loop runs in a daemon thread, the process does not wait, and a call may be cut
short. In both cases, the claim of a run may still be in Redis once the process has exited, for example because its
release was never sent, was cut short, or took a further command, such as loading a script that Redis had lost, which is
not sent once the event loop has closed. The processes whose requests wait for that run then claim it only once the
claim has expired.

Each of these calls runs in a new thread of its own, which is not one of AnyIO's worker threads. This matters to code of
the application that redis-py calls there, such as a credential provider or a response callback. What relies on being in
a worker thread of AnyIO raises a `RuntimeError` (with AnyIO 4.11 to 4.16, its subclass `NoEventLoopError`):
`anyio.from_thread.run` and `run_sync` without a `token`, and `anyio.from_thread.check_cancelled`. What the code keeps
in a `threading.local` is not there in the next call. An error that it does not catch makes no request fail: it is
handled as any other failure of the Redis operation that it was raised in (see *When Redis fails or is slow* above), so
that only that of a claim or a poll logs a warning and keeps requests from Redis for a while. Use code that needs no
event loop there, or `asyncio.run`. To run a coroutine on the event loop of the application, use
`asyncio.run_coroutine_threadsafe(coroutine, loop).result(timeout)`, with a timeout: a timeout does not cancel the
coroutine, which goes on unless the future is cancelled, and once the loop has closed, `run_coroutine_threadsafe` itself
raises a `RuntimeError`. The calls of `@idempotent` to a sync backend run in AnyIO's worker threads, where
`anyio.from_thread` works without a `token`.

The backend may be the one of `@idempotent`, whose connection pool coalescing then shares; the keys of the two stay
apart (`coalesce:` after the `prefix`). With a `BlockingConnectionPool`, the polls of coalescing and the lock refreshes
of `@idempotent` then wait for the same connections: give coalescing a backend on a client of its own.

**When it pays off.** A request that nobody else joins costs two Redis round trips (a claim, and the step that closes
the run, which it waits for before it gets its response), and one more each second while its endpoint runs; a run that
other processes joined costs one more, the publish of its response, which the requests of its own process do not wait
for; two more for each script that Redis has to load again, after a restart or a `SCRIPT FLUSH`. Other processes poll
for the published result and can pass it to eligible requests on the first poll after publication. A group of requests
that waits for a run in another process polls about every 10 ms for half a second, then about every 50 ms up to 5
seconds, then about every 100 ms. An endpoint that takes 50 to 100 ms or more is where to start measuring, not a
threshold: compare the latency with and without, and the share of requests that got the shared response in the `DEBUG`
log.

**One slow pod slows down the others.** Requests that join a run in another pod wait for that pod. Give the endpoint
deadlines of its own for what it calls, since one that never returns keeps its claim alive and the other processes
waiting, and set `wait_timeout`.

**Redis.** Coalescing needs Redis 7 or 8, and one that runs Lua scripts: the claim script reads `TIME` before it writes,
which Redis replicates as the script's effects since Redis 7. [*Redis Compatibility*](redis-compatibility.md) lists the permissions it needs. For
each group of requests, Redis holds a few short keys: the claim of the run (up to 3 seconds, renewed while it runs), a
counter of runs (5 seconds after its last write), and, once a run that other processes joined has closed, a mark that
its response replaces (up to 3 seconds), then the response, about a third larger than its body and headers, for 2
seconds. Plan memory for the largest responses of your routes in flight at once, and alert on eviction as for
`@idempotent`.

If coalescing at the edge suits you better, proxies and CDNs offer it too, such as `proxy_cache_lock` in nginx.
