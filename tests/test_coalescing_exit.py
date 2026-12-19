"""
An application with @coalesce on a Redis backend exits, whatever its requests were doing as its event loop ended: no
thread that @coalesce started is left waiting for something that only the event loop could tell it.

The process exit tests in this file each run tests/coalescing_exit_child.py in a separate process. With a sync backend
and a non-daemon event loop thread, the parent lets a Redis operation return only after the loop has closed. With a
daemon thread, the process exits while the operation is still blocked. With an async backend, the operation returns
before the loop closes. If a child misses the 30-second deadline, the parent ends it and reports its thread stacks. A
separate test simulates a failure to start the reader thread and checks that cleanup kills the child and removes its
Redis keys.
"""

import contextlib
import functools
import json
import select
import signal
import subprocess
import threading
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import redis

from tests import process_helpers
from tests.helpers import STEP_TIMEOUT
from tests.process_helpers import CHILD_TIMEOUT
from tests.redis_compat import close_client

SOURCES = ['asyncio-run', 'cancel-scope', 'base-http-middleware']


class Child(process_helpers.Child):
    """
    tests/coalescing_exit_child.py in a process of its own (see process_helpers.Child), and the Redis that it uses, with
    a key prefix of the test's own, whose keys `close` deletes once the process has ended.
    """

    def __init__(self, url: str, directory: Path, **spec: Any) -> None:
        self.prefix = f'idemptx-test:{uuid.uuid4().hex}:'
        self.admin = redis.Redis.from_url(url, socket_timeout=STEP_TIMEOUT)
        defaults = {
            'client': 'sync',
            'op': 'release',
            'endpoint': 'async',
            'source': 'asyncio-run',
            'loop': 'main-thread',
            'unknown_script': False,
        }
        super().__init__(
            'tests.coalescing_exit_child', directory, {'url': url, 'prefix': self.prefix, **defaults, **spec}
        )

    def exits(self) -> None:
        """Checks that the process exits by itself, with 0, after the functions that Python calls at its exit."""
        self.until('atexit')
        super().exits()

    def keys(self) -> set[str]:
        """What the process left in Redis, by what follows the digest: 'active' is the claim of a run."""
        return {name.decode().partition('}:')[2] for name in self.admin.scan_iter(f'{self.prefix}*')}

    def close(self) -> None:
        try:
            super().close()
        finally:
            try:
                for name in self.admin.scan_iter(f'{self.prefix}*'):
                    self.admin.delete(name)
            finally:
                close_client(self.admin)


def children(url: str, directory: Path) -> contextlib.AbstractContextManager[Callable[..., Child]]:
    """Starts processes, `start(**spec)`, and ends each of them, whatever went wrong."""
    return process_helpers.children(functools.partial(Child, url, directory))


@pytest.fixture
def child(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Callable[..., Child]]:
    with children(str(request.getfixturevalue('redis_server_url')), tmp_path) as start:
        yield start


def let_go_once_the_loop_has_closed(process: Child) -> None:
    """The operation is held, the loop closes, the operation returns, and only then does the process exit."""
    assert process.until('closed')['loop_closed'] is True
    process.let_go()
    assert process.until('returned')['loop_closed'] is True
    process.exits()
    assert process.names()[-4:] == ['held', 'closed', 'returned', 'atexit']


@pytest.mark.parametrize('source', SOURCES)
@pytest.mark.parametrize('endpoint', ['async', 'def'])
def test_process_exits_once_the_release_of_a_request_cancelled_as_its_loop_ends_has_returned(
    child: Callable[..., Child], endpoint: str, source: str
) -> None:
    process = child(endpoint=endpoint, source=source)
    held = process.until('held')
    assert (held['kind'], held['value']) == ('value', 1)  # Redis ran the script, which released the claim
    let_go_once_the_loop_has_closed(process)
    assert process.keys() == {'gen'}


@pytest.mark.parametrize('endpoint', ['async', 'def'])
def test_process_exits_with_its_claim_left_when_redis_had_to_load_the_script_of_the_release(
    child: Callable[..., Child], endpoint: str
) -> None:
    # The thread sends its one command, and no other: what follows NOSCRIPT is for the event loop to start, which has
    # closed. The claim stays until it expires.
    process = child(endpoint=endpoint, unknown_script=True)
    sha = process.until('script')['sha']
    assert process.until('held')['kind'] == 'noscript'
    let_go_once_the_loop_has_closed(process)
    assert process.keys() == {'active', 'gen'}
    assert list(process.admin.script_exists(sha)) == [False]


def test_process_exits_once_a_finish_that_its_request_gave_up_on_has_returned(child: Callable[..., Child]) -> None:
    # The endpoint turns the cancellation into an HTTPException: its request closes the run itself, and waits for that.
    process = child(op='finish')
    held = process.until('held')
    assert (held['kind'], held['value']) == ('value', 0)  # Redis ran the script: no other process had joined the run
    let_go_once_the_loop_has_closed(process)
    assert process.keys() == {'gen'}


@pytest.mark.parametrize('client', ['sync', 'fakeredis'])
def test_process_exits_once_a_claim_that_its_request_gave_up_on_has_returned(
    child: Callable[..., Child], client: str
) -> None:
    process = child(op='claim', client=client)
    assert process.until('held')['kind'] == ('owner' if client == 'sync' else 'error')
    let_go_once_the_loop_has_closed(process)
    assert process.keys() == ({'active', 'gen'} if client == 'sync' else set())  # nothing is left to release it


def test_process_exits_when_its_loop_runs_in_a_thread_that_outlives_the_main_one(child: Callable[..., Child]) -> None:
    process = child(loop='other-thread')
    held = process.until('held')  # Redis is still used once the main thread has ended
    assert (held['kind'], held['value']) == ('value', 1)
    let_go_once_the_loop_has_closed(process)
    assert process.keys() == {'gen'}


def test_process_whose_loop_runs_in_a_daemon_thread_exits_without_waiting_for_redis(
    child: Callable[..., Child],
) -> None:
    # The operation is never let go: an application that does not wait for its event loop does not wait for it either.
    process = child(loop='daemon-thread', op='claim')
    process.exits()
    assert process.names() == ['held', 'main thread ends', 'atexit']


def test_process_with_an_async_backend_exits(child: Callable[..., Child]) -> None:
    process = child(client='async')
    held = process.until('held')
    assert (held['kind'], held['value']) == ('value', 1)
    process.exits()
    assert process.names() == ['held', 'closed', 'atexit'] and process.keys() == {'gen'}


def test_process_that_cannot_be_read_from_is_ended_and_leaves_no_key(
    redis_server_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Of these tests themselves: the process runs already as the thread that reads from it fails to start.
    made: list[Any] = []
    popen = subprocess.Popen

    def noted(*args: Any, **kwargs: Any) -> Any:
        made.append(popen(*args, **kwargs))
        return made[-1]

    def refused(thread: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(subprocess, 'Popen', noted)
    admin = redis.Redis.from_url(redis_server_url, socket_timeout=STEP_TIMEOUT)
    try:
        with children(redis_server_url, tmp_path) as start:
            with monkeypatch.context() as patched, pytest.raises(RuntimeError, match='new thread'):
                patched.setattr(threading.Thread, 'start', refused)
                start(op='claim')
            (process,) = made
            assert select.select([process.stdout], [], [], CHILD_TIMEOUT)[0]
            assert json.loads(process.stdout.readline())['event'] == 'held'  # it has claimed its run
            pattern = json.loads(process.args[-1])['prefix'] + '*'
            assert process.poll() is None and len(list(admin.scan_iter(pattern))) == 2
        assert process.returncode == -signal.SIGKILL and list(admin.scan_iter(pattern)) == []
        assert process.stdin.closed and process.stdout.closed
    finally:
        for process in made:
            if process.poll() is None:
                process.kill()
                process.wait(STEP_TIMEOUT)
        close_client(admin)
