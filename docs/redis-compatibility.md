[← Documentation](README.md) · [idemptx README](../README.md)

# 🧩 Redis Compatibility

| Supported             | Tested in CI                                                                |
|-----------------------|-----------------------------------------------------------------------------|
| redis-py `>=4.5.5,<9` | 4.5.5, the newest 5.x, 6.x and 7.x, and the newest release the range allows |
| Redis server 7.x, 8.x | `redis:7-alpine` and `redis:8-alpine`, standalone                           |
| Backends              | `RedisBackend` (sync) and `AsyncRedisBackend` (`redis.asyncio`)             |
| Client settings       | RESP2 and RESP3 (`protocol=2` / `3`), `decode_responses` on or off          |

idemptx uses the client you pass in as it is: it never changes the settings of the client or of its pool. Only on a
server that cannot run Lua scripts does it change a connection, the one that a transaction of the lock is using: until
the transaction is over, that connection refuses to connect again, and its `retry` is replaced, so that the client's
retry policy takes no part (see *Lua scripting* below). What follows is what the client's settings mean for idemptx.

- **Why 4.5.5**: idemptx cancels Redis commands in flight in normal operation, e.g. a lock refresh still waiting for
  its reply when the request ends. In earlier redis-py versions, cancelling an async command can let a later command
  on the same connection read its reply, so that a request gets another request's cached response (4.2.0 to 4.4.3
  and 4.5.0 to 4.5.3, [CVE-2023-28858](https://github.com/advisories/GHSA-24wv-mv5m-xv4h) and
  [CVE-2023-28859](https://github.com/advisories/GHSA-8fww-64cx-x8p5)), or leave the connection unusable (4.4.4 and
  4.5.4, on the `WATCH`/`MULTI` fallback of the lock described below).
- **Lua scripting**: lock operations run as Lua scripts (`EVALSHA`, and `SCRIPT LOAD` when the server
  answers `NOSCRIPT`, e.g. after `SCRIPT FLUSH` or a restart). A server that answers one of these with an error that has
  `unknown command` in it, whichever command that names, is taken not to know them and gets the fallback, for the lock
  only: a warning is logged once and equivalent `WATCH`/`MULTI`/`EXEC` transactions run instead. An ACL that denies them
  (`NOPERM`) is not worked around: the operation raises. *ACL permissions* below lists what a Redis user needs.
  `@coalesce` has no fallback: see its item below.

  The fallback sends the reads and commands of each transaction on the connection that its `WATCH` was sent on, or not
  at all. When that connection has to connect again in between (the application called `disconnect()` on the client's
  connection pool, say), idemptx refuses, so that nothing it refused is sent on a new connection, and starts the
  operation over from the `WATCH`. It starts it over as well when the connection fails during the transaction (a
  connection error or a timeout, which redis-py raises `WatchError` for while watching). These connection problems count
  together, three restarts at most: the fourth makes the operation raise `redis.ConnectionError`, a storage failure (see
  [*Storage failures*](advanced-usage.md#storage-failures)). A watched key that changed, or a `WatchError` that a response callback of the application raised,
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
  cannot be set, the operation raises `TypeError` right after its `WATCH`, before it reads or writes anything; a request
  may hold its lock by then (taken with `SET NX`, which needs no transaction) and fail when it confirms or releases it,
  and the lock then stays until its `lock_ttl` ends, as for any storage failure.

  Changing the client's retry policy during a transaction is not supported: call `set_retry()` on the client when no
  lock operation is in progress. `set_retry()` sets the policy on the connections in use too, so that one called during
  a transaction applies to the rest of it, and stays once it is over. Each refusal still counts, even when the new
  policy turns it into a `WatchError`, and a watched key that changed may then count as well: the new policy may run
  into several refusals before it gives control back, each of which counts, so that the operation may give up sooner. A
  connection that fails (a connection error or a timeout) during the transaction in which the policy changed may not
  count, though, so that the operation may start over more than three times: the limit of three restarts holds only
  while the client's settings stay as they are. A new policy that retries every exception without end may keep the
  operation in the client's own retries, out of idemptx's reach, as that setting does for any command.
- **Cancelled requests without Lua scripting**: with `AsyncRedisBackend`, redis-py 8.0.0 or earlier and a server without
  Lua scripting, a request that is cancelled while it waits for Redis in one of the transactions above may never give
  its connection back to the client's pool. A middleware that gives up on a request after a time limit can cancel it
  there; in a test with Uvicorn, a client that only closed its connection did not. Each connection lost this way still
  counts towards `max_connections`. Once they use up the limit, a `ConnectionPool` refuses every request that needs a
  connection, and a `BlockingConnectionPool` lets it wait until its `timeout` has passed, or for ever with
  `timeout=None`. To recover, restart the process or replace the pool. Calling `disconnect()` alone does not free the
  lost slots. By default, a `ConnectionPool` allows 100 connections in redis-py 8.0.0 and 2,147,483,648 in earlier
  versions, where it only keeps growing, and a `BlockingConnectionPool` allows 50. To avoid this, use redis-py 8.0.1 or
  later (for a server that does not support `HELLO` either, see below).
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
- **What is at the other end must be Redis**: a lock counts as taken, extended or released, and a response as stored,
  only on a value that redis-py returns when Redis did so (*Response callbacks* below lists these values). When redis-py
  returns any other value to `RedisBackend` or `AsyncRedisBackend`, the operation raises `redis.InvalidResponse`, a
  storage failure whose outcome is unknown (see [*Storage failures*](advanced-usage.md#storage-failures)).

  The backends check what redis-py returns to them, not what came over the connection. They cannot tell when redis-py
  has already turned an invalid reply into one of these values (its default callback for `PEXPIRE`, for example, makes a
  bool of any value that it receives), when the reply to another command happens to have the type and the value that
  they expect, or when the server is the wrong Redis. redis-py can also raise an error of its own first, e.g. when it
  connects (`HELLO`), when `EXEC` returns another number of replies than there were commands, or when it loads a script
  (`SCRIPT LOAD`): that is a storage failure as well.

  idemptx does not send the command again after such an error, and does not remove the connection from the client's
  pool. If what is wrong with the connection persists, an operation that gets the same connection again may fail again.

  This was found with a TCP connection that had connected to itself: it reads back each command it sends, so that
  redis-py takes the command, an array, for the reply. It can happen to a client that connects to an address of its own
  machine (a Redis or a proxy on the same host, a sidecar, a published container port, a tunnel or a port forward), on a
  port in the range from which the system picks the local ports of outgoing connections (by default 32768 to 60999 on
  Linux, 49152 to 65535 on macOS), while nothing listens on that address and port. `localhost`, for example, usually
  stands for `::1` as well as `127.0.0.1`: if Redis listens on `127.0.0.1` only, the attempt to connect to `::1` is
  normally refused, but the system may pick the very port it connects to as its local port, and the connection then
  succeeds. redis-py does not always notice, and the connection can then be in its pool next to those to Redis. A Redis
  on another host, or on port 6379 with the default ranges, is not affected. To avoid it:

  - Connect to the numeric address on which Redis, or the tunnel, listens, such as `127.0.0.1` instead of `localhost`,
    and where you can choose the port, take one outside that range (`sysctl net.ipv4.ip_local_port_range` on Linux,
    `sysctl net.inet.ip.portrange.first net.inet.ip.portrange.last` on macOS). On Linux, the address alone does not help
    while nothing listens on it, as when Redis restarts; the port does.
  - Set `health_check_interval` on the client, e.g. to 15 seconds. When a check of a connection is due, redis-py sends
    `PING` on it before a command that allows the check, and can close the connection if the answer is not the one it
    expects; whether the command then succeeds on a new connection depends on the client's retry settings. This does not
    make up for the wrong address: it does not check every new connection, each reply that the connection reads puts its
    next check off, and nothing goes through the pool to check the connections in it.
  - Once you have corrected the address, restart the processes, or create the connection pool again, to replace the
    connections that it holds. A new client that uses the old pool (`connection_pool=...`) is not enough.

- **Response callbacks**: a response callback that your application sets on the client (`set_response_callback()`)
  changes what redis-py returns to idemptx. For the commands below, it must return what redis-py's own callback returns,
  or the reply as Redis sent it. Any other value is a storage failure, as above, and so is a value of a subclass of
  `int`, `str` or `bytes`: only these types themselves are accepted, since a subclass can define what its values are
  equal to and whether they are true. So leave the callbacks of these commands as they are on the client that you give
  to idemptx, or give it a client of its own.

  The table has what the methods `get`, `set`, `acquire_lock`, `release_lock`, `refresh_lock` and `commit_result` of
  `RedisBackend` and `AsyncRedisBackend` accept. It is not about `@coalesce`, which runs `EVALSHA` on the same client
  and gets arrays from some of its scripts: a callback must not make a `1` or a `0` of every reply to `EVALSHA`. With
  Lua scripting, these methods run `GET`, `SET` and `EVALSHA`; without it, the other commands take the place of
  `EVALSHA`.

  | Command         | Used for                                             | Accepted values                                 |
  |-----------------|------------------------------------------------------|-------------------------------------------------|
  | `GET`           | reading a stored response, or who holds the lock     | `None`, or any `bytes` or `str`                 |
  | `SET`           | storing a response                                   | `True`, `b'OK'` or `'OK'`                       |
  | `SET` with `NX` | taking the lock                                      | the same, or `None` when the lock is taken      |
  | `EVALSHA`       | releasing or refreshing the lock, storing a response | the integers `1` and `0`                        |
  | `WATCH`         | the same                                             | `True`, `b'OK'` or `'OK'`                       |
  | `EXISTS`        | storing a response when nobody holds the lock        | the integers `1` and `0`                        |
  | `PEXPIRE`       | refreshing the lock                                  | `True` and `False`, or the integers `1` and `0` |
  | `DEL`           | releasing the lock                                   | the integers `1` and `0`                        |
  | `DEL`           | storing a response while the request holds the lock  | the integer `1` only                            |

  Without Lua scripting, `PEXPIRE`, `DEL` and the `SET` that stores the response of a request run in a `MULTI` ...
  `EXEC`, for which the client's pipeline must return a built-in `list` itself, not a subclass, with one of these values
  for each command: `[DEL]` when it releases the lock, `[PEXPIRE]` when it refreshes it, and, when it stores a response,
  `[SET, DEL]` if the request holds the lock and `[SET]` if nobody does.

- **Connection limit of redis-py 8**: a redis-py 8 client opens at most 100 connections by default (`max_connections`;
  2,147,483,648 in earlier versions), and a command that needs one more fails at once with `MaxConnectionsError`, a
  storage failure for idemptx (see [*Storage failures*](advanced-usage.md#storage-failures)). `AsyncRedisBackend` does not limit how many requests use the client
  at the same time (`RedisBackend` runs its calls in at most 40 worker threads per event loop). If more than 100
  commands can be in flight on one client, your application's own included, raise `max_connections`, or use a
  `BlockingConnectionPool` so that extra commands wait for a connection, with a `timeout` so they do not wait
  forever:

  ```python
  pool = aioredis.BlockingConnectionPool.from_url('redis://localhost:6379/0', max_connections=100, timeout=2)
  async_client = aioredis.Redis(connection_pool=pool)
  ```

  With redis-py 8.0.0, cancelled requests can use up this limit for good: see *Cancelled requests without Lua scripting*
  above.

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
  failure (see [*Storage failures*](advanced-usage.md#storage-failures)): with `@idempotent`, a request gets a `500` on
  a cache read, lock acquisition or confirmation failure, so every process may answer a few requests with `500` until
  its connections are replaced. One whose endpoint is already running may fail to store its response, and a retry may
  then run the endpoint again. In a test, the `500`s happened with the async client of redis-py 4.5.5, 4.6 and 5.3 (5.3
  only when created with `Redis(...)`) and with `redis.asyncio.Redis.from_url(...)` of redis-py 8.1; the sync client
  reconnected by itself. Retrying on `ConnectionError` and `TimeoutError` avoided them with every redis-py version
  tested, e.g. twice, 20 to 100 ms apart:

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
    fails. That is a storage failure (see [*Storage failures*](advanced-usage.md#storage-failures)): the client still gets the response, the error is
    logged (`Could not confirm storing the response ...`) and `on_cache_error` applies, so a retry that comes once the
    lock has expired and Redis has room again runs the endpoint again.

  So use `maxmemory-policy noeviction` on the Redis that idemptx uses, ideally a Redis of its own: the policy applies
  to the whole server, so it cannot be shared with a cache that relies on eviction. Set `maxmemory` with room to spare
  above the estimate in [Choosing `key_ttl`](advanced-usage.md#choosing-key_ttl), and alert well before `used_memory` (in
  `INFO memory`) reaches it; `evicted_keys` (in `INFO stats`) must stay at 0. Redis defaults to `noeviction`, but a
  server set up as a cache may not, and the default parameter group of Amazon ElastiCache uses `volatile-lru`
  ([Engine specific parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html)):
  check `CONFIG GET maxmemory-policy`, or your service's settings.
- **`@coalesce` with a Redis `storage_backend`** runs Lua scripts as well, and nothing else: no transaction, and no
  fallback on a server without Lua scripting, where it coalesces within each worker only (a warning is logged once; see
  [*Across workers and pods*](coalescing.md#across-workers-and-pods)). It uses only keys under the backend's `prefix`, and runs `EVALSHA`, `SCRIPT LOAD`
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
