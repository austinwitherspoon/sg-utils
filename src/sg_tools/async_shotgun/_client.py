"""The :class:`AsyncShotgun` client for ``asyncio``.

Example:
    .. code-block:: python

        import asyncio
        import os

        from sg_tools import AsyncShotgun


        async def main() -> None:
            async with AsyncShotgun(
                os.environ["SG_URL"],
                script_name=os.environ["SG_SCRIPT_NAME"],
                api_key=os.environ["SG_API_KEY"],
            ) as sg:
                shots, assets = await asyncio.gather(
                    sg.find("Shot", [], ["code"]),
                    sg.find("Asset", [], ["code"]),
                )


        asyncio.run(main())
"""

import asyncio
import base64
import contextvars
import datetime
import http.cookiejar
import importlib.metadata
import json
import logging
import mimetypes
import os
import ssl
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
from collections.abc import Mapping, Sequence
from types import TracebackType
from typing import Any, BinaryIO, Literal, NamedTuple

import httpx2
import shotgun_api3.shotgun
from shotgun_api3.shotgun import (
    AuthenticationFault,
    ClientCapabilities,
    Fault,
    MissingTwoFactorAuthenticationFault,
    ProtocolError,
    ServerCapabilities,
    ShotgunError,
    ShotgunFileDownloadError,
    ShotgunThumbnailNotReady,
    UserCredentialsNotAllowedForOxygenAuthenticationFault,
    UserCredentialsNotAllowedForSSOAuthenticationFault,
    _optimize_filter_field,
    _translate_filters,
)

from sg_tools.async_shotgun._config import AsyncShotgunConfig, env_int
from sg_tools.async_shotgun._http import form_fields, keepalive_socket_options
from sg_tools.async_shotgun._transform import (
    dict_to_extra_data,
    dict_to_list,
    transform_inbound,
    transform_outbound,
)
from sg_tools.async_shotgun._types import Entity, Filters, JSONValue, SortSpec

__all__ = ["AsyncShotgun"]

LOG = logging.getLogger(__name__)

_SG_TOOLS_VERSION = importlib.metadata.version("sg-tools")

DEFAULT_MAX_CONCURRENT_REQUESTS = 10
"""Default maximum number of requests running at the same time."""

_ERR_AUTH = 102
_ERR_2FA = 106
_ERR_SSO = 108
_ERR_OXYGEN = 110
_THUMBNAIL_FIELDS = frozenset({"thumb_image", "filmstrip_thumb_image", "image", "filmstrip_image"})
_FILMSTRIP_FIELDS = frozenset({"filmstrip_thumb_image", "filmstrip_image"})


class _Credentials(NamedTuple):
    """User credentials that temporarily replace the configured ones for one task."""

    login: str
    password: str
    auth_token: str | None


_CREDENTIAL_OVERRIDE: contextvars.ContextVar[tuple[object, _Credentials] | None] = (
    contextvars.ContextVar("sg_tools_async_shotgun_credentials", default=None)
)
"""Per-task override used by :meth:`AsyncShotgun.authenticate_human_user`.

A context variable (rather than mutating ``config``) keeps the override from leaking into other
tasks that use the same client concurrently.
"""


class _HTTPResult(NamedTuple):
    """The parts of an HTTP response the RPC layer uses."""

    status: tuple[int, str]
    headers: dict[str, str]
    body: bytes


def _guess_content_type(filename: str) -> str:
    """Guess a file's MIME type from its name.

    Args:
        filename: The file's name.

    Returns:
        The MIME type, or ``application/octet-stream`` if unknown. ``shotgun_api3`` registers
        the ``.webm`` and ``.mp4`` types on import, which some systems lack.
    """
    return mimetypes.guess_type(filename)[0] or "application/octet-stream"


def _read_file(path: str) -> tuple[bytes, str]:
    """Read a whole file and guess its MIME type. Blocking: run it in a thread.

    Args:
        path: The file to read.

    Returns:
        The file's bytes and MIME type.
    """
    with open(path, "rb") as handle:
        data = handle.read()
    return data, _guess_content_type(path)


def _open_binary(path: str, mode: Literal["rb", "wb"]) -> BinaryIO:
    """Open a file in binary mode. Blocking: run it in a thread.

    Args:
        path: The file to open.
        mode: ``"rb"`` to read or ``"wb"`` to write.

    Returns:
        The open file.
    """
    return open(path, mode)


def _file_status(path: str) -> tuple[str, bool, int]:
    """Resolve ``path`` and check that it is a file. Blocking: run it in a thread.

    Args:
        path: The path to check; ``~`` is expanded.

    Returns:
        ``(absolute_path, is_file, size)``, with a size of 0 when it is not a file.
    """
    path = os.path.abspath(os.path.expanduser(path or ""))
    if not os.path.isfile(path):
        return path, False, 0
    return path, True, os.path.getsize(path)


def _is_ssl_error(error: BaseException) -> bool:
    """Return whether ``error`` was caused by an SSL failure.

    Args:
        error: The exception raised by the HTTP client.

    Returns:
        ``True`` if it, or an exception in its cause chain, is an :class:`ssl.SSLError`.
    """
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def _parse_upload_result(result: str) -> int:
    """Read the attachment id from a ``1:<id>`` upload response.

    Args:
        result: The server's response text.

    Returns:
        The attachment id.
    """
    return int(result.split(":", 2)[1].split("\n", 1)[0])


class AsyncShotgun:
    """An ``async`` / ``await`` client for Autodesk Flow Production Tracking (ShotGrid / Shotgun).

    Has the same methods, arguments, results, and errors as :class:`shotgun_api3.Shotgun`,
    with ``async`` network calls so you can run many queries at once using :func:`asyncio.gather`.

    Use ``async with`` so the client connects on entry and closes cleanly when done. At most
    ``max_concurrent_requests`` (default 10) run at the same time. Use each client from one
    event loop only.

    Attributes:
        config: Settings for timeouts, retries, and connection options.
        client_caps: Capabilities of the machine running the client.
        base_url: The site URL, lower-cased.

    Example:
        .. code-block:: python

            import os

            from sg_tools import AsyncShotgun

            async with AsyncShotgun(
                os.environ["SG_URL"],
                script_name=os.environ["SG_SCRIPT_NAME"],
                api_key=os.environ["SG_API_KEY"],
            ) as sg:
                project = await sg.create("Project", {"name": "Demo"})
                shot = await sg.create("Shot", {"code": "sh010", "project": project})
                found = await sg.find_one("Shot", [["id", "is", shot["id"]]], ["code"])
    """

    _MULTIPART_UPLOAD_CHUNK_SIZE = 20_000_000
    MAX_ATTEMPTS = 3
    """Attempts for requests that are retried on server errors."""
    BACKOFF = 0.75
    """Seconds to wait before a retry, multiplied by the attempt number."""

    def __init__(
        self,
        base_url: str,
        script_name: str | None = None,
        api_key: str | None = None,
        convert_datetimes_to_utc: bool = True,
        http_proxy: str | None = None,
        connect: bool = True,
        ca_certs: str | None = None,
        login: str | None = None,
        password: str | None = None,
        sudo_as_login: str | None = None,
        session_token: str | None = None,
        auth_token: str | None = None,
        *,
        max_concurrent_requests: int = DEFAULT_MAX_CONCURRENT_REQUESTS,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        """Create a client. No network I/O happens until the client is used.

        Args:
            base_url: The site URL, such as ``https://example.shotgrid.autodesk.com``.
            script_name: The API script's name, for script authentication. Requires
                ``api_key``.
            api_key: The API script's key, for script authentication. Requires ``script_name``.
            convert_datetimes_to_utc: Convert datetimes between local time and UTC. When false,
                datetimes are sent and returned in UTC.
            http_proxy: A proxy for every request, as ``[user:password@]host[:port]``. The port
                defaults to 8080.
            connect: Contact the server when the client is entered with ``async with``, to check
                it is reachable and compatible.
            ca_certs: A certificate authority bundle to verify the server with. Defaults to the
                ``SHOTGUN_API_CACERTS`` environment variable, then to the default trust store.
            login: A user's login, for user authentication. Requires ``password``.
            password: A user's password, for user authentication. Requires ``login``.
            sudo_as_login: Login of a user whose permissions are applied to every call.
            session_token: An existing session token, for session authentication.
            auth_token: A two-factor authentication token. Requires ``login`` and ``password``;
                the client swaps it for a session token before its first authenticated call.
            max_concurrent_requests: The most requests this client sends at once.
            transport: An ``httpx2`` transport to send requests through instead of the network,
                for example :class:`httpx2.MockTransport` in tests. The client does not close it.

        Raises:
            ValueError: If the credentials are inconsistent, the URL or proxy is invalid, an
                environment variable is invalid, or ``max_concurrent_requests`` is below 1.
        """
        self._check_credentials(script_name, api_key, login, password, session_token, auth_token)
        if not any([session_token, script_name, api_key, login, password]) and connect:
            raise ValueError("must provide login/password, session_token or script_name/api_key")
        if max_concurrent_requests < 1:
            raise ValueError("max_concurrent_requests must be at least 1")

        self.config: AsyncShotgunConfig = AsyncShotgunConfig(lambda: self.server_info)
        self.config.api_key = api_key
        self.config.script_name = script_name
        self.config.user_login = login
        self.config.user_password = password
        self.config.auth_token = auth_token
        self.config.session_token = session_token
        self.config.sudo_as_login = sudo_as_login
        self.config.convert_datetimes_to_utc = convert_datetimes_to_utc
        self.config.raw_http_proxy = http_proxy
        self.config.rpc_attempt_interval = env_int("SHOTGUN_API_RETRY_INTERVAL", 3000) or 0
        self.config.max_connection_idle_secs = env_int("SHOTGUN_API_MAX_CONNECTION_IDLE", 60)
        if os.environ.get("SHOTGUN_API_DISABLE_ENTITY_OPTIMIZATION", "0").strip().lower() == "1":
            # The flag is global in shotgun_api3, whose filter helpers read it; set it the same way.
            shotgun_api3.shotgun.SHOTGUN_API_DISABLE_ENTITY_OPTIMIZATION = True
        self.config.ca_certs = self._get_certs_file(ca_certs)

        self.base_url = (base_url or "").lower()
        self.config.set_server_params(self.base_url)
        # Split the original-case URL so credentials in it keep their case.
        url_auth, self.config.server = self._split_url(base_url)
        if url_auth:
            encoded = base64.b64encode(urllib.parse.unquote(url_auth).encode("utf-8"))
            self.config.authorization = "Basic " + encoded.decode("utf-8")
        if http_proxy:
            self._set_proxy(http_proxy)

        self.client_caps: ClientCapabilities = ClientCapabilities()
        self._user_agents: list[str] = []
        self.reset_user_agent()

        self._connect_on_enter = connect
        self._transport = transport
        self._server_caps: ServerCapabilities | None = None
        self._client: httpx2.AsyncClient | None = None
        self._connection_last_used: float | None = None
        self._in_flight = 0
        self._max_concurrent_requests = max_concurrent_requests
        self._request_slots = asyncio.Semaphore(max_concurrent_requests)
        self._connection_lock = asyncio.Lock()
        self._caps_lock = asyncio.Lock()
        self._auth_lock = asyncio.Lock()
        self._auth_token_pending = auth_token is not None

    @staticmethod
    def _check_credentials(
        script_name: str | None,
        api_key: str | None,
        login: str | None,
        password: str | None,
        session_token: str | None,
        auth_token: str | None,
    ) -> None:
        """Check that the authentication arguments are consistent.

        Args:
            script_name: The script name argument.
            api_key: The API key argument.
            login: The login argument.
            password: The password argument.
            session_token: The session token argument.
            auth_token: The two-factor token argument.

        Raises:
            ValueError: If the arguments mix authentication methods or are incomplete.
        """
        has_script = script_name is not None or api_key is not None
        has_user = login is not None or password is not None
        if session_token is not None:
            if has_script:
                raise ValueError("cannot provide both session_token and script_name/api_key")
            if has_user:
                raise ValueError("cannot provide both session_token and login/password")
        if has_user:
            if has_script:
                raise ValueError("cannot provide both login/password and script_name/api_key")
            if login is None:
                raise ValueError("password provided without login")
            if password is None:
                raise ValueError("login provided without password")
        if has_script:
            if script_name is None:
                raise ValueError("api_key provided without script_name")
            if api_key is None:
                raise ValueError("script_name provided without api_key")
        # An auth_token needs login/password, which already exclude script credentials above.
        if auth_token is not None and (login is None or password is None):
            raise ValueError("must provide a user login and password with an auth_token")

    def _set_proxy(self, http_proxy: str) -> None:
        """Parse an ``[user:password@]host[:port]`` proxy string into the config.

        Args:
            http_proxy: The proxy string.

        Raises:
            ValueError: If the proxy credentials or port are invalid.
        """
        # Split from the end, since the password may contain "@".
        parts = http_proxy.rsplit("@", 1)
        if len(parts) > 1:
            if ":" not in parts[0]:
                raise ValueError(
                    f"Invalid http_proxy address '{http_proxy}'. Credentials must be given as "
                    "'user:password@'."
                )
            self.config.proxy_user, self.config.proxy_pass = parts[0].split(":", 1)
            proxy_server = parts[1]
        else:
            proxy_server = http_proxy
        netloc = proxy_server.split(":", 1)
        self.config.proxy_server = netloc[0]
        if len(netloc) > 1:
            try:
                self.config.proxy_port = int(netloc[1])
            except ValueError:
                raise ValueError(
                    f"Invalid http_proxy address '{http_proxy}'. Valid format is "
                    "'123.456.789.012' or '123.456.789.012:3456'. If no port is specified, a "
                    f"default of {self.config.proxy_port} will be used."
                ) from None

    @staticmethod
    def _split_url(base_url: str) -> tuple[str | None, str | None]:
        """Split a URL into its ``user[:password]`` part and its ``host[:port]``.

        Args:
            base_url: The site URL.

        Returns:
            The credentials (or ``None``) and the host with its port, if any.
        """
        results = urllib.parse.urlparse(base_url)
        server = results.hostname
        if results.port:
            server = f"{server}:{results.port}"
        auth = None
        if results.username:
            auth = results.username
            if results.password:
                auth = f"{auth}:{results.password}"
        return auth, server

    @staticmethod
    def _get_certs_file(ca_certs: str | None) -> str | None:
        """Choose the certificate authority bundle to verify the server with.

        Args:
            ca_certs: The bundle passed to the constructor.

        Returns:
            ``ca_certs`` if given, else the ``SHOTGUN_API_CACERTS`` environment variable, else
            ``None`` to use the default trust store.
        """
        if ca_certs is not None:
            return ca_certs
        return os.environ.get("SHOTGUN_API_CACERTS")

    # ------------------------------------------------------------------------------------------
    # Context manager and connection

    async def __aenter__(self) -> "AsyncShotgun":
        """Connect (when ``connect=True``) and return the client.

        Returns:
            This client.
        """
        if self._connect_on_enter:
            await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the client's connections.

        Args:
            exc_type: The type of the exception that ended the block, if any.
            exc: The exception that ended the block, if any.
            traceback: The exception's traceback, if any.
        """
        await self.close()

    @property
    def server_info(self) -> dict[str, Any]:
        """The server's ``info()`` metadata, cached from the first call that needed it.

        Raises:
            ShotgunError: If the client has not talked to the server yet; await
                :meth:`connect` (or enter the client with ``async with``) first.

        Example:
            .. code-block:: python

                await sg.connect()
                print(sg.server_info["version"])
        """
        return self.server_caps.server_info

    @property
    def server_caps(self) -> ServerCapabilities:
        """The capabilities of the connected server, cached from the first call that needed them.

        Raises:
            ShotgunError: If the client has not talked to the server yet; await
                :meth:`connect` (or enter the client with ``async with``) first.

        Example:
            .. code-block:: python

                await sg.connect()
                print(sg.server_caps.version)
        """
        caps = self._server_caps
        if caps is None or caps.host != self.config.server:
            raise ShotgunError(
                "The server's capabilities are not loaded yet. Await connect(), or use the "
                "client with 'async with', before reading server_caps or server_info."
            )
        return caps

    async def _get_server_caps(self) -> ServerCapabilities:
        """Return the server's capabilities, fetching them once if needed.

        Returns:
            The server's capabilities.
        """
        caps = self._server_caps
        if caps is not None and caps.host == self.config.server:
            return caps
        async with self._caps_lock:
            caps = self._server_caps
            if caps is None or caps.host != self.config.server:
                caps = ServerCapabilities(self.config.server or "", await self.info())
                self._server_caps = caps
            return caps

    async def connect(self) -> None:
        """Connect to the server and check that it is compatible.

        The client connects on demand, so this is only needed to check the connection up front.
        It also swaps a two-factor ``auth_token`` for a session token.

        Raises:
            ShotgunError: If the server is not compatible.

        Example:
            .. code-block:: python

                sg = AsyncShotgun(url, script_name=name, api_key=key)
                await sg.connect()
        """
        await self._get_connection()
        info = await self.info()
        if self._server_caps is None or self._server_caps.host != self.config.server:
            self._server_caps = ServerCapabilities(self.config.server or "", info)
        await self._exchange_auth_token()

    async def close(self) -> None:
        """Close the client's connections. The client reconnects if it is used again.

        Example:
            .. code-block:: python

                await sg.close()
        """
        client, self._client = self._client, None
        self._connection_last_used = None
        if client is not None and self._transport is None:
            await client.aclose()

    async def _get_connection(self, replace_stale: bool = False) -> httpx2.AsyncClient:
        """Return the HTTP client, creating it (or replacing a stale one) as needed.

        Args:
            replace_stale: Replace an idle client while the current request slot is in flight.

        Returns:
            The HTTP client.
        """
        async with self._connection_lock:
            if self._client is not None and self._is_connection_stale(
                allow_current_request=replace_stale
            ):
                LOG.debug(
                    "Connection has been idle for more than %s seconds, reconnecting.",
                    self.config.max_connection_idle_secs,
                )
                await self.close()
            if self._client is None:
                self._client = await asyncio.to_thread(self._build_client)
            return self._client

    def _build_client(self) -> httpx2.AsyncClient:
        """Create the HTTP client. Blocking (it loads certificates): run it in a thread.

        Returns:
            A new HTTP client.
        """
        transport = self._transport
        if transport is None:
            verify: ssl.SSLContext | bool = True
            if self.config.ca_certs:
                verify = ssl.create_default_context(cafile=self.config.ca_certs)
            limits = httpx2.Limits(
                max_connections=self._max_concurrent_requests,
                max_keepalive_connections=self._max_concurrent_requests,
                keepalive_expiry=self.config.max_connection_idle_secs or None,
            )
            proxy = self.config.proxy_url
            transport = httpx2.AsyncHTTPTransport(
                verify=verify,
                trust_env=False,
                limits=limits,
                proxy=httpx2.Proxy(proxy) if proxy else None,
                socket_options=keepalive_socket_options(),
            )
        # Like shotgun_api3, never store or replay cookies from responses.
        cookies = httpx2.Cookies(
            http.cookiejar.CookieJar(http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))
        )
        return httpx2.AsyncClient(
            transport=transport, cookies=cookies, trust_env=False, follow_redirects=False
        )

    def _is_connection_stale(self, allow_current_request: bool = False) -> bool:
        """Return whether the idle connections should be replaced instead of reused.

        Args:
            allow_current_request: Allow replacement when only the current request is in flight.

        Returns:
            ``True`` if no other request is in flight and the client has been idle for at least
            ``config.max_connection_idle_secs``.
        """
        max_idle = self.config.max_connection_idle_secs
        if not max_idle or self._connection_last_used is None:
            return False
        if allow_current_request:
            if self._in_flight > 1:
                return False
        elif self._in_flight:
            return False
        return (time.monotonic() - self._connection_last_used) >= max_idle

    def _timeout(self) -> httpx2.Timeout:
        """Return the request timeout from ``config.timeout_secs``.

        Returns:
            The timeout for a request.
        """
        return httpx2.Timeout(self.config.timeout_secs)

    def _url(self, path: str) -> str:
        """Build an absolute URL on the server.

        Args:
            path: The path, optionally with a query string.

        Returns:
            The absolute URL.
        """
        return urllib.parse.urlunparse(
            (self.config.scheme, self.config.server, path, None, None, None)
        )

    # ------------------------------------------------------------------------------------------
    # Reading

    async def info(self) -> dict[str, Any]:
        """Get API metadata from the server. Does not need authentication.

        Returns:
            The server metadata, such as ``{"version": [8, 50, 0], ...}``. Beyond ``version``
            and ``full_version``, treat the keys as unsupported internals.

        Example:
            .. code-block:: python

                info = await sg.info()
                print(info["version"])
        """
        return await self._call_rpc("info", None, include_auth_params=False)

    async def find_one(
        self,
        entity_type: str,
        filters: Filters,
        fields: Sequence[str] | None = None,
        order: SortSpec | None = None,
        filter_operator: str | None = None,
        retired_only: bool = False,
        include_archived_projects: bool = True,
        additional_filter_presets: Sequence[Mapping[str, Any]] | None = None,
    ) -> Entity | None:
        """Find the first entity matching the filters.

        Args:
            entity_type: The entity type to search, such as ``"Shot"``.
            filters: The filter conditions. See :meth:`find`.
            fields: The fields to return. Defaults to ``["id"]``; ``type`` and ``id`` are
                always returned.
            order: How to sort the results. See :meth:`find`.
            filter_operator: ``"all"`` (the default) or ``"any"``.
            retired_only: Return only retired entities.
            include_archived_projects: Include entities in archived projects.
            additional_filter_presets: Server-side filter presets. See :meth:`find`.

        Returns:
            The first matching entity, or ``None`` if nothing matches.

        Example:
            .. code-block:: python

                shot = await sg.find_one("Shot", [["code", "is", "sh010"]], ["code"])
        """
        results = await self.find(
            entity_type,
            filters,
            fields,
            order,
            filter_operator,
            1,
            retired_only,
            include_archived_projects=include_archived_projects,
            additional_filter_presets=additional_filter_presets,
        )
        return results[0] if results else None

    async def find(
        self,
        entity_type: str,
        filters: Filters,
        fields: Sequence[str] | None = None,
        order: SortSpec | None = None,
        filter_operator: str | None = None,
        limit: int = 0,
        retired_only: bool = False,
        page: int = 0,
        include_archived_projects: bool = True,
        additional_filter_presets: Sequence[Mapping[str, Any]] | None = None,
    ) -> list[Entity]:
        """Find entities matching the filters, following pages as needed.

        Args:
            entity_type: The entity type to search, such as ``"Shot"``.
            filters: A list of conditions such as ``[["code", "is", "sh010"]]``, which may
                include nested ``{"filter_operator": "any", "filters": [...]}`` groups, or an
                already-translated filter dictionary.
            fields: The fields to return. Defaults to ``["id"]``; ``type`` and ``id`` are
                always returned. Dotted paths such as ``"project.Project.name"`` are allowed.
            order: How to sort, such as ``[{"field_name": "code", "direction": "desc"}]``.
                Defaults to ascending ``id``.
            filter_operator: ``"all"`` (the default) or ``"any"``. Only valid with a list of
                filters.
            limit: The most entities to return; ``0`` returns all.
            retired_only: Return only retired entities instead of only active ones.
            page: Return only this page of ``limit``-sized results (counting from 1); ``0``
                returns every page.
            include_archived_projects: Include entities in archived projects.
            additional_filter_presets: Server-side filter presets, such as
                ``[{"preset_name": "LATEST", "latest_by": "ENTITIES_CREATED_AT"}]``.

        Returns:
            The matching entities.

        Raises:
            ValueError: If ``limit`` or ``page`` is negative or not an integer.
            ShotgunError: If ``filter_operator`` is used with a filter dictionary, or the server
                is too old for an option.

        Example:
            .. code-block:: python

                shots = await sg.find(
                    "Shot",
                    [["project", "is", {"type": "Project", "id": 4}]],
                    ["code", "sg_status_list"],
                    order=[{"field_name": "code", "direction": "asc"}],
                )
        """
        if not isinstance(limit, int) or limit < 0:
            raise ValueError("limit parameter must be a positive integer")
        if not isinstance(page, int) or page < 0:
            raise ValueError("page parameter must be a positive integer")

        translated: Mapping[str, Any]
        if isinstance(filters, (list, tuple)):
            translated = _translate_filters(filters, filter_operator)
        elif isinstance(filters, Mapping):
            if filter_operator:
                raise ShotgunError(
                    "Deprecated: Use of filter_operator for find() is not valid any more. "
                    "See the documentation on find()"
                )
            translated = filters
        else:
            raise ShotgunError(f"Invalid filters, expected a list, tuple or dict, got {filters}")

        caps = await self._get_server_caps()
        if not include_archived_projects:
            caps.ensure_include_archived_projects()
        if additional_filter_presets:
            caps.ensure_support_for_additional_filter_presets()

        params = self._construct_read_parameters(
            entity_type,
            fields,
            translated,
            retired_only,
            order,
            include_archived_projects,
            additional_filter_presets,
        )
        if caps.ensure_return_image_urls_support():
            params["api_return_image_urls"] = True
        without_counts = caps.ensure_paging_info_without_counts_support()
        paging_info_param = (
            "return_paging_info_without_counts" if without_counts else "return_paging_info"
        )
        params[paging_info_param] = False

        if limit and limit <= self.config.records_per_page:
            params["paging"]["entities_per_page"] = limit
            # A single page is enough, so use the faster single-page request.
            if page == 0:
                page = 1

        if page != 0:
            params["paging"]["current_page"] = page
            result = await self._call_rpc("read", params)
            return await self._parse_records(result.get("entities", []))

        params[paging_info_param] = True
        records: list[Entity] = []
        if without_counts:
            while True:
                result = await self._call_rpc("read", params)
                records.extend(result.get("entities"))
                if limit and len(records) >= limit:
                    records = records[:limit]
                    break
                if not result["paging_info"]["has_next_page"]:
                    break
                params["paging"]["current_page"] += 1
        else:
            result = await self._call_rpc("read", params)
            while result.get("entities"):
                records.extend(result.get("entities"))
                if limit and len(records) >= limit:
                    records = records[:limit]
                    break
                if len(records) == result["paging_info"]["entity_count"]:
                    break
                params["paging"]["current_page"] += 1
                result = await self._call_rpc("read", params)
        return await self._parse_records(records)

    def _construct_read_parameters(
        self,
        entity_type: str,
        fields: Sequence[str] | None,
        filters: Mapping[str, Any],
        retired_only: bool,
        order: SortSpec | None,
        include_archived_projects: bool,
        additional_filter_presets: Sequence[Mapping[str, Any]] | None,
    ) -> dict[str, Any]:
        """Build the parameters of a ``read`` call.

        Args:
            entity_type: The entity type to read.
            fields: The fields to return.
            filters: The translated filters.
            retired_only: Read only retired entities.
            order: How to sort.
            include_archived_projects: Include entities in archived projects.
            additional_filter_presets: Server-side filter presets.

        Returns:
            The ``read`` parameters.
        """
        params: dict[str, Any] = {
            "type": entity_type,
            "return_fields": list(fields) if fields else ["id"],
            "filters": filters,
            "return_only": "retired" if retired_only else "active",
            "paging": {"entities_per_page": self.config.records_per_page, "current_page": 1},
        }
        if additional_filter_presets:
            params["additional_filter_presets"] = additional_filter_presets
        if include_archived_projects is False:
            # The server defaults to True, so only send it when False.
            params["include_archived_projects"] = False
        if order:
            params["sorts"] = [
                {
                    "field_name": sort["column"] if "column" in sort else sort["field_name"],
                    "direction": sort.get("direction", "asc"),
                }
                for sort in order
            ]
        return params

    async def summarize(
        self,
        entity_type: str,
        filters: Filters,
        summary_fields: Sequence[Mapping[str, str]],
        filter_operator: str | None = None,
        grouping: list[dict[str, str]] | None = None,
        include_archived_projects: bool = True,
    ) -> dict[str, Any]:
        """Summarize field values over the entities matching the filters, like the web UI does.

        Args:
            entity_type: The entity type to summarize.
            filters: The filter conditions, as for :meth:`find`.
            summary_fields: What to summarize, such as ``[{"field": "id", "type": "count"}]``.
            filter_operator: ``"all"`` (the default) or ``"any"``.
            grouping: How to group results, such as
                ``[{"field": "sg_asset_type", "type": "exact", "direction": "asc"}]``.
            include_archived_projects: Include entities in archived projects.

        Returns:
            A dictionary with ``summaries`` for the whole result and ``groups`` per group.

        Raises:
            ValueError: If ``grouping`` is not a list.

        Example:
            .. code-block:: python

                result = await sg.summarize(
                    "Asset",
                    [["project", "is", {"type": "Project", "id": 4}]],
                    [{"field": "id", "type": "count"}],
                )
                print(result["summaries"]["id"])
        """
        if not isinstance(grouping, list) and grouping is not None:
            raise ValueError("summarize() 'grouping' parameter must be a list or None")
        if isinstance(filters, (list, tuple)):
            filters = _translate_filters(filters, filter_operator)
        if not include_archived_projects:
            (await self._get_server_caps()).ensure_include_archived_projects()

        params: dict[str, Any] = {
            "type": entity_type,
            "summaries": summary_fields,
            "filters": filters,
        }
        if include_archived_projects is False:
            params["include_archived_projects"] = False
        if grouping is not None:
            params["grouping"] = grouping
        return await self._call_rpc("summarize", params)

    # ------------------------------------------------------------------------------------------
    # Writing

    async def create(
        self,
        entity_type: str,
        data: Mapping[str, Any],
        return_fields: Sequence[str] | None = None,
    ) -> Entity:
        """Create an entity.

        Args:
            entity_type: The entity type to create, such as ``"Shot"``.
            data: The field values to set. ``image`` and ``filmstrip_image`` may be paths to
                local files, which are uploaded as thumbnails.
            return_fields: Extra fields to return. Defaults to ``["id"]``.

        Returns:
            The new entity, with ``type``, ``id``, the fields set and the requested fields.

        Raises:
            ShotgunError: If the server is too old for filmstrip thumbnails.

        Example:
            .. code-block:: python

                shot = await sg.create(
                    "Shot", {"code": "sh010", "project": {"type": "Project", "id": 4}}
                )
        """
        data = dict(data)
        upload_image = data.pop("image", None)
        upload_filmstrip_image = None
        if "filmstrip_image" in data:
            await self._ensure_server_version((3, 1, 0), "Filmstrip thumbnail support", "3.1")
            upload_filmstrip_image = data.pop("filmstrip_image")

        params = {
            "type": entity_type,
            "fields": dict_to_list(data),
            "return_fields": list(return_fields) if return_fields else ["id"],
        }
        record = await self._call_rpc("create", params, first=True)
        result = (await self._parse_records(record))[0]
        await self._upload_new_thumbnails(entity_type, result, upload_image, upload_filmstrip_image)
        return result

    async def update(
        self,
        entity_type: str,
        entity_id: int,
        data: Mapping[str, Any],
        multi_entity_update_modes: Mapping[str, str] | None = None,
    ) -> Entity:
        """Update an entity's fields.

        Args:
            entity_type: The entity's type.
            entity_id: The entity's id.
            data: The field values to set. ``image`` and ``filmstrip_image`` may be paths to
                local files, which are uploaded as thumbnails; ``image=None`` clears the
                thumbnail.
            multi_entity_update_modes: For multi-entity fields, ``"set"`` (the default),
                ``"add"`` or ``"remove"``, such as ``{"shots": "add"}``.

        Returns:
            The fields that were updated, plus ``type`` and ``id``.

        Raises:
            ShotgunError: If the server is too old for filmstrip thumbnails.

        Example:
            .. code-block:: python

                await sg.update("Shot", 1, {"sg_status_list": "ip"})
                await sg.update(
                    "Asset",
                    2,
                    {"shots": [{"type": "Shot", "id": 1}]},
                    multi_entity_update_modes={"shots": "add"},
                )
        """
        data = dict(data)
        upload_image = data.pop("image") if data.get("image") is not None else None
        upload_filmstrip_image = None
        if "filmstrip_image" in data:
            await self._ensure_server_version((3, 1, 0), "Filmstrip thumbnail support", "3.1")
            upload_filmstrip_image = data.pop("filmstrip_image")

        if data:
            params = self._translate_update_params(
                entity_type, entity_id, data, multi_entity_update_modes
            )
            record = await self._call_rpc("update", params)
            result = (await self._parse_records(record))[0]
        else:
            result = {"id": entity_id, "type": entity_type}
        await self._upload_new_thumbnails(entity_type, result, upload_image, upload_filmstrip_image)
        return result

    async def _upload_new_thumbnails(
        self,
        entity_type: str,
        result: Entity,
        image: str | None,
        filmstrip_image: str | None,
    ) -> None:
        """Upload thumbnails given to :meth:`create` or :meth:`update` and add their URLs.

        Args:
            entity_type: The entity's type.
            result: The created or updated entity; its ``image`` and ``filmstrip_image`` are set.
            image: Path of a thumbnail to upload, if any.
            filmstrip_image: Path of a filmstrip thumbnail to upload, if any.
        """
        filters = [["id", "is", result.get("id")]]
        if image:
            await self.upload_thumbnail(entity_type, result["id"], image)
            found = await self.find_one(entity_type, filters, fields=["image"])
            result["image"] = (found or {}).get("image")
        if filmstrip_image:
            await self.upload_filmstrip_thumbnail(entity_type, result["id"], filmstrip_image)
            found = await self.find_one(entity_type, filters, fields=["filmstrip_image"])
            result["filmstrip_image"] = (found or {}).get("filmstrip_image")

    def _translate_update_params(
        self,
        entity_type: str,
        entity_id: int,
        data: Mapping[str, Any],
        multi_entity_update_modes: Mapping[str, str] | None,
    ) -> dict[str, Any]:
        """Build the parameters of an ``update`` call.

        Args:
            entity_type: The entity's type.
            entity_id: The entity's id.
            data: The field values to set.
            multi_entity_update_modes: Update modes for multi-entity fields.

        Returns:
            The ``update`` parameters.
        """
        fields = dict_to_list(
            data,
            extra_data=dict_to_extra_data(multi_entity_update_modes, "multi_entity_update_mode"),
        )
        if not shotgun_api3.shotgun.SHOTGUN_API_DISABLE_ENTITY_OPTIMIZATION:
            fields = [
                {key: _optimize_filter_field(value) for key, value in field.items()}
                for field in fields
            ]
        return {"type": entity_type, "id": entity_id, "fields": fields}

    async def delete(self, entity_type: str, entity_id: int) -> bool:
        """Retire (soft-delete) an entity. Revive it with :meth:`revive`.

        Args:
            entity_type: The entity's type.
            entity_id: The entity's id.

        Returns:
            ``True`` if the entity was retired, ``False`` if it already was.

        Raises:
            Fault: If the entity does not exist.

        Example:
            .. code-block:: python

                await sg.delete("Shot", 2557)
        """
        return await self._call_rpc("delete", {"type": entity_type, "id": entity_id})

    async def revive(self, entity_type: str, entity_id: int) -> bool:
        """Revive a retired entity.

        Args:
            entity_type: The entity's type.
            entity_id: The entity's id.

        Returns:
            ``True`` if the entity was revived, ``False`` if it was not retired.

        Example:
            .. code-block:: python

                await sg.revive("Shot", 2557)
        """
        return await self._call_rpc("revive", {"type": entity_type, "id": entity_id})

    async def batch(self, requests: list[dict[str, Any]]) -> list[Any]:
        """Run several creates, updates and deletes in one transaction.

        Either every request succeeds or none does.

        Args:
            requests: One dictionary per request, each with a ``request_type`` of ``"create"``,
                ``"update"`` or ``"delete"`` and an ``entity_type``. Creates need ``data`` (and
                may give ``return_fields``); updates need ``entity_id`` and ``data`` (and may
                give ``multi_entity_update_modes``); deletes need ``entity_id``.

        Returns:
            One result per request: the entity for creates and updates, ``True`` for deletes.

        Raises:
            ShotgunError: If ``requests`` is not a list, or a request is invalid.

        Example:
            .. code-block:: python

                await sg.batch(
                    [
                        {"request_type": "create", "entity_type": "Shot", "data": {"code": "a"}},
                        {"request_type": "delete", "entity_type": "Shot", "entity_id": 7},
                    ]
                )
        """
        if not isinstance(requests, list):
            raise ShotgunError(f"batch() expects a list.  Instead was sent a {type(requests)}")
        if not requests:
            return []

        calls = []
        for req in requests:
            self._require_keys("Batched request", ["request_type", "entity_type"], req)
            request_type = req["request_type"]
            params: dict[str, Any] = {"request_type": request_type, "type": req["entity_type"]}
            if request_type == "create":
                self._require_keys("Batched create request", ["data"], req)
                params["fields"] = dict_to_list(req["data"])
                params["return_fields"] = req.get("return_fields") or ["id"]
            elif request_type == "update":
                self._require_keys("Batched update request", ["entity_id", "data"], req)
                params["id"] = req["entity_id"]
                params["fields"] = dict_to_list(
                    req["data"],
                    extra_data=dict_to_extra_data(
                        req.get("multi_entity_update_modes"), "multi_entity_update_mode"
                    ),
                )
                if "multi_entity_update_mode" in req:
                    params["multi_entity_update_mode"] = req["multi_entity_update_mode"]
            elif request_type == "delete":
                self._require_keys("Batched delete request", ["entity_id"], req)
                params["id"] = req["entity_id"]
            else:
                raise ShotgunError(f"Invalid request_type '{request_type}' for batch")
            calls.append(params)
        return await self._parse_records(await self._call_rpc("batch", calls))

    @staticmethod
    def _require_keys(message: str, required: Sequence[str], data: Mapping[str, Any]) -> None:
        """Check that a batch request has the keys it needs.

        Args:
            message: Describes the request, for the error message.
            required: The keys that must be present.
            data: The request.

        Raises:
            ShotgunError: If a key is missing.
        """
        missing = [key for key in required if key not in data]
        if missing:
            raise ShotgunError(
                f"{message} missing required key: {', '.join(missing)}. Value was: {data}."
            )

    # ------------------------------------------------------------------------------------------
    # Schedules, following and pages

    async def work_schedule_read(
        self,
        start_date: str,
        end_date: str,
        project: Mapping[str, Any] | None = None,
        user: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return the work day rules for each date in a range.

        Args:
            start_date: The first date, as ``YYYY-MM-DD``.
            end_date: The last date (inclusive), as ``YYYY-MM-DD``.
            project: A Project whose schedule to read.
            user: A HumanUser whose schedule to read.

        Returns:
            A dictionary keyed by date, each value having ``description``, ``reason`` and
            ``working`` keys.

        Raises:
            ShotgunError: If the dates are not strings, or the server is too old.

        Example:
            .. code-block:: python

                rules = await sg.work_schedule_read("2025-12-22", "2025-12-26")
                print(rules["2025-12-25"]["working"])
        """
        await self._ensure_server_version((3, 2, 0), "Work schedule support", "3.2")
        if not isinstance(start_date, str) or not isinstance(end_date, str):
            raise ShotgunError(
                "The start_date and end_date arguments must be strings in YYYY-MM-DD format"
            )
        params = {"start_date": start_date, "end_date": end_date, "project": project, "user": user}
        return await self._call_rpc("work_schedule_read", params)

    async def work_schedule_update(
        self,
        date: str,
        working: bool,
        description: str | None = None,
        project: Mapping[str, Any] | None = None,
        user: Mapping[str, Any] | None = None,
        recalculate_field: str | None = None,
    ) -> dict[str, Any]:
        """Set whether a date is a working day for the studio, a project or a user.

        Args:
            date: The date, as ``YYYY-MM-DD``.
            working: Whether it is a working day.
            description: Why, such as ``"Studio closed"``.
            project: A Project to set the rule for. Not with ``user``.
            user: A HumanUser to set the rule for. Not with ``project``.
            recalculate_field: The Task field to recalculate, ``"due_date"`` or ``"duration"``.
                Defaults to the site preference.

        Returns:
            The rule that was set.

        Raises:
            ShotgunError: If ``date`` is not a string, or the server is too old.

        Example:
            .. code-block:: python

                await sg.work_schedule_update("2025-12-31", False, "New Year's Eve")
        """
        await self._ensure_server_version((3, 2, 0), "Work schedule support", "3.2")
        if not isinstance(date, str):
            raise ShotgunError("The date argument must be string in YYYY-MM-DD format")
        params = {
            "date": date,
            "working": working,
            "description": description,
            "project": project,
            "user": user,
            "recalculate_field": recalculate_field,
        }
        return await self._call_rpc("work_schedule_update", params)

    async def export_page(self, page_id: int, format: str, layout_name: str | None = None) -> str:
        """Export a page marked as API exportable in the web UI.

        Args:
            page_id: The Page's id.
            format: The export format; only ``"csv"`` is supported.
            layout_name: The layout to export. Defaults to the page's default layout.

        Returns:
            The exported data.

        Example:
            .. code-block:: python

                csv_text = await sg.export_page(12345, "csv", layout_name="My Layout")
        """
        params = {"format": format, "page_id": page_id, "layout_name": layout_name}
        return await self._call_rpc("export_page", params)

    async def follow(self, user: Mapping[str, Any], entity: Mapping[str, Any]) -> dict[str, Any]:
        """Make a user follow an entity. Following twice is harmless.

        Args:
            user: The HumanUser who follows.
            entity: The entity to follow.

        Returns:
            ``{"followed": True, "user": ..., "entity": ...}``.

        Raises:
            ShotgunError: If the server is too old.

        Example:
            .. code-block:: python

                await sg.follow({"type": "HumanUser", "id": 42}, {"type": "Shot", "id": 2050})
        """
        await self._ensure_server_version((5, 1, 22), "Follow support", "5.2")
        return await self._call_rpc("follow", {"user": user, "entity": entity})

    async def unfollow(self, user: Mapping[str, Any], entity: Mapping[str, Any]) -> dict[str, Any]:
        """Make a user stop following an entity. Does nothing if they did not follow it.

        Args:
            user: The HumanUser who unfollows.
            entity: The entity to unfollow.

        Returns:
            ``{"unfollowed": True, "user": ..., "entity": ...}``.

        Raises:
            ShotgunError: If the server is too old.

        Example:
            .. code-block:: python

                await sg.unfollow({"type": "HumanUser", "id": 42}, {"type": "Shot", "id": 2050})
        """
        await self._ensure_server_version((5, 1, 22), "Follow support", "5.2")
        return await self._call_rpc("unfollow", {"user": user, "entity": entity})

    async def followers(self, entity: Mapping[str, Any]) -> list[Entity]:
        """Return the users following an entity.

        Args:
            entity: The entity.

        Returns:
            The following users.

        Raises:
            ShotgunError: If the server is too old.

        Example:
            .. code-block:: python

                users = await sg.followers({"type": "Shot", "id": 2050})
        """
        await self._ensure_server_version((5, 1, 22), "Follow support", "5.2")
        return await self._call_rpc("followers", {"entity": entity})

    async def following(
        self,
        user: Mapping[str, Any],
        project: Mapping[str, Any] | None = None,
        entity_type: str | None = None,
    ) -> list[Entity]:
        """Return the entities a user follows.

        Args:
            user: The HumanUser.
            project: Only return entities in this Project.
            entity_type: Only return entities of this type.

        Returns:
            The followed entities, as ``type`` and ``id`` dictionaries.

        Raises:
            ShotgunError: If the server is too old.

        Example:
            .. code-block:: python

                tasks = await sg.following({"type": "HumanUser", "id": 42}, entity_type="Task")
        """
        (await self._get_server_caps()).ensure_user_following_support()
        params: dict[str, Any] = {"user": user}
        if project:
            params["project"] = project
        if entity_type:
            params["entity_type"] = entity_type
        return await self._call_rpc("following", params)

    # ------------------------------------------------------------------------------------------
    # Schema

    async def schema_entity_read(
        self, project_entity: Mapping[str, Any] | None = None
    ) -> dict[str, dict[str, Any]]:
        """Return every active entity type with its display name and visibility.

        Args:
            project_entity: A Project whose visibility settings to apply.

        Returns:
            A dictionary keyed by entity type.

        Example:
            .. code-block:: python

                types = await sg.schema_entity_read()
                print(types["Shot"]["name"]["value"])
        """
        params = await self._add_project_param({}, project_entity)
        return await self._call_rpc("schema_entity_read", params or None)

    async def schema_read(
        self, project_entity: Mapping[str, Any] | None = None
    ) -> dict[str, dict[str, Any]]:
        """Return the schema of every field of every entity type.

        Args:
            project_entity: A Project whose visibility settings to apply. Without it every field
                is reported as visible.

        Returns:
            A dictionary keyed by entity type, then field name.

        Example:
            .. code-block:: python

                schema = await sg.schema_read()
                print(schema["Shot"]["code"]["data_type"]["value"])
        """
        params = await self._add_project_param({}, project_entity)
        return await self._call_rpc("schema_read", params or None)

    async def schema_field_read(
        self,
        entity_type: str,
        field_name: str | None = None,
        project_entity: Mapping[str, Any] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Return the schema of one field, or of every field of an entity type.

        Args:
            entity_type: The entity type.
            field_name: The field; ``None`` returns every field.
            project_entity: A Project whose visibility settings to apply.

        Returns:
            A dictionary keyed by field name.

        Example:
            .. code-block:: python

                field = await sg.schema_field_read("Asset", "shots")
                print(field["shots"]["data_type"]["value"])
        """
        params: dict[str, Any] = {"type": entity_type}
        if field_name:
            params["field_name"] = field_name
        params = await self._add_project_param(params, project_entity)
        return await self._call_rpc("schema_field_read", params)

    async def schema_field_create(
        self,
        entity_type: str,
        data_type: str,
        display_name: str,
        properties: Mapping[str, Any] | None = None,
    ) -> str:
        """Create a field.

        Args:
            entity_type: The entity type to add the field to.
            data_type: The field's data type, such as ``"text"`` or ``"number"``.
            display_name: The field's display name; its internal name is derived from it.
            properties: Other properties, such as ``{"description": "..."}``.

        Returns:
            The new field's internal name, such as ``"sg_complexity"``.

        Example:
            .. code-block:: python

                name = await sg.schema_field_create("Asset", "text", "Complexity")
        """
        params = {
            "type": entity_type,
            "data_type": data_type,
            "properties": [
                {"property_name": "name", "value": display_name},
                *dict_to_list(properties, key_name="property_name", value_name="value"),
            ],
        }
        return await self._call_rpc("schema_field_create", params)

    async def schema_field_update(
        self,
        entity_type: str,
        field_name: str,
        properties: Mapping[str, Any],
        project_entity: Mapping[str, Any] | None = None,
    ) -> bool:
        """Update a field's properties.

        Args:
            entity_type: The field's entity type.
            field_name: The field's internal name.
            properties: The properties to set, such as ``{"name": "New Name"}``.
            project_entity: The Project to set the ``visible`` property for.

        Returns:
            ``True`` if the field was updated.

        Example:
            .. code-block:: python

                await sg.schema_field_update("Asset", "sg_complexity", {"name": "Difficulty"})
        """
        params = {
            "type": entity_type,
            "field_name": field_name,
            "properties": [
                {"property_name": key, "value": value} for key, value in (properties or {}).items()
            ],
        }
        params = await self._add_project_param(params, project_entity)
        return await self._call_rpc("schema_field_update", params)

    async def schema_field_delete(self, entity_type: str, field_name: str) -> bool:
        """Delete (retire) a field.

        Args:
            entity_type: The field's entity type.
            field_name: The field's internal name.

        Returns:
            ``True`` if the field was deleted.

        Example:
            .. code-block:: python

                await sg.schema_field_delete("Asset", "sg_complexity")
        """
        return await self._call_rpc(
            "schema_field_delete", {"type": entity_type, "field_name": field_name}
        )

    async def _add_project_param(
        self, params: dict[str, Any], project_entity: Mapping[str, Any] | None
    ) -> dict[str, Any]:
        """Add ``project`` to the parameters when a project is given.

        Args:
            params: The parameters to add to.
            project_entity: The Project, if any.

        Returns:
            ``params``, updated.
        """
        if project_entity:
            (await self._get_server_caps()).ensure_per_project_customization()
            params["project"] = project_entity
        return params

    async def schema(self, entity_type: str) -> None:
        """Removed: use :meth:`schema_field_read` instead.

        Args:
            entity_type: The entity type.

        Raises:
            ShotgunError: Always.

        Example:
            .. code-block:: python

                await sg.schema_field_read("Shot")  # instead of sg.schema("Shot")
        """
        raise ShotgunError(f"Deprecated: use schema_field_read('{entity_type}') instead")

    async def entity_types(self) -> None:
        """Removed: use :meth:`schema_entity_read` instead.

        Raises:
            ShotgunError: Always.

        Example:
            .. code-block:: python

                await sg.schema_entity_read()  # instead of sg.entity_types()
        """
        raise ShotgunError("Deprecated: use schema_entity_read() instead")

    # ------------------------------------------------------------------------------------------
    # Client settings

    def add_user_agent(self, agent: str) -> None:
        """Append text to the ``User-Agent`` header sent with every request.

        Args:
            agent: The text to append, such as ``"my_tool 1.0"``.

        Example:
            .. code-block:: python

                sg.add_user_agent("my_tool 1.0")
        """
        self._user_agents.append(agent)

    def reset_user_agent(self) -> None:
        """Reset the ``User-Agent`` header to its default.

        Example:
            .. code-block:: python

                sg.reset_user_agent()
        """
        platform = (self.client_caps.platform or "Unknown").capitalize()
        self._user_agents = [
            f"shotgun-json (sg-tools {_SG_TOOLS_VERSION})",
            f"Python {self.client_caps.py_version} ({platform})",
            f"ssl {self.client_caps.ssl_version}",
        ]

    def set_session_uuid(self, session_uuid: str) -> None:
        """Tag events made through this client with a browser session.

        Event log entries will carry the ``session_uuid``, and a browser with that session open
        shows the changes live.

        Args:
            session_uuid: The browser session's UUID.

        Example:
            .. code-block:: python

                sg.set_session_uuid("5a1d49b0-0c69-11e0-a24c-003048d17544")
        """
        self.config.session_uuid = session_uuid

    # ------------------------------------------------------------------------------------------
    # Thumbnails and uploads

    async def share_thumbnail(
        self,
        entities: list[dict[str, Any]],
        thumbnail_path: str | None = None,
        source_entity: Mapping[str, Any] | None = None,
        filmstrip_thumbnail: bool = False,
        *,
        display_name: str | None = None,
        tag_list: str | None = None,
        created_at: datetime.datetime | None = None,
    ) -> int | None:
        """Give several entities the same thumbnail without uploading it more than once.

        Either upload a new image to all of them (``thumbnail_path``), or point them at another
        entity's existing thumbnail (``source_entity``).

        Args:
            entities: The entities to update, each with ``type`` and ``id``.
            thumbnail_path: A local image to upload and share.
            source_entity: An entity whose thumbnail to share.
            filmstrip_thumbnail: Share the filmstrip thumbnail instead of the static one.
            display_name: Passed to :meth:`upload` when uploading ``thumbnail_path``.
            tag_list: Passed to :meth:`upload` when uploading ``thumbnail_path``.
            created_at: Passed to :meth:`upload` when uploading ``thumbnail_path``.

        Returns:
            The id of the Attachment holding the shared thumbnail, or ``None`` when the server
            does not report one.

        Raises:
            ShotgunError: If the arguments are invalid or the server is too old.
            ShotgunThumbnailNotReady: If the source thumbnail is still being processed.

        Example:
            .. code-block:: python

                versions = [{"type": "Version", "id": 1}, {"type": "Version", "id": 2}]
                await sg.share_thumbnail(versions, thumbnail_path="/tmp/thumb.jpg")
        """
        await self._ensure_server_version((4, 0, 0), "Thumbnail sharing support", "4.0")
        if not isinstance(entities, list) or not entities:
            raise ShotgunError(
                "'entities' parameter must be a list of entity hashes and may not be empty"
            )
        for entity in entities:
            if not isinstance(entity, dict) or "id" not in entity or "type" not in entity:
                raise ShotgunError(
                    "'entities' parameter must be a list of entity hashes with at least 'type' "
                    f"and 'id' keys.\nInvalid entity: {entity}"
                )
        if bool(thumbnail_path) == bool(source_entity):
            raise ShotgunError("You must supply either thumbnail_path OR source_entity.")

        targets = list(entities)
        thumb_id: int | None = None
        if thumbnail_path:
            source = targets.pop(0)
            upload = (
                self.upload_filmstrip_thumbnail if filmstrip_thumbnail else self.upload_thumbnail
            )
            thumb_id = await upload(
                source["type"],
                source["id"],
                thumbnail_path,
                display_name=display_name,
                tag_list=tag_list,
                created_at=created_at,
            )
        else:
            source = source_entity
            if not isinstance(source, Mapping) or "id" not in source or "type" not in source:
                raise ShotgunError(
                    "'source_entity' parameter must be a dict with at least 'type' and 'id' "
                    f"keys.\nGot: {source} ({type(source)})"
                )

        # The thumbnail was uploaded to the only entity, so there is nothing to share.
        if not targets:
            return thumb_id

        params = {
            "entities": ",".join(f"{e['type']}_{e['id']}" for e in targets),
            "source_entity": f"{source['type']}_{source['id']}",
            "filmstrip_thumbnail": 1 if filmstrip_thumbnail else False,
        }
        result = await self._send_form(self._url("/upload/share_thumbnail"), params)
        if result.startswith("1:"):
            try:
                return _parse_upload_result(result)
            except ValueError:
                # Clearing a thumbnail returns no attachment id.
                return None
        if result.startswith("2"):
            raise ShotgunThumbnailNotReady(f"Unable to share thumbnail: {result}")
        raise ShotgunError(f"Unable to share thumbnail: {result}")

    async def upload_thumbnail(
        self,
        entity_type: str,
        entity_id: int,
        path: str,
        *,
        display_name: str | None = None,
        tag_list: str | None = None,
        created_at: datetime.datetime | None = None,
    ) -> int:
        """Upload a local image as an entity's thumbnail.

        Clear a thumbnail with ``await sg.update(entity_type, entity_id, {"image": None})``.

        Args:
            entity_type: The entity's type.
            entity_id: The entity's id.
            path: The image file, such as a ``.jpg`` or ``.png``.
            display_name: Passed to :meth:`upload`.
            tag_list: Passed to :meth:`upload`.
            created_at: Passed to :meth:`upload`.

        Returns:
            The id of the new Attachment.

        Example:
            .. code-block:: python

                await sg.upload_thumbnail("Version", 27, "/tmp/thumb.jpg")
        """
        return await self.upload(
            entity_type,
            entity_id,
            path,
            field_name="thumb_image",
            display_name=display_name,
            tag_list=tag_list,
            created_at=created_at,
        )

    async def upload_filmstrip_thumbnail(
        self,
        entity_type: str,
        entity_id: int,
        path: str,
        *,
        display_name: str | None = None,
        tag_list: str | None = None,
        created_at: datetime.datetime | None = None,
    ) -> int:
        """Upload a local image as an entity's filmstrip thumbnail.

        The image is a horizontal strip of frames, each exactly 240 pixels wide. It only shows in
        the web UI when the entity also has a regular thumbnail.

        Args:
            entity_type: The entity's type.
            entity_id: The entity's id.
            path: The filmstrip image file.
            display_name: Passed to :meth:`upload`.
            tag_list: Passed to :meth:`upload`.
            created_at: Passed to :meth:`upload`.

        Returns:
            The id of the new Attachment.

        Raises:
            ShotgunError: If the server is too old.

        Example:
            .. code-block:: python

                await sg.upload_filmstrip_thumbnail("Version", 27, "/tmp/filmstrip.jpg")
        """
        await self._ensure_server_version((3, 1, 0), "Filmstrip thumbnail support", "3.1")
        return await self.upload(
            entity_type,
            entity_id,
            path,
            field_name="filmstrip_thumb_image",
            display_name=display_name,
            tag_list=tag_list,
            created_at=created_at,
        )

    async def upload(
        self,
        entity_type: str,
        entity_id: int,
        path: str,
        field_name: str | None = None,
        display_name: str | None = None,
        tag_list: str | None = None,
        created_at: datetime.datetime | None = None,
    ) -> int:
        """Upload a local file as an Attachment linked to an entity.

        Uploads occasionally fail on the server side; retrying straight away usually works.

        Args:
            entity_type: The entity to link the file to.
            entity_id: The entity's id.
            path: The file to upload. It must exist and not be empty.
            field_name: A File/Link field on the entity to store the file in.
            display_name: The file's display name. Defaults to its file name.
            tag_list: Comma-separated tags for the Attachment.
            created_at: The Attachment's creation time. Defaults to now.

        Returns:
            The id of the new Attachment.

        Raises:
            ShotgunError: If the file is missing or empty, ``created_at`` is not a datetime, or
                the upload fails.

        Example:
            .. code-block:: python

                await sg.upload(
                    "Shot", 423, "/tmp/latest.mov", field_name="sg_latest_quicktime"
                )
        """
        path, is_file, size = await asyncio.to_thread(_file_status, path)
        if not is_file:
            raise ShotgunError(f"Path must be a valid file, got '{path}'")
        if size == 0:
            raise ShotgunError(f"Path cannot be an empty file: '{path}'")
        if created_at is not None and not isinstance(created_at, datetime.datetime):
            raise ShotgunError(
                f"created_at must be a datetime.datetime instance, got '{type(created_at)}'"
            )

        is_thumbnail = field_name in _THUMBNAIL_FIELDS
        if await self._requires_direct_s3_upload(entity_type, field_name):
            return await self._upload_to_storage(
                entity_type,
                entity_id,
                path,
                size,
                field_name,
                display_name,
                tag_list,
                is_thumbnail,
                created_at,
            )
        return await self._upload_to_sg(
            entity_type,
            entity_id,
            path,
            field_name,
            display_name,
            tag_list,
            is_thumbnail,
            created_at,
        )

    async def _upload_to_storage(
        self,
        entity_type: str,
        entity_id: int,
        path: str,
        size: int,
        field_name: str | None,
        display_name: str | None,
        tag_list: str | None,
        is_thumbnail: bool,
        created_at: datetime.datetime | None,
    ) -> int:
        """Upload a file to cloud storage and link it to an entity.

        Args:
            entity_type: The entity to link the file to.
            entity_id: The entity's id.
            path: The file to upload.
            size: The file's size in bytes.
            field_name: The field to store the file in, if any.
            display_name: The file's display name.
            tag_list: Comma-separated tags.
            is_thumbnail: Whether the file is a thumbnail.
            created_at: The Attachment's creation time.

        Returns:
            The id of the new Attachment.

        Raises:
            ShotgunError: If the server rejects the upload.
        """
        filename = os.path.basename(path)
        is_multipart_upload = size > self._MULTIPART_UPLOAD_CHUNK_SIZE
        upload_info = await self._get_attachment_upload_info(
            is_thumbnail, filename, is_multipart_upload, created_at=created_at
        )
        # Large files go up in parts, which is more robust (and required by S3).
        if is_multipart_upload:
            await self._multipart_upload_file_to_storage(path, upload_info)
        else:
            await self._upload_file_to_storage(path, upload_info["upload_url"])

        url = self._url("/upload/api_link_file")
        params: dict[str, Any] = {
            "entity_type": entity_type,
            "entity_id": entity_id,
            "upload_link_info": upload_info["upload_info"],
        }
        if is_thumbnail:
            if field_name in _FILMSTRIP_FIELDS:
                params["filmstrip"] = True
        else:
            # Linking to no field is allowed, for generic reference uses.
            if field_name is not None:
                params["field_name"] = field_name
            params["display_name"] = filename if display_name is None else display_name
            if tag_list:
                params["tag_list"] = tag_list
            if created_at is not None:
                params["created_at"] = created_at
        result = await self._send_form(url, params)
        if not result.startswith("1"):
            raise ShotgunError(
                "Could not upload file successfully, but not sure why.\n"
                f"Path: {path}\nUrl: {url}\nError: {result}"
            )
        LOG.debug("Attachment linked to content on Cloud storage")
        return _parse_upload_result(result)

    async def _upload_to_sg(
        self,
        entity_type: str,
        entity_id: int,
        path: str,
        field_name: str | None,
        display_name: str | None,
        tag_list: str | None,
        is_thumbnail: bool,
        created_at: datetime.datetime | None,
    ) -> int:
        """Upload a file directly to the server and link it to an entity.

        Args:
            entity_type: The entity to link the file to.
            entity_id: The entity's id.
            path: The file to upload.
            field_name: The field to store the file in, if any.
            display_name: The file's display name.
            tag_list: Comma-separated tags.
            is_thumbnail: Whether the file is a thumbnail.
            created_at: The Attachment's creation time.

        Returns:
            The id of the new Attachment.

        Raises:
            ShotgunError: If the server rejects the upload.
        """
        filename = os.path.basename(path)
        content, content_type = await asyncio.to_thread(_read_file, path)
        params: dict[str, Any] = {"entity_type": entity_type, "entity_id": entity_id}
        if is_thumbnail:
            url = self._url("/upload/publish_thumbnail")
            file_field = "thumb_image"
            if field_name in _FILMSTRIP_FIELDS:
                params["filmstrip"] = True
        else:
            url = self._url("/upload/upload_file")
            file_field = "file"
            # Linking to no field is allowed, for generic reference uses.
            if field_name is not None:
                params["field_name"] = field_name
            params["display_name"] = filename if display_name is None else display_name
            if tag_list:
                params["tag_list"] = tag_list
            if created_at is not None:
                params["created_at"] = created_at.isoformat()
        files = {file_field: (filename, content, content_type)}
        result = await self._send_form(url, params, files)
        if not result.startswith("1"):
            raise ShotgunError(
                "Could not upload file successfully, but not sure why.\n"
                f"Path: {path}\nUrl: {url}\nError: {result}"
            )
        return _parse_upload_result(result)

    async def _get_attachment_upload_info(
        self,
        is_thumbnail: bool,
        filename: str,
        is_multipart_upload: bool,
        created_at: datetime.datetime | None = None,
    ) -> dict[str, str]:
        """Ask the server where to upload a file in cloud storage.

        Args:
            is_thumbnail: Whether the file is a thumbnail.
            filename: The file's name.
            is_multipart_upload: Whether the file will be uploaded in parts.
            created_at: Timestamp the server uses for the storage key, keeping it in step with
                the Attachment's ``created_at``.

        Returns:
            ``upload_url``, ``timestamp``, ``upload_type``, ``upload_id`` and the raw
            ``upload_info`` response.

        Raises:
            ShotgunError: If the server does not return upload details.
        """
        params: dict[str, Any] = {
            "upload_type": "Thumbnail" if is_thumbnail else "Attachment",
            "filename": filename,
            "multipart_upload": is_multipart_upload,
        }
        if created_at is not None:
            params["created_at"] = created_at.isoformat()
        url = self._url("/upload/api_get_upload_link_info")
        upload_info = await self._send_form(url, params)
        if not upload_info.startswith("1"):
            raise ShotgunError(
                "Could not get upload_url but not sure why.\n"
                f"Path: {filename}\nUrl: {url}\nError: {upload_info}"
            )
        LOG.debug("Completed rpc call to /upload/api_get_upload_link_info")
        parts = upload_info.split("\n")
        return {
            "upload_url": parts[1],
            "timestamp": parts[2],
            "upload_type": parts[3],
            "upload_id": parts[4],
            "upload_info": upload_info,
        }

    async def _upload_file_to_storage(self, path: str, storage_url: str) -> None:
        """Upload a whole file to cloud storage.

        Args:
            path: The file to upload.
            storage_url: The pre-signed URL to upload it to.
        """
        content, content_type = await asyncio.to_thread(_read_file, path)
        await self._upload_data_to_storage(content, content_type, len(content), storage_url)
        LOG.debug("File uploaded to Cloud storage: %s", os.path.basename(path))

    async def _multipart_upload_file_to_storage(
        self, path: str, upload_info: Mapping[str, str]
    ) -> None:
        """Upload a file to cloud storage in parts.

        Args:
            path: The file to upload.
            upload_info: The details from :meth:`_get_attachment_upload_info`.
        """
        filename = os.path.basename(path)
        content_type = _guess_content_type(path)
        handle = await asyncio.to_thread(_open_binary, path, "rb")
        try:
            etags = []
            part_number = 1
            while True:
                data = await asyncio.to_thread(handle.read, self._MULTIPART_UPLOAD_CHUNK_SIZE)
                if not data:
                    break
                part_url = await self._get_upload_part_link(upload_info, filename, part_number)
                etags.append(
                    await self._upload_data_to_storage(data, content_type, len(data), part_url)
                )
                part_number += 1
            await self._complete_multipart_upload(upload_info, filename, etags)
        finally:
            await asyncio.to_thread(handle.close)
        LOG.debug("File uploaded in multiple parts to Cloud storage: %s", path)

    async def _get_upload_part_link(
        self, upload_info: Mapping[str, str], filename: str, part_number: int
    ) -> str:
        """Ask the server where to upload the next part of a multipart upload.

        Args:
            upload_info: The details from :meth:`_get_attachment_upload_info`.
            filename: The file's name.
            part_number: The part's number, from 1.

        Returns:
            The URL to upload the part to.

        Raises:
            ShotgunError: If the server does not return a URL.
        """
        params = {
            "upload_type": upload_info["upload_type"],
            "filename": filename,
            "timestamp": upload_info["timestamp"],
            "upload_id": upload_info["upload_id"],
            "part_number": part_number,
        }
        result = await self._send_form(self._url("/upload/api_get_upload_link_for_part"), params)
        # The response is "1\n<url>" on success and "0\n" on failure.
        if not result.startswith("1"):
            raise ShotgunError(f"Unable get upload part link: {result}")
        LOG.debug("Got next upload link from server for multipart upload.")
        return result.split("\n", 2)[1]

    async def _upload_data_to_storage(
        self, data: bytes, content_type: str, size: int, storage_url: str
    ) -> str:
        """Upload bytes to cloud storage, retrying on server errors.

        Args:
            data: The bytes to upload.
            content_type: Their MIME type.
            size: Their length.
            storage_url: The pre-signed URL to upload them to.

        Returns:
            The ``ETag`` storage returned for the data.

        Raises:
            ShotgunError: If storage rejects the upload or every attempt fails.
        """
        headers = {"Content-Type": content_type, "Content-Length": str(size)}
        attempt = 0
        while True:
            attempt += 1
            try:
                client = await self._get_connection()
                async with self._request_slot():
                    response = await client.put(
                        storage_url,
                        content=data,
                        headers=headers,
                        timeout=self._timeout(),
                        follow_redirects=True,
                    )
                response.raise_for_status()
            except httpx2.HTTPStatusError as error:
                code = error.response.status_code
                if code not in (500, 503):
                    raise ShotgunError(
                        f"Unanticipated error occurred uploading to {storage_url}: {error}"
                    ) from error
                if attempt == self.MAX_ATTEMPTS:
                    raise ShotgunError(
                        f"Got a {code} response when uploading to {storage_url}: {error}"
                    ) from error
                LOG.debug("Got a %s response. Waiting and retrying...", code)
            except httpx2.TransportError as error:
                if attempt == self.MAX_ATTEMPTS:
                    raise ShotgunError("Max attempts limit reached.") from error
                LOG.debug("Got a '%s' response. Waiting and retrying...", error)
            else:
                LOG.debug("Part upload completed successfully.")
                return response.headers.get("Etag", "")
            await asyncio.sleep(attempt * self.BACKOFF)

    async def _complete_multipart_upload(
        self, upload_info: Mapping[str, str], filename: str, etags: Sequence[str]
    ) -> None:
        """Tell the server every part of a multipart upload has been sent.

        Args:
            upload_info: The details from :meth:`_get_attachment_upload_info`.
            filename: The file's name.
            etags: The ``ETag`` of each part, in order.

        Raises:
            ShotgunError: If the server reports a failure.
        """
        params = {
            "upload_type": upload_info["upload_type"],
            "filename": filename,
            "timestamp": upload_info["timestamp"],
            "upload_id": upload_info["upload_id"],
            "etags": ",".join(etags),
        }
        result = await self._send_form(self._url("/upload/api_complete_multipart_upload"), params)
        # The response is "1\n" on success and "0\n" on failure.
        if not result.startswith("1"):
            raise ShotgunError(f"Unable get upload part link: {result}")

    async def _requires_direct_s3_upload(self, entity_type: str, field_name: str | None) -> bool:
        """Return whether a file for this entity type and field goes to cloud storage.

        Args:
            entity_type: The entity the file is for.
            field_name: The field the file is stored in.

        Returns:
            ``True`` if the server enables direct cloud uploads for the combination.
        """
        info = (await self._get_server_caps()).server_info
        if not info.get("s3_direct_uploads_enabled", False):
            return False
        supported_types = info.get("s3_enabled_upload_types") or {}
        # Each entry is a list of field names, or "*" for every field; "*" as a key covers every
        # entity type.
        for supported in (supported_types.get(entity_type), supported_types.get("*")):
            if supported == "*":
                return True
            if isinstance(supported, list) and (field_name in supported or "*" in supported):
                return True
        # Older servers only supported direct upload of a Version's movie.
        return entity_type == "Version" and field_name == "sg_uploaded_movie"

    async def _send_form(
        self,
        url: str,
        params: dict[str, Any],
        files: Mapping[str, tuple[str, bytes, str]] | None = None,
    ) -> str:
        """Post a form to the server with authentication, retrying on failure.

        Args:
            url: The endpoint.
            params: The form fields; authentication fields are added to it.
            files: Files to send as ``multipart/form-data``, as ``(name, bytes, type)``.

        Returns:
            The response text.

        Raises:
            ShotgunError: If every attempt fails.
        """
        params.update(await self._auth_params())
        fields = form_fields(params)
        last_error: httpx2.HTTPError | None = None
        for attempt in range(1, self.MAX_ATTEMPTS + 1):
            try:
                client = await self._get_connection()
                async with self._request_slot():
                    response = await client.post(
                        url,
                        data=fields,
                        files=files or None,
                        headers={"user-agent": "; ".join(self._user_agents)},
                        timeout=self._timeout(),
                        follow_redirects=True,
                    )
                response.raise_for_status()
            except httpx2.HTTPError as error:
                LOG.debug("Got a %s response. Waiting and retrying...", error)
                last_error = error
                await asyncio.sleep(attempt * self.BACKOFF)
                continue
            return response.content.decode("utf-8")
        raise ShotgunError(f"Max attempts limit reached. Last error: {last_error}") from last_error

    # ------------------------------------------------------------------------------------------
    # Downloads

    async def download_attachment(
        self,
        attachment: Entity | int | Literal[False] | None = False,
        file_path: str | None = None,
        attachment_id: int | None = None,
    ) -> str | bytes | None:
        """Download the file of an Attachment.

        Args:
            attachment: An Attachment dictionary with a ``url`` (as returned in File/Link
                fields), an ``{"type": "Attachment", "id": ...}`` dictionary, or an Attachment
                id. ``None`` is ignored and returns ``None``.
            file_path: Write the file here instead of returning its bytes; it is streamed to
                disk without being held in memory.
            attachment_id: Deprecated alias for passing an id as ``attachment``.

        Returns:
            ``file_path`` if given, else the file's bytes; ``None`` if ``attachment`` is
            ``None``.

        Raises:
            TypeError: If no attachment is given.
            OSError: If ``file_path`` cannot be written.
            ShotgunFileDownloadError: If the download fails.

        Example:
            .. code-block:: python

                version = await sg.find_one("Version", [["id", "is", 7]], ["sg_uploaded_movie"])
                await sg.download_attachment(
                    version["sg_uploaded_movie"], file_path="/tmp/movie.mov"
                )
        """
        # Backwards compatibility for attachment_id passed by keyword.
        if attachment is False:
            if type(attachment_id) is not int:
                raise TypeError(
                    "Missing parameter 'attachment'. Expected a dict, int, NoneType value or "
                    "an int for parameter attachment_id"
                )
            attachment = attachment_id

        handle: BinaryIO | None = None
        if file_path:
            try:
                handle = await asyncio.to_thread(_open_binary, file_path, "wb")
            except OSError as error:
                raise OSError(
                    f"Unable to write Attachment to disk using file_path. {error}"
                ) from error
        try:
            url = self.get_attachment_download_url(attachment)
            if url is None:
                return None
            data = await self._download(url, handle)
        finally:
            if handle is not None:
                await asyncio.to_thread(handle.close)
        return file_path if handle is not None else data

    async def _download(self, url: str, handle: BinaryIO | None) -> bytes:
        """Download a URL into ``handle``, or into memory.

        Args:
            url: The URL to download.
            handle: An open binary file to stream into, or ``None`` to return the bytes.

        Returns:
            The downloaded bytes, or ``b""`` when they were written to ``handle``.

        Raises:
            ShotgunFileDownloadError: If the download fails.
        """
        headers = {"user-agent": "; ".join(self._user_agents)}
        if self._url_is_server(url):
            # Only the server itself gets the session cookie (not cloud storage it redirects to).
            headers["cookie"] = f"_session_id={await self.get_session_token()}"
        try:
            async with (
                self._request_slot(),
            ):
                client = await self._get_connection(replace_stale=True)
                async with client.stream(
                    "GET", url, headers=headers, timeout=self._timeout(), follow_redirects=True
                ) as response:
                    if response.status_code >= 400:
                        body = await response.aread()
                        raise ShotgunFileDownloadError(
                            self._download_error_message(url, response, body)
                        )
                    if handle is None:
                        return await response.aread()
                    async for chunk in response.aiter_bytes():
                        await asyncio.to_thread(handle.write, chunk)
                    return b""
        except httpx2.TransportError as error:
            raise ShotgunFileDownloadError(f"Failed to open {url}\n{error}") from error

    def _url_is_server(self, url: str) -> bool:
        """Return whether a URL has the same origin as the configured server.

        Args:
            url: The URL to compare.

        Returns:
            ``True`` when the URL uses the same scheme, host and port as the site.
        """
        if not self.config.server or not self.config.scheme:
            return False

        download = urllib.parse.urlsplit(url)
        server = urllib.parse.urlsplit(f"{self.config.scheme}://{self.config.server}")
        if download.scheme.lower() != server.scheme.lower():
            return False
        if download.hostname is None or server.hostname is None:
            return False
        if download.hostname.lower() != server.hostname.lower():
            return False

        try:
            download_port = download.port
            server_port = server.port
        except ValueError:
            return False
        return (download_port or {"http": 80, "https": 443}[server.scheme.lower()]) == (
            server_port or {"http": 80, "https": 443}[server.scheme.lower()]
        )

    @staticmethod
    def _download_error_message(url: str, response: httpx2.Response, body: bytes) -> str:
        """Describe a failed download.

        Args:
            url: The URL that failed.
            response: The error response.
            body: The response body.

        Returns:
            The error message.
        """
        code = response.status_code
        error = f"Failed to open {url}\nHTTP Error {code}: {response.reason_phrase}"
        text = body.decode("utf-8", errors="replace")
        if code == 400:
            error += "\nAttachment may not exist or is a local file?"
        elif code == 403:
            # Only Amazon S3 errors have a body worth parsing.
            is_s3_xml = "s3.amazonaws.com" in url and (
                response.headers.get("content-type") == "application/xml"
            )
            if is_s3_xml and text:
                try:
                    message = ElementTree.fromstring(text).find(".//Message")
                except ElementTree.ParseError:
                    error = f"{error}\n{text}\n"
                else:
                    if message is not None and message.text:
                        error = f"{error} - {message.text}"
        elif code in (409, 410) and text:
            # 409: the file is undergoing a malware scan; 410: it was quarantined.
            error += f"\n{text}\n"
        return error

    async def get_auth_cookie_handler(self) -> urllib.request.HTTPCookieProcessor:
        """Return a :mod:`urllib` cookie handler that authenticates downloads from the site.

        The handler holds a ``_session_id`` cookie for the current session. It is for code that
        downloads with :mod:`urllib`; :meth:`download_attachment` authenticates on its own.

        Returns:
            The cookie handler.

        Example:
            .. code-block:: python

                handler = await sg.get_auth_cookie_handler()
                opener = urllib.request.build_opener(handler)
        """
        session_id = await self.get_session_token()
        jar = http.cookiejar.LWPCookieJar()
        jar.set_cookie(
            http.cookiejar.Cookie(
                version=0,
                name="_session_id",
                value=session_id,
                port=None,
                port_specified=False,
                domain=self.config.server or "",
                domain_specified=False,
                domain_initial_dot=False,
                path="/",
                path_specified=True,
                secure=False,
                expires=None,
                discard=True,
                comment=None,
                comment_url=None,
                rest={},
            )
        )
        return urllib.request.HTTPCookieProcessor(jar)

    def get_attachment_download_url(self, attachment: Mapping[str, Any] | int | None) -> str | None:
        """Return the URL to download an Attachment from.

        Args:
            attachment: An Attachment dictionary with a ``url``, an
                ``{"type": "Attachment", "id": ...}`` dictionary, or an Attachment id.

        Returns:
            The download URL, or ``None`` if ``attachment`` is ``None``.

        Raises:
            ValueError: If a dictionary has no ``url`` and is not an Attachment entity.
            TypeError: If ``attachment`` is not a dictionary, integer or ``None``.

        Example:
            .. code-block:: python

                url = sg.get_attachment_download_url({"type": "Attachment", "id": 159})
        """
        url: str | None = None
        attachment_id = None
        if isinstance(attachment, bool):
            raise TypeError(
                "Unable to determine download url. Expected dict, int, or NoneType. Instead got "
                f"{type(attachment)}"
            )
        if isinstance(attachment, int):
            attachment_id = attachment
        elif isinstance(attachment, Mapping):
            if "url" in attachment:
                url = attachment["url"]
            elif attachment.get("type") == "Attachment" and "id" in attachment:
                attachment_id = attachment["id"]
            else:
                raise ValueError("Missing 'url' key in Attachment dict")
        elif attachment is not None:
            raise TypeError(
                "Unable to determine download url. Expected dict, int, or NoneType. Instead got "
                f"{type(attachment)}"
            )
        if attachment_id:
            url = self._url(f"/file_serve/attachment/{urllib.parse.quote(str(attachment_id))}")
        return url

    # ------------------------------------------------------------------------------------------
    # Users, notes, search and activity

    async def authenticate_human_user(
        self, user_login: str, user_password: str, auth_token: str | None = None
    ) -> Entity | None:
        """Check a HumanUser's login and password.

        The credentials are only used for this check; the client keeps its own. Other tasks
        using the client at the same time are not affected.

        Args:
            user_login: The user's login.
            user_password: The user's password.
            auth_token: A two-factor authentication token, if the site needs one.

        Returns:
            The active HumanUser with that login (with ``id`` and ``login``), or ``None``.

        Raises:
            ValueError: If the login or password is empty.
            AuthenticationFault: If the credentials are wrong.

        Example:
            .. code-block:: python

                user = await sg.authenticate_human_user("rhendriks", password)
        """
        if not user_login:
            raise ValueError("Please supply a username to authenticate.")
        if not user_password:
            raise ValueError("Please supply a password for the user.")
        token = _CREDENTIAL_OVERRIDE.set(
            (self, _Credentials(user_login, user_password, auth_token))
        )
        try:
            return await self.find_one(
                "HumanUser",
                [["sg_status_list", "is", "act"], ["login", "is", user_login]],
                ["id", "login"],
                None,
                "all",
            )
        finally:
            _CREDENTIAL_OVERRIDE.reset(token)

    async def update_project_last_accessed(
        self, project: Mapping[str, Any], user: Mapping[str, Any] | None = None
    ) -> None:
        """Record that a user accessed a Project now, for "recent projects" lists.

        Args:
            project: The Project.
            user: The HumanUser. Defaults to the ``sudo_as_login`` or ``login`` user of this
                client, if any.

        Raises:
            ShotgunError: If the server is too old.

        Example:
            .. code-block:: python

                await sg.update_project_last_accessed(
                    {"type": "Project", "id": 66}, {"type": "HumanUser", "id": 43}
                )
        """
        caps = await self._get_server_caps()
        if caps.version and caps.version < (5, 3, 20):
            raise ShotgunError(
                "update_project_last_accessed requires server version 5.3.20 or higher, "
                f"server is {caps.version}"
            )
        if not user:
            if self.config.sudo_as_login:
                user = await self.find_one(
                    "HumanUser", [["login", "is", self.config.sudo_as_login]]
                )
            if self.config.user_login:
                user = await self.find_one("HumanUser", [["login", "is", self.config.user_login]])
        params: dict[str, Any] = {"project_id": project["id"]}
        if user:
            params["user_id"] = user["id"]
        record = await self._call_rpc("update_project_last_accessed_by_current_user", params)
        await self._parse_records(record)

    async def note_thread_read(
        self, note_id: int, entity_fields: Mapping[str, Sequence[str]] | None = None
    ) -> list[Entity]:
        """Return a Note's whole conversation: the Note, its Replies and Attachments.

        Args:
            note_id: The Note's id.
            entity_fields: Extra fields per entity type, such as ``{"Reply": ["content"]}``.

        Returns:
            The Note, Replies and Attachments.

        Raises:
            ValueError: If ``entity_fields`` is not a dictionary.
            ShotgunError: If the server is too old.

        Example:
            .. code-block:: python

                thread = await sg.note_thread_read(6013, {"Note": ["addressing_to"]})
        """
        await self._ensure_minimum_version((6, 2, 0), "note_thread")
        entity_fields = entity_fields or {}
        if not isinstance(entity_fields, Mapping):
            raise ValueError("entity_fields parameter must be a dictionary")
        record = await self._call_rpc(
            "note_thread_contents", {"note_id": note_id, "entity_fields": entity_fields}
        )
        return await self._parse_records(record)

    async def text_search(
        self,
        text: str,
        entity_types: Mapping[str, Filters],
        project_ids: Sequence[int] | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Search entity names, like the web UI's global search.

        Args:
            text: The text to search for; at least three characters.
            entity_types: The entity types to search, each with filters to narrow it, such as
                ``{"Asset": [["sg_asset_type", "is", "Character"]], "Task": []}``.
            project_ids: Only search these Projects. Defaults to all.
            limit: The most matches to return.

        Returns:
            A dictionary with ``matches`` and ``terms``.

        Raises:
            ValueError: If ``entity_types`` or one of its values is the wrong type.
            ShotgunError: If the server is too old.

        Example:
            .. code-block:: python

                result = await sg.text_search("bunny", {"Asset": [], "Task": []})
        """
        await self._ensure_minimum_version((6, 2, 0), "auto_complete")
        if not isinstance(entity_types, Mapping):
            raise ValueError("entity_types parameter must be a dictionary")
        api_entity_types = {}
        for entity_type, filter_list in entity_types.items():
            if not isinstance(filter_list, (list, tuple)):
                raise ValueError(f"value of entity_types['{entity_type}'] must be a list or tuple.")
            api_entity_types[entity_type] = _translate_filters(filter_list, None)
        params = {
            "text": text,
            "entity_types": api_entity_types,
            "project_ids": list(project_ids or []),
            "max_results": limit,
        }
        record = await self._call_rpc("query_display_name_cache", params)
        return (await self._parse_records(record))[0]

    async def activity_stream_read(
        self,
        entity_type: str,
        entity_id: int,
        entity_fields: Mapping[str, Sequence[str]] | None = None,
        min_id: int | None = None,
        max_id: int | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Return an entity's activity stream, as shown on its Activity tab.

        Args:
            entity_type: The entity's type.
            entity_id: The entity's id.
            entity_fields: Extra fields per entity type, such as ``{"Shot": ["sg_sequence"]}``.
            min_id: Skip updates with lower ids, to top up a cache.
            max_id: Skip updates with higher ids, for paging.
            limit: The most updates to return. Defaults to the server's limit.

        Returns:
            A dictionary whose ``updates`` key lists updates, newest first.

        Raises:
            ValueError: If ``entity_fields`` is not a dictionary.
            ShotgunError: If the server is too old.

        Example:
            .. code-block:: python

                stream = await sg.activity_stream_read("Project", 65, limit=20)
        """
        await self._ensure_minimum_version((6, 2, 0), "activity_stream")
        entity_fields = entity_fields or {}
        if not isinstance(entity_fields, Mapping):
            raise ValueError("entity_fields parameter must be a dictionary")
        params = {
            "type": entity_type,
            "id": entity_id,
            "max_id": max_id,
            "min_id": min_id,
            "limit": limit,
            "entity_fields": entity_fields,
        }
        record = await self._call_rpc("activity_stream", params)
        return (await self._parse_records(record))[0]

    async def nav_expand(
        self,
        path: str,
        seed_entity_field: Mapping[str, Any] | None = None,
        entity_fields: Mapping[str, Sequence[str]] | None = None,
    ) -> dict[str, Any]:
        """Expand the navigation hierarchy at a path.

        Experimental and not officially supported by the server; it may change at any time.

        Args:
            path: The navigation path, such as ``"/Project/65"``.
            seed_entity_field: The entity field to seed the hierarchy from.
            entity_fields: Extra fields per entity type.

        Returns:
            The expanded hierarchy node.

        Example:
            .. code-block:: python

                node = await sg.nav_expand("/Project/65")
        """
        params = {
            "path": path,
            "seed_entity_field": seed_entity_field,
            "entity_fields": entity_fields,
        }
        return await self._call_rpc("nav_expand", params)

    async def nav_search_string(
        self,
        root_path: str,
        search_string: str,
        seed_entity_field: Mapping[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Search the navigation hierarchy for a string.

        Experimental and not officially supported by the server; it may change at any time.

        Args:
            root_path: The navigation path to search under.
            search_string: The text to search for.
            seed_entity_field: The entity field to seed the hierarchy from.

        Returns:
            The matching hierarchy nodes.

        Example:
            .. code-block:: python

                matches = await sg.nav_search_string("/Project/65", "sh0")
        """
        params = {
            "root_path": root_path,
            "seed_entity_field": seed_entity_field,
            "search_criteria": {"search_string": search_string},
        }
        return await self._call_rpc("nav_search", params)

    async def nav_search_entity(
        self,
        root_path: str,
        entity: Mapping[str, Any],
        seed_entity_field: Mapping[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Search the navigation hierarchy for an entity.

        Experimental and not officially supported by the server; it may change at any time.

        Args:
            root_path: The navigation path to search under.
            entity: The entity to find.
            seed_entity_field: The entity field to seed the hierarchy from.

        Returns:
            The matching hierarchy nodes.

        Example:
            .. code-block:: python

                matches = await sg.nav_search_entity("/Project/65", {"type": "Shot", "id": 1})
        """
        params = {
            "root_path": root_path,
            "seed_entity_field": seed_entity_field,
            "search_criteria": {"entity": entity},
        }
        return await self._call_rpc("nav_search", params)

    async def get_session_token(self) -> str:
        """Return the current session token, asking the server for one if needed.

        Returns:
            The session token.

        Raises:
            ShotgunError: If the server's response has no session id.

        Example:
            .. code-block:: python

                token = await sg.get_session_token()
                other = AsyncShotgun(url, session_token=token)
        """
        await self._exchange_auth_token()
        if self.config.session_token:
            return self.config.session_token
        session_token = await self._request_session_token()
        self.config.session_token = session_token
        return session_token

    async def _request_session_token(self) -> str:
        """Ask the server for a new session token.

        Returns:
            The session token.

        Raises:
            ShotgunError: If the server's response has no session id.
        """
        response = await self._call_rpc("get_session_token", None, exchange_auth_token=False)
        session_token = (response or {}).get("session_id")
        if not session_token:
            raise ShotgunError(f"Could not extract session_id from {response}")
        return session_token

    async def _exchange_auth_token(self) -> None:
        """Swap a two-factor ``auth_token`` for a session token, once.

        Two-factor tokens are single-use, so the client switches to session authentication
        before its first authenticated call. Concurrent callers wait for the swap.
        """
        if not self._auth_token_pending:
            return
        async with self._auth_lock:
            if not self._auth_token_pending:
                return
            self.config.session_token = await self._request_session_token()
            self.config.user_login = None
            self.config.user_password = None
            self.config.auth_token = None
            self._auth_token_pending = False

    async def preferences_read(self, prefs: Sequence[str] | None = None) -> dict[str, Any]:
        """Return site preferences.

        Args:
            prefs: The preferences to return. Defaults to every preference available to the API.

        Returns:
            A dictionary of preference names to values.

        Raises:
            ShotgunError: If the server is too old.

        Example:
            .. code-block:: python

                prefs = await sg.preferences_read(["date_component_order"])
        """
        await self._ensure_minimum_version((7, 10, 0), "preferences_read")
        return await self._call_rpc("preferences_read", {"prefs": list(prefs or [])})

    async def user_subscriptions_read(self) -> list[dict[str, Any]]:
        """Return the users' subscriptions.

        Returns:
            One dictionary per user, with ``humanUserId`` and ``subscription`` keys.

        Example:
            .. code-block:: python

                subscriptions = await sg.user_subscriptions_read()
        """
        return await self._call_rpc("user_subscriptions_read", None)

    async def user_subscriptions_create(self, users: Sequence[Mapping[str, Any]]) -> bool:
        """Assign subscriptions to users.

        Args:
            users: One dictionary per user, with ``humanUserId`` and ``subscription`` keys. A
                subscription is ``None``, a string or a list of strings.

        Returns:
            ``True`` if the server accepted the request.

        Example:
            .. code-block:: python

                await sg.user_subscriptions_create(
                    [{"humanUserId": 42, "subscription": "SHOTGUN_STANDARD"}]
                )
        """
        response = await self._call_rpc("user_subscriptions_create", {"users": list(users)})
        if not isinstance(response, dict):
            return False
        return response.get("status") == "success"

    async def _ensure_server_version(
        self, version: tuple[int, ...], feature: str, readable: str
    ) -> None:
        """Check that the server is new enough for a feature, failing if it is unknown.

        Args:
            version: The minimum server version.
            feature: The feature's name, for the error message.
            readable: The minimum version as users know it, for the error message.

        Raises:
            ShotgunError: If the server is older than ``version`` or reports no version.
        """
        caps = await self._get_server_caps()
        if not caps.version or caps.version < version:
            raise ShotgunError(
                f"{feature} requires server version {readable} or higher, server is {caps.version}"
            )

    async def _ensure_minimum_version(self, version: tuple[int, ...], feature: str) -> None:
        """Check that the server is new enough for a feature, when it reports a version.

        Args:
            version: The minimum server version.
            feature: The feature's name, for the error message.

        Raises:
            ShotgunError: If the server reports a version older than ``version``.
        """
        caps = await self._get_server_caps()
        if caps.version and caps.version < version:
            raise ShotgunError(
                f"{feature} requires server version {'.'.join(map(str, version))} or higher, "
                f"server is {caps.version}"
            )

    # ------------------------------------------------------------------------------------------
    # RPC

    async def _call_rpc(
        self,
        method: str,
        params: JSONValue,
        include_auth_params: bool = True,
        first: bool = False,
        *,
        exchange_auth_token: bool = True,
    ) -> JSONValue:
        """Call a JSON API method on the server.

        Args:
            method: The API method, such as ``"read"``.
            params: The method's parameters.
            include_auth_params: Send authentication parameters.
            first: Return only the first result when the results are a list.
            exchange_auth_token: Swap a pending two-factor token for a session first.

        Returns:
            The decoded ``results`` of the response, or the whole response if it has none.

        Raises:
            ProtocolError: If the server returns an HTTP error.
            Fault: If the server reports an error for the call.
        """
        if include_auth_params and exchange_auth_token:
            await self._exchange_auth_token()
        LOG.debug("Starting rpc call to %s", method)
        params = transform_outbound(params, self.config.convert_datetimes_to_utc)
        payload = await self._build_payload(method, params, include_auth_params)
        encoded_payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "content-type": "application/json; charset=utf-8",
            "connection": "keep-alive",
        }
        if self.config.localized is True:
            headers["locale"] = "auto"

        attempt = 0
        while True:
            attempt += 1
            result = await self._make_call(
                "POST", self.config.api_path or "", encoded_payload, headers
            )
            LOG.debug("Completed rpc call to %s", method)
            try:
                self._parse_http_status(result.status)
            except ProtocolError as error:
                error.headers = result.headers
                # The server occasionally returns 502/504 for internal hiccups; retry those.
                if attempt != self.MAX_ATTEMPTS and error.errcode in (502, 504):
                    LOG.debug("Got a 502 or 504 response. Waiting and retrying...")
                    await asyncio.sleep(attempt * self.BACKOFF)
                    continue
                if error.errcode == 403:
                    # API access being blocked comes with an explanatory page.
                    error.errmsg += f": {result.body.decode('utf-8', errors='replace')}"
                raise
            break

        response = self._decode_response(result.headers, result.body)
        self._response_errors(response)
        response = transform_inbound(response, self.config.convert_datetimes_to_utc)
        if not isinstance(response, dict) or "results" not in response:
            return response
        results = response.get("results")
        if first and isinstance(results, list):
            return results[0]
        return results

    async def _auth_params(self) -> dict[str, Any]:
        """Return the authentication parameters for a request.

        Returns:
            The authentication parameters.

        Raises:
            ValueError: If the client has no credentials.
            ShotgunError: If the server is too old for session or sudo authentication.
        """
        override = _CREDENTIAL_OVERRIDE.get()
        if override is not None and override[0] is self:
            login, password, auth_token = override[1]
        else:
            login = self.config.user_login
            password = self.config.user_password
            auth_token = self.config.auth_token

        auth_params: dict[str, Any]
        if login and password:
            auth_params = {"user_login": str(login), "user_password": str(password)}
            if auth_token:
                auth_params["auth_token"] = str(auth_token)
        elif self.config.script_name and self.config.api_key:
            auth_params = {
                "script_name": str(self.config.script_name),
                "script_key": str(self.config.api_key),
            }
        elif self.config.session_token:
            caps = await self._get_server_caps()
            if caps.version and caps.version < (5, 3, 0):
                raise ShotgunError(
                    "Session token based authentication requires server version 5.3.0 or "
                    f"higher, server is {caps.version}"
                )
            auth_params = {"session_token": str(self.config.session_token)}
            # Ask the server to reject expired sessions (added in 5.4.4).
            if caps.version and caps.version > (5, 4, 3):
                auth_params["reject_if_expired"] = True
        else:
            raise ValueError("invalid auth params")

        if self.config.session_uuid:
            auth_params["session_uuid"] = self.config.session_uuid
        if self.config.sudo_as_login:
            caps = await self._get_server_caps()
            if caps.version and caps.version < (5, 3, 12):
                raise ShotgunError(
                    "Option 'sudo_as_login' requires server version 5.3.12 or higher, "
                    f"server is {caps.version}"
                )
            auth_params["sudo_as_login"] = self.config.sudo_as_login
        if self.config.extra_auth_params:
            auth_params.update(self.config.extra_auth_params)
        return auth_params

    async def _build_payload(
        self, method: str, params: JSONValue, include_auth_params: bool = True
    ) -> dict[str, Any]:
        """Build the JSON payload of an API call.

        Args:
            method: The API method.
            params: The method's parameters.
            include_auth_params: Add authentication parameters.

        Returns:
            The payload.

        Raises:
            ValueError: If ``method`` is empty.
        """
        if not method:
            raise ValueError("method is empty")
        call_params = []
        if include_auth_params:
            call_params.append(await self._auth_params())
        if params:
            call_params.append(params)
        return {"method_name": method, "params": call_params}

    async def _make_call(
        self, verb: str, path: str, body: bytes | None, headers: Mapping[str, str] | None
    ) -> _HTTPResult:
        """Send a request to the server, retrying SSL failures.

        Args:
            verb: The HTTP method.
            path: The path on the server, optionally with a query string.
            body: The request body.
            headers: Extra request headers.

        Returns:
            The response's status, headers and body.

        Raises:
            httpx2.HTTPError: If the request fails for a reason other than SSL, or every SSL
                attempt fails.
        """
        req_headers = {"user-agent": "; ".join(self._user_agents)}
        if self.config.authorization:
            req_headers["Authorization"] = self.config.authorization
        req_headers.update(headers or {})
        max_attempts = max(self.config.max_rpc_attempts, 1)
        interval = self.config.rpc_attempt_interval / 1000.0

        attempt = 0
        while True:
            attempt += 1
            try:
                return await self._http_request(verb, path, body or None, req_headers)
            except Exception as error:
                if not self._in_flight:
                    await self.close()
                if not _is_ssl_error(error) or attempt >= max_attempts:
                    LOG.debug("Request failed after %d attempt(s): %s", attempt, error)
                    raise
            LOG.debug(
                "Request failed, attempt %d of %d. Retrying in %.2f seconds...",
                attempt,
                max_attempts,
                interval,
            )
            await asyncio.sleep(interval)

    async def _http_request(
        self, verb: str, path: str, body: bytes | None, headers: Mapping[str, str]
    ) -> _HTTPResult:
        """Send one request to the server.

        Args:
            verb: The HTTP method.
            path: The path on the server, optionally with a query string.
            body: The request body.
            headers: The request headers.

        Returns:
            The response's status, headers and body.
        """
        url = self._url(path)
        LOG.debug("Request is %s:%s", verb, url)
        async with self._request_slot():
            client = await self._get_connection(replace_stale=True)
            response = await client.request(
                verb, url, content=body, headers=headers, timeout=self._timeout()
            )
        # Only a completed request restarts the idle clock.
        self._connection_last_used = time.monotonic()
        LOG.debug("Response status is %s %s", response.status_code, response.reason_phrase)
        return _HTTPResult(
            (response.status_code, response.reason_phrase),
            {key.lower(): value for key, value in response.headers.items()},
            response.content,
        )

    def _request_slot(self) -> "_RequestSlot":
        """Return a context manager that holds one of the client's request slots.

        Returns:
            The context manager.
        """
        return _RequestSlot(self)

    def _parse_http_status(self, status: tuple[int, str]) -> None:
        """Raise for an HTTP error status.

        Args:
            status: The ``(code, reason)`` of the response.

        Raises:
            ProtocolError: If the status is 300 or above.
        """
        code, errmsg = status
        if code >= 300:
            if code == 503:
                errmsg = (
                    "Flow Production Tracking is currently down for maintenance or too busy to "
                    "reply. Please try again later."
                )
            raise ProtocolError(self.config.server or "", code, errmsg, {})

    @staticmethod
    def _decode_response(headers: Mapping[str, str], body: bytes) -> JSONValue:
        """Decode a response body.

        Args:
            headers: The response headers, with lower-case names.
            body: The response body.

        Returns:
            The decoded JSON for JSON content types, else the raw body.
        """
        if not body:
            return body
        content_type = (headers.get("content-type") or "application/json").lower()
        if content_type.startswith(("application/json", "text/javascript")):
            return json.loads(body)
        return body

    @staticmethod
    def _response_errors(sg_response: JSONValue) -> None:
        """Raise the error the server reported, if any.

        Args:
            sg_response: The decoded response.

        Raises:
            AuthenticationFault: For authentication errors.
            MissingTwoFactorAuthenticationFault: When a two-factor token is needed.
            UserCredentialsNotAllowedForSSOAuthenticationFault: When the site requires SSO.
            UserCredentialsNotAllowedForOxygenAuthenticationFault: When the site requires
                Autodesk Identity.
            Fault: For any other error.
        """
        if not isinstance(sg_response, dict) or not sg_response.get("exception"):
            return
        code = sg_response.get("error_code")
        if code == _ERR_AUTH:
            raise AuthenticationFault(sg_response.get("message", "Unknown Authentication Error"))
        if code == _ERR_2FA:
            raise MissingTwoFactorAuthenticationFault(
                sg_response.get("message", "Unknown 2FA Authentication Error")
            )
        if code == _ERR_SSO:
            raise UserCredentialsNotAllowedForSSOAuthenticationFault(
                sg_response.get(
                    "message",
                    "Authentication using username/password is not allowed for an SSO-enabled "
                    "Flow Production Tracking site",
                )
            )
        if code == _ERR_OXYGEN:
            raise UserCredentialsNotAllowedForOxygenAuthenticationFault(
                sg_response.get(
                    "message",
                    "Authentication using username/password is not allowed for an Autodesk "
                    "Identity enabled Flow Production Tracking site",
                )
            )
        raise Fault(sg_response.get("message", "Unknown Error"))

    async def _parse_records(self, records: JSONValue) -> list[Any]:
        """Post-process records returned by the server.

        Turns ``&lt;`` back into ``<`` in strings, adds ``local_path`` and a ``file://`` URL to
        local file links, and builds thumbnail URLs for servers older than 3.3.0.

        Args:
            records: A list of records, or a single record.

        Returns:
            The processed records, as a list.
        """
        if not records:
            return []
        items = list(records) if isinstance(records, (list, tuple)) else [records]
        for record in items:
            if not isinstance(record, dict):
                continue
            for key, value in list(record.items()):
                if not value:
                    continue
                if isinstance(value, str):
                    record[key] = value.replace("&lt;", "<")
                if key == "image":
                    caps = await self._get_server_caps()
                    if caps.version and caps.version < (3, 3, 0):
                        record["image"] = await self._build_thumb_url(record["type"], record["id"])
                        continue
                path_field = self.client_caps.local_path_field
                if (
                    isinstance(value, dict)
                    and value.get("link_type") == "local"
                    and path_field in value
                ):
                    local_path = value[path_field]
                    value["local_path"] = local_path
                    value["url"] = f"file://{local_path or ''}"
        return items

    async def _build_thumb_url(self, entity_type: str, entity_id: int) -> str:
        """Ask a pre-3.3.0 server for an entity's thumbnail URL.

        Args:
            entity_type: The entity's type.
            entity_id: The entity's id.

        Returns:
            The thumbnail's absolute URL.

        Raises:
            ShotgunError: If the server reports an error.
            RuntimeError: If the server returns an unknown code.
        """
        query = urllib.parse.urlencode({"entity_type": entity_type, "entity_id": entity_id})
        result = await self._make_call("GET", f"/upload/get_thumbnail_url?{query}", None, None)
        code_text, thumb_url = result.body.decode("utf-8").splitlines()[:2]
        code = int(code_text)
        if code == 0:
            raise ShotgunError(thumb_url)
        if code == 1:
            return self._url(thumb_url.strip())
        raise RuntimeError(f"Unknown code {code} {thumb_url}")


class _RequestSlot:
    """Holds one of a client's request slots and counts the request as in flight."""

    def __init__(self, sg: AsyncShotgun) -> None:
        """Create the slot holder.

        Args:
            sg: The client whose slots to use.
        """
        self._sg = sg

    async def __aenter__(self) -> None:
        """Wait for a free slot, then take it."""
        await self._sg._request_slots.acquire()
        self._sg._in_flight += 1

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Release the slot.

        Args:
            exc_type: The type of the exception that ended the block, if any.
            exc: The exception that ended the block, if any.
            traceback: The exception's traceback, if any.
        """
        self._sg._in_flight -= 1
        self._sg._request_slots.release()
