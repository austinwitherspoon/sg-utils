"""Integration tests against a real Flow Production Tracking site."""

import pytest
from shotgun_api3.shotgun import Shotgun


@pytest.mark.integration
def test_can_query_site(sg: Shotgun) -> None:
    """The configured real site answers a simple query."""
    assert isinstance(sg.find_one("Project", [], ["id"]), (dict, type(None)))
