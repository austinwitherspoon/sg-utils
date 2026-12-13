"""Common tools for working with Autodesk Flow Production Tracking (formerly ShotGrid / Shotgun).

``sg_tools`` builds on top of the official ``shotgun_api3`` client and adds helpers for
common tasks, including threaded and ``asyncio``-based querying.

Example:
    >>> import sg_tools
    >>> isinstance(sg_tools.__version__, str)
    True
"""

from importlib.metadata import version

__all__ = ["__version__"]

__version__: str = version("sg-tools")
"""The installed version of ``sg-tools``."""
