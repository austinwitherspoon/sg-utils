"""Simple Python helpers for Autodesk Flow Production Tracking (formerly ShotGrid / Shotgun).

Provides :class:`ThreadSafeShotgun` for sharing one connection across threads, and
:class:`AsyncShotgun` for ``async`` / ``await`` code, and lazy cached queries with
:class:`CachedFind` and :class:`CachedFindOne`.

Example:
    >>> import sg_utils
    >>> isinstance(sg_utils.__version__, str)
    True
"""

from importlib.metadata import version

from sg_utils.async_shotgun import AsyncShotgun
from sg_utils.cache import CachedFind, CachedFindOne
from sg_utils.thread_safe import DEFAULT_MAX_WORKERS, ThreadSafeShotgun

__all__ = [
    "DEFAULT_MAX_WORKERS",
    "AsyncShotgun",
    "CachedFind",
    "CachedFindOne",
    "ThreadSafeShotgun",
    "__version__",
]

__version__: str = version("sg-utils")
"""The installed version of ``sg-utils``."""
