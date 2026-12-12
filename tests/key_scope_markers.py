"""
key_scope functions from a module with postponed evaluation of annotations (PEP 563), where every annotation is a string
that idemptx never evaluates. A function with a parameter besides the Request must be refused whatever its annotations
say, FastAPI marker or not, however the marker is written: in Annotated[...], through an alias, beside a name that
cannot be resolved, under a name imported only for type checking. A function that takes the Request alone must be
accepted, whatever its annotations say.

Names ending in _ONLY_FOR_TYPE_CHECKING are never defined, as with names imported under `if TYPE_CHECKING:`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Union

from fastapi import Depends, Header, Request, Security
from pydantic import Field

if TYPE_CHECKING:
    from typing import Annotated as AnnotatedForTypeChecking


def current_user(request: Request) -> str:
    return 'user'


AliasHeader = Annotated[str, Header()]
AliasDepends = Annotated[str, Depends(current_user)]
AliasField = Annotated[str, Field()]
AliasDocumented = Annotated[str, 'not a FastAPI marker']
GLOBAL_HEADER = Header()


def annotated_depends(request: Request, user: Annotated[str, Depends(current_user)] = '') -> str:
    return f'user-v1:{user}'


def annotated_security(request: Request, user: Annotated[str, Security(current_user, scopes=['pay'])] = '') -> str:
    return f'user-v1:{user}'


def annotated_header(request: Request, *, x_tenant_id: Annotated[str, Header()] = '') -> str:
    return f'tenant-v1:{x_tenant_id}'


def annotated_depends_without_default(request: Request, user: Annotated[str, Depends(current_user)]) -> str:
    return f'user-v1:{user}'


def annotated_field(request: Request, user: Annotated[str, Field()] = '') -> str:
    return f'user-v1:{user}'


def annotated_header_with_unresolvable_return(
    request: Request, x_tenant: Annotated[str, Header()] = ''
) -> RETURN_TYPE_ONLY_FOR_TYPE_CHECKING:  # noqa: F821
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
    return f'user-v1:{user}'


def annotated_header_nested_in_union(request: Request, user: Annotated[str, Header()] | None = None) -> str:
    return f'user-v1:{user}'


def alias_header(request: Request, x_tenant: AliasHeader = '') -> str:
    return f'tenant-v1:{x_tenant}'


def alias_header_or_unresolvable(
    request: Request,
    x_tenant: AliasHeader | UNKNOWN_ONLY_FOR_TYPE_CHECKING = '',  # noqa: F821
) -> str:
    return f'tenant-v1:{x_tenant}'


def alias_depends_or_unresolvable(
    request: Request,
    user: AliasDepends | UNKNOWN_ONLY_FOR_TYPE_CHECKING = '',  # noqa: F821
) -> str:
    return f'user-v1:{user}'


def alias_field_or_unresolvable(
    request: Request,
    user: AliasField | UNKNOWN_ONLY_FOR_TYPE_CHECKING = '',  # noqa: F821
) -> str:
    return f'user-v1:{user}'


def alias_header_in_typing_union(
    request: Request,
    x_tenant: Union[AliasHeader, UNKNOWN_ONLY_FOR_TYPE_CHECKING] = '',  # noqa: F821, UP007
) -> str:
    return f'tenant-v1:{x_tenant}'


def alias_header_annotated_again(
    request: Request,
    x_tenant: Annotated[AliasHeader, 'documentation'] | UNKNOWN_ONLY_FOR_TYPE_CHECKING = '',  # noqa: F821
) -> str:
    return f'tenant-v1:{x_tenant}'


def alias_header_in_dict(
    request: Request,
    x_tenants: dict[UNKNOWN_ONLY_FOR_TYPE_CHECKING, AliasHeader] | None = None,  # noqa: F821
) -> str:
    return f'tenant-v1:{x_tenants}'


def alias_header_in_unresolvable_generic(
    request: Request,
    x_tenant: GENERIC_ONLY_FOR_TYPE_CHECKING[str, AliasHeader] = '',  # noqa: F821
) -> str:
    return f'tenant-v1:{x_tenant}'


def annotated_for_type_checking_with_global_header(
    request: Request, x_tenant: AnnotatedForTypeChecking[str, GLOBAL_HEADER] = ''
) -> str:
    return f'tenant-v1:{x_tenant}'


def make_annotated_for_type_checking_with_local_header():
    """Header() in a local variable, in an Annotated imported only for type checking: nothing can resolve it later."""
    local_header = Header()

    def scope(request: Request, x_tenant: AnnotatedForTypeChecking[str, local_header] = '') -> str:
        return f'tenant-v1:{x_tenant}'

    return scope


def annotated_plain_metadata(request: Request, prefix: Annotated[str, 'not a FastAPI marker'] = 'user-v1') -> str:
    return f'{prefix}:{request.headers["x-user"]}'


def unresolvable_annotations_without_markers(
    request: Request,
    prefix: PREFIX_ONLY_FOR_TYPE_CHECKING = 'user-v1',  # noqa: F821
    names: LIST_ONLY_FOR_TYPE_CHECKING[str] = (),  # noqa: F821
    note: AliasDocumented | UNKNOWN_ONLY_FOR_TYPE_CHECKING = '',  # noqa: F821
    mapping: MAPPING_ONLY_FOR_TYPE_CHECKING[str, int] | None = None,  # noqa: F821
    not_an_expression: 'not an expression ::' = None,  # noqa: F722
) -> RETURN_TYPE_ONLY_FOR_TYPE_CHECKING:  # noqa: F821
    return f'{prefix}:{request.headers["x-user"]}'


def request_with_unresolvable_annotations(
    request: REQUEST_ONLY_FOR_TYPE_CHECKING,  # noqa: F821
) -> RETURN_ONLY_FOR_TYPE_CHECKING:  # noqa: F821
    return f'user-v1:{request.headers["x-user"]}'


def request_annotated_for_type_checking(request: AnnotatedForTypeChecking[Request, 'the request']) -> str:
    return f'user-v1:{request.headers["x-user"]}'


def request_annotated_with_a_marker(request: Annotated[Request, Depends(current_user)]) -> str:
    # idemptx passes the Request to the only parameter: what its annotation says changes nothing.
    return f'user-v1:{request.headers["x-user"]}'


SCOPES_WITH_OTHER_PARAMETERS = {
    'annotated-depends': annotated_depends,
    'annotated-security': annotated_security,
    'annotated-header-keyword-only': annotated_header,
    'annotated-depends-without-default': annotated_depends_without_default,
    'annotated-field': annotated_field,
    'annotated-header-with-unresolvable-return': annotated_header_with_unresolvable_return,
    'annotated-header-beside-unresolvable-parameter': annotated_header_beside_unresolvable_parameter,
    'annotated-header-of-unresolvable-type': annotated_header_of_unresolvable_type,
    'local-dependency': make_scope_with_local_dependency(),
    'unresolvable-metadata': annotated_with_unresolvable_metadata,
    'unresolvable-subscript-with-header': unresolvable_subscript_with_header,
    'annotated-header-nested-in-union': annotated_header_nested_in_union,
    'alias-header': alias_header,
    'alias-header-or-unresolvable': alias_header_or_unresolvable,
    'alias-depends-or-unresolvable': alias_depends_or_unresolvable,
    'alias-field-or-unresolvable': alias_field_or_unresolvable,
    'alias-header-in-typing-union': alias_header_in_typing_union,
    'alias-header-annotated-again': alias_header_annotated_again,
    'alias-header-in-dict': alias_header_in_dict,
    'alias-header-in-unresolvable-generic': alias_header_in_unresolvable_generic,
    'annotated-for-type-checking-with-global-header': annotated_for_type_checking_with_global_header,
    'annotated-for-type-checking-with-local-header': make_annotated_for_type_checking_with_local_header(),
    'annotated-plain-metadata': annotated_plain_metadata,
    'unresolvable-annotations-without-markers': unresolvable_annotations_without_markers,
}

SCOPES_TAKING_THE_REQUEST_ALONE = {
    'request-with-unresolvable-annotations': request_with_unresolvable_annotations,
    'request-annotated-for-type-checking': request_annotated_for_type_checking,
    'request-annotated-with-a-marker': request_annotated_with_a_marker,
}
