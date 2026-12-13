"""
key_scope functions from a module without `from __future__ import annotations`, for Python 3.14+, where annotations are
evaluated only when something asks for them (PEP 649, PEP 749): a name in them that cannot be resolved raises NameError
then, from inspect.signature() too. idemptx never evaluates them to check key_scope: a function with a parameter besides
the Request must be refused whatever its annotations say, and one that takes the Request alone must be accepted. Import
this module on Python 3.14+ only: earlier versions evaluate annotations when a function is defined, so importing it
there raises NameError.

The annotations of the functions named counted_* count each time they are evaluated, in ANNOTATIONS_EVALUATED.

Names ending in _ONLY_FOR_TYPE_CHECKING are never defined, as with names imported under `if TYPE_CHECKING:`.
"""

from functools import partial, wraps
from typing import TYPE_CHECKING, Annotated, Union

from fastapi import Depends, Header, Request

if TYPE_CHECKING:
    from typing import Annotated as AnnotatedForTypeChecking


def current_user() -> str:
    return 'user'


AliasHeader = Annotated[str, Header()]
AliasDepends = Annotated[str, Depends(current_user)]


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
    return f'user-v1:{user}'


def unresolvable_or_annotated_header(
    request: Request,
    x_tenant: UNKNOWN_ONLY_FOR_TYPE_CHECKING | Annotated[str, Header()] = '',  # noqa: F821
) -> str:
    return f'tenant-v1:{x_tenant}'


def annotated_header_in_unresolvable_generic(
    request: Request,
    x_tenant: GENERIC_ONLY_FOR_TYPE_CHECKING[Annotated[str, Header()]] = '',  # noqa: F821
) -> str:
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


def annotated_for_type_checking_with_header(
    request: Request,
    x_tenant: AnnotatedForTypeChecking[str, Header()] = '',
) -> str:
    return f'tenant-v1:{x_tenant}'


def unresolvable_annotations_without_markers(
    request: Request,
    prefix: PREFIX_ONLY_FOR_TYPE_CHECKING = 'user-v1',  # noqa: F821
    mapping: MAPPING_ONLY_FOR_TYPE_CHECKING[str, int] | None = None,  # noqa: F821
    options: dict[str, OPTION_ONLY_FOR_TYPE_CHECKING] | None = None,  # noqa: F821
) -> RETURN_TYPE_ONLY_FOR_TYPE_CHECKING:  # noqa: F821
    return f'{prefix}:{request.headers["x-user"]}'


def request_with_unresolvable_annotations(
    request: REQUEST_ONLY_FOR_TYPE_CHECKING,  # noqa: F821
) -> RETURN_ONLY_FOR_TYPE_CHECKING:  # noqa: F821
    return f'user-v1:{request.headers["x-user"]}'


def request_annotated_for_type_checking(
    request: AnnotatedForTypeChecking[Request, 'the request'],
) -> str:
    return f'user-v1:{request.headers["x-user"]}'


SCOPES_WITH_OTHER_PARAMETERS = {
    'header-default-with-unresolvable-return': header_default_with_unresolvable_return,
    'annotated-header-with-unresolvable-return': annotated_header_with_unresolvable_return,
    'annotated-header-of-unresolvable-type': annotated_header_of_unresolvable_type,
    'annotated-depends-on-unresolvable-function': annotated_depends_on_unresolvable_function,
    'unresolvable-metadata': annotated_with_unresolvable_metadata,
    'unresolvable-subscript-with-header': unresolvable_subscript_with_header,
    'unresolvable-or-annotated-header': unresolvable_or_annotated_header,
    'annotated-header-in-unresolvable-generic': annotated_header_in_unresolvable_generic,
    'alias-header-or-unresolvable': alias_header_or_unresolvable,
    'alias-depends-or-unresolvable': alias_depends_or_unresolvable,
    'alias-header-in-typing-union': alias_header_in_typing_union,
    'alias-header-annotated-again': alias_header_annotated_again,
    'annotated-for-type-checking-with-header': annotated_for_type_checking_with_header,
    'unresolvable-annotations-without-markers': unresolvable_annotations_without_markers,
}

SCOPES_TAKING_THE_REQUEST_ALONE = {
    'request-with-unresolvable-annotations': request_with_unresolvable_annotations,
    'request-annotated-for-type-checking': request_annotated_for_type_checking,
}


# How many times an annotation of the functions below was evaluated: each of them calls counted().
ANNOTATIONS_EVALUATED = 0


def counted(value: object) -> object:
    global ANNOTATIONS_EVALUATED
    ANNOTATIONS_EVALUATED += 1
    return value


def counted_request_alone(request: counted(Request)) -> counted(str):
    return f'user-v1:{request.headers["x-user"]}'


def counted_with_other_parameter(request: counted(Request), x_tenant: counted(str) = '') -> counted(str):
    return f'tenant-v1:{x_tenant}'


@wraps(counted_request_alone)
def counted_wrapper(*args: counted(object), **kwargs: counted(object)) -> counted(str):
    return counted_request_alone(*args, **kwargs)


@wraps(counted_with_other_parameter)
def counted_wrapper_of_other_parameter(*args: counted(object), **kwargs: counted(object)) -> counted(str):
    return counted_with_other_parameter(*args, **kwargs)


class CountedCall:
    def __call__(self, request: counted(Request)) -> counted(str):
        return counted_request_alone(request)


class CountedCallWithOtherParameter:
    def __call__(self, request: counted(Request), x_tenant: counted(str) = '') -> counted(str):
        return f'tenant-v1:{x_tenant}'


COUNTED_SCOPES_TAKING_THE_REQUEST_ALONE = {
    'function': counted_request_alone,
    'wrapper': counted_wrapper,
    'callable-object': CountedCall(),
    'bound-method': CountedCall().__call__,
    'keyword-partial': partial(counted_with_other_parameter, x_tenant='acme'),
}

COUNTED_SCOPES_WITH_OTHER_PARAMETERS = {
    'function': counted_with_other_parameter,
    'wrapper': counted_wrapper_of_other_parameter,
    'callable-object': CountedCallWithOtherParameter(),
    'partial': partial(counted_with_other_parameter),
}
