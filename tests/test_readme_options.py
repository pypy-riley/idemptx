"""The option table of README.md, and of each translation, has the options of ``@idempotent`` and their defaults."""

import inspect
import itertools
import re
from pathlib import Path

import pytest
from idemptx import idempotent

ROOT = Path(__file__).resolve().parents[1]
READMES = sorted(path.name for path in ROOT.glob('README*.md'))

PARAMETERS = inspect.signature(idempotent).parameters
# What the table must have: each parameter with a default, in the order of the signature, with the default as Python
# writes it. The parameters without one are named above the table, as required.
SIGNATURE_DEFAULTS = [
    (name, repr(parameter.default))
    for name, parameter in PARAMETERS.items()
    if parameter.default is not inspect.Parameter.empty
]
REQUIRED = [name for name, parameter in PARAMETERS.items() if parameter.default is inspect.Parameter.empty]

INLINE_CODE = re.compile(r'`([^`]*)`')


def tables(text: str) -> list[tuple[str, list[list[str]]]]:
    """Each table of a README: the paragraph above it, and the cells of its rows below the header."""
    found = []
    for above, block in itertools.pairwise(text.split('\n\n')):
        lines = block.split('\n')
        if all(line.startswith('|') and line.endswith('|') for line in lines) and len(lines) > 2:
            found.append((above, [[cell.strip() for cell in line[1:-1].split('|')] for line in lines[2:]]))
    return found


def option_table(readme: str) -> tuple[str, list[list[str]]]:
    """The table whose rows start with the name of a parameter of ``idempotent()``: there must be exactly one."""
    text = (ROOT / readme).read_text(encoding='utf-8')
    found = [
        (above, rows)
        for above, rows in tables(text)
        if any(INLINE_CODE.fullmatch(row[0]) and row[0][1:-1] in PARAMETERS for row in rows)
    ]
    assert len(found) == 1, f'{readme}: {len(found)} tables list options of @idempotent'
    return found[0]


def test_every_readme_is_checked():
    assert 'README.md' in READMES
    assert len(READMES) > 1, READMES


def test_the_signature_has_defaults_to_document():
    assert REQUIRED == ['storage_backend']
    assert len(SIGNATURE_DEFAULTS) == len(PARAMETERS) - 1


@pytest.mark.parametrize('readme', READMES)
def test_option_table_has_the_defaults_of_the_signature(readme):
    """Every option with a default, none missing and none extra, in the order of the signature, with its default."""
    _, rows = option_table(readme)

    documented = []
    for row in rows:
        assert len(row) == 3, row
        name, default, description = row
        assert INLINE_CODE.fullmatch(name), row
        assert INLINE_CODE.fullmatch(default), row
        assert description, row
        documented.append((name[1:-1], default[1:-1]))

    assert documented == SIGNATURE_DEFAULTS


@pytest.mark.parametrize('readme', READMES)
def test_required_options_are_named_above_the_option_table(readme):
    above, _ = option_table(readme)

    assert set(REQUIRED) <= set(INLINE_CODE.findall(above)), above
