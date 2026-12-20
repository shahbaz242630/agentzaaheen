"""Connected services, end to end, against a real database (F21 slice 7).

The dashboard is started for real with ``--switches`` (the vendors are a mock
transport): a service connected on the Customize page is proven, sealed, read
by the connector manager with the key opened from the vault, and its card
turns live on the project's page with no restart; once disconnected, its card
says "Not connected" again. The import banner moves a flag's keys into the vault
with one Windows Hello touch, and at the next start that flag is ignored. The
server's one-time import does the same from systemd credentials, as
``system:server-import``. Every key here is made up.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.policy.connections import SERVER_IMPORT
from agentzaaheen.core.store import AuditRows, Connections, Database, DatabaseSettings, WorkspaceRows
from tests import sample_install
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import Server, run
from tests.sample_install import SAMPLE_REPOS as GITHUB_REPOS
from tools import dashboard, import_connector_keys, laptop_db, server_core, vault_key

HERE = {REQUEST_HEADER: "1", "Origin": "http://localhost:8765"}
HC_KEY = "hcr_" + "Ab3" * 9 + "x"
GH_KEY = "github_pat_" + "Zq9_" * 16
# One check tagged with the project's slug (its tag, with no setting), one that matches no project.
MYSTERY = "b" * 40
CHECKS = {
    "checks": [
        {
            "slug": "nightly",
            "tags": "zaaheen",
            "status": "up",
            "last_ping": "2026-12-05T08:00:00+00:00",
            "unique_key": "a" * 40,
        },
        {"slug": "mystery", "name": "Mystery job", "tags": "", "status": "down", "unique_key": MYSTERY},
    ]
}


async def _admin(server: Server, *statements: str) -> None:
    conn = await asyncpg.connect(server.admin_url)
    try:
        for statement in statements:
            await conn.execute(statement)
    finally:
        await conn.close()


@pytest.fixture
def laptop_url(server: Server) -> Iterator[SecretStr]:
    name = f"e_{uuid4().hex}"  # named like the conftest's scratch databases, so a broken run is cleaned up
    try:
        url = run(laptop_db.set_up(server.admin_url, name))
        run(sample_install.seed(url))  # a fresh install has no projects; these tests want ours
        yield url
    finally:
        run(
            _admin(
                server,
                f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)',
                f"DROP ROLE IF EXISTS {laptop_db.APP}, {laptop_db.OWNER}",
            )
        )


@pytest.fixture
def ui(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    return tmp_path


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    path = tmp_path / "vault.key"
    vault_key.main(["make-key"], key_file=path)
    return path


def _vendors(seen: list[httpx.Request]) -> Callable[[httpx.Request], httpx.Response]:
    """Healthchecks and GitHub as a read-only key finds them: reads answer, writes are refused."""

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        host, method, path = request.url.host, request.method, request.url.path
        if host == "healthchecks.io":
            return httpx.Response(401, json={}) if method == "POST" else httpx.Response(200, json=CHECKS)
        if host == "api.github.com" and path == "/user/repos":
            return httpx.Response(200, json=[])
        if host == "api.github.com" and method == "POST" and path.startswith("/repos/"):  # every write probe
            return httpx.Response(403, json={"message": "Resource not accessible by personal access token"})
        return httpx.Response(404, json={"message": "Not Found"})

    return answer


def start(
    ui: Path, url: SecretStr, argv: list[str], *, environ: dict[str, str] | None = None, **extra: object
) -> FastAPI:
    apps: list[FastAPI] = []

    async def prepare() -> SecretStr:
        return url

    code = dashboard.main(
        ["--switches", "--no-sign-in", *argv],
        static_dir=ui,
        serve=lambda app, _h, _p: apps.append(app),
        prepare=prepare,
        environ=environ or {},
        **extra,  # type: ignore[arg-type]
    )
    assert code == 0
    return apps[0]


def _enrol(client: TestClient, device: SoftAuthenticator, out: str) -> None:
    code = out.split("The code to type on the Customize page is ")[1].split(maxsplit=1)[0]
    options = client.post("/api/passkey/enrol/options", json={"code": code}, headers=HERE).json()["options"]
    done = client.post(
        "/api/passkey/enrol", json={"code": code, "credential": device.register(options)}, headers=HERE
    )
    assert done.status_code == 200


def _card(client: TestClient, slug: str, card_id: str) -> dict[str, Any]:
    detail = client.get(f"/api/workspaces/{slug}").json()
    return next(card for card in detail["cards"] if card["id"] == card_id)


def _until(check: Callable[[], bool], seconds: float = 10.0) -> bool:
    ends = time.monotonic() + seconds
    while time.monotonic() < ends:
        if check():
            return True
        time.sleep(0.1)
    return check()


def test_a_service_connected_on_the_page_is_read_from_the_vault_and_its_card_turns_live(
    ui: Path, laptop_url: SecretStr, key_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    device = SoftAuthenticator()
    argv = ["--enrol-passkey", "--vault-key", str(key_file)]
    app = start(ui, laptop_url, argv, transport=httpx.MockTransport(_vendors(seen)))
    out = capsys.readouterr().out
    body = {"settings": {}, "key": HC_KEY}
    path = "/api/connections/zaaheen/healthchecks"
    with TestClient(app, base_url="http://localhost:8765") as client:
        _enrol(client, device, out)
        before = _card(client, "zaaheen", "heartbeats")
        assert "Not connected" in before["entries"][0]["text"]
        options = client.post(f"{path}/options", json=body, headers=HERE).json()["options"]
        done = client.post(f"{path}/connect", json={**body, "credential": device.sign(options)}, headers=HERE)
        assert done.status_code == 200
        assert done.json()["accepted"] is True
        assert HC_KEY not in done.text

        def live() -> bool:
            card = _card(client, "zaaheen", "heartbeats")
            up = card["metrics"][0]["value"] if card["metrics"] else None
            return bool(card["freshness"] == "fresh" and up == {"kind": "count", "value": 1})

        assert _until(live)  # read by the manager with the key from the vault, no restart
        assert client.get("/api/workspaces/zaaheen").json()["project"]["live"] is True
        # The check that matches no project is listed for the owner, who says where it belongs.
        unowned = client.get("/api/assignments").json()
        assert unowned["checked"] is True
        assert [i["key"] for g in unowned["groups"] for i in g["items"]] == [MYSTERY]
        choice = {"connector": "healthchecks", "key": MYSTERY, "project": "zaaheen"}
        asked = client.post("/api/assignments", json=choice, headers=HERE)
        assert (asked.status_code, asked.json()) == (409, {"detail": "assign.needs_passkey"})
        signed = client.post("/api/assignments/options", json=choice, headers=HERE).json()["options"]
        saved = client.post(
            "/api/assignments", json={**choice, "credential": device.sign(signed)}, headers=HERE
        )
        assert (saved.status_code, saved.json()["count"]) == (200, 0)
        down = _card(client, "zaaheen", "heartbeats")["metrics"][1]["value"]  # read again at once
        assert down == {"kind": "count", "value": 1}
        reads = [r for r in seen if r.url.host == "healthchecks.io" and r.method == "GET"]
        assert reads
        assert all(r.headers["X-Api-Key"] == HC_KEY for r in reads)

        gone = client.post(f"{path}/disconnect", json={}, headers=HERE)
        assert gone.status_code == 200
        assert _until(lambda: "Not connected" in _card(client, "zaaheen", "heartbeats")["entries"][0]["text"])
    assert HC_KEY not in capsys.readouterr().out


def test_the_flags_keys_are_imported_with_one_touch_and_the_flag_is_ignored_next_start(
    ui: Path, laptop_url: SecretStr, key_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    device = SoftAuthenticator()
    env = {"GITHUB_TOKEN_TEST": GH_KEY}
    argv = ["--enrol-passkey", "--vault-key", str(key_file), "--github-token-env", "GITHUB_TOKEN_TEST"]
    app = start(ui, laptop_url, argv, environ=env, transport=httpx.MockTransport(_vendors(seen)))
    out = capsys.readouterr().out
    with TestClient(app, base_url="http://localhost:8765") as client:
        _enrol(client, device, out)
        banner = client.get("/api/connections/import").json()
        assert banner["ready"] == len(GITHUB_REPOS)
        assert {offer["source"] for offer in banner["offers"]} == {"GITHUB_TOKEN_TEST"}
        assert GH_KEY not in str(banner)
        unsigned = client.post("/api/connections/import", json={}, headers=HERE)
        assert unsigned.json() == {"detail": "connect.needs_passkey"}
        options = client.post("/api/connections/import/options", json={}, headers=HERE).json()["options"]
        done = client.post("/api/connections/import", json={"credential": device.sign(options)}, headers=HERE)
        assert done.status_code == 200
        result = done.json()
        assert (result["imported"], result["refused"]) == (len(GITHUB_REPOS), 0)
        assert GH_KEY not in done.text
        after = client.get("/api/connections/import").json()
        assert after["ready"] == 0
        assert {offer["state"] for offer in after["offers"]} == {"in_vault"}

    capsys.readouterr()
    again = ["--vault-key", str(key_file), "--github-token-env", "GITHUB_TOKEN_TEST"]
    start(ui, laptop_url, again, environ=env, transport=httpx.MockTransport(_vendors([])))
    restarted = capsys.readouterr().out
    assert "is already in the vault, ignored for those Code cards" in restarted
    assert GH_KEY not in restarted


def test_the_servers_one_time_import_seals_its_credentials_as_the_servers_import(
    server: Server, laptop_url: SecretStr, key_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    creds = tmp_path / "creds"
    creds.mkdir()
    (creds / server_core.DB_PASSWORD).write_text("unused-here", encoding="utf-8")
    (creds / server_core.VAULT_KEY).write_text(key_file.read_text(encoding="ascii"), encoding="ascii")
    (creds / server_core.GITHUB_TOKEN).write_text(GH_KEY, encoding="ascii")

    async def prepare(_admin: str) -> SecretStr:
        return laptop_url

    code = import_connector_keys.main(
        ["--from-credentials", "--config", str(tmp_path)],
        environ={server_core.CREDENTIALS: str(creds)},
        transport=httpx.MockTransport(_vendors(seen)),
        prepare=prepare,
    )
    out = capsys.readouterr().out
    assert code == 0, out
    assert f"{len(GITHUB_REPOS)} imported, 0 refused" in out
    assert GH_KEY not in out

    async def check() -> None:
        db = await Database.open(DatabaseSettings(dsn=laptop_url, min_size=1, max_size=1))
        try:
            scope = db.scoped(laptop_db.LAPTOP_TENANT)
            for workspace in await WorkspaceRows(scope).workspaces():
                if workspace.slug not in GITHUB_REPOS:
                    continue
                row = await Connections(db.scoped(laptop_db.LAPTOP_TENANT, workspace.workspace_id)).get(
                    "github"
                )
                assert row is not None
                assert (row.status, row.connected_by) == ("live", SERVER_IMPORT)
            audits = await AuditRows(scope).all_rows()
            assert any(a.actor == SERVER_IMPORT and a.action == "connections.import" for a in audits)
        finally:
            await db.close()

    run(check())
    again = import_connector_keys.main(
        ["--from-credentials", "--config", str(tmp_path)],
        environ={server_core.CREDENTIALS: str(creds)},
        transport=httpx.MockTransport(_vendors(seen)),
        prepare=prepare,
    )
    assert again == 0
    assert "already in the vault" in capsys.readouterr().out
