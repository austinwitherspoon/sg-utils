"""Tests for how ``AsyncShotgun`` handles server responses: HTTP errors, faults and records."""

import httpx2
import pytest
from shotgun_api3.shotgun import (
    AuthenticationFault,
    Fault,
    MissingTwoFactorAuthenticationFault,
    ProtocolError,
    ShotgunError,
    UserCredentialsNotAllowedForOxygenAuthenticationFault,
    UserCredentialsNotAllowedForSSOAuthenticationFault,
)

EMPTY_READ = {"entities": [], "paging_info": {"has_next_page": False}}


async def test_retries_502_and_504(mock_sg, mock_site):
    """502 and 504 responses are retried."""
    responses = [httpx2.Response(502), httpx2.Response(504)]

    def read(params):
        return responses.pop(0) if responses else EMPTY_READ

    mock_site.rpc["read"] = read
    assert await mock_sg.find("Shot", []) == []
    assert mock_site.methods().count("read") == 3


async def test_gives_up_after_repeated_502(mock_sg, mock_site):
    """Repeated 502 responses raise ProtocolError."""
    mock_site.rpc["read"] = lambda params: httpx2.Response(502, headers={"x-test": "1"})
    with pytest.raises(ProtocolError) as raised:
        await mock_sg.find("Shot", [])
    assert raised.value.errcode == 502
    assert raised.value.headers["x-test"] == "1"
    assert mock_site.methods().count("read") == 3


async def test_503_message(mock_sg, mock_site):
    """A 503 response raises with a maintenance message."""
    mock_site.rpc["read"] = lambda params: httpx2.Response(503)
    with pytest.raises(ProtocolError, match="down for maintenance"):
        await mock_sg.find("Shot", [])


async def test_403_includes_body(mock_sg, mock_site):
    """A 403 error includes the response body."""
    mock_site.rpc["read"] = lambda params: httpx2.Response(403, text="API access blocked")
    with pytest.raises(ProtocolError) as raised:
        await mock_sg.find("Shot", [])
    assert raised.value.errmsg == "Forbidden: API access blocked"
    assert raised.value.url == "sg.example.com"


async def test_redirect_is_an_error(mock_sg, mock_site):
    """Redirects aren't followed and raise ProtocolError."""
    mock_site.rpc["read"] = lambda params: httpx2.Response(301, headers={"location": "/x"})
    with pytest.raises(ProtocolError) as raised:
        await mock_sg.find("Shot", [])
    assert raised.value.errcode == 301


@pytest.mark.parametrize(
    ("code", "message", "error", "expected"),
    [
        (102, "bad key", AuthenticationFault, "bad key"),
        (102, None, AuthenticationFault, "Unknown Authentication Error"),
        (106, None, MissingTwoFactorAuthenticationFault, "Unknown 2FA Authentication Error"),
        (108, None, UserCredentialsNotAllowedForSSOAuthenticationFault, "SSO-enabled"),
        (110, None, UserCredentialsNotAllowedForOxygenAuthenticationFault, "Autodesk Identity"),
        (1, "boom", Fault, "boom"),
        (None, None, Fault, "Unknown Error"),
    ],
)
async def test_faults(mock_sg, mock_site, code, message, error, expected):
    """Server error responses raise the matching exception."""
    body = {"exception": True}
    if code is not None:
        body["error_code"] = code
    if message is not None:
        body["message"] = message
    mock_site.rpc["read"] = lambda params: httpx2.Response(200, json=body)
    with pytest.raises(error, match=expected):
        await mock_sg.find("Shot", [])


async def test_non_json_response_is_returned_raw(mock_sg, mock_site):
    """A response that isn't JSON is returned as text."""
    mock_site.rpc["export_page"] = lambda params: httpx2.Response(
        200, text="a,b", headers={"content-type": "text/csv"}
    )
    assert await mock_sg.export_page(1, "csv") == b"a,b"


async def test_empty_response_body(mock_sg, mock_site):
    """An empty response body gives None."""
    mock_site.rpc["delete"] = lambda params: httpx2.Response(200, content=b"")
    assert await mock_sg.delete("Shot", 1) == b""


async def test_response_without_results_is_returned_whole(mock_sg, mock_site):
    """A response without results is returned whole."""
    mock_site.rpc["nav_expand"] = lambda params: httpx2.Response(200, json={"path": "/"})
    assert await mock_sg.nav_expand("/") == {"path": "/"}


async def test_server_without_version(mock_sg, mock_site):
    """A server that reports no version raises ShotgunError."""
    mock_site.info = {"no": "version"}
    with pytest.raises(ShotgunError, match="didn't respond with a version number"):
        await mock_sg.connect()


async def test_server_too_old_for_json(mock_sg, mock_site):
    """A server older than 2.4 raises ShotgunError."""
    mock_site.info = {"version": [2, 3, 0]}
    with pytest.raises(ShotgunError, match=r"JSON API requires server version 2\.4\.0"):
        await mock_sg.connect()


async def test_local_file_links_get_local_path(mock_sg, mock_site):
    """Local file links get the local path for this platform."""
    field = mock_sg.client_caps.local_path_field
    record = {
        "type": "Version",
        "id": 1,
        "sg_path": {"link_type": "local", field: "/mnt/f.mov", "name": "f.mov"},
        "sg_other": {"link_type": "local", field: None},
        "code": "a &lt; b",
        "empty": "",
    }
    mock_site.rpc["read"] = lambda params: {"entities": [record], "paging_info": {}}
    found = await mock_sg.find_one("Version", [])
    assert found["sg_path"]["local_path"] == "/mnt/f.mov"
    assert found["sg_path"]["url"] == "file:///mnt/f.mov"
    assert found["sg_other"]["url"] == "file://"
    assert found["code"] == "a < b"


async def test_non_dict_records_are_left_alone(mock_sg, mock_site):
    """Records that aren't dicts are returned unchanged."""
    mock_site.rpc["batch"] = lambda params: [True, {"type": "Shot", "id": 1}]
    assert await mock_sg.batch(
        [
            {"request_type": "delete", "entity_type": "Shot", "entity_id": 1},
            {"request_type": "update", "entity_type": "Shot", "entity_id": 1, "data": {}},
        ]
    ) == [True, {"type": "Shot", "id": 1}]


async def test_old_server_builds_thumbnail_urls(mock_sg, mock_site):
    """On old servers, thumbnail URLs are fetched separately."""
    mock_site.info = {"version": [3, 2, 0]}
    mock_site.rpc["read"] = lambda params: {
        "entities": [{"type": "Shot", "id": 5, "image": "pending"}],
        "paging_info": {"entity_count": 1},
    }
    mock_site.routes["/upload/get_thumbnail_url"] = lambda request: httpx2.Response(
        200, text="1\n/files/thumb.jpg\n"
    )
    found = await mock_sg.find_one("Shot", [], ["image"])
    assert found["image"] == "https://sg.example.com/files/thumb.jpg"
    assert mock_site.requests[-1].url.params["entity_type"] == "Shot"
    assert "api_return_image_urls" not in mock_site.calls[1][1][1]


@pytest.mark.parametrize(
    ("body", "error", "message"),
    [("0\nNo thumbnail\n", ShotgunError, "No thumbnail"), ("7\nodd\n", RuntimeError, "Unknown")],
)
async def test_old_server_thumbnail_url_errors(mock_sg, mock_site, body, error, message):
    """Thumbnail URL errors on old servers raise."""
    mock_site.info = {"version": [3, 2, 0]}
    mock_site.routes["/upload/get_thumbnail_url"] = lambda request: httpx2.Response(200, text=body)
    with pytest.raises(error, match=message):
        await mock_sg._build_thumb_url("Shot", 5)


async def test_create_returns_first_result(mock_sg, mock_site):
    """create() returns the first record the server returns."""
    mock_site.rpc["create"] = lambda params: [{"type": "Shot", "id": 9}, {"ignored": True}]
    assert await mock_sg.create("Shot", {}) == {"type": "Shot", "id": 9}


async def test_empty_method_name_is_rejected(mock_sg):
    """An RPC call needs a method name."""
    with pytest.raises(ValueError, match="method is empty"):
        await mock_sg._build_payload("", None)


async def test_info_sends_no_credentials(mock_sg, mock_site):
    """info() is called without credentials."""
    await mock_sg.info()
    assert mock_site.calls[-1] == ("info", [])
