"""Fixtures for ``AsyncShotgun`` tests.

Most tests use the fake-sg fixtures from ``tests/conftest.py``. ``MockSite`` is only for
behaviour fake-sg can't produce: HTTP errors, malformed responses, old server versions, cloud
(S3) uploads and network failures. It plugs into ``AsyncShotgun`` through an
``httpx2.MockTransport``, so the real request-building code still runs.
"""

import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from sg_utils import AsyncShotgun

MOCK_URL = "https://sg.example.com"
"""Base URL of the mocked site."""

RPCHandler = Callable[[list[Any]], Any]
"""Handles one JSON-RPC call: receives the call's params, returns its result or a Response."""


class MockSite:
    """A scriptable stand-in for a Flow Production Tracking server.

    ``rpc`` maps JSON-RPC method names to handlers; ``routes`` maps other URL paths (or full
    URLs, for other hosts) to handlers that receive the request. Every request is recorded.
    """

    def __init__(self) -> None:
        """Start with default server info and no handlers or recorded requests."""
        self.info: dict[str, Any] = {"version": [8, 50, 0], "api_max_entities_per_page": 500}
        self.rpc: dict[str, RPCHandler] = {}
        self.routes: dict[str, Callable[[httpx2.Request], httpx2.Response]] = {}
        self.requests: list[httpx2.Request] = []
        self.calls: list[tuple[str, list[Any]]] = []

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        """Record a request and answer it with the matching RPC or route handler."""
        self.requests.append(request)
        if request.url.path == "/api3/json":
            payload = json.loads(request.content)
            method, params = payload["method_name"], payload["params"]
            self.calls.append((method, params))
            if method == "info":
                return httpx2.Response(200, json=self.info)
            if method not in self.rpc:
                return httpx2.Response(
                    200, json={"exception": True, "message": f"no handler for {method}"}
                )
            result = self.rpc[method](params)
            if isinstance(result, httpx2.Response):
                return result
            return httpx2.Response(200, json={"results": result})
        for key in (str(request.url.copy_with(query=None)), request.url.path):
            if key in self.routes:
                return self.routes[key](request)
        return httpx2.Response(404, text="not found")

    def methods(self) -> list[str]:
        """Return the JSON-RPC methods called so far, in order."""
        return [method for method, _ in self.calls]


@pytest.fixture
def mock_site() -> MockSite:
    """Return a new ``MockSite``."""
    return MockSite()


@pytest.fixture
def mock_sg_factory(mock_site: MockSite) -> Callable[..., AsyncShotgun]:
    """Return a factory for ``AsyncShotgun`` clients talking to ``mock_site``, with no waits."""

    def make_client(**kwargs: Any) -> AsyncShotgun:
        if not {"login", "session_token", "script_name"} & kwargs.keys():
            kwargs.setdefault("script_name", "script")
            kwargs.setdefault("api_key", "key")
        kwargs.setdefault("transport", httpx2.MockTransport(mock_site.handle))
        client = AsyncShotgun(kwargs.pop("base_url", MOCK_URL), **kwargs)
        client.config.rpc_attempt_interval = 0
        client.BACKOFF = 0
        return client

    return make_client


@pytest.fixture
def mock_sg(mock_sg_factory: Callable[..., AsyncShotgun]) -> AsyncShotgun:
    """Return an ``AsyncShotgun`` client talking to ``mock_site``."""
    return mock_sg_factory()
