"""key_scope: the functions a type checker accepts as a scope, and the ones it reports."""

# pyright: strict, reportUnnecessaryTypeIgnoreComment=true

from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from functools import partial
from typing import Any

from fastapi import Depends, FastAPI, Request, Response
from idemptx import KeyScope, idempotent
from idemptx.backend import InMemoryBackend
from typing_extensions import assert_type

app = FastAPI()
backend = InMemoryBackend()


@dataclass(frozen=True)
class User:
    id: str


def current_user(request: Request) -> User:
    user = User(request.headers['x-user'])
    request.state.user = user
    return user


def user_scope(request: Request) -> str:
    # request.state is untyped: narrow what it holds before using it.
    user: object = request.state.user
    if not isinstance(user, User):
        raise LookupError('no authenticated user')
    return f'user-v1:{user.id}'


async def async_user_scope(request: Request) -> str:
    return user_scope(request)


def deferred_user_scope(request: Request) -> Awaitable[str]:
    return async_user_scope(request)


def prefixed_scope(prefix: str, request: Request) -> str:
    return prefix + user_scope(request)


class TenantScope:
    def __init__(self, version: str) -> None:
        self.version = version

    def __call__(self, request: Request) -> str:
        return f'tenant-{self.version}:{request.headers["x-tenant"]}'


# Each of these is a KeyScope.
scopes: list[KeyScope] = [
    user_scope,
    async_user_scope,
    deferred_user_scope,
    partial(prefixed_scope, 'v2-'),
    TenantScope('v1'),
    lambda request: f'user-v1:{request.state.user.id}',
]


@app.post('/payments')
@idempotent(backend, key_scope=user_scope)
async def create_payment(request: Request, user: User = Depends(current_user)) -> dict[str, str]:
    return {'paid_by': user.id}


@app.post('/sync-payments')
@idempotent(backend, 86400, key_scope=async_user_scope)
def create_payment_sync(request: Request, user: User = Depends(current_user)) -> dict[str, str]:
    return {'paid_by': user.id}


@app.post('/tenant-payments')
@idempotent(storage_backend=backend, signature_headers=('cookie',), key_scope=TenantScope('v1'))
async def create_tenant_payment(request: Request) -> dict[str, bool]:
    return {'ok': True}


@app.post('/optional')
@idempotent(backend, required=False, key_scope=lambda request: f'user-v1:{request.state.user.id}')
async def create_optional(request: Request) -> dict[str, bool]:
    return {'ok': True}


@app.post('/unscoped')
@idempotent(backend, key_scope=None)
async def create_unscoped(request: Request) -> dict[str, bool]:
    return {'ok': True}


def scope_from_settings(scope: KeyScope | None) -> None:
    @idempotent(backend, key_scope=scope)
    async def endpoint(request: Request) -> dict[str, bool]:
        return {'ok': True}

    app.add_api_route('/configured', endpoint, methods=['POST'])


async def call_directly(request: Request) -> None:
    # key_scope changes nothing in the decorated function's type: a Response, or Any with required=False.
    pending = create_payment(request, User('u-1'))
    _ = assert_type(pending, Coroutine[Any, Any, Response])
    assert_type(await create_payment_sync(request, User('u-1')), Response)
    assert_type(await create_optional(request), Any)
    assert_type(await create_unscoped(request), Response)


def scope_with_two_parameters(request: Request, tenant: str) -> str:
    return tenant


def scope_that_may_return_none(request: Request) -> str | None:
    return None


def scope_returning_int(request: Request) -> int:
    return 1


def scope_without_parameters() -> str:
    return 'global'


async def async_scope_returning_bytes(request: Request) -> bytes:
    return b'user'


def misuse() -> None:
    # At runtime, each of these raises TypeError when the decorator is applied, or makes requests with an
    # Idempotency-Key fail with a 500. The type checker reports them before that.
    idempotent(backend, key_scope=scope_with_two_parameters)  # type: ignore[arg-type]
    idempotent(backend, key_scope=scope_that_may_return_none)  # type: ignore[arg-type]
    idempotent(backend, key_scope=scope_returning_int)  # type: ignore[arg-type]
    idempotent(backend, key_scope=scope_without_parameters)  # type: ignore[arg-type]
    idempotent(backend, key_scope=async_scope_returning_bytes)  # type: ignore[arg-type]
    idempotent(backend, key_scope='user-v1:42')  # type: ignore[call-overload]
    idempotent(backend, key_scope=User)  # type: ignore[arg-type]
    # key_scope is keyword-only: a tenth positional argument is refused.
    idempotent(backend, 3600, True, 0, True, (), range(100, 500), 30, 'hold_lock', user_scope)  # type: ignore[call-overload]
    # Not caught by type checkers, since FastAPI types Depends(...) as Any: idempotent raises TypeError for it.
    idempotent(backend, key_scope=Depends(user_scope))


def as_callable(scope: KeyScope) -> Callable[[Request], str | Awaitable[str]]:
    return scope
