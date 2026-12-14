"""Unit tests for ``sg_utils.thread_safe`` using fake-sg."""

import inspect
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import pytest
from shotgun_api3.shotgun import AuthenticationFault, Fault, ServerCapabilities, Shotgun

from sg_utils import DEFAULT_MAX_WORKERS, ThreadSafeShotgun
from tests.conftest import FAKE_SG_API_KEY, FAKE_SG_SCRIPT_NAME

# Public Shotgun attributes that should not be wrapped to run on the thread pool.
NOT_WRAPPED = {
    "MAX_ATTEMPTS",  # class constants
    "BACKOFF",
    "add_user_agent",  # local settings, copied to each worker before every request
    "reset_user_agent",
    "set_session_uuid",
    "schema",  # deprecated methods that only raise
    "entity_types",
}

# Methods implemented directly on ThreadSafeShotgun instead of using ``_wrap_method``.
CUSTOM_METHODS = {"get_session_token", "close", "server_caps", "server_info"}


@pytest.fixture
def make_sg(fake_sg_url: str) -> Iterator[Callable[..., ThreadSafeShotgun]]:
    """Return a helper that creates ThreadSafeShotgun instances and shuts them down after."""
    created: list[ThreadSafeShotgun] = []

    def factory(**kwargs: object) -> ThreadSafeShotgun:
        """Create a ThreadSafeShotgun using fake-sg script credentials by default."""
        if "session_token" not in kwargs:
            kwargs.setdefault("script_name", FAKE_SG_SCRIPT_NAME)
            kwargs.setdefault("api_key", FAKE_SG_API_KEY)
        sg = ThreadSafeShotgun(fake_sg_url, **kwargs)  # ty: ignore[invalid-argument-type]
        created.append(sg)
        return sg

    yield factory
    for sg in created:
        sg.shutdown(cancel_futures=True)


@pytest.fixture
def tsg(make_sg: Callable[..., ThreadSafeShotgun]) -> ThreadSafeShotgun:
    """Return a default ThreadSafeShotgun connected to fake-sg."""
    return make_sg()


def get_worker_connection(sg: ThreadSafeShotgun) -> Shotgun:
    """Return the Shotgun connection used by a worker thread."""
    return sg._run(lambda connection: connection, True)


# --- Class setup ------------------------------------------------------------------------


def test_is_a_shotgun(tsg: ThreadSafeShotgun) -> None:
    """ThreadSafeShotgun is a Shotgun subclass and defaults to 10 workers."""
    assert isinstance(tsg, Shotgun)
    assert tsg.max_workers == DEFAULT_MAX_WORKERS == 10


def test_all_public_shotgun_methods_are_overridden() -> None:
    """Every public Shotgun method is overridden except the expected ones."""
    public = {name for name in dir(Shotgun) if not name.startswith("_")}
    not_overridden = {
        name for name in public if getattr(ThreadSafeShotgun, name) is getattr(Shotgun, name)
    }
    assert not_overridden == NOT_WRAPPED


@pytest.mark.parametrize(
    "name",
    sorted(
        name
        for name in dir(Shotgun)
        if not name.startswith("_") and name not in NOT_WRAPPED | CUSTOM_METHODS
    ),
)
def test_wrapped_method_keeps_signature_and_docs(name: str) -> None:
    """Wrapped methods keep Shotgun's original signature, docstring, and annotations."""
    original = getattr(Shotgun, name)
    wrapped = getattr(ThreadSafeShotgun, name)
    assert inspect.signature(wrapped) == inspect.signature(original)
    assert wrapped.__doc__ == original.__doc__
    assert wrapped.__annotations__ == original.__annotations__
    assert wrapped.__wrapped__ is original
    assert wrapped.__qualname__ == f"ThreadSafeShotgun.{name}"


def test_rejects_invalid_max_workers(fake_sg_url: str) -> None:
    """Passing max_workers less than 1 raises ValueError."""
    with pytest.raises(ValueError, match="max_workers must be at least 1"):
        ThreadSafeShotgun(fake_sg_url, FAKE_SG_SCRIPT_NAME, FAKE_SG_API_KEY, max_workers=0)


def test_rejects_invalid_credentials(fake_sg_url: str) -> None:
    """Invalid login arguments raise ValueError just like Shotgun."""
    with pytest.raises(ValueError, match="script_name provided without api_key"):
        ThreadSafeShotgun(fake_sg_url, script_name=FAKE_SG_SCRIPT_NAME)


def test_credentials_not_stored_on_public_config(tsg: ThreadSafeShotgun) -> None:
    """Credentials are kept on the private auth connection, not on self.config."""
    assert tsg.config.script_name is None
    assert tsg.config.api_key is None


# --- Basic API calls --------------------------------------------------------------------


def test_basic_crud_methods(tsg: ThreadSafeShotgun) -> None:
    """Create, find, update, delete, revive, batch, and summarize all work."""
    project = tsg.create("Project", {"name": "Test"})
    shot = tsg.create("Shot", {"code": "sh010", "project": project})
    assert tsg.find_one("Shot", [["id", "is", shot["id"]]], ["code"]) == {
        "type": "Shot",
        "id": shot["id"],
        "code": "sh010",
    }
    tsg.update("Shot", shot["id"], {"code": "sh020"})
    assert tsg.find("Shot", [], ["code"]) == [{"type": "Shot", "id": shot["id"], "code": "sh020"}]
    assert tsg.delete("Shot", shot["id"]) is True
    assert tsg.find("Shot", []) == []
    assert tsg.revive("Shot", shot["id"]) is True
    batch = tsg.batch(
        [
            {
                "request_type": "create",
                "entity_type": "Shot",
                "data": {"code": "sh030", "project": project},
            }
        ]
    )
    assert batch[0]["code"] == "sh030"
    summary = tsg.summarize("Shot", [], [{"field": "id", "type": "count"}])
    assert summary["summaries"]["id"] == 2


def test_schema_and_server_info(tsg: ThreadSafeShotgun) -> None:
    """Schema methods, info, connect, server_caps, and server_info all work."""
    assert "Shot" in tsg.schema_entity_read()
    assert "code" in tsg.schema_field_read("Shot")
    assert "version" in tsg.info()
    assert isinstance(tsg.server_caps, ServerCapabilities)
    assert tsg.server_info["version"] == tsg.server_caps.server_info["version"]
    tsg.connect()


def test_attachment_helpers(tsg: ThreadSafeShotgun) -> None:
    """Attachment URL and cookie helpers work with the shared session token."""
    assert tsg.get_attachment_download_url(5).endswith("/file_serve/attachment/5")
    handler = tsg.get_auth_cookie_handler()
    cookies = {cookie.name: cookie.value for cookie in handler.cookiejar}
    assert cookies["_session_id"] == tsg.get_session_token()


def test_errors_reach_the_caller(tsg: ThreadSafeShotgun) -> None:
    """Errors raised on a worker thread are re-raised to the caller."""
    with pytest.raises(Fault):
        tsg.find("NotAnEntityType", [])


def test_deprecated_methods_still_raise(tsg: ThreadSafeShotgun) -> None:
    """Deprecated Shotgun methods still raise their deprecation error."""
    with pytest.raises(Exception, match="Deprecated"):
        tsg.entity_types()


# --- Threading --------------------------------------------------------------------------


def test_each_worker_gets_its_own_connection(
    make_sg: Callable[..., ThreadSafeShotgun],
) -> None:
    """Each worker thread uses its own connection, all sharing one session token."""
    workers = 4
    sg = make_sg(max_workers=workers)
    barrier = threading.Barrier(workers, timeout=10)

    def check_worker(connection: Shotgun) -> tuple[int, int, str | None]:
        """Wait for all workers, then return this thread ID, connection ID, and token."""
        barrier.wait()
        return threading.get_ident(), id(connection), connection.config.session_token

    with ThreadPoolExecutor(max_workers=workers) as callers:
        results = list(callers.map(lambda _: sg._run(check_worker, True), range(workers)))

    threads, connections, tokens = zip(*results, strict=True)
    assert len(set(threads)) == workers
    assert len(set(connections)) == workers
    assert set(tokens) == {sg.get_session_token()}
    assert threading.get_ident() not in threads


def test_worker_reuses_its_connection(make_sg: Callable[..., ThreadSafeShotgun]) -> None:
    """A worker thread creates its connection once and reuses it."""
    sg = make_sg(max_workers=1)
    assert get_worker_connection(sg) is get_worker_connection(sg)


def test_session_token_fetched_once_across_threads(
    tsg: ThreadSafeShotgun, fake_sg: Shotgun
) -> None:
    """Many threads calling at once only fetch the session token one time."""
    fake_sg.create("Project", {"name": "Test"})
    with (
        mock.patch.object(
            tsg._auth_connection,
            "get_session_token",
            wraps=tsg._auth_connection.get_session_token,
        ) as get_token,
        ThreadPoolExecutor(max_workers=20) as callers,
    ):
        results = list(callers.map(lambda _: tsg.find("Project", []), range(50)))
    assert get_token.call_count == 1
    assert all(len(result) == 1 for result in results)


def test_max_workers_limits_concurrent_requests(make_sg: Callable[..., ThreadSafeShotgun]) -> None:
    """No more than max_workers requests run at the same time."""
    sg = make_sg(max_workers=2)
    lock = threading.Lock()
    running = 0
    peak = 0

    def track_running(_connection: Shotgun) -> None:
        """Count how many calls are running at the same time."""
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.05)
        with lock:
            running -= 1

    with ThreadPoolExecutor(max_workers=8) as callers:
        list(callers.map(lambda _: sg._run(track_running, True), range(8)))
    assert peak == 2


def test_created_with_session_token(
    make_sg: Callable[..., ThreadSafeShotgun], fake_sg: Shotgun
) -> None:
    """A client created with an existing session token uses that token."""
    token = fake_sg.get_session_token()
    sg = make_sg(session_token=token)
    assert sg.get_session_token() == token
    assert sg.find("Project", []) == []


# --- Settings ---------------------------------------------------------------------------


def test_settings_apply_to_worker_connections(
    make_sg: Callable[..., ThreadSafeShotgun],
) -> None:
    """User agent and session UUID changes are copied to worker connections."""
    sg = make_sg(max_workers=1)
    connection = get_worker_connection(sg)
    sg.add_user_agent("my_tool 1.0")
    sg.set_session_uuid("5a1d49b0-0c69-11e0-a24c-003048d17544")
    assert get_worker_connection(sg) is connection
    assert "my_tool 1.0" in connection._user_agents
    assert connection.config.session_uuid == "5a1d49b0-0c69-11e0-a24c-003048d17544"
    sg.reset_user_agent()
    get_worker_connection(sg)
    assert "my_tool 1.0" not in connection._user_agents


# --- Expired sessions -------------------------------------------------------------------


def expire_session(sg: ThreadSafeShotgun) -> None:
    """Replace the client's token with an invalid one to simulate an expired session."""
    sg.get_session_token()
    sg._session_token = "expired-session-token"
    sg._auth_connection.config.session_token = "expired-session-token"


def test_expired_session_refreshes_and_retries(
    make_sg: Callable[..., ThreadSafeShotgun],
) -> None:
    """An expired session fetches a new token and retries the failed call."""
    sg = make_sg(max_workers=1)
    sg.create("Project", {"name": "Test"})
    expire_session(sg)
    assert len(sg.find("Project", [])) == 1
    assert sg.get_session_token() != "expired-session-token"


def test_session_token_client_cannot_refresh(fake_sg_url: str) -> None:
    """A client created with a session token raises if that token is rejected."""
    with (
        ThreadSafeShotgun(fake_sg_url, session_token="bogus") as sg,
        pytest.raises(AuthenticationFault),
    ):
        sg.find("Project", [])


def test_refresh_skips_if_already_updated(tsg: ThreadSafeShotgun) -> None:
    """Refreshing with an old token does nothing if the token was already replaced."""
    current = tsg.get_session_token()
    with mock.patch.object(tsg._auth_connection, "get_session_token") as get_token:
        assert tsg._refresh_session("an-older-token") is True
    get_token.assert_not_called()
    assert tsg.get_session_token() == current


def test_authenticate_human_user_does_not_refresh_session(tsg: ThreadSafeShotgun) -> None:
    """A bad password in authenticate_human_user does not trigger a session refresh."""
    with (
        mock.patch.object(Shotgun, "find_one", side_effect=AuthenticationFault("bad password")),
        mock.patch.object(tsg, "_refresh_session") as refresh,
        pytest.raises(AuthenticationFault, match="bad password"),
    ):
        tsg.authenticate_human_user("someone", "wrong")
    refresh.assert_not_called()


def test_authenticate_human_user_unknown_user(tsg: ThreadSafeShotgun) -> None:
    """authenticate_human_user returns None for an unknown user."""
    assert tsg.authenticate_human_user("nobody", "password") is None


# --- Cleanup ----------------------------------------------------------------------------


def test_close_closes_worker_connection_once(
    make_sg: Callable[..., ThreadSafeShotgun],
) -> None:
    """close() makes each worker close its connection once before its next request."""
    sg = make_sg(max_workers=1)
    connection = get_worker_connection(sg)
    with mock.patch.object(connection, "close", wraps=connection.close) as close:
        sg.close()
        close.assert_not_called()
        assert sg.find("Project", []) == []
        assert sg.find("Project", []) == []
    close.assert_called_once_with()
    assert get_worker_connection(sg) is connection


def test_shutdown_stops_further_calls(fake_sg_url: str) -> None:
    """Exiting the with block shuts down the pool and blocks later calls."""
    with ThreadSafeShotgun(fake_sg_url, FAKE_SG_SCRIPT_NAME, FAKE_SG_API_KEY) as sg:
        assert sg.find("Project", []) == []
    with pytest.raises(RuntimeError, match="after shutdown"):
        sg.find("Project", [])
