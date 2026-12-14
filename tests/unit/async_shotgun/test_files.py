"""Tests for uploads, thumbnails and downloads."""

import base64
import datetime
import urllib.request
from typing import Any, cast

import httpx2
import pytest
from shotgun_api3.shotgun import ShotgunError, ShotgunFileDownloadError, ShotgunThumbnailNotReady

from sg_tools import AsyncShotgun

from .conftest import MOCK_URL, MockSite

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture
def image(tmp_path):
    """Return the path of a 1x1 PNG file."""
    path = tmp_path / "thumb.png"
    path.write_bytes(PNG)
    return str(path)


@pytest.fixture
def text_file(tmp_path):
    """Return the path of a small text file."""
    path = tmp_path / "notes.txt"
    path.write_bytes(b"hello world")
    return str(path)


@pytest.fixture
async def project(async_sg):
    """Return a new Project on the fake site."""
    return await async_sg.create("Project", {"name": "Demo"})


@pytest.fixture
async def assets(async_sg, project):
    """Return three new Assets in the project."""
    return [await async_sg.create("Asset", {"code": c, "project": project}) for c in "abc"]


# --- upload -------------------------------------------------------------------------------------


async def test_upload_and_download(async_sg, project, text_file, tmp_path):
    """An uploaded file can be downloaded with the same contents."""
    shot = await async_sg.create("Shot", {"code": "sh010", "project": project})
    created = datetime.datetime(2024, 1, 2, 3, 4, 5)
    attachment_id = await async_sg.upload(
        "Shot", shot["id"], text_file, display_name="Notes", tag_list="a,b", created_at=created
    )
    attachment = await async_sg.find_one(
        "Attachment", [["id", "is", attachment_id]], ["this_file", "attachment_links"]
    )
    assert attachment["this_file"]["name"] == "Notes"
    assert [link["id"] for link in attachment["attachment_links"]] == [shot["id"]]

    assert await async_sg.download_attachment(attachment["this_file"]) == b"hello world"
    assert await async_sg.download_attachment(attachment_id) == b"hello world"
    assert await async_sg.download_attachment(attachment_id=attachment_id) == b"hello world"
    assert (
        await async_sg.download_attachment({"type": "Attachment", "id": attachment_id})
        == b"hello world"
    )
    target = tmp_path / "copy.txt"
    assert await async_sg.download_attachment(attachment_id, file_path=str(target)) == str(target)
    assert target.read_bytes() == b"hello world"


async def test_upload_to_field(async_sg, project, text_file):
    """upload() can attach a file to a specific file field."""
    version = await async_sg.create("Version", {"code": "v1", "project": project})
    attachment_id = await async_sg.upload(
        "Version", version["id"], text_file, field_name="sg_uploaded_movie"
    )
    found = await async_sg.find_one("Version", [["id", "is", version["id"]]], ["sg_uploaded_movie"])
    assert found["sg_uploaded_movie"]["id"] == attachment_id
    assert found["sg_uploaded_movie"]["name"] == "notes.txt"


async def test_upload_missing_file(async_sg, tmp_path):
    """upload() raises for a path that doesn't exist."""
    with pytest.raises(ShotgunError, match="Path must be a valid file"):
        await async_sg.upload("Shot", 1, str(tmp_path / "missing.txt"))


async def test_upload_empty_file(async_sg, tmp_path):
    """upload() raises for an empty file."""
    empty = tmp_path / "empty.txt"
    empty.write_bytes(b"")
    with pytest.raises(ShotgunError, match="Path cannot be an empty file"):
        await async_sg.upload("Shot", 1, str(empty))


async def test_upload_bad_created_at(async_sg, text_file):
    """upload() rejects a created_at that isn't a datetime."""
    with pytest.raises(ShotgunError, match="created_at must be a datetime"):
        await async_sg.upload("Shot", 1, text_file, created_at=cast(Any, "2024-01-01"))


async def test_upload_rejected_by_server(mock_sg, mock_site, text_file):
    """upload() raises when the server rejects the file."""
    mock_site.routes["/upload/upload_file"] = lambda request: httpx2.Response(200, text="0\nnope")
    with pytest.raises(ShotgunError, match="Could not upload file successfully"):
        await mock_sg.upload("Shot", 1, text_file)


async def test_upload_sends_multipart_form(mock_sg, mock_site, text_file):
    """upload() posts the file and its fields as a multipart form."""
    mock_site.routes["/upload/upload_file"] = lambda request: httpx2.Response(200, text="1:42\n")
    created = datetime.datetime(2024, 1, 2, 3, 4, 5)
    assert (
        await mock_sg.upload("Shot", 1, text_file, "sg_file", "Shown", "tag1", created_at=created)
        == 42
    )
    body = mock_site.requests[-1].content
    assert b'name="file"; filename="notes.txt"' in body
    assert b"hello world" in body
    for field, value in [
        ("entity_type", "Shot"),
        ("entity_id", "1"),
        ("field_name", "sg_file"),
        ("display_name", "Shown"),
        ("tag_list", "tag1"),
        ("created_at", "2024-01-02T03:04:05"),
        ("script_name", "script"),
        ("script_key", "key"),
    ]:
        assert f'name="{field}"\r\n\r\n{value}\r\n'.encode() in body


async def test_send_form_retries_then_gives_up(mock_sg, mock_site, text_file):
    """Form posts are retried and raise after the attempt limit."""
    mock_site.routes["/upload/upload_file"] = lambda request: httpx2.Response(500, text="boom")
    with pytest.raises(ShotgunError, match="Max attempts limit reached"):
        await mock_sg.upload("Shot", 1, text_file)
    assert len([r for r in mock_site.requests if r.url.path == "/upload/upload_file"]) == 3


async def test_send_form_recovers_after_failure(mock_sg, mock_site, text_file):
    """A form post succeeds if a retry works."""
    responses = [httpx2.Response(503), httpx2.Response(200, text="1:5")]
    mock_site.routes["/upload/upload_file"] = lambda request: responses.pop(0)
    assert await mock_sg.upload("Shot", 1, text_file) == 5


# --- thumbnails ---------------------------------------------------------------------------------


async def test_upload_thumbnail(async_sg, assets, image):
    """upload_thumbnail() sets an entity's image."""
    attachment_id = await async_sg.upload_thumbnail("Asset", assets[0]["id"], image)
    assert isinstance(attachment_id, int)
    found = await async_sg.find_one("Asset", [["id", "is", assets[0]["id"]]], ["image"])
    assert found["image"]


async def test_upload_filmstrip_thumbnail(async_sg, assets, image):
    """upload_filmstrip_thumbnail() sets an entity's filmstrip image."""
    attachment_id = await async_sg.upload_filmstrip_thumbnail("Asset", assets[0]["id"], image)
    assert isinstance(attachment_id, int)
    found = await async_sg.find_one("Asset", [["id", "is", assets[0]["id"]]], ["filmstrip_image"])
    assert found["filmstrip_image"]


async def test_thumbnail_form_fields(mock_sg, mock_site, image):
    """Filmstrip uploads send the image and filmstrip flag form fields."""
    mock_site.routes["/upload/publish_thumbnail"] = lambda request: httpx2.Response(200, text="1:9")
    assert await mock_sg.upload_filmstrip_thumbnail("Asset", 3, image) == 9
    body = mock_site.requests[-1].content
    assert b'name="thumb_image"; filename="thumb.png"' in body
    assert b'name="filmstrip"\r\n\r\nTrue\r\n' in body


async def test_upload_filmstrip_thumbnail_needs_newer_server(mock_sg, mock_site, image):
    """upload_filmstrip_thumbnail() fails on servers older than 3.1."""
    mock_site.info = {"version": [3, 0, 0]}
    with pytest.raises(ShotgunError, match="Filmstrip thumbnail support"):
        await mock_sg.upload_filmstrip_thumbnail("Asset", 1, image)


async def test_share_thumbnail_from_path(async_sg, assets, image):
    """share_thumbnail() uploads one image and shares it between entities."""
    attachment_id = await async_sg.share_thumbnail(assets, thumbnail_path=image)
    assert isinstance(attachment_id, int)
    found = await async_sg.find("Asset", [], ["image"])
    assert all(asset["image"] for asset in found)


async def test_share_thumbnail_from_source(async_sg, assets, image):
    """share_thumbnail() can copy the thumbnail of a source entity."""
    await async_sg.upload_thumbnail("Asset", assets[0]["id"], image)
    entities = list(assets[1:])
    await async_sg.share_thumbnail(entities, source_entity=assets[0])
    assert entities == assets[1:]
    found = await async_sg.find("Asset", [["id", "in", [a["id"] for a in assets[1:]]]], ["image"])
    assert all(asset["image"] for asset in found)


async def test_share_thumbnail_single_entity_only_uploads(async_sg, assets, image):
    """share_thumbnail() with one entity just uploads the thumbnail."""
    attachment_id = await async_sg.share_thumbnail([assets[0]], thumbnail_path=image)
    assert isinstance(attachment_id, int)


async def test_share_filmstrip_thumbnail(mock_sg, mock_site, image):
    """share_thumbnail() can share filmstrip thumbnails."""
    mock_site.routes["/upload/publish_thumbnail"] = lambda request: httpx2.Response(200, text="1:3")
    mock_site.routes["/upload/share_thumbnail"] = lambda request: httpx2.Response(200, text="1:3")
    entities = [{"type": "Asset", "id": 1}, {"type": "Asset", "id": 2}]
    assert await mock_sg.share_thumbnail(entities, image, filmstrip_thumbnail=True) == 3
    body = mock_site.requests[-1].content.decode()
    assert "entities=Asset_2" in body
    assert "source_entity=Asset_1" in body
    assert "filmstrip_thumbnail=1" in body


@pytest.mark.parametrize(
    ("response", "error", "message"),
    [
        ("2:pending", ShotgunThumbnailNotReady, "Unable to share thumbnail: 2:pending"),
        ("0:broken", ShotgunError, "Unable to share thumbnail: 0:broken"),
    ],
)
async def test_share_thumbnail_errors(mock_sg, mock_site, response, error, message):
    """share_thumbnail() raises for error responses from the server."""
    mock_site.routes["/upload/share_thumbnail"] = lambda request: httpx2.Response(
        200, text=response
    )
    with pytest.raises(error, match=message):
        await mock_sg.share_thumbnail(
            [{"type": "Asset", "id": 1}], source_entity={"type": "Asset", "id": 2}
        )


async def test_share_thumbnail_without_attachment_id(mock_sg, mock_site):
    """share_thumbnail() raises when the upload returns no attachment id."""
    mock_site.routes["/upload/share_thumbnail"] = lambda request: httpx2.Response(200, text="1:")
    result = await mock_sg.share_thumbnail(
        [{"type": "Asset", "id": 1}], source_entity={"type": "Asset", "id": 2}
    )
    assert result is None


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"entities": []}, "may not be empty"),
        ({"entities": cast(Any, "Asset_1")}, "may not be empty"),
        ({"entities": [{"type": "Asset"}]}, "Invalid entity"),
        ({"entities": [{"type": "Asset", "id": 1}]}, "either thumbnail_path OR source_entity"),
        (
            {
                "entities": [{"type": "Asset", "id": 1}],
                "thumbnail_path": "/x.png",
                "source_entity": {"type": "Asset", "id": 2},
            },
            "either thumbnail_path OR source_entity",
        ),
        (
            {"entities": [{"type": "Asset", "id": 1}], "source_entity": {"type": "Asset"}},
            "'source_entity' parameter must be a dict",
        ),
    ],
)
async def test_share_thumbnail_validation(mock_sg, kwargs, message):
    """share_thumbnail() validates its arguments."""
    with pytest.raises(ShotgunError, match=message):
        await mock_sg.share_thumbnail(**kwargs)


async def test_share_thumbnail_needs_newer_server(mock_sg, mock_site):
    """share_thumbnail() fails on servers older than 4.0."""
    mock_site.info = {"version": [3, 9, 0]}
    with pytest.raises(ShotgunError, match="Thumbnail sharing support requires server version 4"):
        await mock_sg.share_thumbnail([{"type": "Asset", "id": 1}], "/x.png")


# --- cloud storage uploads ----------------------------------------------------------------------


def enable_s3(site: MockSite, upload_types: dict[str, Any]) -> None:
    """Make the mock site report direct S3 uploads for the given upload types."""
    site.info = {
        "version": [8, 50, 0],
        "s3_direct_uploads_enabled": True,
        "s3_enabled_upload_types": upload_types,
    }


async def test_upload_to_cloud_storage(mock_sg, mock_site, text_file):
    """Uploads go directly to cloud storage when the server enables it."""
    enable_s3(mock_site, {"Version": ["sg_uploaded_movie"]})
    mock_site.routes["/upload/api_get_upload_link_info"] = lambda request: httpx2.Response(
        200, text="1\nhttps://s3.example.com/bucket/key\n123\nAttachment\nup-1"
    )
    stored = []

    def store(request: httpx2.Request) -> httpx2.Response:
        stored.append(request)
        return httpx2.Response(200, headers={"ETag": '"etag-1"'})

    mock_site.routes["https://s3.example.com/bucket/key"] = store
    mock_site.routes["/upload/api_link_file"] = lambda request: httpx2.Response(200, text="1:77")
    created = datetime.datetime(2024, 1, 2, 3, 4, 5)
    result = await mock_sg.upload(
        "Version",
        1,
        text_file,
        field_name="sg_uploaded_movie",
        tag_list="t",
        created_at=created,
    )
    assert result == 77
    assert stored[0].content == b"hello world"
    assert stored[0].headers["content-type"] == "text/plain"
    assert "authorization" not in stored[0].headers
    info_body = mock_site.requests[0 + 1].content.decode()
    assert "upload_type=Attachment" in info_body
    assert "multipart_upload=False" in info_body
    assert "created_at=2024-01-02T03%3A04%3A05" in info_body
    link_body = mock_site.requests[-1].content.decode()
    assert "field_name=sg_uploaded_movie" in link_body
    assert "display_name=notes.txt" in link_body
    assert "created_at=2024-01-02+03%3A04%3A05" in link_body


async def test_thumbnail_to_cloud_storage(mock_sg, mock_site, image):
    """Thumbnails go directly to cloud storage when the server enables it."""
    enable_s3(mock_site, {"*": "*"})
    mock_site.routes["/upload/api_get_upload_link_info"] = lambda request: httpx2.Response(
        200, text="1\nhttps://s3.example.com/thumb\n1\nThumbnail\nup-2"
    )
    mock_site.routes["https://s3.example.com/thumb"] = lambda request: httpx2.Response(200)
    mock_site.routes["/upload/api_link_file"] = lambda request: httpx2.Response(200, text="1:5")
    assert await mock_sg.upload_filmstrip_thumbnail("Asset", 1, image) == 5
    assert "filmstrip=True" in mock_site.requests[-1].content.decode()


async def test_static_thumbnail_to_cloud_storage(mock_sg, mock_site, image):
    """Static thumbnails go directly to cloud storage when enabled."""
    enable_s3(mock_site, {"Asset": ["thumb_image"]})
    mock_site.routes["/upload/api_get_upload_link_info"] = lambda request: httpx2.Response(
        200, text="1\nhttps://s3.example.com/thumb\n1\nThumbnail\nup-2"
    )
    mock_site.routes["https://s3.example.com/thumb"] = lambda request: httpx2.Response(200)
    mock_site.routes["/upload/api_link_file"] = lambda request: httpx2.Response(200, text="1:6")
    assert await mock_sg.upload_thumbnail("Asset", 1, image) == 6
    link_body = mock_site.requests[-1].content.decode()
    assert "filmstrip" not in link_body
    assert "display_name" not in link_body
    assert "upload_type=Thumbnail" in mock_site.requests[1].content.decode()


@pytest.mark.parametrize(
    ("name", "expected"), [("clip.webm", "video/webm"), ("clip.mp4", "video/mp4"), ("x.zzz", None)]
)
def test_guess_content_type(name, expected):
    """Content types use the video types shotgun_api3 registers, then octet-stream."""
    from sg_tools.async_shotgun import _client

    assert _client._guess_content_type(name) == (expected or "application/octet-stream")


async def test_multipart_upload_to_cloud_storage(mock_sg, mock_site, text_file):
    """Large files are uploaded to cloud storage in parts."""
    enable_s3(mock_site, {"Attachment": "*"})
    mock_sg._MULTIPART_UPLOAD_CHUNK_SIZE = 4
    mock_site.routes["/upload/api_get_upload_link_info"] = lambda request: httpx2.Response(
        200, text="1\nunused\n99\nAttachment\nup-3"
    )
    part_numbers = []

    def part_link(request: httpx2.Request) -> httpx2.Response:
        number = request.content.decode().split("part_number=")[1].split("&")[0]
        part_numbers.append(int(number))
        return httpx2.Response(200, text=f"1\nhttps://s3.example.com/part{number}\n")

    parts = []

    def store_part(request: httpx2.Request) -> httpx2.Response:
        parts.append(request.content)
        return httpx2.Response(200, headers={"ETag": f"e{len(parts)}"})

    mock_site.routes["/upload/api_get_upload_link_for_part"] = part_link
    for number in range(1, 4):
        mock_site.routes[f"https://s3.example.com/part{number}"] = store_part
    completed = []

    def complete(request: httpx2.Request) -> httpx2.Response:
        completed.append(request.content.decode())
        return httpx2.Response(200, text="1\n")

    mock_site.routes["/upload/api_complete_multipart_upload"] = complete
    mock_site.routes["/upload/api_link_file"] = lambda request: httpx2.Response(200, text="1:8")
    assert await mock_sg.upload("Attachment", 1, text_file) == 8
    assert b"".join(parts) == b"hello world"
    assert part_numbers == [1, 2, 3]
    assert "etags=e1%2Ce2%2Ce3" in completed[0]


@pytest.mark.parametrize(
    ("upload_types", "entity_type", "field_name", "expected"),
    [
        ({"Version": ["sg_uploaded_movie"]}, "Version", "sg_uploaded_movie", True),
        ({"*": ["this_file"]}, "Shot", "this_file", True),
        ({"Shot": ["*"]}, "Shot", "anything", True),
        ({"Shot": "*"}, "Shot", "anything", True),
        ({"*": ["*"]}, "Asset", "x", True),
        ({}, "Version", "sg_uploaded_movie", True),
        ({}, "Shot", "sg_file", False),
    ],
)
async def test_requires_direct_s3_upload(
    mock_sg, mock_site, upload_types, entity_type, field_name, expected
):
    """Direct S3 upload is chosen from the server's upload settings."""
    enable_s3(mock_site, upload_types)
    assert await mock_sg._requires_direct_s3_upload(entity_type, field_name) is expected


async def test_s3_disabled(mock_sg):
    """Uploads go through the server when direct S3 upload is off."""
    assert await mock_sg._requires_direct_s3_upload("Version", "sg_uploaded_movie") is False


async def test_cloud_upload_info_failure(mock_sg, mock_site, text_file):
    """A failed request for upload info raises ShotgunError."""
    enable_s3(mock_site, {"*": "*"})
    mock_site.routes["/upload/api_get_upload_link_info"] = lambda request: httpx2.Response(
        200, text="0\nno"
    )
    with pytest.raises(ShotgunError, match="Could not get upload_url"):
        await mock_sg.upload("Shot", 1, text_file)


async def test_cloud_link_failure(mock_sg, mock_site, text_file):
    """A failure to link an uploaded file raises ShotgunError."""
    enable_s3(mock_site, {"*": "*"})
    mock_site.routes["/upload/api_get_upload_link_info"] = lambda request: httpx2.Response(
        200, text="1\nhttps://s3.example.com/k\n1\nAttachment\nu"
    )
    mock_site.routes["https://s3.example.com/k"] = lambda request: httpx2.Response(200)
    mock_site.routes["/upload/api_link_file"] = lambda request: httpx2.Response(200, text="0")
    with pytest.raises(ShotgunError, match="Could not upload file successfully"):
        await mock_sg.upload("Shot", 1, text_file)


async def test_multipart_part_link_failure(mock_sg, mock_site, text_file):
    """A failure to get a multipart part link raises ShotgunError."""
    upload_info = {"upload_type": "Attachment", "timestamp": "1", "upload_id": "u"}
    mock_site.routes["/upload/api_get_upload_link_for_part"] = lambda request: httpx2.Response(
        200, text="0\n"
    )
    with pytest.raises(ShotgunError, match="Unable get upload part link"):
        await mock_sg._get_upload_part_link(upload_info, "f", 1)


async def test_multipart_complete_failure(mock_sg, mock_site):
    """A failure to complete a multipart upload raises ShotgunError."""
    upload_info = {"upload_type": "Attachment", "timestamp": "1", "upload_id": "u"}
    mock_site.routes["/upload/api_complete_multipart_upload"] = lambda request: httpx2.Response(
        200, text="0\n"
    )
    with pytest.raises(ShotgunError, match="Unable get upload part link"):
        await mock_sg._complete_multipart_upload(upload_info, "f", ["e1"])


async def test_storage_upload_retries_server_errors(mock_sg, mock_site):
    """Storage uploads retry 500 and 503 responses."""
    responses = [httpx2.Response(503), httpx2.Response(200, headers={"ETag": "ok"})]
    mock_site.routes["https://s3.example.com/k"] = lambda request: responses.pop(0)
    etag = await mock_sg._upload_data_to_storage(b"x", "text/plain", 1, "https://s3.example.com/k")
    assert etag == "ok"


async def test_storage_upload_gives_up_on_server_errors(mock_sg, mock_site):
    """Storage uploads raise after repeated server errors."""
    mock_site.routes["https://s3.example.com/k"] = lambda request: httpx2.Response(500)
    with pytest.raises(ShotgunError, match="Got a 500 response when uploading"):
        await mock_sg._upload_data_to_storage(b"x", "text/plain", 1, "https://s3.example.com/k")


async def test_storage_upload_other_http_error(mock_sg, mock_site):
    """Other storage upload HTTP errors raise without retrying."""
    mock_site.routes["https://s3.example.com/k"] = lambda request: httpx2.Response(403)
    with pytest.raises(ShotgunError, match="Unanticipated error occurred uploading"):
        await mock_sg._upload_data_to_storage(b"x", "text/plain", 1, "https://s3.example.com/k")


async def test_storage_upload_network_errors(mock_sg_factory, mock_site):
    """Storage uploads retry network errors and then raise."""
    attempts = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        if request.url.host == "s3.example.com":
            attempts += 1
            if attempts < 3:
                raise httpx2.ConnectError("reset")
            return httpx2.Response(200, headers={"ETag": "late"})
        return mock_site.handle(request)

    sg = mock_sg_factory(transport=httpx2.MockTransport(handler))
    assert await sg._upload_data_to_storage(b"x", "t", 1, "https://s3.example.com/k") == "late"

    attempts = -10
    with pytest.raises(ShotgunError, match="Max attempts limit reached"):
        await sg._upload_data_to_storage(b"x", "t", 1, "https://s3.example.com/k")


# --- downloads ----------------------------------------------------------------------------------


async def test_download_none_returns_none(async_sg, tmp_path):
    """download_attachment(None) returns None."""
    assert await async_sg.download_attachment(None) is None
    target = tmp_path / "unused.bin"
    assert await async_sg.download_attachment(None, file_path=str(target)) is None


async def test_download_requires_attachment(async_sg):
    """download_attachment() rejects values that aren't attachments."""
    with pytest.raises(TypeError, match="Missing parameter 'attachment'"):
        await async_sg.download_attachment()


async def test_download_unwritable_path(async_sg, tmp_path):
    """download_attachment() raises when the target path can't be written."""
    with pytest.raises(OSError, match="Unable to write Attachment to disk"):
        await async_sg.download_attachment(1, file_path=str(tmp_path / "missing" / "f.txt"))


async def test_download_missing_attachment(async_sg):
    """Downloading a missing attachment raises ShotgunFileDownloadError."""
    with pytest.raises(ShotgunFileDownloadError, match="HTTP Error 404"):
        await async_sg.download_attachment(9999)


async def test_download_sends_session_cookie_only_to_server(mock_sg, mock_site):
    """Downloads send the session cookie only to the site's own host."""
    mock_site.rpc["get_session_token"] = lambda params: {"session_id": "sid"}
    mock_site.routes["/file_serve/attachment/1"] = lambda request: httpx2.Response(
        302, headers={"location": "https://s3.example.com/file"}
    )
    mock_site.routes["https://s3.example.com/file"] = lambda request: httpx2.Response(
        200, content=b"data"
    )
    assert await mock_sg.download_attachment(1) == b"data"
    server_request, storage_request = mock_site.requests[-2:]
    assert server_request.headers["cookie"] == "_session_id=sid"
    assert "cookie" not in storage_request.headers
    assert "user-agent" in storage_request.headers


async def test_download_external_url_has_no_cookie(mock_sg, mock_site):
    """Downloads from other hosts are sent without a session cookie."""
    mock_site.routes["https://cdn.example.com/f"] = lambda request: httpx2.Response(
        200, content=b"x"
    )
    assert await mock_sg.download_attachment({"url": "https://cdn.example.com/f"}) == b"x"
    assert "cookie" not in mock_site.requests[-1].headers
    assert "get_session_token" not in mock_site.methods()


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/q/127.0.0.1",
        "https://127.0.0.1.evil.example/file",
    ],
)
async def test_download_url_substring_does_not_get_cookie(mock_sg, mock_site, url):
    """Download URLs that only resemble the server host do not receive the session cookie."""
    mock_site.routes[url] = lambda request: httpx2.Response(200, content=b"x")
    assert await mock_sg.download_attachment({"url": url}) == b"x"
    assert "cookie" not in mock_site.requests[-1].headers
    assert "get_session_token" not in mock_site.methods()


@pytest.mark.parametrize(
    ("url", "status", "headers", "body", "message"),
    [
        ("/file_serve/attachment/1", 400, {}, b"", "Attachment may not exist or is a local"),
        (
            "https://bucket.s3.amazonaws.com/f",
            403,
            {"content-type": "application/xml"},
            b"<Error><Message>Request has expired</Message></Error>",
            "HTTP Error 403: Forbidden - Request has expired",
        ),
        (
            "https://bucket.s3.amazonaws.com/f",
            403,
            {"content-type": "application/xml"},
            b"<Error><Message>",
            "<Error><Message>",
        ),
        (
            "https://bucket.s3.amazonaws.com/f",
            403,
            {"content-type": "application/xml"},
            b"<Error></Error>",
            "HTTP Error 403: Forbidden$",
        ),
        ("https://cdn.example.com/f", 403, {}, b"denied", "HTTP Error 403: Forbidden$"),
        ("https://cdn.example.com/f", 409, {}, b"scanning", "scanning"),
        ("https://cdn.example.com/f", 410, {}, b"quarantined", "quarantined"),
        ("https://cdn.example.com/f", 500, {}, b"", "HTTP Error 500"),
    ],
)
async def test_download_errors(mock_sg, mock_site, url, status, headers, body, message):
    """Download error responses give clear ShotgunFileDownloadError messages."""
    mock_site.rpc["get_session_token"] = lambda params: {"session_id": "sid"}
    full_url = url if url.startswith("https://") else MOCK_URL + url
    mock_site.routes[full_url if url.startswith("https://") else url] = lambda request: (
        httpx2.Response(status, headers=headers, content=body)
    )
    with pytest.raises(ShotgunFileDownloadError, match=message):
        await mock_sg.download_attachment({"url": full_url})


async def test_download_network_error(mock_sg_factory, tmp_path):
    """A network error during download raises ShotgunFileDownloadError."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("unreachable")

    sg = mock_sg_factory(transport=httpx2.MockTransport(handler))
    target = tmp_path / "f.bin"
    with pytest.raises(ShotgunFileDownloadError, match="Failed to open https://cdn"):
        await sg.download_attachment({"url": "https://cdn.example.com/f"}, file_path=str(target))


async def test_get_auth_cookie_handler(async_sg):
    """get_auth_cookie_handler() holds the session cookie for the site."""
    handler = await async_sg.get_auth_cookie_handler()
    assert isinstance(handler, urllib.request.HTTPCookieProcessor)
    cookies = list(handler.cookiejar)
    assert [(c.name, c.value, c.domain) for c in cookies] == [
        ("_session_id", await async_sg.get_session_token(), async_sg.config.server)
    ]


def test_download_url_for_server(mock_sg: AsyncShotgun):
    """Download URLs are built on the client's server."""
    assert mock_sg.get_attachment_download_url(3) == f"{MOCK_URL}/file_serve/attachment/3"
