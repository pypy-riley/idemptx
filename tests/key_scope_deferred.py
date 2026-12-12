"""
key_scope functions from a module without `from __future__ import annotations`, for Python 3.14+, where annotations are
evaluated only when something asks for them (PEP 649, PEP 749): a name in them that cannot be resolved raises NameError
then, from inspect.signature() too unless it is told not to evaluate them. idemptx must still read each parameter's
default and annotation. Import this module on Python 3.14+ only: earlier versions evaluate annotations when a function
is defined, so importing it there raises NameError.

Names ending in _ONLY_FOR_TYPE_CHECKING are never defined, as with names imported under `if TYPE_CHECKING:`.
"""

from typing import Annotated

from fastapi import Depends, Header, Request


def header_default_with_unresolvable_return(
    request: Request, x_tenant: str = Header()
) -> RETURN_TYPE_ONLY_FOR_TYPE_CHECKING:  # noqa: F821
    return f'tenant-v1:{x_tenant}'


def annotated_header_with_unresolvable_return(
    request: Request, x_tenant: Annotated[str, Header()] = ''
) -> RETURN_TYPE_ONLY_FOR_TYPE_CHECKING:  # noqa: F821
    return f'tenant-v1:{x_tenant}'


def annotated_header_of_unresolvable_type(
    request: Request,
    x_tenant: Annotated[TENANT_ONLY_FOR_TYPE_CHECKING, Header()] = '',  # noqa: F821
) -> str:
    return f'tenant-v1:{x_tenant}'


def annotated_depends_on_unresolvable_function(
    request: Request,
    user: Annotated[str, Depends(IDENTITY_ONLY_FOR_TYPE_CHECKING)] = '',  # noqa: F821
) -> str:
    return f'user-v1:{user}'


def annotated_with_unresolvable_metadata(
    request: Request,
    user: Annotated[str, MARKER_ONLY_FOR_TYPE_CHECKING()] = '',  # noqa: F821
) -> str:
    return f'user-v1:{user}'


def unresolvable_subscript_with_header(
    request: Request,
    user: ANNOTATED_ONLY_FOR_TYPE_CHECKING[str, Header()] = '',  # noqa: F821
) -> str:
    # Perhaps Annotated, imported only for type checking: Header() is a marker either way.
    return f'user-v1:{user}'


def unresolvable_subscript_with_unresolvable_call(
    request: Request,
    user: ANNOTATED_ONLY_FOR_TYPE_CHECKING[str, MARKER_ONLY_FOR_TYPE_CHECKING()] = '',  # noqa: F821
) -> str:
    return f'user-v1:{user}'


def unresolvable_annotations_without_markers(
    request: Request,
    prefix: PREFIX_ONLY_FOR_TYPE_CHECKING = 'user-v1',  # noqa: F821
    names: LIST_ONLY_FOR_TYPE_CHECKING[str] = (),  # noqa: F821
    note: Annotated[NOTE_ONLY_FOR_TYPE_CHECKING, 'documentation'] = '',  # noqa: F821
    mapping: MAPPING_ONLY_FOR_TYPE_CHECKING[str, int] | None = None,  # noqa: F821
    pairs: MAPPING_ONLY_FOR_TYPE_CHECKING[str, VALUE_ONLY_FOR_TYPE_CHECKING] | None = None,  # noqa: F821
    options: dict[str, OPTION_ONLY_FOR_TYPE_CHECKING] | None = None,  # noqa: F821
) -> RETURN_TYPE_ONLY_FOR_TYPE_CHECKING:  # noqa: F821
    return f'{prefix}:{request.headers["x-user"]}'


SCOPES_WITH_MARKERS = {
    'header-default-with-unresolvable-return': header_default_with_unresolvable_return,
    'annotated-header-with-unresolvable-return': annotated_header_with_unresolvable_return,
    'annotated-header-of-unresolvable-type': annotated_header_of_unresolvable_type,
    'annotated-depends-on-unresolvable-function': annotated_depends_on_unresolvable_function,
    'unresolvable-subscript-with-header': unresolvable_subscript_with_header,
}

SCOPES_WITH_UNRESOLVED_ANNOTATED = {
    'unresolvable-metadata': annotated_with_unresolvable_metadata,
    'unresolvable-subscript-with-unresolvable-call': unresolvable_subscript_with_unresolvable_call,
}
