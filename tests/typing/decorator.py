"""@idempotent on the endpoints FastAPI apps write: async and plain def, with Request, Response and dependencies."""

# pyright: strict, reportUnnecessaryTypeIgnoreComment=true

from collections.abc import Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from idemptx import idempotent
from idemptx.backend import InMemoryBackend
from pydantic import BaseModel
from typing_extensions import assert_type

app = FastAPI()
router = APIRouter()
backend = InMemoryBackend()


class Order(BaseModel):
    order_id: str
    amount: int


def get_tenant(request: Request) -> str:
    return request.headers.get('x-tenant', 'default')


@app.post('/orders')
@idempotent(storage_backend=backend)
async def create_order(request: Request, order: Order) -> Order:
    return order


@app.post('/sync-orders')
@idempotent(storage_backend=backend)
def create_order_sync(request: Request, order: Order) -> Order:
    return order


@app.post('/receipts', response_model=Order, status_code=201)
@idempotent(
    storage_backend=backend,
    key_ttl=60,
    required=True,
    wait_timeout=3.0,
    validate_signature=True,
    signature_headers=('authorization', 'cookie', 'x-api-key'),
    cache_status_codes=range(200, 500),
    lock_ttl=30,
    on_cache_error='release_lock',
)
async def create_receipt(req: Request, response: Response, background_tasks: BackgroundTasks) -> JSONResponse:
    response.headers['X-Receipt'] = 'yes'
    return JSONResponse({'order_id': 'o-1', 'amount': 1}, status_code=201)


@router.post('/tenants/{tenant_id}/orders')
@idempotent(backend, 60)
async def create_tenant_order(
    tenant_id: str,
    request: Request,
    order: Order,
    tenant: Annotated[str, Depends(get_tenant)],
    source: str = Depends(get_tenant),
    limit: int = 10,
) -> dict[str, str]:
    return {'tenant': tenant, 'order_id': order.order_id}


@app.post('/optional')
@idempotent(storage_backend=backend, required=False)
def create_optional(request: Request) -> dict[str, bool]:
    return {'ok': True}


def maybe_required(required: bool) -> None:
    @idempotent(storage_backend=backend, required=required)
    async def endpoint(request: Request) -> dict[str, bool]:
        return {'ok': True}

    app.add_api_route('/maybe', endpoint, methods=['POST'])


app.include_router(router)


async def call_directly(request: Request, order: Order) -> None:
    # With required=True, the default, the decorated function returns the Response sent to the client, for an async
    # endpoint and a plain def endpoint alike, and takes the endpoint's own parameters.
    pending = create_order(request, order)
    _ = assert_type(pending, Coroutine[Any, Any, Response])
    assert_type(await pending, Response)
    assert_type(await create_order(request=request, order=order), Response)
    pending_sync = create_order_sync(request, order)
    _ = assert_type(pending_sync, Coroutine[Any, Any, Response])
    assert_type(await pending_sync, Response)
    assert_type(await create_receipt(request, Response(), BackgroundTasks()), Response)
    assert_type(await create_tenant_order('t-1', request, order, 'tenant', 'source'), Response)
    # With required=False, a request without an Idempotency-Key gets the endpoint's own return value.
    assert_type(await create_optional(request), Any)


async def misuse(request: Request, order: Order) -> None:
    # The decorated function returns a Response, not the endpoint's return value.
    _result: Order = await create_order(request, order)  # type: ignore[assignment]
    # A decorated plain def endpoint is a coroutine function: its result must be awaited.
    _amount: int = create_order_sync(request, order).amount  # type: ignore[attr-defined]
    # The endpoint's parameters are kept.
    await create_order(request)  # type: ignore[call-arg]
    await create_order(request, 'o-1')  # type: ignore[arg-type]


def invalid_options() -> None:
    idempotent(storage_backend=backend, on_cache_error='ignore')  # type: ignore[call-overload]
    idempotent(storage_backend=backend, key_ttl='60')  # type: ignore[call-overload]
    idempotent(storage_backend='redis')  # type: ignore[call-overload]
