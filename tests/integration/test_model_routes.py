"""One resolver replaces the fixed model host, on a real database (ADR-046 slice 2).

- The rows slice 1 imported route every job: chat, meaning and search all use the imported host, and
  ``data_allowed`` says yes for it, as the old ``_our_server`` did.
- Once written, the rows decide even when a later start gives no ``--model-url``.
- A removed host does no job; a ``cloud`` host gets no customer data and no search words.
- The tenant wall holds: one tenant's hosts never route another's calls.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.policy import ModelRoutes, data_allowed, import_model_host, read_routes
from agentzaaheen.core.policy.model_hosts import IMPORT_LABEL
from agentzaaheen.core.store import ModelHostRows
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_dashboard_switches import laptop_url, start, ui
from tests.unit.test_log_door_lines import lines
from tools import laptop_db
from tools.dashboard_models import OUR_MODEL_HOST

__all__ = ["laptop_url", "ui"]  # fixtures used by name

TENANT = UUID("00000000-0000-4000-8000-0000000000f1")
OTHER = UUID("00000000-0000-4000-8000-0000000000f2")
NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
OUR_SERVER = f"https://{OUR_MODEL_HOST}"
LAPTOP = "http://127.0.0.1:8766"
HERE = {"X-AgentZaaheen-Request": "1"}


@pytest.fixture(autouse=True)
def _tenants(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT))
    run(add_workspaces(test_db.app_url, OTHER))


def _imported_routes(test_db: ScratchDb, tenant: UUID = TENANT, base: str = OUR_SERVER) -> Any:
    async def body() -> ModelRoutes | None:
        async with open_db(test_db.app_url) as db:
            ours = base == OUR_SERVER
            await import_model_host(db, tenant, base, private=True, search=ours, now=NOW)
            return await read_routes(db, tenant)

    return run(body())


def _raw(url: str, tenant: UUID, sql: str, *args: object) -> None:
    async def body() -> None:
        conn = await connect_as(url, tenant)
        try:
            await conn.execute(sql, *args)
        finally:
            await conn.close()

    run(body())


def test_the_imported_host_does_every_job_and_may_have_customer_data(test_db: ScratchDb) -> None:
    routes = _imported_routes(test_db)
    assert routes is not None
    assert routes.source == "rows"
    chat = routes.chat
    assert (chat.label, chat.base_url, chat.upstream_model, chat.trust) == (
        IMPORT_LABEL,
        OUR_SERVER,
        "local",
        "private",
    )
    assert routes.embed == chat
    assert routes.search == chat
    assert data_allowed(chat, "customer_data", now=NOW)  # folder passages, folder.search
    assert data_allowed(routes.search, "search_words", now=NOW)  # SearXNG


def _read(test_db: ScratchDb, tenant: UUID) -> Any:
    async def body() -> ModelRoutes | None:
        async with open_db(test_db.app_url) as db:
            return await read_routes(db, tenant)

    return run(body())


def test_one_tenant_s_hosts_never_route_another_s(test_db: ScratchDb) -> None:
    _imported_routes(test_db)
    assert _read(test_db, OTHER) is None
    theirs = _imported_routes(test_db, OTHER, LAPTOP)
    assert theirs.chat.base_url == LAPTOP
    assert _read(test_db, TENANT).chat.base_url == OUR_SERVER


def test_a_removed_host_does_no_job(test_db: ScratchDb) -> None:
    _imported_routes(test_db)
    _raw(test_db.app_url, TENANT, "UPDATE agentzaaheen.model_hosts SET removed_at = $1", NOW)
    assert _read(test_db, TENANT) is None


def test_a_cloud_host_gets_no_customer_data_and_no_search_words(test_db: ScratchDb) -> None:
    _imported_routes(test_db)
    cloud = uuid4()
    _raw(
        test_db.app_url,
        TENANT,
        "INSERT INTO agentzaaheen.model_hosts (tenant_id, host_id, label, kind, base_url, upstream_model,"
        " for_chat, for_embed, for_search, trust, auth, changed_by, changed_at, created_at)"
        " VALUES ($1, $2, 'office-cloud', 'openai_compatible', 'https://gpu.example.com', 'qwen3:8b',"
        " true, false, true, 'cloud', 'none', 'user:owner', $3, $3)",
        TENANT,
        cloud,
        NOW,
    )
    _raw(
        test_db.app_url,
        TENANT,
        "UPDATE agentzaaheen.model_assignments SET host_id = $1, changed_by = 'user:owner', changed_at = $2"
        " WHERE job IN ('level2', 'search')",
        cloud,
        NOW,
    )

    found = _read(test_db, TENANT)
    chat, search, embed = found.chat, found.search, found.embed
    assert (chat.label, chat.upstream_model, search.label) == ("office-cloud", "qwen3:8b", "office-cloud")
    assert embed.label == IMPORT_LABEL  # its own job stays where it was
    assert not data_allowed(chat, "customer_data", now=NOW)  # no folder passages, no folder.search
    assert not data_allowed(search, "search_words", now=NOW)  # no SearXNG


# --- the dashboard ------------------------------------------------------------------------------


def test_once_imported_the_rows_connect_the_chat_even_without_model_url(
    ui: Path, laptop_url: SecretStr, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []

    def laptop_model(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "From the saved host."}}]})

    start(ui, laptop_url, ["--model-url", LAPTOP])  # the first start writes the host
    capsys.readouterr()
    app = start(ui, laptop_url, transport=httpx.MockTransport(laptop_model))  # no --model-url now
    captured = capsys.readouterr()
    assert "chat connected to the model host local-gemma (private)" in captured.out
    (line,) = _events(captured.err, "model_hosts_resolved")
    assert (line["model"], line["host"], line["kind"]) == (IMPORT_LABEL, "127.0.0.1", "private")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        answered = client.post("/api/chat", json={"model_id": IMPORT_LABEL, "question": "hi"}, headers=HERE)
    assert answered.json()["answer"] == "From the saved host."
    assert str(seen[0].url) == f"{LAPTOP}/v1/chat/completions"
    assert json.loads(seen[0].content)["model"] == "local"


def test_a_later_model_url_naming_another_address_is_said_and_not_used(
    ui: Path, laptop_url: SecretStr, capsys: pytest.CaptureFixture[str]
) -> None:
    start(ui, laptop_url, ["--model-url", LAPTOP])
    capsys.readouterr()
    start(ui, laptop_url, ["--model-url", OUR_SERVER])
    (line,) = lines(capsys, "model_url_ignored")
    assert (line["host"], line["model"]) == (OUR_MODEL_HOST, IMPORT_LABEL)

    async def hosts() -> int:
        async with open_db(laptop_url.get_secret_value()) as db:
            return len(await ModelHostRows(db.scoped(laptop_db.LAPTOP_TENANT)).hosts())

    assert run(hosts()) == 1  # the flag only ever writes the first host


def _events(err: str, event: str) -> list[dict[str, object]]:
    """The JSON log lines for ``event`` in already-read stderr."""
    found = [json.loads(raw) for raw in err.splitlines() if raw.startswith("{")]
    return [line for line in found if line.get("event") == event]
