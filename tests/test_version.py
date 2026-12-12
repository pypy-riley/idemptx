import importlib
import importlib.metadata

import idemptx


def test_version_is_read_from_the_package_metadata():
    assert idemptx.__version__ == importlib.metadata.version('idemptx')
    # Kept out of __all__, so that `from idemptx import *` does not replace the importing module's own __version__.
    assert '__version__' not in idemptx.__all__


def test_version_without_package_metadata(monkeypatch):
    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, 'version', missing)
    try:
        importlib.reload(idemptx)
        assert idemptx.__version__ == '0+unknown'
    finally:
        monkeypatch.undo()
        importlib.reload(idemptx)
    assert idemptx.__version__ == importlib.metadata.version('idemptx')
