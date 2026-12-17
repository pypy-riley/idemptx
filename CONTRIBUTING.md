# Contributing

Report bugs and propose features with the issue forms (**Issues → New issue**). Don't report a security
vulnerability in a public issue: see [SECURITY.md](SECURITY.md).

## Development

```bash
make install    # poetry install (runtime + dev dependencies)
make test       # pytest
make test-cov   # pytest with a coverage report of missing lines, also written to coverage.xml
make lint       # ruff check
make typecheck  # mypy --strict on the type checking cases in tests/typing and on examples/
make format     # ruff format
make check-translations  # check that every README translation matches README.md (see README translations)
make check-links  # check the links and the anchors of every Markdown file (see Documentation)
make example    # run the payments example in Docker and check its demo (see The payments example)
```

Tests use an in-memory backend and fakeredis. To also run every backend test against a real Redis server, point
`IDEMPTX_TEST_REDIS_URL` at one; each test uses its own key prefix and deletes its keys afterwards:

```bash
IDEMPTX_TEST_REDIS_URL=redis://127.0.0.1:6379/0 make test
```

Use a Redis server meant for testing: besides their own keys, a few tests briefly change state of the whole server
(some run `SCRIPT FLUSH`, others create and then delete ACL users). Without `IDEMPTX_TEST_REDIS_URL`, the lock
tests in `tests/test_locking.py` start a throwaway `redis-server` if one is installed, and skip their real-Redis
cases if not. Set `IDEMPTX_REQUIRE_REAL_REDIS=1` to make the run fail instead, at the start, when
`IDEMPTX_TEST_REDIS_URL` is not set or no Redis server answers there. CI sets it, so that a Redis service that did
not come up cannot let a job pass without testing against Redis.

Give each test run its own Redis server when several run at the same time: the `SCRIPT FLUSH` of one run empties the
script cache that the others use. Connect to it by its numeric address, `127.0.0.1` rather than `localhost`, on a port
outside the range from which the system picks the local ports of outgoing connections. Otherwise a connection may
connect to itself where nothing listens, such as `::1` with a server that only listens on `127.0.0.1`, and a test then
fails without anything being wrong with the code (see *What is at the other end must be Redis* in
[docs/redis-compatibility.md](docs/redis-compatibility.md)). On Docker Desktop for Mac, opening too many new connections
within a short time can make a published port unreachable for a while (`Connection closed by server`): wait a little
before you run the tests again, or use a Redis that is not reached through a forwarded port, such as a `redis-server`
installed on the machine.

`tests/test_redis_replies.py` lists, for each command whose reply the Redis backends read, the values that they accept
from redis-py (what its own response callback makes of Redis's reply, and that reply as it is, of exactly the built-in
type) and others that must raise `redis.InvalidResponse`: a command that a backend starts to use, or a value that it
starts to accept, goes into these tables. Its `EchoServer`, a TCP server on 127.0.0.1 that sends back each byte it
receives, stands for a connection that connected to itself, without depending on which port the system picks.

The `WATCH`/`MULTI` fallback of the lock, which runs on a server without Lua scripting, is tested on fakeredis (which
runs no scripts without `lupa`, and keeps the `WATCH` of each connection as Redis does) and on a real Redis, with the
backend's `_scripting_supported` set to `False`. `drop_connections_during_watch` in `tests/test_locking.py` drops every
connection of the client's pool, those in use included, as an application calling `disconnect()` on the pool does:
right after the first `WATCH`, or right before the first `MULTI` ... `EXEC` is sent. It can also change the lock or the
stored response then, through another connection, as another request would. The events it returns show whether the
operation read and compared again on the new connection. `interfere_with_watch_attempts` does such things at each
attempt of a plan, and can also change a watched key without changing who owns the lock, or lose the reply to a
`MULTI` ... `EXEC` that Redis ran; `InterruptedReply` makes reading the reply to `MULTI` ... `EXEC` fail, or wait until
it is cancelled; and `Borrower` takes the connection the moment it goes back to the pool, as the next user of a pool of
one connection would. `client_retrying` gives the client a retry policy, `set_retry_at_first_read` has the
application set one with `set_retry()` while a transaction runs, and `BoundedBackoff` counts the retries and makes a
retry loop that does not end fail the test instead of hanging it. `tests/test_locking_faults.py` loses the replies of a
transaction, and closes its connection, through the proxy of `tests/redis_fault_proxy.py`, on a real Redis.

`@coalesce` across processes runs Lua scripts only: its tests that reach Redis (`tests/test_coalescing_redis.py`,
`tests/test_coalescing_two_level.py`, `tests/test_coalescing_faults.py`) run on a real server, that of
`IDEMPTX_TEST_REDIS_URL` or one they start, and are skipped, saying why, without either. On fakeredis, which runs no
scripts without `lupa`, they test that each process then coalesces its requests within itself only.

`tests/test_coalescing_faults.py` injects the faults of a network with `tests/redis_fault_proxy.py`, a TCP proxy for
tests only, which listens on 127.0.0.1, on a port of its own, and forwards to that real server. A test points a client
at `proxy.url` and makes the proxy refuse connections, accept them and answer nothing, hold a command on its way to
Redis, or lose or hold a reply, of the next command that matches; `proxy.count(...)` says how many commands of a name
the proxy received. Count what a client sent this way, in other tests as well, not with the server's own counts
(`INFO commandstats`), which have the commands of every client in them, such as the `PING` of a health check. Use the
proxy in tests only, never in front of a Redis that something else uses.

`tests/test_coalescing_processes.py` needs `IDEMPTX_TEST_REDIS_URL`, and is skipped without it: it starts three Python
processes with the `spawn` method, each with a `PYTHONHASHSEED` of its own, so that a route is shown to have the same
identity in each, and has them coalesce requests through that Redis. Each process takes a second or two to start.

`tests/test_coalescing_exit.py` checks that a process with `@coalesce` exits although a request was in progress. The
process exit tests in `tests/test_coalescing_exit.py` each run `tests/coalescing_exit_child.py` in a separate process.
With a sync backend and a non-daemon event loop thread, the parent lets a Redis operation return only after the loop has
closed. With a daemon thread, the process exits while the operation is still blocked. With an async backend, the
operation returns before the loop closes. If a child misses the 30-second deadline, the parent ends it and reports its
thread stacks. A separate test simulates a failure to start the reader thread and checks that cleanup kills the child
and removes its Redis keys. Use it for every change to the threads that `@coalesce` starts, or to what it sends to Redis
in the background.

`tests/test_loop_shutdown.py` checks what a request does with its lock as its event loop shuts down, when `asyncio.run`
cancels every task that is left. With the helpers of `tests/loop_shutdown_helpers.py`, each app runs under a real
`asyncio.run` in a thread of its own, and the test, which runs in no event loop, waits for what happens there and lets
it go on with events. The lease of the lock measures time with a clock that the test moves, so that no test waits for a
lock to expire or for the next refresh. Run cases that could prevent the loop from closing or the process from exiting
in a child process (`tests/loop_shutdown_child.py`) with a deadline enforced by its parent, 30 seconds. Use these for
every change to a task that `@idempotent` makes, or to what a request does once it was cancelled.

Poetry needs filelock, and every filelock release with the fixes for its security advisories needs Python 3.11:
install Poetry with Python 3.11 or later, for instance `pipx install --python python3.11 poetry`. idemptx itself can
still be developed on Python 3.10: to give its environment that Python, run `poetry env use python3.10` before
`make install`.

`.pre-commit-config.yaml` runs Ruff's linter and formatter on the files of each commit, once you turn its hooks on
with `poetry run pre-commit install`. The hooks are optional, and `make install` installs pre-commit, which needs
filelock as well, on Python 3.11 and later only. On Python 3.10, either install pre-commit with Python 3.11 or later,
for instance `pipx install --python python3.11 pre-commit`, then run `pre-commit install`, or do without the hooks and
run `make lint` and `make format` yourself. A Poetry environment set up on Python 3.10 before pre-commit was limited
to Python 3.11 still holds filelock, pre-commit and virtualenv, which `make install` leaves in place: recreate the
environment, or run `poetry lock` and then `poetry sync`, which removes the packages that the lock file does not list.

### Type checking

idemptx ships `py.typed`, so its annotations are part of its public API. The files in `tests/typing/` show what a
user's type checker must make of it: each `assert_type` states a type it must infer, and each
`# type: ignore[<code>]` an error it must report on that line. `make typecheck` checks them with mypy `--strict`
for Python 3.10 (configured under `[tool.mypy]` in `pyproject.toml`), and fails on an ignore that is not needed. They
are imported by the tests as well, so they must also run. When you change a public signature, update them.
`make typecheck` checks the code in `examples/` the same way.

pyright is not part of CI, since it needs Node.js, but the files ask it for the same strict checks. With pyright
installed (for instance `pipx install 'pyright[nodejs]'`), run it in the Poetry environment so that it finds idemptx:

```bash
poetry run pyright tests/typing
poetry run pyright --verifytypes idemptx --ignoreexternal   # completeness of the public API's types: keep it at 100%
```

### Other redis-py and FastAPI versions

`make install` installs the versions Poetry resolves for all of `python = "^3.10"`, i.e. the newest ones that still
support Python 3.10 (redis-py 8.1, for instance). To run the tests with other versions, as the CI jobs do, install
them over those with pip, in the same environment:

```bash
make install
poetry run python -m pip install --upgrade --upgrade-strategy eager 'redis==4.5.5' 'fastapi==0.110.1' 'pydantic>=2,<3'
poetry run python -m pip check
IDEMPTX_TEST_REDIS_URL=redis://127.0.0.1:6379/0 make test
```

- For the newest versions allowed, use `'redis>=4.5.5,<9'` and `'fastapi>=0.110.1'` (on Python 3.11+ they are
  newer than what Poetry installed). `--upgrade-strategy eager` moves their own dependencies (starlette,
  pydantic-core, ...) up as well.
- Don't run `poetry install` or `poetry sync` afterwards: they put Poetry's versions back. `make install` is how you
  return to them.
- For another Redis server version, run it in Docker, e.g. `docker run --rm -p 127.0.0.1:6379:6379 redis:7-alpine`.

The **Test (lowest versions)** job of CI tests one combination of old versions: the lowest redis-py and FastAPI that
idemptx supports, Starlette 0.37.2, the one FastAPI 0.110.1 requires, and anyio 3.7.1, the last anyio 3, as the
baseline tested for anyio 3 (`pyproject.toml` accepts anyio 3.4.0 and later); Pydantic is any 2.x. It installs them
without `--upgrade-strategy eager`, so that the dependencies of FastAPI and redis-py stay at those versions too. To
run it locally, use Python 3.10 and a Redis 7 server:

```bash
make install
poetry run python -m pip install 'redis==4.5.5' 'fastapi==0.110.1' 'starlette==0.37.2' 'anyio==3.7.1' 'pydantic>=2,<3'
poetry run python -m pip check
poetry run python -I -c "import importlib.metadata as md; print([md.version(n) for n in ('redis', 'fastapi', 'starlette', 'anyio')])"
docker run --rm -d --name idemptx-redis7 -p 127.0.0.1:6379:6379 redis:7-alpine
IDEMPTX_TEST_REDIS_URL=redis://127.0.0.1:6379/0 IDEMPTX_REQUIRE_REAL_REDIS=1 make test-cov
docker stop idemptx-redis7
```

The versions printed must be `4.5.5`, `0.110.1`, `0.37.2` and `3.7.1`: the job fails otherwise. anyio 3 and anyio 4
deliver the cancellation of a cancel scope differently (anyio 3 cancels a task whose wait is already over, anyio 4
does not), which is why a cancellation test can pass with one and fail with the other.

### The payments example

`examples/payments/` is a payment API that runs with Redis in Docker Compose, with a demo client, `client.py`, that
needs only Python's standard library. Its README describes every response of the demo, and `client.py --check` checks
the payment status codes, selected headers, replayed bodies and charge counts after the first replay and at the end, and
exits with status 1 when one differs from that. Its image installs idemptx from this checkout (the build context is the
root of the repository; `examples/payments/Dockerfile.dockerignore` keeps the rest of it out), so the example always
runs the idemptx it is next to. Neither the wheel nor the sdist includes `examples/`.

`make example` starts the app with `docker compose up --wait`, runs `client.py --check`, prints the app's logs if
that fails, and removes the containers, network and volumes in any case. It needs Docker with Compose v2 and Python
3.10 or later, but not `make install`. If port 8000 is taken, choose another one: `APP_PORT=8001 make example`. The
Payments example job of CI runs it, for pull requests and before every release as well.

When you change behavior, defaults, response headers or the public API, run `make example`, and update the example,
its README and the expectations in `client.py` if they no longer hold. The example's code is linted, formatted and
type-checked with the rest (`make lint`, `make format`, `make typecheck`).

### CI

`.github/workflows/ci.yml` runs on pushes to `main`, on pull requests and, before publishing, on releases:

- **Lint**: `make lint` and `make typecheck`, then `make check-links` and the tests of its script,
  `tests/test_check_doc_links.py`, with cmarkgfm, which only this job installs (see [Documentation](#documentation)).
- **README translations**: `make check-translations`, on Python 3.10 (see [README translations](#readme-translations)).
- **Payments example**: `make example`, with `client.py` on Python 3.10 (see
  [The payments example](#the-payments-example)).
- **Test**, twelve jobs, named after what they install: a Python version (3.10 to 3.15), a redis-py version (4.5.5,
  the newest 5.x, 6.x or 7.x, or `latest`, the newest release the range in `pyproject.toml` allows on that Python), a
  FastAPI version (0.110.1 or the newest) and a Redis server (7 or 8). Each Python version runs with each FastAPI
  version and with redis-py `latest`, and redis-py 4.5.5 and `latest` each run with each FastAPI version, each Redis
  server and the newest Python. Each job installs its versions as above, runs `pip check`, prints the versions under
  test and runs `make test-cov` against its Redis server, then uploads the coverage to Codecov (see
  [Coverage](#coverage)). It also checks that `lupa` is not installed: without it fakeredis rejects Lua scripts, so the
  fakeredis backends test the `WATCH`/`MULTI` fallback of the lock, and `@coalesce` on a server that runs no scripts,
  while the real Redis runs the scripts. The job with the newest
  Python, redis-py and FastAPI then runs `make typecheck`, and mypy for its own Python version.
- **Test (lowest versions)**: Python 3.10, redis-py 4.5.5, FastAPI 0.110.1, Starlette 0.37.2, anyio 3.7.1 and Redis
  7, pinned with pip and checked before `make test-cov` runs (see
  [Other redis-py and FastAPI versions](#other-redis-py-and-fastapi-versions)). The test jobs move Starlette and anyio
  to their newest versions, so only this job runs anyio 3. Unlike them, it does not upload its coverage to Codecov.
  This job and the twelve test jobs, which take 3 to 9 minutes, are cancelled after 30 (`timeout-minutes`), to limit
  how long one that hangs, such as a run of the tests that never exits, takes up a runner.
- **Build**, on Python 3.10 and 3.15, the oldest and the newest Python tested: the wheel is installed into a clean
  virtualenv and imported, and the redis requirement in its metadata is checked.

The jobs that use Poetry (Lint, the test jobs and the [redis-py canary](#redis-py-canary)) install it with Python
3.12, in a virtualenv of its own, whatever Python they test, and give the project their Python with
`poetry env use`: Poetry needs filelock (see [Development](#development)). In each of them, `scripts/check_filelock.py`
prints the Python and the filelock of both environments, and fails on a filelock older than 4.3.0.

The ruleset that protects `main` (see [Branches, commits and pull requests](#branches-commits-and-pull-requests))
requires these 18 checks, with GitHub Actions as their source, by the names GitHub shows for the jobs: `Lint`,
`README translations`, `Payments example`, `Test (lowest versions)`, `Build and smoke-test wheel (Python 3.10)`,
`Build and smoke-test wheel (Python 3.15)`, and the twelve
`Test (Python <python>, redis-py <redis-py>, FastAPI <fastapi>, Redis <redis-server>)` jobs, one for each entry of
the matrix of the `test` job in `.github/workflows/ci.yml`: their full names come from there. A required check that
no job reports any more keeps every pull request waiting for it, and a new job is not required until it is added to
the ruleset. So a pull request that adds, removes or renames a job, or changes a job's matrix (the test combinations,
the Python versions of the build job), says so in its description, and the ruleset changes with it:

1. Once every job of that pull request has reported success, new ones included, and before it is merged, a
   maintainer opens **Settings → Rules → Rulesets → Protect main**, removes the names that no job reports any more,
   adds the new ones with GitHub Actions as their source, and clicks **Save changes**. If the pull request removes or
   renames a required check, that missing check blocks a normal merge until a maintainer updates the ruleset.
2. Merge that pull request.
3. Other open pull requests do not report the new checks yet. Their authors bring the latest `main` into their
   branch (merge or rebase) and push it, which runs CI again. If the change only removed checks and added no new
   required name, they need not run again.

The Python badge at the top of `README.md` lists the Python versions of the test jobs. It is a static badge: PyPI's
metadata describes the newest stable release, not `main`. When the test jobs' Python versions change, change the
badge in the same pull request, in `README.md` and, unchanged, in every translation (see
[README translations](#readme-translations)).

### Coverage

Once its tests pass, each of the twelve test jobs (the matrix of the `test` job) uploads the `coverage.xml` that
`make test-cov` writes to [Codecov](https://app.codecov.io/gh/pypy-riley/idemptx), with `codecov/codecov-action`;
**Test (lowest versions)** does not. Codecov merges the reports of all the test jobs of a commit into one; each upload
carries the name of its job, which Codecov lists under the commit.
The Coverage badge at the top of `README.md` shows Codecov's coverage of `main` and, unlike the Python badge, needs no
update.

The upload authenticates with a GitHub OIDC token (`use_oidc: true`), not a Codecov upload token: the repository
stores no secret for it. Only the `test` job asks for the `id-token: write` permission this needs. `release.yml`, which
runs `ci.yml` before publishing, grants that permission to it as well, because a called workflow cannot have a
permission its caller does not grant. GitHub gives pull requests from forks no OIDC token: for those, the action
uploads without a token, which Codecov accepts from forks of a public repository.

Coverage only informs, so the upload never fails CI. `fail_ci_if_error: false` keeps a failed upload, or a Codecov
outage, from failing the job, and `continue-on-error: true` on the step does the same for the rest of the action, such
as fetching the OIDC token. `timeout-minutes: 5` on the step stops an upload that hangs, for instance while the action
downloads the Codecov CLI over a connection that stalls: without it, the step would run until the job's own time limit
(see [CI](#ci)) cancelled the whole job, which `continue-on-error` cannot prevent. A step that times out counts as
failed, and `continue-on-error` then lets the job go on. The test jobs, which the ruleset on `main` requires (see
[CI](#ci)) and a release waits for, still run all their existing checks, including the type checks in the
newest-version job; a failed coverage upload does not change their result. The upload is a step of the test jobs, not a
job: it adds no check, and the 18 required checks stay those listed in [CI](#ci).

`codecov.yml`, at the root of the repository, sets what Codecov reports. It posts no comment on pull requests
(`comment: false`), and its two statuses are informational: `codecov/project`, the coverage of the whole project, and
`codecov/patch`, the coverage of the lines a pull request changes, show the coverage and how it changed but never fail.
They come from Codecov, not from GitHub Actions, and are not among the checks the ruleset requires; keep them out of
it, or a pull request whose upload failed would wait for them. Check a change to `codecov.yml` before committing it:

```bash
curl --data-binary @codecov.yml https://codecov.io/validate
```

### redis-py canary

`.github/workflows/redis-canary.yml` runs every Monday, and on demand (**Actions → redis-py canary → Run workflow**).
On Python 3.15, the newest Python that CI tests, and `redis:latest`, it tests the newest FastAPI and the newest
redis-py, pre-releases included, even one that the range in `pyproject.toml` excludes. Its purpose is to keep the
upper bound of the redis dependency from falling behind, as `<6.0` once did: the betas of a new redis-py major show
up here weeks before its release.

- If it fails, find out what the new redis-py changed, and fix idemptx or the tests.
- If its time limit stops it (30 minutes, as for the test jobs of [CI](#ci)), find out why: the new redis-py may make
  the tests hang, but the runner or the network may be the cause as well.
- If it passes with a redis-py the range excludes, the run shows a notice saying so: time to widen the range (see
  below).

GitHub disables the scheduled workflows of a public repository after 60 days without activity in it. If that
happens, enable the workflow again under **Actions → redis-py canary**.

### When a new redis-py major comes out

For redis-py 9, while `pyproject.toml` says `redis = ">=4.5.5,<9"`:

1. The canary tests its betas, then the release. Fix what fails.
2. In a pull request, raise the upper bound in `pyproject.toml` (e.g. `<10`). The `latest` CI jobs then install 9.x
   (on the Python versions it supports). In the same pull request:
   - add a job with `redis-py: '8.*'` to the matrix in `ci.yml`, so 8.x stays tested. Once the new job has reported
     success for the first time, and before the pull request is merged, ask a maintainer to remove the names that no
     job reports any more from **Protect main** and add the new one, with GitHub Actions as its source (see
     [CI](#ci));
   - update the redis requirement that the build job of `ci.yml` expects in the wheel's metadata;
   - update README.md and `docs/redis-compatibility.md`: the range under Installation and Redis Compatibility, and
     the notes there on what changed (defaults for retries, timeouts, connections and protocol).
3. Release it, with the change in `CHANGELOG.md`.

## Documentation

`README.md` is the overview, and what PyPI shows: what idemptx does, how to install it and start, the error responses,
and a section for each topic that links to its page in [`docs/`](docs/README.md). The pages have the details, in
English only: [advanced-usage.md](docs/advanced-usage.md) (every option of `@idempotent`, `key_ttl`, the lock, storage
failures, logging), [key-scope.md](docs/key-scope.md), [coalescing.md](docs/coalescing.md),
[redis-compatibility.md](docs/redis-compatibility.md) and [limitations.md](docs/limitations.md).

- **Where a change goes.** The details of a contract go into its page of `docs/` first. Update `README.md` too
  whenever something it says no longer holds, or when users must be warned of something before they read `docs/`, and
  translate that change (see [README translations](#readme-translations)). Some paragraphs are in `README.md` and in
  a page of `docs/` word for word: change both. A pull request that changes only `docs/` changes neither a translation
  nor its hash.
- **Links.** `README.md` links to a page of `docs/` with
  `https://github.com/pypy-riley/idemptx/blob/main/docs/<page>.md#<anchor>`: a relative link breaks on PyPI. The pages
  of `docs/` link to each other, to `README.md`, to `CHANGELOG.md` and to `src/` with relative links, which also hold
  in the source distribution, which includes them.
- **Names and anchors stay.** Other sites link to the pages of `docs/` and to the sections of the READMEs, so don't
  rename a page or a heading of `docs/`, and don't remove an anchor that a README had. A section that moved to `docs/`
  keeps its anchor in `README.md` and in each translation: its heading stays, with a link to the page under it, or a
  list item takes its place, with the anchor first and then the link to the section in `docs/`:

  ```markdown
  - <a name="with-idempotent"></a>[With `@idempotent`](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#with-idempotent)
  ```

  PyPI removes the `name` of such an `<a name>`, so a link of `README.md` that is only a `#fragment` names a heading.
- **`make check-links`** runs `scripts/check_doc_links.py` on every `*.md` file that git tracks, and the Lint job of
  CI runs it. It renders each file to HTML with [cmarkgfm](https://pypi.org/project/cmarkgfm/), the parser of GitHub
  Flavored Markdown that GitHub is built on and that PyPI renders `README.md` with, and reads the links, the images,
  the headings and the anchors from that HTML. It opens no connection. It takes the few ways to write them that these
  files need. Anything else is an error, also where GitHub would make sense of it, and the message says what to write:

  - Write Markdown. The only raw HTML is `<a name="..."></a>`, with nothing inside, and comments, `<!-- ... -->`, with
    nothing after them on a line that starts with one, and nothing that ends them early for a browser (`<!-->`,
    `--!>`). The name has only letters, numbers (such as `½` too), combining marks, `-` and `_`, and does not start with
    `user-content-`, which GitHub adds itself. It is not in the text of a link.
  - Don't start a file with a line `---`: GitHub takes what follows for YAML, and shows a table.
  - Give every heading text that makes an anchor: an image, punctuation and most emoji make none. The script works out
    anchors with the Unicode data of the Python that runs it, and refuses a heading with a character that it lacks.
  - A link, or an image, is one of these:

    | Address | Names |
    |---|---|
    | `<path>`, with `..` to go up | a file or a directory, from the directory of the file that has the link |
    | `https://github.com/pypy-riley/idemptx` | the `README.md` at the top |
    | `https://github.com/pypy-riley/idemptx/blob/<ref>/<path>` | a file |
    | `https://github.com/pypy-riley/idemptx/tree/<ref>/<path>` | a directory; the top without `/<path>` |
    | `https://raw.githubusercontent.com/pypy-riley/idemptx/<ref>/<path>` | a file; takes no `#<anchor>` |
    | `#<anchor>`, alone or after one of those above | a heading or an `<a name>` |
    | `https://github.com/pypy-riley/idemptx.git` | the repository, to clone it; takes nothing after it |
    | `https://github.com/pypy-riley/idemptx/<kind>`, then `/<path>` and `?<query>` if need be | not looked up |
    | any other `http://`, `https://` or `//` address | not looked up; on GitHub, no `.` or `..` in its path |
    | `mailto:<address>`, without a `/` | not looked up |

    An address is of this repository when its host is `github.com`, `githubusercontent.com` or any host under these two,
    such as `raw.github.com`, and `pypy-riley/idemptx` is in its path, whatever its scheme. It then has one of the forms
    above, letter for letter: `https://github.com/...`, or `https://raw.githubusercontent.com/...` for a raw file.
    `<kind>` is `actions`, `commit`, `compare`, `issues`, `pull`, `pulls`, `releases`, `security` or `tags`; a new one
    is added to the script (`ELSEWHERE`) and here. `<ref>` is `main`, or a tag, a commit or another branch, which is
    not looked up. `HEAD`, `refs`, `blob` and `tree` are none, in uppercase or lowercase, nor is `main` in any but
    lowercase, nor a name with a dot at its start or end, or two in a row. Each name in a `<path>` or a `<ref>` has only
    ASCII letters, digits, `.`, `_` and `-`: no `%`, no `?`, no `./`, and no `/` at the start, at the end or twice. Only
    `<kind>` takes a `?`, with any `<query>` after it.

    The host of an address, of another site too, has only ASCII letters, digits, `.` and `-`: a browser makes
    `github.com` of `%67ithub.com`, or of one with a fullwidth dot. Write an internationalized domain name in its
    punycode form (`xn--...`).
  - What a link names exists. A file exists when git tracks it, upper and lower case the same, and it is in the working
    tree; a directory, when such a file is in it. An anchor is one of the Markdown file that the link names, or of the
    `README.md` of the directory; after any other file, `#L3` or `#L3-L7` names lines that it has.
  - Text outside links and code has no `http://`, `https://`, `ftp://` or `www.` in it, in uppercase or lowercase: that
    is an address that the renderer made no link of, after a `[` that nothing closes for example, and GitHub may. Write
    `[text](https://...)` or `<https://...>`, or put it in backticks.
  - In a file under `.github/`, write whole addresses, no relative link and no `#<anchor>` alone: a template is not
    shown as a page of the repository.
  - In `README.md`, write whole addresses too, as PyPI shows it, or `#<anchor>` alone for one of its own headings. Such
    a link cannot name an `<a name>`, whose `name` PyPI removes; the whole address of `README.md` with the anchor can,
    since it leads to GitHub, also for a reader who follows it from PyPI.
  - Every translation has the whole addresses of `docs/` on `main` that `README.md` has, letter for letter and in the
    same order, a link for a link and an image for an image.
  - No anchor of `scripts/published_anchors.json` is gone. The file lists the anchors that other sites may link to:
    those of `README.md`, of every `README.<language>.md` and of every page of `docs/` but `readme-translations.md`.
    Add the anchor of a heading that you add to one of those files:
    `poetry run python scripts/check_doc_links.py --anchors <file>` prints the anchors of a file as the list has them.
    The list only grows: the script cannot tell that an anchor was taken out of it, so a review looks at that.

  Known limits:

  - It does not look at what GitHub adds to GitHub Flavored Markdown and these files do not use: footnotes, math,
    alerts (`> [!NOTE]`), `:emoji:` names and the like.
  - It does not look at an address of this repository on another site, such as a mirror, a CDN or an online editor.
  - It does not look up what another `<ref>` than `main` has, nor what a `<kind>` has.
  - Text that a mistake kept from being a link, such as a missing bracket or a space before the parenthesis, is text. It
    is noticed only when it leaves an address in the text, or was a published anchor or a link of a translation to
    `docs/`. So look at the rendered file when you change a link.
  - It reads only Markdown files, not comments in the code, YAML or `pyproject.toml`, and not what the text of a link
    says.

  cmarkgfm is in a Poetry dependency group of its own, `doc-links`, which `make install` leaves out: its wheels hold
  compiled code, and it has none yet for the newest Python that CI tests. Install it with
  `poetry install --with doc-links`. Without it, `make check-links` says so, and `make test` skips
  `tests/test_check_doc_links.py`; the Lint job installs it and sets `IDEMPTX_REQUIRE_CMARKGFM=1`, which makes those
  tests fail instead of being skipped. A change to the script comes with tests on small pieces of Markdown, and adds no
  code that reads Markdown or raw HTML: when GitHub and the script disagree on a way to write something, make the
  script refuse it.
- **What tests read.** `tests/test_locking.py` and `tests/test_coalescing_redis.py` read the ACL permissions that
  [docs/redis-compatibility.md](docs/redis-compatibility.md) lists and compare them with the ones they test: change
  the two together.

### Summaries and warnings of the README

`README.md` summarizes each topic in a few sentences, and leaves the conditions to the topic's page of `docs/`:

- It makes no guarantee that holds only under conditions. When the conditions do not fit into the sentence, it says
  what the feature does and what it does not, and links to the page: don't lengthen a summary to fit them in.
- The option table under *Advanced Usage* has each option of `@idempotent` with its default and what it controls, not
  what it guarantees. `tests/test_readme_options.py` compares the names and the defaults, in `README.md` and in each
  translation, with the signature of `idempotent()`: a change to a default changes the tables in the same pull request.
- It keeps the warnings below, each as a short sentence in the section the table names, in `README.md` and in every
  translation: a reader who follows the README without opening `docs/` would otherwise build something unsafe or
  incorrect. There are at most 15: to add one, merge two or drop one. A pull request that changes one of these
  sentences, or the section it is in, reads the table again, and each translation of the sentence.

| #  | Warning | Section of `README.md` |
|----|---------|------------------------|
| 1  | A new, unpredictable `Idempotency-Key` for each operation; the same key with the same request for each retry | Quick Start |
| 2  | A key does not make side effects happen exactly once: the lock is a lease, so what must not happen twice is also enforced in the system that records it | Known limitations of the lock |
| 3  | A `key_ttl` longer than the time within which clients may retry: later, a request with the same key may run the endpoint again | Choosing `key_ttl` |
| 4  | Not every retry gets the first response: 5xx responses are not cached by default, and exceptions, streaming and file responses never are; when no response was cached, be prepared for a retry to repeat the operation and its side effects | Limitations |
| 5  | Without `key_scope`, requests with the same key share one lock and one cached response, whoever sends them: the signature check stays on, with every header that says who is asking or that the response depends on | Limitations |
| 6  | `key_scope` returns an authenticated, stable identity that is never given to someone else, and raises when there is none | Isolating keys per user or tenant (`key_scope`) |
| 7  | Authentication and authorization in a dependency or a middleware: the endpoint does not run for a replayed or a shared response, and a scope does not authorize | Isolating keys per user or tenant (`key_scope`) |
| 8  | 0.2.x never serves the same requests at the same time as a later version; the upgrade notes come first when upgrading from before 0.4.1 with header names that are not all lowercase, and before `key_scope` is set, changed or removed | Limitations |
| 9  | `maxmemory-policy noeviction` on the Redis that idemptx uses, with memory to spare and an alert | Redis Compatibility |
| 10 | In production, the Redis client has a connect timeout, a read timeout and a limit on its retries, chosen so that a failing command ends, with all its retries, well within `lock_ttl / 3`; the clients of the examples have redis-py's defaults | Redis Compatibility, and a sentence each in Quick Start and Async Redis Backend |
| 11 | No Redis Cluster, Redis Sentinel, TLS, hiredis parser or client-side caching; no braces in `prefix` | Redis Compatibility |
| 12 | `InMemoryBackend` is for tests only, never for several processes or production | In-memory Backend (for testing only) |
| 13 | `@coalesce` is neither a cache nor a way to deduplicate writes: it does not keep a write from happening twice, and a read can miss a write that overlaps it, so a request that must read what was just written is not coalesced | Coalescing concurrent requests without an Idempotency-Key |
| 14 | The key of `@coalesce` keeps everything that changes the response: no header or query parameter that responses depend on is left out, an identity that is not in the headers goes in with `key_scope`, and `public=True` is only for responses that are the same for everyone, error responses included | Coalescing concurrent requests without an Idempotency-Key |
| 15 | Across processes, `namespace` tells apart what idemptx cannot see: the application, its data source, the deployment, the version of the response format | Coalescing concurrent requests without an Idempotency-Key |

## README translations

`README.md` is the authoritative README, and the only one PyPI shows. Its translations sit next to it as
`README.<language>.md`, e.g. `README.zh-TW.md`, and the language links at the top of every README list them all.
Where a translation and `README.md` disagree, `README.md` is right, and each translation says so at its top.
[docs/readme-translations.md](docs/readme-translations.md) has the rules for translating it, and the style and
glossary of each language. Only `README.md` is translated: the other pages of `docs/` are in English only, each
translation says so at its top, and marks its links to them as English.

### Keeping translations up to date

The first line of each translation records which `README.md` it was translated from:

```text
<!-- source: README.md sha256:<hash> -->
```

`<hash>` is the SHA-256 of `README.md`, as 64 lowercase hexadecimal digits, computed over the bytes of the whole file
after replacing every CRLF line ending with LF, and nothing else: no other whitespace, Unicode or Markdown
normalization. On a checkout with LF line endings, it is what `sha256sum README.md` (`shasum -a 256 README.md` on
macOS) prints. `make check-translations` runs `scripts/check_readme_translations.py`, which needs only Python's
standard library: it fails if a `README.*.md` does not start with that line, or names another hash than the current
`README.md`'s. The README translations job of CI runs it, and picks up a new `README.<language>.md` without any change
to the workflow.

So a pull request that changes `README.md` also updates every translation, in the same pull request:

1. Change `README.md`.
2. In each `README.<language>.md`, translate what changed, following
   [docs/readme-translations.md](docs/readme-translations.md). To see what changed in `README.md` since a translation
   was last updated:

   ```bash
   git diff "$(git log -1 --format=%H -- README.zh-TW.md)" -- README.md
   ```

3. Then replace the hash in the first line of each translation you updated with the one that
   `python3 scripts/check_readme_translations.py --print-hash` prints.
4. Run `make check-translations`.

The script never changes a file, and has no option to rewrite the hashes: a hash records that the translation covers
that version of `README.md`, so update it only together with the translation. If you cannot write one of the
languages, say so in the pull request: CI fails until every translation is updated.

### Adding a language

1. Name the file `README.<language>.md`, with a [BCP 47](https://www.rfc-editor.org/info/bcp47) language tag such
   as `fr` or `pt-BR`.
2. Add a section for the language to [docs/readme-translations.md](docs/readme-translations.md): its style
   conventions, the note that follows a link to a page of `docs/` to say that the page is in English, and a glossary
   of the terms in the table there, and translate `README.md` following them.
3. Add the language to the language links at the top of `README.md` and of every translation, in the same order
   everywhere. In `README.md`, link to `https://github.com/pypy-riley/idemptx/blob/main/README.<language>.md`: PyPI
   shows `README.md` too, and a relative link breaks there. The translations link to each other with relative
   links.
4. Since `README.md` changed, update the hash in every translation, the new one included, and run
   `make check-translations`.
5. Add the new file to `scripts/published_anchors.json`, with the anchors that
   `poetry run python scripts/check_doc_links.py --anchors README.<language>.md` prints, and run `make check-links`
   (see [Documentation](#documentation)).
6. Add an entry under `## [Unreleased]` in `CHANGELOG.md`.

## Branches, commits and pull requests

Name branches `<type>/<kebab-case-description>`. The type is the
[Conventional Commits](https://www.conventionalcommits.org/) type of the change: `feat`, `fix`, `docs`, `build`, `ci`,
`test`, `refactor` or `chore`, plus `release` for a branch that bumps the version for a release. For example:
`feat/in-memory-backend`, `docs/clarify-response-model-limitation`, `release/0.2.2`.

Write commit messages in English following Conventional Commits, with an optional scope. Mark a breaking change with
`!` after the type or scope:

```text
feat(redis): allow passing redis instance into RedisBackend and AsyncRedisBackend
docs: clarify limitation with response_model in README
build!: fix package metadata, add HTTP error handlers, CI and PyPI release workflow
```

Open pull requests against `main`, with a title in the same Conventional Commits form. Merge them with
**Squash and merge**, and before confirming make sure the squash commit title is the pull request title: for a pull
request with a single commit, GitHub may fill in that commit's title instead. Delete the branch once it is merged.
The checklist in `.github/PULL_REQUEST_TEMPLATE.md`, which GitHub puts in every new pull request, restates these
rules: when you change one of them, change the checklist too.

`main` is protected by a ruleset, **Protect main**: changes reach it only through a pull request, and only once all
18 checks of CI pass (see [CI](#ci)); no approving review is required. Nobody can push to `main` directly, force-push
it or delete it. Repository admins can bypass the ruleset, but only to merge a pull request: they cannot push to
`main` directly either.

A pull request with a user-visible change (behavior, public API, options, dependencies, supported versions) adds an
entry under `## [Unreleased]` in [CHANGELOG.md](CHANGELOG.md), in the same pull request. Use the
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) category that fits (Added, Changed, Deprecated, Removed,
Fixed, Security), and list a breaking change under "Breaking changes" as well, with the steps users must take.
Changes that only concern contributors (CI, tests, these documents) need not have one.

## Releasing

Releases are published by `.github/workflows/release.yml` when a `v*` tag is pushed. It uses
[PyPI Trusted Publishing](https://docs.pypi.org/trusted-publishers/), so no API token or secret is stored anywhere.

### Steps

1. In a pull request, set the new version and turn the changelog's `[Unreleased]` section into the release, then
   merge it to `main`:

   ```bash
   poetry version 0.3.0       # or: poetry version minor / patch / 0.3.0rc1
   ```

   In `CHANGELOG.md`, rename `## [Unreleased]` to `## [0.3.0] - YYYY-MM-DD` (the release date), add a new, empty
   `## [Unreleased]` above it, and update the links at the bottom: `[Unreleased]` compares the new tag with `HEAD`,
   and `[0.3.0]` compares the previous tag with the new one. Update the version in
   `.github/ISSUE_TEMPLATE/bug_report.yml` as well. A release that starts a new release line (0.4.0, or its first
   pre-release) also updates *Supported versions* in [SECURITY.md](SECURITY.md).

2. Tag the merged commit on `main` with `v` followed by exactly the version in `pyproject.toml`, and push the tag.
   Check it before pushing: a pushed `v*` tag cannot be deleted or moved without disabling a ruleset (see below).

   ```bash
   git switch main && git pull
   git tag v0.3.0
   git push origin v0.3.0
   ```

3. The Release workflow then:
   1. runs the full CI pipeline (lint, tests, wheel smoke test);
   2. checks that the tag without its `v` equals the `pyproject.toml` version, and fails otherwise;
   3. builds the sdist and wheel;
   4. waits for approval of the `pypi` environment;
   5. publishes to PyPI;
   6. creates a GitHub Release for the tag with generated notes and the distributions attached. Tags such as
      `v0.3.0a1`, `v0.3.0b1`, `v0.3.0rc1` or `v0.3.0.dev1` are marked as pre-releases.

4. Approve the deployment: open the workflow run under **Actions**, click **Review deployments**, select `pypi`
   and approve.

If the tag does not match the version: after CI passes, a tag mismatch fails the version check before the workflow
builds the release distributions or publishes to PyPI. The tag stays, though: a ruleset, **Protect release tags**,
keeps every `v*` tag from being deleted or moved, by anyone, admins included (pushing a new tag is not affected). To
delete it, ask a maintainer with permission to edit the repository's rulesets to do these steps. While the ruleset is
disabled, it protects no release tags.

1. Under **Settings → Rules → Rulesets**, open **Protect release tags**, set **Enforcement status** to **Disabled**
   and click **Save changes**.
2. Delete the tag on GitHub: `git push origin :refs/tags/v0.3.0`.
3. Right away, set **Enforcement status** back to **Active** and click **Save changes** again.
4. Then delete the local tag: `git tag -d v0.3.0`.
5. Fix the version in a pull request, as in step 1 of [Steps](#steps), and once it is merged, tag again.

PyPI never accepts the same version twice, so a version that was published cannot be re-released: bump it instead.

### Fix releases from a maintenance branch

When a fix must reach the users of a release line without what `main` has gained since that line's last release,
release it from a maintenance branch instead of `main`:

1. Branch `release/X.Y.x` from the newest tag of that line, e.g. `git switch -c release/0.3.x v0.3.1`, and put only
   the fix and the release on it: a commit with the fix, its tests, its documentation and its changelog entry under
   `## [Unreleased]`, then a commit that prepares the release as in step 1 of [Steps](#steps). No pull request runs
   CI on it, so run the checks of that line locally, its CI test matrix included (see
   [Other redis-py and FastAPI versions](#other-redis-py-and-fastapi-versions)).
2. Tag the release commit on that branch and push the tag, checking it first as in step 2 of [Steps](#steps)
   (`git tag v0.3.2`, `git push origin v0.3.2`). `release.yml` runs as for a release from `main`: it runs the CI
   workflow of the tagged commit, then the rest of step 3, and needs the approval of step 4.
3. Then bring the fix to `main` in a pull request: the fix, adapted to `main` where needed, and in `CHANGELOG.md` the
   release's section as it was released, between `## [Unreleased]` and the previous release, with the links at the
   bottom updated (`[Unreleased]` compares the new tag with `HEAD`). Don't list the fix under `[Unreleased]` as well.
   Update the version in `.github/ISSUE_TEMPLATE/bug_report.yml` there: GitHub reads issue forms from `main`.
4. For a vulnerability, follow [SECURITY.md](SECURITY.md#what-to-expect): prepare and test the fix in private, push
   nothing that shows it before the release (a pushed tag publishes its commits, the changelog included), and publish
   the advisory once the fixed version is released.

### One-time setup

**PyPI**: on the `idemptx` project, go to **Manage → Publishing** and add a GitHub Trusted Publisher:

| Field             | Value         |
|-------------------|---------------|
| Owner             | `pypy-riley`  |
| Repository name   | `idemptx`     |
| Workflow name     | `release.yml` |
| Environment name  | `pypi`        |

**GitHub**: in the repository's **Settings → Environments**, create an environment named `pypi` and add the
maintainers who approve releases under **Required reviewers**. Optionally, under **Deployment branches and tags**,
allow only tags matching `v*`.

### Manual fallback

`make publish` still builds and uploads from your machine with `poetry publish`. Use it only if the workflow cannot
run; it needs a PyPI API token configured for Poetry (`poetry config pypi-token.pypi <token>`).
