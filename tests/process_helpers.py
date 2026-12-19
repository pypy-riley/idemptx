"""
A module of the tests run in a process of its own, with a deadline that its parent enforces: the child writes what it
does as lines of JSON to its standard output, which the parent reads in a thread of its own, and the parent ends the
process, whatever went wrong.
"""

import contextlib
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NoReturn, TypeVar

import pytest

from tests.helpers import STEP_TIMEOUT

# How long a process may take in all, from its start to its exit, on a machine that may be busy.
CHILD_TIMEOUT = 30.0

C = TypeVar('C', bound='Child')


class Child:
    """
    `python -m <module> <spec as JSON>` in a process of its own: what it reports, in order. `until` and `exits` wait for
    CHILD_TIMEOUT at most, from its start: a process that does not exit by then is ended, and the test fails and shows
    the stack of each of its threads. It starts with `start`, so that `close` can be due before it does (see
    `children`): whatever fails from then on, the process is ended.
    """

    def __init__(self, module: str, directory: Path, spec: dict[str, Any]) -> None:
        self.module = module
        self.spec = spec
        self.deadline = time.monotonic() + CHILD_TIMEOUT
        self.events: list[dict[str, Any]] = []
        self.errors = directory / f'{uuid.uuid4().hex}.stderr'
        self.lines: queue.Queue[bytes | None] = queue.Queue()
        self.process: Any = None
        self.reader = threading.Thread(target=self._read, daemon=True)

    def start(self) -> None:
        with self.errors.open('wb') as errors:
            self.process = subprocess.Popen(
                [sys.executable, '-m', self.module, json.dumps(self.spec)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=errors,
                cwd=Path(__file__).parent.parent,
                env={**os.environ, 'PYTHONPATH': os.pathsep.join(filter(None, sys.path))},
            )
        self.reader.start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def until(self, event: str | None) -> dict[str, Any]:
        """Reads what the process reports up to `event`, and returns it; with None, up to the end of its output."""
        while True:
            try:
                line = self.lines.get(timeout=max(0.0, self.deadline - time.monotonic()))
            except queue.Empty:
                self.fail(f'no {event or "end"} in {CHILD_TIMEOUT}s')
            if line is None:
                if event is None:
                    return {}
                self.fail(f'ended without {event}')
            self.events.append(json.loads(line))
            if self.events[-1]['event'] == event:
                return self.events[-1]

    def names(self) -> list[str]:
        return [found['event'] for found in self.events]

    def let_go(self) -> None:
        """Lets what the process holds go on."""
        self.process.stdin.write(b'\n')
        self.process.stdin.flush()

    def exits(self) -> None:
        """
        Checks for a zero exit status within the deadline and reports selected diagnostics from standard error: an
        exception that a thread or nobody handled, and a coroutine or an exception that was never awaited or retrieved.
        """
        self.until(None)
        try:
            code = self.process.wait(max(0.0, self.deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            self.fail(f'no exit in {CHILD_TIMEOUT}s')
        errors = self.errors.read_text()
        if code != 0 or 'Exception in thread' in errors or 'never' in errors or 'unhandled' in errors:
            self.fail(f'exit code {code}')

    def fail(self, why: str) -> NoReturn:
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGABRT)  # faulthandler writes the stack of each thread
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.process.wait(STEP_TIMEOUT)
        pytest.fail(f'{why}; reported: {self.events}; standard error:\n{self.errors.read_text()}', pytrace=False)

    def close(self) -> None:
        """Kills the process if it still runs, and waits for a step at most for it to end."""
        if self.process is None:
            return
        if self.process.poll() is None:
            self.process.kill()
        try:
            self.process.wait(STEP_TIMEOUT)
        except subprocess.TimeoutExpired:  # its pipes stay open, which closing could wait for too
            pytest.fail(f'process {self.process.pid} goes on although it was killed', pytrace=False)
        if self.reader.ident is not None:  # it was started
            self.reader.join(STEP_TIMEOUT)
        for pipe in (self.process.stdin, self.process.stdout):
            pipe.close()


@contextlib.contextmanager
def children(make: Callable[..., C]) -> Iterator[Callable[..., C]]:
    """Starts processes, each made by `make` from what `start` is given, and ends each of them, whatever went wrong."""
    with contextlib.ExitStack() as made:

        def start(*args: Any, **kwargs: Any) -> C:
            child = make(*args, **kwargs)
            made.callback(child.close)
            child.start()
            return child

        yield start
