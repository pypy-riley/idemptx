"""
Walks through what idemptx does for the payments API in app.py, printing each response and, at the end, how often
the provider charged the customer.

Start the app first (`docker compose up --build`), then run `python3 client.py`. It needs only Python's standard
library. With --check, it checks the payment status codes, selected headers, replayed bodies and charge counts after
the first replay and at the end, and exits with status 1 if one is not what README.md describes, which is how
`make example` and CI test the example.
"""

import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

# The response headers that show what idemptx did.
SHOWN_HEADERS = ('X-Idempotency-Status', 'Retry-After')


def lower_keys(headers: Iterable[tuple[str, str]]) -> dict[str, str]:
    return {name.lower(): value for name, value in headers}


@dataclass
class Reply:
    status: int
    reason: str
    headers: dict[str, str]  # names in lower case
    body: bytes
    seconds: float

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())

    def json(self) -> Any:
        return json.loads(self.body)

    def summary(self) -> str:
        parts = [f'{self.status} {self.reason} in {self.seconds:.2f} s']
        parts += [f'{name}: {self.header(name)}' for name in SHOWN_HEADERS if self.header(name) is not None]
        parts.append(f'payment {self.json()["id"]}' if self.status == 201 else self.body.decode())
        return '  '.join(parts)


@dataclass
class Demo:
    base_url: str
    payment_requests: int = 0
    failures: list[str] = field(default_factory=list)

    def post_payment(self, body: bytes, key: str | None) -> Reply:
        self.payment_requests += 1
        headers = {'Content-Type': 'application/json'}
        if key is not None:
            headers['Idempotency-Key'] = key
        return self.request('POST', '/payments', body, headers)

    def charges(self, order_id: str) -> int:
        return len(self.request('GET', f'/ledger?order_id={order_id}').json()['charges'])

    def wait_for_charge_in_progress(self, order_id: str, timeout: float) -> bool:
        """Polls GET /ledger until it shows the provider charging the order, for about `timeout` seconds at most.

        Each poll is given only the time left (urllib applies it to connecting and to each read), so an app that does
        not answer ends the wait as well. If the wait ends without seeing the charge, records why as a failure.
        """
        expected = f'GET /ledger to show the charge for {order_id} in progress within {timeout:g} s'
        deadline = time.monotonic() + timeout
        while (time_left := deadline - time.monotonic()) > 0:
            try:
                ledger = self.request('GET', f'/ledger?order_id={order_id}', timeout=time_left)
            except OSError as err:  # no connection, or no answer in the time left (TimeoutError)
                self.expect(False, f'{expected}, but the request failed: {err}')
                return False
            if ledger.status != 200:
                self.expect(False, f'{expected}, but it answered {ledger.status} {ledger.reason}')
                return False
            if ledger.json()['charges_in_progress']:
                return True
            time.sleep(0.01)
        self.expect(False, expected)
        return False

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 30,
    ) -> Reply:
        req = urllib.request.Request(self.base_url + path, data=body, headers=headers or {}, method=method)
        start = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                content = resp.read()
                return Reply(resp.status, resp.reason, lower_keys(resp.headers.items()), content, elapsed(start))
        except urllib.error.HTTPError as err:
            # 4xx and 5xx responses arrive as an exception, but they are responses all the same.
            with err:
                content = err.read()
                return Reply(err.code, err.reason, lower_keys(err.headers.items()), content, elapsed(start))

    def expect(self, condition: bool, description: str) -> None:
        if not condition:
            self.failures.append(description)
            print(f'   !! expected {description}')


def elapsed(start: float) -> float:
    return time.monotonic() - start


def payment_body(order_id: str, amount: int) -> bytes:
    # Serialize the body once and send these same bytes with every retry: the raw body is part of the request
    # signature, so the same payment serialized with another key order or spacing would get 422.
    return json.dumps({'order_id': order_id, 'amount': amount, 'currency': 'usd'}).encode()


def times(count: int) -> str:
    return 'once' if count == 1 else f'{count} times'


def run(demo: Demo) -> None:
    run_id = uuid.uuid4().hex[:8]
    order_a, order_b = f'order-{run_id}-a', f'order-{run_id}-b'
    key_a, key_b = str(uuid.uuid4()), str(uuid.uuid4())
    body_a = payment_body(order_a, 1999)

    print(f'1. Pay 19.99 usd for {order_a}, with Idempotency-Key {key_a}')
    first = demo.post_payment(body_a, key_a)
    print(f'   -> {first.summary()}')
    demo.expect(first.status == 201, f'201 Created, got {first.status}')
    demo.expect(first.header('X-Idempotency-Status') == 'new', 'X-Idempotency-Status: new')
    print(f'   Charges for {order_a}: {demo.charges(order_a)}')
    print()

    print('2. Send it again with the same key and body, as a client does when its request timed out')
    retry = demo.post_payment(body_a, key_a)
    print(f'   -> {retry.summary()}')
    demo.expect(retry.status == 201, f'201 Created, got {retry.status}')
    demo.expect(retry.header('X-Idempotency-Status') == 'hit', 'X-Idempotency-Status: hit')
    demo.expect(retry.body == first.body, 'the same body as in step 1')
    charges_a = demo.charges(order_a)
    print(f'   Charges for {order_a}: {charges_a} (idemptx replayed the response of step 1: the endpoint did not run)')
    demo.expect(charges_a == 1, f'1 charge for {order_a}, got {charges_a}')
    print()

    print('3. Reuse the key for a different payment: 29.99 usd instead of 19.99')
    conflict = demo.post_payment(payment_body(order_a, 2999), key_a)
    print(f'   -> {conflict.summary()}')
    demo.expect(conflict.status == 422, f'422, got {conflict.status}')
    print()

    print(f'4. Pay 5.00 usd for {order_b}, with Idempotency-Key {key_b}, and send it again while it runs')
    body_b = payment_body(order_b, 500)
    first_reply: list[Reply] = []
    sender = threading.Thread(target=lambda: first_reply.append(demo.post_payment(body_b, key_b)))
    sender.start()
    # Send the retry once GET /ledger shows the provider charging the card (it takes 2 s), rather than after a fixed
    # delay: then the first request already holds the key, and the retry normally arrives long before the charge ends.
    # That is likely, not certain: GET /ledger shows how things stood when it answered, and if this client is held up
    # after that until the payment has ended, the retry gets the stored response (201, hit) and --check fails.
    demo.wait_for_charge_in_progress(order_b, timeout=10)
    early = demo.post_payment(body_b, key_b)
    print(f'   Retry while it is charging -> {early.summary()}')
    demo.expect(early.status == 409, f'409 Conflict, got {early.status}')
    demo.expect(early.header('Retry-After') == '1', f'Retry-After: 1, got {early.header("Retry-After")}')
    sender.join()
    if not first_reply:
        raise SystemExit('The first request of step 4 failed: see the error above.')
    original = first_reply[0]
    print(f'   First request              -> {original.summary()}')
    demo.expect(original.status == 201, f'201 Created for the first request, got {original.status}')
    demo.expect(original.header('X-Idempotency-Status') == 'new', 'X-Idempotency-Status: new')
    late = demo.post_payment(body_b, key_b)
    print(f'   Retry once it has ended    -> {late.summary()}')
    demo.expect(late.status == 201, f'201 Created, got {late.status}')
    demo.expect(late.header('X-Idempotency-Status') == 'hit', 'X-Idempotency-Status: hit')
    demo.expect(late.body == original.body, 'the same body as the first request')
    print()

    print('5. Pay 19.99 usd for the same order without an Idempotency-Key')
    missing = demo.post_payment(payment_body(order_a, 1999), None)
    print(f'   -> {missing.summary()}')
    demo.expect(missing.status == 400, f'400 Bad Request, got {missing.status}')
    print()

    charges_a, charges_b = demo.charges(order_a), demo.charges(order_b)
    print(f'Ledger: {demo.payment_requests} payment requests, {charges_a + charges_b} charges')
    print(f'   {order_a} (steps 1, 2, 3 and 5): charged {times(charges_a)}')
    print(f'   {order_b} (step 4): charged {times(charges_b)}')
    demo.expect(charges_a == 1, f'1 charge for {order_a}, got {charges_a}')
    demo.expect(charges_b == 1, f'1 charge for {order_b}, got {charges_b}')


def main() -> int:
    parser = argparse.ArgumentParser(description='Walk through what idemptx does for the payments example.')
    parser.add_argument(
        '--url',
        default=f'http://localhost:{os.environ.get("APP_PORT", "8000")}',
        help='where the app runs (default: http://localhost:$APP_PORT, or port 8000 if APP_PORT is not set)',
    )
    parser.add_argument('--check', action='store_true', help='exit with status 1 if a response is not as expected')
    args = parser.parse_args()

    demo = Demo(args.url.rstrip('/'))
    try:
        health = demo.request('GET', '/healthz')
    except OSError as err:
        print(f'Cannot reach the app at {demo.base_url} ({err}). Start it with: docker compose up --build')
        return 1
    if health.status != 200:
        print(f'The app at {demo.base_url} is not ready: {health.status} {health.reason} {health.body.decode()}')
        return 1

    print(f'Payments example at {demo.base_url}: each payment takes the provider 2 s.')
    print()
    run(demo)
    print()
    if demo.failures:
        print(f'{len(demo.failures)} unexpected response(s):')
        for failure in demo.failures:
            print(f'   expected {failure}')
        return 1 if args.check else 0
    if args.check:
        print('Every response is as expected.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
