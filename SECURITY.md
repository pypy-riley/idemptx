# Security policy

## Supported versions

Security fixes are released as a new version of the newest release line only:

| Version                                        | Gets security fixes                  |
|------------------------------------------------|--------------------------------------|
| 0.5.x                                          | Yes, in a new 0.5.x release          |
| 0.4.x                                          | No: upgrade to the newest 0.5.x      |
| 0.3.x                                          | No: upgrade to the newest 0.5.x      |
| Release candidates of 0.3.0 (`0.3.0rc1`, ...)  | No: upgrade to the newest 0.5.x      |
| 0.2.x and earlier                              | No                                   |

To get a fix, upgrade to the newest release. Moving from 0.4 to 0.5 needs no change to the code or configuration of
most applications: see [Upgrading from 0.4.x](CHANGELOG.md#upgrading-from-04x) in the changelog, which also says what
to read when you upgrade from 0.4.0 or 0.3.x. Some applications have something to check first, listed in
[Upgrading from 0.5.0](CHANGELOG.md#upgrading-from-050), [Upgrading from 0.5.1](CHANGELOG.md#upgrading-from-051) and
[Upgrading from 0.5.2](CHANGELOG.md#upgrading-from-052). 0.2.x is no longer maintained: to move from it, follow
[Upgrading from 0.2.x](CHANGELOG.md#upgrading-from-02x) first.

## Reporting a vulnerability

Please don't report a vulnerability in a public issue, pull request or anywhere else in public. Report it privately
through GitHub's private vulnerability reporting instead:
[Report a vulnerability](https://github.com/pypy-riley/idemptx/security/advisories/new) (**Security → Report a
vulnerability** on the repository). Only you and the maintainers can see the report.

Please include:

- **Versions**: of idemptx, Python, FastAPI and redis-py. This prints them:

  ```bash
  python -c "import sys, importlib.metadata as md; print('Python', sys.version.split()[0]); [print(name, md.version(name)) for name in ('idemptx', 'fastapi', 'redis')]"
  ```

- **Backend**: `RedisBackend`, `AsyncRedisBackend`, `InMemoryBackend`, your own or none (`@coalesce` without
  `storage_backend`), and with Redis, the server version and how it runs (a single server, Sentinel, a managed
  service, ...).
- **Configuration**: the options passed to `@idempotent` and to `@coalesce`, in particular those that say which requests
  are the same: `key_scope`, `signature_headers`, `validate_signature`, `ignore_headers`, `key_func` and `public`.
- **Steps to reproduce**: ideally a minimal application and the requests that show the problem.
- **Impact**: what an attacker or another client can do, and under which conditions.

Leave out real credentials, `Idempotency-Key` values and personal data.

## What to expect

idemptx is maintained on a best-effort basis, so there are no fixed response times. The maintainers will:

- confirm that they received the report, and tell you whether they consider it a vulnerability;
- prepare the fix in a private security advisory, where they may ask you to check it;
- publish the advisory once the fixed version is released, naming that version. GitHub lets the advisory credit you
  as the reporter: say in the report if you would rather not be named.

Please keep the vulnerability private until the advisory is published.

## Scope

A vulnerability is a flaw in idemptx that breaks what its documentation promises, when it is used as documented. For
example:

- **The endpoint runs twice for one key** in a case where the documentation says it does not: outside the cases listed
  in [Known limitations of the lock](docs/limitations.md#known-limitations-of-the-lock).
- **A client gets the cached response of another client's request**, although the credentials it sends are in
  `signature_headers` and `validate_signature` is on (see *Isolation between users* under *Limitations* in the
  documentation), or although `key_scope` returns a different scope for the two requests, whatever `signature_headers`
  and `validate_signature` say (see [Isolating keys per user or tenant
  (`key_scope`)](docs/key-scope.md#isolating-keys-per-user-or-tenant-key_scope)).
- **`@coalesce` hands a response to a request it should not**: to a request whose credentials or scope (`key_scope`)
  differ from those of the request that ran the endpoint, except on a route with `public=True`; or to a request that
  arrived once that response had already been handed out (see [Coalescing concurrent requests without an
  Idempotency-Key](docs/coalescing.md#-coalescing-concurrent-requests-without-an-idempotency-key)). Or `@coalesce`
  shares an exception, or a response with `Set-Cookie`, between requests.
- **`@coalesce` with Redis hands a response across what keeps requests apart**: to a request in another namespace, under
  another `prefix` of the backend, on another route (path as declared, endpoint, response model and settings), or on
  another Redis; or it uses the Redis state, or the circuit breaker, of one backend for another with a different client
  or `prefix`. Different backend objects are no boundary in themselves: processes always have different objects, and are
  meant to share responses when all of the above are the same. Or, unless the data of Redis goes back in time, it hands
  a response to a request that arrived once another request had received it, even while Redis fails, refuses a command,
  runs no Lua scripts, or a script that ends a run stops partway (see [Freshness and
  scope](docs/coalescing.md#freshness-and-scope)). Or it accepts a response that another process published in Redis
  against the policy of the process that reads it (`share_status_codes`, `max_response_bytes`, `public=True`,
  `Set-Cookie`, `Vary`).
- **Secrets leak**: the raw `Idempotency-Key`, the scope that `key_scope` returns, or the value of a header in
  `signature_headers` such as `Authorization` or `Cookie`, appears in idemptx's log messages or in the names of the
  Redis keys it writes, where idemptx only puts hashes of them; or the message or the traceback of an exception that
  `key_scope` raised, or the request's path or a part of it (such as what the path of an `app.mount()` matched), appears
  in the error idemptx logs when `key_scope` fails.
- **A dependency range allows a vulnerable version**: the requirements of idemptx allow a version of a dependency with
  a known vulnerability that affects idemptx, as redis-py's CVE-2023-28858 and CVE-2023-28859 did in 0.2.x.

Not vulnerabilities, so please open a normal issue if you think something should change:

- **Documented limitations**: those in [Known limitations of the
  lock](docs/limitations.md#known-limitations-of-the-lock), such as a retry running the endpoint again after the lock
  was lost, or side effects that the lock does not make happen exactly once, and those under *Limitations* in the
  documentation, such as no isolation between users when `validate_signature=False` or `signature_headers` leaves out
  the header that carries their credentials, and `key_scope` is not set.
- **A `key_scope` that does not return what the documentation asks for**: idemptx keeps requests with different scopes
  apart, but which requests get the same scope is up to the application. A scope taken from a header or a parameter that
  the client chooses without the application verifying it, the same scope for different users (e.g. a fallback such as
  `'anonymous'`), a scope that changes between the attempts of an operation, a change of `key_scope` while requests are
  in progress, authorization checks in the endpoint's body, which a replay does not run, or the raw `Idempotency-Key`
  passed on to a service that several scopes share, are not vulnerabilities in idemptx: the documentation warns against
  each of them.
- **`@coalesce(public=True)` on a route whose responses depend on who asks**: `public=True` declares that they do
  not, and leaves the credentials out of the key. Which routes are public is up to the application.
- **Identity that `@coalesce` cannot see**: requests are kept apart by their headers, query, body and scope. An
  identity that is in none of them, such as a client certificate (mTLS) or the client's address, or one in a header
  left out with `ignore_headers` or in a query parameter that `key_func` drops, must be in the scope that `key_scope`
  returns, as the documentation says.
- **A `namespace` that does not tell apart what should be**: requests coalesced across processes are kept apart by
  Redis, `prefix`, `namespace` and route only. Two deployments, apps or data sources that share them share responses;
  what goes into `namespace` is up to the application, as the documentation says (see
  [Across workers and pods](docs/coalescing.md#across-workers-and-pods)).
- **`@coalesce` while Redis fails, runs no scripts or goes back in time**: when Redis fails, or does not run the Lua
  scripts that coalescing across processes needs, which is a failure of Redis like any other (a warning is logged each
  time the circuit breaker opens), requests are coalesced within each worker, which still share responses there, as
  intended. When the state of Redis goes back in
  time (its clock set back while it lost a counter, a restore from an older snapshot, a failover that lost acknowledged
  writes), a request may get a response that was handed out before it arrived: the documentation lists this as an
  exception, as it lists for `@idempotent` that Redis must keep its data. A Redis that evicts a key of coalescing makes
  requests wait longer or run the endpoint once more, and never hands out an older response.
- **Unsupported setups**: those listed as not tested and not supported under
  [Redis Compatibility](docs/redis-compatibility.md#-redis-compatibility) (Redis Cluster, Redis Sentinel, TLS, ...), and
  `InMemoryBackend` anywhere but in tests and local use.
- **What Redis holds**: to replay responses, idemptx stores them in Redis unencrypted, the body and the headers
  (`Set-Cookie`, and the `Idempotency-Key` header it adds, included). `@coalesce` with Redis stores the responses it
  shares there too, unencrypted, for 2 seconds, for the processes whose requests joined the run before it closed. Anyone
  who can read those keys can read them, and replicas, backups and AOF or RDB files keep them as long as the deployment
  keeps those: restrict access to Redis (see *ACL permissions* under
  [Redis Compatibility](docs/redis-compatibility.md#-redis-compatibility)).
- **Memory use**: every request with a new key stores its response for `key_ttl`. Limiting how many requests a client
  sends is up to the application; [Choosing `key_ttl`](docs/advanced-usage.md#choosing-key_ttl) shows how much memory
  responses take.
- **Vulnerabilities in FastAPI, Starlette, redis-py or Redis themselves**: report them to those projects.

If you are not sure whether something is a vulnerability, report it privately anyway.
