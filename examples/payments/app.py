"""
A payment API that replays the response of a payment when the client retries it, instead of charging again.

`POST /payments` charges the customer through a payment provider. `@idempotent` stores its response in Redis under the
`Idempotency-Key` and replays it for retries with the same key, so that a retry of a payment that succeeded does not
charge the customer a second time. That does not cover a charge whose outcome is unknown or a lost lock: see "What this
example does not show" in README.md for what to add. The provider here is a fake that keeps its charges in memory and
takes 2 seconds for each, so that a retry can arrive while the first request is still running; `GET /ledger` lists the
charges it made.

Run it with `docker compose up --build` and try it with `python3 client.py`: see README.md.
"""

import asyncio
import logging
import os
import uuid
from datetime import datetime, timezone

import redis
import redis.asyncio as aioredis
from fastapi import FastAPI, Request
from idemptx import idempotent, install_exception_handlers
from idemptx.backend import AsyncRedisBackend
from pydantic import BaseModel, Field
from redis.asyncio.retry import Retry
from redis.backoff import ExponentialBackoff

# Without a logging setup, Python prints idemptx's warnings without time, level or logger name.
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')

REDIS_URL = os.environ.get('REDIS_URL', 'redis://localhost:6379/0')
# How long the fake provider takes to charge a card: long enough that the retry client.py sends in step 4, once
# GET /ledger shows the charge in progress, normally arrives before the charge ends (see step 4 in README.md).
PAYMENT_DELAY_SECONDS = 2.0

# The client settings shown under "Retries and timeouts" in idemptx's docs/redis-compatibility.md. The timeouts bound
# each connection attempt and each reply, not a whole command: see "The code" in README.md before relying on them.
redis_client = aioredis.Redis.from_url(
    REDIS_URL,
    # Wait at most 1 s for each connection attempt, instead of forever (redis-py < 8) or 5 s (redis-py 8).
    socket_connect_timeout=1,
    # Wait at most 1 s for each reply from Redis, instead of forever (redis-py < 8) or 5 s (redis-py 8).
    socket_timeout=1,
    # Retry twice, 20 to 100 ms apart: after a Redis restart or failover, the first command on each pooled connection
    # fails, and without retries that request gets a 500. Each retry reconnects, which adds to the time a command takes.
    retry=Retry(ExponentialBackoff(cap=0.1, base=0.02), 2),
    # The errors to retry on; with redis-py 4.x, `retry` alone did not prevent those 500s.
    retry_on_error=[redis.ConnectionError, redis.TimeoutError],
)
idempotency_backend = AsyncRedisBackend(redis_client)

app = FastAPI(title='Payments example for idemptx')
# Answer a missing key with 400, a key reused for another request with 422 and a key in progress with 409, not 500.
install_exception_handlers(app)


class PaymentRequest(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)
    amount: int = Field(gt=0, description='In the smallest unit of the currency, e.g. cents')
    currency: str = Field(pattern='^[a-z]{3}$', description='ISO 4217 code in lower case, e.g. usd')


class Charge(BaseModel):
    id: str
    order_id: str
    amount: int
    currency: str
    created_at: datetime


class Payment(BaseModel):
    id: str
    status: str
    charge: Charge


class Ledger(BaseModel):
    charges: list[Charge]
    # Charges the provider has started but not finished.
    charges_in_progress: int


class FakePaymentProvider:
    """
    Stands in for a card processor: each call to `charge` takes money from the customer and is recorded in the ledger.

    A real provider keeps its ledger itself; this one keeps it in memory, so it starts empty whenever the app starts.
    """

    def __init__(self, delay: float) -> None:
        self.delay = delay
        self.ledger: list[Charge] = []
        self.in_progress: list[str] = []  # the order IDs of the charges being made

    async def charge(self, order_id: str, amount: int, currency: str) -> Charge:
        self.in_progress.append(order_id)
        try:
            await asyncio.sleep(self.delay)  # the call to the card network
        finally:
            self.in_progress.remove(order_id)
        charge = Charge(
            id=f'ch_{uuid.uuid4().hex}',
            order_id=order_id,
            amount=amount,
            currency=currency,
            created_at=datetime.now(timezone.utc),
        )
        self.ledger.append(charge)
        return charge


provider = FakePaymentProvider(delay=PAYMENT_DELAY_SECONDS)


@app.post('/payments', status_code=201)
@idempotent(
    storage_backend=idempotency_backend,
    # Replay the response for 24 hours, the time idemptx's docs/advanced-usage.md recommends for payments (the default
    # is 1 hour).
    key_ttl=24 * 60 * 60,
    # Refuse a payment without an Idempotency-Key (400): without one, a retry would charge the customer again.
    required=True,
    # Answer a retry of a payment still in progress at once with 409 and Retry-After, instead of holding it open.
    wait_timeout=0,
    # Answer a key reused with another order, amount or currency with 422 instead of replaying the first payment.
    validate_signature=True,
    # Include the credentials in that check: a client that reuses another client's key gets 422, not their payment.
    signature_headers=('authorization', 'cookie'),
    # Replay 2xx and 4xx; a 5xx is not stored, so a retry runs the endpoint again and may repeat what it already did.
    cache_status_codes=range(100, 500),
    # Keep a crashed process from blocking a key for more than 30 s; a running request refreshes its lock every 10 s.
    lock_ttl=30,
    # When the endpoint returned a response to store but storing it is not confirmed, keep the lock if this request
    # still holds it (best effort), so that retries until lock_ttl ends get 409 instead of running the endpoint again.
    on_cache_error='hold_lock',
)
async def create_payment(request: Request, payment: PaymentRequest) -> Payment:
    # If this call raises after the provider charged the card (e.g. its reply was lost), the client gets a 500, which
    # idemptx does not store, and a retry calls the provider again. With a real provider, pass it the Idempotency-Key
    # too, if it accepts one: see "What this example does not show" in README.md.
    charge = await provider.charge(payment.order_id, payment.amount, payment.currency)
    return Payment(id=f'pay_{uuid.uuid4().hex}', status='succeeded', charge=charge)


@app.get('/ledger')
async def ledger(order_id: str | None = None) -> Ledger:
    """The charges the provider made and how many it is making, for all orders or for one."""
    return Ledger(
        charges=[charge for charge in provider.ledger if order_id in (None, charge.order_id)],
        charges_in_progress=sum(1 for charging in provider.in_progress if order_id in (None, charging)),
    )


@app.get('/healthz')
async def healthz() -> dict[str, str]:
    """Ready once Redis answers: Docker Compose waits for this before `docker compose up --wait` returns."""
    await redis_client.ping()
    return {'status': 'ok'}
