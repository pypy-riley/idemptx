"""
key_scope functions whose parameters carry FastAPI markers in Annotated[...], from a module with postponed evaluation of
annotations (PEP 563): every annotation is a string here, which idemptx must resolve to find the markers.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, Request, Security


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


SCOPES_WITH_MARKERS = {
    'annotated-depends': annotated_depends,
    'annotated-security': annotated_security,
    'annotated-header': annotated_header,
}
