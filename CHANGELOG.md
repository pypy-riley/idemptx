# Changelog

All notable changes to idemptx are documented in this file. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and version numbers follow
[PEP 440](https://peps.python.org/pep-0440/).

For 0.2.2 and earlier, see the [tags on GitHub](https://github.com/pypy-riley/idemptx/tags) and the
[release history on PyPI](https://pypi.org/project/idemptx/#history).

## [Unreleased]

### Changed

- The summary of the package, which PyPI shows, is now "Idempotency keys and request coalescing for FastAPI" (was
  "Idempotency decorator for FastAPI"), and its keywords add `idempotency-key` and `request-coalescing`. The opening
  lines of the README and its list of features now present `@coalesce` next to `@idempotent`. Nothing changes in how
  idemptx behaves (#60).

## [0.6.0] - 2026-12-20

### Breaking changes

- **Python 3.11, FastAPI 0.130.0 and anyio 4.10.0 or later.** idemptx now requires Python `>=3.11` (was `>=3.10`),
  FastAPI `>=0.130.0` (was `>=0.110.1`) and anyio `>=4.10.0,<5` (was `>=3.4.0,<5`); redis-py stays `>=4.5.5,<9`. pip
  does not install this version on Python 3.10. FastAPI 0.130.0 requires Starlette `>=0.40.0,<1.0.0` and Pydantic
  `>=2.7.0`. It raises `PydanticV1NotSupportedError` when you declare a `pydantic.v1` model as a request body or
  response model. If you return an instance without declaring a response model, the error can occur when FastAPI encodes
  the response. Migrate these models to Pydantic 2 before upgrading, and read
  [Upgrading from 0.5.x](#upgrading-from-05x) (#51).
- `RedisBackend` and `AsyncRedisBackend` need a Redis server that runs Lua scripts (`EVALSHA` and `SCRIPT LOAD`). The
  `WATCH`/`MULTI`/`EXEC` transactions that the lock fell back to on a server without them are gone: on such a server,
  each request that needs the lock now fails before it takes the lock and before its endpoint runs, with a
  `redis.ResponseError` that says what idemptx needs (a `500`, unless your application handles it). This also affects
  tests that use fakeredis without its `lua` extra. `@coalesce` no longer treats such a server apart: each of its claims
  and polls fails there as when Redis fails, so it coalesces within each worker only and its circuit breaker opens, with
  the warning of a Redis failure (`@coalesce: Redis of a <backend class> failed (error); for the next 5s, requests are
  coalesced within each event loop only.`). After 5 seconds, the next eligible claim or poll probes Redis. A failed
  probe opens the breaker again and logs another warning. 0.5.x logged that the server does not run Lua scripts, once,
  and left Redis alone for as long as the backend object was used. Requests never fail because of it.
  Read [Upgrading from 0.5.x](#upgrading-from-05x) before you upgrade (#47, #48).
- `set` is no longer part of the backend interface: `StorageBackend.set` and `AsyncStorageBackend.set` are removed, and
  so is `set` of `RedisBackend`, `AsyncRedisBackend` and `InMemoryBackend`. `@idempotent` has not called it since 0.3.0.
  A backend of your own no longer has to define it, and may keep it: idemptx never calls it. Code that calls `set` must
  change: read with `get`, and write with `commit_result(key, value, ttl=..., token=...)`, which does not overwrite
  unconditionally. It stores `value` only if `token` holds the lock on `key`, which it then releases, or if nobody holds
  the lock and no response is stored for `key`; otherwise it changes nothing and returns `False` (#48).
- A cached response in the unversioned 0.2.x format is no longer replayed. If signature validation rejects the record,
  the request still gets a 422. Otherwise, reading the record raises `IdempotencyException`
  (`Unsupported cached response format version: None`, HTTP 500 with the built-in handlers). In both cases the endpoint
  does not run. The same holds for an empty record, which was taken for a missing response before. idemptx has stored
  only records of the current format since 0.3.0, under keys that 0.2.x never used: only a record that something else
  stored under a key of idemptx is affected (#48).

### Changed

- The lock is taken with a Lua script, as it was already refreshed and released. 0.5.x sent `SET NX` and, if the lock
  was already held, a `GET`. A Redis user that can run and load the existing lock scripts needs no new permission.
  Without permission to run `EVALSHA`, or to load the acquisition script when Redis does not hold it, a request that
  needs the lock gets a `500` before taking it. In 0.5.x, the request could take a lock it could not release, leaving
  retries to get `409` until `lock_ttl` expired. If the permission for `SET` is missing, taking the lock now raises a
  plain `redis.ResponseError`, no longer its subclass `NoPermissionError` (#47).
- If you set redis-py response callbacks, `acquire_lock` now uses the callback for `EVALSHA` instead of those for
  `SET` and, on contention, `GET`. An invalid script reply raises `redis.InvalidResponse` with a message starting
  with `invalid reply to EVALSHA: expected 1 or 0.` See *Response callbacks* in
  [docs/redis-compatibility.md](docs/redis-compatibility.md) (#47).
- `@idempotent` raises `MissingKeyException`, `ConflictRequestException` and `RequestInProgressException` without a
  detail, so that they carry the `default_detail` of their class, which holds the text that it gave them before: the
  responses do not change. If your application sets `default_detail` on one of these classes, the response now carries
  your text (#48).
- The errors logged when releasing, extending or cleaning up a lock fails no longer say that the lock will expire after
  `lock_ttl`, as if it were held still, which idemptx cannot tell: they now say
  `Failed to release idempotency lock <key>. If this request still holds it, it will expire when its TTL runs out.`,
  `Failed to extend idempotency lock <key>. If this request still holds it, it will expire when its TTL runs out.` and
  `Idempotency lock cleanup failed. If this request still holds the lock, it will expire when its TTL runs out.`, at the
  same level and with the traceback as before. If you match these messages in your logs, change the patterns (#48).
- With Redis, `@coalesce` no longer treats a response model field's default as missing just because its type is
  named `pydantic.fields.UndefinedType`. For example, an instance of a model made with
  `create_model('UndefinedType', __module__='pydantic.fields')` as a `Field` default in `Annotated` now limits
  sharing to each event loop and triggers a warning once per endpoint (#53).

### Upgrading from 0.5.x

The options and their defaults and the supported versions of redis-py are those of 0.5.3, and the backend interface is
that of 0.5.3 without `set`. The lowest supported versions of Python, FastAPI and anyio are higher than those of 0.5.3
(see *Breaking changes*).

1. **Move to Python 3.11, FastAPI 0.130.0 and anyio 4.10.0 or later first, on 0.5.x**, which supports them, and
   migrate any model of Pydantic 1 or of `pydantic.v1` to Pydantic 2. Check your application and its responses before
   upgrading idemptx so you can distinguish dependency and model changes from the idemptx upgrade.
2. **Check that your Redis runs Lua scripts**, with the connection settings and the user of your application. Load a
   script, then run it by the SHA that this prints:

   ```bash
   redis-cli SCRIPT LOAD 'return 1'
   redis-cli EVALSHA <sha> 0
   ```

   The second command must print `1` (`(integer) 1` in a terminal by default). An `unknown command` error means
   that the named command is unavailable. Without `EVALSHA`, idemptx cannot run its scripts. Without `SCRIPT LOAD`,
   it can run scripts Redis already holds, but cannot load a missing one, for example after a restart.
   `NOPERM` means the user lacks permission for the command that failed (`+script|load` or `+evalsha`).
   When 0.5.x falls back to transactions, it logs `Redis server does not support Lua scripting`.
   For a startup check, see *Lua scripting* in [docs/redis-compatibility.md](docs/redis-compatibility.md).

   If another user loads the scripts for your application, run `SCRIPT LOAD` as that user and `EVALSHA` as the user of
   your application, and have the new script, the one that takes the lock, loaded too.
3. **If it does not run them, change that before you upgrade.** Allow the scripts, or move to a Redis that runs them. If
   you move, take the keys along with the time they have left, and never let instances on the old and the new server
   serve the same requests: each server would have locks and responses of its own.
4. **Keep `+watch +multi +exec +unwatch`, if your Redis user has them, until no process runs 0.5.x any more.** You can
   then remove any of these permissions that nothing else using this Redis account needs. A backend object of 0.5.x that
   once found no scripts uses the transactions for as long as its process runs, also after you allow the scripts.
   Without these permissions, it would take locks that it cannot release.
5. **In tests with fakeredis**, install `fakeredis[lua]`.
6. **If your code calls `set` of a backend**, write with `commit_result` instead, and read with `get` (see *Breaking
   changes*).
7. **If you write cached responses yourself**, ensure that records under current keys use format version 2 before you
   upgrade. Preserve their remaining TTL and do not discard live idempotency records.
8. **If you override `default_detail` or match lock errors in logs**, check the response text and log patterns listed
   under *Changed*.

This version computes the same storage keys and signatures as 0.5.x and uses the same Redis key names, locks and cache
records of format version 2. On a Redis that runs Lua scripts, it replays the responses that 0.5.x stored, and instances
of both can serve the same requests at the same time, as during a rolling deploy or when you roll back; a record in the
unversioned 0.2.x format, which 0.5.x can still replay if signature validation is disabled or the signature matches, it
refuses (see *Breaking changes*). On a Redis that runs Lua scripts, `@coalesce` uses the same Redis key names and Lua
scripts as 0.5.x. Processes of both versions can share a run when both can identify the route across processes and use
the same Redis database, prefix, namespace and request key. See *Changed* for the field default that now limits sharing
to each event loop. Change `namespace` if old and new processes must not share responses. On a Redis that does not run
Lua scripts, don't deploy it: each request that needs the lock fails with a `redis.ResponseError` (a `500`, unless your
application handles it).

Replaying a cached response preserves the stored body bytes. When FastAPI serializes a new return value, a different
version of FastAPI may produce different bytes for the same value. If the endpoint returns a `Response` directly,
idemptx uses its body as supplied.

If you upgrade from a version before 0.5.3, read [Upgrading from 0.5.2](#upgrading-from-052) as well, which also says
what to read when you upgrade from an earlier version.

## [0.5.3] - 2026-12-18

### Changed

- [docs/coalescing.md](docs/coalescing.md#freshness-and-scope) no longer says that a response of `@coalesce` is at most
  one run of the endpoint old: newer runs may start and end while a request waits for its response. Nothing changes in
  how idemptx behaves (#43).
- [docs/redis-compatibility.md](docs/redis-compatibility.md) describes a known problem (*Cancelled requests without Lua
  scripting*): with `AsyncRedisBackend`, redis-py 8.0.0 or earlier and a server without Lua scripting, a cancelled
  request may not give its connection back to the client's pool. Nothing changes in how idemptx behaves.
- The calls that `@coalesce` makes to a sync `RedisBackend` no longer run in AnyIO's worker threads, but each in a new
  thread (see *Fixed*). This matters to an application whose own code runs in these calls, such as a credential provider
  or a response callback that it gave redis-py, if that code relies on the worker thread: see
  [Upgrading from 0.5.2](#upgrading-from-052) before you upgrade. `@idempotent` is not affected: its calls to a sync
  backend still run in AnyIO's worker threads (#44).

### Fixed

- A process with `@coalesce` on a sync `RedisBackend` could stay alive for ever once its event loop had ended, since
  0.5.0. The request concerned has no `Idempotency-Key`, and still runs as the event loop ends and cancels it. What
  `@coalesce` then sent to Redis, usually to release the claim of the run, could leave a worker thread that nothing told
  to end, and Python waits for its threads as it exits. `@idempotent` above `@coalesce` was affected for requests without
  a key; `@idempotent` alone, and `@coalesce` with an `AsyncRedisBackend`, an `InMemoryBackend` or no backend, were not.
  It was seen:
  - with Uvicorn, after Ctrl+C twice, or after one when `--timeout-graceful-shutdown` ran out while a plain `def`
    endpoint was running; and when Uvicorn was process 1 of a container, after a `docker stop`, if that time ran out in
    the same way: the container was then killed at the end of its own grace period;
  - in a script or a pytest test that ended its event loop with a request in progress, most often when something in the
    application, such as a `BaseHTTPMiddleware` or the clean-up of a dependency, still awaited as the request was
    cancelled.

  Each call that `@coalesce` makes to a sync `RedisBackend` now runs in a thread that ends with it. Two things are still
  not guaranteed. A process whose event loop does not run in a daemon thread waits, as it exits, for the calls to Redis
  that have started: without a `socket_timeout` on the client, and a limit on its retries, that may be for ever if Redis
  does not answer. And the claim of a run may still be in Redis once the process has exited: other processes whose
  requests wait for that run then claim it only once the claim has expired. See *The client* in
  [docs/coalescing.md](docs/coalescing.md#across-workers-and-pods) (#44).
- If a sync Redis call made by `@coalesce` raised `KeyboardInterrupt` or `SystemExit` while a request was waiting for
  it, the request could raise the same exception again during event loop shutdown and interrupt the cleanup of other
  tasks. The request no longer raises the exception a second time when it is cancelled during shutdown (#44).
- A plain `def` endpoint could run twice at the same time for one `Idempotency-Key` if the event loop shut down while it
  ran: the request released its lock although the endpoint went on in its worker thread, and a retry sent to another
  process ran it again. It was seen with Uvicorn, when `--timeout-graceful-shutdown` ran out, after Ctrl+C or, when
  Uvicorn was process 1 of a container, after a `docker stop`; and, with uvloop, after Ctrl+C twice. As long as the
  event loop runs, the request now waits for the endpoint to return, tries to keep its lock meanwhile, and then tries to
  store the response.

  Shutdown may take longer as a result: see [Upgrading from 0.5.2](#upgrading-from-052) before you upgrade. `@coalesce`
  waits for a plain `def` endpoint in the same way. See
  [Lock and concurrency](docs/advanced-usage.md#lock-and-concurrency), also for an endpoint that returns an awaitable
  and for a process that ends sooner, and [docs/coalescing.md](docs/coalescing.md#across-workers-and-pods) (#45).
- A lock could stay until `lock_ttl` had passed, and retries get `409`, although its request was over, if the event loop
  shut down while the request was releasing it. It was seen with Uvicorn, when `--timeout-graceful-shutdown` ran out
  while an `async def` endpoint ran. If shutdown interrupts both the request and its lock cleanup, the request now
  retries the cleanup at most once, within the same 5 seconds: see
  [Storage failures](docs/advanced-usage.md#storage-failures) (#45).
- If a refresh of the lock ended with a `CancelledError` while the request still needed the lock, the refreshes stopped
  without a message. The request now logs a warning and tries again at the next interval (#45).

### Upgrading from 0.5.2

Most applications need no change to their code or configuration: the public API, the options and their defaults, the
backend interface and the dependencies are those of 0.5.2, and so are the supported versions: Python 3.10 and later,
redis-py `>=4.5.5,<9` and FastAPI 0.110.1 and later. What changes is how a request ends if its event loop shuts down
while it runs, in which threads `@coalesce` calls a sync `RedisBackend`, and that a request goes on refreshing its lock
after a refresh that was cancelled. Two things to check before you upgrade:

- **The grace period of your deployment, if you have plain `def` endpoints.** When the event loop shuts down while such
  an endpoint runs, its request now waits for the endpoint to return. If Redis does not answer, a request with an
  `Idempotency-Key` then waits up to 10 seconds more, where it waited up to 5, so leave time for both. With Uvicorn, it
  may take one more Ctrl+C to end the process at once.
- **Code of your own that redis-py calls, if you use `@coalesce` with a sync `RedisBackend`**, such as a credential
  provider or a response callback. If it relies on AnyIO's worker thread, change it: `anyio.from_thread.run` and
  `run_sync` without a `token`, and `anyio.from_thread.check_cancelled`, now raise a `RuntimeError` there (with AnyIO
  4.11 to 4.16, its subclass `NoEventLoopError`), and what the code keeps in a `threading.local` is not there in the
  next call. An error that it does not catch makes no request fail: it is handled as any other failure of the Redis
  operation that it was raised in. If that is a claim or a poll, a warning says `Redis of a RedisBackend failed
  (error)`, and requests are coalesced within each event loop only for 5 seconds; if it is another, such as the one that
  closes a run, neither happens. Use code that needs no event loop there, or `asyncio.run`, or, to run a coroutine on
  the event loop of the application, `asyncio.run_coroutine_threadsafe(coroutine, loop).result(timeout)`, with a
  timeout, which does not cancel the coroutine; once the loop has closed, `run_coroutine_threadsafe` itself raises a
  `RuntimeError`.

0.5.3 computes the same storage keys and signatures as 0.5.2 and uses the same Redis key names, cache records and Lua
scripts, those of `@coalesce` included, so it replays the responses that 0.5.2 stored, and instances that run 0.5.2
and 0.5.3 can serve the same requests at the same time, as during a rolling deploy. The instances that still run 0.5.2,
though, keep the problems fixed above until they are replaced, and replacing them shuts them down: one whose event loop
shuts down while a plain `def` endpoint runs can still release the lock too early, and a retry, served by either
version, can then run the endpoint a second time. Where you can, let these instances finish their requests before you
stop them.

If you upgrade from a version before 0.5.2, read [Upgrading from 0.5.1](#upgrading-from-051) as well, which also says
what to read when you upgrade from an earlier version.

## [0.5.2] - 2026-12-17

### Changed

- The README is shorter: its reference sections are now pages of [`docs/`](docs/README.md), with their text unchanged.
  [docs/advanced-usage.md](docs/advanced-usage.md) has every option of `@idempotent`, *Choosing `key_ttl`*, *Lock and
  concurrency*, *Storage failures* and *Logging*; [docs/key-scope.md](docs/key-scope.md) has `key_scope`;
  [docs/coalescing.md](docs/coalescing.md) has `@coalesce`; [docs/redis-compatibility.md](docs/redis-compatibility.md)
  has *Redis Compatibility*; and [docs/limitations.md](docs/limitations.md) has *Limitations* and *Known limitations of
  the lock*. Where an earlier entry of this changelog names one of these sections as part of the README, the section is
  now on its page. For each section, the README keeps its heading, or its anchor in front of a link with the section's
  name, so that links to the sections of the README keep working, and it links to the section's page. In place of the
  text that moved, it has a summary of each section, a table of the options of `@idempotent` with their defaults, a
  new section, *Documentation*, that lists the pages, and, as short sentences, what matters before idemptx runs in
  production: how users are kept apart, what `key_scope` must return, what `@coalesce` shares, which Redis client and
  server settings matter, and what the lock does not guarantee. The translations of the README cover the README only:
  the pages of `docs/` are in English, and each translation marks its links to them as English. The source
  distribution includes the pages of `docs/`, and the package's documentation link, which PyPI shows, now leads to
  them instead of the README (#37, #38).
- The pages of `docs/`, the docstrings and the payments example now state the conditions of some sentences that promised
  more than idemptx does, such as when the requests that wait for a `@coalesce` run get its response, when a Redis
  failure gives a `500`, and what keeps a payment from being charged twice. They also give the values that the options
  of `@coalesce` accept. Nothing changes in how idemptx behaves (#41).

### Fixed

- `RedisBackend` and `AsyncRedisBackend` mostly looked only at whether what redis-py returned was true. When something
  other than Redis was at the other end of a connection and redis-py could read what it sent, they could take it for a
  success, or for a lock that another request holds. This was found with a TCP connection that had connected to itself:
  it reads back each command it sends, so that redis-py takes the command, an array, for the reply. It can happen to a
  client that connects to an address of its own machine, on a port in the range from which the system picks the local
  ports of outgoing connections (by default 32768 to 60999 on Linux, 49152 to 65535 on macOS), while nothing listens on
  one of the addresses it tries: `redis://localhost:56379` with a Redis, a container port or a tunnel that listens on
  `127.0.0.1` only, for example, since `localhost` usually stands for `::1` as well. A Redis on another host, or on port
  6379 with the default ranges, is not affected (#39).
  - On such a connection, the Lua scripts that refresh the lock, release it and store the response reported success
    although nothing had reached Redis, and taking the lock reported that another request held it. When the client's
    pool held such a connection next to ones to Redis, the endpoint could run twice for the same `Idempotency-Key`: a
    response could be lost without anything in the log, so that a retry ran the endpoint again once the lock had
    expired; a lock could expire while the endpoint ran, although the request kept refreshing it, so that a retry ran
    the endpoint at the same time; and a request that had lost its lock could still start the endpoint.
  - What redis-py returns to these backends is now checked before it counts. When it is neither what redis-py's own
    callback makes of a reply of Redis to that command nor that reply as it is, the operation raises
    `redis.InvalidResponse`, which is handled as any other storage failure (see *Storage failures* in
    [docs/advanced-usage.md](docs/advanced-usage.md#storage-failures)): the endpoint does not start when reading the
    cache, taking the lock or confirming it fails in this way; a refresh that does is logged, and does not count as one;
    and a response whose storing does is logged as unconfirmed, and `on_cache_error` applies. If no refresh succeeds
    before the lock expires, or the response was not stored, a retry can still run the endpoint again, as with any
    storage failure. The check cannot tell an invalid reply that redis-py itself turned into a valid value, or the reply
    to another command that happens to look right.
  - If your client may be affected, avoid such connections, before you upgrade and afterwards: connect to the numeric
    address on which Redis or the tunnel listens (`127.0.0.1` instead of `localhost`), on a port outside that range
    where you can choose it, and set `health_check_interval` on the client, with which redis-py finds some of these
    connections, though not all. Then restart the processes, or create the client's connection pool again: idemptx does
    not remove a connection from the pool. See *What is at the other end must be Redis* in
    [docs/redis-compatibility.md](docs/redis-compatibility.md).
  - A response callback that your application sets on the client (`set_response_callback()`) can now make an operation
    raise `redis.InvalidResponse`: see [Upgrading from 0.5.1](#upgrading-from-051) before you upgrade.

### Upgrading from 0.5.1

Most applications need no change to their code or configuration: the public API, the options and their defaults, the
backend interface and the dependencies are those of 0.5.1, and so are the supported versions: Python 3.10 and later,
redis-py `>=4.5.5,<9` and FastAPI 0.110.1 and later. 0.5.2 changes only what `RedisBackend` and `AsyncRedisBackend`
accept from redis-py as the result of their operations; `InMemoryBackend` and `@coalesce` behave as in 0.5.1. The
exception is an application that changes what its Redis client returns:

**Before you upgrade, check the response callbacks that your application sets on the client that it gives to idemptx**
(`set_response_callback()`). Some that worked with 0.5.1 now make the operation raise `redis.InvalidResponse`, those
that make:

- a bool of the reply to `SET`, which turns the `None` for a lock that is taken (`NX`) into `False`;
- a bool of the reply to `EVALSHA`, `DEL` or `EXISTS`;
- the integer `1` of a `WATCH` or a `SET` that succeeded;
- a `bytearray` of the reply to `GET`;
- a value of a subclass of a built-in type, such as an `int` or a `str` of your own, of the reply to any command of
  these backends.

Remove these conversions from the client that idemptx uses, or give idemptx a client of its own. A callback may return
what redis-py's own callback returns, or the reply as Redis sent it, so the `0` and `1` of `PEXPIRE` still work.
[docs/redis-compatibility.md](docs/redis-compatibility.md) lists the accepted values (*Response callbacks*). A subclass,
a wrapper or a mock of a Redis client must return these values too.

0.5.2 computes the same storage keys and signatures as 0.5.1 and uses the same Redis key names, cache records and Lua
scripts, those of `@coalesce` included, so it replays the responses that 0.5.1 stored, and instances that run 0.5.1
and 0.5.2 can serve the same requests at the same time, as during a rolling deploy. The instances that still run 0.5.1,
though, keep the problem fixed above until they are replaced: one whose client holds a connection to something other
than Redis can still lose a response, or let its lock expire while the endpoint runs, and a retry, served by either
version, can then run the endpoint again.

If you upgrade from a version before 0.5.1, read [Upgrading from 0.5.0](#upgrading-from-050) as well, which also says
what to read when you upgrade from 0.4.x or 0.3.x.

## [0.5.1] - 2026-12-16

### Fixed

- On a Redis server without Lua scripting, where the lock falls back to `WATCH`/`MULTI`/`EXEC` transactions, a
  transaction could run without its `WATCH` when the connection that the `WATCH` was sent on was dropped before the
  transaction was sent: by the application calling `disconnect()` on the client's connection pool while a request was
  releasing, refreshing or storing under its lock, for example. redis-py connects again at the next command without
  raising, and a `WATCH` holds on the connection it was sent on only. If another request also changed the lock or the
  stored response in between (it took the key over once this request's lock had expired, or stored its own response),
  releasing the lock could delete the other request's lock, refreshing it could extend that lock, and storing the
  response could overwrite a newer one or delete the other request's lock; a retry could then run the endpoint while
  the other request was still running it. The Lua scripts that a server with scripting runs, and taking a lock that
  nobody holds, were not affected (#35).
  - From the `WATCH` until the transaction is over, idemptx now refuses to let its connection connect again, so that
    nothing it refused is sent on a new connection, and starts the operation over from the `WATCH`, as it does when
    the connection fails during the transaction (a connection error or a timeout). idemptx counts these connection
    problems itself, together: three restarts at most, after which the operation raises `redis.ConnectionError` (a
    storage failure). A watched key that changed, or a `WatchError` that a response callback of the application
    raises, does not count, and starts the operation over as often as it happens, as before. A connection that failed
    during every transaction used to make the operation start over without end, with the client's default retry
    policy too. The `redis.ConnectionError` does not mean that nothing was written: each `MULTI` ... `EXEC` sent
    before may have run, under its own `WATCH`, with only its reply lost.
  - For the time of the transaction, the client's retry policy takes no part in it: from redis-py 5.0.2 on, a client
    that retries on `WatchError`, or on any exception, sent `MULTI` ... `EXEC` again without the `WATCH` once `EXEC`
    found a watched key changed. This also changes which errors redis-py turns into a `WatchError` during the
    transaction, and so count as connection problems: a connection error or a timeout while watching, whatever errors
    the client's policy lists. How other errors come out is up to redis-py.
  - idemptx does both by setting `connect`, `connect_check_health` and `retry` on that connection object until the
    pipeline resets, then putting back each that still has the value it set, so that the reset, whoever uses the
    connection next, the application's connect callbacks and the client's retry policy outside the transaction are
    left to redis-py. A `connection_class` of your own must connect through `connect` and `connect_check_health` only
    and let these and `retry` be set on its objects (an operation raises `TypeError` if they cannot be set).
  - Changing the client's retry policy during a transaction is not supported: call `set_retry()` when no lock
    operation is in progress. One called during a transaction applies to the rest of it and stays. Each refusal still
    counts, and as the new policy may run into several refusals before it gives control back, each of which counts,
    the operation may give up after fewer restarts; but a connection that fails during the transaction in which the
    policy changed may not count, so that the operation may start over more than three times: the limit holds only
    while the client's settings stay as they are. A policy that retries every exception without end may keep the
    operation in the client's own retries.

### Upgrading from 0.5.0

Most applications need no change to their code or configuration: the public API, the options and their defaults, the
backend interface and the dependencies are those of 0.5.0, and so are the supported versions: Python 3.10 and later,
redis-py `>=4.5.5,<9` and FastAPI 0.110.1 and later. 0.5.1 changes only what happens on a Redis server without Lua
scripting, on which the lock falls back to `WATCH`/`MULTI`/`EXEC` transactions; on a server with scripting, 0.5.1
behaves as 0.5.0 does. On a server without scripting, two cases are the exception:

- If your Redis client uses a `connection_class` of your own, make sure that its connections connect through `connect`
  and `connect_check_health` only, as redis-py's do: idemptx relies on it and does not check it. For the time of a
  transaction, idemptx sets `connect`, `connect_check_health` and `retry` on the connection object. If these cannot be
  set on its connection objects, a lock operation that uses the fallback raises `TypeError`.
- If your application calls the client's `set_retry()` while a lock operation may be in progress, call it only when
  none is: changing the retry policy during a transaction is not supported.

0.5.1 computes the same storage keys and signatures as 0.5.0 and uses the same Redis key names, cache records and Lua
scripts, those of `@coalesce` included, so it replays the responses that 0.5.0 stored, and instances that run 0.5.0
and 0.5.1 can serve the same requests at the same time, as during a rolling deploy. On a server without scripting,
though, the instances that still run 0.5.0 keep the problem fixed above until they are replaced: their transactions
can still run without their `WATCH`, and so delete or extend a lock that a request served by either version holds, or
overwrite a response that it stored.

If you upgrade from 0.4.x, read [Upgrading from 0.4.x](#upgrading-from-04x) as well, which also says what to read when
you upgrade from 0.4.0 or 0.3.x.

## [0.5.0] - 2026-12-15

### Added

- `@coalesce()`: concurrent identical `GET` and `HEAD` requests without an `Idempotency-Key` share one run of the
  endpoint within each event loop (opt-in per route). Options: `key_scope`, `key_func`, `ignore_headers`, `public`,
  `share_status_codes`, `wait_timeout`, `max_in_flight`, `max_response_bytes`. Nothing is cached: a request that
  arrives once the response has been handed out runs the endpoint again. Requests share a response only when their
  method, URL (or what `key_func` returns in place of the query), body, scope (`key_scope`) and headers are the same:
  every header but those in `ignore_headers`, which cannot leave out `Authorization`, `Proxy-Authorization`, `Cookie`,
  `Host` or `X-API-Key`, or, with `public=True`, which declares that the response does not depend on who asks, only
  `Host`, `Accept`, `Accept-Encoding` and `Accept-Language`. An exception, a response with `Set-Cookie` and a
  streaming or file response are never shared; a request with an `Idempotency-Key` header, even an empty one, whatever
  the case of its name, is never coalesced; and `@coalesce` never answers with an error of its own. See [Coalescing
  concurrent requests without an Idempotency-Key](README.md#-coalescing-concurrent-requests-without-an-idempotency-key)
  (#27).
- `CoalesceKeyFunc`, the type of `key_func`, exported from `idemptx` (#27).
- `@idempotent(..., required=False)` applied right above `@coalesce(...)`, over an `async def` endpoint: a request
  with a non-empty `Idempotency-Key`, whatever the case of the header's name, gets `@idempotent` alone, exactly as
  without `@coalesce`, and a request without one gets `@coalesce` alone. `@coalesce` above `@idempotent` or above
  another `@coalesce`, another decorator between the two (detected if its wrapper names the function it wraps as
  `__wrapped__`, as `functools.wraps` does), `@idempotent` applied to a method bound from `@coalesce`, and a plain
  `def` endpoint under both raise `TypeError` when applied; `@idempotent(required=True)` above `@coalesce` logs a
  warning when applied, since it refuses every request without a key. See [With
  `@idempotent`](README.md#with-idempotent) (#27, #32).
- `@coalesce(storage_backend=..., namespace=...)`: with a `RedisBackend` or `AsyncRedisBackend`, requests are also
  coalesced across workers and pods that use the same Redis, `prefix`, `namespace` and route; the request that runs the
  endpoint closes its run in Redis before it hands the response out (one more step, of at most 100 ms in all), and
  publishes the response after, if that step succeeded and requests of other processes joined the run; while the state
  of Redis does not go back in time, a request that arrives once the response went out never gets it (see "Freshness and
  scope" in the README). Redis failures fall back to per-worker coalescing, never to an error. Once idemptx sees that a
  request was cancelled (while it waits itself, for Redis, a worker thread or the end of a run; for an `async def`
  endpoint, once the cancellation comes out of the endpoint), it starts no Redis command for it but the release of a run
  it claimed (or the publish of a run it had closed already), and stops renewing a claim that no other request can take
  on: a plain `def` endpoint that runs to its end once its request was cancelled hands its response to the requests of
  its worker only, and requests of other processes run the endpoint again, possibly while it still runs. The claim is
  renewed in a task of its own, which stops once idemptx sees the cancellation: a renewal, or the `SCRIPT LOAD` that one
  needs, that this task starts in between can still reach Redis, before the run is released or closed as usual. An
  endpoint that cancels its own task and returns, or turns its cancellation into another exception, is handled as what
  it returns or raises. A route whose response model idemptx cannot encode the same way in every process (a class that
  its module does not hold under its qualified name, such as one that a `class` statement defines in a function, or one
  that `create_model` made, in a function or not, and that its module holds under another name, a type alias, a
  serializer in `Annotated`, a generic model of Pydantic 1) is coalesced within each event loop only; this is checked
  again for each request and before each claim in Redis, but a class swapped for another under the same name while other
  processes still run the old one needs a new `namespace`. It needs Redis 7 or 8 with Lua scripting, and the `TYPE`,
  `STRLEN`, `PTTL` and `TIME` commands on top of those of the backend; it has no `WATCH`/`MULTI` fallback: on a server
  that does not know `EVALSHA` or `SCRIPT`, a backend object logs a warning once and coalesces within each event loop
  only, for as long as it is used. An `InMemoryBackend` keeps coalescing within each event loop. See [Across workers and
  pods](README.md#across-workers-and-pods) (#33).

### Changed

- `SECURITY.md` says what `@coalesce` guarantees, with Redis and without, which uses of it are not vulnerabilities in
  idemptx (`public=True` on a route whose responses depend on who asks, an identity that is in none of the headers,
  query, body or scope, a `namespace` that does not tell apart what should be, Redis that fails, runs no scripts or goes
  back in time), and that `@coalesce` with Redis stores the responses it shares there, unencrypted, for 2 seconds
  (#27, #33).

### Upgrading from 0.4.x

No change to your code or configuration is needed. 0.5.0 adds `@coalesce` and the `CoalesceKeyFunc` type: `@coalesce`
does nothing on a route that it does not decorate, and `@idempotent` on a route without `@coalesce` behaves as in
0.4.1. The options of `@idempotent` and their defaults, the backend interface and the dependencies are those of 0.4.x,
and so are the supported versions: Python 3.10 and later, redis-py `>=4.5.5,<9` and FastAPI 0.110.1 and later. 0.5.0
computes the same storage keys and signatures as 0.4.1 and uses the same Redis key names, cache records and lock
scripts, so it replays the responses that 0.4.1 stored, and instances that run 0.4.1 and 0.5.0 can serve the same
requests at the same time, as during a rolling deploy. The keys that `@coalesce` writes in Redis start with the
backend's `prefix` followed by `coalesce:`, apart from those of `@idempotent`.

0.5.0 includes the fix released in 0.4.1. If you upgrade from 0.4.0, read [Upgrading from 0.4.0](#upgrading-from-040)
as well: for a request whose header names are all lowercase when it reaches `@idempotent`, 0.4.0 and 0.5.0 compute
the same storage key and signature, so the above holds for them, but not always for other requests. If you upgrade
from 0.3.x, read [Upgrading from 0.3.x](#upgrading-from-03x) too.

## [0.4.1] - 2026-12-14

### Security

- `@idempotent` did not find the `Idempotency-Key` header, or a header of the request signature (`signature_headers`,
  by default `authorization` and `cookie`), when the name of its line in the request was not lowercase
  ([GHSA-rjm7-6596-94x2](https://github.com/pypy-riley/idemptx/security/advisories/GHSA-rjm7-6596-94x2)). ASGI asks
  for lowercase request header names but does not require them: a server may keep the case that the client sent, and a
  middleware may add or rename a line, such as `Idempotency-Key` or `Authorization`, with another case. `@idempotent`
  read these headers with Starlette's `request.headers`, whose lookups match lowercase names only. A request whose
  header names were all lowercase when it reached `@idempotent` was not affected, whatever the client sent. The status
  codes below are those that `install_exception_handlers(app)` gives.
  - `Idempotency-Key` lines whose name was not lowercase were ignored, so a request with no other counted as having no
    key. With `required=True`, it got a `MissingKeyException` (`400`). With `required=False`, the endpoint ran with no
    lock and nothing stored, once for each retry, so it could run twice for one key.
  - A line of a signature header whose name was not lowercase was left out of the signature, so a request that reused
    a key with other credentials, sent under such a name, could get the response stored for the first request, its
    body and any `Set-Cookie` headers it stored included, instead of a `ConflictRequestException` (`422`). For that,
    the response had to be stored and not expired (`key_ttl`), the second request had to have the same method, path,
    non-empty `Idempotency-Key`, query parameters and body, the same scope when `key_scope` is set, and the same values
    on the lowercase lines of the signature headers, and the application had to let it reach the endpoint. With
    `key_scope` set to the authenticated user, requests of different users never shared a response.

  `@idempotent` now reads the request's header lines whatever the case of their names. The key is the value of the
  first `Idempotency-Key` line, and an empty one still counts as no key; the signature has the value of each line of a
  header, in their order.

### Upgrading from 0.4.0

No change to your code or configuration is needed: the public API, the options and their defaults, the backend
interface and the dependencies are those of 0.4.0, and 0.4.1 uses the same Redis key names, cache records and lock
scripts. For a request whose header names are all lowercase when it reaches `@idempotent`, 0.4.1 computes the same
storage key and signature as 0.4.0: if all of your requests are such, instances that run 0.4.0 and 0.4.1 can serve the
same requests at the same time, as during a rolling deploy. 0.3.x reads these headers as 0.4.0 does, so what follows
applies to an upgrade from 0.3.x as well.

Otherwise, when 0.4.0 serves one attempt of an operation and 0.4.1 another, in either order, the two versions may not
agree. The status codes below are those that `install_exception_handlers(app)` gives.

When the first `Idempotency-Key` line of a request is not lowercase, 0.4.1 takes its value as the key, where 0.4.0 took
the value of the first lowercase line, if any. This matters whether signature validation is on or off:

- **Another lock.** When both lines have a value and the values differ, the two attempts get different storage keys:
  they share no lock and no stored response, so the endpoint runs again, even while the other attempt still runs.
- **A run without idempotency.** When only one of the two lines has a value, as when the request has no lowercase
  `Idempotency-Key` line, the version that reads the other finds no key. With `required=False`, it runs the endpoint
  with no lock and nothing stored, which leaves nothing for the other version to find, so the endpoint runs again. With
  `required=True`, it raises `MissingKeyException` (`400`) and runs nothing.

**Signature conflicts** can happen even when the name of every `Idempotency-Key` line is lowercase. When both versions
read the same non-empty key, the two attempts have the same scope (or `key_scope` is not set), and signature validation
is on (`validate_signature=True`, the default), 0.4.1 puts in the signature each line of a header in
`signature_headers` whose name is not lowercase, which 0.4.0 left out. The two attempts share the lock, but while a
response that one version stored has not expired (`key_ttl`), an attempt that the other version serves, with otherwise
the same inputs, gets a `ConflictRequestException` (`422`) instead of that response. With signature validation off, no
signature is computed, so there is no such conflict. When no response was stored, as when the endpoint raised an
exception or its status code is not cached, the attempt runs the endpoint again, as it would with one version.

These differences outlast the deploy: a request can finish before the switch and be retried after it, and a response
that 0.4.0 stored keeps its signature until it expires (`key_ttl`). Changing every instance at once, even while no
request is in progress, does not cover the retries of operations that have completed. So, before you upgrade:

- Check which header names reach `@idempotent` on every way into the application: those that your servers give and
  the lines that each middleware adds or renames. If they are all lowercase, nothing changes.
- Otherwise, plan for the retries that come after the switch. For the operations affected, switch only once their
  earlier attempts can no longer be retried, or make sure that the system that records their side effect deduplicates
  it on its own, as described under [Known limitations of the lock](README.md#known-limitations-of-the-lock), and
  decide how to handle retries that meet a response stored by 0.4.0. Making those names lowercase in a middleware
  calls for the same care: in front of 0.4.0, it gives these requests the keys and signatures of 0.4.1.
- Send at most one `Idempotency-Key` line, with a value: when a proxy or a middleware adds another, the key depends on
  which line each component reads.

## [0.4.0] - 2026-12-13

### Added

- `key_scope` option of `@idempotent`, keyword-only: a function that takes the request and returns its scope, a string
  such as the ID of the authenticated user or tenant. Requests with different scopes never share a lock or a stored
  response, whatever their signatures. It is called once for each request with an `Idempotency-Key`, before the cache is
  read or the lock taken; a coroutine function, or a `partial`, a bound method or an object whose call ends in one, runs
  on the event loop, a plain function in a worker thread of its own limiter (at most 40 per event loop), not in the
  threadpool of endpoints. An awaitable it returns is awaited once; a `Task` or a `Future` is never cancelled, being the
  application's, and an exception it raises is retrieved, even once its request has stopped waiting for it, never left
  for asyncio to hand to the event loop's exception handler; a `Future` of another event loop fails the request. A plain
  function keeps its thread until it returns, even once its request is cancelled; a request cancelled while `key_scope`,
  or what it returned, runs ends with that cancellation before the cache is read or the lock taken, whatever `key_scope`
  then returns or raises, and nothing is logged; a coroutine it returns that has not started then is closed. An
  `HTTPException` that it, or the awaitable it returns, raises is passed on; any other exception, a failure to wait for
  a `Future` it returns (whatever that raises, an `HTTPException` included), or a result that is not a non-blank `str`
  that can be encoded as UTF-8, judged from its actual type whatever it overrides, `__class__` included, fails the
  request with a `RuntimeError` (a `500`) and logs one error with the function's name, the HTTP method, the route's path
  template, what went wrong and the type's name, without the scope, the exception's message, its traceback or the
  request's actual path. The
  decorator raises `TypeError` when `key_scope` does not take the request as its only parameter (`*args`, `**kwargs` and
  those that a `functools.partial` binds aside, as long as it leaves one position, for the request: by keyword, or by
  position those before the request and, on Python 3.14 and later, those after a `functools.Placeholder` that holds its
  place): `Depends(...)`, a class, or a function with any other parameter, whatever its default or annotation, so that a
  FastAPI marker such as `Header()`, `Depends(...)` or a pydantic `Field()`, which idemptx would not resolve, can never
  be among them. The call is followed, from each object's actual type, through `functools.wraps`, a `partial`, a bound
  method or its `__call__` method-wrapper and the `__call__` of an object, to a Python function, whose parameters are
  read from its code (annotations are neither read nor evaluated) and whose code flags alone tell whether `key_scope`
  runs on the event loop, or to an `operator.attrgetter`, `itemgetter` or `methodcaller`; no other code of the
  application runs meanwhile, such as a `property`, a `__repr__` or a `__hash__`. What cannot be followed is refused,
  with a fixed message: a builtin or another callable written in C, such as `len`, an `lru_cache` wrapper, or
  `operator.call` and `Context.run`, which would pass the request on to code that cannot be checked; a `__call__` that a
  `property` or another descriptor computes; a subclass of `partial` that overrides `__call__`; a `partial` set as a
  class's `__call__` (write `staticmethod(partial(...))`); and a call that leads back to itself, takes more than 64
  steps (each partial, method, object, wrapper and function on the way, the one it ends in included) or binds more than
  256 arguments. Give `key_scope` other values through a closure, or bind them with `functools.partial`, e.g.
  `partial(scope, prefix='user-v1')` for `def scope(request, prefix)`, `partial(scope, 'user-v1')` for
  `def scope(prefix, request)` or, on Python 3.14 and later, `partial(scope, Placeholder, 'user-v1')` for
  `def scope(request, prefix)`; a `partial` must not bind a FastAPI marker either. See [Isolating keys per user or
  tenant (`key_scope`)](README.md#isolating-keys-per-user-or-tenant-key_scope) (#22).
- `KeyScope`, the type of `key_scope`, exported from `idemptx` (#22).

### Changed

- README: *Isolation between users* under Limitations describes `key_scope`, and what it changes for
  `signature_headers`, renewed access tokens and keys that other clients can guess. `SECURITY.md` says what a
  `key_scope` guarantees and which mistakes in using it are not vulnerabilities in idemptx (#22).

### Upgrading from 0.3.x

No change to your code or configuration is needed. 0.4.0 adds the `key_scope` option, keyword-only and off by default,
and the `KeyScope` type; the other options and their defaults, the backend interface and the dependencies, supported
Python versions included, are those of 0.3.x. Without `key_scope`, or with `key_scope=None`, 0.4.0 uses the same storage
keys, Redis key names, cache records and lock scripts as 0.3.x, so it replays the responses that 0.3.x stored, and
instances that run 0.3.x and 0.4.0 can serve the same requests at the same time, as during a rolling deploy. Setting
`key_scope` on an endpoint, changing what it returns or removing it changes that endpoint's keys: read *Turning
`key_scope` on, changing it or turning it off* under [Isolating keys per user or tenant
(`key_scope`)](README.md#isolating-keys-per-user-or-tenant-key_scope) first.

## [0.3.1] - 2026-12-13

### Fixed

- In 0.3.0, cancelling an anyio cancel scope while a plain `def` endpoint was running could interrupt storage of its
  response. Such a cancellation can come from a request-timeout middleware built on `anyio.CancelScope`, or from
  Starlette's `BaseHTTPMiddleware` when its `dispatch` gives up on `call_next` (e.g.
  `asyncio.wait_for(call_next(request), timeout)` raising `TimeoutError`). A write already sent could still succeed.
  If no response was stored, a retry could run the endpoint again after the lock expired (the default `hold_lock`
  policy) or as soon as the lock was released (`release_lock`). anyio cancels a request again at each unshielded
  cancellation checkpoint for as long as it is in the cancelled scope, and that could interrupt storing the response;
  the server cancels a request once (e.g. when it shuts down), and its cancellation did not (#20).
  - The request now tries to store the response before the cancellation goes through, whatever cancelled it, and a
    retry replays it if it was stored; if storing it cannot be confirmed, `on_cache_error` applies. The same goes for
    an `async def` endpoint that returns its value although an anyio cancel scope cancelled its request, as one does
    whose last `await` is `run_in_threadpool`. If the endpoint reaches another unshielded cancellation checkpoint
    before returning, it is interrupted there, as before.
  - The request waits at most 5 seconds for serializing and storing that response, then, as before, at most 5
    seconds for settling the lock: at most 10 seconds in all once the endpoint has returned, not counting the time the
    endpoint itself runs. These limits hold while the event loop can run other work: code that blocks it, such as a
    response class whose `render` runs for a long time, delays them, so the response may still be stored once the
    time is up, and the lock is settled that much later. A timeout middleware that waits for the whole app to finish
    may respond later because the request now waits for the attempt to store the response. A request cancelled by the
    server used to wait for that write without limit. If the request stops waiting while rendering is still in
    progress, `on_cache_error` applies as well: the default `hold_lock` policy now tries to keep the lock until it
    expires instead of releasing it. No write starts afterwards. A return value that fails to render while the request
    is still waiting releases the lock, as before, and a write already sent when the request stops waiting may still
    complete.
  - While a `def` endpoint kept running after such a cancellation, its request woke up on every iteration of the
    event loop, keeping it busy. Fixed.
- A request cancelled while it settled its lock, or while its endpoint ran, did not always end with that
  cancellation. With anyio 4, a new `CancelledError` escaped the cancel scope, so a timeout middleware sent no
  timeout response: when the request was cancelled while it settled its lock, or when a `def` endpoint raised an
  exception after the cancellation, a `CancelledError` of its own included. A cancellation that arrived while the lock
  was settled replaced the one that the request was already ending with. The request now ends with the first
  cancellation it received, the same exception, and one that reaches it while it settles its lock goes through once
  that is done (#20).
- The 5-second limit on settling the lock did not hold for a backend call that does not give in to being cancelled
  (e.g. a client that waits to clean up its connection first): the request waited for it without limit. The request
  now stops waiting when the limit is reached; a write already sent may still complete, and never overwrites another
  request's response. The lock's heartbeat now also stops once the lock is settled: a refresh of a sync backend that
  has not started in its worker thread by then never does, and one in progress that swallows the cancellation may
  still go on waiting, but no other refresh follows once it ends (#20).
- When the server cancelled a request that was waiting for a call of a sync backend (e.g. `RedisBackend`), the call
  gave its worker thread back to the limit of 40 per event loop although it still ran, so a stalled backend could get
  more threads, and connections, than that. A call now keeps its thread until it returns, also one that its request
  stopped waiting for because a time limit above ran out, and a call that has not started by then never does. While
  40 calls are stuck, other sync backend calls on that event loop, lock refreshes included, wait for a thread (#20).
- With anyio 3, when a sync backend call waiting for a worker thread was cancelled just as a thread was handed to it,
  the calls waiting behind it, lock refreshes included, could go on waiting although threads were free, and a call
  could take a thread just handed to another, so that more than 40 ran at once. Sync backend calls now get their
  threads first come, first served, with every supported anyio version, and one whose request is cancelled as it is
  handed a thread passes the thread on instead of starting (#20).

### Upgrading from 0.3.0

No change to your code or configuration is needed: the public API, the options and their defaults, the backend
interface and the dependencies are those of 0.3.0. 0.3.1 uses the same keys, cache records and lock scripts, so it
reads what 0.3.0 stored, and instances that run 0.3.0 and 0.3.1 can serve the same requests at the same time, as
during a rolling deploy.

## [0.3.0] - 2026-12-12

0.3.0 changes how responses are cached and how the lock works, and it does not read the data that 0.2.x stored: read
[Upgrading from 0.2.x](#upgrading-from-02x) before you deploy it. These notes cover every change since 0.2.2. If you
tried a release candidate, [Changes since the release candidates](#changes-since-the-release-candidates) lists what
changed since 0.3.0rc1 and 0.3.0rc2.

### Upgrading from 0.2.x

Go through the three lists below in order: what may need a change in your code, what behaves differently without
one, and how to switch a running deployment.

#### 1. Changes your code may need

- **Custom storage backends.** A subclass of `StorageBackend` or `AsyncStorageBackend` must implement the new
  interface; `RedisBackend`, `AsyncRedisBackend` and `InMemoryBackend` already do. The module `idemptx.backend.base`
  ([source](https://github.com/pypy-riley/idemptx/blob/main/src/idemptx/backend/base.py)) is the reference. idemptx
  passes `ttl` and `token` as keyword arguments.
  - Locks have owners. `acquire_lock(key, ttl, token)` stores the caller's token with the lock and returns whether
    `token` holds it. `release_lock(key, token)` deletes the lock only while `token` holds it (an atomic
    compare-and-delete) and returns whether it did.
  - When `token` already holds the lock, `acquire_lock` must return `True` and leave the lock's expiry unchanged: a
    client that retried the command after its reply was lost then finds the lock that its first attempt took.
    Returning `False` there makes the request answer `409` for its own lock.
  - idemptx makes a new token each time a request claims a key (one per lease), so the same token always means the
    same request.
  - New abstract method `refresh_lock(key, ttl, token)`: reset the lock's expiry to `ttl` seconds from now, only
    while `token` holds it, and return whether it did.
  - New abstract method `commit_result(key, value, ttl, token)`, which idemptx now uses to store responses, in one
    atomic step: store `value` and release the lock if `token` holds it, or store `value` if nobody holds the lock
    and no response is stored for `key`; otherwise change nothing. Return whether `value` was stored.
  - `set` is still part of the interface, but idemptx no longer calls it.
  - Locks and cached responses must live in separate namespaces: `get(key)` never returns a lock.
  - TTLs are in seconds and may be fractions (`float`, where 0.2.x annotated them `int`).
  - The stored `value` has a new format (a JSON-serializable dict holding the response's bytes, base64-encoded, and
    its raw headers): store it and return it as it is. The interface types it as `dict[str, Any]`.
  - The methods of a sync backend now run in worker threads, up to 40 at a time per event loop, instead of on the
    event loop: they must be thread-safe.
- **Exception constructors.** `IdempotencyException`, `MissingKeyException`, `IdempotencyConflictException` and
  `ConflictRequestException` now take `(detail=None)`, and `RequestInProgressException` takes
  `(detail=None, *, retry_after=None)`. In 0.2.x they took any positional arguments, as `Exception` does; more than
  one now raises `TypeError` where the exception is created. Pass a single message, and keep anything else in an
  attribute of your own subclass (this works on 0.2.x too, so it can be changed before the upgrade):

  ```python
  # 0.2.x
  raise ConflictRequestException('Payload differs', order_id)

  class OrderConflict(ConflictRequestException):
      def __init__(self, message, order_id):
          super().__init__(message, order_id)

  # 0.3.0
  raise ConflictRequestException(f'Payload differs for order {order_id}')

  class OrderConflict(ConflictRequestException):
      def __init__(self, message, order_id):
          super().__init__(message)
          self.order_id = order_id
  ```

  Created without a message, or with `None`, an exception now has its class's `default_detail` as `detail`,
  `str(exc)` and `exc.args[0]`, where 0.2.x gave `''` or `'None'` as `str(exc)`. The exceptions that idemptx raises
  itself carry the same messages as in 0.2.x.
- **Code that calls a backend itself.** `acquire_lock` and `release_lock` of `RedisBackend`, `AsyncRedisBackend` and
  `InMemoryBackend` require a `token`, and `release_lock` deletes the lock only for the token that holds it and
  returns a `bool`. The key that idemptx passes to a backend is no longer `idempotency:<path>:<key>` but a hash of the
  method, the path and the `Idempotency-Key`, and cached values have a new format, so code that read, stored or
  released entries through a backend with 0.2.x's keys or values must change. Code that reads an entry with 0.2.x's
  keys, e.g. `backend.get('idempotency:/orders:<key>')`, does not fail on 0.3.0: it gets `None`, because 0.3.0 stores
  its entries under other keys. 0.3.0 has no public API to look up or delete the entry of a given `Idempotency-Key`.
  If you need one, please [open an issue](https://github.com/pypy-riley/idemptx/issues).
- **Type checking.** 0.3.0 ships a `py.typed` marker, so mypy checks your code against idemptx's annotations instead
  of treating idemptx as untyped, and type checkers may report errors that they did not report with 0.2.x.
  `@idempotent(...)` gives the decorated function the type it has at runtime: a coroutine function with the
  endpoint's parameters, for a plain `def` endpoint too, that returns a `Response`; with `required=False`, its result
  is typed `Any`, since a request without an `Idempotency-Key` gets the endpoint's own return value.
- **redis-py 4.5.5 or newer** (`>=4.5.5,<9`; 0.2.x allowed `>=4.2,<6`). idemptx cancels Redis commands in flight in
  normal operation, e.g. a lock refresh that is still waiting for its reply when the request ends. With redis-py
  4.2.0–4.4.3 and 4.5.0–4.5.3, cancelling an async command can let a later command on the same connection read its
  reply, so that a request gets another request's cached response
  ([CVE-2023-28858](https://github.com/advisories/GHSA-24wv-mv5m-xv4h),
  [CVE-2023-28859](https://github.com/advisories/GHSA-8fww-64cx-x8p5)); 4.4.4 and 4.5.4 can leave the connection
  unusable on the `WATCH`/`MULTI` fallback that idemptx uses when the server does not support Lua scripting.
  redis-py 6, 7 and 8 are now supported: their defaults for retries, timeouts, connections and protocol differ, see
  [Redis Compatibility](README.md#-redis-compatibility).
- **FastAPI 0.110.1 or newer** (0.2.x accepted any version) and **Python 3.10 or newer** (0.2.x declared 3.9, but
  could not be imported on it). `pydantic` is no longer a direct dependency: it comes with FastAPI, and Pydantic 2 is
  what CI tests. `anyio` (`>=3.4.0,<5`) is a new direct dependency; FastAPI already installs it.
- **Invalid options raise when the decorator is applied**: `ValueError` if `key_ttl` or `lock_ttl` is not a finite
  number > 0, `wait_timeout` is not a finite number >= 0, or `on_cache_error` is not `'hold_lock'` or
  `'release_lock'`; `TypeError` if `signature_headers` is a string. 0.2.x accepted e.g. `key_ttl=0`.
- **`hash_request`** (in `idemptx.decorator`, not part of the public API) takes the signature headers as a third
  argument and returns different hashes.

#### 2. Behavior that changes without a code change

- **`key_ttl` defaults to 3600 seconds (1 hour)** instead of 300 (5 minutes). Five minutes covered a client's
  automatic retries, but a request resent after a longer outage, or submitted again by the user a few minutes later,
  ran the endpoint again. Responses now stay cached 12 times as long, so Redis holds up to 12 times as many of them:
  within an hour of the upgrade, the memory they take grows to up to 12 times what it was (it is about cached
  responses per second × memory per response × `key_ttl`, see [Choosing `key_ttl`](README.md#choosing-key_ttl)).
  Make sure Redis has room for them before you upgrade, or pass `key_ttl=300` to keep the old default.
- **Request signature.** It now covers the method, the path, the query parameters sorted by name, the raw body bytes
  and only the headers in `signature_headers` (default `('authorization', 'cookie')`). 0.2.x hashed the full URL,
  host included, and every header, so a retry with another `User-Agent` or tracing header conflicted. A retry whose
  `Authorization` or `Cookie` header changed still conflicts, e.g. after the client renewed its access token: see
  *Isolation between users* in the README before narrowing `signature_headers`. A body that is not UTF-8 no longer
  raises.
- **422 for a reused key with a different request.** The new `install_exception_handlers(app)` answers
  `ConflictRequestException` with `422`, `RequestInProgressException` with `409` and `Retry-After: 1`, and
  `MissingKeyException` with `400`. 0.2.x had no handler (these errors were `500`s unless you added one), and this
  project's own tests mapped a conflict to `409`. To keep `409`, register your own handler for
  `ConflictRequestException`. Without `install_exception_handlers`, the exceptions stay unhandled, as before. A
  handler of your own for one of these exceptions takes precedence over `install_exception_handlers(app)` whenever you
  register it, but a handler for their base class, `IdempotencyException`, e.g. one you added for 0.2.x, does so only
  if you register it after that call: registered before, it is replaced.
- **5xx responses are not cached** by default (`cache_status_codes=range(100, 500)`), so a retry after a server error
  runs the endpoint again. 0.2.x cached a `JSONResponse` whatever its status; `cache_status_codes=range(100, 600)`
  caches 5xx again.
- **`lock_ttl` and `key_ttl` are separate.** 0.2.x held the lock for `key_ttl` (300 s by default). The lock now lives
  for `lock_ttl` (30 s by default) and is refreshed every `lock_ttl / 3` seconds while the endpoint runs, so the
  endpoint can run longer; `key_ttl` only sets how long a response stays cached. A crashed process blocks its key for
  at most `lock_ttl`, after which a retry runs the endpoint again.
- **A cache write that raises holds the lock** (`on_cache_error`, default `'hold_lock'`). When the endpoint returned a
  response to cache and storing it raises, or the request is cancelled before it is stored, the request tries to keep
  its lock until `lock_ttl` expires, so retries in that window get `409` instead of running the endpoint again. 0.2.x
  logged the error and released the lock, so a retry ran the endpoint again: `on_cache_error='release_lock'` does
  that. The error is now logged with its traceback, as unconfirmed, since the write may have gone through.
- **Every response is cached and replayed exactly.** Endpoints that return a dict, a list or a Pydantic model, or
  that use `response_model`, work (0.2.x failed with a `500`, its own Quick Start included); the value is rendered
  the way FastAPI does it. Any `Response` other than `StreamingResponse` and `FileResponse` is cached (0.2.x cached
  only `JSONResponse`). A replay has the original body bytes, status code and headers, several `Set-Cookie` headers
  included. Streaming and file responses are passed through without caching, with a warning logged once per
  endpoint.
- **Plain `def` endpoints** run in the threadpool, as in FastAPI (0.2.x failed with a `500`).
- **`wait_timeout`.** 0.2.x slept in steps of 0.1 s up to `wait_timeout`, returned the cached response if one
  appeared and otherwise raised `RequestInProgressException`; it never ran the endpoint. Now a waiting request checks
  every 0.1 s and replays the response as soon as it is stored; if the other request releases the key without storing
  one (it failed, or its response is not cached), the waiting request takes the key over and runs the endpoint. The
  deadline is measured on a monotonic clock and includes the time spent in backend calls. `0`, the default, still
  answers `409` at once.
- **The HTTP method is part of the key**: the same `Idempotency-Key` on the same path with another method is a
  separate entry. 0.2.x shared one: it answered with a signature conflict, or, with `validate_signature=False`,
  replayed the other method's response.
- **`X-Idempotency-Signature`** is not added to new responses with `validate_signature=False`.
- **`InMemoryBackend`** measures TTLs on a monotonic clock and drops expired entries; 0.2.x kept them forever.

#### 3. Deploying

- **New key format.** 0.3.0 stores cached responses and locks under `<prefix>cache:{<hash>}` and
  `<prefix>lock:{<hash>}` (the braces are part of the key), where the hash covers the method, the path and the
  `Idempotency-Key`. It does not read anything 0.2.x stored (with the default prefix,
  `idempotency:idempotency:<path>:<key>`, and the same with `:lock` appended for locks); those entries expire after
  their `key_ttl`.
- **No rolling deploy.** 0.2.x and 0.3.0 do not see each other's locks or responses: while both serve requests, the
  same key can run the endpoint once on each.
- **Requests that 0.2.x handled run again.** After the switch, a retry of a request that 0.2.x handled within its
  `key_ttl` runs the endpoint again on 0.3.0, and a request still running on 0.2.x does not block a retry on 0.3.0.
- **Switch all instances at once**, at a time of low traffic. For endpoints that must not run twice, either stop
  serving them on 0.2.x and start them on 0.3.0 only when 0.2.x's `key_ttl` (300 s by default) has passed since the
  last request 0.2.x handled, or accept that a retry during the switch runs them again.
- **Redis memory.** With the new default `key_ttl`, plan Redis's memory as described above, and use
  `maxmemory-policy noeviction` on the Redis that idemptx uses: an evicted response or lock lets a retry run the
  endpoint again. *Memory limit and eviction* under [Redis Compatibility](README.md#-redis-compatibility) explains
  why, and what idemptx does when that Redis is full.
- **Redis permissions.** 0.2.x only ran `GET`, `SET` and `DEL`. 0.3.0 also runs `PEXPIRE` and `EXISTS`, inside Lua
  scripts that it runs with `EVALSHA` and `SCRIPT LOAD`, and Redis checks the commands a script runs against the
  user's permissions too. A Redis user restricted by an ACL needs `+pexpire +exists +evalsha +script|load` in
  addition, for the same keys; with the default prefix, all it needs is
  `~idempotency:* +get +set +del +pexpire +exists +evalsha +script|load`.
  - Without `PEXPIRE` or `EVALSHA`, a request that is to run the endpoint fails with a `500` before the endpoint
    runs, and so it does without `SCRIPT LOAD` whenever the server does not have the scripts loaded (e.g. after a
    restart).
  - Without `EVALSHA`, or without `SCRIPT LOAD` while the server has not loaded the scripts, such a request cannot
    release the lock it took either: retries with the same key get `409` until `lock_ttl` expires (30 s by default),
    and then `500` again.
  - Without `DEL`, responses are stored and replayed, but storing each one logs an error and leaves its lock in place
    until `lock_ttl` expires.
  - Without `EXISTS`, a response is not stored when the request's lock expired while the endpoint ran.

  *ACL permissions* under [Redis Compatibility](README.md#-redis-compatibility) covers servers without Lua scripting
  and what redis-py needs to connect.

### Breaking changes

- Custom backends must implement, and code that calls a backend must use, the owned-lock interface: `token`
  arguments, `refresh_lock` and `commit_result` (#9).
- The exception classes take a single optional `detail`, and `RequestInProgressException` also a keyword-only
  `retry_after`, instead of any positional arguments (#6).
- Cached responses and locks use a new key format; 0.2.x data is not read, and old and new versions must not serve
  the same requests at the same time (#9).
- A Redis user restricted by an ACL also needs `PEXPIRE`, `EXISTS`, `EVALSHA` and `SCRIPT LOAD` (#9).
- Requires Python 3.10+, FastAPI 0.110.1+ and redis-py `>=4.5.5,<9` (#6, #10).
- With `install_exception_handlers`, a reused key with a different request is a `422` (#6).
- The request signature covers fewer headers, 5xx responses are not cached by default, and the cache record format
  changed (#7).
- The lock lives `lock_ttl` instead of `key_ttl`, a failed cache write holds the lock by default, and `wait_timeout`
  can take over a released key (#9).
- `key_ttl` defaults to 3600 seconds instead of 300. Before upgrading, make sure Redis has room for up to 12 times as
  much memory for cached responses as they take now (see [Choosing `key_ttl`](README.md#choosing-key_ttl)), or pass
  `key_ttl=300` to keep the old default (#15).

### Added

- `install_exception_handlers(app)` and `idempotency_exception_handler`, which answer idempotency errors with the
  status codes of the IETF draft *The Idempotency-Key HTTP Header Field*. Every exception carries `status_code`,
  `detail` and `headers`; `RequestInProgressException` sends `Retry-After` (`default_retry_after`, 1 s) (#6).
- `signature_headers` and `cache_status_codes` options (#7).
- `lock_ttl` and `on_cache_error` options; locks are refreshed while the endpoint runs (#9).
- `refresh_lock` and `commit_result` in the backend interface (#9).
- `sweep_interval` option of `InMemoryBackend` (default 60 s) (#9).
- Support for redis-py 6, 7 and 8 (#10).
- The endpoint's `Request` parameter can have any name (#7).
- `idemptx.__version__`, the installed version, read from the package metadata (`'0+unknown'` if the package is
  imported without its metadata, e.g. from a source tree). It is not in `__all__`, so `from idemptx import *` does
  not import it (#14).
- `py.typed` marker and trove classifiers (#6). The public API is fully annotated:
  `pyright --verifytypes idemptx --ignoreexternal` finds it 100% typed (#14).
- [`examples/payments`](examples/payments), a payment API to run with Redis in Docker Compose, with the settings the
  README recommends for payments. Its demo client shows a retry replayed without a second charge, `422` for a key
  reused with a different body, `409` with `Retry-After` for a retry while the payment runs, and `400` without a key.
  The README links to it under *Examples* (#18).
- README sections on error responses (#6), the lock and storage failures (#9), Redis compatibility (#10) and the
  lock's known limitations; *Choosing `key_ttl`*, with recommended values and an estimate of the Redis memory that
  cached responses take, and *Memory limit and eviction* under Redis Compatibility, on why the Redis that idemptx uses
  needs `maxmemory-policy noeviction` and what idemptx does when that Redis is full (#15); and *Logging*, on
  configuring logging so that idemptx's warnings and errors show their time, level and logger (#15).
- README, *Error Responses*: a handler for `IdempotencyException` itself takes precedence over
  `install_exception_handlers(app)` only if it is registered after that call, which replaces a handler for the base
  class registered before it (#15).
- README, *Retries and timeouts* under Redis Compatibility: without retries on the Redis client, the first command on
  a pooled connection after Redis restarts or fails over can fail, and that request gets a `500` (the endpoint does
  not run). It shows a retry setting for the sync and the async client that avoids it, tested with redis-py 4.5.5 to
  8.2, and how long a failing command can take with it (#15).
- README, *Isolation between users* under Limitations: a retry sent after the client renewed its access token gets
  `422`, like a retry whose `Cookie` changed, and clients should use random, unpredictable keys, such as a UUID v4.
  Another client can use a key it can guess, such as an order number, with the same method and path, and of two
  requests with the same key, the second does not run: it gets `409` while the first runs (with the default
  `wait_timeout=0`), and once the first one's response is stored, `422` if their signatures differ and
  `validate_signature` is on, or else that response, replayed. So a client that uses the key first keeps the request
  it was meant for from running, and one that uses it later can receive that request's response. The Quick Start
  says how clients send the key (#19).
- README, *Status codes* under Limitations: a retry after a response that was not cached (a `5xx` by default) or
  after the endpoint raised runs it again, and so repeats what the first attempt did before it failed, such as a
  charge whose confirmation was lost; pass the `Idempotency-Key` on to the service that makes such a change, or
  deduplicate the change where it is recorded (#18).
- The README in Traditional Chinese (`README.zh-TW.md`), Simplified Chinese (`README.zh-CN.md`), Spanish
  (`README.es.md`), Japanese (`README.ja.md`), Korean (`README.ko.md`) and German (`README.de.md`), linked from the
  top of `README.md`. `README.md` stays the authoritative version, and CI fails when a translation was not updated
  for the current `README.md` (#13).
- `CONTRIBUTING.md` (#6) and `AGENTS.md` (#8) for contributors, and this changelog, which the sdist includes.
- CI tests Python 3.10 to 3.15; redis-py 4.5.5, the newest 5.x, 6.x and 7.x, and the newest release the range
  allows; FastAPI 0.110.1 and the newest; and Redis 7 and 8 (#6, #10, #12).

### Changed

- The request signature covers the method, the path, the sorted query parameters, the raw body and the headers in
  `signature_headers`, instead of the full URL and every header (#7).
- 5xx responses are not cached by default (#7).
- Responses are rendered as FastAPI would (`response_model`, `response_class`, `status_code`, and the status code,
  headers and cookies set on FastAPI's temporary `Response`) and cached as exact bytes in a versioned record (#7).
- `StreamingResponse` and `FileResponse` are passed through without caching, with a warning (#7).
- `X-Idempotency-Signature` is not added with `validate_signature=False` (#7).
- Keys include the HTTP method and are hashed; locks and cached responses are stored under separate keys (#9).
- Locks are owned by the request that took them, live `lock_ttl` and are refreshed every `lock_ttl / 3` seconds (#9).
- `wait_timeout` replays as soon as a response is stored and takes over a key released without one (#9).
- Calls to sync backends run in worker threads, at most 40 at a time per event loop (#9).
- Options are validated when the decorator is applied (#9).
- `InMemoryBackend` uses a monotonic clock and sweeps expired entries (#9).
- **Behavior change:** `key_ttl` defaults to 3600 seconds (1 hour) instead of 300 (5 minutes); see
  [Upgrading from 0.2.x](#upgrading-from-02x) (#15).
- Dependencies: Python `>=3.10`, FastAPI `>=0.110.1`, redis-py `>=4.5.5,<9`, `anyio` `>=3.4.0,<5`; `pydantic` is no
  longer a direct dependency (#6, #10).
- Releases are built and published to PyPI by GitHub Actions with Trusted Publishing (#6).

### Fixed

- Installing from the sdist or from git produced `idemptx` version 0.0.0 without any dependencies, because no
  build backend was declared (#6).
- Endpoints that returned anything but a `Response`, such as a dict, failed with a `500` (#7).
- Plain `def` endpoints failed with a `500` (#7).
- A request body that was not UTF-8 raised `UnicodeDecodeError` (#7).
- A replay kept only one of several `Set-Cookie` headers, and could send a wrong `Content-Length` for
  `JSONResponse` subclasses (#7).
- The endpoint could run twice for one key (#9):
  - a request that took the lock just after another one stored its response did not check the cache again;
  - a request whose lock had expired deleted the lock of the request that took the key over, or overwrote its
    response;
  - a cache write that failed, or a request cancelled after the endpoint returned, released the lock, so a retry ran
    the endpoint again (the lock is now held by default, see `on_cache_error`).
- A request whose Redis client retried the lock command after its reply was lost found the lock taken, by itself,
  and raised `RequestInProgressException` (#9).
- Sync backends ran their calls on the event loop, so a slow Redis call stalled every request on that loop (#9).
- `InMemoryBackend` never dropped expired entries, and wall-clock changes moved its TTLs (#9).

### Security

- redis-py versions affected by CVE-2023-28858 and CVE-2023-28859, which could make a request receive another
  request's cached response, are no longer allowed (#10).
- A security policy, [SECURITY.md](https://github.com/pypy-riley/idemptx/blob/main/SECURITY.md): report a
  vulnerability privately, through GitHub's private vulnerability reporting, not in a public issue. Security fixes
  are released for the newest release line only, 0.3.x as of this release. 0.2.x is no longer maintained and gets no
  security fixes: to receive them, upgrade (see [Upgrading from 0.2.x](#upgrading-from-02x)) (#17, #19).

### Known limitations

The lock is a lease with a finite lifetime: it keeps a second request from running the endpoint while it is held,
but it does not make the endpoint's side effects happen exactly once. If the lock is lost while the endpoint runs
(Redis restarts without persistence, fails over or evicts it, is unreachable for longer than the lock has left to
live, or the process stalls longer than it can refresh the lock), a retry runs the endpoint again. Where a side effect
must never happen twice, deduplicate it in the system that stores it as well. When a reply from Redis is lost, the
outcome of a cache write or a release is unknown. See
[Known limitations of the lock](README.md#known-limitations-of-the-lock) in the README for the full list.

### Changes since the release candidates

0.3.0 reads what 0.3.0rc1 and 0.3.0rc2 stored, and instances that run a release candidate can serve the same
requests as instances that run 0.3.0, at the same time: the keys, the cache record and the lock scripts are the same.

#### Since 0.3.0rc2

The package's code is the same as in 0.3.0rc2, apart from its version number; the documentation and the examples
changed:

- README, *Retries and timeouts*: the client example types `RETRY_ON` as `list[type[Exception]]` and uses
  `redis.ConnectionError` and `redis.TimeoutError`, so that mypy and pyright accept it with redis-py 8.2; how long a
  failing command took is corrected for redis-py 8.1 and 8.2, which also send `CLIENT MAINT_NOTIFICATIONS ON` when
  they connect (14 s instead of 11.3 s in that test), with the test's conditions (#19).
- README, *Choosing `key_ttl`*: 4/3 of the body plus up to about 1 KB only holds for bodies of up to 4 KB; larger
  responses take more (#19).
- README: the notes on access tokens and random keys under *Isolation between users*, and on sending the key in the
  Quick Start; the note on installing a release candidate is gone (#19).
- [`examples/payments`](examples/payments), the README's *Status codes* note and [SECURITY.md](SECURITY.md) (#17,
  #18), listed above.
- These notes: the command that finds the public API 100% typed is `pyright --verifytypes idemptx --ignoreexternal`
  (0.3.0rc2's notes left out `--ignoreexternal`; 0.3.0rc1 scored 59.6% with it) (#19).

#### Since 0.3.0rc1

Besides the changes since 0.3.0rc2:

- `key_ttl` defaults to 3600 seconds instead of 300 (#15). Responses that 0.3.0rc1 stored keep their TTL; the
  responses that 0.3.0 stores stay cached 12 times as long, so make sure Redis has room for them, or pass
  `key_ttl=300` to keep the old default.
- More precise type annotations (#14). Nothing changes at runtime, but a type checker may report errors in your code
  that it did not report with 0.3.0rc1:
  - The decorated function is typed as it is at runtime, a coroutine function that returns a `Response` (`Any` with
    `required=False`), instead of keeping the endpoint's type. Code that calls it directly and uses the result as the
    endpoint's return value, or calls a decorated plain `def` endpoint without `await`, now gets an error.
  - The backend interface and the bundled backends take and return the cached record as `dict[str, Any]` instead of
    a bare `dict`.
  - `IdempotencyException.detail` (`str`), `RequestInProgressException.retry_after` (`int`) and the modules'
    `logger` are annotated.
- `idemptx.__version__` (#14).
- README: *Choosing `key_ttl`*, *Memory limit and eviction*, *Logging*, the retry setting for the Redis client, what
  happens with missing Redis permissions, and that a handler for `IdempotencyException` itself must be registered
  after `install_exception_handlers(app)` to take precedence (#15); the translations (#13). The README and the notes
  no longer refer to the backend interface as `src/idemptx/backend/base.py`, a path that only the source tree has
  (#15).
- CI tests Python 3.14 and 3.15 (#12).

[Unreleased]: https://github.com/pypy-riley/idemptx/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/pypy-riley/idemptx/compare/v0.5.3...v0.6.0
[0.5.3]: https://github.com/pypy-riley/idemptx/compare/v0.5.2...v0.5.3
[0.5.2]: https://github.com/pypy-riley/idemptx/compare/v0.5.1...v0.5.2
[0.5.1]: https://github.com/pypy-riley/idemptx/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/pypy-riley/idemptx/compare/v0.4.0...v0.5.0
[0.4.1]: https://github.com/pypy-riley/idemptx/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/pypy-riley/idemptx/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/pypy-riley/idemptx/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/pypy-riley/idemptx/compare/v0.2.2...v0.3.0
