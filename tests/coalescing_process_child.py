"""
A process of the tests of @coalesce across real processes (tests/test_coalescing_processes.py): an app of its own, on
an event loop and an AsyncRedisBackend of its own, which sends itself the requests that the parent asks for, through
httpx's ASGITransport, and reports to the parent what happens, through a pipe. Started with the 'spawn' method, it
imports only what it needs.

Its endpoints count their runs with INCR in Redis, report that they started, and wait until the parent says 'release'.
(Not a multiprocessing Event: setting one waits for each process that waits for it, and a killed one never wakes.)
"""

import asyncio
import sys
from multiprocessing.connection import Connection
from typing import Any

import anyio.to_thread
import httpx
import redis.asyncio
from fastapi import FastAPI, Request
from idemptx import coalesce, coalescing, idempotent
from idemptx.backend import AsyncRedisBackend, _coalescing

from tests.redis_compat import aclose_client


def serve(spec: dict[str, Any], commands: Connection, reports: Connection) -> None:
    asyncio.run(_serve(spec, commands, reports))


async def _serve(spec: dict[str, Any], commands: Connection, reports: Connection) -> None:
    index = spec['index']
    released = asyncio.Event()
    coalescing._REDIS_OP_TIMEOUT = spec['op_timeout']  # a loaded machine must not open the breaker
    if spec.get('lease'):
        _coalescing._REDIS_LEASE = coalescing._REDIS_LEASE = coalescing._REAP_AFTER = spec['lease']
    pool = redis.asyncio.BlockingConnectionPool.from_url(
        spec['url'], max_connections=spec['connections'], timeout=spec['pool_timeout'], socket_timeout=spec['timeout']
    )
    client = redis.asyncio.Redis(connection_pool=pool)
    backend = AsyncRedisBackend(client, prefix=spec['prefix'])
    runs = spec['prefix'] + 'runs'
    app = FastAPI()

    @app.get('/r')
    @coalesce(storage_backend=backend, namespace='tests')
    async def coalesced(request: Request) -> dict[str, int]:
        reports.send(('started', index, await client.incr(runs)))
        await released.wait()
        return {'ran': index}

    @app.get('/k')
    @idempotent(backend, lock_ttl=spec['lock_ttl'])
    async def keyed(request: Request) -> dict[str, int]:
        reports.send(('keyed', index))
        await released.wait()
        return {'ran': index}

    _report_what_redis_answers(coalesced, spec['requests'], index, reports)
    reports.send(('ready', index, hash('idemptx'), sys.flags.hash_randomization))
    batches: set[asyncio.Task[None]] = set()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as http:
        while True:
            command = await anyio.to_thread.run_sync(commands.recv)
            if command[0] == 'stop':
                break
            if command[0] == 'release':
                released.set()
                continue
            batch = asyncio.ensure_future(_send(http, reports, index, *command[1:]))
            batches.add(batch)
            batch.add_done_callback(batches.discard)
        await asyncio.gather(*batches)
    await aclose_client(client)
    await pool.disconnect()


async def _send(
    http: httpx.AsyncClient, reports: Connection, index: int, path: str, count: int, headers: dict[str, str]
) -> None:
    responses = await asyncio.gather(*(http.get(path, headers=headers) for _ in range(count)))
    found = [(r.status_code, r.json(), r.headers.get('x-idempotency-status')) for r in responses]
    reports.send(('done', index, path, found))


def _report_what_redis_answers(wrapper: Any, requests: int, index: int, reports: Connection) -> None:
    """
    Reports each CLAIM's reply, and, once, a pending POLL sent once every request of the batch had joined: the poll
    that confirms the last of them.
    """
    hooks = wrapper.__idemptx_coalesce__.hooks
    state = {'joined': 0, 'after_all': False, 'confirmed': False}

    def on_join(req: Any) -> None:
        state['joined'] += 1
        if state['joined'] == requests - 1:  # all but the one that drives
            reports.send(('joined', index))

    async def before_redis(op: str) -> None:
        if op == 'poll':
            state['after_all'] = state['joined'] == requests - 1

    def after_redis(op: str, reply: Any) -> None:
        if op == 'claim':
            reports.send(('claim', index, reply.kind))
        elif op == 'poll' and reply.kind == 'pending' and state['after_all'] and not state['confirmed']:
            state['confirmed'] = True
            reports.send(('confirmed', index))

    hooks.on_join, hooks.before_redis, hooks.after_redis = on_join, before_redis, after_redis
