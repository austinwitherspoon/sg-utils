"""Integration tests for :class:`sg_tools.AsyncShotgun` against a real site."""

import pytest
from shotgun_api3.shotgun import Shotgun

from sg_tools import AsyncShotgun


def _async_client(sg: Shotgun) -> AsyncShotgun:
    """Build an async client with the same credentials as the ``sg`` fixture.

    Args:
        sg: The synchronous integration connection.

    Returns:
        An unconnected :class:`AsyncShotgun` for the same site.
    """
    return AsyncShotgun(
        sg.base_url,
        script_name=sg.config.script_name,
        api_key=sg.config.api_key,
    )


@pytest.mark.integration
async def test_async_matches_sync_reads(sg: Shotgun) -> None:
    """AsyncShotgun reads give the same results as shotgun_api3."""
    async with _async_client(sg) as asg:
        info = await asg.info()
        assert info["version"] == sg.info()["version"]
        projects = await asg.find(
            "Project", [], ["id", "name"], limit=5, order=[{"field_name": "id", "direction": "asc"}]
        )
        expected = sg.find(
            "Project", [], ["id", "name"], limit=5, order=[{"field_name": "id", "direction": "asc"}]
        )
        assert projects == expected
        assert "Project" in await asg.schema_entity_read()


@pytest.mark.integration
async def test_async_create_update_delete_round_trip(sg: Shotgun) -> None:
    """AsyncShotgun can create, update, find and delete an entity."""
    project = sg.find_one("Project", [], ["id"])
    if project is None:
        pytest.skip("The integration site has no project to create entities in")
    async with _async_client(sg) as asg:
        asset = await asg.create(
            "Asset",
            {
                "code": "sg-tools async integration",
                "project": {"type": "Project", "id": project["id"]},
            },
        )
        try:
            updated = await asg.update("Asset", asset["id"], {"description": "updated"})
            assert updated["description"] == "updated"
            found = await asg.find_one("Asset", [["id", "is", asset["id"]]], ["description"])
            assert found is not None
            assert found["description"] == "updated"
        finally:
            assert await asg.delete("Asset", asset["id"]) is True
