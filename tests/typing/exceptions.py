"""The exceptions, their attributes and handlers."""

# pyright: strict, reportUnnecessaryTypeIgnoreComment=true

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from idemptx import (
    ConflictRequestException,
    IdempotencyConflictException,
    IdempotencyException,
    MissingKeyException,
    RequestInProgressException,
    idempotency_exception_handler,
    install_exception_handlers,
)
from typing_extensions import assert_type

app = FastAPI()
install_exception_handlers(app)


class OrderConflict(ConflictRequestException):
    def __init__(self, message: str, order_id: int) -> None:
        super().__init__(message)
        self.order_id = order_id


async def conflict_as_409(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, ConflictRequestException)
    return JSONResponse(status_code=409, content={'detail': exc.detail})


app.add_exception_handler(ConflictRequestException, conflict_as_409)


def configure_retry_after() -> None:
    # Never called: it would change Retry-After for every test that runs after the import of this module.
    RequestInProgressException.default_retry_after = 2


def attributes(exc: IdempotencyException, in_progress: RequestInProgressException) -> None:
    assert_type(exc.status_code, int)
    assert_type(exc.default_detail, str)
    assert_type(exc.detail, str)
    assert_type(exc.headers, dict[str, str])
    assert_type(in_progress.retry_after, int)
    assert_type(RequestInProgressException.default_retry_after, int)
    conflict: IdempotencyConflictException = OrderConflict('differs', 42)
    missing: IdempotencyException = MissingKeyException()
    _ = (conflict, missing, ConflictRequestException(None), RequestInProgressException('busy', retry_after=3))


async def reuse_handler(request: Request, exc: IdempotencyException) -> None:
    assert_type(await idempotency_exception_handler(request, exc), JSONResponse)


def constructor_misuse() -> None:
    RequestInProgressException('busy', 5)  # type: ignore[call-arg]
    ConflictRequestException('Payload differs', 42)  # type: ignore[call-arg]
