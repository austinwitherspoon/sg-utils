"""Common tools for working with Autodesk Flow Production Tracking (formerly ShotGrid / Shotgun).

``sg_tools`` builds on top of the official ``shotgun_api3`` client and adds helpers for
common tasks, including threaded and ``asyncio``-based querying. :class:`AsyncShotgun` is an
``asyncio``-native client with the same API as ``shotgun_api3.Shotgun``.

Example:
    >>> import sg_tools
    >>> isinstance(sg_tools.__version__, str)
    True
"""

from importlib.metadata import version

from sg_tools.async_shotgun import AsyncShotgun
from sg_tools.thread_safe import DEFAULT_MAX_WORKERS, ThreadSafeShotgun

__all__ = ["DEFAULT_MAX_WORKERS", "AsyncShotgun", "ThreadSafeShotgun", "__version__"]

__version__: str = version("sg-tools")
"""The installed version of ``sg-tools``."""
