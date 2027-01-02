"""The dashboard with ``--switches`` against a real database (ADR-030, F06 slice 2b).

The laptop database's set-up runs on the test server (in its own throwaway
database); then the dashboard is started for real, an item is switched off over
HTTP, and the switch is still off after a restart. A connector switched off is
not read at the next start.
"""

from __future__ import annotations

import base64
import io
import json
import time
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.api import SamplePortfolio
from agentzaaheen.core.api.agents import SwitchIn
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.board import PostIn
from agentzaaheen.core.api.fact_standing import Shared
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.auth import PasskeyError, Site
from agentzaaheen.core.llm_gateway import prints_of
from agentzaaheen.core.llm_gateway.chat import FACTS_NOTED
from agentzaaheen.core.policy import AgentVerdict, Budget, LifecycleVerdict
from agentzaaheen.core.policy.model_hosts import IMPORT_LABEL
from agentzaaheen.core.runner import AgentResult, FindingDraft, RunTicket
from agentzaaheen.core.scheduler import Schedule
from agentzaaheen.core.sdk import DataClass, Evidence, FindingKind, Severity, Trust
from agentzaaheen.core.sdk.fact_sheet import FactSheet, FactState
from agentzaaheen.core.store import (
    AuditRow,
    AuditRows,
    BoardChannel,
    Connections,
    Database,
    DatabaseSettings,
    NamePrints,
    StoreError,
    StoreErrorCode,
    WorkspaceRow,
)
from tests import sample_install
from tests.fixtures.name_prints import PRINTER
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import Server, connect_as, run
from tests.unit.test_log_door_lines import lines
from tools import dashboard, dashboard_switches, laptop_db, vault_key
from tools.dashboard_github_keys import GitHubKeys
from tools.fact_sheet_code import ProjectCode

LOCAL_MODEL_ID = IMPORT_LABEL  # the model host's label the chat answers as (ADR-046)

pytestmark = pytest.mark.usefixtures("acting_owner")  # dashboard parts called outside a request

OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
SKILL = {"kind": "skill", "id": "triage-failing-build"}
GITHUB = {"kind": "connector", "id": "github"}


async def _admin(server: Server, *statements: str) -> None:
    conn = await asyncpg.connect(server.admin_url)
    try:
        for statement in statements:
            await conn.execute(statement)
    finally:
        await conn.close()


@pytest.fixture
def laptop_url(server: Server) -> Iterator[SecretStr]:
    # Named like the conftest's scratch databases, so an interrupted run is cleaned up next session.
    name = f"e_{uuid4().hex}"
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


def start(
    ui: Path, url: SecretStr, argv: list[str] | None = None, *, sign_in: bool = False, **extra: object
) -> FastAPI:
    """The dashboard over ``url``; without ``sign_in`` it asks for none, so a test reaches every route."""
    apps: list[FastAPI] = []

    async def prepare() -> SecretStr:
        return url

    code = dashboard.main(
        ["--switches", *([] if sign_in else ["--no-sign-in"]), *(argv or [])],
        static_dir=ui,
        serve=lambda app, _h, _p: apps.append(app),
        prepare=prepare,
        **extra,  # type: ignore[arg-type]
    )
    assert code == 0
    return apps[0]


def states(client: TestClient) -> dict[str, str]:
    page = client.get("/api/registry").json()
    return {item["id"]: item["state"] for group in ("connectors", "skills") for item in page[group]}


def test_set_up_twice_is_safe_and_the_dashboard_gets_least_privilege(
    laptop_url: SecretStr, server: Server
) -> None:
    again = run(laptop_db.set_up(server.admin_url, laptop_url.get_secret_value().rsplit("/", 1)[1]))
    assert again.get_secret_value() == laptop_url.get_secret_value()

    async def delete_switches() -> None:
        conn = await asyncpg.connect(laptop_url.get_secret_value())
        try:
            await conn.execute("DELETE FROM agentzaaheen.registry_switches")
        finally:
            await conn.close()

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        run(delete_switches())


def test_a_fresh_set_up_has_no_projects_and_no_repositories_only_its_own_workspace(
    ui: Path, server: Server, capsys: pytest.CaptureFixture[str]
) -> None:
    # White label (G4): a customer's install starts empty and adds its own projects from the dashboard.
    name = f"e_{uuid4().hex}"
    try:
        url = run(laptop_db.set_up(server.admin_url, name))

        async def found() -> SecretStr:
            return url

        connected = dashboard_switches.connect(dashboard.load_plugins(), found)
        assert connected is not None
        assert connected.workspaces == (laptop_db.INSTALL_WORKSPACE,)
        assert connected.slugs == frozenset({laptop_db.INSTALL_SLUG})
        assert dict(connected.repos) == {}
        with TestClient(start(ui, url), base_url="http://127.0.0.1") as client:
            listed = client.get("/api/workspaces").json()
        assert [w["id"] for w in listed] == [laptop_db.INSTALL_SLUG]
        assert "there are no projects yet" in capsys.readouterr().out
    finally:
        run(
            _admin(
                server,
                f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)',
                f"DROP ROLE IF EXISTS {laptop_db.APP}, {laptop_db.OWNER}",
            )
        )


def test_a_switch_turned_off_stays_off_after_a_restart(ui: Path, laptop_url: SecretStr) -> None:
    with TestClient(start(ui, laptop_url), base_url="http://127.0.0.1") as client:
        page = client.get("/api/registry").json()
        assert page["switches"] is True
        assert states(client) == {
            "availability": "on",
            "expiry": "on",
            "github": "on",
            "github-publish": "on",
            "gmail": "on",
            "healthchecks": "on",
            "outlook": "on",
            "paddle": "on",
            "revenuecat": "on",
            "stripe": "on",
            "supabase": "on",
            "uptime": "on",
            "check-slo": "on",
            "read-logs": "on",
            "trace-request": "on",
            "triage-failing-build": "on",
            "triage-outage": "on",
        }
        response = client.post("/api/registry/switch-off", json=SKILL, headers=OURS)
        assert response.status_code == 200
        assert {s["id"]: s["state"] for s in response.json()["skills"]} == {
            "check-slo": "on",
            "read-logs": "on",
            "trace-request": "on",
            "triage-failing-build": "off",  # only the one switched off
            "triage-outage": "on",
        }

    with TestClient(start(ui, laptop_url), base_url="http://127.0.0.1") as client:
        assert states(client)["triage-failing-build"] == "off"
        asked = client.post("/api/registry/requests", json=SKILL, headers=OURS)
        assert asked.status_code == 200
        (request,) = asked.json()["requests"]
        assert (request["item_id"], request["stale"]) == ("triage-failing-build", False)
        assert client.post("/api/registry/requests", json=SKILL, headers=OURS).json() == {
            "detail": "registry.already_asked"
        }
        withdrawn = client.post(f"/api/registry/requests/{request['id']}/withdraw", json={}, headers=OURS)
        assert withdrawn.json()["requests"] == []
        assert states(client)["triage-failing-build"] == "off"  # asking never switched it on


def test_a_connector_switched_off_is_not_read_at_the_next_start(
    ui: Path, laptop_url: SecretStr, capsys: pytest.CaptureFixture[str]
) -> None:
    with TestClient(start(ui, laptop_url), base_url="http://127.0.0.1") as client:
        assert client.post("/api/registry/switch-off", json=GITHUB, headers=OURS).status_code == 200
    capsys.readouterr()

    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"GitHub was called although switched off: {request.url}")

    start(
        ui,
        laptop_url,
        ["--github-token-env", "T"],
        environ={"T": "ghp_" + "x" * 36},
        transport=httpx.MockTransport(refuse),
    )
    assert "github is switched off on the Customize page, so it was not read." in capsys.readouterr().out


HERE = {REQUEST_HEADER: "1", "Origin": "http://localhost:8765"}


def test_set_up_a_passkey_then_approve_and_refuse_over_http(
    ui: Path, laptop_url: SecretStr, capsys: pytest.CaptureFixture[str]
) -> None:
    device = SoftAuthenticator()
    app = start(ui, laptop_url, ["--enrol-passkey"], sign_in=True)
    out = capsys.readouterr().out
    code = out.split("The code to type on the Customize page is ")[1].split()[0]
    assert "open http://localhost:8765" in out
    assert "sign in with Windows Hello" in out
    with TestClient(app, base_url="http://localhost:8765") as client:
        assert client.get("/api/registry").status_code == 401  # nothing shown before signing in
        status = client.get("/api/passkey").json()
        assert status == {
            "enrolled": False, "enrolment_open": True, "first_run_open": True, "set_up_at": None,
            "keeps_others": False,
        }  # fmt: skip
        options = client.post("/api/passkey/enrol/options", json={"code": code}, headers=HERE).json()[
            "options"
        ]
        done = client.post(
            "/api/passkey/enrol", json={"code": code, "credential": device.register(options)}, headers=HERE
        )
        assert {k: done.json()[k] for k in ("enrolled", "enrolment_open", "first_run_open")} == {
            "enrolled": True, "enrolment_open": False, "first_run_open": False
        }  # fmt: skip
        assert client.get("/api/session").json() == {"required": True, "signed_in": True}  # set-up signs in

        # Off, ask, approve with Windows Hello: on again.
        request = ask_after_switching_off(client)
        path = f"/api/registry/requests/{request}/approve"
        sign = client.post(f"{path}/options", json={}, headers=HERE).json()["options"]
        assert client.post(path, json={"credential": device.sign(sign)}, headers=HERE).status_code == 200
        assert states(client)["triage-failing-build"] == "on"

        # Off, ask, refuse: stays off, nothing waiting.
        request = ask_after_switching_off(client)
        refused = client.post(f"/api/registry/requests/{request}/refuse", json={}, headers=HERE)
        assert refused.json()["requests"] == []
        assert states(client)["triage-failing-build"] == "off"

        # Your passkeys (ADR-042): the one just set up, renamed, and a nudge to add a second.
        mine = client.get("/api/passkeys").json()
        assert (len(mine["passkeys"]), mine["add_a_second"], mine["switches"]) == (1, True, True)
        ref = mine["passkeys"][0]["ref"]
        renamed = client.post(f"/api/passkeys/{ref}/rename", json={"name": "Laptop"}, headers=HERE)
        assert renamed.json()["passkeys"][0]["name"] == "Laptop"
        last = client.post(f"/api/passkeys/{ref}/remove", json={}, headers=HERE)
        assert (last.status_code, last.json()) == (409, {"detail": "passkey.last_one"})


def test_a_fresh_install_sets_up_its_first_passkey_on_the_sign_in_page_with_no_code(
    ui: Path, laptop_url: SecretStr, capsys: pytest.CaptureFixture[str]
) -> None:
    """ADR-SEC-015: no code is printed or needed while no passkey exists; once one does, the door shuts."""
    owner = SoftAuthenticator()
    app = start(ui, laptop_url, sign_in=True)
    assert "The code to type" not in capsys.readouterr().out
    this_computer = ("127.0.0.1", 50000)
    with TestClient(app, base_url="http://localhost:8765", client=this_computer) as client:
        assert client.get("/api/passkey").json()["first_run_open"] is True
        no_origin = client.post("/api/passkey/first/options", json={}, headers={REQUEST_HEADER: "1"})
        assert no_origin.status_code == 403
        options = client.post("/api/passkey/first/options", json={}, headers=HERE).json()["options"]
        done = client.post("/api/passkey/first", json={"credential": owner.register(options)}, headers=HERE)
        assert done.status_code == 200
        assert (done.json()["enrolled"], done.json()["first_run_open"]) == (True, False)
        assert done.json()["set_up_at"] is not None  # shown on the Customize page
        assert client.get("/api/session").json() == {"required": True, "signed_in": True}  # it signs in

        # Another browser: no session cookie. (A second TestClient would run on its own event loop, where
        # the app's database pool cannot be used, so the same client drops its cookies instead.)
        client.cookies.clear()
        refused = client.post("/api/passkey/first/options", json={}, headers=HERE)
        assert (refused.status_code, refused.json()) == (403, {"detail": "passkey.first_run_closed"})
        assert client.get("/api/registry").status_code == 401


def test_our_servers_copy_never_offers_the_first_run_set_up(ui: Path, laptop_url: SecretStr) -> None:
    app = start(ui, laptop_url)  # --no-sign-in: our server's copy, which serves no pages
    with TestClient(app, base_url="http://localhost:8765", client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/passkey").json()["first_run_open"] is False
        refused = client.post("/api/passkey/first/options", json={}, headers=HERE)
        assert (refused.status_code, refused.json()) == (403, {"detail": "passkey.first_run_closed"})


def test_the_server_token_and_model_key_saved_with_windows_hello_go_with_each_call_to_our_server(
    ui: Path, laptop_url: SecretStr, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key_file = tmp_path / "vault.key"
    vault_key.main(["make-key"], key_file=key_file)
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "Through the tunnel."}}]})

    device = SoftAuthenticator()
    argv = ["--enrol-passkey", "--vault-key", str(key_file), "--model-url", "https://llm.agentzaaheen.com"]
    app = start(ui, laptop_url, argv, sign_in=True, transport=httpx.MockTransport(server))
    code = capsys.readouterr().out.split("The code to type on the Customize page is ")[1].split()[0]
    token = {"client_id": "0" * 32 + ".access", "client_secret": "f" * 64}  # built here, never a real one
    model_key = {"key": "a1" * 32}  # built here, never the real one
    question = {"model_id": LOCAL_MODEL_ID, "question": "hi"}
    with TestClient(app, base_url="http://localhost:8765") as client:
        options = client.post("/api/passkey/enrol/options", json={"code": code}, headers=HERE).json()[
            "options"
        ]
        client.post(
            "/api/passkey/enrol", json={"code": code, "credential": device.register(options)}, headers=HERE
        )
        before = client.post("/api/chat", json=question, headers=HERE)
        assert client.get("/api/server-token").json()["saved"] is False
        unsigned = client.post("/api/server-token", json=token, headers=HERE)
        sign = client.post("/api/server-token/options", json=token, headers=HERE).json()["options"]
        saved = client.post(
            "/api/server-token", json={**token, "credential": device.sign(sign)}, headers=HERE
        )
        token_only = client.post("/api/chat", json=question, headers=HERE)
        assert client.get("/api/model-key").json()["saved"] is False
        unsigned_key = client.post("/api/model-key", json=model_key, headers=HERE)
        sign = client.post("/api/model-key/options", json=model_key, headers=HERE).json()["options"]
        saved_key = client.post(
            "/api/model-key", json={**model_key, "credential": device.sign(sign)}, headers=HERE
        )
        after = client.post("/api/chat", json=question, headers=HERE)
        claude = client.get("/api/claude-key").json()
        still_token = client.get("/api/server-token").json()

    assert (before.status_code, before.json()) == (502, {"detail": "net.auth"})  # nothing saved: nothing sent
    assert unsigned.json() == {"detail": "server_token.needs_passkey"}
    assert saved.json()["saved"] is True
    assert token["client_secret"] not in saved.text
    assert (token_only.status_code, token_only.json()) == (502, {"detail": "net.auth"})  # no key, no call
    assert unsigned_key.json() == {"detail": "model_key.needs_passkey"}
    assert saved_key.json()["saved"] is True
    assert model_key["key"] not in saved_key.text
    assert after.json()["answer"] == "Through the tunnel."
    assert claude["saved"] is False  # their own slots: saving one never touches another
    assert still_token["saved"] is True
    (call,) = seen  # only the call with both was sent
    assert str(call.url) == "https://llm.agentzaaheen.com/v1/chat/completions"  # the imported host routes it
    assert json.loads(call.content)["model"] == "local"  # its upstream name: the same bytes as before
    assert call.headers["CF-Access-Client-Id"] == token["client_id"]
    assert call.headers["CF-Access-Client-Secret"] == token["client_secret"]
    assert call.headers["Authorization"] == f"Bearer {model_key['key']}"


def test_sign_in_and_out_with_windows_hello_and_every_step_is_audited(
    ui: Path, laptop_url: SecretStr, capsys: pytest.CaptureFixture[str]
) -> None:
    device = SoftAuthenticator()
    app = start(ui, laptop_url, ["--enrol-passkey"], sign_in=True)
    code = capsys.readouterr().out.split("The code to type on the Customize page is ")[1].split()[0]
    with TestClient(app, base_url="http://localhost:8765") as client:
        options = client.post("/api/passkey/enrol/options", json={"code": code}, headers=HERE).json()[
            "options"
        ]
        client.post(
            "/api/passkey/enrol", json={"code": code, "credential": device.register(options)}, headers=HERE
        )
        client.cookies.clear()  # as another browser: not signed in
        refused = client.get("/api/registry")
        sign = client.post("/api/session/options", json={}, headers=HERE).json()["options"]
        bad = client.post("/api/session", json={"credential": SoftAuthenticator().sign(sign)}, headers=HERE)
        still_out = client.get("/api/registry").status_code
        sign = client.post("/api/session/options", json={}, headers=HERE).json()["options"]
        good = client.post("/api/session", json={"credential": device.sign(sign)}, headers=HERE)
        inside = client.get("/api/registry").status_code
        out = client.post("/api/session/sign-out", json={}, headers=HERE)
        after = client.get("/api/registry").status_code

    assert (refused.status_code, refused.json()) == (401, {"detail": "session.needed"})
    assert (bad.status_code, bad.json()) == (403, {"detail": "session.sign_in_failed"})
    assert still_out == 401
    assert good.json() == {"required": True, "signed_in": True}
    assert "az_session" in good.headers["set-cookie"]
    assert inside == 200
    assert out.json() == {"required": True, "signed_in": False}
    assert after == 401

    async def audited() -> list[AuditRow]:
        db = await Database.open(DatabaseSettings(dsn=laptop_url))
        try:
            return await AuditRows(db.scoped(laptop_db.LAPTOP_TENANT)).all_rows()
        finally:
            await db.close()

    steps = [(e.action, e.reason_code) for e in run(audited()) if e.action.startswith("session.")]
    assert steps == [
        ("session.sign_in", "passkey.unknown"),
        ("session.sign_in", "session.signed_in"),
        ("session.sign_out", "session.by_button"),
    ]


def test_each_chat_reads_back_its_conversation_until_new_chat_or_sign_out(
    ui: Path, laptop_url: SecretStr, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """F19 slice 3, end to end: kept sealed, read back, New chat, and a fresh start at every sign-in."""
    key_file = tmp_path / "vault.key"
    vault_key.main(["make-key"], key_file=key_file)

    def model(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "All well."}}]})

    device = SoftAuthenticator()
    argv = ["--enrol-passkey", "--vault-key", str(key_file), "--model-url", "http://127.0.0.1:8766"]
    app = start(ui, laptop_url, argv, sign_in=True, transport=httpx.MockTransport(model))
    code = capsys.readouterr().out.split("The code to type on the Customize page is ")[1].split()[0]
    question = {"model_id": LOCAL_MODEL_ID, "question": "How is everything?"}

    def turns(client: TestClient) -> list[tuple[str, str]]:
        thread = client.get("/api/chat/conversation").json()
        assert thread["kept"] is True
        return [(t["question"], t["answer"]) for t in thread["turns"]]

    with TestClient(app, base_url="http://localhost:8765") as client:
        options = client.post("/api/passkey/enrol/options", json={"code": code}, headers=HERE).json()[
            "options"
        ]
        client.post(
            "/api/passkey/enrol", json={"code": code, "credential": device.register(options)}, headers=HERE
        )
        assert turns(client) == []
        assert client.post("/api/chat", json=question, headers=HERE).json()["answer"] == "All well."
        assert turns(client) == [("How is everything?", "All well.")]
        client.post("/api/chat", json=question, headers=HERE)
        assert len(turns(client)) == 2  # the same conversation goes on
        assert client.post("/api/chat/new", json={}, headers=HERE).json() == {"ended": True}
        assert turns(client) == []
        client.post("/api/chat", json=question, headers=HERE)
        assert len(turns(client)) == 1
        client.post("/api/session/sign-out", json={}, headers=HERE)
        assert client.get("/api/chat/conversation").status_code == 401  # the words only to a signed-in page
        sign = client.post("/api/session/options", json={}, headers=HERE).json()["options"]
        client.post("/api/session", json={"credential": device.sign(sign)}, headers=HERE)
        assert turns(client) == []  # signing out ended it; the records stay

    async def ended() -> list[str | None]:
        # The Board's chat sits behind Agent Zaaheen's own workspace wall.
        url = laptop_url.get_secret_value()
        conn = await connect_as(url, laptop_db.LAPTOP_TENANT, vault_key.CLAUDE_WORKSPACE)
        try:
            rows = await conn.fetch(
                "SELECT ended_why FROM agentzaaheen.chat_conversations WHERE for_board ORDER BY started_at"
            )
        finally:
            await conn.close()
        return [r["ended_why"] for r in rows]

    assert run(ended()) == ["new_chat", "signed_out"]


def test_the_model_remembers_the_conversation_from_the_sealed_records(
    ui: Path, laptop_url: SecretStr, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """F19 slice 4, end to end: a follow-up reaches the model with the exchange before; New chat forgets."""
    key_file = tmp_path / "vault.key"
    vault_key.main(["make-key"], key_file=key_file)
    sent: list[list[dict[str, str]]] = []

    def model(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["messages"])
        return httpx.Response(200, json={"choices": [{"message": {"content": f"Answer {len(sent)}."}}]})

    device = SoftAuthenticator()
    argv = ["--enrol-passkey", "--vault-key", str(key_file), "--model-url", "http://127.0.0.1:8766"]
    app = start(ui, laptop_url, argv, sign_in=True, transport=httpx.MockTransport(model))
    code = capsys.readouterr().out.split("The code to type on the Customize page is ")[1].split()[0]

    def asked(client: TestClient, words: str) -> None:
        body = {"model_id": LOCAL_MODEL_ID, "question": words}
        assert client.post("/api/chat", json=body, headers=HERE).status_code == 200

    with TestClient(app, base_url="http://localhost:8765") as client:
        options = client.post("/api/passkey/enrol/options", json={"code": code}, headers=HERE).json()[
            "options"
        ]
        client.post(
            "/api/passkey/enrol", json={"code": code, "credential": device.register(options)}, headers=HERE
        )
        asked(client, "How is revenue?")
        asked(client, "And last week?")
        client.post("/api/chat/new", json={}, headers=HERE)
        asked(client, "Start again")

    first, follow_up, fresh = (m[3:] for m in sent)  # after the rules, the facts and the model's "noted"
    assert all(m[2] == {"role": "assistant", "content": FACTS_NOTED} for m in sent)
    assert len(first) == 1
    assert follow_up[:2] == [
        {"role": "user", "content": "Question: How is revenue?"},
        {"role": "assistant", "content": "Answer 1."},
    ]
    assert follow_up[2]["content"].endswith("Question: And last week?")
    assert len(fresh) == 1  # New chat: nothing remembered
    assert lines(capsys, "chat_remembered")[0]["entries"] == 1


def ask_after_switching_off(client: TestClient) -> str:
    client.post("/api/registry/switch-off", json=SKILL, headers=HERE)
    (request,) = client.post("/api/registry/requests", json=SKILL, headers=HERE).json()["requests"]
    return str(request["id"])


def test_a_database_that_fails_at_start_is_explained(ui: Path, capsys: pytest.CaptureFixture[str]) -> None:
    async def broken() -> SecretStr:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    assert dashboard.main(["--switches"], static_dir=ui, serve=lambda *_: None, prepare=broken) == 1
    assert "the laptop database could not be used (store.unavailable)" in capsys.readouterr().out


def test_enrol_passkey_needs_switches(ui: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert dashboard.main(["--enrol-passkey"], static_dir=ui, serve=lambda *_: None) == 1
    assert "--recover-owner needs --switches" in capsys.readouterr().out  # its new name


def test_uptime_switched_off_checks_nothing_at_the_next_start(
    ui: Path, laptop_url: SecretStr, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    listed = tmp_path / "uptime.yaml"
    listed.write_text('eva:\n  - {url: "https://site.example/health"}\n', encoding="utf-8")
    with TestClient(start(ui, laptop_url), base_url="http://127.0.0.1") as client:
        uptime = {"kind": "connector", "id": "uptime"}
        assert client.post("/api/registry/switch-off", json=uptime, headers=OURS).status_code == 200
    capsys.readouterr()

    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"an address was checked although uptime is off: {request.url}")

    start(ui, laptop_url, ["--uptime", str(listed)], transport=httpx.MockTransport(refuse))
    assert "uptime is switched off on the Customize page, so it was not read." in capsys.readouterr().out


def test_supabase_switched_off_reads_nothing_at_the_next_start(
    ui: Path, laptop_url: SecretStr, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    listed = tmp_path / "supabase.yaml"
    listed.write_text("eva: {ref: abcdefghijklmnopqrst, token_env: SUPA_EVA}\n", encoding="utf-8")
    with TestClient(start(ui, laptop_url), base_url="http://127.0.0.1") as client:
        supabase = {"kind": "connector", "id": "supabase"}
        assert client.post("/api/registry/switch-off", json=supabase, headers=OURS).status_code == 200
    capsys.readouterr()

    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Supabase was read although switched off: {request.url}")

    start(
        ui,
        laptop_url,
        ["--supabase", str(listed)],
        environ={"SUPA_EVA": "sbp_" + "f" * 40},
        transport=httpx.MockTransport(refuse),
    )
    assert "supabase is switched off on the Customize page, so it was not read." in capsys.readouterr().out


NOW = datetime(2026, 10, 24, 9, 0, tzinfo=UTC)


# ---------------------------------------------------------------- Board inspection (ADR-039, amended 24 Oct)


LAPTOP = WorkspaceDirectory(sample_install.LAPTOP_WORKSPACES)


def _switches(url: SecretStr) -> dashboard_switches.LaptopSwitches:
    return dashboard_switches.LaptopSwitches(
        url,
        dashboard.load_plugins([]),
        lambda: {},
        lambda: NOW,
        site=Site(origin="http://localhost:8765"),
    )


def test_a_board_inspection_is_written_to_the_audit_log(laptop_url: SecretStr) -> None:
    eva = next(w for w in sample_install.LAPTOP_WORKSPACES if w.slug == "eva")

    async def body() -> list[AuditRow]:
        switches = _switches(laptop_url)
        try:
            await switches.recorder(LAPTOP)("eva", "failed_build_log", "eva")
        finally:
            await switches.close()
        db = await Database.open(DatabaseSettings(dsn=laptop_url))
        try:
            return await AuditRows(db.scoped(laptop_db.LAPTOP_TENANT)).all_rows()
        finally:
            await db.close()

    looks = [e for e in run(body()) if e.action == "board.inspection"]
    assert len(looks) == 1
    assert (looks[0].project_id, looks[0].target_ref) == (eva.workspace_id, "failed_build_log:eva")
    assert looks[0].details == {"workspace": "eva", "tool": "failed_build_log"}


def test_a_look_at_an_unknown_workspace_raises_and_writes_nothing(laptop_url: SecretStr) -> None:
    async def body() -> None:
        switches = _switches(laptop_url)
        try:
            await switches.recorder(LAPTOP)("nope", "failed_build_log", "nope")
        finally:
            await switches.close()

    with pytest.raises(KeyError):
        run(body())


def test_the_agents_tab_and_removal_reach_the_laptop_database(laptop_url: SecretStr) -> None:
    eva = next(w for w in sample_install.LAPTOP_WORKSPACES if w.slug == "eva")
    on = SwitchIn(enabled=True, cap_minor=500)

    async def body() -> list[object]:
        switches = _switches(laptop_url)
        try:
            agents = [
                switches.roles(),
                (await switches.view(eva)).agents,
                (await dashboard_switches.LaptopAgentStates(switches).view(eva.workspace_id)).agents,  # chat
                await switches.give(eva, "monitoring"),  # the library here is empty
                await switches.set_agent(eva, uuid4(), on, None),
                await switches.update_role(eva, uuid4(), "0" * 64, None),
                await switches.set_workspace(eva, on, None),
            ]
            with pytest.raises(PasskeyError) as caught:  # no passkey set up yet
                await switches.options("step:workspace:x:archive")
            removal = [
                len(await switches.active()),
                await switches.archived(),
                (await switches.archive(eva, None)).verdict,
                await switches.restore(eva, None),
                await switches.erase(eva, None),
            ]
        finally:
            await switches.close()
        return [*agents, caught.value.code, *removal]

    assert run(body()) == [
        (),
        (),
        (),
        AgentVerdict.UNKNOWN_ROLE,
        AgentVerdict.UNKNOWN_AGENT,
        AgentVerdict.UNKNOWN_AGENT,
        AgentVerdict.NEEDS_PASSKEY,
        "registry.no_passkey",
        len(sample_install.LAPTOP_WORKSPACES),
        [],
        LifecycleVerdict.NEEDS_PASSKEY,
        LifecycleVerdict.NEEDS_PASSKEY,
        LifecycleVerdict.NEEDS_PASSKEY,
    ]


def test_the_daily_summaries_reach_the_laptop_database(
    ui: Path, laptop_url: SecretStr, capsys: pytest.CaptureFixture[str]
) -> None:
    early = datetime(2026, 10, 25, 0, 0, tzinfo=UTC)  # 04:00 in Dubai: nothing is due yet
    # --demo: sample cards are hidden by default (F21), and this test is about how they are left out.
    with TestClient(
        start(ui, laptop_url, ["--demo"], clock=lambda: early), base_url="http://127.0.0.1"
    ) as client:
        assert client.get("/api/summaries").json() == {"connected": True, "workspaces": {}}
        made = client.post("/api/summaries/make", json={}, headers=OURS)
        assert made.json() == {"made": len(sample_install.LAPTOP_WORKSPACES), "failed": 0}
        lines = client.get("/api/summaries").json()["workspaces"]
        assert set(lines) == {w.slug for w in sample_install.LAPTOP_WORKSPACES}
        (day,) = client.get("/api/workspaces/eva/summaries").json()["days"]
        assert day["summary"]["sample_left_out"]  # sample cards are named, never counted
        assert client.get("/api/briefings").json() == {"connected": True, "briefings": []}
        # The date picker (V1 review 4): today's day is listed, and a day with none says so.
        days = client.get("/api/workspaces/eva/summaries/days").json()
        assert (days["today"], days["days"]) == ("2026-10-25", ["2026-10-25"])
        assert client.get("/api/summaries/days").json()["days"] == ["2026-10-25"]
        assert client.get("/api/workspaces/eva/summaries/day/2026-10-24").json()["summary"] is None
        assert client.get("/api/briefings/days").json()["days"] == []
        # The timeline (V1 review 5): kept in the laptop database, nothing changed yet.
        activity = client.get("/api/activity").json()
        assert activity == {"connected": True, "day": "2026-10-25", "workspaces": {}}
        assert client.get("/api/workspaces/eva/activity").json()["changes"] == []
    said = capsys.readouterr().out
    assert "no ntfy topic, so the morning briefing is kept on the dashboard only" in said
    assert "daily summaries and the briefing at the times saved in Customize, Settings (Asia/Dubai" in said


def test_an_unknown_briefing_zone_is_refused(ui: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert dashboard.main(["--briefing-zone", "Mars/Olympus"], static_dir=ui, serve=lambda *_: None) == 1
    assert "'Mars/Olympus' is not a time zone Agent Zaaheen knows" in capsys.readouterr().out


def test_the_key_list_reaches_the_morning_briefing(ui: Path, laptop_url: SecretStr, tmp_path: Path) -> None:
    at = datetime(2026, 12, 30, 3, 5, tzinfo=UTC)  # 07:05 in Dubai: the briefing is due
    keys = tmp_path / "keys.yaml"
    keys.write_text(
        "- {name: Claude key, where: laptop vault, expires: 2027-01-02, renew: make a new one}\n"
        "- {name: Paddle, where: laptop, expires: 2027-01-16, renew: make a new one}\n",
        encoding="utf-8",
    )
    app = start(ui, laptop_url, ["--keys", str(keys)], clock=lambda: at)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        found: list[dict[str, object]] = []
        for _ in range(100):  # the morning job runs in the background once the server is up
            found = client.get("/api/briefings").json()["briefings"]
            if found:
                break
            time.sleep(0.05)
    (today,) = found
    message = str(today["message"])
    assert "Key ends in 3 days (2 Jan 2027): Claude key (laptop vault). Renew: make a new one" in message
    assert "Paddle" not in message  # 17 days away


def test_a_broken_key_list_stops_the_start(
    ui: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    keys = tmp_path / "keys.yaml"
    keys.write_text("- {name: A, where: b, expires: soon, renew: c}\n", encoding="utf-8")
    assert dashboard.main(["--keys", str(keys)], static_dir=ui, serve=lambda *_: None) == 1
    assert "key 1: expires is not usable" in capsys.readouterr().out


class _NamingJob:
    """A built-in job whose one finding names a customer, as if copied from a page."""

    role_id = "scout"
    tools: frozenset[str] = frozenset()
    budget = Budget(steps=1, tokens=1, seconds=30)
    version = "a" * 64

    async def run(self, ticket: RunTicket) -> AgentResult:
        del ticket
        draft = FindingDraft(
            kind=FindingKind.INFO,
            severity=Severity.P3,
            title="A note",
            body="Grace wrote in about her invoice.",
            evidence=(Evidence(metric_id="uptime.eva"),),
            trust=Trust.TRUSTED,
            data_class=DataClass.PUBLIC,
        )
        return AgentResult(findings=(draft,))


def test_the_dashboards_runner_checks_findings_for_our_customers_names(laptop_url: SecretStr) -> None:
    eva = next(w for w in sample_install.LAPTOP_WORKSPACES if w.slug == "eva")

    async def body() -> str:
        switches = dashboard_switches.LaptopSwitches(
            laptop_url,
            dashboard.load_plugins([]),
            lambda: {},
            lambda: NOW,
            site=Site(origin="http://localhost:8765"),
            names=PRINTER,
        )
        db = await Database.open(DatabaseSettings(dsn=laptop_url))
        try:
            pairs = {(p.kind.value, p.print) for p in prints_of(["Grace"], PRINTER)}
            await NamePrints(db.scoped(laptop_db.LAPTOP_TENANT, eva.workspace_id)).add(
                pairs, key_id=PRINTER.key_id, at=NOW
            )
            report = await (await switches.runner(None)).run_system(eva.workspace_id, _NamingJob())
            async with db.scoped(laptop_db.LAPTOP_TENANT, eva.workspace_id).connection() as conn:
                return str(
                    await conn.fetchval(
                        "SELECT data_class FROM agentzaaheen.findings WHERE run_id = $1", report.run_id
                    )
                )
        finally:
            await switches.close()
            await db.close()

    assert run(body()) == "customer-pii"  # a stored customer's name: moved up to customer data


def test_an_approved_replys_leak_check_reads_the_stored_names(laptop_url: SecretStr) -> None:
    eva = next(w for w in sample_install.LAPTOP_WORKSPACES if w.slug == "eva")

    async def body() -> bool:
        switches = dashboard_switches.LaptopSwitches(
            laptop_url, dashboard.load_plugins([]), lambda: {}, lambda: NOW,
            site=Site(origin="http://localhost:8765"), names=PRINTER,
        )  # fmt: skip
        db = await Database.open(DatabaseSettings(dsn=laptop_url))
        try:
            pairs = {(p.kind.value, p.print) for p in prints_of(["Grace"], PRINTER)}
            await NamePrints(db.scoped(laptop_db.LAPTOP_TENANT, eva.workspace_id)).add(
                pairs, key_id=PRINTER.key_id, at=NOW
            )
            source = await switches.name_source()
            assert source is not None
            known = await source.known_names()
            assert known is not None  # the key is held, so the list is read (G24)
            return known.match_in("Grace wrote in.") is not None
        finally:
            await switches.close()
            await db.close()

    assert run(body()) is True  # the send's leak check (ADR-SEC-002) sees the names kept here


def test_an_uploaded_plugin_reaches_the_laptop_database(ui: Path, laptop_url: SecretStr) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(".claude-plugin/plugin.json", json.dumps({"name": "laptop-tools"}))
        archive.writestr("scripts/run.sh", "#!/bin/sh\necho hi\n")
    body = {"zip_base64": base64.b64encode(buffer.getvalue()).decode()}
    with TestClient(start(ui, laptop_url), base_url="http://127.0.0.1") as client:
        assert client.get("/api/plugins/custom").json()["available"] is True
        (listed,) = client.post("/api/plugins/custom", json=body, headers=OURS).json()["plugins"]
        assert (listed["name"], listed["status"], listed["scripts"]) == ("laptop-tools", "requested", 1)
        review = client.get("/api/plugins/custom/laptop-tools").json()
        assert [f["path"] for f in review["files"]] == [".claude-plugin/plugin.json", "scripts/run.sh"]
        removed = client.post("/api/plugins/custom/laptop-tools/remove", json={}, headers=OURS)
        assert removed.json()["plugins"] == []
        assert client.get("/api/plugins/custom/laptop-tools").status_code == 404


def test_a_plugin_skill_approved_with_windows_hello_reaches_the_chat(
    ui: Path, laptop_url: SecretStr, capsys: pytest.CaptureFixture[str]
) -> None:
    device = SoftAuthenticator()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(".claude-plugin/plugin.json", json.dumps({"name": "laptop-tools"}))
        tidy = "---\nname: tidy\ndescription: Tidy notes.\n---\nSort by date.\n"
        archive.writestr("skills/tidy/SKILL.md", tidy)
    upload = {"zip_base64": base64.b64encode(buffer.getvalue()).decode()}
    app = start(ui, laptop_url, ["--enrol-passkey"], sign_in=True)
    code = capsys.readouterr().out.split("The code to type on the Customize page is ")[1].split()[0]
    with TestClient(app, base_url="http://localhost:8765") as client:
        made = client.post("/api/passkey/enrol/options", json={"code": code}, headers=HERE).json()["options"]
        enrol = {"code": code, "credential": device.register(made)}
        client.post("/api/passkey/enrol", json=enrol, headers=HERE)
        (listed,) = client.post("/api/plugins/custom", json=upload, headers=HERE).json()["plugins"]
        body = {"fingerprint": listed["fingerprint"], "skills": ["tidy"]}
        path = "/api/plugins/custom/laptop-tools/approve"
        assert client.post(path, json=body, headers=HERE).json()["detail"] == "plugin.needs_passkey"
        sign = client.post(f"{path}/options", json=body, headers=HERE).json()["options"]
        done = client.post(path, json={**body, "credential": device.sign(sign)}, headers=HERE)
        assert done.json()["plugins"][0]["approved_skills"] == ["tidy"]

    async def chat_gets() -> list[tuple[str, str]]:
        switches = _switches(laptop_url)
        try:
            return [(s.choice, s.instructions) for s in await switches.plugin_skills()]
        finally:
            await switches.close()

    assert run(chat_gets()) == [("laptop-tools/tidy", "Sort by date.")]
    with TestClient(start(ui, laptop_url), base_url="http://127.0.0.1") as client:
        off = client.post("/api/plugins/custom/laptop-tools/off", json={}, headers=OURS)
        assert off.json()["plugins"][0]["status"] == "requested"
    assert run(chat_gets()) == []


def test_the_chairman_posts_on_a_projects_board_from_the_laptop(laptop_url: SecretStr) -> None:
    eva = next(w for w in sample_install.LAPTOP_WORKSPACES if w.slug == "eva")

    async def body() -> tuple[str, list[str]]:
        switches = _switches(laptop_url)
        try:
            board = dashboard_switches.LaptopBoard(switches)
            verdict, _ = await board.post(
                eva.workspace_id, PostIn(channel=BoardChannel.HELP, body="Who can help?")
            )
            assert await board.email_reports(eva.workspace_id) == []  # no morning report written here
            return verdict, [m.body for m in await board.newest(eva.workspace_id)]
        finally:
            await switches.close()

    verdict, bodies = run(body())
    assert verdict == "board.posted"
    assert "Who can help?" in bodies


def test_the_chain_reviews_open_behind_the_workspaces_wall(laptop_url: SecretStr) -> None:
    """ADR-049 slice d: the Board reviewer's notes and the Proposals tab's chain results (0067)."""
    eva = next(w for w in sample_install.LAPTOP_WORKSPACES if w.slug == "eva")

    async def body() -> tuple[int, int]:
        switches = _switches(laptop_url)
        try:
            kept = await (await switches.chain_reviews(eva.workspace_id)).newest()
            return len(kept), await (await switches.chain_results()).undecided(eva.workspace_id)
        finally:
            await switches.close()

    assert run(body()) == (0, 0)


async def _nothing_shared(_workspace: WorkspaceRow) -> dict[str, Shared]:
    return {}


async def _no_documents(_workspace: WorkspaceRow) -> None:
    """Neither an approved setup nor a listed document."""


def test_the_dashboards_fact_sheets_are_made_over_the_laptop_database(laptop_url: SecretStr) -> None:
    """The real wiring: every workspace gets its sheet, and a key that cannot be opened is said."""
    eva = next(w for w in sample_install.LAPTOP_WORKSPACES if w.slug == "eva")

    async def on_time() -> Schedule:
        return Schedule()

    async def body() -> dict[str, FactSheet]:
        switches = _switches(laptop_url)
        try:
            db = await switches.database()
            await Connections(db.scoped(laptop_db.LAPTOP_TENANT, eva.workspace_id)).upsert(
                "github", settings={"repo": "owner/eva"}, probe_codes=["probe.read_ok"], probed_at=NOW,
                by="user:chairman", at=NOW,
            )  # fmt: skip
            job = dashboard._fact_sheets(
                switches, SimpleNamespace(schedule=on_time), registry=dashboard.load_plugins([]),  # type: ignore[arg-type]  # only its schedule is asked
                portfolio=SamplePortfolio(NOW), directory=LAPTOP, off=frozenset(), clock=lambda: NOW,
                code=ProjectCode(GitHubKeys(), switches.repos_in_use), documents=_no_documents,
                shared=_nothing_shared,
            )  # fmt: skip
            assert job is not None
            assert await job.tick() == len(LAPTOP.all())
            found = {}
            for workspace in LAPTOP.all():
                sheet = await job.for_run(workspace)
                assert sheet is not None
                found[workspace.slug] = sheet
            return found
        finally:
            await switches.close()

    sheets = run(body())
    states = {slug: sheet.get("changes.main") for slug, sheet in sheets.items()}
    assert {slug for slug, fact in states.items() if fact and fact.state is FactState.UNKNOWN} == {"eva"}
    drafts = sheets["eva"].get("open.waiting.email-drafts-of-agents-wait-for-a-person")
    assert drafts is not None
    waiting = sheets["eva"].get("open.waiting.proposals-of-agents-wait-for-a-person-s-approval")
    assert waiting is not None
    assert waiting.says == "0 proposals of agents wait for a person's approval."
    health = sheets["eva"].get("health.all")
    assert health is not None
    assert health.state is FactState.UNKNOWN  # connected and not read: the sample's cards never count
    assert not any(fact.value for sheet in sheets.values() for fact in sheet.facts)


def test_without_a_database_there_are_no_fact_sheets() -> None:
    assert dashboard._fact_sheets(
        None, None, registry=dashboard.load_plugins([]), portfolio=SamplePortfolio(NOW), directory=LAPTOP,
        off=frozenset(), clock=lambda: NOW, shared=_nothing_shared,
        code=ProjectCode(GitHubKeys(), dict), documents=_no_documents,  # type: ignore[arg-type]  # never asked
    ) is None  # fmt: skip
