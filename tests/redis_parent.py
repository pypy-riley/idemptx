"""
Runs a temporary server while the process that holds the write end of stdin is alive (see tests.conftest): once stdin
reaches its end, as it does when that process exits, however it exits, the server is asked to stop, and killed if it has
not after GRACE seconds. Exits once the server has, with its status, also when the server exits first, as one that cannot
start does: the process that started this sees that at once.
"""

import os
import subprocess
import sys
import threading

# How long the server has to exit once it was asked to, before it is killed.
GRACE = 4.0


def run(command: list[str], stdin: int, *, grace: float = GRACE, stdout: int | None = None) -> int:
    """
    Runs `command`, with `stdout` as its standard output if given, until it exits, and returns its exit status. Asks it
    to stop once the file descriptor `stdin` reaches its end, or has a byte to read, and kills it if it has not exited
    `grace` seconds later.
    """
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stdout)
    exited = threading.Event()

    def stop_once_stdin_ends() -> None:
        try:
            os.read(stdin, 1)  # not sys.stdin, whose lock this thread would hold as the interpreter exits
        finally:
            process.terminate()
            if not exited.wait(grace):
                process.kill()

    threading.Thread(target=stop_once_stdin_ends, daemon=True).start()
    try:
        return process.wait()
    finally:
        exited.set()


if __name__ == '__main__':
    sys.exit(run(sys.argv[1:], sys.stdin.fileno()))
