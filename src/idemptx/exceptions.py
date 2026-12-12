from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.applications import Starlette


class IdempotencyException(Exception):
    """
    Base exception class for all idempotency-related errors.

    Every subclass carries the HTTP ``status_code`` it should be answered with, a human-readable
    ``detail`` and optional response ``headers``. ``install_exception_handlers`` turns them into
    JSON responses of the form ``{"detail": "..."}``, the same shape FastAPI uses for ``HTTPException``.
    """

    status_code: int = 500
    default_detail: str = 'Idempotency error.'
    detail: str

    def __init__(self, detail: str | None = None) -> None:
        self.detail = self.default_detail if detail is None else detail
        super().__init__(self.detail)

    @property
    def headers(self) -> dict[str, str]:
        """Extra response headers to send along with the error."""
        return {}


class MissingKeyException(IdempotencyException):
    """Raised when the Idempotency-Key header is missing but required (400 Bad Request)."""

    status_code = 400
    default_detail = 'Missing Idempotency-Key'


class IdempotencyConflictException(IdempotencyException):
    """Base class for idempotency conflicts, such as mismatched requests or in-progress operations (409 Conflict)."""

    status_code = 409
    default_detail = 'Idempotency-Key conflict.'


class ConflictRequestException(IdempotencyConflictException):
    """
    Raised when the same Idempotency-Key is used with different request content (422 Unprocessable Content).

    The status code follows the IETF draft "The Idempotency-Key HTTP Header Field"
    (draft-ietf-httpapi-idempotency-key-header): reusing a key with a different payload is a 422.
    """

    status_code = 422
    default_detail = 'Request payload does not match previous Idempotency-Key usage.'


class RequestInProgressException(IdempotencyConflictException):
    """
    Raised when the same Idempotency-Key is currently being processed by another request (409 Conflict).

    The response carries a ``Retry-After`` header (in seconds) telling the client when to retry.
    Change ``RequestInProgressException.default_retry_after`` to adjust the default.
    """

    status_code = 409
    default_detail = 'Request is being processed. Try again later.'
    default_retry_after: int = 1
    retry_after: int

    def __init__(self, detail: str | None = None, *, retry_after: int | None = None) -> None:
        super().__init__(detail)
        self.retry_after = self.default_retry_after if retry_after is None else retry_after

    @property
    def headers(self) -> dict[str, str]:
        return {'Retry-After': str(self.retry_after)}


async def idempotency_exception_handler(request: Request, exc: IdempotencyException) -> JSONResponse:
    """Render an ``IdempotencyException`` as ``{"detail": ...}`` with its status code and headers."""
    return JSONResponse(status_code=exc.status_code, content={'detail': exc.detail}, headers=exc.headers)


def install_exception_handlers(app: Starlette) -> None:
    """
    Register ``idempotency_exception_handler`` for every ``IdempotencyException`` on ``app``.

    Without it, the exceptions raised by ``@idempotent`` reach the server as unhandled errors and the
    client gets a 500. A handler you register yourself for a specific subclass (for example
    ``MissingKeyException``) still takes precedence, because Starlette picks the most specific match.
    """
    app.add_exception_handler(IdempotencyException, idempotency_exception_handler)
