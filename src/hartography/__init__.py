"""Load a website in Chrome, capture its HAR, and report where it is hosted."""

from importlib.metadata import version

__version__ = version("hartography")

__all__ = ["__version__"]
