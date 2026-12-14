"""Integration tests for ``ThreadSafeShotgun`` against a real site."""

import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from shotgun_api3.shotgun import Shotgun

from sg_utils import ThreadSafeShotgun


@pytest.mark.integration
def test_concurrent_queries_share_one_session(sg: Shotgun) -> None:
    """Concurrent queries on a real site share one session across worker threads."""
    # The ``sg`` fixture skips this test unless SG_URL, SG_SCRIPT_NAME, and SG_API_KEY are set.
    with ThreadSafeShotgun(
        os.environ["SG_URL"],
        script_name=os.environ["SG_SCRIPT_NAME"],
        api_key=os.environ["SG_API_KEY"],
        max_workers=4,
    ) as tsg:
        token = tsg.get_session_token()
        seen: list[tuple[int, str | None]] = []

        def check_worker(connection: Shotgun) -> None:
            """Run a simple query and record this worker's thread ID and session token."""
            connection.find_one("Project", [], ["id"])
            seen.append((threading.get_ident(), connection.config.session_token))

        with ThreadPoolExecutor(max_workers=8) as callers:
            list(callers.map(lambda _: tsg._run(check_worker, True), range(16)))
            results = list(
                callers.map(lambda _: tsg.find("Project", [], ["id"], limit=1), range(8))
            )

    assert {session for _, session in seen} == {token}
    assert len({thread for thread, _ in seen}) <= 4
    assert all(len(result) <= 1 for result in results)
