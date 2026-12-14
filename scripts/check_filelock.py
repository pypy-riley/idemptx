"""Print the Python and the filelock of the environment that runs this script; fail on a filelock older than 4.3.0.

CI runs it in the environment of Poetry and in the project's (see "CI" in CONTRIBUTING.md): filelock releases before
4.3.0 have known security advisories, and every release with their fixes needs Python 3.11, so an environment on
Python 3.10 must not have filelock at all. Versions compare as PEP 440 orders them, so a pre-release of 4.3.0 fails as
well. That needs packaging, which both environments have: Poetry depends on it, and it is a dev dependency of the
project. Without it, the script fails at its import.
"""

import importlib.metadata
import sys

from packaging.version import Version

FIXED = Version('4.3.0')


def check(version: str | None) -> int:
    """Print the filelock `version` (None if filelock is not installed): 1 if it is older than 4.3.0, else 0."""
    python = sys.version.split()[0]
    if version is None:
        print(f'{sys.executable}: Python {python}, filelock not installed')
        return 0
    print(f'{sys.executable}: Python {python}, filelock {version}')
    if Version(version) < FIXED:
        print(f'error: filelock {version} is older than 4.3.0, which has the fixes for its security advisories')
        return 1
    return 0


def main() -> int:
    try:
        version = importlib.metadata.version('filelock')
    except importlib.metadata.PackageNotFoundError:
        version = None
    return check(version)


if __name__ == '__main__':
    sys.exit(main())
