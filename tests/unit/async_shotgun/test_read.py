"""Tests for ``AsyncShotgun.find``, ``find_one`` and ``summarize``."""

import datetime
from typing import Any, cast

import pytest
import shotgun_api3.shotgun
from shotgun_api3.shotgun import SG_TIMEZONE, Fault, ShotgunError


@pytest.fixture
async def project(async_sg):
    """Return a new Project on the fake site."""
    return await async_sg.create("Project", {"name": "Demo"})


@pytest.fixture
async def shots(async_sg, project):
    """Return three Shots in the project with different codes, statuses and descriptions."""
    return [
        await async_sg.create(
            "Shot",
            {"code": code, "project": project, "sg_status_list": status, "description": desc},
        )
        for code, status, desc in [
            ("sh010", "ip", "a <b> tag"),
            ("sh020", "wtg", "second"),
            ("sh030", "ip", "third"),
        ]
    ]


async def test_find_returns_matching_entities(async_sg, project, shots):
    """find() returns the entities that match the filters."""
    found = await async_sg.find("Shot", [["project", "is", project]], ["code"])
    assert found == [{"type": "Shot", "id": s["id"], "code": s["code"]} for s in shots]


async def test_find_defaults_to_id(async_sg, shots):
    """find() returns only type and id when no fields are given."""
    assert await async_sg.find("Shot", []) == [{"type": "Shot", "id": s["id"]} for s in shots]


async def test_find_order(async_sg, shots):
    """find() sorts by the requested order."""
    found = await async_sg.find(
        "Shot", [], ["code"], order=[{"field_name": "code", "direction": "desc"}]
    )
    assert [s["code"] for s in found] == ["sh030", "sh020", "sh010"]


async def test_find_order_with_column_and_default_direction(async_sg, shots):
    """find() accepts column order keys and defaults to ascending."""
    found = await async_sg.find("Shot", [], ["code"], order=[{"column": "code"}])
    assert [s["code"] for s in found] == ["sh010", "sh020", "sh030"]


async def test_find_filter_operator_any(async_sg, shots):
    """find() with filter_operator='any' matches any filter."""
    found = await async_sg.find(
        "Shot", [["code", "is", "sh010"], ["code", "is", "sh030"]], ["code"], filter_operator="any"
    )
    assert [s["code"] for s in found] == ["sh010", "sh030"]


async def test_find_nested_filters(async_sg, shots):
    """find() supports nested filter groups."""
    filters = [
        ["sg_status_list", "is", "ip"],
        {"filter_operator": "any", "filters": [["code", "is", "sh030"], ["code", "is", "nope"]]},
    ]
    assert [s["code"] for s in await async_sg.find("Shot", filters, ["code"])] == ["sh030"]


async def test_find_with_dict_filters(async_sg, shots):
    """find() accepts filters in dict form."""
    filters = {
        "logical_operator": "and",
        "conditions": [{"path": "code", "relation": "is", "values": ["sh020"]}],
    }
    assert [s["code"] for s in await async_sg.find("Shot", filters, ["code"])] == ["sh020"]


async def test_find_dict_filters_with_operator_raises(async_sg):
    """find() rejects filter_operator with dict filters."""
    with pytest.raises(ShotgunError, match="filter_operator for find"):
        await async_sg.find("Shot", {"logical_operator": "and"}, filter_operator="all")


async def test_find_invalid_filters_raise(async_sg):
    """find() rejects filters that aren't a list or dict."""
    with pytest.raises(ShotgunError, match="Invalid filters"):
        await async_sg.find("Shot", cast(Any, "code is sh010"))


async def test_find_invalid_filter_operator(async_sg):
    """find() rejects unknown filter operators."""
    with pytest.raises(ShotgunError, match="Invalid filter_operator"):
        await async_sg.find("Shot", [], filter_operator="most")


async def test_find_entity_filter_is_trimmed(async_sg, project, shots):
    """find() trims extra keys from entity filter values."""
    found = await async_sg.find("Shot", [["project", "is", dict(project, extra="x")]])
    assert len(found) == 3


async def test_find_limit_and_page(async_sg, shots):
    """find() honours limit and page."""
    first = await async_sg.find("Shot", [], ["code"], order=[{"field_name": "code"}], limit=2)
    assert [s["code"] for s in first] == ["sh010", "sh020"]
    second = await async_sg.find(
        "Shot", [], ["code"], order=[{"field_name": "code"}], limit=2, page=2
    )
    assert [s["code"] for s in second] == ["sh030"]


async def test_find_follows_pages(async_sg, shots):
    """find() reads every page of results."""
    async_sg.config._records_per_page = 2
    assert len(await async_sg.find("Shot", [])) == 3
    assert len(await async_sg.find("Shot", [], limit=3)) == 3


async def test_find_page_without_limit(async_sg, shots):
    """find() can read a single page without a limit."""
    async_sg.config._records_per_page = 2
    assert len(await async_sg.find("Shot", [], page=2)) == 1


@pytest.mark.parametrize(("limit", "page"), [(-1, 0), (0, -1), ("2", 0), (0, 1.5)])
async def test_find_rejects_bad_limit_or_page(async_sg, limit, page):
    """find() rejects negative limits or pages."""
    with pytest.raises(ValueError, match="must be a positive integer"):
        await async_sg.find("Shot", [], limit=limit, page=page)


async def test_find_retired_only(async_sg, shots):
    """find() with retired_only returns only retired entities."""
    await async_sg.delete("Shot", shots[0]["id"])
    assert await async_sg.find("Shot", [], retired_only=True) == [
        {"type": "Shot", "id": shots[0]["id"]}
    ]


async def test_find_include_archived_projects(async_sg, project, shots):
    """find() sends include_archived_projects."""
    await async_sg.update("Project", project["id"], {"archived": True})
    assert await async_sg.find("Shot", [], include_archived_projects=False) == []
    assert len(await async_sg.find("Shot", [], include_archived_projects=True)) == 3


async def test_find_additional_filter_presets(async_sg, project):
    """find() sends additional_filter_presets."""
    await async_sg.create("Version", {"code": "v1", "project": project})
    found = await async_sg.find(
        "Version",
        [],
        ["code"],
        additional_filter_presets=[{"preset_name": "LATEST", "latest_by": "ENTITIES_CREATED_AT"}],
    )
    assert isinstance(found, list)


async def test_find_unknown_entity_type_raises_fault(async_sg):
    """find() on an unknown entity type raises Fault."""
    with pytest.raises(Fault):
        await async_sg.find("NoSuchEntity", [])


async def test_find_unescapes_html_and_returns_datetimes(async_sg, shots):
    """find() unescapes text and returns datetimes."""
    found = await async_sg.find_one(
        "Shot", [["id", "is", shots[0]["id"]]], ["description", "created_at"]
    )
    assert found["description"] == "a <b> tag"
    assert isinstance(found["created_at"], datetime.datetime)
    assert found["created_at"].tzinfo is SG_TIMEZONE.local


async def test_find_without_utc_conversion_returns_naive_utc(async_sg_factory, shots):
    """Without UTC conversion find() returns naive UTC datetimes."""
    async with async_sg_factory(convert_datetimes_to_utc=False) as sg:
        found = await sg.find_one("Shot", [], ["created_at"])
    assert found["created_at"].tzinfo is None


async def test_find_one(async_sg, shots):
    """find_one() returns the first matching entity."""
    found = await async_sg.find_one("Shot", [["code", "is", "sh020"]], ["code"])
    assert found == {"type": "Shot", "id": shots[1]["id"], "code": "sh020"}


async def test_find_one_no_match(async_sg, shots):
    """find_one() returns None when nothing matches."""
    assert await async_sg.find_one("Shot", [["code", "is", "nothing"]]) is None


async def test_find_one_passes_options(async_sg, shots):
    """find_one() passes its options through to find()."""
    await async_sg.delete("Shot", shots[2]["id"])
    found = await async_sg.find_one(
        "Shot",
        [],
        ["code"],
        order=[{"field_name": "code", "direction": "desc"}],
        retired_only=True,
        include_archived_projects=False,
    )
    assert found["code"] == "sh030"


async def test_datetime_filters_are_sent_as_utc(async_sg, shots):
    """Datetime filter values are sent in UTC."""
    future = datetime.datetime.now() + datetime.timedelta(days=1)
    assert await async_sg.find("Shot", [["created_at", "greater_than", future]]) == []
    past = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)
    assert len(await async_sg.find("Shot", [["created_at", "greater_than", past]])) == 3


async def test_summarize_count(async_sg, project, shots):
    """summarize() counts matching entities."""
    result = await async_sg.summarize(
        "Shot", [["project", "is", project]], [{"field": "id", "type": "count"}]
    )
    assert result == {"summaries": {"id": 3}, "groups": []}


async def test_summarize_grouping(async_sg, shots):
    """summarize() groups results."""
    result = await async_sg.summarize(
        "Shot",
        [],
        [{"field": "id", "type": "count"}],
        grouping=[{"field": "sg_status_list", "type": "exact", "direction": "asc"}],
    )
    counts = {group["group_value"]: group["summaries"]["id"] for group in result["groups"]}
    assert counts == {"ip": 2, "wtg": 1}


async def test_summarize_filter_operator_and_archived(async_sg, project, shots):
    """summarize() sends filter_operator and include_archived_projects."""
    await async_sg.update("Project", project["id"], {"archived": True})
    result = await async_sg.summarize(
        "Shot",
        [["code", "is", "sh010"], ["code", "is", "sh020"]],
        [{"field": "id", "type": "count"}],
        filter_operator="any",
        include_archived_projects=False,
    )
    assert result["summaries"]["id"] == 0


async def test_summarize_with_dict_filters(async_sg, shots):
    """summarize() accepts filters in dict form."""
    result = await async_sg.summarize(
        "Shot",
        {"logical_operator": "and", "conditions": []},
        [{"field": "id", "type": "count"}],
    )
    assert result["summaries"]["id"] == 3


async def test_summarize_grouping_must_be_list(async_sg):
    """summarize() requires grouping to be a list."""
    with pytest.raises(ValueError, match="'grouping' parameter must be a list"):
        await async_sg.summarize(
            "Shot",
            [],
            [{"field": "id", "type": "count"}],
            grouping=cast(Any, {"field": "code"}),
        )


async def test_old_server_paging_with_counts(mock_sg, mock_site):
    """On old servers find() pages using the returned counts."""
    mock_site.info = {"version": [7, 0, 0], "api_max_entities_per_page": 2}
    pages = {
        1: [{"type": "Shot", "id": 1}, {"type": "Shot", "id": 2}],
        2: [{"type": "Shot", "id": 3}],
    }

    def read(params):
        page = params[1]["paging"]["current_page"]
        assert params[1]["return_paging_info"] is True
        return {"entities": pages.get(page, []), "paging_info": {"entity_count": 3}}

    mock_site.rpc["read"] = read
    assert [r["id"] for r in await mock_sg.find("Shot", [])] == [1, 2, 3]
    assert [r["id"] for r in await mock_sg.find("Shot", [], limit=3)] == [1, 2, 3]


async def test_old_server_paging_stops_at_limit(mock_sg, mock_site):
    """On old servers find() stops paging at the limit."""
    mock_site.info = {"version": [7, 0, 0], "api_max_entities_per_page": 2}
    mock_site.rpc["read"] = lambda params: {
        "entities": [{"type": "Shot", "id": 1}, {"type": "Shot", "id": 2}],
        "paging_info": {"entity_count": 10},
    }
    assert len(await mock_sg.find("Shot", [], limit=3)) == 3


async def test_old_server_paging_stops_on_empty_page(mock_sg, mock_site):
    """On old servers find() stops at an empty page."""
    mock_site.info = {"version": [7, 0, 0], "api_max_entities_per_page": 2}
    mock_site.rpc["read"] = lambda params: {"entities": [], "paging_info": {"entity_count": 5}}
    assert await mock_sg.find("Shot", []) == []


@pytest.mark.parametrize(
    ("version", "kwargs", "message"),
    [
        ([5, 3, 0], {"include_archived_projects": False}, "include_archived_projects"),
        ([6, 0, 0], {"additional_filter_presets": [{"preset_name": "X"}]}, "additional_filter"),
    ],
)
async def test_find_options_need_newer_server(mock_sg, mock_site, version, kwargs, message):
    """find() options fail on servers too old for them."""
    mock_site.info = {"version": version}
    with pytest.raises(ShotgunError, match=message):
        await mock_sg.find("Shot", [], **kwargs)


async def test_summarize_archived_needs_newer_server(mock_sg, mock_site):
    """summarize() with archived projects fails on old servers."""
    mock_site.info = {"version": [5, 3, 0]}
    with pytest.raises(ShotgunError, match="include_archived_projects"):
        await mock_sg.summarize(
            "Shot", [], [{"field": "id", "type": "count"}], include_archived_projects=False
        )


async def test_records_per_page_from_server(mock_sg, mock_site):
    """records_per_page comes from the server info when given."""
    mock_site.info = {"version": [8, 0, 0], "api_max_entities_per_page": 3}
    await mock_sg.connect()
    assert mock_sg.config.records_per_page == 3


async def test_records_per_page_default(mock_sg, mock_site):
    """records_per_page defaults to 500."""
    mock_site.info = {"version": [8, 0, 0]}
    await mock_sg.connect()
    assert mock_sg.config.records_per_page == 500


async def test_disable_entity_optimization_sends_whole_entities(mock_sg, mock_site, monkeypatch):
    """With optimization disabled, whole entities are sent in filters."""
    mock_site.rpc["read"] = lambda params: {"entities": [], "paging_info": {}}
    entity = {"type": "Project", "id": 1, "name": "Demo", "extra": True}
    await mock_sg.find("Shot", [["project", "is", entity]], limit=1)
    assert mock_site.calls[-1][1][1]["filters"]["conditions"][0]["values"] == [
        {"type": "Project", "id": 1, "name": "Demo"}
    ]
    monkeypatch.setattr(shotgun_api3.shotgun, "SHOTGUN_API_DISABLE_ENTITY_OPTIMIZATION", True)
    await mock_sg.find("Shot", [["project", "is", entity]], limit=1)
    assert mock_site.calls[-1][1][1]["filters"]["conditions"][0]["values"] == [entity]
