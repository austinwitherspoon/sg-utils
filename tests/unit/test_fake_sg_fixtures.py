"""Smoke tests for the fake-sg fixtures in ``tests/conftest.py``."""

from collections.abc import Callable

from shotgun_api3.shotgun import Shotgun


def test_fake_sg_round_trip(fake_sg: Shotgun) -> None:
    project = fake_sg.create("Project", {"name": "Test Project"})
    found = fake_sg.find_one("Project", [["id", "is", project["id"]]], ["name"])
    assert found == {"type": "Project", "id": project["id"], "name": "Test Project"}


def test_fake_sg_starts_empty(fake_sg: Shotgun) -> None:
    assert fake_sg.find("Project", [], ["name"]) == []


def test_factory_connections_share_a_site(fake_sg_factory: Callable[[], Shotgun]) -> None:
    first, second = fake_sg_factory(), fake_sg_factory()
    assert first is not second
    project = first.create("Project", {"name": "Shared"})
    assert second.find_one("Project", [["id", "is", project["id"]]]) is not None
