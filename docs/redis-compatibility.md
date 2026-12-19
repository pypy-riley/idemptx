[← Documentation](README.md) · [idemptx README](../README.md)

# 🧩 Redis Compatibility

| Supported                                   | Tested in CI                                                                |
|---------------------------------------------|-----------------------------------------------------------------------------|
| redis-py `>=4.5.5,<9`                       | 4.5.5, the newest 5.x, 6.x and 7.x, and the newest release the range allows |
| Redis server 7.x, 8.x that runs Lua scripts | `redis:7-alpine` and `redis:8-alpine`, standalone                           |
| Backends                                    | `RedisBackend` (sync) and `AsyncRedisBackend` (`redis.asyncio`)             |
| Client settings                             | RESP2 and RESP3 (`protocol=2` / `3`), `decode_responses` on or off          |

idemptx uses the client you pass in as it is: it never changes the settings of the client, of its pool or of its
connections. What follows is what the client's settings mean for idemptx.

- **Why 4.5.5**: idemptx cancels Redis commands in flight in normal operation, e.g. a lock refresh still waiting for
  its reply when the request ends. In earlier redis-py versions, cancelling an async command can let a later command
  on the same connection read its reply, so that a request gets another request's cached response (4.2.0 to 4.4.3
  and 4.5.0 to 4.5.3, [CVE-2023-28858](https://github.com/advisories/GHSA-24wv-mv5m-xv4h) and
  [CVE-2023-28859](https://github.com/advisories/GHSA-8fww-64cx-x8p5)), or leave the connection unusable (4.4.4 and
  4.5.4).
- **Lua scripting**: each operation on the lock, taking it included, is one Lua script, which idemptx runs with
  `EVALSHA`, and loads with `SCRIPT LOAD` first when the server answers `NOSCRIPT`, e.g. after a restart or a
  `SCRIPT FLUSH`. So the server must run Lua scripts. On one that does not know these commands (they are renamed or
  disabled, say), a request that needs the lock fails before it takes it, and its endpoint does not run: the operation
  raises a `redis.ResponseError` that says what idemptx needs, a storage failure (see
  [*Storage failures*](advanced-usage.md#storage-failures)). fakeredis does not know them either unless its Lua support
  is installed: in the tests of your application, use `fakeredis[lua]`. If the ACL refuses `EVALSHA` or `SCRIPT LOAD`
  itself, redis-py's `NoPermissionError` comes out instead: *ACL permissions* below lists what a Redis user needs.

  Without a check of your own, idemptx finds this out only when the first request that needs the lock fails. To find it
  out as your application starts, run a script as idemptx does, with the client that you give it, in your FastAPI
  lifespan, say:

  ```python
  from contextlib import asynccontextmanager

  import redis.asyncio as aioredis
  from fastapi import FastAPI
  from idemptx.backend import AsyncRedisBackend

  async_client = aioredis.Redis(host='localhost', port=6379, db=0)
  backend = AsyncRedisBackend(async_client)


  @asynccontextmanager
  async def lifespan(app: FastAPI):
      # EVALSHA, then SCRIPT LOAD and EVALSHA again if Redis answers NOSCRIPT, as idemptx runs its scripts.
      if await async_client.register_script('return 1')() != 1:
          raise RuntimeError('Redis did not run a Lua script')
      yield


  app = FastAPI(lifespan=lifespan)
  ```

  With a sync client, omit `await`. If Redis does not recognize `EVALSHA`, the call raises `redis.ResponseError`. If the
  probe script is missing, redis-py also tries `SCRIPT LOAD`, which can fail with an unknown-command error for `SCRIPT`.
  An ACL denial of either command raises `NoPermissionError` when that command is sent.

  A cached probe does not test `SCRIPT LOAD`. Each idemptx script has its own SHA, so the first operation that needs an
  uncached script can fail immediately even if this check passed. To test loading explicitly, call
  `await async_client.script_load('return 1')` before the check (or `client.script_load('return 1')` with a sync
  client). This probe does not check permissions for commands inside idemptx scripts.
- **ACL permissions**: idemptx only uses keys that start with its `prefix` (`idempotency:` by default). It runs
  `GET`, `SET`, `DEL`, `PEXPIRE` and `EXISTS`, some of them inside its Lua scripts (Redis checks the commands a script
  runs against the user's permissions too), and `EVALSHA` and `SCRIPT LOAD` to run the scripts. A Redis user for
  idemptx needs these permissions and no others (with your own password, and your `prefix` in the key pattern):

  ```text
  ACL SETUSER idemptx on >password ~idempotency:* +get +set +del +pexpire +exists +evalsha +script|load
  ```

  These are the commands of idemptx itself. To connect, redis-py needs no further permission (`AUTH` and `HELLO` need
  none). redis-py 5 and later also send `CLIENT SETINFO`, and ignore it if it is refused; Redis then records the refusal
  in `ACL LOG`, which `+client|setinfo` avoids. A client created with a database other than 0, a `client_name` or a
  `health_check_interval` needs `+select`, `+client|setname` or `+ping` as well. Anything else your application does
  with the same client needs its own permissions.

  Without `EVALSHA`, or without `SCRIPT LOAD` while the server does not hold the script that takes the lock (after a
  restart, say), each request that needs the lock fails with a `500` and takes no lock. If the server holds only that
  script and the user cannot load the others, the request takes the lock and then fails with a `500` before the endpoint
  runs, and retries with the same key get `409` until `lock_ttl` expires. A missing permission does not always show as
  an error response: without `DEL`, responses are stored and replayed as usual, but storing each one logs an error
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

  The backends check what redis-py returns to them, not what came over the connection. They cannot tell when a response
  callback has already turned an invalid reply into one of these values, when the reply to another command happens to
  have the type and the value that they expect, or when the server is the wrong Redis. redis-py can also raise an error
  of its own first, e.g. when it connects (`HELLO`) or when it loads a script (`SCRIPT LOAD`): that is a storage failure
  as well.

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

  The table has what the methods of `RedisBackend` and `AsyncRedisBackend` accept. It is not about `@coalesce`, which
  runs `EVALSHA` on the same client and gets arrays from some of its scripts: a callback must not make a `1` or a `0` of
  every reply to `EVALSHA`.

  | Command   | Used by                                                         | Accepted values                 |
  |-----------|-----------------------------------------------------------------|---------------------------------|
  | `GET`     | `get`                                                           | `None`, or any `bytes` or `str` |
  | `EVALSHA` | `acquire_lock`, `release_lock`, `refresh_lock`, `commit_result` | the integers `1` and `0`        |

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
    still holds its lock: Redis refuses the script that takes the lock, so it gets `500` instead of `409`.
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
- **`@coalesce` with a Redis `storage_backend`** runs Lua scripts as well. It uses only keys under the backend's
  `prefix`, and runs `EVALSHA`, `SCRIPT LOAD` (when the server answers `NOSCRIPT`), and in its scripts `GET`, `SET`,
  `DEL`, `PEXPIRE`, `EXISTS`, `TYPE`, `STRLEN`, `PTTL` and `TIME`: a Redis user for it also needs
  `+type +strlen +pttl +time`, besides those above. It needs no `INCR`. A refused command makes the operation fail, which
  coalescing handles as any Redis failure. If `EVALSHA` is unavailable, every claim or poll sent to Redis fails. If only
  `SCRIPT LOAD` is unavailable, Redis can still run scripts it already holds. An operation fails as soon as it needs to
  load a missing script. A failed claim or poll opens the circuit breaker of the backend object, with a warning, and
  requests are coalesced within each worker only (see [*Across workers and pods*](coalescing.md#across-workers-and-pods)).
- **Not tested and not supported**: Redis Cluster, Redis Sentinel, TLS (`rediss://`), the hiredis parser and client-side
  caching, for `@coalesce` as for `@idempotent`. On Redis Cluster in particular, the lock scripts need a request's cache
  entry and lock in the same slot: keys put the idempotency key in a `{...}` hash tag for that, which a `prefix`
  containing `{` or `}` breaks. Keep braces out of `prefix`.
