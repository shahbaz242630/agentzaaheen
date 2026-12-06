"""The folder routes over HTTP (F18 slice 1b): our server has no folders; refusals keep their codes.

The work behind each route runs against a real database and a real folder in
``tests/integration/test_folders.py``. Here: without ``--folders`` (our server) the
lists say ``here: false`` and every change is refused as ``folders.not_here``; a
bridge refusal answers 422 with its code; a database outage answers 503; a change
from another site is refused.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.folders import LaptopFolders, RefusedError
from agentzaaheen.core.bridge import BridgeCode
from agentzaaheen.core.store import StoreError, StoreErrorCode
from tests.fixtures.principals import as_owner

NOW = datetime(2026, 12, 4, 5, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
SLUG = SamplePortfolio(NOW).projects()[0].id
BASE = f"/api/workspaces/{SLUG}"


def _client(folders: LaptopFolders | None) -> TestClient:
    return TestClient(
        create_app(SamplePortfolio(NOW), folders=folders, owner=as_owner), base_url="http://127.0.0.1"
    )


class Failing(LaptopFolders):
    """Every route's work fails the way it is told to."""

    def __init__(self, failure: Exception) -> None:
        async def never() -> Any:
            raise AssertionError("not used")

        super().__init__(never, home=Path("/nowhere"), env={})
        self._failure = failure

    async def listed(self, workspace: Any) -> Any:
        raise self._failure

    async def pick(self, workspace: Any, picked: Any) -> Any:
        raise self._failure

    async def read(self, workspace: Any, folder_id: Any, path: str) -> Any:
        raise self._failure


def test_our_server_has_no_folders() -> None:
    client = _client(None)
    assert client.get(f"{BASE}/folders").json() == {"here": False, "folders": []}
    assert client.get(f"{BASE}/left-laptop").json() == {"here": False, "records": []}
    picked = client.post(f"{BASE}/folders", json={"path": "C:\\Work"}, headers=OURS)
    assert (picked.status_code, picked.json()["detail"]) == (404, "folders.not_here")
    read = client.get(f"{BASE}/folders/{uuid4()}/read", params={"path": "a.txt"})
    assert (read.status_code, read.json()["detail"]) == (404, "folders.not_here")


def test_a_bridge_refusal_keeps_its_code() -> None:
    client = _client(Failing(RefusedError(BridgeCode.SECRET_IN_FILE)))
    read = client.get(f"{BASE}/folders/{uuid4()}/read", params={"path": "a.txt"})
    assert (read.status_code, read.json()["detail"]) == (422, "bridge.secret_in_file")


def test_a_database_outage_is_said() -> None:
    client = _client(Failing(StoreError(StoreErrorCode.UNAVAILABLE, "down")))
    listed = client.get(f"{BASE}/folders")
    assert (listed.status_code, listed.json()["detail"]) == (503, "folders.store_unavailable")


def test_a_change_from_another_site_is_refused() -> None:
    client = _client(Failing(RefusedError(BridgeCode.NOT_FOUND)))
    picked = client.post(f"{BASE}/folders", json={"path": "C:\\Work"})  # no request header
    assert picked.status_code == 403


def test_settings_and_paths_are_checked_at_the_door() -> None:
    client = _client(Failing(RefusedError(BridgeCode.NOT_FOUND)))
    bad = client.post(f"{BASE}/folders", json={"path": "C:\\Work", "setting": "everywhere"}, headers=OURS)
    long = client.post(f"{BASE}/folders", json={"path": "x" * 261}, headers=OURS)
    assert (bad.status_code, long.status_code) == (422, 422)
