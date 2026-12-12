"""The package version."""

# pyright: strict, reportUnnecessaryTypeIgnoreComment=true

import idemptx
from typing_extensions import assert_type

assert_type(idemptx.__version__, str)
