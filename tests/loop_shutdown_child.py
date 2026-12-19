"""
A process of the tests of what happens to a request whose event loop shuts down (tests/test_loop_shutdown.py): one
request with a plain `def` endpoint, whose main coroutine ends as soon as the endpoint runs, so that asyncio.run cancels
every task that is left, and which the parent then lets return; or, with `spec['heartbeat']`, only the heartbeat of a
lock (see settle_with_a_cancelled_heartbeat). It gets what to do as JSON, in its first argument, and writes what happens
to its standard output, one JSON object a line, in the order in which it happens: 'closed' says of each task that was a
heartbeat of @idempotent whether it has ended, and 'atexit' comes once Python has waited for its threads.

With @coalesce, `spec['release']` says what becomes of the RELEASE that the request leaves to the background: its reply
comes once the event loop has closed ('outlives the loop', for a sync backend, which sends it in a thread), or before
that ('ends before the loop'), or it has not been sent as the event loop closes ('is not sent', for an async backend).

The steps are ordered, never timed, and the process has no time limit of its own: the parent has one.
"""

import asyncio
import atexit
import faulthandler
import json
import os
import sys
import threading
from typing import Any, ClassVar

import httpx
import redis
import redis.asyncio
from fastapi import FastAPI, Request
from idemptx import coalesce, coalescing, decorator, idempotent
from idemptx.backend import AsyncRedisBackend, InMemoryBackend, RedisBackend, _coalescing

# So much longer than the parent waits that a third of it is too: no operation runs out of time on a busy machine,
# nothing expires, and a heartbeat that nobody stopped does not find out in time that its lock is gone.
LONG = 600.0
OPERATIONS = ('claim', 'refresh', 'release', 'finish', 'publish', 'poll')


def report(event: str, **found: Any) -> None:
    os.write(1, (json.dumps({'event': event, **found}) + '\n').encode())


class CleanupNeverRuns(decorator._Detached):
    """Cancels each task that settles a lock before its first step, as an event loop that shuts down then does."""

    def __init__(self, work: Any, *args: Any, **kwargs: Any) -> None:
        super().__init__(work, *args, **kwargs)
        if work.__qualname__.startswith('_try_cleanup'):
            report('cleanup cancelled')
            self.task.cancel()


class Heartbeat(decorator._Heartbeat):
    """Keeps every task that it starts."""

    started: ClassVar[list[asyncio.Task[Any]]] = []

    def _start(self) -> None:
        super()._start()
        self.started.append(self.task)


async def settle_with_a_cancelled_heartbeat(first: str) -> None:
    """
    Cancels the heartbeat of a lock, then settles that lock, which comes before the heartbeat is replaced or after it
    (`first`: 'settled' or 'replaced'), or after the lock was found lost ('lost').
    """
    backend = InMemoryBackend()
    lease = decorator._Lease(backend, 'key', LONG)
    held = backend.acquire_lock('key', LONG, lease.token)
    if held is not True:  # not an assert, which python -O would remove, with the call that takes the lock
        sys.exit(f'the lock was not taken: acquire_lock returned {held!r}')
    heartbeat = Heartbeat(lease)
    cancelled, replaced = heartbeat.task, asyncio.Event()
    cancelled.add_done_callback(lambda task: replaced.set())  # after the callback of the heartbeat itself
    cancelled.cancel()
    if first == 'lost':
        lease.lost = True
    if first != 'settled':
        await replaced.wait()
    settle = decorator._settle_lock(heartbeat, lease, 'release')
    report('settled', settled=lease.settled, heartbeats=len(Heartbeat.started))
    await settle()
    await replaced.wait()
    report('released', locks=len(backend._locks), tasks=len(asyncio.all_tasks()) - 1)


class Application:
    def __init__(self, spec: dict[str, Any]) -> None:
        self.spec = spec
        self.app = FastAPI()
        wrapper = self.decorated()
        self.app.add_api_route('/r', wrapper, methods=['GET'])
        if spec['decorator'] == 'coalesce':
            adapter = wrapper.__idemptx_coalesce__.call_raw.__self__.ops.adapter
            for name in OPERATIONS:
                self.report_operation(adapter, name)

    def decorated(self) -> Any:
        if self.spec['client'] == 'memory':
            return idempotent(InMemoryBackend(), lock_ttl=LONG)(self.endpoint)
        options = {'socket_timeout': LONG}
        if self.spec['client'] == 'async':
            client: Any = redis.asyncio.Redis.from_url(self.spec['url'], **options)
            backend: Any = AsyncRedisBackend(client, prefix=self.spec['prefix'])
        else:
            backend = RedisBackend(redis.Redis.from_url(self.spec['url'], **options), prefix=self.spec['prefix'])
        return coalesce(storage_backend=backend, namespace='tests')(self.endpoint)

    def endpoint(self, request: Request) -> dict[str, int]:
        self.loop.call_soon_threadsafe(self.runs.set)
        os.read(0, 1)  # the parent lets it go; not sys.stdin, whose lock Python needs as it exits
        report('endpoint returns')
        return {'run': 1}

    def report_operation(self, adapter: Any, name: str) -> None:
        """Reports each operation as it is sent, and what came of it, by its name and its name with 'replied'."""
        operation = getattr(adapter, name)

        def call(*args: Any, **kwargs: Any) -> Any:
            report(name)
            reply = operation(*args, **kwargs)
            if name == 'release':
                self.loop.call_soon_threadsafe(self.may_close.set)
                if self.spec['release'] == 'outlives the loop':
                    self.closed.wait()
            report(f'{name} replied', kind=reply.kind, value=reply.value)
            return reply

        async def async_call(*args: Any, **kwargs: Any) -> Any:
            if name == 'release' and self.spec['release'] == 'is not sent':
                self.may_close.set()
                await asyncio.Event().wait()
            report(name)
            reply = await operation(*args, **kwargs)
            report(f'{name} replied', kind=reply.kind, value=reply.value)
            if name == 'release':
                self.may_close.set()
            return reply

        setattr(adapter, name, async_call if self.spec['client'] == 'async' else call)

    async def request(self) -> None:
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://test')
        try:
            await http.get('/r', headers={} if self.spec['decorator'] == 'coalesce' else {'Idempotency-Key': 'k'})
        finally:
            report('request ends')

    async def witness(self) -> None:
        """A task that asyncio.run cancels too, and waits for until the RELEASE is where the test wants it."""
        try:
            await asyncio.Event().wait()
        finally:
            report('every task is cancelled')
            if self.spec['decorator'] == 'coalesce':
                await self.may_close.wait()

    async def main(self) -> None:
        self.loop, self.runs = asyncio.get_running_loop(), asyncio.Event()
        self.may_close, self.closed = asyncio.Event(), threading.Event()
        self.tasks = [asyncio.create_task(self.request()), asyncio.create_task(self.witness())]
        await self.runs.wait()

    def run(self) -> None:
        asyncio.run(self.main())
        report('closed', loop_closed=self.loop.is_closed(), heartbeats=[task.done() for task in Heartbeat.started])
        self.closed.set()


def main(spec: dict[str, Any]) -> None:
    faulthandler.enable()  # the parent ends a process that does not exit with SIGABRT: it writes every thread's stack
    atexit.register(report, 'atexit')
    if 'heartbeat' in spec:
        asyncio.run(settle_with_a_cancelled_heartbeat(spec['heartbeat']))
        report('closed', heartbeats=[task.done() for task in Heartbeat.started])
        return
    if spec['decorator'] == 'coalesce':
        coalescing._REDIS_OP_TIMEOUT = LONG
        _coalescing._REDIS_LEASE = coalescing._REDIS_LEASE = coalescing._REAP_AFTER = _coalescing._GEN_TTL = LONG
        admin = redis.Redis.from_url(spec['url'], socket_timeout=LONG)
        for script in _coalescing._SCRIPTS.values():  # so that each operation is one command
            admin.script_load(script)
        admin.close()
    if spec.get('cleanup') == 'never runs':
        decorator._Detached = CleanupNeverRuns  # type: ignore[misc]
    decorator._Heartbeat = Heartbeat  # type: ignore[misc]
    Application(spec).run()


if __name__ == '__main__':
    main(json.loads(sys.argv[1]))
