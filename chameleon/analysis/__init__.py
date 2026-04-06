"""Internal analysis helpers used by Chameleon's public analyzer module.

The submodules in this package are implementation details that let the
top-level :mod:`chameleon.analyzer` stay focused on orchestration.
"""

from .common import SAFE_EXCEPTION_NAMES, UnsupportedExecutionError

__all__ = [
    "SAFE_EXCEPTION_NAMES",
    "UnsupportedExecutionError",
]
