import importlib.metadata
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest
from packaging.version import Version

SCRIPT = Path(__file__).resolve().parent.parent / 'scripts' / 'check_filelock.py'
_spec = importlib.util.spec_from_file_location('check_filelock', SCRIPT)
checker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(checker)


@pytest.mark.parametrize('version', ['4.3', '4.3.0', '4.3.0.post1', '4.3.1', '4.5.3', '4.10.0', '5.0'])
def test_4_3_0_and_later_pass(capsys, version):
    assert checker.check(version) == 0
    out = capsys.readouterr().out
    assert out == f'{sys.executable}: Python {sys.version.split()[0]}, filelock {version}\n'


@pytest.mark.parametrize(
    'version', ['3.20.0', '4.1.0', '4.2.12', '4.3.0.dev1', '4.3.0a1', '4.3.0b1', '4.3.0rc1', '4.3.0rc1.post1']
)
def test_earlier_releases_and_pre_releases_of_4_3_0_fail(capsys, version):
    assert checker.check(version) == 1
    assert f'error: filelock {version} is older than 4.3.0' in capsys.readouterr().out


def test_missing_filelock_passes(capsys):
    assert checker.check(None) == 0
    assert capsys.readouterr().out == f'{sys.executable}: Python {sys.version.split()[0]}, filelock not installed\n'


@pytest.mark.parametrize(('installed', 'expected'), [(None, 0), ('4.2.12', 1), ('4.3.0rc1', 1), ('4.3', 0)])
def test_main_reads_the_installed_filelock(monkeypatch, capsys, installed, expected):
    def version(name: str) -> str:
        assert name == 'filelock'
        if installed is None:
            raise importlib.metadata.PackageNotFoundError(name)
        return installed

    monkeypatch.setattr(checker.importlib.metadata, 'version', version)

    assert checker.main() == expected
    assert ('filelock not installed' if installed is None else f'filelock {installed}') in capsys.readouterr().out


def test_runs_in_isolated_mode_and_agrees_with_check():
    # CI runs the script with -I in Poetry's environment and in the project's: packaging must import there too.
    result = subprocess.run([sys.executable, '-I', str(SCRIPT)], capture_output=True, text=True, check=False)

    try:
        installed = importlib.metadata.version('filelock')
    except importlib.metadata.PackageNotFoundError:
        installed = None
    assert result.stderr == ''
    assert result.returncode == (0 if installed is None or Version(installed) >= Version('4.3.0') else 1)
    assert result.stdout.startswith(f'{sys.executable}: Python {sys.version.split()[0]}, filelock ')
