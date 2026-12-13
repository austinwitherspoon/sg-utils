"""An ``async`` / ``await`` version of ``shotgun_api3.Shotgun``.

:class:`AsyncShotgun` has the same methods and arguments as ``shotgun_api3.Shotgun``, but
network calls are ``async`` so you can run many queries at once with ``asyncio``.

Example:
    >>> from sg_tools.async_shotgun import AsyncShotgun
    >>> sg = AsyncShotgun("https://example.shotgrid.autodesk.com", connect=False)
    >>> sg.config.server
    'example.shotgrid.autodesk.com'
"""

from sg_tools.async_shotgun._client import DEFAULT_MAX_CONCURRENT_REQUESTS, AsyncShotgun
from sg_tools.async_shotgun._config import AsyncShotgunConfig

__all__ = ["DEFAULT_MAX_CONCURRENT_REQUESTS", "AsyncShotgun", "AsyncShotgunConfig"]
