"""Run a temporary server while the process that holds the write end of stdin is alive."""

import subprocess
import sys


def main() -> None:
    process = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL)
    try:
        sys.stdin.buffer.read(1)
    finally:
        process.terminate()
        try:
            process.wait(4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(2)


if __name__ == '__main__':
    main()
