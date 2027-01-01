"""Losslessly strip metadata from photos."""

from .errors import PurgeError
from .inspect import inspect, remaining
from .strip import purge

__all__ = ["PurgeError", "inspect", "purge", "remaining"]
