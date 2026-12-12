"""
idemptx - FastAPI Idempotency Decorator

Exposes:
- `idempotent`: The main decorator to apply to your FastAPI routes.
- Exception hierarchy for idempotency-related errors, each carrying an HTTP status code.
- `install_exception_handlers`: Registers JSON error responses for those exceptions on your app.
- `__version__`: The installed version of idemptx, read from its package metadata.
"""

from importlib import metadata as _metadata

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

try:
    __version__: str = _metadata.version('idemptx')
except _metadata.PackageNotFoundError:
    # Imported without its metadata, e.g. from a source tree on sys.path or a frozen app that left it out.
    __version__ = '0+unknown'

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
