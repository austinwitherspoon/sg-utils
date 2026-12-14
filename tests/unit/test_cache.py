"""Tests for lazy cached Shotgun queries."""

from collections.abc import Callable
from types import SimpleNamespace

import pytest
from shotgun_api3.shotgun import Shotgun

from sg_tools import CachedFind, CachedFindOne, ThreadSafeShotgun


def test_find_is_lazy_and_caches_results(fake_sg: Shotgun, monkeypatch: pytest.MonkeyPatch) -> None:
    """Construction is offline, and repeated queries return independent cached copies."""
    project = fake_sg.create("Project", {"name": "First"})
    filters = [["name", "is", "First"]]
    fields = ["name"]
    query = CachedFind("Project", filters, fields)
    filters[0][2] = "Changed"
    fields.clear()
    original_find = fake_sg.find
    calls = []

    def find(*args, **kwargs):
        """Record requests and execute the real query."""
        calls.append((args, kwargs))
        return original_find(*args, **kwargs)

    monkeypatch.setattr(fake_sg, "find", find)
    result = query.get(fake_sg)
    assert result == [{"type": "Project", "id": project["id"], "name": "First"}]
    result[0]["name"] = "Modified"
    assert query.get(fake_sg)[0]["name"] == "First"
    assert len(calls) == 1


def test_find_one_limits_and_caches_empty_results(
    fake_sg: Shotgun, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing entity stays cached and the underlying find uses limit one."""
    query = CachedFindOne("Project", [["name", "is", "Later"]], ["name"])
    original_find = fake_sg.find
    calls = []

    def find(*args, **kwargs):
        """Record requests and execute the real query."""
        calls.append((args, kwargs))
        return original_find(*args, **kwargs)

    monkeypatch.setattr(fake_sg, "find", find)
    assert query.get(fake_sg) is None
    fake_sg.create("Project", {"name": "Later"})
    assert query.get(fake_sg) is None
    assert len(calls) == 1
    assert calls[0][0][5] == 1


def test_find_one_returns_one_entity(fake_sg: Shotgun) -> None:
    """Matching queries return an entity instead of a list."""
    project = fake_sg.create("Project", {"name": "Found"})
    query = CachedFindOne("Project", [["name", "is", "Found"]], ["name"])
    assert query.get(fake_sg) == {"type": "Project", "id": project["id"], "name": "Found"}


@pytest.mark.parametrize("ttl", [-1, float("inf"), float("nan")])
def test_invalid_ttl(ttl: float) -> None:
    """Reject invalid expiration times."""
    with pytest.raises(ValueError, match="cache_ttl"):
        CachedFind("Project", [], cache_ttl=ttl)


def test_ttl_starts_after_query_and_expires_at_boundary(
    fake_sg: Shotgun, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Expiration uses elapsed monotonic time since the request completed."""
    clock = SimpleNamespace(monotonic=lambda: 5.0)
    monkeypatch.setattr("sg_tools.cache.time", clock)
    original_find = fake_sg.find

    def find(*args, **kwargs):
        """Advance the clock while the request runs."""
        results = original_find(*args, **kwargs)
        clock.monotonic = lambda: 10.0
        return results

    monkeypatch.setattr(fake_sg, "find", find)
    query = CachedFind("Project", [], ["name"], cache_ttl=5)
    assert query.get(fake_sg) == []
    fake_sg.create("Project", {"name": "New"})
    clock.monotonic = lambda: 14.999
    assert query.get(fake_sg) == []
    clock.monotonic = lambda: 15.0
    assert query.get(fake_sg)[0]["name"] == "New"


def test_zero_ttl_always_refreshes(fake_sg: Shotgun) -> None:
    """A zero lifetime never reuses a stored result."""
    query = CachedFindOne("Project", [], ["name"], cache_ttl=0)
    assert query.get(fake_sg) is None
    project = fake_sg.create("Project", {"name": "New"})
    assert query.get(fake_sg) == {"type": "Project", "id": project["id"], "name": "New"}


def test_failed_queries_are_not_cached(fake_sg: Shotgun, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed request propagates and a later call retries."""
    query = CachedFind("Project", [])
    original_find = fake_sg.find

    def fail(*args, **kwargs):
        """Simulate a network failure."""
        raise OSError("network error")

    monkeypatch.setattr(fake_sg, "find", fail)
    with pytest.raises(OSError, match="network error"):
        query.get(fake_sg)
    monkeypatch.setattr(fake_sg, "find", original_find)
    assert query.get(fake_sg) == []


def test_cache_isolated_by_site_and_identity(
    fake_sg_factory: Callable[[], Shotgun], fake_sg_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Site, script, user, and sudo identity cannot share another identity's results."""
    first = fake_sg_factory()
    second = fake_sg_factory()
    query = CachedFind("Project", [])
    calls = []

    def find(*args, **kwargs):
        """Return a distinct result for each cache miss."""
        calls.append(None)
        return [{"type": "Project", "id": len(calls)}]

    monkeypatch.setattr(first, "find", find)
    monkeypatch.setattr(second, "find", find)
    assert query.get(first)[0]["id"] == 1
    assert query.get(second)[0]["id"] == 1
    second.base_url = fake_sg_url + "/other"
    assert query.get(second)[0]["id"] == 2
    second.base_url = fake_sg_url
    second.config.script_name = "other-script"
    assert query.get(second)[0]["id"] == 3
    second.config.script_name = None
    second.config.user_login = "other-user"
    assert query.get(second)[0]["id"] == 4
    second.config.user_login = None
    second.config.script_name = first.config.script_name
    second.config.sudo_as_login = "other-user"
    assert query.get(second)[0]["id"] == 5


def test_unknown_identities_are_isolated(fake_sg_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Clients authenticated with opaque tokens never share a cache entry."""
    first = Shotgun(fake_sg_url, session_token="first", connect=False)
    second = Shotgun(fake_sg_url, session_token="second", connect=False)
    query = CachedFind("Project", [])
    monkeypatch.setattr(first, "find", lambda *args: [{"type": "Project", "id": 1}])
    monkeypatch.setattr(second, "find", lambda *args: [{"type": "Project", "id": 2}])
    assert query.get(first)[0]["id"] == 1
    assert query.get(second)[0]["id"] == 2
    assert query.get(first)[0]["id"] == 1


def test_thread_safe_client_uses_real_auth_identity(
    fake_sg_url: str, fake_sg: Shotgun, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ThreadSafeShotgun shares entries with clients using the same actual credentials."""
    query = CachedFind("Project", [])
    monkeypatch.setattr(fake_sg, "find", lambda *args: [{"type": "Project", "id": 1}])
    assert query.get(fake_sg)[0]["id"] == 1
    with ThreadSafeShotgun(fake_sg_url, "fake-sg", "secret", connect=False) as sg:
        assert query.get(sg)[0]["id"] == 1
