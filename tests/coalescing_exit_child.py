"""
A process of the tests of how an application with @coalesce exits (tests/test_coalescing_exit.py), while a request is in
progress. It gets what to do as JSON, in its first argument, and writes what happens to its standard output, one JSON
object a line, in the order in which it happens.

The steps are ordered, never timed. With a sync backend, one Redis operation of the request is held, with the reply of
Redis, until the parent lets it go. The event loop ends, as that of an application that is shut down does, and the
request with it, only once the operation is held, and the parent lets the operation go only once it read that the loop
has closed. Two cases go otherwise. With the loop in a daemon thread, the main thread ends once the operation is held,
the loop goes on, and the parent lets nothing go. With an async backend, whose operation cannot outlive its loop,
nothing is held: the request ends once Redis has answered. On normal exit, an atexit callback reports that Python has
finished waiting for non-daemon threads. The reader startup failure test deliberately kills the child without waiting
for that callback. The process has no time limit of its own: the parent has one.
"""

import asyncio
import atexit
import contextlib
import faulthandler
import hashlib
import json
import os
import sys
import threading
import uuid
from typing import Any

import anyio
import fakeredis
import httpx
import redis
import redis.asyncio
from fastapi import Depends, FastAPI, HTTPException, Request
from idemptx import coalesce, coalescing
from idemptx.backend import AsyncRedisBackend, RedisBackend, _coalescing
from starlette.middleware.base import BaseHTTPMiddleware

from tests.redis_compat import run_no_scripts

# Longer than a test takes: no Redis operation runs out of time on a busy machine, and no claim expires, unless the test
# makes it.
LONG = 60.0


def report(event: str, **found: Any) -> None:
    os.write(1, (json.dumps({'event': event, **found}) + '\n').encode())


class Application:
    """
    An app with one endpoint under @coalesce, on an event loop of its own, whose operation `spec['op']` is held the
    first time it runs. `spec['source']` says what cancels its request: asyncio.run, as it cancels the tasks that are
    left once its main coroutine has ended ('asyncio-run'), so too through a BaseHTTPMiddleware
    ('base-http-middleware'), or so too along with an anyio cancel scope, as a timeout middleware's, which cancels the
    request again at each await ('cancel-scope').
    """

    def __init__(self, spec: dict[str, Any]) -> None:
        self.spec = spec
        self.op = spec['op']
        self.held_in_thread = threading.Event()
        self.may_return = threading.Event()
        self.app = FastAPI()
        self.app.add_api_route('/r', self.endpoint(), dependencies=[Depends(self.dependency)])
        if spec['source'] == 'base-http-middleware':
            self.app.add_middleware(BaseHTTPMiddleware, dispatch=self.dispatch)

    def endpoint(self) -> Any:
        options = {'socket_timeout': LONG}
        if self.spec['client'] == 'async':
            backend: Any = AsyncRedisBackend(redis.asyncio.Redis.from_url(self.spec['url'], **options), **self.prefix())
        elif self.spec['client'] == 'fakeredis':
            client = fakeredis.FakeRedis(**options)
            run_no_scripts(client)
            backend = RedisBackend(client, **self.prefix())
        else:
            backend = RedisBackend(redis.Redis.from_url(self.spec['url'], **options), **self.prefix())

        async def async_endpoint(request: Request) -> None:
            self.started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if self.op != 'finish':
                    raise
                raise HTTPException(503) from None  # @coalesce sees this, not the cancellation: it sends a FINISH

        def sync_endpoint(request: Request) -> None:
            self.loop.call_soon_threadsafe(self.started.set)
            self.may_return.wait()

        decorated = coalesce(storage_backend=backend, namespace='tests')(
            async_endpoint if self.spec['endpoint'] == 'async' else sync_endpoint
        )
        self.hold(decorated.__idemptx_coalesce__.call_raw.__self__.ops)
        return decorated

    def prefix(self) -> dict[str, str]:
        return {'prefix': self.spec['prefix']}

    def hold(self, ops: Any) -> None:
        """Holds the first operation `self.op` of `ops` once Redis has answered it (see the module)."""
        original = getattr(ops.adapter, self.op)

        def held(*args: Any, **kwargs: Any) -> Any:
            setattr(ops.adapter, self.op, original)
            try:
                reply = original(*args, **kwargs)
                report('held', kind=reply.kind, value=reply.value)
                return reply
            except Exception as exc:
                report('held', kind=str(exc))  # _CoalesceUnavailable: the kind it comes to
                raise
            finally:
                self.loop.call_soon_threadsafe(self.held.set)
                self.held_in_thread.set()
                os.read(0, 1)  # the parent lets it go; not sys.stdin, whose lock Python needs as it exits
                report('returned', loop_closed=self.loop.is_closed())

        async def noted(*args: Any, **kwargs: Any) -> Any:  # an async operation cannot outlive its event loop
            setattr(ops.adapter, self.op, original)
            reply = await original(*args, **kwargs)
            report('held', kind=reply.kind, value=reply.value)
            self.held.set()
            return reply

        setattr(ops.adapter, self.op, held if ops.sync else noted)

    async def dispatch(self, request: Request, call_next: Any) -> Any:
        return await call_next(request)

    async def dependency(self) -> Any:
        """A dependency whose clean-up ends once the operation is held: until then, asyncio.run waits for the request."""
        try:
            yield
        finally:
            with anyio.CancelScope(shield=True):
                while not self.held.is_set():
                    with contextlib.suppress(asyncio.CancelledError):
                        await self.held.wait()

    async def asgi(self, scope: Any, receive: Any, send: Any) -> None:
        with self.scope:
            await self.app(scope, receive, send)

    async def once_cancelled(self) -> None:
        """What comes once asyncio.run has cancelled every task, the request's too: a plain `def` endpoint returns."""
        try:
            await asyncio.Event().wait()
        finally:
            if self.spec['source'] == 'cancel-scope':
                self.scope.cancel()
            self.may_return.set()

    async def main(self) -> None:
        self.loop, self.scope = asyncio.get_running_loop(), anyio.CancelScope()
        self.started, self.held = asyncio.Event(), asyncio.Event()
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.asgi), base_url='http://test')
        self.tasks = [asyncio.create_task(http.get('/r')), asyncio.create_task(self.once_cancelled())]
        await (self.held if self.op == 'claim' else self.started).wait()
        if self.spec['loop'] == 'daemon-thread':
            await asyncio.Event().wait()  # the loop goes on, as a server's does, until the process has exited

    def run(self) -> None:
        try:
            asyncio.run(self.main())
        finally:
            report('closed', loop_closed=self.loop.is_closed())


def given_up_on_once_held(application: Application) -> type[coalescing._RedisCall]:
    """A _RedisCall whose request gives up on the operation that is held as soon as it is, as after the time limit."""

    class Call(coalescing._RedisCall):
        __slots__ = ('op',)

        def __init__(self, op: str, *args: Any, **kwargs: Any) -> None:
            self.op = op
            super().__init__(op, *args, **kwargs)

        async def wait(self, limit: float, *args: Any) -> Any:
            if self.op != application.op:
                return await super().wait(limit, *args)
            await application.held.wait()
            return await super().wait(0.001, *args)

    return Call


def main(spec: dict[str, Any]) -> None:
    faulthandler.enable()  # the parent ends a process that does not exit with SIGABRT, which writes every thread's stack
    atexit.register(report, 'atexit')
    coalescing._REDIS_OP_TIMEOUT = LONG
    _coalescing._REDIS_LEASE = coalescing._REDIS_LEASE = coalescing._REAP_AFTER = _coalescing._GEN_TTL = LONG
    if spec['unknown_script']:  # one that no server holds, so that the first EVALSHA of it answers NOSCRIPT
        script = _coalescing._SCRIPTS[spec['op']] + b'\n-- ' + uuid.uuid4().hex.encode()
        _coalescing._SCRIPTS[spec['op']], _coalescing._SHAS[spec['op']] = script, hashlib.sha1(script).hexdigest()
        report('script', sha=_coalescing._SHAS[spec['op']])
    elif spec['client'] != 'fakeredis':
        redis.Redis.from_url(spec['url'], socket_timeout=LONG).script_load(_coalescing._SCRIPTS[spec['op']])
    application = Application(spec)
    if spec['op'] != 'release':
        coalescing._RedisCall = given_up_on_once_held(application)
    if spec['loop'] == 'main-thread':
        application.run()
    elif spec['loop'] == 'daemon-thread':
        threading.Thread(target=application.run, daemon=True).start()
        application.held_in_thread.wait()
        report('main thread ends')
    else:
        main_thread = threading.main_thread()
        threading.Thread(target=lambda: (main_thread.join(), application.run()), daemon=False).start()


if __name__ == '__main__':
    main(json.loads(sys.argv[1]))
