"""Codex PC control bridge package."""

from .constants import IS_SHADOW

__all__ = ["__version__"]

__version__ = "1.2.2+shadow.2" if IS_SHADOW else "1.2.2"
