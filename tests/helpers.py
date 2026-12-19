"""
Helpers for the tests of every part of idemptx: the time limit of a step, waits for a state to come about, what a
cancelled request ends with, and a client of an app.
"""

import asyncio
import inspect
import time
from collections.abc import Callable
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from idemptx import decorator as decorator_module

# Upper bound for any single wait in a test. Only reached when a test is broken; never part of normal timing.
STEP_TIMEOUT = 5


async def resolve(result: Any) -> Any:
    """`result`, awaited if it can be: what a method of a sync or an async client or backend returned."""
    if inspect.isawaitable(result):
        return await result
    return result


async def wait_for(event: asyncio.Event) -> None:
    await asyncio.wait_for(event.wait(), STEP_TIMEOUT)


async def wait_until(condition: Callable[[], object]) -> None:
    """Waits until `condition()` holds (a state change, not a duration), failing after STEP_TIMEOUT."""
    deadline = time.monotonic() + STEP_TIMEOUT
    while not condition():
        assert time.monotonic() < deadline, 'condition not reached'
        await asyncio.sleep(0.001)


async def ended(*tasks: 'asyncio.Future[Any]') -> None:
    """Waits until `tasks` are done, without cancelling one that takes too long (unlike asyncio.wait_for)."""
    await asyncio.wait(tasks, timeout=STEP_TIMEOUT)
    assert all(task.done() for task in tasks), 'a request never ended'


async def response_to(request: Any) -> Any:
    """
    The response to `request`, a coroutine, which runs in a task of its own, or a task, which must end within a step:
    what it returns, or raises.
    """
    task = asyncio.ensure_future(request)
    await ended(task)
    return task.result()


async def stopped(*tasks: 'asyncio.Future[Any]') -> None:
    """
    Cancels those of `tasks` that have not ended, as after a step that failed, and waits for a step at most for them to
    end, without failing: a task may swallow its cancellation.
    """
    left = [task for task in tasks if not task.done()]
    for task in left:
        task.cancel()
    if left:
        await asyncio.wait(left, timeout=STEP_TIMEOUT)


async def wait_for_abandoned_tasks() -> None:
    """Waits until the tasks that requests stopped waiting for have finished, and checks that none is left."""
    if decorator_module._abandoned_tasks:
        await asyncio.wait(set(decorator_module._abandoned_tasks), timeout=STEP_TIMEOUT)
    assert decorator_module._abandoned_tasks == set()


# What a request that a cancel source cancelled ends with, for its client, checked once a step at most has passed: the
# cancel sources of tests/locking_helpers.py, which cancel the first request, and those of tests/coalescing_helpers.py,
# which cancel a request by its name, check it here.


class TaskCancelOutcome:
    async def ended_cancelled(self, task: 'asyncio.Task[Any]') -> None:
        """The server cancelled the request's task: it ends cancelled."""
        await ended(task)
        with pytest.raises(asyncio.CancelledError):
            task.result()


class ScopeCancelOutcome:
    async def ended_cancelled(self, task: 'asyncio.Task[Any]') -> None:
        """The cancel scope of a timeout middleware expired: the middleware answers 504."""
        await ended(task)
        assert task.result().status_code == 504


class CallNextGiveUpOutcome:
    async def ended_cancelled(self, task: 'asyncio.Task[Any]') -> None:
        """A BaseHTTPMiddleware gave up on call_next and raised TimeoutError."""
        await ended(task)
        with pytest.raises(TimeoutError):  # re-raised by Starlette's ServerErrorMiddleware after its 500
            task.result()


def client_for(app: Any, *, raise_app_exceptions: bool = True) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=raise_app_exceptions), base_url='http://test'
    )
