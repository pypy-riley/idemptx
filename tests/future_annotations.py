"""
Endpoints from a module with postponed evaluation of annotations (PEP 563): every annotation is a string, and a
quoted one becomes a string holding a quoted string.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Request, Response


async def plain(request: Request, response: Response):
    response.status_code = 201
    response.headers['X-Endpoint'] = 'plain'
    return {'ok': True}


async def quoted(request: Request, response: 'Response'):  # noqa: UP037
    response.status_code = 201
    response.headers['X-Endpoint'] = 'quoted'
    return {'ok': True}


def sync_quoted(request: Request, response: 'Response'):  # noqa: UP037
    response.status_code = 201
    response.headers['X-Endpoint'] = 'sync-quoted'
    return {'ok': True}


async def annotated(request: Request, response: Annotated[Response, 'temporary']):
    response.status_code = 201
    response.headers['X-Endpoint'] = 'annotated'
    return {'ok': True}


ENDPOINTS = {
    'plain': plain,
    'quoted': quoted,
    'sync-quoted': sync_quoted,
    'annotated': annotated,
}
