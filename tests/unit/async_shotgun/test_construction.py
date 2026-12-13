"""Tests for creating an ``AsyncShotgun`` and its local (non-network) settings methods."""

import pytest
import shotgun_api3.shotgun
from shotgun_api3.shotgun import ClientCapabilities, ShotgunError

from sg_tools import AsyncShotgun

URL = "https://example.shotgrid.autodesk.com"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"session_token": "t", "script_name": "s", "api_key": "k"}, "session_token and script"),
        ({"session_token": "t", "login": "l", "password": "p"}, "session_token and login"),
        ({"login": "l", "password": "p", "script_name": "s"}, "login/password and script"),
        ({"password": "p"}, "password provided without login"),
        ({"login": "l"}, "login provided without password"),
        ({"api_key": "k"}, "api_key provided without script_name"),
        ({"script_name": "s"}, "script_name provided without api_key"),
        ({"auth_token": "a", "script_name": "s", "api_key": "k"}, "user login and password"),
        ({}, "must provide login/password"),
        ({"script_name": "s", "api_key": "k", "max_concurrent_requests": 0}, "at least 1"),
    ],
)
def test_invalid_arguments_raise(kwargs, message):
    """Invalid or conflicting constructor arguments raise ValueError."""
    with pytest.raises(ValueError, match=message):
        AsyncShotgun(URL, **kwargs)


def test_auth_token_with_script_raises():
    # Reaching the script check needs login/password too, which clash with the script first.
    """auth_token can't be combined with script credentials."""
    with pytest.raises(ValueError, match="login/password and script_name"):
        AsyncShotgun(URL, login="l", password="p", auth_token="a", script_name="s", api_key="k")


def test_no_credentials_allowed_without_connect():
    """A client can be built without credentials when connect=False."""
    sg = AsyncShotgun(URL, connect=False)
    assert sg.config.script_name is None


def test_rejects_non_http_url():
    """A base URL that isn't http or https raises ValueError."""
    with pytest.raises(ValueError, match="must use http or https"):
        AsyncShotgun("ftp://example.com", connect=False)


def test_server_params_from_url():
    """The server, scheme and api path are taken from the base URL."""
    sg = AsyncShotgun("HTTPS://Example.com:8443/Sub", connect=False)
    assert sg.base_url == "https://example.com:8443/sub"
    assert sg.config.scheme == "https"
    assert sg.config.server == "example.com:8443"
    # Like shotgun_api3, a path without a trailing slash is replaced, not extended.
    assert sg.config.api_path == "/api3/json"
    assert AsyncShotgun("https://e.com/sub/", connect=False).config.api_path == "/sub/api3/json"
    assert sg.config.authorization is None


def test_credentials_in_url_become_basic_auth():
    """Credentials in the base URL become a basic auth header."""
    sg = AsyncShotgun("https://User:P%40ss@example.com", connect=False)
    assert sg.config.server == "example.com"
    assert sg.config.authorization == "Basic VXNlcjpQQHNz"


def test_username_only_in_url():
    """A URL with only a username gives basic auth with an empty password."""
    sg = AsyncShotgun("https://user@example.com", connect=False)
    assert sg.config.authorization == "Basic dXNlcg=="


def test_stores_credentials_in_config():
    """Constructor credentials are stored on the config."""
    sg = AsyncShotgun(
        URL,
        login="me",
        password="pw",
        auth_token="123",
        sudo_as_login="other",
        convert_datetimes_to_utc=False,
    )
    assert (sg.config.user_login, sg.config.user_password, sg.config.auth_token) == (
        "me",
        "pw",
        "123",
    )
    assert sg.config.sudo_as_login == "other"
    assert sg.config.convert_datetimes_to_utc is False


def test_proxy_with_credentials_and_port():
    """A proxy with credentials and a port is parsed into the config."""
    sg = AsyncShotgun(URL, connect=False, http_proxy="joe:p@ss@10.0.0.1:3128")
    assert sg.config.raw_http_proxy == "joe:p@ss@10.0.0.1:3128"
    assert (sg.config.proxy_user, sg.config.proxy_pass) == ("joe", "p@ss")
    assert (sg.config.proxy_server, sg.config.proxy_port) == ("10.0.0.1", 3128)
    assert sg.config.proxy_url == "http://joe:p%40ss@10.0.0.1:3128"


def test_proxy_default_port():
    """A proxy without a port defaults to port 8080."""
    sg = AsyncShotgun(URL, connect=False, http_proxy="10.0.0.1")
    assert sg.config.proxy_url == "http://10.0.0.1:8080"


def test_proxy_invalid_port():
    """A proxy with a non-numeric port raises ValueError."""
    with pytest.raises(ValueError, match="Invalid http_proxy address"):
        AsyncShotgun(URL, connect=False, http_proxy="10.0.0.1:port")


def test_proxy_credentials_without_password():
    """Proxy credentials without a password raise ValueError."""
    with pytest.raises(ValueError, match="user:password@"):
        AsyncShotgun(URL, connect=False, http_proxy="joe@10.0.0.1")


def test_environment_settings(monkeypatch):
    """SHOTGUN_API_* environment variables configure the client."""
    monkeypatch.setenv("SHOTGUN_API_RETRY_INTERVAL", "250")
    monkeypatch.setenv("SHOTGUN_API_MAX_CONNECTION_IDLE", "5")
    monkeypatch.setenv("SHOTGUN_API_DISABLE_ENTITY_OPTIMIZATION", " 1 ")
    monkeypatch.setenv("SHOTGUN_API_CACERTS", "/certs.pem")
    monkeypatch.setattr(shotgun_api3.shotgun, "SHOTGUN_API_DISABLE_ENTITY_OPTIMIZATION", False)
    sg = AsyncShotgun(URL, connect=False)
    assert sg.config.rpc_attempt_interval == 250
    assert sg.config.max_connection_idle_secs == 5
    assert shotgun_api3.shotgun.SHOTGUN_API_DISABLE_ENTITY_OPTIMIZATION is True
    assert sg.config.ca_certs == "/certs.pem"


def test_ca_certs_argument_wins_over_environment(monkeypatch):
    """The ca_certs argument takes precedence over SHOTGUN_API_CACERTS."""
    monkeypatch.setenv("SHOTGUN_API_CACERTS", "/env.pem")
    assert AsyncShotgun(URL, connect=False, ca_certs="/arg.pem").config.ca_certs == "/arg.pem"


def test_defaults_without_environment(monkeypatch):
    """Without environment variables the config uses its defaults."""
    for name in (
        "SHOTGUN_API_RETRY_INTERVAL",
        "SHOTGUN_API_MAX_CONNECTION_IDLE",
        "SHOTGUN_API_DISABLE_ENTITY_OPTIMIZATION",
        "SHOTGUN_API_CACERTS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(shotgun_api3.shotgun, "SHOTGUN_API_DISABLE_ENTITY_OPTIMIZATION", False)
    sg = AsyncShotgun(URL, connect=False)
    assert sg.config.rpc_attempt_interval == 3000
    assert sg.config.max_connection_idle_secs == 60
    assert shotgun_api3.shotgun.SHOTGUN_API_DISABLE_ENTITY_OPTIMIZATION is False
    assert sg.config.ca_certs is None


@pytest.mark.parametrize(
    ("value", "message"), [("soon", "must be int"), ("-1", "must be positive")]
)
@pytest.mark.parametrize(
    "variable", ["SHOTGUN_API_RETRY_INTERVAL", "SHOTGUN_API_MAX_CONNECTION_IDLE"]
)
def test_invalid_environment_settings(monkeypatch, variable, value, message):
    """Non-numeric environment settings raise ValueError."""
    monkeypatch.setenv(variable, value)
    with pytest.raises(ValueError, match=message):
        AsyncShotgun(URL, connect=False)


def test_user_agent_methods():
    """add_user_agent() and reset_user_agent() change the user agent sent."""
    sg = AsyncShotgun(URL, connect=False)
    default = list(sg._user_agents)
    assert default[0].startswith("shotgun-json (sg-tools ")
    assert default[1].startswith(f"Python {sg.client_caps.py_version} (")
    assert default[2].startswith("ssl ")
    sg.add_user_agent("my_tool 1.0")
    assert sg._user_agents == [*default, "my_tool 1.0"]
    sg.reset_user_agent()
    assert sg._user_agents == default


def test_user_agent_unknown_platform():
    """The user agent handles a platform that can't be identified."""
    sg = AsyncShotgun(URL, connect=False)
    sg.client_caps.platform = None
    sg.reset_user_agent()
    assert sg._user_agents[1].endswith("(Unknown)")


def test_set_session_uuid():
    """set_session_uuid() stores the uuid on the config."""
    sg = AsyncShotgun(URL, connect=False)
    sg.set_session_uuid("5a1d49b0-0c69-11e0-a24c-003048d17544")
    assert sg.config.session_uuid == "5a1d49b0-0c69-11e0-a24c-003048d17544"


def test_client_caps():
    """client_caps describes the platform and Python version."""
    sg = AsyncShotgun(URL, connect=False)
    assert isinstance(sg.client_caps, ClientCapabilities)


def test_server_caps_before_connecting_raises():
    """server_caps and server_info raise before the client connects."""
    sg = AsyncShotgun(URL, connect=False)
    with pytest.raises(ShotgunError, match="not loaded yet"):
        _ = sg.server_caps
    with pytest.raises(ShotgunError, match="not loaded yet"):
        _ = sg.server_info


def test_get_attachment_download_url():
    """get_attachment_download_url() builds URLs from ids and attachment dicts."""
    sg = AsyncShotgun(URL, connect=False)
    assert sg.get_attachment_download_url(None) is None
    assert sg.get_attachment_download_url({"url": "https://x/y"}) == "https://x/y"
    assert (
        sg.get_attachment_download_url(159)
        == "https://example.shotgrid.autodesk.com/file_serve/attachment/159"
    )
    assert (
        sg.get_attachment_download_url({"type": "Attachment", "id": 7})
        == "https://example.shotgrid.autodesk.com/file_serve/attachment/7"
    )


@pytest.mark.parametrize("attachment", [{"type": "Shot", "id": 1}, {"name": "x"}])
def test_get_attachment_download_url_bad_dict(attachment):
    """get_attachment_download_url() rejects a dict with no usable url."""
    sg = AsyncShotgun(URL, connect=False)
    with pytest.raises(ValueError, match="Missing 'url' key"):
        sg.get_attachment_download_url(attachment)


@pytest.mark.parametrize("attachment", ["159", 1.5, True])
def test_get_attachment_download_url_bad_type(attachment):
    """get_attachment_download_url() rejects unsupported types."""
    sg = AsyncShotgun(URL, connect=False)
    with pytest.raises(TypeError, match="Unable to determine download url"):
        sg.get_attachment_download_url(attachment)


async def test_deprecated_methods_raise():
    """schema() and entity_types() raise and point to their replacements."""
    sg = AsyncShotgun(URL, connect=False)
    with pytest.raises(ShotgunError, match=r"schema_field_read\('Shot'\)"):
        await sg.schema("Shot")
    with pytest.raises(ShotgunError, match=r"schema_entity_read\(\)"):
        await sg.entity_types()
