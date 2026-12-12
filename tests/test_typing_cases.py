import importlib
import pkgutil

import pytest

import tests.typing

CASES = sorted(module.name for module in pkgutil.iter_modules(tests.typing.__path__))


def test_typing_cases_are_found():
    assert {'backends', 'decorator', 'exceptions', 'version'} <= set(CASES)


@pytest.mark.parametrize('name', CASES)
def test_typing_case_runs(name):
    # Type checkers check these modules (make typecheck). Importing them checks that they also run, on every Python and
    # FastAPI version that CI tests: in particular, that FastAPI accepts the decorated endpoints as routes.
    importlib.import_module(f'tests.typing.{name}')
