"""Codex PC control bridge package."""

from .constants import IS_SHADOW

__all__ = ["__version__"]

__version__ = "1.2.3+shadow.3" if IS_SHADOW else "1.2.3"
