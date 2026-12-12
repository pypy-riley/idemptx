import hashlib
import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / 'scripts' / 'check_readme_translations.py'
_spec = importlib.util.spec_from_file_location('check_readme_translations', SCRIPT)
checker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(checker)

README = b'# Project\n\nSome text.\n'
README_HASH = hashlib.sha256(README).hexdigest()


def marker(digest: str) -> str:
    return f'<!-- source: README.md sha256:{digest} -->\n'


@pytest.fixture
def root(tmp_path):
    (tmp_path / 'README.md').write_bytes(README)
    return tmp_path


def write(root: Path, name: str, text: str) -> None:
    (root / name).write_bytes(text.encode())


def test_up_to_date_translations_pass(root, capsys):
    write(root, 'README.zh-TW.md', marker(README_HASH) + '\n# 專案\n')
    write(root, 'README.ja.md', marker(README_HASH) + '\n# プロジェクト\n')

    assert checker.main([], root=root) == 0
    assert 'README.ja.md, README.zh-TW.md' in capsys.readouterr().out


def test_finds_every_language_but_not_readme_md_itself(root):
    for name in ('README.zh-TW.md', 'README.es.md', 'README.de.md', 'notes.md', 'README.txt'):
        write(root, name, marker(README_HASH))

    assert [path.name for path in checker.find_translations(root)] == [
        'README.de.md',
        'README.es.md',
        'README.zh-TW.md',
    ]


def test_changed_readme_fails_with_instructions(root, capsys):
    write(root, 'README.zh-TW.md', marker(README_HASH) + '\n# 專案\n')
    write(root, 'README.ja.md', marker(README_HASH))
    (root / 'README.md').write_bytes(README.replace(b'Some', b'Other'))
    current = hashlib.sha256(README.replace(b'Some', b'Other')).hexdigest()

    assert checker.main([], root=root) == 1

    err = capsys.readouterr().err
    assert f'README.zh-TW.md: out of date. It was translated from the README.md with sha256 {README_HASH}' in err
    assert f'README.md now has sha256 {current}' in err
    assert 'git diff "$(git log -1 --format=%H -- README.zh-TW.md)" -- README.md' in err
    assert f'<!-- source: README.md sha256:{current} -->' in err
    assert '2 of 2 README translation(s) need updating' in err


def test_only_the_outdated_translation_fails(root, capsys):
    write(root, 'README.zh-TW.md', marker(README_HASH))
    write(root, 'README.ja.md', marker('0' * 64))

    assert checker.main([], root=root) == 1

    err = capsys.readouterr().err
    assert 'README.ja.md: out of date' in err
    assert 'README.zh-TW.md' not in err
    assert '1 of 2 README translation(s) need updating' in err


@pytest.mark.parametrize(
    'first_line',
    [
        pytest.param('# 專案', id='missing'),
        pytest.param('', id='empty-line'),
        pytest.param(f'<!-- source: README.md sha256:{README_HASH.upper()} -->', id='uppercase-hash'),
        pytest.param(f'<!-- source: README.md sha256:{README_HASH[:-1]} -->', id='short-hash'),
        pytest.param(f'<!-- source: README.md sha256:{README_HASH}0 -->', id='long-hash'),
        pytest.param(f'<!-- source: README.md sha256: {README_HASH} -->', id='extra-space'),
        pytest.param(f'<!-- source: README.ja.md sha256:{README_HASH} -->', id='other-source'),
        pytest.param(f'<!-- source: README.md md5:{README_HASH[:32]} -->', id='other-algorithm'),
    ],
)
def test_malformed_or_missing_marker_fails(root, capsys, first_line):
    write(root, 'README.zh-TW.md', f'{first_line}\n# 專案\n')

    assert checker.main([], root=root) == 1
    assert 'README.zh-TW.md: the first line must be <!-- source: README.md sha256:' in capsys.readouterr().err


def test_marker_on_a_later_line_fails(root, capsys):
    write(root, 'README.zh-TW.md', '# 專案\n' + marker(README_HASH))

    assert checker.main([], root=root) == 1
    assert "but it is '# 專案'" in capsys.readouterr().err


def test_empty_translation_fails(root, capsys):
    write(root, 'README.zh-TW.md', '')

    assert checker.main([], root=root) == 1
    assert 'but it is an empty line' in capsys.readouterr().err


def test_translation_that_is_not_utf8_fails(root, capsys):
    (root / 'README.zh-TW.md').write_bytes(marker(README_HASH).encode() + '專案'.encode('big5'))

    assert checker.main([], root=root) == 1
    assert 'README.zh-TW.md: not valid UTF-8' in capsys.readouterr().err


def test_crlf_line_endings_give_the_same_hash(root):
    (root / 'README.md').write_bytes(README.replace(b'\n', b'\r\n'))
    (root / 'README.zh-TW.md').write_bytes((marker(README_HASH) + '\n# 專案\n').replace('\n', '\r\n').encode())

    assert checker.source_hash(root / 'README.md') == README_HASH
    assert checker.check(root) == ([root / 'README.zh-TW.md'], [])


def test_other_whitespace_changes_the_hash(root):
    (root / 'README.md').write_bytes(README + b'\n')

    assert checker.source_hash(root / 'README.md') != README_HASH


def test_byte_order_mark_before_the_marker_is_ignored(root):
    (root / 'README.zh-TW.md').write_bytes(b'\xef\xbb\xbf' + marker(README_HASH).encode())

    assert checker.check(root) == ([root / 'README.zh-TW.md'], [])


def test_no_translations_pass(root, capsys):
    assert checker.main([], root=root) == 0
    assert 'No README.*.md translations found' in capsys.readouterr().out


def test_missing_readme_fails(tmp_path, capsys):
    write(tmp_path, 'README.zh-TW.md', marker(README_HASH))

    assert checker.main([], root=tmp_path) == 1
    assert 'README.md not found' in capsys.readouterr().err


def test_print_hash(root, capsys):
    write(root, 'README.zh-TW.md', marker('0' * 64))

    assert checker.main(['--print-hash'], root=root) == 0
    assert capsys.readouterr().out == f'{README_HASH}\n'
    # Printing the hash changes no file.
    assert (root / 'README.zh-TW.md').read_text() == marker('0' * 64)
