"""Find translated documentation that has fallen behind its source language."""

from .core import (
    DEFAULT_EXCLUDE,
    Finding,
    Page,
    Report,
    check,
    discover,
    structural_fingerprint,
)

__version__ = "0.1.0"

__all__ = [
    "DEFAULT_EXCLUDE",
    "Finding",
    "Page",
    "Report",
    "check",
    "discover",
    "structural_fingerprint",
    "__version__",
]
