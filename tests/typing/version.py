"""The package version."""

# pyright: strict, reportUnnecessaryTypeIgnoreComment=true

from typing import assert_type

import idemptx

assert_type(idemptx.__version__, str)
