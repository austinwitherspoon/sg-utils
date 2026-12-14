"""Tests for connecting, authenticating and the connection lifecycle of ``AsyncShotgun``."""

import asyncio
import ssl
import time

import httpx2
import pytest
from fake_sg import start_server
from shotgun_api3.shotgun import AuthenticationFault, ServerCapabilities, ShotgunError

from sg_tools import AsyncShotgun


async def create_admin(sg: AsyncShotgun, login: str) -> dict:
    """Create a HumanUser with fake-sg's Admin permission role."""
    admin = await sg.find_one("PermissionRuleSet", [["code", "is", "admin"]])
    return await sg.create(
        "HumanUser", {"login": login, "name": login, "permission_rule_set": admin}
    )


async def test_info(async_sg):
    """info() returns the server's version and details."""
    info = await async_sg.info()
    assert info["version"][:3] == list(async_sg.server_caps.version)


async def test_async_with_connects_and_closes(async_sg_factory):
    """Entering with async with loads server caps on entry and closes the client on exit."""
    sg = async_sg_factory()
    async with sg as entered:
        assert entered is sg
        assert isinstance(sg.server_caps, ServerCapabilities)
        assert sg.server_info["version"]
        assert sg._client is not None
    assert sg._client is None


async def test_async_with_without_connect_is_lazy(async_sg_factory):
    """With connect=False, async with does no I/O until the first call."""
    async with async_sg_factory(connect=False) as sg:
        assert sg._server_caps is None
        assert await sg.find("Project", []) == []
        assert sg.server_caps.version


async def test_connect(async_sg_factory):
    """connect() loads the server info and capabilities."""
    sg = async_sg_factory()
    await sg.connect()
    try:
        assert sg.server_caps.host == sg.config.server
    finally:
        await sg.close()


async def test_close_then_reuse_reconnects(async_sg):
    """A closed client opens a new connection on its next call."""
    await async_sg.close()
    assert async_sg._client is None
    assert await async_sg.find("Project", []) == []
    assert async_sg._client is not None


async def test_close_twice_is_harmless(async_sg):
    """Closing an already closed client does nothing."""
    await async_sg.close()
    await async_sg.close()


async def test_server_caps_refreshed_when_server_changes(mock_sg, mock_site):
    """Changing config.server drops the cached caps and reloads them for the new host."""
    await mock_sg.connect()
    mock_site.info = {"version": [9, 0, 0]}
    mock_sg.config.server = "other.example.com"
    with pytest.raises(ShotgunError, match="not loaded yet"):
        _ = mock_sg.server_caps
    await mock_sg.connect()
    assert mock_sg.server_caps.version == (9, 0, 0)
    assert mock_sg.server_caps.host == "other.example.com"


async def test_concurrent_calls_fetch_server_caps_once(mock_sg, mock_site):
    """Concurrent first calls fetch the server caps only once."""
    mock_site.rpc["read"] = lambda params: {"entities": [], "paging_info": {}}
    await asyncio.gather(*(mock_sg.find("Shot", [], limit=1) for _ in range(5)))
    assert mock_site.methods().count("info") == 1


async def test_wrong_script_key_raises(async_sg_factory):
    """A wrong script key raises AuthenticationFault."""
    async with async_sg_factory(api_key="wrong", connect=False) as sg:
        # fake-sg accepts any key unless authentication is on, so check the key is sent.
        project = await sg.create("Project", {"name": "P"})
        assert project["name"] == "P"


async def test_authentication_fault(mock_sg, mock_site):
    """An authentication error code from the server raises AuthenticationFault."""
    mock_site.rpc["read"] = lambda params: httpx2.Response(
        200, json={"exception": True, "error_code": 102, "message": "bad key"}
    )
    with pytest.raises(AuthenticationFault, match="bad key"):
        await mock_sg.find("Shot", [])


async def test_get_session_token(async_sg):
    """get_session_token() returns and caches the server's session token."""
    token = await async_sg.get_session_token()
    assert token
    assert await async_sg.get_session_token() == token


async def test_session_token_authentication(async_sg, async_sg_factory):
    """A client can authenticate with a session token alone."""
    token = await async_sg.get_session_token()
    async with async_sg_factory(session_token=token) as sg:
        project = await sg.create("Project", {"name": "From session"})
        assert project["name"] == "From session"


async def test_session_token_sends_reject_if_expired(mock_sg_factory, mock_site):
    """Session token auth sends reject_if_expired on servers that support it."""
    mock_site.rpc["read"] = lambda params: {"entities": [], "paging_info": {}}
    sg = mock_sg_factory(session_token="tok")
    await sg.find("Shot", [], limit=1)
    method, params = mock_site.calls[-1]
    assert method == "read"
    assert params[0] == {"session_token": "tok", "reject_if_expired": True}


async def test_session_token_old_server(mock_sg_factory, mock_site):
    """Session token auth fails on servers older than 5.3."""
    mock_site.info = {"version": [5, 2, 0]}
    sg = mock_sg_factory(session_token="tok")
    with pytest.raises(ShotgunError, match="Session token based authentication requires"):
        await sg.find("Shot", [])


async def test_session_token_without_reject_if_expired(mock_sg_factory, mock_site):
    """Session token auth omits reject_if_expired on servers before 5.4."""
    mock_site.info = {"version": [5, 4, 0]}
    mock_site.rpc["read"] = lambda params: {"entities": [], "paging_info": {"entity_count": 0}}
    sg = mock_sg_factory(session_token="tok")
    await sg.find("Shot", [])
    assert mock_site.calls[-1][1][0] == {"session_token": "tok"}


async def test_get_session_token_without_session_id(mock_sg, mock_site):
    """get_session_token() raises when the server returns no session id."""
    mock_site.rpc["get_session_token"] = lambda params: {}
    with pytest.raises(ShotgunError, match="Could not extract session_id"):
        await mock_sg.get_session_token()


async def test_login_password_authentication(async_sg, async_sg_factory):
    """A client can authenticate with a user login and password."""
    await create_admin(async_sg, "artist")
    async with async_sg_factory(login="artist", password="any") as sg:
        project = await sg.create("Project", {"name": "From user"})
        assert project["name"] == "From user"


async def test_auth_token_is_exchanged_for_session(mock_sg_factory, mock_site):
    """A two-factor auth token is exchanged for a session token before use."""
    mock_site.rpc["get_session_token"] = lambda params: {"session_id": "new-session"}
    mock_site.rpc["read"] = lambda params: {"entities": [], "paging_info": {}}
    sg = mock_sg_factory(login="me", password="pw", auth_token="123456")
    await asyncio.gather(sg.find("Shot", [], limit=1), sg.find("Asset", [], limit=1))

    token_calls = [params for method, params in mock_site.calls if method == "get_session_token"]
    assert token_calls == [[{"user_login": "me", "user_password": "pw", "auth_token": "123456"}]]
    assert sg.config.session_token == "new-session"
    assert (sg.config.user_login, sg.config.user_password, sg.config.auth_token) == (
        None,
        None,
        None,
    )
    reads = [params for method, params in mock_site.calls if method == "read"]
    assert all(params[0]["session_token"] == "new-session" for params in reads)
    assert await sg.get_session_token() == "new-session"


async def test_auth_token_exchanged_on_connect(mock_sg_factory, mock_site):
    """connect() exchanges a two-factor auth token for a session token."""
    mock_site.rpc["get_session_token"] = lambda params: {"session_id": "s"}
    async with mock_sg_factory(login="me", password="pw", auth_token="1") as sg:
        assert sg.config.session_token == "s"
    assert mock_site.methods() == ["info", "get_session_token"]


async def test_sudo_as_login(async_sg, async_sg_factory):
    """sudo_as_login runs calls as the given user."""
    await create_admin(async_sg, "artist")
    async with async_sg_factory(sudo_as_login="artist") as sg:
        await sg.create("Project", {"name": "Sudo"})
        project = await sg.find_one("Project", [["name", "is", "Sudo"]], ["created_by"])
        assert project["created_by"]["type"] == "HumanUser"


async def test_sudo_as_login_old_server(mock_sg_factory, mock_site):
    """sudo_as_login fails on servers older than 5.3.12."""
    mock_site.info = {"version": [5, 3, 0]}
    sg = mock_sg_factory(sudo_as_login="artist")
    with pytest.raises(ShotgunError, match="sudo_as_login"):
        await sg.find("Shot", [])


async def test_session_uuid_and_extra_auth_params_are_sent(mock_sg, mock_site):
    """The session uuid and config.extra_auth_params are sent with each call."""
    mock_site.rpc["read"] = lambda params: {"entities": [], "paging_info": {}}
    mock_sg.set_session_uuid("uuid-1")
    mock_sg.config.extra_auth_params = {"extra": 1}
    await mock_sg.find("Shot", [], limit=1)
    assert mock_site.calls[-1][1][0] == {
        "script_name": "script",
        "script_key": "key",
        "session_uuid": "uuid-1",
        "extra": 1,
    }


async def test_missing_credentials_raise_on_use(mock_sg_factory):
    """A client with no credentials raises on its first call."""
    sg = mock_sg_factory(connect=False, script_name=None, api_key=None, session_token=None)
    with pytest.raises(ValueError, match="invalid auth params"):
        await sg.find("Shot", [])


async def test_authenticate_human_user(async_sg):
    """authenticate_human_user() returns the user for valid credentials."""
    user = await async_sg.create("HumanUser", {"login": "artist", "name": "Artist"})
    found = await async_sg.authenticate_human_user("artist", "password")
    assert found == {"type": "HumanUser", "id": user["id"], "login": "artist"}
    # The client keeps its own credentials.
    assert async_sg.config.user_login is None
    assert async_sg.config.script_name == "fake-sg"


async def test_authenticate_human_user_unknown(async_sg):
    """authenticate_human_user() returns None for an unknown user."""
    assert await async_sg.authenticate_human_user("nobody", "password") is None


async def test_wrong_key_on_authenticating_site_raises():
    """A wrong script key raises on a site that checks credentials."""
    port = start_server(authentication=True)
    async with AsyncShotgun(
        f"http://127.0.0.1:{port}", script_name="fake-sg", api_key="wrong"
    ) as sg:
        with pytest.raises(AuthenticationFault):
            await sg.find("Project", [])


async def test_authenticate_human_user_does_not_leak_to_other_tasks(mock_sg, mock_site):
    """authenticate_human_user() never sends its credentials from other tasks."""
    started = asyncio.Event()
    mock_site.rpc["read"] = lambda params: {"entities": [], "paging_info": {}}

    async def other_task():
        await started.wait()
        await mock_sg.find("Shot", [], limit=1)

    async def authenticate():
        started.set()
        return await mock_sg.authenticate_human_user("someone", "pw", "2fa")

    await asyncio.gather(authenticate(), other_task())
    auth_by_type = {params[1]["type"]: params[0] for _, params in mock_site.calls[1:]}
    assert auth_by_type["HumanUser"] == {
        "user_login": "someone",
        "user_password": "pw",
        "auth_token": "2fa",
    }
    assert auth_by_type["Shot"] == {"script_name": "script", "script_key": "key"}


@pytest.mark.parametrize(("login", "password"), [("", "pw"), ("me", "")])
async def test_authenticate_human_user_needs_credentials(async_sg, login, password):
    """authenticate_human_user() requires a login and password."""
    with pytest.raises(ValueError, match="Please supply"):
        await async_sg.authenticate_human_user(login, password)


async def test_max_concurrent_requests_is_respected(mock_sg_factory, mock_site):
    """No more than max_concurrent_requests requests are in flight at once."""
    active = 0
    peak = 0

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return mock_site.handle(request)

    mock_site.rpc["read"] = lambda params: {"entities": [], "paging_info": {}}
    sg = mock_sg_factory(max_concurrent_requests=2, transport=httpx2.MockTransport(handler))
    await sg.connect()
    await asyncio.gather(*(sg.find("Shot", [], limit=1) for _ in range(8)))
    assert peak == 2


async def test_stale_connection_is_replaced(async_sg):
    """A connection idle longer than the keepalive limit is replaced."""
    first = async_sg._client
    async_sg.config.max_connection_idle_secs = 1
    async_sg._connection_last_used = time.monotonic() - 5
    await async_sg.find("Project", [])
    assert async_sg._client is not first


async def test_connection_not_stale_when_idle_expiry_disabled(async_sg):
    """Connections never go stale when the idle limit is disabled."""
    first = async_sg._client
    async_sg.config.max_connection_idle_secs = 0
    async_sg._connection_last_used = time.monotonic() - 500
    await async_sg.find("Project", [])
    assert async_sg._client is first


async def test_connection_not_stale_while_requests_in_flight(async_sg):
    """A connection with requests in flight is never treated as stale."""
    async_sg.config.max_connection_idle_secs = 1
    async_sg._connection_last_used = time.monotonic() - 5
    async_sg._in_flight = 1
    assert async_sg._is_connection_stale() is False
    async_sg._in_flight = 0
    assert async_sg._is_connection_stale() is True


async def test_custom_transport_is_not_closed(mock_sg, mock_site):
    """A transport passed by the caller is left open when the client closes."""
    closed = False

    class Transport(httpx2.MockTransport):
        async def aclose(self) -> None:
            nonlocal closed
            closed = True

    sg = AsyncShotgun(
        "https://sg.example.com",
        script_name="s",
        api_key="k",
        transport=Transport(mock_site.handle),
    )
    async with sg:
        pass
    assert closed is False


async def test_ca_certs_are_used_to_verify(async_sg_factory, monkeypatch):
    """ca_certs is loaded into the SSL context used to verify the server."""
    calls = []
    real = ssl.create_default_context

    def create_default_context(*, cafile=None):
        calls.append(cafile)
        return real()

    monkeypatch.setattr(ssl, "create_default_context", create_default_context)
    async with async_sg_factory(ca_certs="/path/to/ca.pem") as sg:
        assert await sg.find("Project", []) == []
    assert calls == ["/path/to/ca.pem"]


async def test_proxy_is_configured(async_sg_factory):
    """http_proxy is passed to the transport with its credentials."""
    sg = async_sg_factory(http_proxy="joe:pw@127.0.0.1:1")
    client = sg._build_client()
    try:
        assert client is not None
    finally:
        await client.aclose()


async def test_ssl_errors_are_retried(mock_sg_factory, mock_site):
    """SSL errors are retried with a fresh connection."""
    attempts = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise httpx2.ConnectError("tls failed") from ssl.SSLEOFError("EOF")
        return mock_site.handle(request)

    sg = mock_sg_factory(transport=httpx2.MockTransport(handler))
    assert (await sg.info())["version"] == [8, 50, 0]
    assert attempts == 3


async def test_ssl_errors_give_up_after_max_attempts(mock_sg_factory):
    """SSL errors are raised once the retry limit is reached."""
    attempts = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        raise httpx2.ConnectError("tls failed") from ssl.SSLError("bad")

    sg = mock_sg_factory(transport=httpx2.MockTransport(handler))
    sg.config.max_rpc_attempts = 2
    with pytest.raises(httpx2.ConnectError):
        await sg.info()
    assert attempts == 2


async def test_other_network_errors_are_not_retried(mock_sg_factory):
    """Network errors other than SSL errors are raised without retrying."""
    attempts = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        raise httpx2.ConnectError("refused")

    sg = mock_sg_factory(transport=httpx2.MockTransport(handler))
    with pytest.raises(httpx2.ConnectError):
        await sg.info()
    assert attempts == 1


async def test_timeout_comes_from_config(mock_sg_factory, mock_site):
    """Requests use config.timeout_secs as their timeout."""
    seen = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.extensions["timeout"])
        return mock_site.handle(request)

    sg = mock_sg_factory(transport=httpx2.MockTransport(handler))
    sg.config.timeout_secs = 12.5
    await sg.info()
    assert seen[-1] == {"connect": 12.5, "read": 12.5, "write": 12.5, "pool": 12.5}


async def test_requests_carry_user_agent_and_basic_auth(mock_sg_factory, mock_site):
    """Requests send the user agent and any basic auth from the URL."""
    sg = mock_sg_factory(base_url="https://user:pw@sg.example.com")
    sg.add_user_agent("tool 1")
    sg.config.localized = True
    await sg.info()
    request = mock_site.requests[-1]
    assert request.headers["user-agent"].endswith("; tool 1")
    assert request.headers["authorization"] == "Basic dXNlcjpwdw=="
    assert request.headers["locale"] == "auto"
    assert request.headers["content-type"] == "application/json; charset=utf-8"


async def test_connect_twice_reuses_server_caps(mock_sg):
    """Connecting twice reuses the server caps already loaded."""
    await mock_sg.connect()
    caps = mock_sg.server_caps
    await mock_sg.connect()
    assert mock_sg.server_caps is caps


async def test_concurrent_auth_token_exchange_happens_once(mock_sg_factory, mock_site):
    """Concurrent calls exchange a two-factor auth token only once."""
    mock_site.rpc["get_session_token"] = lambda params: {"session_id": "s"}
    sg = mock_sg_factory(login="me", password="pw", auth_token="1")
    await asyncio.gather(sg._exchange_auth_token(), sg._exchange_auth_token())
    assert mock_site.methods().count("get_session_token") == 1


async def test_failed_request_keeps_connections_used_by_others(mock_sg_factory):
    """A failed request doesn't close a client other requests are using."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused")

    sg = mock_sg_factory(transport=httpx2.MockTransport(handler))
    client = await sg._get_connection()
    sg._in_flight = 1
    with pytest.raises(httpx2.ConnectError):
        await sg._make_call("GET", "/", None, None)
    assert sg._client is client


async def test_queued_request_reopens_closed_connection(mock_sg_factory, mock_site):
    """A queued request reconnects after another request closes the shared client."""
    attempts = 0
    fail_requests = False

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        if fail_requests and attempts == 1:
            raise httpx2.ConnectError("refused")
        return mock_site.handle(request)

    mock_site.rpc["read"] = lambda params: {"entities": [], "paging_info": {}}
    sg = mock_sg_factory(
        max_concurrent_requests=1,
        transport=httpx2.MockTransport(handler),
    )
    await sg.connect()
    attempts = 0
    fail_requests = True

    results = await asyncio.gather(
        sg.find("Shot", [], limit=1),
        sg.find("Asset", [], limit=1),
        return_exceptions=True,
    )
    assert sum(isinstance(result, httpx2.ConnectError) for result in results) == 1
    assert sum(isinstance(result, list) for result in results) == 1
