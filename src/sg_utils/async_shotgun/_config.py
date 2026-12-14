"""Connection settings for :class:`~sg_utils.AsyncShotgun`.

Example:
    >>> from sg_utils.async_shotgun import AsyncShotgunConfig
    >>> config = AsyncShotgunConfig(lambda: {"api_max_entities_per_page": 250})
    >>> config.set_server_params("https://example.shotgrid.autodesk.com")
    >>> config.scheme, config.server, config.api_path, config.records_per_page
    ('https', 'example.shotgrid.autodesk.com', '/api3/json', 250)
"""

import os
import urllib.parse
from collections.abc import Callable, Mapping
from typing import Any

__all__ = ["AsyncShotgunConfig", "env_int"]

DEFAULT_RECORDS_PER_PAGE = 500
"""Page size used when the server does not report ``api_max_entities_per_page``."""


def env_int(name: str, default: int | None) -> int | None:
    """Read a non-negative integer from an environment variable.

    Args:
        name: The environment variable to read.
        default: The value to return when the variable is unset.

    Returns:
        The integer value of the variable, or ``default`` if it is unset.

    Raises:
        ValueError: If the variable is not an integer, or is negative.

    Example:
        >>> from sg_utils.async_shotgun._config import env_int
        >>> env_int("SG_TOOLS_SURELY_UNSET_VARIABLE", 3000)
        3000
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(
            f"Invalid value '{raw}' found in environment variable {name}, must be int."
        ) from None
    if value < 0:
        raise ValueError(f"Value of {name} must be positive, got '{value}'.")
    return value


class AsyncShotgunConfig:
    """Settings that control how an :class:`~sg_utils.AsyncShotgun` talks to the server.

    Change attributes on a client's ``config`` to tune it after construction, for example
    ``sg.config.timeout_secs = 30``.

    Attributes:
        max_rpc_attempts: How many times a request is attempted when it fails with an SSL error.
        rpc_attempt_interval: Milliseconds to wait between those attempts. Defaults to the
            ``SHOTGUN_API_RETRY_INTERVAL`` environment variable, or 3000.
        timeout_secs: Seconds before a request times out, or ``None`` for no timeout.
        max_connection_idle_secs: Seconds a pooled connection may sit idle before the client
            drops its connections and opens new ones, or ``0``/``None`` to never expire them.
            Defaults to the ``SHOTGUN_API_MAX_CONNECTION_IDLE`` environment variable, or 60.
        api_ver: The API path segment, ``"api3"``.
        convert_datetimes_to_utc: Convert datetimes between local time and UTC.
        api_key: The script's API key, for script authentication.
        script_name: The script's name, for script authentication.
        user_login: The user's login, for user authentication.
        user_password: The user's password, for user authentication.
        auth_token: A two-factor authentication token.
        sudo_as_login: Login of the user whose permissions are applied to every call.
        extra_auth_params: Extra parameters merged into the authentication parameters.
        session_uuid: The browser session to notify of changes made through the API.
        scheme: ``"http"`` or ``"https"``.
        server: The server's host name and optional port.
        api_path: The JSON API path, usually ``/api3/json``.
        raw_http_proxy: The ``http_proxy`` string given to the client.
        proxy_server: The proxy's host name.
        proxy_port: The proxy's port.
        proxy_user: The proxy's user name.
        proxy_pass: The proxy's password.
        session_token: The session token used for session authentication.
        authorization: A ``Basic`` authorization header built from credentials in the URL.
        localized: Ask the server for display names in the user's language.
        ca_certs: Path to a certificate authority bundle, or ``None`` to use the default trust
            store.

    Example:
        >>> from sg_utils.async_shotgun import AsyncShotgunConfig
        >>> config = AsyncShotgunConfig(dict)
        >>> config.timeout_secs = 30
        >>> config.max_rpc_attempts
        3
    """

    def __init__(self, server_info: Callable[[], Mapping[str, Any]]) -> None:
        """Create the default settings.

        Args:
            server_info: Returns the connected server's ``info()`` metadata. It is only called
                when :attr:`records_per_page` is first read.
        """
        self._server_info = server_info
        self.max_rpc_attempts: int = 3
        self.rpc_attempt_interval: int = 3000
        self.timeout_secs: float | None = None
        self.max_connection_idle_secs: float | None = 60
        self.api_ver: str = "api3"
        self.convert_datetimes_to_utc: bool = True
        self._records_per_page: int | None = None
        self.api_key: str | None = None
        self.script_name: str | None = None
        self.user_login: str | None = None
        self.user_password: str | None = None
        self.auth_token: str | None = None
        self.sudo_as_login: str | None = None
        self.extra_auth_params: dict[str, Any] | None = None
        self.session_uuid: str | None = None
        self.scheme: str | None = None
        self.server: str | None = None
        self.api_path: str | None = None
        self.raw_http_proxy: str | None = None
        self.proxy_server: str | None = None
        self.proxy_port: int = 8080
        self.proxy_user: str | None = None
        self.proxy_pass: str | None = None
        self.session_token: str | None = None
        self.authorization: str | None = None
        self.localized: bool = False
        self.ca_certs: str | None = None

    def set_server_params(self, base_url: str) -> None:
        """Set :attr:`scheme`, :attr:`server` and :attr:`api_path` from the site URL.

        Args:
            base_url: The site's URL, such as ``https://example.shotgrid.autodesk.com``.

        Raises:
            ValueError: If the URL does not use ``http`` or ``https``.

        Example:
            >>> from sg_utils.async_shotgun import AsyncShotgunConfig
            >>> config = AsyncShotgunConfig(dict)
            >>> config.set_server_params("http://localhost:8000/sub")
            >>> config.server, config.api_path
            ('localhost:8000', '/api3/json')
        """
        self.scheme, self.server, api_base, _, _ = urllib.parse.urlsplit(base_url)
        if self.scheme not in ("http", "https"):
            raise ValueError(f"base_url must use http or https got '{base_url}'")
        self.api_path = urllib.parse.urljoin(
            urllib.parse.urljoin(api_base or "/", self.api_ver + "/"), "json"
        )

    @property
    def records_per_page(self) -> int:
        """The number of records the server returns per page.

        Read from the server's ``api_max_entities_per_page`` the first time it is needed, with a
        default of 500.

        Returns:
            The page size.
        """
        if self._records_per_page is None:
            reported = self._server_info().get("api_max_entities_per_page")
            self._records_per_page = int(reported) if reported else DEFAULT_RECORDS_PER_PAGE
        return self._records_per_page

    @property
    def proxy_url(self) -> str | None:
        """The proxy URL built from the proxy settings, or ``None`` when no proxy is set.

        Returns:
            A URL such as ``http://user:pass@10.0.0.1:8080``.

        Example:
            >>> from sg_utils.async_shotgun import AsyncShotgunConfig
            >>> config = AsyncShotgunConfig(dict)
            >>> config.proxy_server = "10.0.0.1"
            >>> config.proxy_url
            'http://10.0.0.1:8080'
        """
        if not self.proxy_server:
            return None
        auth = ""
        if self.proxy_user and self.proxy_pass:
            auth = (
                f"{urllib.parse.quote(self.proxy_user, safe='')}:"
                f"{urllib.parse.quote(self.proxy_pass, safe='')}@"
            )
        return f"http://{auth}{self.proxy_server}:{self.proxy_port}"
