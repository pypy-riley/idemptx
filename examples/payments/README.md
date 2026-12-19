# Payments example

A payment API built with FastAPI and idemptx: `POST /payments` charges the customer. While Redis still holds the
payment's response (the TTL is 24 hours), an identical retry with the same `Idempotency-Key` replays it without another
charge. It runs with Redis in Docker, and a demo client shows what happens when a client retries a payment, reuses its
key for a different payment, retries while the payment is still in progress, or sends no key at all. To charge only once
whatever happens, the payment provider or your database has to deduplicate the charges as well: see
[What this example does not show](#what-this-example-does-not-show).

The payment provider is a fake that takes 2 seconds for each charge and records every charge in a ledger, so you can
see how often the customer was charged.

## Run it

You need Docker with Docker Compose v2, and Python 3.11 or later for the demo client, which uses only the standard
library. In this directory:

```bash
docker compose up --build
```

When the app logs `Application startup complete`, run the demo in another terminal:

```bash
python3 client.py
```

Stop the app with Ctrl+C, then remove its containers and network with `docker compose down -v`.

If port 8000 is taken on your machine, choose another one for both: `APP_PORT=8001 docker compose up --build` and
`APP_PORT=8001 python3 client.py`.

From the root of the repository, `make example` does all of this in one command: it starts the app, runs the demo
with `--check`, and removes the containers again. With `--check`, the demo checks the payment status codes, the
`X-Idempotency-Status` header (`new` or `hit`) on `201` and `Retry-After` on `409`, the replayed bodies, and the charge
counts after the first replay and at the end, and exits with status 1 if one is not as described below. CI runs it for
every pull request and release, so that these stay true to what idemptx does.

You can also send requests yourself:

```bash
curl -i http://localhost:8000/payments \
  -H 'Idempotency-Key: 6f1c0e52-8a43-4d0c-9a3e-0d6c2f7b9e11' \
  -H 'Content-Type: application/json' \
  -d '{"order_id": "order-1", "amount": 1999, "currency": "usd"}'
curl http://localhost:8000/ledger
```

## What the demo shows

A run looks like this (keys, IDs and times change every run):

```text
Payments example at http://localhost:8000: each payment takes the provider 2 s.

1. Pay 19.99 usd for order-26a74523-a, with Idempotency-Key b19ea955-f886-43ed-a4a5-7ef894e78eaa
   -> 201 Created in 2.01 s  X-Idempotency-Status: new  payment pay_66b4e25c3715413e9389b866d922221f
   Charges for order-26a74523-a: 1

2. Send it again with the same key and body, as a client does when its request timed out
   -> 201 Created in 0.00 s  X-Idempotency-Status: hit  payment pay_66b4e25c3715413e9389b866d922221f
   Charges for order-26a74523-a: 1 (idemptx replayed the response of step 1: the endpoint did not run)

3. Reuse the key for a different payment: 29.99 usd instead of 19.99
   -> 422 Unprocessable Content in 0.00 s  {"detail":"Request payload does not match previous Idempotency-Key usage."}

4. Pay 5.00 usd for order-26a74523-b, with Idempotency-Key 3eb7d045-8aed-4a0d-ac69-d0501a10c1fe, and send it again while it runs
   Retry while it is charging -> 409 Conflict in 0.00 s  Retry-After: 1  {"detail":"Request is being processed. Try again later."}
   First request              -> 201 Created in 2.00 s  X-Idempotency-Status: new  payment pay_5f010e8e59f34e8f8e6b3f76c43c6aae
   Retry once it has ended    -> 201 Created in 0.00 s  X-Idempotency-Status: hit  payment pay_5f010e8e59f34e8f8e6b3f76c43c6aae

5. Pay 19.99 usd for the same order without an Idempotency-Key
   -> 400 Bad Request in 0.00 s  {"detail":"Missing Idempotency-Key"}

Ledger: 7 payment requests, 2 charges
   order-26a74523-a (steps 1, 2, 3 and 5): charged once
   order-26a74523-b (step 4): charged once
```

1. **A new payment: `201`, `X-Idempotency-Status: new`.** idemptx takes a lock on the key in Redis, runs the
   endpoint, which charges the customer (2 s), and stores the response, its status code, headers and body, under the
   key for 24 hours. The ledger has one charge.
2. **The same request again: `201`, `X-Idempotency-Status: hit`, at once.** This is what a client does when its
   first attempt timed out or the connection broke, not knowing whether the payment went through. idemptx finds the
   stored response and sends it again, with the same body, byte for byte, and so the same payment ID. The endpoint
   does not run, so there is no second charge; without idemptx, it would charge the customer twice.
3. **The same key with a different body: `422`.** The key already belongs to the payment of 19.99, so idemptx
   refuses a request for 29.99 with it, instead of replaying the first payment's response to it or charging. It
   compares a hash of the method, path, query parameters, body and the `Authorization` and `Cookie` headers with the
   one stored for the key. A client that wants to make another payment uses a new key.
4. **The same request while the first one runs: `409` with `Retry-After: 1`.** The first request holds the lock on
   the key while it charges, so idemptx answers the retry at once (`wait_timeout=0`) without running the endpoint.
   The demo sends this retry as soon as `GET /ledger` shows the first request's charge in progress: so never before
   the first request holds the key, and normally long before the 2-second charge ends, but not always. `GET /ledger`
   only shows how things stood when it answered: if the demo is held up after that until the payment has ended, its
   retry gets the stored response (`201`, `hit`) instead, and `client.py --check` fails. The first request then
   finishes with `201`, and a retry after that gets its stored response. A real client waits the `Retry-After`
   seconds and tries again, as often as it gets `409`; the demo instead waits for the first request to end before
   sending its final retry.
5. **No `Idempotency-Key`: `400`.** A retry of a payment without a key could not be told apart from a new payment,
   so the endpoint refuses it (`required=True`).

In the end, the ledger has one charge for each payment: 7 requests, 2 charges.

Without `install_exception_handlers(app)`, the `422`, `409` and `400` of steps 3 to 5 would all be `500 Internal
Server Error`. A request whose body is not a valid payment, such as a negative amount, also gets `422`, but from
FastAPI, before idemptx runs, and with a list of validation errors as its `detail`.

## The code

- [`app.py`](app.py), the app:
  - The Redis client is created with the timeouts and retries shown in idemptx's documentation under [Redis
    Compatibility](../../docs/redis-compatibility.md#-redis-compatibility) (*Retries and timeouts*). Commands are
    retried twice on connection errors and timeouts, so that the first command on each connection after Redis restarts
    does not fail the request. The timeouts bound each connection attempt and each reply to 1 second, not a whole
    command: each retry reconnects and sends setup commands such as `HELLO` first, each with its own timeout, so a
    command that fails can take many times that. In the test described there, with these settings and a Redis that
    answered each setup command after 0.9 seconds but never the command itself, a command failed after about 14 seconds
    with redis-py 8.1 and 8.2 and `db=0`, as here (the image installs redis-py 8): longer than the 10 seconds between
    the lock refreshes of a running request (every `lock_ttl / 3`). A lock whose refreshes are held up for longer than
    it has left to live expires, and a retry can then run the endpoint a second time. Measure how long a failing command
    takes with your client, network and Redis, and choose the timeouts, the retries and `lock_ttl` so that it ends well
    within `lock_ttl / 3`.
  - `AsyncRedisBackend` stores the responses and locks in that Redis. The app is async, so it uses the async client;
    `RedisBackend` takes a sync `redis.Redis` client.
  - `install_exception_handlers(app)` turns idemptx's exceptions into the `400`, `409` and `422` responses above.
  - `@app.post(...)` comes first and `@idempotent(...)` below it, right above the function, so that FastAPI
    registers the decorated endpoint. The endpoint has a `request: Request` parameter, which idemptx needs to read
    the key and the body; it also takes the validated `PaymentRequest`.
  - Every option of `@idempotent` but `key_scope` is set, each with a comment saying why: `key_ttl` is 24 hours, as
    the documentation recommends for payments in
    [Choosing `key_ttl`](../../docs/advanced-usage.md#choosing-key_ttl), and the others keep their defaults, which suit
    payments. `key_scope` is left out because the API has no authentication, so there is no user to scope keys to.
    idemptx renders the endpoint's `Payment` with the route's `status_code=201` the way FastAPI does, and stores and
    replays exactly that response.
  - `logging.basicConfig` makes idemptx's warnings and errors show with their time, level and logger
    ([Logging](../../docs/advanced-usage.md#logging)).
  - `FakePaymentProvider` stands in for the card processor, and `GET /ledger` lists the charges it made and counts
    the ones it is making.
- [`compose.yaml`](compose.yaml): Redis 8 with `maxmemory-policy noeviction` (see *Memory limit and eviction* under
  [Redis Compatibility](../../docs/redis-compatibility.md#-redis-compatibility)), and the app, which starts once Redis
  answers and is reachable from this machine only. Both have health checks, so `docker compose up --wait` returns once
  the app answers `GET /healthz`.
- [`Dockerfile`](Dockerfile): installs idemptx from this checkout of the repository (the build context is its root),
  so that the example always runs the idemptx it is next to, and `make example` tests them together.
- [`client.py`](client.py), the demo. It serializes each payment's body once and sends the same bytes with every
  retry: the raw body is part of the hash that step 3 compares, so the same payment serialized with its keys in
  another order would get `422`.

## Use it in your own project

Install idemptx from PyPI, and a server to run the app:

```bash
pip install "idemptx>=0.3.0" uvicorn
```

The example needs idemptx 0.3.0 or later.

Then take `app.py` as a starting point: replace `FakePaymentProvider` with your payment provider, pass the request's
`Idempotency-Key` on to it if it accepts one (see *A charge whose outcome is unknown* below), and point `REDIS_URL` at
your Redis. The `Dockerfile` here installs idemptx from the repository around it; in a directory of
your own, next to `app.py`, a `Dockerfile` that installs it from PyPI is enough:

```dockerfile
FROM python:3.13-slim
RUN pip install --no-cache-dir "idemptx>=0.3.0" uvicorn
WORKDIR /app
COPY app.py ./
RUN useradd --system --no-create-home app
USER app
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
```

In `compose.yaml`, build it with `build: .` in place of the `context` and `dockerfile` lines. You need no
`Dockerfile.dockerignore`: it only keeps the rest of the repository out of the build.

Your clients have their part to do: generate a new, random key (such as a UUID v4, as `client.py` does) for each
payment, send the same key and the same body with every retry of it, and retry after `Retry-After` seconds when they
get `409`. Don't derive the key from something others can guess, such as the order ID. If another client used it
first, the payment it was meant for would not run, and would get `409`, `422` or that client's response; if another
client used it later with the same signature, it would get the payment's response (see *Isolation between users*
under Limitations in [idemptx's documentation](../../docs/limitations.md)).

## What this example does not show

- **Real payments and authentication.** The provider is a fake that keeps its ledger in memory, and the API accepts any
  request. If your clients authenticate with a header other than `Authorization` or a cookie, add it to
  `signature_headers`, so that a client that reuses another client's key gets `422` instead of that client's response:
  see *Isolation between users* under Limitations in [idemptx's documentation](../../docs/limitations.md). Once your API
  authenticates its users, `key_scope` can keep their keys apart entirely: see [Isolating keys per user or tenant
  (`key_scope`)](../../docs/key-scope.md#isolating-keys-per-user-or-tenant-key_scope).
- **A charge whose outcome is unknown.** idemptx replays only responses it stored, and it stores neither a `5xx`
  response (see `cache_status_codes`) nor anything when the endpoint raises. Say the provider charges the card but its
  reply is lost, and `charge()` raises: the client gets a `500`, the lock is released as usual, and a retry with the
  same key runs the endpoint again and charges the customer a second time. That takes no failure of Redis and no lost
  lock, and caching `5xx` responses would not help: only the provider knows whether the first charge went through. So
  pass the `Idempotency-Key` on to your payment provider, if it supports idempotency keys (Stripe's API takes an
  `Idempotency-Key` header, for instance), so that it answers a repeated call with the charge it already made; or
  record charges yourself and deduplicate them on the key, in the same database transaction as the payment.
- **Deduplication when the lock is lost.** idemptx's lock is a lease: it keeps a retry from running the endpoint
  while the first request runs it, but it cannot make the charge happen exactly once. If the lock is lost while a
  payment runs (Redis restarts without persistence, fails over or evicts it, Redis is unreachable or the process
  stalls for longer than the lock has left to live), a retry can charge the customer a second time. The same
  safeguards as above prevent that: the provider's idempotency key, or a unique constraint on the key in the
  database transaction that records the charge. See
  [Known limitations of the lock](../../docs/limitations.md#known-limitations-of-the-lock).
- **Several app instances.** idemptx keeps its locks and responses in Redis, so every process and machine that uses
  the same Redis shares them. The fake provider's ledger, though, lives in the app's memory, so the example runs a
  single process.
- **Running Redis in production.** Redis here has no replica and keeps only its default snapshots on disk, so a crash
  loses what was written since the last one, the locks of payments in progress included. In production, also plan its
  memory for `key_ttl` (see [Choosing `key_ttl`](../../docs/advanced-usage.md#choosing-key_ttl)), give idemptx a Redis
  user with only the permissions it needs, and check how many connections your client may open (*ACL permissions* and
  *Connection limit of redis-py 8* under [Redis Compatibility](../../docs/redis-compatibility.md#-redis-compatibility)).
