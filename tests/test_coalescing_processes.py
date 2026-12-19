"""
@coalesce across real processes: three processes, started with the 'spawn' method, each with a hash seed of its own
(PYTHONHASHSEED), an event loop and an AsyncRedisBackend of its own, share a real Redis server (IDEMPTX_TEST_REDIS_URL;
skipped without one). Each runs tests/coalescing_process_child.py; the test orders the steps with pipes, never with
sleeps.
"""

import multiprocessing
import os
import signal
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import pytest
import redis

from tests.coalescing_process_child import serve
from tests.conftest import REDIS_URL
from tests.helpers import STEP_TIMEOUT
from tests.redis_compat import close_client

pytestmark = pytest.mark.skipif(not REDIS_URL, reason='needs a real Redis server (IDEMPTX_TEST_REDIS_URL)')

REQUESTS = 10  # in each process
# How long a step may take: three processes start, each importing FastAPI, on a machine that may be busy.
DEADLINE = 60.0


class Children:
    """
    The processes of a test, what they reported, and the Redis they share (with a key prefix of the test's own). `start`
    starts them; `close` stops whichever were started, however far `start` got.
    """

    def __init__(self, url: str) -> None:
        self.url = url
        self.prefix = f'idemptx-test:{uuid.uuid4().hex}:'
        self.admin = redis.Redis.from_url(url, socket_timeout=STEP_TIMEOUT)
        self.reports: list[tuple[Any, ...]] = []
        self.processes: list[Any] = []
        self.commands: list[Any] = []
        self.incoming: list[Any] = []

    def start(self, monkeypatch: pytest.MonkeyPatch, count: int = 3, **spec: Any) -> None:
        context = multiprocessing.get_context('spawn')
        url = self.url
        spec = {
            'url': url,
            'prefix': self.prefix,
            'requests': REQUESTS,
            'op_timeout': STEP_TIMEOUT,
            'timeout': STEP_TIMEOUT,
            'connections': 50,
            'pool_timeout': STEP_TIMEOUT,
            'lock_ttl': 10,
            **spec,
        }
        for index in range(count):
            commands_out, commands_in = context.Pipe(duplex=False)
            reports_out, reports_in = context.Pipe(duplex=False)
            process = context.Process(
                target=serve, args=({**spec, 'index': index}, commands_out, reports_in), daemon=True
            )
            self.commands.append(commands_in)
            self.incoming.append(reports_out)
            monkeypatch.setenv('PYTHONHASHSEED', str(index + 1))  # read by the new interpreter as it starts
            try:
                process.start()
                self.processes.append(process)
            finally:  # the child's ends: once it has them, or failed to start, this process has no use for them
                commands_out.close()
                reports_in.close()
        monkeypatch.delenv('PYTHONHASHSEED')
        self.expect(lambda: len(self.of('ready')) == count)

    def of(self, kind: str, index: int | None = None) -> list[tuple[Any, ...]]:
        return [report for report in self.reports if report[0] == kind and index in (None, report[1])]

    def expect(self, condition: Callable[[], bool]) -> None:
        """Reads what the processes report until `condition` holds."""
        deadline = time.monotonic() + DEADLINE
        while not condition():
            assert time.monotonic() < deadline, f'not reported in {DEADLINE}s; reported: {self.reports}'
            assert all(p.is_alive() or p.exitcode == -signal.SIGKILL for p in self.processes), self.reports
            for reports in multiprocessing.connection.wait(self.incoming, timeout=0.1):
                try:
                    self.reports.append(reports.recv())
                except EOFError:
                    self.incoming.remove(reports)

    def send(self, index: int, path: str, count: int = REQUESTS, headers: dict[str, str] | None = None) -> None:
        self.commands[index].send(('send', path, count, headers or {}))

    def release(self) -> None:
        """Lets the endpoints that wait go on, in each process that is still alive."""
        for process, commands in zip(self.processes, self.commands, strict=False):
            if process.is_alive():
                commands.send(('release',))

    def runs(self) -> int:
        return int(self.admin.get(f'{self.prefix}runs') or 0)

    def close(self) -> None:
        """Stops each process that was started: asked to, and killed if it has not ended in time or cannot be asked."""
        try:
            for process, commands in zip(self.processes, self.commands, strict=False):
                for command in (('release',), ('stop',)):
                    if process.is_alive():
                        try:
                            commands.send(command)
                        except OSError:  # its end of the pipe is gone: it is killed below
                            break
        finally:
            for process in self.processes:
                process.join(STEP_TIMEOUT)
                if process.is_alive():
                    process.kill()
                    process.join(STEP_TIMEOUT)
            for connection in (*self.commands, *self.incoming):
                connection.close()
            try:
                for name in self.admin.scan_iter(f'{self.prefix}*'):
                    self.admin.delete(name)
            finally:
                close_client(self.admin)
            left = [process.pid for process in self.processes if process.is_alive()]
            assert left == [], f'processes {left} go on although they were killed'


@pytest.fixture
def children(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Children]]:
    made: list[Children] = []
    url = str(request.getfixturevalue('redis_server_url'))

    def start(**spec: Any) -> Children:
        group = Children(url)
        made.append(group)  # closed at the end even if it fails to start
        group.start(monkeypatch, **spec)
        return group

    yield start
    for each in made:
        each.close()


def responses(children: Children, index: int, path: str) -> list[tuple[Any, ...]]:
    children.expect(lambda: any(report[2] == path for report in children.of('done', index)))
    (done,) = (report for report in children.of('done', index) if report[2] == path)
    return list(done[3])


def test_processes_with_their_own_hash_seeds_share_one_run(children: Callable[..., Children]) -> None:
    group = children()
    seeds = {report[2] for report in group.of('ready')}
    assert len(seeds) == 3 and all(report[3] for report in group.of('ready'))  # str hashes differ between them
    for index in range(3):
        group.send(index, '/r')
    group.expect(lambda: len(group.of('started')) == 1 and len(group.of('joined')) == 3)
    ((_, owner, runs),) = group.of('started')
    others = [index for index in range(3) if index != owner]
    # The requests of the other processes follow the run, and were all confirmed by a poll sent once they had joined.
    group.expect(lambda: all(group.of('confirmed', index) for index in others))
    assert runs == 1 and group.of('claim', owner) == [('claim', owner, 'owner')]
    group.release()
    for index in range(3):
        assert responses(group, index, '/r') == [(200, {'ran': owner}, None)] * REQUESTS
    assert group.runs() == 1


def test_others_claim_the_run_of_a_process_killed_while_it_runs_once_its_lease_runs_out(
    children: Callable[..., Children],
) -> None:
    group = children(lease=0.5)
    for index in range(3):
        group.send(index, '/r')
    group.expect(lambda: len(group.of('started')) == 1 and len(group.of('claim')) == 3)
    ((_, killed, _),) = group.of('started')
    survivors = [index for index in range(3) if index != killed]
    assert all(group.of('claim', index) == [('claim', index, 'follower')] for index in survivors)
    os.kill(group.processes[killed].pid, signal.SIGKILL)
    killed_at = time.monotonic()
    group.expect(lambda: len(group.of('started')) == 2)
    taken_over = time.monotonic() - killed_at
    (_, owner, runs) = group.of('started')[1]
    (other,) = (index for index in survivors if index != owner)
    group.expect(lambda: len(group.of('claim', other)) == 2)  # it followed the new run
    assert runs == 2 and group.of('claim', other)[1] == ('claim', other, 'follower')
    assert taken_over < DEADLINE  # within the lease and the polls after it, as far as a busy machine lets
    group.release()
    for index in survivors:
        assert responses(group, index, '/r') == [(200, {'ran': owner}, None)] * REQUESTS
    group.processes[killed].join(STEP_TIMEOUT)
    assert group.processes[killed].exitcode == -signal.SIGKILL and group.runs() == 2


def test_idempotent_on_the_same_backend_keeps_its_keys_and_its_lock_alive_beside_coalescing(
    children: Callable[..., Children],
) -> None:
    # Two connections a process, which requests and heartbeats of both decorators wait for, in turn.
    group = children(connections=2, lock_ttl=1)
    for index in range(3):
        group.send(index, '/r')
        group.send(index, '/k', 1, {'Idempotency-Key': f'k-{index}'})
    group.expect(lambda: len(group.of('started')) == 1 and len(group.of('keyed')) == 3)
    ((_, owner, _),) = group.of('started')
    group.expect(lambda: all(group.of('confirmed', index) for index in range(3) if index != owner))
    locks = [name.decode() for name in group.admin.scan_iter(f'{group.prefix}lock:*')]
    assert len(locks) == 3
    refreshed = set()
    last = {name: group.admin.pttl(name) for name in locks}
    deadline = time.monotonic() + DEADLINE
    while refreshed != set(locks):  # each lock's time to live goes up again: its heartbeat refreshed it
        assert time.monotonic() < deadline
        for name in locks:
            ttl = group.admin.pttl(name)
            assert ttl > 0, f'{name} expired'
            if ttl > last[name]:
                refreshed.add(name)
            last[name] = ttl
        time.sleep(0.01)  # between reads only: what the test waits for is the condition
    group.release()
    for index in range(3):
        assert responses(group, index, '/r') == [(200, {'ran': owner}, None)] * REQUESTS
        assert responses(group, index, '/k') == [(200, {'ran': index}, 'new')]
    for index in range(3):
        group.send(index, '/k', 1, {'Idempotency-Key': f'k-{index}'})
    group.expect(lambda: len(group.of('done')) == 9)
    replays = [report[3] for report in group.of('done') if report[2] == '/k'][3:]
    assert sorted(replays, key=lambda found: found[0][1]['ran']) == [[(200, {'ran': i}, 'hit')] for i in range(3)]
    names = {name.decode().removeprefix(group.prefix) for name in group.admin.scan_iter(f'{group.prefix}*')}
    assert {name.split(':', 1)[0] for name in names} == {'runs', 'cache', 'coalesce'}  # apart from each other
    assert group.runs() == 1
