import importlib
import pkgutil

import idemptx
import idemptx.backend
import pytest

import tests.typing

CASES = sorted(module.name for module in pkgutil.iter_modules(tests.typing.__path__))


def exported_class_attributes():
    """The attributes of every class idemptx exports, e.g. RequestInProgressException.default_retry_after."""
    classes = [getattr(module, name) for module in (idemptx, idemptx.backend) for name in module.__all__]
    return {cls: dict(vars(cls)) for cls in classes if isinstance(cls, type)}


def test_typing_cases_are_found():
    assert {'backends', 'decorator', 'exceptions', 'version'} <= set(CASES)


@pytest.mark.parametrize('name', CASES)
def test_typing_case_runs(name):
    # Type checkers check these modules (make typecheck). Importing them checks that they also run, on every Python and
    # FastAPI version that CI tests: in particular, that FastAPI accepts the decorated endpoints as routes. The import
    # must not change idemptx's settings, which the tests that run after it rely on.
    before = exported_class_attributes()
    importlib.import_module(f'tests.typing.{name}')
    assert exported_class_attributes() == before
