"""Losslessly strip metadata from photos."""

from .errors import PurgeError
from .strip import purge

__all__ = ["PurgeError", "purge"]
