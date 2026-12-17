# AGENTS.md

Guidance for AI coding agents working in this repository. Human contributors: see [CONTRIBUTING.md](CONTRIBUTING.md).

## Project

idemptx is an idempotency decorator for FastAPI: `@idempotent` runs the handler once per HTTP method, route path and
`Idempotency-Key` (and scope, when its `key_scope` option is set), stores the response in a pluggable storage backend
(Redis or in-memory), and replays it for retries with the same key.

- `src/idemptx/decorator.py`: the `@idempotent` decorator (key scope, key and request signature, lock, cache,
  waiting).
- `src/idemptx/_key_scope_check.py`: the check `@idempotent` runs on `key_scope` when it is applied: a function that
  takes the Request as its only parameter (others only if a partial binds them and leaves one position, for the Request:
  by keyword, or by position those before it and, on Python 3.14 and later, those after a `functools.Placeholder`), with
  no FastAPI marker among the arguments that partials and methods bind. It follows the call, from the actual type of
  each object, to the code that runs: it must end in a Python function, read from its code object, or in an operator
  getter (`attrgetter`, `itemgetter`, `methodcaller`). What it cannot follow is refused with a fixed `TypeError`:
  builtins and other callables written in C, descriptors such as a property, a `__signature__` that can be called (set
  on the object or defined by its class, a method say), cycles, more than 64 steps (the function the call ends in
  included) or 256 bound arguments. The same resolution says whether `key_scope` runs on the event loop, from the code
  flags of the function the call ends in: the decorator must not tell that itself (no `inspect.iscoroutinefunction` or
  unwrapping of partials on `key_scope`). It runs no code of the application: no annotation, property, `__repr__`,
  `__hash__` or `__eq__`.
- `src/idemptx/coalescing.py`: the `@coalesce` decorator, which lets concurrent identical GET and HEAD requests without
  an `Idempotency-Key` share one run of the endpoint within each event loop (the key of a request, the registry of the
  requests that wait for one run, handing the run on, what may be shared), and, with a Redis `storage_backend`, across
  processes: the operations on Redis and their time limits (`_RedisOps`, `_RedisCall`), the circuit breaker
  (`_Breaker`), the heartbeat of a claim, closing a generation in Redis before anybody gets its response and publishing
  its outcome after, and the identity of a route, built from what is known to have one form in every process only
  (`_type_ident`, an allowlist: a class only if its module holds it under its qualified name, checked again at each
  request and before each claim (`_found_by_name`), whether a `class` statement or a factory such as `create_model` made
  it, in a function or not; anything else, such as a class that a `class` statement defines in a function (its qualified
  name holds `<locals>`), a type alias or a serializer in `Annotated`, makes the route coalesce within each event loop
  only, never a repr). It imports the primitives it needs from `decorator.py` rather than having copies of them.
  `@idempotent` checks, when it is applied, how it is stacked with `@coalesce`, from the private attributes each sets on
  its wrapper, read on the function it is applied to and on each function that a `__wrapped__` below it names
  (`_wrapped_chain`); `@coalesce` checks the same way that it is above neither `@idempotent` nor itself. Attributes are
  read from each object's own `__dict__` (`_own_attribute`), never through `getattr`, which a Mock answers for any name;
  a bound method (`types.MethodType`, exactly) holds none itself, so they are read on the function it binds, its
  `__func__`, as Python reads them. `@idempotent` refuses a method bound from `@coalesce`, whose endpoint it would call
  without the object the method is bound to.
- `src/idemptx/backend/_coalescing.py`: the Redis side of `@coalesce`, private: its keys, Lua scripts and payload
  format, and its six operations (claim, refresh, release, finish, publish, poll), each a Lua script, in a sync and an
  async adapter. Keep the two adapters symmetric: a change to one needs the matching change, and test, in the other.
  Coalescing has no `WATCH`/`MULTI` path: an operation sends EVALSHA and, only when Redis answers NOSCRIPT, SCRIPT LOAD
  once and EVALSHA once more, one command for each call of the adapter, which checks the operation's `_OpBudget` before
  it sends it and never goes on to the next on its own: the request starts each of them, once it took a cancellation
  that is pending (`_RedisOps.run`), and the worker thread of a sync adapter never sends two. It never sends a command
  again on its own for a reply that did not come. A server that answers that it does not know EVALSHA or SCRIPT
  (`_NO_SCRIPTING`: an error that starts so, with the name whole, in a pair of quotes, and that of the command just
  sent; nothing looser) turns the adapter's `lua` off, with a warning logged once, and from then on that backend object
  coalesces within each event loop only; any other error, `NOPERM` included, is a failure like any other. The adapters
  neither read nor change the `_scripting_supported` of the backend: the lock's `WATCH`/`MULTI` fallback in
  `backend/redis.py` is its own.
- `src/idemptx/responses.py`: turns the handler's return value into the `Response` FastAPI would send, captures it
  as a versioned cache record and rebuilds it on replay.
- `src/idemptx/backend/`: storage backends, in two parallel families that the decorator both accepts: sync
  (`StorageBackend`, `RedisBackend`, `InMemoryBackend`) and async (`AsyncStorageBackend`, `AsyncRedisBackend`).
  Keep them symmetric: a change to an interface or behavior on one side needs the matching change on the other.
  `src/idemptx/backend/base.py` is the source of truth for the backend interface; read it rather than relying on a
  summary.
- `src/idemptx/exceptions.py`: the exception hierarchy, each with its HTTP status code, and
  `install_exception_handlers`.
- `examples/payments/`: a payment API that runs with Redis in Docker Compose, and a demo client (`client.py`) whose
  `--check` checks the payment status codes, selected headers, replayed bodies and charge counts after the first replay
  and at the end, and fails when one differs from what the example's README describes. Its image installs idemptx from
  the checkout, so `make example`, which CI runs, tests the two together: a change to behavior, defaults, headers or the
  public API may need the example, its README and the expectations in `client.py` updated as well. Neither the wheel nor
  the sdist includes `examples/`.
- `docs/`: the documentation that `README.md` links to, in English only: `advanced-usage.md` (every option of
  `@idempotent`, `key_ttl`, the lock, storage failures, logging), `key-scope.md`, `coalescing.md`,
  `redis-compatibility.md` and `limitations.md`, with `README.md` as their index; see [Documentation](#documentation).
  The sdist includes these six pages, the wheel does not. `docs/readme-translations.md`, for those who translate the
  README, is in neither.
- Public API: the names in `__all__` of `src/idemptx/__init__.py` and `src/idemptx/backend/__init__.py`. The CI wheel
  smoke test imports some of them.
- Supported redis-py versions: the `redis` range in `pyproject.toml` (`>=4.5.5,<9`). Changing it also means
  changing the redis requirement the build job of `.github/workflows/ci.yml` expects in the wheel, the README
  (Installation, Redis Compatibility) and `docs/redis-compatibility.md`; CONTRIBUTING.md lists the steps for a new
  redis-py major.
- The Python badge at the top of `README.md` is static, not read from PyPI: it lists the Python versions the test
  jobs of `ci.yml` run. When those change, change the badge too, as is in every `README.<language>.md` (badges are not
  translated), and update their hashes. The Coverage badge next to the CI badge reads Codecov and needs no update.
- Community files: `SECURITY.md` (supported versions, private vulnerability reporting, scope), the issue forms in
  `.github/ISSUE_TEMPLATE/` and `.github/PULL_REQUEST_TEMPLATE.md`. The pull request checklist restates rules of
  this file and CONTRIBUTING.md: a change to one of those rules updates it too.

## Commands

Requires Poetry. Use the `Makefile` targets; `test`, `test-cov`, `lint`, `typecheck`, `format` and `check-links` stop
with "dev dependencies are not installed" until `make install` has run.

```bash
make install    # poetry install (runtime + dev dependencies)
make test       # pytest tests/
make test-cov   # pytest with a coverage report of missing lines and coverage.xml (what CI runs)
make lint       # ruff check src tests scripts examples
make typecheck  # mypy --strict on the type checking cases in tests/typing and on examples/
make format     # ruff format src tests scripts examples
make check-translations  # every README.<language>.md matches README.md (standard library only, no install needed)
make check-links  # the links and anchors of every tracked *.md (needs cmarkgfm: poetry install --with doc-links)
make example    # run examples/payments in Docker Compose and check its demo (needs Docker, no install needed)
make build      # poetry build
```

Tests use `InMemoryBackend` and fakeredis by default. Set `IDEMPTX_TEST_REDIS_URL` to also run every backend test
against a real Redis server, as CI does (`.github/workflows/ci.yml`); each test uses its own key prefix and deletes
its keys afterwards. Point it only at a Redis meant for testing, never a shared one: some tests change the whole
server (`SCRIPT FLUSH`, temporary ACL users), which no key prefix keeps from other users (see CONTRIBUTING.md).
`IDEMPTX_REQUIRE_REAL_REDIS=1`, which CI also sets, makes the run fail at the start when that server does not
answer, instead of testing less:

```bash
IDEMPTX_TEST_REDIS_URL=redis://127.0.0.1:6379/0 IDEMPTX_REQUIRE_REAL_REDIS=1 make test
```

CI's test jobs each install one combination of Python, redis-py, FastAPI and Redis server over what `make install`
resolved, with pip; a weekly workflow (`.github/workflows/redis-canary.yml`) tests the newest redis-py, pre-releases
included. "Other redis-py and FastAPI versions" in CONTRIBUTING.md shows how to run a combination locally. Each of the
twelve test jobs of the `test` matrix also uploads the `coverage.xml` of `make test-cov` to Codecov, authenticated with
a GitHub OIDC token rather than a stored secret; the `Test (lowest versions)` job, which runs the lowest redis-py and
FastAPI with anyio 3, uploads nothing and has no `id-token: write`. The upload must never fail a job or hold it up: keep
`fail_ci_if_error: false`, `continue-on-error: true` and `timeout-minutes` on that step, so that a failed or hanging
upload leaves the job's result to its other checks; `codecov.yml` keeps Codecov's statuses informational (see "Coverage"
in CONTRIBUTING.md).

Every CI job that uses Poetry installs it with Python 3.12, in a virtualenv of its own, gives the project the job's
Python with `poetry env use`, and runs `scripts/check_filelock.py` in both environments: keep it so in a job you add or
change, since every filelock release with the fixes for its security advisories needs Python 3.11 (see "CI" in
CONTRIBUTING.md).

## Core invariant

The handler must never run twice for the same idempotency key: the same HTTP method, path and `Idempotency-Key`, and,
when `key_scope` is set, the same scope. Any change to the lock, cache reads or writes, the wait-for-result logic,
`key_scope`, or a backend must come with tests that prove it under concurrency:

- Make every race deterministic: order the steps with `asyncio.Event`, injected hooks or a fake clock. Never rely on
  `sleep` timing to make a race happen or not happen.
- Test both sync and async backends. The `backend` fixture in `tests/conftest.py` parametrizes a test over the
  in-memory, fakeredis sync and fakeredis async backends (plus real Redis when `IDEMPTX_TEST_REDIS_URL` is set).
- `test_request_in_progress_returns_409_with_retry_after` in `tests/test_exception_handlers.py` shows how to hold the
  first request inside the handler with `asyncio.Event`.
- Test cancellation in each way a request gets cancelled: by the server's `Task.cancel()`, delivered once; by an anyio
  cancel scope (a timeout middleware, or Starlette's `BaseHTTPMiddleware` giving up on `call_next`), which cancels again
  at every await until the request leaves the scope; and by `asyncio.run`, which, as it ends, cancels every task that is
  left, once, the tasks that idemptx made for the request included, also after one of the other two. `CANCEL_SOURCES` in
  `tests/test_locking.py` provides the first two, `tests/loop_shutdown_helpers.py` the third, with a real `asyncio.run`
  (see "Shutdown of the event loop" below). Code that keeps going after catching a cancellation must wait inside
  `anyio.CancelScope(shield=True)` and re-raise the exception it caught, not a new `CancelledError`, which anyio 4 does
  not let its scope catch. After the shield, it takes the cancellation that an anyio scope has pending
  (`_take_pending_cancellation` in `src/idemptx/decorator.py`): anyio delivers it only at an await that checks for it,
  and the request may never reach one. A wait with a time limit waits for a task of its own with
  `asyncio.wait(..., timeout=...)`, not `asyncio.wait_for`, which waits for the cancelled work to finish:
  `ignoring_cancellation` in `tests/test_locking.py` makes a backend call that does not give in to being cancelled. A
  task that nothing waits for any more stays referenced until it ends (`_keep_until_done`). Call backends through
  `_call_backend`: a sync call keeps its worker thread and its token of the backend limiter until it returns
  (`_run_in_backend_thread`), whereas cancelling a task that waits in `anyio.to_thread.run_sync` gives the token back
  while the thread still runs. The tokens come from `_BackendLimiter`, first come, first served, not from anyio's
  `CapacityLimiter`, which in anyio 3 can lose a token handed to a call cancelled at that moment, or let another call
  take it. A plain-function `key_scope` runs the same way, with a `_BackendLimiter` of its own
  (`_run_key_scope_in_thread`). Run work that makes backend calls and that the request may stop in a `_Detached` task,
  and stop it with `_Detached.stop` (`_abandon` when the request stops waiting for it): `Task.cancel()` alone lets a
  worker thread start a call before the task sees the cancellation.
- Shutdown of the event loop: a task that may be cancelled, which is every task, must not be the only one to know or to
  do something that the lock depends on. The end of the wait for a worker thread is not the end of the endpoint: the
  thread says so itself, through a plain Future (`_ThreadRun.returned`). An exception of the endpoint goes through the
  task that waits for it, as ever, so that a `KeyboardInterrupt` or `SystemExit` ends the event loop; only if that task
  was cancelled itself is it handed over as a value. The heartbeat is replaced from its done callback when somebody else
  cancels it (`_Heartbeat`), and never ignores a cancellation: `asyncio.run` waits for the tasks that it cancelled, so
  that a heartbeat that went on would keep the process from exiting. The one that takes over is not among those tasks:
  only its request waits for it, within the time limit of its lock cleanup. If an async backend does not give in to
  being cancelled by then, the loop may close while that heartbeat is still pending, and it stays in `_abandoned_tasks`.
  This is an accepted limit, since it never runs again: don't add a task that supervises it. What ends it
  (`lease.settled`, `stop`) and what becomes of the lock (`_LockDecision`) is set in the request's own step
  (`_settle_lock`), before a task is made for the rest, which may be cancelled before its first step; that task makes
  the coroutine of the rest itself, so that one that never starts leaves none behind. If shutdown interrupts both the
  request and its lock cleanup while the request is waiting, the request retries cleanup at most once, only if the
  cleanup ended as cancelled and time remains in the original five-second budget (`_run_cleanup`). It does not tell who
  ended the cleanup: a backend that raises `CancelledError` itself is called a second time too, if its request is
  cancelled while it waits, which is accepted, since both attempts use the same token. Don't tell the sources of a
  cancellation apart with a task class of our own: the cleanup is made with `asyncio.create_task`, by the task factory
  of the application. The time limits are those of the request's own waits. Don't document them as limits for the event
  loop or the process: a backend call that does not give in to a cancellation, or a worker thread, goes on for as long
  as it takes. `tests/test_loop_shutdown.py` has the tests, whose clock and steps the test moves itself. Run cases that
  could prevent the loop from closing or the process from exiting in a child process (`tests/loop_shutdown_child.py`)
  with a deadline enforced by its parent.
- pytest-asyncio runs in its default strict mode, so async tests need `@pytest.mark.asyncio`.

Without `key_scope`, the storage key and the Redis key names of a method, path and `Idempotency-Key` value (the value
that `@idempotent` reads from the request) must stay byte-for-byte those of idemptx 0.3.0, so that processes of
different versions share locks and responses and stored responses still replay after an upgrade.
`tests/test_storage_keys.py` pins them: never change its expected values to make a change pass.

`@idempotent` reads the `Idempotency-Key` and the headers of the signature from the request's header lines whatever the
case of their names (`_header_values` in `src/idemptx/decorator.py`), never with `request.headers.get` or `getlist`,
which find lowercase names only: a line that a server or a middleware gives with another case, which ASGI allows for
request headers, must neither leave the request without its key nor leave its credentials out of the signature. The key
is the value of the first line, and the signature has the value of each line, in their order, so that a request whose
header names are all lowercase keeps the storage key and the signature of idemptx 0.4.0. `COMPATIBLE_REQUESTS` in
`tests/test_request_headers.py` pins both: never change its expected values to make a change pass.

The six methods of the Redis backends take a lock as held, extended or released, and a response as stored, only on a
value that redis-py returns when Redis did so, never on one that is merely true: redis-py returns a list, the command
itself, when a TCP connection that connected to itself sends it back. Every value that redis-py returns to them goes
through the helpers of `src/idemptx/backend/redis.py` (`_value` for `GET`, `_ok` for `SET` and `WATCH`, `_flag` for the
replies 1 and 0, `_exec_replies` and `_check_stored` for `EXEC`), which accept what redis-py's own response callback
makes of Redis's reply, and that reply as it is, and raise `redis.InvalidResponse` for anything else. They accept a
built-in type itself only (`_is_exactly`), never a subclass, whose `__eq__` and `__bool__` could turn a 0 of Redis into
a success, and never make a bool of a reply. They cannot see what came over the connection: an invalid reply that
redis-py turned into an accepted value, or the reply to another command that looks right, passes, and the documentation
promises no more. Such an error starts nothing over, never turns scripting off, and never names the reply, a key or a
token. `tests/test_redis_replies.py` has the table of the values of each command: a command that a backend starts to use
needs its check and its entries there. `docs/redis-compatibility.md` lists the accepted values for applications that set
response callbacks: change the two together. `@coalesce` checks the replies to its own scripts, some of them arrays, in
`src/idemptx/backend/_coalescing.py`.

On a server without Lua scripting, the lock's compare-and-set runs as a `WATCH`/`MULTI`/`EXEC` transaction
(`_atomically` in `src/idemptx/backend/redis.py`). Its reads and commands go on the connection the `WATCH` was sent on,
or not at all: a `WATCH` holds on its connection only, and redis-py connects again without raising when that connection
was dropped (the application calling `disconnect()` on the client's pool, a failed health check), so a read or a
transaction sent then would go without the compare. From the reply to the `WATCH` until the pipeline resets,
`_KeepWatchConnection` changes that connection object, and nothing else:

- `connect` and `connect_check_health` raise instead of connecting: every redis-py in the supported range, sync and
  async, connects through one of them before it sends a command, never to read a reply;
- `retry` is a policy that sends nothing again (`_RetryNothing`, `_AsyncRetryNothing`), in place of the client's:
  every redis-py in the range runs each command of a pipeline through the `retry` of its connection, and nothing else
  retries one. The client's policy must take no part: from redis-py 5.0.2 on, one that retries on `WatchError` or on
  any exception sends `MULTI` ... `EXEC` again once `EXEC` found a watched key changed, when redis-py no longer
  watches, so without the `WATCH`, and one that retries without end would loop on the refusal to connect, out of
  `_atomically`'s reach. Connection errors and timeouts still go through redis-py's failure handler, which raises
  `WatchError` while watching, whatever errors the client's policy lists, and the policy tells the guard first
  (`failed`, once per attempt, however many failure handlers the error goes through); any other error, a refusal
  included, goes through it as it is.

A connection problem starts the operation again from the `WATCH`: a refusal, or a connection that failed during the
transaction. They count together, at most `_MAX_CONNECTION_PROBLEMS` restarts in an operation, then it raises
`redis.ConnectionError`. The guard counts them itself (`refused`, `failed`), whatever comes out of the attempt. A retry
policy that the application sets on the client during the transaction (`set_retry()` sets it on the connections in use
too) runs the rest of it: it may turn a refusal into a `WatchError`, and may run into several refusals in one attempt,
each of which counts, but it does not call `failed`, so that a connection that fails in that attempt may not count, and
the operation may then start over more than `_MAX_CONNECTION_PROBLEMS` times: the limit holds only while the client's
settings stay as they are. A `WatchError` with no connection problem (a changed key, one that a response callback of the
application raised) starts over as often as it happens, as it always did. The count is for the whole operation, not for
problems in a row: one that a successful read reset would never end when only the reply to `MULTI` ... `EXEC` is lost,
and one that a changed key reset would never end when the two alternate. The error leaves the outcome unknown, never
"nothing was written": each `MULTI` ... `EXEC` sent before, under its own `WATCH`, may have run and lost its reply,
which redis-py raises `WatchError` for. How an error or a cancellation once `MULTI` ... `EXEC` was sent comes out is
redis-py's; it is never taken for a new connection. The pipeline's `reset`, which it wraps on that pipeline object,
first puts back each attribute that still has the value it set, before the `UNWATCH` and before the connection goes back
to the pool, so that the reset, the next user of the connection, PubSub, the handshake, the connect callbacks and the
client's retry policy are redis-py's own; a value set since (a retry policy of `set_retry()`) stays. Changing the retry
policy during a transaction is not supported (`docs/redis-compatibility.md`): the guard still counts each refusal, may
miss a connection that fails in the attempt in which the policy changed, and keeps the newer value, and a policy that
retries every exception without end may keep the operation in redis-py's retries. Don't build it on redis-py's connect
callbacks: a callback that removes itself as it runs makes redis-py skip the next one. Test a change to the fallback
with the helpers of that section of `tests/test_locking.py` (`drop_connections_during_watch`,
`interfere_with_watch_attempts`, `InterruptedReply`, `Borrower`, `client_retrying`, `set_retry_at_first_read` and
`BoundedBackoff`, which makes a retry loop that does not end fail the test instead of hanging it), and with lost replies
through the proxy of `tests/redis_fault_proxy.py` (`tests/test_locking_faults.py`), on the sync and async backends of
fakeredis and of a real Redis, with and without a change to the lock or the stored response in between, with the
client's default retry policy, with one that retries on `WatchError` or on any exception, and with one set during the
transaction, and run them on the lowest and the highest redis-py of the supported range.

### Coalescing

`@coalesce` must never hand a request a response it should not get. Any change to its key, its registry, handing the
run on, its deadlines, what it shares, its Redis protocol or its Redis adapters must keep these, and come with tests
that prove them under concurrency:

- A response never goes to a request with another key. The credentials (every header but those in `ignore_headers`,
  which can never leave out `Authorization`, `Proxy-Authorization`, `Cookie`, `Host` and `X-API-Key`) and the scope of
  `key_scope` are always in the key, unless `public=True`.
- A response never goes to a request that arrived once another request had received it: a group of requests closes
  when it leaves the registry (`_Registry.seal`, `_retire`), and a request that arrives from then on starts another
  run. Only the request that drives a run closes it, once (`_retire`), and hands its role on (`_pass_drive`).
- An exception is never shared, nor a response with `Set-Cookie`: each request that waited in the event loop runs the
  endpoint itself, and so do those of another process once it polled the mark that says so. Without that mark, they may
  share another run, locally or across processes.
- A request with an `Idempotency-Key` header, even an empty one, never goes through coalescing, whatever the case of
  the header's name: `@coalesce` reads the header lines of the ASGI scope without regard to case (`_header_lines`),
  not `request.headers`, which finds lowercase names only. With `@idempotent` above `@coalesce`, `@idempotent`, which
  finds the key whatever the case of its name too, calls the endpoint itself for a request with a non-empty key
  (`call_raw`), and the tests of `@idempotent` stay as they are.
- A request cancelled before the endpoint starts never starts it, and hands its role on for free. anyio 4 does not
  cancel a task whose wait is already over: it delivers the cancellation of a scope at the next await that checks for
  it, so `_drive` and `direct` take it right before the endpoint starts (`checkpoint_if_cancelled`). Test it by
  cancelling the moment what the request waits for is done, with a done callback (`cancel_once_settled` in
  `tests/test_coalescing.py`), not by holding the request in a wait of its own, which anyio simply interrupts.
- Each request has one deadline (`wait_timeout`), checked again when the response is handed out: a request whose
  deadline passed runs the endpoint itself, and its response goes to no one else.
- With Redis, a response never goes to a request in another namespace, under another `prefix`, on another route identity
  or another Redis. A request joins a group that claims or follows a generation in Redis only if it would claim that
  same digest itself (`_may_join`): one whose route can no longer be coalesced across processes (`_Coalescer._remote`: a
  class of its identity no longer found under its name, or a server found to run no scripts) goes to a group beside it,
  and each claim, that of a next round included, checks it again (`_claim`). A group of requests in several processes
  closes in Redis, atomically, before anybody gets its response (FINISH), and its outcome reaches Redis only once it
  closed, after the response was handed out, over the mark that FINISH left (PUBLISH): if FINISH does not come to a
  known end, nothing is published, and RELEASE gives the generation up. No generation may be joined and have an outcome
  to read at once, whichever command of a script fails (Redis does not roll a script back). A request in another process
  gets the outcome only once a reply sent after it joined confirmed it (a claim that follows, or a poll that says
  'pending'; 'closed' confirms nobody). This rests on Redis never handing out a generation number twice: a Redis whose
  state goes back in time is a documented exception, not a case to guard against.
- A failure of Redis never makes a request fail, nor answers with an error of `@coalesce` (no `503`): every operation
  goes through `_RedisOps.run`, which returns a reply and never raises, within `_REDIS_OP_TIMEOUT` (for the whole
  operation, all of its round trips); what fails is coalesced within the event loop instead. The cancellation rule is
  about what `@coalesce` does, not the endpoint's code. `@coalesce` sees a cancellation, by `Task.cancel()` or by an
  anyio scope, that arrives while `@coalesce` waits itself (a Redis command, the worker thread of a plain-function
  endpoint, closing the flight or handing it on) before the request goes on, even before the cancellation has reached
  the request; a cancellation of an async endpoint goes into the endpoint's code, and `@coalesce` sees it once it comes
  out of the endpoint (until then, the endpoint runs, a clean-up say, and the heartbeat renews the claim). From then on
  the request starts no Redis command of its own but RELEASE: no CLAIM, POLL or FINISH, nor the SCRIPT LOAD and the
  EVALSHA that follow NOSCRIPT. `_RedisOps.run` takes a pending cancellation before each command it starts, and the
  `_OpBudget` of work that a request stops is stopped the moment the cancellation arrives (`_RedisCall.wait`). The
  heartbeat renews the claim in a task of its own, and stops once `@coalesce` sees the cancellation: a driver cancelled
  while a plain-function endpoint runs stops it then (`_Coalescer._cancelled`, through the `on_cancelled` of
  `_call_endpoint_to_completion`) and never sends FINISH, and a driver cancelled while it closes its flight stops it the
  same way (the `on_cancelled` of `_RedisOps.run`, from `_finalize`): a heartbeat goes on only while the drive role can
  still be handed on to another request. When `asyncio.run` cancels every task as the event loop shuts down, it cancels
  the heartbeat too, and nothing replaces it, unlike that of `@idempotent`: unless released or closed sooner, the claim
  expires `_REDIS_LEASE` seconds after the last successful CLAIM or REFRESH, including a REFRESH already in transit that
  succeeds later. Between the moment a cancellation is issued and the moment `@coalesce` sees it (a driver whose wait
  was over already, and which has not resumed yet), the heartbeat may start a REFRESH, or the SCRIPT LOAD of one, which
  can still reach Redis: an accepted boundary, harmless, since the RELEASE, or FINISH and PUBLISH, that follows ends the
  generation as it would have. Don't close it by reading the pending cancellation of another task (`Task.cancelling()`
  or anyio's internals) or by having the driver run the heartbeat; the `..._harmlessly` tests in
  `tests/test_coalescing_faults.py` pin that it stays harmless. The response goes to the requests of its event loop, and
  RELEASE gives the generation up once the flight closed (as when the drive role was handed on too many times). Only a
  FINISH it had sent already is followed by PUBLISH, as usual, if it came to a known end and another process joined. Two
  cases are accepted and documented, not guarded against: an endpoint that cancels its own task and then returns, and
  one that catches the cancellation and raises another exception, which `@coalesce` handles as that exception; don't
  read `Task.cancelling()` or run the endpoint in a task of its own for them. The reply to a command sent already is
  still waited for, and applied; a command already handed to redis-py may still reach Redis late, or be sent again by
  the client's retries, which the scripts allow for. A server that runs no scripts makes coalescing local for its
  backend object, never an error, and only an answer that it does not know the EVALSHA or SCRIPT just sent says so.
- No thread that `@coalesce` starts may need the event loop to tell it to end. Each call of a sync Redis backend runs in
  a new thread that ends with it (`_run_in_own_thread`), with the tokens of a `_BackendLimiter` of its own, never in
  `anyio.to_thread.run_sync`. anyio keeps its worker threads until a callback of the root task stops them, or of the
  current task when it finds no root task, as while `asyncio.run` cancels what is left once its main coroutine has
  ended: that task is then one that `asyncio.run` does not wait for. If it has not ended when the loop closes, the
  callback never runs, the thread waits for its next call for ever, and, unless it is a daemon, the process never exits.
  This can happen to every operation, not only for the RELEASE and PUBLISH sent in the background: a FINISH that its
  request gave up on leaves such a thread too. Don't give the thread a `daemon` value: it takes that of the thread of
  the event loop, as anyio's do. `daemon=True` would cut short the calls of every application as it exits, and
  `daemon=False` would make an application whose loop runs in a daemon thread wait for a Redis that does not answer. The
  thread hands over a result or an exception as a value (`_ThreadOutcome`), never with `Future.set_exception`, which on
  some supported versions of Python, such as 3.10, refuses a StopIteration, and which leaves an exception that nobody
  retrieves once the loop has closed. It runs in a copy of the context without the name of the async library that
  sniffio keeps there (`_thread_context`), as anyio's do. It sends the one command of its step: what follows NOSCRIPT is
  the request's to start, so a claim may outlive a process that exits, and the documentation promises neither that it is
  released nor that the process exits while a call goes on.
- Tests of `@coalesce` live in `tests/test_coalescing.py` and `tests/test_coalescing_stacking.py`, with the helpers of
  `tests/coalescing_helpers.py`; those of Redis in `tests/test_coalescing_redis.py` (the adapters, on a real Redis with
  both protocols and `decode_responses`, and on fakeredis, which runs no scripts), `tests/test_coalescing_two_level.py`
  (two "processes" in one event loop), `tests/test_coalescing_faults.py` (the breaker, time limits, and faults of the
  network through `tests/redis_fault_proxy.py`, a proxy for tests only that listens on 127.0.0.1) and
  `tests/test_coalescing_processes.py` (real processes, with a real Redis only), with the helpers of
  `tests/coalescing_redis_helpers.py`; and that a process exits in `tests/test_coalescing_exit.py`, which runs
  `tests/coalescing_exit_child.py` in a process of its own, with a limit of time: in its process exit tests with a sync
  backend and a loop in a thread that is not a daemon, that process holds one operation until the event loop has closed,
  whereas a separate test of the cleanup kills it on purpose. They order every step with events, gates and the hooks of
  `_Hooks`, never with `sleep`; run each case with an `async def` and a plain `def` endpoint, and with both cancellation
  sources (and `BaseHTTPMiddleware`); with Redis, run each case on the sync and the async adapter of a real Redis (the
  `redis_server_url` fixture of `tests/test_locking.py` skips them, saying why, without one), and what a server without
  scripts does on fakeredis; and use the `coalescing_state` fixture, which checks at the end of each test that no group
  of requests, slot or abandoned task is left over: what a flight sends once it closed runs in the background, so wait
  for it (`wait_for_abandoned_tasks`) before asserting what it did. A test that fails must still end: a fixture that
  processes share a Redis through ends with `stop_requests`, which ends the requests of `named` that the test left,
  waits for what is sent in the background, and fails a test that passed but left a request; and a step that swallows
  cancellations swallows one only, or is let go in a `finally`: the event loop waits for it as it closes. Count the
  commands of a client with the proxy, never from the server's `INFO`, which counts those of every other client too,
  such as a health check's PING.

## Code style

- Put all imports at the top of the file, unless a circular import or another specific, justified reason requires
  otherwise.
- Ruff is configured in `pyproject.toml` under `[tool.ruff]`: line length 120, single quotes, target Python 3.10.
  Run `make format` and `make lint` before committing.
- Code must run on Python 3.10 (CI tests 3.10–3.15): no 3.11+ APIs such as `tomllib`, `asyncio.timeout` or
  `asyncio.TaskGroup` in `src/`, `tests/`, `scripts/` or `examples/`.
- Code and tests must work with every redis-py in the supported range, down to 4.5.5: close Redis clients in tests
  with `close_client` / `aclose_client` from `tests/redis_compat.py` (redis-py 4.5.5 has no `aclose()`), and check
  that a client option exists in the installed redis-py before passing it (e.g. `protocol` needs redis-py 5).
- Don't add `lupa` (or `fakeredis[lua]`) to the dev dependencies: CI checks that it is absent, so that fakeredis
  exercises the `WATCH`/`MULTI` fallback of the lock, and `@coalesce` on a server that runs no scripts.
- The package ships `py.typed`, so annotations of the public API are part of it: annotate every public name fully
  (no bare `dict` or `Callable`). `tests/typing/` states what users' type checkers must infer (`assert_type`) and
  report (`# type: ignore[<code>]`); a change to a public signature updates those cases, and `make typecheck` must
  pass. `@idempotent` has two `@overload`s besides its implementation: keep their parameters in step with it.
- Don't upgrade the ruff or mypy version in `pyproject.toml` or the ruff hook `rev` in `.pre-commit-config.yaml` on
  your own.
- `poetry.lock` is git-ignored; don't commit it.

## Documentation

`README.md` is the overview: what idemptx does, how to install and start, the error responses, and a section for each
topic that links to its page in `docs/`, where the details are. `docs/README.md` lists the pages. "Documentation" in
CONTRIBUTING.md has the rules.

- The details of a contract go into its page of `docs/` first. Update `README.md` too, and with it every translation,
  whenever something it says no longer holds, or when users must be warned of something before they read `docs/`. A
  paragraph that is in `README.md` and in a page of `docs/` word for word changes in both.
- `docs/` is in English only: a change to `docs/` alone changes neither a translation nor its hash.
- `README.md` links to `docs/` with `https://github.com/pypy-riley/idemptx/blob/main/docs/<page>.md#<anchor>`, never
  with a relative link, which breaks on PyPI. The pages of `docs/` link to each other, to `README.md`, to
  `CHANGELOG.md` and to `src/` with relative links, which also hold in the sdist.
- Don't rename a page of `docs/` or a heading in it, and don't remove an anchor that a README had: other sites link
  to them. A section that moved to `docs/` keeps its anchor in each README: its heading stays, with a link to the page
  under it, or a list item `- <a name="<anchor>"></a>[<title>](<link to the section in docs/>)` takes its place. A
  link of `README.md` that is only a `#fragment` names a heading, never such an `<a name>`: PyPI removes the `name`.
- `tests/test_locking.py` and `tests/test_coalescing_redis.py` read the ACL permissions from
  `docs/redis-compatibility.md` and compare them with the ones they test: change the two together.
- `README.md` summarizes: it makes no guarantee that holds only under conditions, and it keeps the warnings that
  "Summaries and warnings of the README" in CONTRIBUTING.md lists, 15 at most, each in the section named there, in
  every translation too. Its option table has the defaults of `idempotent()`'s signature, which
  `tests/test_readme_options.py` compares, in `README.md` and in each translation: a change to a default changes the
  tables in the same pull request.
- `make check-links`, which the Lint job of CI runs, checks every `*.md` file that git tracks
  (`scripts/check_doc_links.py`; "Documentation" in CONTRIBUTING.md has its rules and its known limits). Write Markdown
  only: no raw HTML but `<a name="..."></a>` and comments. Link to this repository with a relative path, or with
  `https://github.com/pypy-riley/idemptx/blob/main/<file>` or `.../tree/main/<directory>`, without a `?` or a `/` at
  the end, and to what exists; in `README.md` and under `.github/`, never with a relative path. Leave no `http://`,
  `https://`, `ftp://` or `www.` in the text outside links and code. A link of `README.md` that is only a `#fragment`
  names a heading (a whole address of `README.md` on GitHub may name an `<a name>`, which GitHub keeps). Every
  translation has the links to `docs/` of `README.md`, in the same order.
- `scripts/published_anchors.json` has the anchors of `README.md`, of every `README.<language>.md` and of every page of
  `docs/` but `readme-translations.md`, and only grows: add the anchor of a heading that you add to one of them
  (`scripts/check_doc_links.py --anchors <file>` prints them), and the anchors of a new file; never remove one, which
  the script cannot notice.
- The script takes a few ways to write a link or an anchor, and refuses anything else, also what GitHub would make sense
  of. When GitHub and the script disagree on a way to write something, make the script refuse it: don't add code that
  imitates GitHub. A form of address that it does not know goes into `ELSEWHERE` and CONTRIBUTING.md. Keep the order of
  `target`: it cuts an address at its first `#` and then its first `?`, recognizes this repository on any host of GitHub
  and whatever the scheme, and only then takes another address; a pattern matches the whole of what is before the `?`.
- The script reads the HTML that cmarkgfm renders each file to, never Markdown, and never HTML that somebody wrote: it
  renders each file with and without its raw HTML, and what differs must be one of the two forms above. Don't add code
  to it that matches Markdown syntax or that reads other raw HTML. Only the anchor that GitHub makes from the text of a
  heading is its own (`slug`), worked out with the Unicode data of the Python that runs it: check a change to it against
  GitHub's rendering. cmarkgfm is in the optional Poetry group `doc-links`, which `make install` leaves out, since it
  has no wheel for the newest Python of the test jobs: don't move it to the dev dependencies. Without it,
  `tests/test_check_doc_links.py` is skipped, unless `IDEMPTX_REQUIRE_CMARKGFM=1`, which the Lint job sets, makes that
  an error: keep the Lint job installing the group and running those tests.

## README translations

`README.md` is the authoritative README (PyPI shows it). Its translations are the `README.<language>.md` files next
to it; "README translations" in CONTRIBUTING.md describes the process and
[docs/readme-translations.md](docs/readme-translations.md) the rules and per-language glossaries. Only `README.md` is
translated: the other pages of `docs/` are in English only, and a translation marks each link to them as English.

- A pull request that changes `README.md` must, in the same pull request, translate the changed parts into every
  `README.<language>.md` and then set the hash in each one's first line
  (`<!-- source: README.md sha256:<hash> -->`) to the one `python3 scripts/check_readme_translations.py --print-hash`
  prints. `make check-translations`, which CI runs, fails until every translation names the current hash.
- Never update a hash without translating the change: the hash records that the translation covers that version of
  `README.md`. Don't add a way to rewrite the hashes automatically.
- Translate each language from `README.md`, not from another translation, and keep code blocks and inline code
  exactly as in `README.md`.

## Branches, commits and pull requests

Details are in [CONTRIBUTING.md](CONTRIBUTING.md#branches-commits-and-pull-requests).

- Branch names: `<type>/<kebab-case-description>`, e.g. `feat/in-memory-backend`.
- Commit messages: English, [Conventional Commits](https://www.conventionalcommits.org/); mark breaking changes with
  `!` (`build!: ...`).
- Pull request titles: Conventional Commits as well. Pull requests are squash-merged; when merging, make sure the
  squash commit title is the pull request title, because for a single-commit pull request GitHub may fill in that
  commit's title instead.
- `main` is protected by a ruleset: it takes changes only through pull requests whose CI checks all pass, never a
  direct push or a force push. `v*` tags cannot be deleted or moved. The ruleset requires the checks by the names of
  the jobs in `.github/workflows/ci.yml`: a pull request that adds, removes or renames a job there, or changes a job's
  matrix, says so in its description, so that a maintainer updates the required checks (see "CI" in CONTRIBUTING.md).
- Changelog: a pull request with a user-visible change (behavior, public API, options, dependencies, supported
  versions) adds an entry under `## [Unreleased]` in `CHANGELOG.md` in the same pull request. A breaking change also
  goes under "Breaking changes", with the steps users must take. Changes that only concern contributors (CI, tests,
  AGENTS.md, CONTRIBUTING.md) need not have an entry.

## Don'ts

- Don't push `v*` tags or publish releases, and don't run `make publish`. Pushing a `v*` tag triggers
  `.github/workflows/release.yml`, which publishes to PyPI; see "Releasing" in CONTRIBUTING.md.
- Don't change the PyPI Trusted Publisher, the GitHub `pypi` environment settings or the repository's rulesets.
- Don't import a new third-party package without declaring it in `pyproject.toml`: packages used in `src/` go in
  `[tool.poetry.dependencies]`, test and tooling packages in `[tool.poetry.group.dev.dependencies]`. One that only a
  check of its own needs and that not every Python of the test jobs can install, as cmarkgfm for `make check-links`,
  goes in an optional group, which the job that runs that check installs.
