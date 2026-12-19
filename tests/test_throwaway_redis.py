"""
The throwaway Redis that the tests start when IDEMPTX_TEST_REDIS_URL is not set (tests.conftest.throwaway_redis_server),
and tests.redis_parent, which stops it once its stdin reaches its end: with stand-ins for redis-server, so that these
tests need none.
"""

import contextlib
import errno
import math
import os
import select
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests import conftest
from tests.helpers import STEP_TIMEOUT

ROOT = Path(__file__).resolve().parents[1]

# A stand-in for redis-server, which listens nowhere: says that it is ready, with its process ID, and waits. Asked to stop
# (SIGTERM), it says so and exits, unless its first argument tells it to ignore that.
SERVER = """
import os, signal, sys
if sys.argv[1:2] == ['ignore-term']:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
else:
    def stop(signum, frame):
        print('terminated', flush=True)
        sys.exit(0)
    signal.signal(signal.SIGTERM, stop)
print('ready', os.getpid(), flush=True)
while True:
    signal.pause()
"""

# A stand-in for redis-server that listens on the port that follows --port and says that it is ready. Then it says that
# it was asked each time commands come, waits the number of seconds of its first argument, and answers each: HELLO as
# Redis 6 and later do for RESP3, which recent versions of redis-py ask for, and any other with PONG. Takes one
# connection at a time.
ANSWERING = """
import socket, sys, time
delay = float(sys.argv[1])
port = int(sys.argv[sys.argv.index('--port') + 1])

def complete(data):
    # The names of the commands of the protocol of Redis that data holds whole, and what is left of it after them.
    names = []
    while True:
        try:
            end = data.index(b'\\r\\n')
            at, words = end + 2, []
            for _ in range(int(data[1:end])):
                end = data.index(b'\\r\\n', at)
                length = int(data[at + 1 : end])
                words.append(data[end + 2 : end + 2 + length])
                at = end + 2 + length + 2
        except ValueError:
            return names, data
        if at > len(data):
            return names, data
        names.append(words[0].upper())
        data = data[at:]

def answer(name):
    if name == b'HELLO':
        return b'%1\\r\\n$5\\r\\nproto\\r\\n:3\\r\\n'
    return b'+PONG\\r\\n'

with socket.socket() as listener:
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(('127.0.0.1', port))
    listener.listen()
    print('ready', flush=True)
    while True:
        connection, _ = listener.accept()
        with connection:
            data = b''
            try:
                while chunk := connection.recv(4096):
                    names, data = complete(data + chunk)
                    if names:
                        print('asked', flush=True)
                        time.sleep(delay)
                        connection.sendall(b''.join(map(answer, names)))
            except OSError:  # the client gave up
                pass
"""

# Longer than either time limit given to the probe in the tests of a late answer.
LATE = 1.0

# A stand-in for the process that runs the tests: starts redis_parent with the command it is given, holding the write
# end of its stdin, and waits until it is killed.
HOLDER = """
import subprocess, sys
subprocess.Popen([sys.executable, '-m', 'tests.redis_parent', *sys.argv[1:]], stdin=subprocess.PIPE)
sys.stdin.read()
"""


def line_from(fd: int) -> str:
    """The next line written to the pipe `fd`, waited for for a step at most, or '' once every writer has closed it."""
    deadline = time.monotonic() + STEP_TIMEOUT
    data = b''
    while not data.endswith(b'\n'):
        readable, _, _ = select.select([fd], [], [], max(0.0, deadline - time.monotonic()))
        assert readable, f'no line came: {data!r}'
        byte = os.read(fd, 1)
        if not byte:
            return data.decode()
        data += byte
    return data.decode().rstrip('\n')


@pytest.fixture
def started() -> Iterator[Callable[..., Any]]:
    """
    Starts processes, from the root of the repository unless told otherwise, each in a session of its own. Once the test
    has ended, kills what is left of the process group of each that nothing waited for: what it started, and did not
    move to another group.
    """
    processes: list[subprocess.Popen[bytes]] = []

    def start(command: list[str], **options: Any) -> subprocess.Popen[bytes]:
        options.setdefault('cwd', ROOT)
        process = subprocess.Popen(command, start_new_session=True, **options)
        processes.append(process)
        return process

    yield start
    for process in processes:
        if process.returncode is None:  # not waited for: its process group is still its own
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(STEP_TIMEOUT)
        for stream in (process.stdin, process.stdout):
            if stream is not None:
                stream.close()


@pytest.fixture
def throwaway(monkeypatch: pytest.MonkeyPatch, started: Callable[..., Any]) -> Callable[..., Any]:
    """throwaway_redis_server, which starts redis_parent with `started`."""
    processes = SimpleNamespace(Popen=started, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL)
    monkeypatch.setattr(conftest, 'subprocess', processes)
    return conftest.throwaway_redis_server


def test_server_is_asked_to_stop_once_stdin_reaches_its_end(started: Callable[..., Any]) -> None:
    parent = started(
        [sys.executable, '-m', 'tests.redis_parent', sys.executable, '-c', SERVER],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    output = parent.stdout.fileno()
    assert line_from(output).startswith('ready ')
    parent.stdin.close()
    assert line_from(output) == 'terminated'
    assert line_from(output) == ''  # the server and redis_parent have exited
    assert parent.wait(STEP_TIMEOUT) == 0


# Measure the interval in the parent that sends the signals. Its stdin closes even if pytest exits abruptly.
TIMED_PARENT = """
import signal, subprocess, sys, time
from tests import redis_parent

signals = []

class TimedProcess(subprocess.Popen):
    def terminate(self):
        signals.append(('term', time.monotonic()))
        super().terminate()

    def kill(self):
        signals.append(('kill', time.monotonic()))
        super().kill()

redis_parent.subprocess.Popen = TimedProcess
grace = 0.2
status = redis_parent.run(sys.argv[1:], sys.stdin.fileno(), grace=grace)
assert status == -signal.SIGKILL, status
assert [name for name, _ in signals] == ['term', 'kill'], signals
assert signals[1][1] - signals[0][1] >= grace, signals
"""


def test_server_that_does_not_stop_when_asked_is_killed_once_its_grace_is_over(started: Callable[..., Any]) -> None:
    parent = started(
        [sys.executable, '-c', TIMED_PARENT, sys.executable, '-c', SERVER, 'ignore-term'],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert line_from(parent.stdout.fileno()).startswith('ready ')
    parent.stdin.close()
    assert parent.wait(STEP_TIMEOUT) == 0


def test_parent_exits_with_its_server_while_stdin_is_still_open(started: Callable[..., Any]) -> None:
    parent = started(
        [sys.executable, '-m', 'tests.redis_parent', sys.executable, '-c', 'raise SystemExit(3)'],
        stdin=subprocess.PIPE,
    )
    assert parent.wait(STEP_TIMEOUT) == 3


def test_server_is_stopped_once_the_process_that_started_it_is_killed(started: Callable[..., Any]) -> None:
    holder = started(
        [sys.executable, '-c', HOLDER, sys.executable, '-c', SERVER], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    output = holder.stdout.fileno()  # the standard output of the holder, redis_parent and the server alike
    assert line_from(output).startswith('ready ')
    holder.kill()  # it cleans nothing up itself
    assert line_from(output) == 'terminated'
    assert line_from(output) == ''  # redis_parent and the server have exited
    assert holder.wait(STEP_TIMEOUT) == -signal.SIGKILL


def test_tests_that_need_redis_are_skipped_without_redis_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, throwaway: Callable[..., Any]
) -> None:
    monkeypatch.setenv('PATH', str(tmp_path))  # where there is no redis-server
    with pytest.raises(pytest.skip.Exception, match='redis-server not installed'):
        with throwaway():
            pass


def test_tests_that_need_redis_are_skipped_without_a_port_to_bind(
    monkeypatch: pytest.MonkeyPatch, throwaway: Callable[..., Any]
) -> None:
    def refused() -> None:
        raise PermissionError(errno.EPERM, 'Operation not permitted')

    monkeypatch.setattr(conftest, 'socket', SimpleNamespace(socket=refused))
    with pytest.raises(pytest.skip.Exception, match='cannot bind a local port for redis-server'):
        with throwaway([sys.executable, '-c', SERVER]):
            pass


def test_tests_that_need_redis_are_skipped_if_the_server_exits(throwaway: Callable[..., Any]) -> None:
    with pytest.raises(pytest.skip.Exception, match='could not start redis-server: it exited'):
        with throwaway([sys.executable, '-c', 'raise SystemExit(1)']):
            pass


def test_tests_that_need_redis_are_skipped_if_nothing_answers(throwaway: Callable[..., Any]) -> None:
    with pytest.raises(
        pytest.skip.Exception, match='could not start redis-server: it did not answer within 0.3 seconds'
    ):
        with throwaway([sys.executable, '-c', SERVER], timeout=0.3):
            pass


def test_tests_that_need_redis_are_skipped_if_the_server_does_not_answer_in_time(
    monkeypatch: pytest.MonkeyPatch, started: Callable[..., Any], throwaway: Callable[..., Any]
) -> None:
    # A server that takes connections but answers too late, which listens before the probe starts.
    port = conftest._free_port()
    slow = started(
        [sys.executable, '-m', 'tests.redis_parent', sys.executable, '-c', ANSWERING, str(LATE), '--port', str(port)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    output = slow.stdout.fileno()
    assert line_from(output) == 'ready'
    monkeypatch.setattr(conftest, '_free_port', lambda: port)
    with pytest.raises(
        pytest.skip.Exception, match='could not start redis-server: it did not answer within 0.3 seconds'
    ):
        with throwaway([sys.executable, '-c', SERVER], timeout=0.3):
            pytest.fail('yielded the URL of a server that had not answered')
    assert line_from(output) == 'asked'


def test_server_that_answers_is_used_and_stopped_on_exit(throwaway: Callable[..., Any]) -> None:
    with throwaway([sys.executable, '-c', ANSWERING, '0']) as url:
        port = int(url.removeprefix('redis://127.0.0.1:').removesuffix('/0'))
        assert url == f'redis://127.0.0.1:{port}/0' and conftest._answers(port, STEP_TIMEOUT)
    assert not conftest._answers(port, STEP_TIMEOUT)  # redis_parent exits once the server has


def test_probe_connects_once_where_nothing_listens(monkeypatch: pytest.MonkeyPatch) -> None:
    port = conftest._free_port()  # where nothing listens
    attempts = []
    connect = socket.socket.connect

    def counted(self: socket.socket, address: Any) -> None:
        if address == ('127.0.0.1', port):
            attempts.append(address)
        connect(self, address)

    monkeypatch.setattr(socket.socket, 'connect', counted)
    assert not conftest._answers(port, STEP_TIMEOUT)
    assert len(attempts) == 1


def test_probe_gives_up_on_an_answer_that_comes_after_its_time(started: Callable[..., Any]) -> None:
    port = conftest._free_port()
    slow = started(
        [sys.executable, '-m', 'tests.redis_parent', sys.executable, '-c', ANSWERING, str(LATE), '--port', str(port)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    output = slow.stdout.fileno()
    assert line_from(output) == 'ready'
    assert not conftest._answers(port, 0.2)
    assert line_from(output) == 'asked'


class Timeline:
    """
    A clock that moves only as throwaway_redis_server sleeps or as an attempt of its probe takes time, with stand-ins
    for that probe and for redis_parent, and what it did, when: ('ping', time, within), ('poll', time) and ('sleep',
    time, seconds), then what came of it, ('skip', time, message) or ('yield', time, url).
    """

    def __init__(self, answer: Callable[[float], bool], exits_at: float, latency: float) -> None:
        self.now = 0.0
        self.events: list[tuple[Any, ...]] = []
        self.answer, self.exits_at, self.latency = answer, exits_at, latency

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.events.append(('sleep', self.now, seconds))
        self.now += seconds

    def answers(self, port: int, within: float) -> bool:
        self.events.append(('ping', self.now, within))
        self.now += self.latency
        return self.answer(self.now)

    def poll(self) -> int | None:
        self.events.append(('poll', self.now))
        return 1 if self.now >= self.exits_at else None


def on_a_timeline(
    monkeypatch: pytest.MonkeyPatch,
    *,
    answer: Callable[[float], bool] = lambda now: False,
    exits_at: float = math.inf,
    latency: float = 1 / 1024,
    timeout: float = 1.0,
) -> list[tuple[Any, ...]]:
    """
    What throwaway_redis_server does with `timeout` on a Timeline: each attempt of its probe takes `latency` seconds and
    gets an answer if answer(the time it ends) is true, and redis_parent exits at `exits_at`. Every time is a multiple
    of a power of two, which floating point adds up exactly.
    """
    line = Timeline(answer, exits_at, latency)
    parent = SimpleNamespace(poll=line.poll, stdin=SimpleNamespace(close=lambda: None), wait=lambda timeout: 0)
    with monkeypatch.context() as patch:
        patch.setattr(conftest, 'time', SimpleNamespace(monotonic=line.monotonic, sleep=line.sleep))
        patch.setattr(conftest, 'subprocess', SimpleNamespace(Popen=lambda *args, **options: parent, PIPE=0, DEVNULL=0))
        patch.setattr(conftest, '_answers', line.answers)
        patch.setattr(conftest, '_PROBE_INTERVAL', 1 / 16)
        try:
            with conftest.throwaway_redis_server([sys.executable], timeout=timeout) as url:
                line.events.append(('yield', line.now, url))
        except pytest.skip.Exception as skipped:
            line.events.append(('skip', line.now, skipped.msg))
    return line.events


def test_server_seen_to_have_exited_is_given_up_on_before_another_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    events = on_a_timeline(monkeypatch, exits_at=0.25)
    *_, seen, (what, at, message) = events
    assert seen == ('poll', at) and 0.25 <= at < 0.25 + 1 / 16 + 1 / 1024  # after the next attempt, without a wait
    assert (what, message) == ('skip', 'could not start redis-server: it exited')
    assert [event for event in events if event[0] == 'poll' and event[1] >= 0.25] == [seen]


def test_server_that_does_not_answer_is_tried_until_its_deadline_and_given_up_on_then(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = on_a_timeline(monkeypatch, timeout=1.0)
    assert events[-1] == ('skip', 1.0, 'could not start redis-server: it did not answer within 1.0 seconds')
    pings = [event for event in events if event[0] == 'ping']
    assert len(pings) > 1 and all(at < 1.0 and within == 1.0 - at for _, at, within in pings)
    sleeps = [event for event in events if event[0] == 'sleep']
    assert sleeps and all(0 < seconds <= 1 / 16 and at + seconds <= 1.0 for _, at, seconds in sleeps)


def test_answer_that_comes_after_the_deadline_is_not_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    events = on_a_timeline(monkeypatch, answer=lambda now: True, latency=1.5, timeout=1.0)
    assert events == [
        ('ping', 0.0, 1.0),
        ('poll', 1.5),
        ('skip', 1.5, 'could not start redis-server: it did not answer within 1.0 seconds'),
    ]


def test_answer_while_the_server_has_exited_is_not_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    # Another server may answer on the port, which the one that was started could not bind.
    events = on_a_timeline(monkeypatch, answer=lambda now: True, exits_at=0.0)
    assert events == [
        ('ping', 0.0, 1.0),
        ('poll', 1 / 1024),
        ('skip', 1 / 1024, 'could not start redis-server: it exited'),
    ]


def test_server_that_answers_in_time_is_used_once_it_does(monkeypatch: pytest.MonkeyPatch) -> None:
    events = on_a_timeline(monkeypatch, answer=lambda now: now >= 0.25)
    *_, ping, poll, (what, at, url) = events
    assert ping[0] == 'ping' and poll == ('poll', at) and 0.25 <= at < 0.25 + 1 / 16 + 1 / 1024
    assert what == 'yield' and url.startswith('redis://127.0.0.1:')


def test_probe_shares_the_time_left_between_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0
    limits: list[float] = []

    class Connection:
        def settimeout(self, seconds: float) -> None:
            limits.append(seconds)

        def connect(self, address: tuple[str, int]) -> None:
            nonlocal now
            now += 0.25

        def sendall(self, command: bytes) -> None:
            nonlocal now
            assert command == b'*1\r\n$4\r\nPING\r\n'
            now += 0.125

        def recv(self, size: int) -> bytes:
            nonlocal now
            if now == 0.375:
                now += 0.5
                return b'+P'
            raise TimeoutError

    monkeypatch.setattr(conftest, 'time', SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(conftest, 'socket', SimpleNamespace(socket=lambda: contextlib.nullcontext(Connection())))
    assert not conftest._answers(12345, 1.0)
    assert limits == [1.0, 0.75, 0.625, 0.125]
