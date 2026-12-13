"""coalesce: what a type checker infers for decorated endpoints, the key functions it accepts, and what it reports."""

# pyright: strict, reportUnnecessaryTypeIgnoreComment=true

from collections.abc import Awaitable, Coroutine
from typing import Any

from fastapi import FastAPI, Request, Response
from idemptx import CoalesceKeyFunc, coalesce, idempotent
from idemptx.backend import InMemoryBackend
from typing_extensions import assert_type

app = FastAPI()
backend = InMemoryBackend()


def report_query(request: Request) -> str | None:
    return request.query_params.get('period')


async def async_report_query(request: Request) -> str | None:
    return report_query(request)


def deferred_report_query(request: Request) -> Awaitable[str | None]:
    return async_report_query(request)


def always_the_same(request: Request) -> str:
    return 'all'


def tenant_scope(request: Request) -> str:
    return f'tenant-v1:{request.headers["x-tenant"]}'


# Each of these is a CoalesceKeyFunc.
key_funcs: list[CoalesceKeyFunc] = [
    report_query,
    async_report_query,
    deferred_report_query,
    always_the_same,
    lambda request: None,
]


@app.get('/reports/{report_id}')
@coalesce()
async def get_report(report_id: int, request: Request) -> dict[str, int]:
    return {'id': report_id}


@app.get('/sync-reports/{report_id}')
@coalesce(
    key_scope=tenant_scope,
    key_func=report_query,
    ignore_headers=('traceparent',),
    share_status_codes={200, 503},
    wait_timeout=2.5,
    max_in_flight=None,
    max_response_bytes=65_536,
)
def get_report_sync(report_id: int, request: Request) -> dict[str, int]:
    return {'id': report_id}


@app.get('/public-reports')
@coalesce(public=True, key_func=async_report_query, wait_timeout=1, max_in_flight=64)
async def get_public_report(request: Request) -> dict[str, bool]:
    return {'ok': True}


@app.get('/stacked-reports')
@idempotent(backend, required=False)
@coalesce(key_func=deferred_report_query)
async def get_stacked_report(request: Request) -> dict[str, bool]:
    return {'ok': True}


async def call_directly(request: Request) -> None:
    # Whatever the endpoint is, async def or plain def, the decorated function keeps its parameters and returns a
    # coroutine of the Response.
    pending = get_report(1, request)
    _ = assert_type(pending, Coroutine[Any, Any, Response])
    assert_type(await pending, Response)
    assert_type(await get_report_sync(1, request), Response)
    assert_type(await get_public_report(request), Response)
    assert_type(await get_stacked_report(request), Any)  # @idempotent(required=False) above it
    await get_report('one', request)  # type: ignore[arg-type]
    await get_report_sync(report_id=1)  # type: ignore[call-arg]


def key_returning_int(request: Request) -> int:
    return 1


def key_without_parameters() -> str:
    return 'all'


def scope_that_may_return_none(request: Request) -> str | None:
    return None


def misuse() -> None:
    # At runtime, each of these raises TypeError when the decorator is applied, or makes requests fail with a 500. The
    # type checker reports them before that.
    coalesce(key_func=key_returning_int)  # type: ignore[arg-type]
    coalesce(key_func=key_without_parameters)  # type: ignore[arg-type]
    coalesce(key_scope=scope_that_may_return_none)  # type: ignore[arg-type]
    coalesce(ignore_headers=1)  # type: ignore[arg-type]
    coalesce(wait_timeout='1')  # type: ignore[arg-type]
    coalesce(max_in_flight='8')  # type: ignore[arg-type]
    coalesce(max_response_bytes=None)  # type: ignore[arg-type]
    coalesce(share_status_codes=200)  # type: ignore[arg-type]
    # Every option is keyword-only.
    coalesce(tenant_scope)  # type: ignore[call-arg]
