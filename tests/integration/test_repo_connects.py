"""A repository picked in Add a project works at once: end to end, on a real database (S1a).

The server has no start key, only GitHub connections in the vault. A project added with a
repository one of them covers has no connection of its own, so the scout cannot read it; the
connect step the page runs next, with the key already saved on this server and one Windows Hello
signature, seals that key for the new project, and the scout then starts. Every other way in is
refused and stores nothing. GitHub is a mock transport; every name and key here is made up.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.store import AuditRows, Database, DatabaseSettings, WorkspaceRows
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import run
from tests.integration.test_dashboard_connections import HERE, _enrol, key_file, laptop_url, start, ui
from tools import laptop_db

__all__ = ["key_file", "laptop_url", "ui"]  # pytest fixtures shared with the connections tests

KEY = "github_pat_" + "Kp7_" * 16
REPO = "acme/new-shop"
SOURCE = "eva"  # the project whose GitHub connection holds the key
SOURCE_REPO = "acme/first-shop"
ENDS = "2027-03-01 09:00:00 UTC"
PASTED = {"settings": {"repo": SOURCE_REPO}, "key": KEY}
SAVED = {"settings": {"repo": REPO}, "key": "", "use_saved_key": True}


class PretendGitHub:
    """One read-only key covering two repositories; ``writes``: what every write probe answers."""

    def __init__(self) -> None:
        self.covers = [SOURCE_REPO, REPO]
        self.writes = 403
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if request.url.host != "api.github.com":
            return httpx.Response(503)
        if request.headers.get("Authorization") != f"Bearer {KEY}":
            return httpx.Response(401, json={"message": "Bad credentials"})
        if request.method == "POST":
            return httpx.Response(self.writes, json={"message": "no"})
        if request.url.path == "/user/repos":
            listed = [{"full_name": name} for name in self.covers]
            return httpx.Response(200, json=listed, headers={"github-authentication-token-expiration": ENDS})
        return httpx.Response(404, json={"message": "Not Found"})


def _signed(client: TestClient, device: SoftAuthenticator, slug: str, body: dict[str, Any]) -> httpx.Response:
    path = f"/api/connections/{slug}/github"
    options = client.post(f"{path}/options", json=body, headers=HERE)
    assert options.status_code == 200, options.text
    answer = device.sign(options.json()["options"])
    done: httpx.Response = client.post(f"{path}/connect", json={**body, "credential": answer}, headers=HERE)
    return done


def _service(client: TestClient, slug: str) -> dict[str, Any]:
    page = client.get("/api/connections").json()
    project = next(p for p in page["projects"] if p["slug"] == slug)
    found: dict[str, Any] = next(s for s in project["services"] if s["connector"] == "github")
    return found


def _scout(client: TestClient, slug: str) -> httpx.Response:
    answer: httpx.Response = client.post(f"/api/workspaces/{slug}/scout", json={}, headers=HERE)
    return answer


def _audits(url: SecretStr, slug: str) -> list[tuple[str, str, str]]:
    async def read() -> list[tuple[str, str, str]]:
        db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=1))
        try:
            scope = db.scoped(laptop_db.LAPTOP_TENANT)
            ids = {w.slug: w.workspace_id for w in await WorkspaceRows(scope).workspaces()}
            rows = [a for a in await AuditRows(scope).all_rows() if a.project_id == ids[slug]]
            assert KEY not in str(rows)
            return [(a.action, a.outcome, a.reason_code) for a in rows if a.action.startswith("connections.")]
        finally:
            await db.close()

    return run(read())


@pytest.fixture
def github() -> PretendGitHub:
    return PretendGitHub()


def _argv(key: Path) -> list[str]:
    return ["--enrol-passkey", "--vault-key", str(key), "--model-url", "http://127.0.0.1:9"]


def test_a_picked_repository_is_connected_with_the_saved_key_and_the_scout_starts(
    ui: Path, laptop_url: SecretStr, key_file: Path, github: PretendGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    device = SoftAuthenticator()
    app = start(ui, laptop_url, _argv(key_file), transport=httpx.MockTransport(github))
    with TestClient(app, base_url="http://localhost:8765") as client:
        _enrol(client, device, capsys.readouterr().out)
        assert _signed(client, device, SOURCE, PASTED).json()["accepted"] is True
        assert REPO in [r["repo"] for r in client.get("/api/github/repos").json()["repos"]]
        made = client.post("/api/workspaces", json={"name": "New Shop", "repo": REPO}, headers=HERE)
        assert made.json()["slug"] == "new-shop"
        # The bug (S1a): the repository was picked from the list, yet nothing may read it.
        assert _scout(client, "new-shop").json() == {"detail": "scout.github_not_connected"}

        guide = client.get("/api/connections/new-shop/github/guide")
        assert guide.json()["saved_key"] is True
        asked = client.post("/api/connections/new-shop/github/connect", json=SAVED, headers=HERE)
        assert (asked.status_code, asked.json()) == (409, {"detail": "connect.needs_passkey"})
        done = _signed(client, device, "new-shop", SAVED)
        assert (done.status_code, done.json()["code"]) == (200, "connect.accepted")

        service = _service(client, "new-shop")
        assert (service["status"], service["settings"]) == ("live", {"repo": REPO})
        ends = [datetime.fromisoformat(_service(client, s)["key_expires_at"]) for s in ("new-shop", SOURCE)]
        assert ends == [datetime(2027, 3, 1, 9, 0, tzinfo=UTC)] * 2
        assert _scout(client, "new-shop").status_code == 202
        assert KEY not in guide.text + asked.text + done.text + client.get("/api/connections").text
    said = capsys.readouterr()
    assert KEY not in said.out + said.err
    assert _audits(laptop_url, "new-shop") == [("connections.connect_saved", "allow", "connections.done")]


def test_nothing_is_connected_without_the_signature_the_right_repository_and_a_read_only_key(
    ui: Path, laptop_url: SecretStr, key_file: Path, github: PretendGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    device = SoftAuthenticator()
    app = start(ui, laptop_url, _argv(key_file), transport=httpx.MockTransport(github))
    connect = "/api/connections/new-shop/github/connect"
    options = "/api/connections/new-shop/github/options"
    none_saved = (409, {"detail": "connect.no_saved_key"})

    def tried(path: str, body: dict[str, Any]) -> tuple[int, Any]:
        answer = client.post(path, json=body, headers=HERE)
        return answer.status_code, answer.json()

    with TestClient(app, base_url="http://localhost:8765") as client:
        _enrol(client, device, capsys.readouterr().out)
        assert _signed(client, device, SOURCE, PASTED).json()["accepted"] is True
        client.post("/api/workspaces", json={"name": "New Shop", "repo": REPO}, headers=HERE)
        client.post("/api/workspaces", json={"name": "No Repo"}, headers=HERE)

        # Another repository than the one saved for this project, though the key covers it.
        other = {**SAVED, "settings": {"repo": SOURCE_REPO}}
        assert tried(options, other) == none_saved
        assert tried(connect, other) == none_saved
        # A project with no repository saved has no saved key at all.
        assert client.get("/api/connections/no-repo/github/guide").json()["saved_key"] is False

        # A signature made for something else is not this change's.
        wrong = client.post("/api/connections/no-repo/github/options",
                            json={"settings": {"repo": REPO}, "key": KEY}, headers=HERE)  # fmt: skip
        answer = device.sign(wrong.json()["options"])
        assert tried(connect, {**SAVED, "credential": answer}) == (409, {"detail": "connect.passkey_failed"})

        # The key can now write: refused by the probes, nothing stored.
        github.writes = 422
        refused = _signed(client, device, "new-shop", SAVED).json()
        assert (refused["accepted"], refused["code"]) == (False, "connect.key_can_write")
        github.writes = 403

        # The source's project archived: its key is gone with it.
        archive = f"/api/workspaces/{SOURCE}/archive"
        signed = client.post(f"{archive}/options", json={}, headers=HERE).json()["options"]
        gone = client.post(archive, json={"credential": device.sign(signed)}, headers=HERE)
        assert gone.status_code == 200, gone.text
        assert tried(options, SAVED) == none_saved
        assert client.get("/api/connections/new-shop/github/guide").json()["saved_key"] is False
        assert _service(client, "new-shop")["status"] == "not_connected"
        assert _scout(client, "new-shop").json() == {"detail": "scout.github_not_connected"}
    assert KEY not in capsys.readouterr().err
    assert _audits(laptop_url, "new-shop") == [
        ("connections.connect_saved", "deny", "connections.passkey_failed"),
        ("connections.connect_saved", "deny", "connections.key_refused"),
    ]
