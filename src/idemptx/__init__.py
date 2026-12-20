"""
idemptx - Idempotency keys and request coalescing for FastAPI

Exposes:
- `idempotent`: The main decorator to apply to your FastAPI routes.
- `KeyScope`: The type of its `key_scope` option, a function that returns the scope of a request's key.
- `coalesce`: A decorator that lets concurrent identical GET and HEAD requests without an Idempotency-Key share one run
  of the endpoint.
- `CoalesceKeyFunc`: The type of its `key_func` option, a function that returns what stands for a request's query.
- Exception hierarchy for idempotency-related errors, each carrying an HTTP status code.
- `install_exception_handlers`: Registers JSON error responses for those exceptions on your app.
- `__version__`: The installed version of idemptx, read from its package metadata.
"""

from importlib import metadata as _metadata

from .coalescing import CoalesceKeyFunc, coalesce
from .decorator import KeyScope, idempotent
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
    'KeyScope',
    'coalesce',
    'CoalesceKeyFunc',
    'IdempotencyException',
    'MissingKeyException',
    'IdempotencyConflictException',
    'ConflictRequestException',
    'RequestInProgressException',
    'idempotency_exception_handler',
    'install_exception_handlers',
]
