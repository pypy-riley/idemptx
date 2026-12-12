"""
idemptx - FastAPI Idempotency Decorator

Exposes:
- `idempotent`: The main decorator to apply to your FastAPI routes.
- Exception hierarchy for idempotency-related errors, each carrying an HTTP status code.
- `install_exception_handlers`: Registers JSON error responses for those exceptions on your app.
"""

from .decorator import idempotent
from .exceptions import (
    ConflictRequestException,
    IdempotencyConflictException,
    IdempotencyException,
    MissingKeyException,
    RequestInProgressException,
    idempotency_exception_handler,
    install_exception_handlers,
)

__all__ = [
    'idempotent',
    'IdempotencyException',
    'MissingKeyException',
    'IdempotencyConflictException',
    'ConflictRequestException',
    'RequestInProgressException',
    'idempotency_exception_handler',
    'install_exception_handlers',
]
