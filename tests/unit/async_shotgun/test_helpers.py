"""Tests for the helper modules behind ``AsyncShotgun``."""

import datetime
import socket

from shotgun_api3.shotgun import SG_TIMEZONE

from sg_tools.async_shotgun import AsyncShotgunConfig, _http
from sg_tools.async_shotgun._transform import (
    dict_to_extra_data,
    dict_to_list,
    transform_inbound,
    transform_outbound,
    visit_data,
)

# --- transforms ---------------------------------------------------------------------------------


def test_visit_data():
    """visit_data() applies a function to every value in nested data."""
    assert visit_data((1, [2, {"a": 3}]), lambda v: v + 1) == (2, [3, {"a": 4}])
    assert visit_data([], lambda v: 1 / 0) == []
    assert visit_data(0, lambda v: 1 / 0) == 0


def test_transform_outbound_converts_to_utc():
    """Outbound datetimes are converted to UTC strings."""
    aware = datetime.datetime(
        2024, 5, 1, 12, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=2))
    )
    assert transform_outbound(aware, convert_to_utc=True) == "2024-05-01T10:00:00Z"
    naive = datetime.datetime(2024, 5, 1, 12, 0)
    expected = naive.replace(tzinfo=SG_TIMEZONE.local).astimezone(SG_TIMEZONE.utc)
    assert transform_outbound(naive, convert_to_utc=True) == expected.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert transform_outbound(naive, convert_to_utc=False) == "2024-05-01T12:00:00Z"


def test_transform_outbound_times():
    """Outbound dates and times are sent as strings."""
    value = transform_outbound(datetime.time(9, 30), convert_to_utc=False)
    assert value.endswith("T09:30:00Z")
    assert value.startswith(datetime.date.today().isoformat()[:4])
    assert transform_outbound({"x": "y"}, convert_to_utc=True) == {"x": "y"}


def test_transform_inbound():
    """Inbound datetime strings are parsed into datetimes."""
    assert transform_inbound("2024-05-01T10:00:00Z", convert_to_utc=False) == datetime.datetime(
        2024, 5, 1, 10, 0
    )
    local = transform_inbound("2024-05-01T10:00:00Z", convert_to_utc=True)
    assert local.tzinfo is SG_TIMEZONE.local
    assert local.astimezone(datetime.timezone.utc).hour == 10
    # Matches the pattern but is not a real wire datetime.
    assert transform_inbound("2024-05-01 10:00:00Z", convert_to_utc=True) == "2024-05-01 10:00:00Z"
    assert transform_inbound("not a date at all!!", convert_to_utc=True) == "not a date at all!!"


def test_dict_to_list_and_extra_data():
    """dict_to_list() and dict_to_extra_data() build API field lists."""
    assert dict_to_list(None) == []
    assert dict_to_list({"a": 1}, "k", "v") == [{"k": "a", "v": 1}]
    assert dict_to_extra_data(None) == {}
    assert dict_to_extra_data({"a": 1}) == {"a": {"value": 1}}


# --- config and http helpers --------------------------------------------------------------------


def test_config_proxy_url_without_credentials():
    """proxy_url leaves out credentials when there are none."""
    config = AsyncShotgunConfig(dict)
    assert config.proxy_url is None
    config.proxy_server = "proxy"
    config.proxy_user = "only-user"
    assert config.proxy_url == "http://proxy:8080"


def test_keepalive_socket_options():
    """keepalive_socket_options() returns options the OS accepts."""
    options = _http.keepalive_socket_options()
    assert (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1) in options


def test_keepalive_skips_rejected_options(monkeypatch):
    """keepalive_socket_options() drops options the OS rejects."""

    class Probe:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def setsockopt(self, level, option, value):
            if level != socket.SOL_SOCKET:
                raise OSError("unsupported")

    _http.keepalive_socket_options.cache_clear()
    monkeypatch.setattr(_http.socket, "socket", lambda *args: Probe())
    try:
        assert _http.keepalive_socket_options() == ((socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),)
    finally:
        _http.keepalive_socket_options.cache_clear()


def test_keepalive_without_tcp_options(monkeypatch):
    """keepalive_socket_options() works when TCP keepalive tuning is missing."""
    for name in ("TCP_KEEPIDLE", "TCP_KEEPALIVE", "TCP_KEEPINTVL", "TCP_KEEPCNT"):
        monkeypatch.delattr(_http.socket, name, raising=False)
    _http.keepalive_socket_options.cache_clear()
    try:
        assert _http.keepalive_socket_options() == ((socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),)
    finally:
        _http.keepalive_socket_options.cache_clear()


def test_form_fields():
    """form_fields() turns values into strings and decodes bytes."""
    assert _http.form_fields({"a": b"bytes", "b": None, "c": 2}) == {
        "a": "bytes",
        "b": "None",
        "c": "2",
    }
