"""An ``asyncio`` version of ``shotgun_api3.Shotgun``.

:class:`AsyncShotgun` has the same methods, arguments, results, and errors as
``shotgun_api3.Shotgun``, but its network calls are ``async`` (built on ``httpx2``) so you can
run many queries at once without blocking the event loop.

:class:`AsyncShotgun` is also exported directly from :mod:`sg_tools`.

Example:
    >>> from sg_tools.async_shotgun import AsyncShotgun
    >>> sg = AsyncShotgun("https://example.shotgrid.autodesk.com", connect=False)
    >>> sg.config.server
    'example.shotgrid.autodesk.com'
"""

from sg_tools.async_shotgun._client import DEFAULT_MAX_CONCURRENT_REQUESTS, AsyncShotgun
from sg_tools.async_shotgun._config import AsyncShotgunConfig

__all__ = ["DEFAULT_MAX_CONCURRENT_REQUESTS", "AsyncShotgun", "AsyncShotgunConfig"]
