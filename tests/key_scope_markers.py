"""
key_scope functions whose parameters carry FastAPI markers in Annotated[...], from a module with postponed evaluation of
annotations (PEP 563): every annotation is a string here, which idemptx must resolve to find the markers, one annotation
at a time, so that a name that cannot be resolved in one of them (or in the return annotation) hides nothing.

Names ending in _ONLY_FOR_TYPE_CHECKING are never defined, as with names imported under `if TYPE_CHECKING:`.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, Request, Security
from pydantic import Field


def current_user(request: Request) -> str:
    return 'user'


def annotated_depends(request: Request, user: Annotated[str, Depends(current_user)] = '') -> str:
    return f'user-v1:{user}'


def annotated_security(request: Request, user: Annotated[str, Security(current_user, scopes=['pay'])] = '') -> str:
    return f'user-v1:{user}'


def annotated_header(request: Request, *, x_tenant_id: Annotated[str, Header()] = '') -> str:
    return f'tenant-v1:{x_tenant_id}'


def annotated_depends_without_default(request: Request, user: Annotated[str, Depends(current_user)]) -> str:
    return f'user-v1:{user}'


def annotated_plain_metadata(request: Request, prefix: Annotated[str, 'not a FastAPI marker'] = 'user-v1') -> str:
    return f'{prefix}:{request.headers["x-user"]}'


def annotated_header_with_unresolvable_return(
    request: Request, x_tenant: Annotated[str, Header()] = ''
) -> RETURN_TYPE_ONLY_FOR_TYPE_CHECKING:  # noqa: F821
    # The return annotation cannot be resolved: that must not hide the marker of x_tenant.
    return f'tenant-v1:{x_tenant}'


def annotated_header_beside_unresolvable_parameter(
    request: Request,
    options: OPTIONS_ONLY_FOR_TYPE_CHECKING = None,  # noqa: F821
    x_tenant: Annotated[str, Header()] = '',
) -> str:
    return f'tenant-v1:{x_tenant}'


def annotated_header_of_unresolvable_type(
    request: Request,
    x_tenant: Annotated[TENANT_ONLY_FOR_TYPE_CHECKING, Header()] = '',  # noqa: F821
) -> str:
    return f'tenant-v1:{x_tenant}'


def annotated_field(request: Request, user: Annotated[str, Field()] = '') -> str:
    return f'user-v1:{user}'


def make_scope_with_local_dependency():
    """Depends(...) on a function defined in the enclosing function: the annotation cannot be resolved afterwards."""

    def identity() -> str:
        return 'user'

    def scope_with_local_dependency(request: Request, user: Annotated[str, Depends(identity)] = '') -> str:
        return f'user-v1:{user}'

    return scope_with_local_dependency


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


def annotated_header_nested_in_union(request: Request, user: Annotated[str, Header()] | None = None) -> str:
    return f'user-v1:{user}'


def unresolvable_annotations_without_markers(
    request: Request,
    prefix: PREFIX_ONLY_FOR_TYPE_CHECKING = 'user-v1',  # noqa: F821
    names: LIST_ONLY_FOR_TYPE_CHECKING[str] = (),  # noqa: F821
    note: Annotated[NOTE_ONLY_FOR_TYPE_CHECKING, 'documentation'] = '',  # noqa: F821
    mapping: MAPPING_ONLY_FOR_TYPE_CHECKING[str, int] | None = None,  # noqa: F821
    pairs: MAPPING_ONLY_FOR_TYPE_CHECKING[str, VALUE_ONLY_FOR_TYPE_CHECKING] | None = None,  # noqa: F821
    options: dict[str, OPTION_ONLY_FOR_TYPE_CHECKING] | None = None,  # noqa: F821
    not_an_expression: 'not an expression ::' = None,  # noqa: F722
) -> RETURN_TYPE_ONLY_FOR_TYPE_CHECKING:  # noqa: F821
    return f'{prefix}:{request.headers["x-user"]}'


SCOPES_WITH_MARKERS = {
    'annotated-depends': annotated_depends,
    'annotated-security': annotated_security,
    'annotated-header': annotated_header,
    'annotated-header-with-unresolvable-return': annotated_header_with_unresolvable_return,
    'annotated-header-beside-unresolvable-parameter': annotated_header_beside_unresolvable_parameter,
    'annotated-header-of-unresolvable-type': annotated_header_of_unresolvable_type,
    'annotated-field': annotated_field,
    'unresolvable-subscript-with-header': unresolvable_subscript_with_header,
    'annotated-header-nested-in-union': annotated_header_nested_in_union,
}

SCOPES_WITH_UNRESOLVED_ANNOTATED = {
    'local-dependency': make_scope_with_local_dependency(),
    'unresolvable-metadata': annotated_with_unresolvable_metadata,
    'unresolvable-subscript-with-unresolvable-call': unresolvable_subscript_with_unresolvable_call,
}
