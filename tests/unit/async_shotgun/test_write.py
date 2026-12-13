"""Tests for ``AsyncShotgun.create``, ``update``, ``delete``, ``revive`` and ``batch``."""

import base64
import datetime
from typing import Any, cast

import pytest
import shotgun_api3.shotgun
from shotgun_api3.shotgun import Fault, ShotgunError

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
async def project(async_sg):
    """Return a new Project on the fake site."""
    return await async_sg.create("Project", {"name": "Demo"})


async def test_create(async_sg, project):
    """create() makes an entity and returns it."""
    shot = await async_sg.create("Shot", {"code": "sh010", "project": project})
    assert shot["type"] == "Shot"
    assert shot["code"] == "sh010"
    assert shot["project"]["id"] == project["id"]


async def test_create_return_fields(async_sg, project):
    """create() returns the requested fields."""
    shot = await async_sg.create(
        "Shot", {"code": "sh010", "project": project}, return_fields=["created_at"]
    )
    assert isinstance(shot["created_at"], datetime.datetime)


async def test_create_does_not_modify_data(async_sg, project, image):
    """create() leaves the caller's data unchanged."""
    data = {"code": "a", "project": project, "image": image}
    await async_sg.create("Asset", data)
    assert data == {"code": "a", "project": project, "image": image}


async def test_create_with_thumbnails(async_sg, project, image):
    """create() uploads image and filmstrip thumbnails."""
    asset = await async_sg.create(
        "Asset", {"code": "a", "project": project, "image": image, "filmstrip_image": image}
    )
    assert asset["image"]
    assert asset["filmstrip_image"]


async def test_create_filmstrip_needs_newer_server(mock_sg, mock_site):
    """create() with a filmstrip fails on servers older than 3.1."""
    mock_site.info = {"version": [3, 0, 0]}
    with pytest.raises(ShotgunError, match="Filmstrip thumbnail support requires server"):
        await mock_sg.create("Shot", {"filmstrip_image": "/x.png"})


async def test_create_sends_dates_as_strings(async_sg, project):
    """create() sends dates and datetimes as strings."""
    task = await async_sg.create(
        "Task", {"content": "t", "project": project, "start_date": datetime.date(2024, 5, 1)}
    )
    assert task["start_date"] == "2024-05-01"


async def test_create_invalid_field_raises_fault(async_sg, project):
    """create() with an unknown field raises Fault."""
    with pytest.raises(Fault):
        await async_sg.create("Shot", {"no_such_field": 1, "project": project})


async def test_update(async_sg, project):
    """update() changes an entity's fields."""
    shot = await async_sg.create("Shot", {"code": "sh010", "project": project})
    updated = await async_sg.update("Shot", shot["id"], {"code": "sh011"})
    assert updated == {"type": "Shot", "id": shot["id"], "code": "sh011"}


async def test_update_multi_entity_modes(async_sg, project):
    """update() supports multi-entity update modes."""
    shots = [await async_sg.create("Shot", {"code": c, "project": project}) for c in "ab"]
    asset = await async_sg.create("Asset", {"code": "x", "project": project, "shots": shots[:1]})
    await async_sg.update(
        "Asset", asset["id"], {"shots": shots[1:]}, multi_entity_update_modes={"shots": "add"}
    )
    found = await async_sg.find_one("Asset", [["id", "is", asset["id"]]], ["shots"])
    assert sorted(s["id"] for s in found["shots"]) == sorted(s["id"] for s in shots)


async def test_update_sends_trimmed_entities(mock_sg, mock_site, monkeypatch):
    """update() trims linked entities unless optimization is disabled."""
    mock_site.rpc["update"] = lambda params: {"type": "Shot", "id": 1}
    await mock_sg.update("Shot", 1, {"project": {"type": "Project", "id": 2, "junk": 1}})
    assert mock_site.calls[-1][1][1]["fields"] == [
        {"field_name": "project", "value": {"type": "Project", "id": 2}}
    ]
    monkeypatch.setattr(shotgun_api3.shotgun, "SHOTGUN_API_DISABLE_ENTITY_OPTIMIZATION", True)
    await mock_sg.update("Shot", 1, {"project": {"type": "Project", "id": 2, "junk": 1}})
    assert mock_site.calls[-1][1][1]["fields"][0]["value"] == {
        "type": "Project",
        "id": 2,
        "junk": 1,
    }


async def test_update_only_thumbnails(async_sg, project, image):
    """update() with only thumbnails just uploads them."""
    asset = await async_sg.create("Asset", {"code": "a", "project": project})
    updated = await async_sg.update(
        "Asset", asset["id"], {"image": image, "filmstrip_image": image}
    )
    assert updated["type"] == "Asset"
    assert updated["id"] == asset["id"]
    assert updated["image"]
    assert updated["filmstrip_image"]


async def test_update_image_none_clears_thumbnail(async_sg, project, image):
    """update() with image None clears the thumbnail."""
    asset = await async_sg.create("Asset", {"code": "a", "project": project, "image": image})
    await async_sg.update("Asset", asset["id"], {"image": None})
    found = await async_sg.find_one("Asset", [["id", "is", asset["id"]]], ["image"])
    assert found["image"] is None


async def test_update_filmstrip_needs_newer_server(mock_sg, mock_site):
    """update() with a filmstrip fails on servers older than 3.1."""
    mock_site.info = {"version": [3, 0, 0]}
    with pytest.raises(ShotgunError, match="Filmstrip thumbnail support requires server"):
        await mock_sg.update("Shot", 1, {"filmstrip_image": "/x.png"})


async def test_delete_and_revive(async_sg, project):
    """delete() retires an entity and revive() restores it."""
    shot = await async_sg.create("Shot", {"code": "sh010", "project": project})
    assert await async_sg.delete("Shot", shot["id"]) is True
    assert await async_sg.find("Shot", []) == []
    assert await async_sg.delete("Shot", shot["id"]) is False
    assert await async_sg.revive("Shot", shot["id"]) is True
    assert await async_sg.revive("Shot", shot["id"]) is False
    assert await async_sg.find("Shot", []) == [{"type": "Shot", "id": shot["id"]}]


async def test_delete_missing_entity_raises(async_sg):
    """delete() on a missing entity raises Fault."""
    with pytest.raises(Fault):
        await async_sg.delete("Shot", 999)


async def test_batch(async_sg, project):
    """batch() runs create, update and delete requests."""
    existing = await async_sg.create("Shot", {"code": "old", "project": project})
    doomed = await async_sg.create("Shot", {"code": "doomed", "project": project})
    results = await async_sg.batch(
        [
            {
                "request_type": "create",
                "entity_type": "Shot",
                "data": {"code": "new", "project": project},
                "return_fields": ["code"],
            },
            {
                "request_type": "update",
                "entity_type": "Shot",
                "entity_id": existing["id"],
                "data": {"code": "changed"},
            },
            {"request_type": "delete", "entity_type": "Shot", "entity_id": doomed["id"]},
        ]
    )
    assert results[0]["code"] == "new"
    assert results[1] == {"type": "Shot", "id": existing["id"], "code": "changed"}
    assert results[2] is True


async def test_batch_update_modes(mock_sg, mock_site):
    """batch() supports multi-entity update modes."""
    mock_site.rpc["batch"] = lambda params: [{"type": "Asset", "id": 1}]
    await mock_sg.batch(
        [
            {
                "request_type": "update",
                "entity_type": "Asset",
                "entity_id": 1,
                "data": {"shots": []},
                "multi_entity_update_modes": {"shots": "remove"},
                "multi_entity_update_mode": "add",
            }
        ]
    )
    sent = mock_site.calls[-1][1][1][0]
    assert sent["fields"] == [
        {"field_name": "shots", "value": [], "multi_entity_update_mode": "remove"}
    ]
    assert sent["multi_entity_update_mode"] == "add"


async def test_batch_empty(async_sg):
    """batch() with no requests returns an empty list."""
    assert await async_sg.batch([]) == []


async def test_batch_is_transactional(async_sg, project):
    """A failing batch() request rolls back the whole batch."""
    with pytest.raises(Fault):
        await async_sg.batch(
            [
                {
                    "request_type": "create",
                    "entity_type": "Shot",
                    "data": {"code": "x", "project": project},
                },
                {"request_type": "delete", "entity_type": "Shot", "entity_id": 999},
            ]
        )
    assert await async_sg.find("Shot", []) == []


@pytest.mark.parametrize(
    ("request_", "message"),
    [
        ({"entity_type": "Shot"}, "Batched request missing required key: request_type"),
        ({"request_type": "create", "entity_type": "Shot"}, "Batched create request missing"),
        (
            {"request_type": "update", "entity_type": "Shot", "data": {}},
            "Batched update request missing required key: entity_id",
        ),
        ({"request_type": "delete", "entity_type": "Shot"}, "Batched delete request missing"),
        ({"request_type": "upsert", "entity_type": "Shot"}, "Invalid request_type 'upsert'"),
    ],
)
async def test_batch_invalid_requests(async_sg, request_, message):
    """batch() rejects malformed requests."""
    with pytest.raises(ShotgunError, match=message):
        await async_sg.batch([request_])


async def test_batch_requires_list(async_sg):
    """batch() requires a list of requests."""
    with pytest.raises(ShotgunError, match="batch\\(\\) expects a list"):
        await async_sg.batch(cast(Any, ({"request_type": "delete"},)))
