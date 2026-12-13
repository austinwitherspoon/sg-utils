"""Shared pytest fixtures for sg-tools tests.

Unit tests run against `fake-sg <https://github.com/austinwitherspoon/fake-sg>`_, a local
Shotgun-compatible server. Each test gets its own fresh, empty, in-memory site, and talks to it
over HTTP through a real ``shotgun_api3`` client or an ``AsyncShotgun`` client, so tests never
touch a real site.
"""

import os
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from fake_sg import start_server
from shotgun_api3.shotgun import Shotgun

from sg_tools import AsyncShotgun

FAKE_SG_SCRIPT_NAME = "fake-sg"
"""Script name of the only account on fake-sg's bundled empty site."""

FAKE_SG_API_KEY = "secret"
"""API key of the only account on fake-sg's bundled empty site."""


@pytest.fixture
def fake_sg_url() -> str:
    """Start a fresh, empty, in-memory fake-sg site and return its URL."""
    port = start_server()
    return f"http://127.0.0.1:{port}"


@pytest.fixture
def fake_sg_factory(fake_sg_url: str) -> Callable[[], Shotgun]:
    """Return a factory that creates new connections to this test's fake-sg site.

    ``Shotgun`` connections are not thread-safe, so threaded code under test should get a
    separate connection per thread from this factory.
    """

    def make_connection() -> Shotgun:
        """Create a new script-authenticated connection to the fake-sg site."""
        return Shotgun(fake_sg_url, script_name=FAKE_SG_SCRIPT_NAME, api_key=FAKE_SG_API_KEY)

    return make_connection


@pytest.fixture
def fake_sg(fake_sg_factory: Callable[[], Shotgun]) -> Shotgun:
    """Return a ``Shotgun`` connection to this test's fresh fake-sg site."""
    return fake_sg_factory()


@pytest.fixture
def async_sg_factory(fake_sg_url: str) -> Callable[..., AsyncShotgun]:
    """Return a factory that creates ``AsyncShotgun`` clients for this test's fake-sg site.

    Keyword arguments are passed to ``AsyncShotgun``; script credentials are used by default.
    """

    def make_client(**kwargs: Any) -> AsyncShotgun:
        if not {"login", "session_token", "script_name"} & kwargs.keys():
            kwargs.setdefault("script_name", FAKE_SG_SCRIPT_NAME)
            kwargs.setdefault("api_key", FAKE_SG_API_KEY)
        return AsyncShotgun(fake_sg_url, **kwargs)

    return make_client


@pytest.fixture
async def async_sg(async_sg_factory: Callable[..., AsyncShotgun]) -> AsyncIterator[AsyncShotgun]:
    """Return a connected ``AsyncShotgun`` client for this test's fresh fake-sg site."""
    async with async_sg_factory() as client:
        yield client


@pytest.fixture(scope="session")
def sg() -> Shotgun:
    """Return a real Shotgun connection for integration tests.

    Skips the test unless ``SG_URL``, ``SG_SCRIPT_NAME`` and ``SG_API_KEY`` are set.
    """
    url = os.environ.get("SG_URL")
    script_name = os.environ.get("SG_SCRIPT_NAME")
    api_key = os.environ.get("SG_API_KEY")
    if not (url and script_name and api_key):
        pytest.skip("SG_URL, SG_SCRIPT_NAME and SG_API_KEY must be set for integration tests")
    return Shotgun(url, script_name=script_name, api_key=api_key)
