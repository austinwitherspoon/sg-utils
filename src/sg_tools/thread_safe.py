"""A thread-safe version of :class:`shotgun_api3.Shotgun`.

A regular ``Shotgun`` connection cannot be shared across threads. :class:`ThreadSafeShotgun`
can: it is a ``Shotgun`` subclass that runs every API call on a background thread pool. Each
worker thread gets its own ``Shotgun`` connection, and all of them share one login session.

Example:
    >>> from sg_tools import ThreadSafeShotgun
    >>> issubclass(ThreadSafeShotgun, Shotgun)
    True
"""

from __future__ import annotations

import functools
import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from types import TracebackType
from typing import TYPE_CHECKING, Any, Concatenate, ParamSpec, TypeVar, cast, overload

from shotgun_api3.shotgun import AuthenticationFault, ServerCapabilities, Shotgun

__all__ = ["DEFAULT_MAX_WORKERS", "ThreadSafeShotgun"]

logger: logging.Logger = logging.getLogger(__name__)

DEFAULT_MAX_WORKERS: int = 10
"""Default number of worker threads used by :class:`ThreadSafeShotgun`."""

_Params = ParamSpec("_Params")
_Result = TypeVar("_Result")
_Result_co = TypeVar("_Result_co", covariant=True)

if TYPE_CHECKING:
    from typing import Protocol

    class _WrappedMethod(Protocol[_Params, _Result_co]):
        """Type helper so type checkers see wrapped Shotgun methods with their real signatures."""

        @overload
        def __get__(
            self, instance: None, owner: type[object]
        ) -> Callable[Concatenate[ThreadSafeShotgun, _Params], _Result_co]: ...
        @overload
        def __get__(
            self, instance: ThreadSafeShotgun, owner: type[object]
        ) -> Callable[_Params, _Result_co]: ...
        def __call__(
            self, instance: ThreadSafeShotgun, /, *args: _Params.args, **kwargs: _Params.kwargs
        ) -> _Result_co:
            """Call the method on an instance."""
            ...


def _wrap_method(
    method: Callable[Concatenate[Shotgun, _Params], _Result],
    *,
    retry_on_expired_session: bool = True,
) -> _WrappedMethod[_Params, _Result]:
    """Wrap a ``Shotgun`` method so it runs on the thread pool.

    Keeps the original method's name, docstring, and signature.

    Args:
        method: The ``Shotgun`` method to wrap, such as ``Shotgun.find``.
        retry_on_expired_session: If ``True``, refresh the session and retry once when a call
            fails with :class:`~shotgun_api3.AuthenticationFault`. Turn this off for methods
            that can fail authentication because of their own arguments.

    Returns:
        A method that runs ``method`` on a worker thread and returns its result.
    """

    @functools.wraps(method)
    def wrapper(
        self: ThreadSafeShotgun, /, *args: _Params.args, **kwargs: _Params.kwargs
    ) -> _Result:
        """Run the wrapped ``Shotgun`` method on a worker thread.

        Args:
            self: The :class:`ThreadSafeShotgun` instance.
            *args: Positional arguments for the wrapped method.
            **kwargs: Keyword arguments for the wrapped method.

        Returns:
            The result from the wrapped method.
        """
        return self._run(method, retry_on_expired_session, *args, **kwargs)

    wrapper.__qualname__ = f"ThreadSafeShotgun.{wrapper.__name__}"
    return cast("_WrappedMethod[_Params, _Result]", wrapper)


def _get_server_caps(connection: Shotgun) -> ServerCapabilities:
    """Return a connection's ``server_caps`` property.

    Args:
        connection: The connection to read from.

    Returns:
        The connection's server capabilities.
    """
    return connection.server_caps


def _get_server_info(connection: Shotgun) -> dict[str, Any]:
    """Return a connection's ``server_info`` property.

    Args:
        connection: The connection to read from.

    Returns:
        The connection's server information.
    """
    return connection.server_info


class _WorkerState(threading.local):
    """Connection data stored separately for each worker thread."""

    connection: Shotgun | None = None
    """This worker thread's own ``Shotgun`` connection."""

    session_token: str | None = None
    """The session token used to create ``connection``."""

    close_count: int = 0
    """Tracks whether this thread has handled the latest :meth:`ThreadSafeShotgun.close` call."""


class ThreadSafeShotgun(Shotgun):
    """A ``Shotgun`` client that is safe to share across threads.

    Takes the same arguments as :class:`shotgun_api3.Shotgun`, plus ``max_workers``. Every
    public ``Shotgun`` method (``find``, ``create``, ``update``, ``batch``, ``upload``, and so
    on) runs on an internal thread pool and waits for the result, so it behaves just like a
    normal ``Shotgun`` connection.

    Each worker thread creates its own ``Shotgun`` connection the first time it is used, and
    all workers share one session token. At most ``max_workers`` requests run at the same time;
    extra calls wait for a free worker.

    If the session expires, a new session token is fetched and the failed call is retried once
    (unless the client was created with a ``session_token`` directly).

    Settings changed with :meth:`add_user_agent`, :meth:`reset_user_agent`, and
    :meth:`set_session_uuid` apply to every worker connection on its next request.

    Use this class in a ``with`` block, or call :meth:`shutdown` when you are done, to stop
    the worker threads.

    Args:
        base_url: URL of the site, such as ``https://example.shotgrid.autodesk.com``.
        script_name: API script name (used with ``api_key``).
        api_key: API script key.
        convert_datetimes_to_utc: Convert ``datetime`` values between local time and UTC.
        http_proxy: Proxy server URL, as ``[user:password@]host[:port]``.
        connect: Connect to the site right away to verify it is reachable.
        ca_certs: Path to a certificate file used to verify the site's SSL certificate.
        login: Human user login name (used with ``password``).
        password: Human user password.
        sudo_as_login: Login of a user whose permissions apply to all requests.
        session_token: Existing session token to use instead of credentials.
        auth_token: One-time two-factor code (used with ``login`` and ``password``).
        max_workers: Maximum number of worker threads and concurrent requests.

    Raises:
        ValueError: If ``max_workers`` is less than 1, or the login arguments are invalid.

    Example:
        Share one instance across many threads:

        .. code-block:: python

            import os
            from concurrent.futures import ThreadPoolExecutor

            from sg_tools import ThreadSafeShotgun

            with ThreadSafeShotgun(
                os.environ["SG_URL"],
                script_name=os.environ["SG_SCRIPT_NAME"],
                api_key=os.environ["SG_API_KEY"],
            ) as sg:
                with ThreadPoolExecutor(max_workers=32) as pool:
                    shots = list(pool.map(
                        lambda shot_id: sg.find_one("Shot", [["id", "is", shot_id]], ["code"]),
                        range(1, 1001),
                    ))

        Creating one without connecting to a site:

        >>> ThreadSafeShotgun("https://example.invalid", "script", "key", connect=False).shutdown()
    """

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
        max_workers: int = DEFAULT_MAX_WORKERS,
    ) -> None:
        """Create the client and its worker thread pool.

        See the class docstring for the arguments.

        Raises:
            ValueError: If ``max_workers`` is less than 1, or the login arguments are invalid.
        """
        if max_workers < 1:
            raise ValueError(f"max_workers must be at least 1, got {max_workers}")

        # Private connection used only to validate credentials and fetch session tokens.
        self._auth_connection: Shotgun = Shotgun(
            base_url,
            script_name=script_name,
            api_key=api_key,
            convert_datetimes_to_utc=convert_datetimes_to_utc,
            http_proxy=http_proxy,
            connect=connect,
            ca_certs=ca_certs,
            login=login,
            password=password,
            sudo_as_login=sudo_as_login,
            session_token=session_token,
            auth_token=auth_token,
        )
        # Initialize Shotgun base attributes without credentials or a live connection.
        super().__init__(
            base_url,
            convert_datetimes_to_utc=convert_datetimes_to_utc,
            http_proxy=http_proxy,
            connect=False,
            ca_certs=ca_certs,
            sudo_as_login=sudo_as_login,
        )
        auth_config = self._auth_connection.config
        self._can_refresh_session: bool = bool(auth_config.script_name or auth_config.user_login)
        self._connection_url: str = base_url
        self._convert_datetimes_to_utc: bool = convert_datetimes_to_utc
        self._http_proxy: str | None = http_proxy
        self._ca_certs: str | None = ca_certs
        self._sudo_as_login: str | None = sudo_as_login
        self._session_token: str | None = None
        self._session_lock: threading.Lock = threading.Lock()
        self._close_count: int = 0
        self._worker_state: _WorkerState = _WorkerState()
        self._max_workers: int = max_workers
        self._executor: ThreadPoolExecutor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="ThreadSafeShotgun"
        )

    @property
    def max_workers(self) -> int:
        """The maximum number of requests that can run at the same time."""
        return self._max_workers

    # ------------------------------------------------------------------------------------
    # Lifecycle

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        """Stop the worker threads. Calling any API method after this raises :class:`RuntimeError`.

        Args:
            wait: Wait for running and queued requests to finish before returning.
            cancel_futures: Cancel queued requests that have not started yet.

        Example:
            >>> sg = ThreadSafeShotgun("https://example.invalid", "script", "key", connect=False)
            >>> sg.shutdown()
            >>> sg.find("Shot", [])
            Traceback (most recent call last):
            ...
            RuntimeError: cannot schedule new futures after shutdown
        """
        self._executor.shutdown(wait=wait, cancel_futures=cancel_futures)
        with self._session_lock:
            self._auth_connection.close()

    def __enter__(self) -> ThreadSafeShotgun:
        """Enter a ``with`` block and return this client.

        Returns:
            This client.
        """
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Shut down the worker threads when leaving a ``with`` block.

        Args:
            exc_type: Exception type raised inside the ``with`` block, if any.
            exc_value: Exception instance raised inside the ``with`` block, if any.
            traceback: Exception traceback, if any.
        """
        self.shutdown()

    def close(self) -> None:
        """Close the connections to the server.

        Each worker thread closes its connection before its next request and reopens it
        automatically when needed. Use :meth:`shutdown` to stop the worker threads.
        """
        with self._session_lock:
            self._close_count += 1
            self._auth_connection.close()

    # ------------------------------------------------------------------------------------
    # Session handling

    def get_session_token(self) -> str:
        """Return the session token shared by all worker connections.

        Fetches a token from the server on the first call, then reuses it on later calls.

        Returns:
            The session token.
        """
        token = self._session_token
        if token is not None:
            return token
        with self._session_lock:
            if self._session_token is None:
                self._apply_settings(self._auth_connection)
                self._session_token = self._auth_connection.get_session_token()
                logger.debug("Fetched session token for %s", self.base_url)
            return self._session_token

    def _refresh_session(self, expired_token: str) -> bool:
        """Fetch a new session token if the current one expired.

        Only the first worker to see an expired token fetches a new one; other workers reuse it.

        Args:
            expired_token: The token that failed.

        Returns:
            ``True`` if a new token is ready, or ``False`` if this client cannot refresh its
            session (for example, when created from a session token directly).
        """
        if not self._can_refresh_session:
            return False
        with self._session_lock:
            if self._session_token == expired_token:
                logger.info("Session for %s expired; fetching a new session token", self.base_url)
                self._auth_connection.config.session_token = None
                self._apply_settings(self._auth_connection)
                self._session_token = self._auth_connection.get_session_token()
        return True

    # ------------------------------------------------------------------------------------
    # Worker helpers

    def _run(
        self,
        method: Callable[Concatenate[Shotgun, _Params], _Result],
        retry_on_expired_session: bool,
        /,
        *args: _Params.args,
        **kwargs: _Params.kwargs,
    ) -> _Result:
        """Run ``method`` on a worker thread and wait for the result.

        Args:
            method: The ``Shotgun`` method (or helper function) to call.
            retry_on_expired_session: Whether to refresh the session and retry once on
                :class:`~shotgun_api3.AuthenticationFault`.
            *args: Positional arguments for ``method``.
            **kwargs: Keyword arguments for ``method``.

        Returns:
            The result from ``method``.

        Raises:
            RuntimeError: If this client has been shut down.
        """

        def call() -> _Result:
            """Run ``method`` on the current worker thread.

            Returns:
                The result from ``method``.
            """
            return self._run_on_worker(method, retry_on_expired_session, *args, **kwargs)

        return self._executor.submit(call).result()

    def _run_on_worker(
        self,
        method: Callable[Concatenate[Shotgun, _Params], _Result],
        retry_on_expired_session: bool,
        /,
        *args: _Params.args,
        **kwargs: _Params.kwargs,
    ) -> _Result:
        """Run ``method`` using this worker thread's connection.

        Args:
            method: The ``Shotgun`` method (or helper function) to call.
            retry_on_expired_session: Whether to refresh the session and retry once on
                :class:`~shotgun_api3.AuthenticationFault`.
            *args: Positional arguments for ``method``.
            **kwargs: Keyword arguments for ``method``.

        Returns:
            The result from ``method``.

        Raises:
            AuthenticationFault: If authentication fails and cannot be retried, or fails again
                after refreshing the session.
        """
        connection, token = self._get_worker_connection()
        try:
            return method(connection, *args, **kwargs)
        except AuthenticationFault:
            if not (retry_on_expired_session and self._refresh_session(token)):
                raise
        connection, _ = self._get_worker_connection()
        return method(connection, *args, **kwargs)

    def _get_worker_connection(self) -> tuple[Shotgun, str]:
        """Get this worker thread's ``Shotgun`` connection, creating or updating it if needed.

        Returns:
            A ``(connection, session_token)`` pair for this worker thread.
        """
        state = self._worker_state
        token = self.get_session_token()
        connection = state.connection
        if connection is None or state.session_token != token:
            if connection is not None:
                connection.close()
            logger.debug(
                "Creating connection to %s for %s", self.base_url, threading.current_thread().name
            )
            connection = Shotgun(
                self._connection_url,
                convert_datetimes_to_utc=self._convert_datetimes_to_utc,
                http_proxy=self._http_proxy,
                connect=False,
                ca_certs=self._ca_certs,
                sudo_as_login=self._sudo_as_login,
                session_token=token,
            )
            state.connection = connection
            state.session_token = token
            state.close_count = self._close_count
        elif state.close_count != self._close_count:
            connection.close()
            state.close_count = self._close_count
        self._apply_settings(connection)
        return connection, token

    def _apply_settings(self, connection: Shotgun) -> None:
        """Copy user agent and session UUID settings to ``connection``.

        Args:
            connection: The connection to update.
        """
        connection._user_agents = list(self._user_agents)
        connection.config.session_uuid = self.config.session_uuid

    # ------------------------------------------------------------------------------------
    # Properties

    @property
    def server_caps(self) -> ServerCapabilities:
        """Server capabilities for the connected site."""
        return self._run(_get_server_caps, True)

    @property
    def server_info(self) -> dict[str, Any]:  # Any: matches Shotgun.server_info
        """Server information for the connected site."""
        return self._run(_get_server_info, True)

    # ------------------------------------------------------------------------------------
    # Wrapped Shotgun methods (kept in the same order as Shotgun's own methods)

    connect = _wrap_method(Shotgun.connect)
    info = _wrap_method(Shotgun.info)
    find_one = _wrap_method(Shotgun.find_one)
    find = _wrap_method(Shotgun.find)
    summarize = _wrap_method(Shotgun.summarize)
    create = _wrap_method(Shotgun.create)
    update = _wrap_method(Shotgun.update)
    delete = _wrap_method(Shotgun.delete)
    revive = _wrap_method(Shotgun.revive)
    batch = _wrap_method(Shotgun.batch)
    work_schedule_read = _wrap_method(Shotgun.work_schedule_read)
    work_schedule_update = _wrap_method(Shotgun.work_schedule_update)
    follow = _wrap_method(Shotgun.follow)
    unfollow = _wrap_method(Shotgun.unfollow)
    followers = _wrap_method(Shotgun.followers)
    following = _wrap_method(Shotgun.following)
    schema_entity_read = _wrap_method(Shotgun.schema_entity_read)
    schema_read = _wrap_method(Shotgun.schema_read)
    schema_field_read = _wrap_method(Shotgun.schema_field_read)
    schema_field_create = _wrap_method(Shotgun.schema_field_create)
    schema_field_update = _wrap_method(Shotgun.schema_field_update)
    schema_field_delete = _wrap_method(Shotgun.schema_field_delete)
    share_thumbnail = _wrap_method(Shotgun.share_thumbnail)
    upload_thumbnail = _wrap_method(Shotgun.upload_thumbnail)
    upload_filmstrip_thumbnail = _wrap_method(Shotgun.upload_filmstrip_thumbnail)
    upload = _wrap_method(Shotgun.upload)
    download_attachment = _wrap_method(Shotgun.download_attachment)
    get_auth_cookie_handler = _wrap_method(Shotgun.get_auth_cookie_handler)
    get_attachment_download_url = _wrap_method(Shotgun.get_attachment_download_url)
    # A wrong password raises AuthenticationFault, which is not an expired session.
    authenticate_human_user = _wrap_method(
        Shotgun.authenticate_human_user, retry_on_expired_session=False
    )
    update_project_last_accessed = _wrap_method(Shotgun.update_project_last_accessed)
    note_thread_read = _wrap_method(Shotgun.note_thread_read)
    text_search = _wrap_method(Shotgun.text_search)
    activity_stream_read = _wrap_method(Shotgun.activity_stream_read)
    nav_expand = _wrap_method(Shotgun.nav_expand)
    nav_search_string = _wrap_method(Shotgun.nav_search_string)
    nav_search_entity = _wrap_method(Shotgun.nav_search_entity)
    preferences_read = _wrap_method(Shotgun.preferences_read)
    user_subscriptions_read = _wrap_method(Shotgun.user_subscriptions_read)
    user_subscriptions_create = _wrap_method(Shotgun.user_subscriptions_create)
    export_page = _wrap_method(Shotgun.export_page)
