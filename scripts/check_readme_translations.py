"""Check that every README translation was translated from the current README.md.

README.md is the authoritative README. A translation is a file named README.<language>.md next to it, such as
README.zh-TW.md, and its first line names the README.md it was translated from:

    <!-- source: README.md sha256:<hash> -->

<hash> is the SHA-256 of README.md, in 64 lowercase hexadecimal digits, computed over the whole file's bytes after
replacing every CRLF line ending with LF, so that a checkout with CRLF line endings gives the same hash. Nothing
else is normalized.

The check fails when a translation does not start with that line, or names a hash other than the current README.md's.
It never changes a file: once a translation covers the changes made to README.md, update the hash in its first line
by hand (see "README translations" in CONTRIBUTING.md).

Usage, from the root of the repository (only the standard library is needed):

    python3 scripts/check_readme_translations.py               # check every README.*.md
    python3 scripts/check_readme_translations.py --print-hash  # print the hash of the current README.md
"""

import argparse
import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE_NAME = 'README.md'
TRANSLATION_PATTERN = 'README.*.md'
MARKER_FORMAT = '<!-- source: README.md sha256:<64 lowercase hex digits> -->'
MARKER = re.compile(r'<!-- source: README\.md sha256:([0-9a-f]{64}) -->')


def source_hash(path: Path) -> str:
    """Return the hash a translation of `path` must name: SHA-256 of its bytes, with CRLF replaced by LF."""
    return hashlib.sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest()


def find_translations(root: Path) -> list[Path]:
    return sorted(path for path in root.glob(TRANSLATION_PATTERN) if path.is_file())


def first_line(path: Path) -> str:
    # utf-8-sig: a byte order mark that an editor added is not part of the line.
    lines = path.read_text(encoding='utf-8-sig').splitlines()
    return lines[0].strip() if lines else ''


def check_translation(path: Path, current: str) -> str | None:
    """Return why `path` is not a translation of the README.md whose hash is `current`, or None if it is."""
    name = path.name
    try:
        line = first_line(path)
    except UnicodeDecodeError as exc:
        return f'{name}: not valid UTF-8 ({exc}).'
    match = MARKER.fullmatch(line)
    if match is None:
        found = repr(line[:100]) if line else 'an empty line'
        return (
            f'{name}: the first line must be {MARKER_FORMAT}, naming the README.md it was translated from, '
            f'but it is {found}.'
        )
    recorded = match.group(1)
    if recorded == current:
        return None
    return '\n'.join(
        [
            f'{name}: out of date. It was translated from the README.md with sha256 {recorded},',
            f'  but README.md now has sha256 {current}.',
            f'  Translate what changed in README.md since then into {name}. To see those changes:',
            f'    git diff "$(git log -1 --format=%H -- {name})" -- README.md',
            '  Then, and only then, replace its first line with:',
            f'    <!-- source: README.md sha256:{current} -->',
        ]
    )


def check(root: Path) -> tuple[list[Path], list[str]]:
    """Check every translation of `root`/README.md, and return the translations found and their problems."""
    current = source_hash(root / SOURCE_NAME)
    translations = find_translations(root)
    problems = [problem for path in translations if (problem := check_translation(path, current)) is not None]
    return translations, problems


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(
        description=f'Check that every {TRANSLATION_PATTERN} was translated from the current {SOURCE_NAME}.'
    )
    parser.add_argument(
        '--print-hash',
        action='store_true',
        help=f'print the hash of the current {SOURCE_NAME} that a translation records, and exit',
    )
    args = parser.parse_args(argv)

    source = root / SOURCE_NAME
    if not source.is_file():
        print(f'error: {source} not found.', file=sys.stderr)
        return 1
    if args.print_hash:
        print(source_hash(source))
        return 0

    translations, problems = check(root)
    if problems:
        for problem in problems:
            print(f'error: {problem}', file=sys.stderr)
        print(
            f'\n{len(problems)} of {len(translations)} README translation(s) need updating. README.md is the '
            'authoritative version: see "README translations" in CONTRIBUTING.md.',
            file=sys.stderr,
        )
        return 1
    if not translations:
        print(f'No {TRANSLATION_PATTERN} translations found next to {SOURCE_NAME}.')
        return 0
    names = ', '.join(path.name for path in translations)
    print(f'{len(translations)} README translation(s) match the current {SOURCE_NAME}: {names}.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
