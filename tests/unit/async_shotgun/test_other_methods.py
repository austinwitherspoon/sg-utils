"""Tests for the schema, following, schedule, search, activity and preference methods."""

from typing import Any, cast

import pytest
from fake_sg import start_server
from shotgun_api3.shotgun import Fault, ShotgunError

from sg_utils import AsyncShotgun


@pytest.fixture
async def project(async_sg):
    """Return a new Project on the fake site."""
    return await async_sg.create("Project", {"name": "Demo"})


@pytest.fixture
async def user(async_sg):
    """Return a new admin HumanUser on the fake site."""
    admin = await async_sg.find_one("PermissionRuleSet", [["code", "is", "admin"]])
    return await async_sg.create(
        "HumanUser", {"login": "artist", "name": "Artist", "permission_rule_set": admin}
    )


@pytest.fixture
async def shot(async_sg, project):
    """Return a new Shot in the project."""
    return await async_sg.create("Shot", {"code": "sh010", "project": project})


# --- Schema -------------------------------------------------------------------------------------


async def test_schema_entity_read(async_sg, project):
    """schema_entity_read() returns every entity type."""
    types = await async_sg.schema_entity_read()
    assert types["Shot"]["name"]["value"] == "Shot"
    per_project = await async_sg.schema_entity_read(project)
    assert "Shot" in per_project


async def test_schema_read(async_sg, project):
    """schema_read() returns fields for every entity type."""
    schema = await async_sg.schema_read()
    assert schema["Shot"]["code"]["data_type"]["value"] == "text"
    assert "Shot" in await async_sg.schema_read(project)


async def test_schema_field_read(async_sg, project):
    """schema_field_read() returns one entity's fields or a single field."""
    field = await async_sg.schema_field_read("Shot", "code")
    assert list(field) == ["code"]
    every_field = await async_sg.schema_field_read("Shot", project_entity=project)
    assert "code" in every_field


async def test_schema_field_create_update_delete(async_sg, project):
    """Fields can be created, updated and deleted."""
    name = await async_sg.schema_field_create(
        "Shot", "text", "Complexity", {"description": "How hard"}
    )
    assert name == "sg_complexity"
    field = (await async_sg.schema_field_read("Shot", name))[name]
    assert field["description"]["value"] == "How hard"

    assert await async_sg.schema_field_update("Shot", name, {"name": "Difficulty"}) is True
    assert (await async_sg.schema_field_read("Shot", name))[name]["name"]["value"] == "Difficulty"
    assert (
        await async_sg.schema_field_update("Shot", name, {"visible": False}, project_entity=project)
        is True
    )

    assert await async_sg.schema_field_delete("Shot", name) is True
    with pytest.raises(Fault):
        await async_sg.schema_field_read("Shot", name)


async def test_schema_project_param_needs_newer_server(mock_sg, mock_site):
    """Project-specific schema reads fail on servers older than 5.4."""
    mock_site.info = {"version": [5, 4, 0]}
    with pytest.raises(ShotgunError, match="project parameter"):
        await mock_sg.schema_read({"type": "Project", "id": 1})


async def test_schema_without_project_sends_no_params(mock_sg, mock_site):
    """Schema reads without a project send no project parameter."""
    mock_site.rpc["schema_read"] = lambda params: {}
    assert await mock_sg.schema_read() == {}
    assert mock_site.calls[-1] == ("schema_read", [{"script_name": "script", "script_key": "key"}])


# --- Following ----------------------------------------------------------------------------------


async def test_follow_unfollow_followers_following(async_sg, user, project, shot):
    """follow(), unfollow(), followers() and following() work together."""
    followed = await async_sg.follow(user, shot)
    assert followed["followed"] is True
    assert [u["id"] for u in await async_sg.followers(shot)] == [user["id"]]
    following = await async_sg.following(user, project=project, entity_type="Shot")
    assert [e["id"] for e in following] == [shot["id"]]
    assert await async_sg.following(user, entity_type="Asset") == []
    assert [e["id"] for e in await async_sg.following(user)] == [shot["id"]]
    unfollowed = await async_sg.unfollow(user, shot)
    assert unfollowed["unfollowed"] is True
    assert await async_sg.followers(shot) == []


@pytest.mark.parametrize("method", ["follow", "unfollow", "followers"])
async def test_following_needs_newer_server(mock_sg, mock_site, method):
    """following() fails on servers older than 7.0.12."""
    mock_site.info = {"version": [5, 0, 0]}
    entity = {"type": "Shot", "id": 1}
    args = (entity,) if method == "followers" else ({"type": "HumanUser", "id": 1}, entity)
    with pytest.raises(ShotgunError, match=r"Follow support requires server version 5\.2"):
        await getattr(mock_sg, method)(*args)


async def test_following_needs_newer_server_for_user_list(mock_sg, mock_site):
    """following() with an entity type fails on older servers."""
    mock_site.info = {"version": [7, 0, 0]}
    with pytest.raises(ShotgunError, match="user_following parameter"):
        await mock_sg.following({"type": "HumanUser", "id": 1})


# --- Work schedule ------------------------------------------------------------------------------


async def test_work_schedule_read(async_sg):
    """work_schedule_read() returns the schedule for a date range."""
    rules = await async_sg.work_schedule_read("2025-01-01", "2025-01-03")
    assert sorted(rules) == ["2025-01-01", "2025-01-02", "2025-01-03"]
    assert rules["2025-01-01"]["reason"] == "STUDIO_WORK_WEEK"


async def test_work_schedule_read_requires_strings(async_sg):
    """work_schedule_read() requires date strings."""
    with pytest.raises(ShotgunError, match="must be strings in YYYY-MM-DD"):
        await async_sg.work_schedule_read(cast(Any, 20250101), "2025-01-02")


async def test_work_schedule_update(mock_sg, mock_site):
    # fake-sg needs a full-data clone for updates, so check the request it receives.
    """work_schedule_update() sends the requested change."""
    mock_site.rpc["work_schedule_update"] = lambda params: params[1]
    result = await mock_sg.work_schedule_update(
        "2025-12-31", False, "Closed", user={"type": "HumanUser", "id": 1}
    )
    assert result == {
        "date": "2025-12-31",
        "working": False,
        "description": "Closed",
        "project": None,
        "user": {"type": "HumanUser", "id": 1},
        "recalculate_field": None,
    }


async def test_work_schedule_update_on_fake_sg(async_sg):
    """work_schedule_update() reports fake-sg's unsupported error."""
    with pytest.raises(Fault, match="full-data clone"):
        await async_sg.work_schedule_update("2025-12-31", False)


async def test_work_schedule_update_requires_string(async_sg):
    """work_schedule_update() requires a date string."""
    with pytest.raises(ShotgunError, match="date argument must be string"):
        await async_sg.work_schedule_update(cast(Any, None), True)


@pytest.mark.parametrize("method", ["work_schedule_read", "work_schedule_update"])
async def test_work_schedule_needs_newer_server(mock_sg, mock_site, method):
    """Work schedule methods fail on servers older than 3.2."""
    mock_site.info = {"version": [3, 1, 0]}
    args = ("2025-01-01", "2025-01-02") if method == "work_schedule_read" else ("2025-01-01", True)
    with pytest.raises(ShotgunError, match=r"Work schedule support requires server version 3\.2"):
        await getattr(mock_sg, method)(*args)


# --- Pages and preferences ----------------------------------------------------------------------


async def test_export_page(mock_sg, mock_site):
    """export_page() returns the exported page data."""
    mock_site.rpc["export_page"] = lambda params: "ID,Name\n1,Shot\n"
    assert await mock_sg.export_page(12, "csv", layout_name="Mine") == "ID,Name\n1,Shot\n"
    assert mock_site.calls[-1][1][1] == {"format": "csv", "page_id": 12, "layout_name": "Mine"}


async def test_export_page_unavailable_on_fake_sg(async_sg):
    """export_page() raises the server's error when export isn't available."""
    with pytest.raises(Fault, match="not available"):
        await async_sg.export_page(1, "csv")


async def test_preferences_read(async_sg):
    """preferences_read() returns site preferences."""
    prefs = await async_sg.preferences_read()
    assert "date_component_order" in prefs
    assert list(await async_sg.preferences_read(["date_component_order"])) == [
        "date_component_order"
    ]


async def test_preferences_read_needs_newer_server(mock_sg, mock_site):
    """preferences_read() fails on servers older than 7.10."""
    mock_site.info = {"version": [7, 9, 0]}
    with pytest.raises(ShotgunError, match=r"preferences_read requires server version 7\.10\.0"):
        await mock_sg.preferences_read()


async def test_user_subscriptions():
    """user_subscriptions_create() and user_subscriptions_read() round-trip."""
    port = start_server(user_subscriptions=True)
    async with AsyncShotgun(
        f"http://127.0.0.1:{port}", script_name="fake-sg", api_key="secret"
    ) as sg:
        user = await sg.create("HumanUser", {"login": "u", "name": "U"})
        assert await sg.user_subscriptions_create(
            [{"humanUserId": user["id"], "subscription": "standard"}]
        )
        assert await sg.user_subscriptions_read() == [
            {"humanUserId": user["id"], "subscription": "standard"}
        ]


async def test_user_subscriptions_not_found_by_default(async_sg):
    """Subscription methods fail on sites without subscriptions."""
    with pytest.raises(Fault, match="Not Found"):
        await async_sg.user_subscriptions_read()


@pytest.mark.parametrize(("response", "expected"), [({"status": "error"}, False), ("ok", False)])
async def test_user_subscriptions_create_failure(mock_sg, mock_site, response, expected):
    """user_subscriptions_create() returns False when the server fails."""
    mock_site.rpc["user_subscriptions_create"] = lambda params: response
    assert await mock_sg.user_subscriptions_create([]) is expected


async def test_update_project_last_accessed(async_sg, project, user):
    """update_project_last_accessed() records access for a user."""
    assert await async_sg.update_project_last_accessed(project, user) is None
    assert await async_sg.update_project_last_accessed(project) is None


async def test_update_project_last_accessed_uses_client_user(mock_sg_factory, mock_site):
    """update_project_last_accessed() defaults to the logged-in user."""
    mock_site.rpc["read"] = lambda params: {
        "entities": [{"type": "HumanUser", "id": 7}],
        "paging_info": {},
    }
    mock_site.rpc["update_project_last_accessed_by_current_user"] = lambda params: None
    sg = mock_sg_factory(login="me", password="pw", sudo_as_login="boss")
    await sg.update_project_last_accessed({"type": "Project", "id": 3})
    logins = [
        params[1]["filters"]["conditions"][0]["values"][0]
        for method, params in mock_site.calls
        if method == "read"
    ]
    assert logins == ["boss", "me"]
    assert mock_site.calls[-1][1][1] == {"project_id": 3, "user_id": 7}


async def test_update_project_last_accessed_needs_newer_server(mock_sg, mock_site):
    """update_project_last_accessed() fails on servers older than 5.3.20."""
    mock_site.info = {"version": [5, 3, 0]}
    with pytest.raises(ShotgunError, match="update_project_last_accessed requires"):
        await mock_sg.update_project_last_accessed({"type": "Project", "id": 1})


# --- Notes, search and activity -----------------------------------------------------------------


async def test_note_thread_read(async_sg, project, shot):
    """note_thread_read() returns a note and its replies."""
    note = await async_sg.create(
        "Note", {"content": "Looks <great>", "project": project, "note_links": [shot]}
    )
    await async_sg.create("Reply", {"content": "Thanks", "entity": note})
    thread = await async_sg.note_thread_read(note["id"], {"Note": ["content"]})
    assert [item["type"] for item in thread][:2] == ["Note", "Reply"]
    assert thread[0]["content"] == "Looks <great>"
    assert await async_sg.note_thread_read(note["id"]) != []


async def test_note_thread_read_entity_fields_must_be_dict(async_sg):
    """note_thread_read() requires entity_fields to be a dict."""
    with pytest.raises(ValueError, match="entity_fields parameter must be a dictionary"):
        await async_sg.note_thread_read(1, cast(Any, ["content"]))


async def test_text_search(async_sg, project, shot):
    """text_search() finds entities matching the text."""
    result = await async_sg.text_search(
        "sh010", {"Shot": [["project", "is", project]]}, project_ids=[project["id"]], limit=5
    )
    assert [match["id"] for match in result["matches"]] == [shot["id"]]
    assert result["terms"] == ["sh010"]


async def test_text_search_validation(async_sg):
    """text_search() validates entity_types."""
    with pytest.raises(ValueError, match="entity_types parameter must be a dictionary"):
        await async_sg.text_search("abc", cast(Any, ["Shot"]))
    with pytest.raises(ValueError, match=r"entity_types\['Shot'\] must be a list"):
        await async_sg.text_search("abc", {"Shot": cast(Any, "code")})


async def test_activity_stream_read(async_sg, shot):
    """activity_stream_read() returns an entity's activity."""
    stream = await async_sg.activity_stream_read(
        "Shot", shot["id"], {"Shot": ["code"]}, max_id=100, limit=10
    )
    assert stream["entity_type"] == "Shot"
    assert stream["entity_id"] == shot["id"]
    assert isinstance(stream["updates"], list)


async def test_activity_stream_read_entity_fields_must_be_dict(async_sg):
    """activity_stream_read() requires entity_fields to be a dict."""
    with pytest.raises(ValueError, match="entity_fields parameter must be a dictionary"):
        await async_sg.activity_stream_read("Shot", 1, cast(Any, ["code"]))


@pytest.mark.parametrize(
    ("method", "args", "label"),
    [
        ("note_thread_read", (1,), "note_thread"),
        ("text_search", ("abc", {}), "auto_complete"),
        ("activity_stream_read", ("Shot", 1), "activity_stream"),
    ],
)
async def test_newer_server_needed(mock_sg, mock_site, method, args, label):
    """Methods added in server 6.2 fail on older servers."""
    mock_site.info = {"version": [6, 1, 0]}
    with pytest.raises(ShotgunError, match=f"{label} requires server version 6.2.0"):
        await getattr(mock_sg, method)(*args)


# --- Navigation ---------------------------------------------------------------------------------


async def test_nav_expand(async_sg, project):
    """nav_expand() returns the navigation tree for a path."""
    node = await async_sg.nav_expand(f"/Project/{project['id']}")
    assert node["path"] == f"/Project/{project['id']}"


async def test_nav_search_string(async_sg, project):
    """nav_search_string() searches navigation by text."""
    results = await async_sg.nav_search_string(f"/Project/{project['id']}", "Shot")
    assert any(result["label"] == "Shots" for result in results)


async def test_nav_search_entity(async_sg, project, shot):
    """nav_search_entity() searches navigation by entity."""
    results = await async_sg.nav_search_entity(f"/Project/{project['id']}", shot)
    assert results[0]["label"] == "sh010"
