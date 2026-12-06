"""One resolver replaces the fixed model host, and one rule says where customer data may go (ADR-046 slice 2).

Parity is the point of this slice:

- with the row slice 1 imported for our server (``local-gemma``, private, untested), every call goes to
  the same address with the same headers and the same ``"model": "local"``, and every gate says what it
  said before (folder passages, ``folder.search`` and SearXNG on);
- with no rows (or no database) and ``--model-url``, the routes are exactly what the flag meant;
- with a ``cloud`` host, folder passages, ``folder.search`` and SearXNG are all refused.

No database here (it is faked); the real one is in ``tests/integration/test_model_routes.py``.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.policy import ModelHost, ModelRoutes, data_allowed, first_host, resolve
from agentzaaheen.core.policy.model_hosts import ACCESS_REF, IMPORT_LABEL, KEY_REF
from agentzaaheen.core.policy.model_routes import NO_ROUTES, PASSED, STALE_AFTER, from_model_url, read_routes
from agentzaaheen.core.sdk import SourceError
from agentzaaheen.core.store import (
    Database,
    ModelHostRow,
    ModelHostRows,
    ModelJob,
    StoreError,
    StoreErrorCode,
)
from tests.unit.test_log_door_lines import lines
from tools import dashboard, dashboard_models
from tools.dashboard_models import (
    OUR_MODEL_HOST,
    flag_routes,
    model_client,
    model_reach,
    resolve_model_hosts,
)

NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
TENANT = uuid4()
PRETEND_DB = SecretStr("postgresql://pretend@127.0.0.1:1/none")
OUR_SERVER = f"https://{OUR_MODEL_HOST}"
LAPTOP = "http://127.0.0.1:8766"
FAKE_ID = "0" * 32 + ".access"  # built here, never a real token
FAKE_SECRET = "f" * 64
FAKE_KEY = "a1" * 32
FAKE_OWN_KEY = "own-key-" + "b2" * 12  # a host's own key and token (ADR-046 slice 4), built here
FAKE_OWN_ID = "1" * 32 + ".access"
FAKE_OWN_TOKEN = FAKE_OWN_ID + "\n" + "e" * 64
ALL_JOBS: tuple[ModelJob, ...] = ("level2", "level2b", "embed", "search")


def _imported(base: str = OUR_SERVER, **over: Any) -> ModelHostRow:
    """The row slice 1's importer writes for ``base`` (our server: private, searches, both slots)."""
    ours = base == OUR_SERVER
    row, _ = first_host(base, private=ours or base == LAPTOP, search=ours, now=NOW)
    return replace(row, **over)


def _routes(row: ModelHostRow, jobs: tuple[ModelJob, ...] = ALL_JOBS) -> ModelRoutes:
    routes = resolve([row], dict.fromkeys(jobs, row.host_id))
    assert routes is not None
    return routes


class Switches:
    """The two slots the laptop opens today, with fake values, counting each opening."""

    def __init__(self) -> None:
        self.opened: list[str] = []

    async def server_token(self) -> SimpleNamespace:
        self.opened.append("token")
        return SimpleNamespace(client_id=FAKE_ID, client_secret=SecretStr(FAKE_SECRET))

    async def model_key(self) -> SecretStr:
        self.opened.append("key")
        return SecretStr(FAKE_KEY)

    async def model_host_secret(self, host_id: UUID, name: str) -> SecretStr:
        """A host's own slot (added on the Models page, ADR-046 slice 4), with made-up values."""
        self.opened.append(f"{name}:{host_id}")
        return SecretStr(FAKE_OWN_TOKEN if name == "access_token" else FAKE_OWN_KEY)


def _chat_once(host: ModelHost, switches: Any) -> httpx.Request:
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    async def body() -> None:
        client = model_client(host, switches, timeout_s=5.0, transport=httpx.MockTransport(server))
        async with client:
            assert await client.chat([{"role": "user", "content": "hi"}], max_tokens=5, temperature=0) == "ok"

    asyncio.run(body())
    (request,) = seen
    return request


# --- parity: the imported row ---------------------------------------------------------------------


def test_with_the_imported_row_every_call_is_what_it_was_before() -> None:
    routes = _routes(_imported())
    assert routes.source == "rows"
    host = routes.chat
    assert host is not None
    assert (routes.embed, routes.search) == (host, host)
    assert (host.label, host.base_url, host.upstream_model) == (IMPORT_LABEL, OUR_SERVER, "local")
    switches = Switches()
    request = _chat_once(host, switches)
    assert str(request.url) == f"{OUR_SERVER}/v1/chat/completions"
    assert json.loads(request.content)["model"] == "local"  # the same bytes on the wire
    assert request.headers["CF-Access-Client-Id"] == FAKE_ID
    assert request.headers["CF-Access-Client-Secret"] == FAKE_SECRET
    assert request.headers["Authorization"] == f"Bearer {FAKE_KEY}"
    assert switches.opened == ["token", "key"]  # opened for this one call


def test_with_the_imported_row_every_gate_says_what_it_said_before() -> None:
    routes = _routes(_imported())
    assert data_allowed(routes.chat, "customer_data", now=NOW)  # folder passages and folder.search
    assert data_allowed(routes.search, "search_words", now=NOW)  # SearXNG
    assert routes.chat == flag_routes(OUR_SERVER, lambda: NOW).chat  # the rows and the flag: the same host


def test_rows_and_flag_give_the_same_host_for_our_server_and_the_laptop() -> None:
    for base in (OUR_SERVER, LAPTOP):
        from_rows = _routes(_imported(base), ("level2", "level2b", "embed")).chat
        from_flag = flag_routes(base, lambda: NOW).chat
        assert from_rows == from_flag  # host_id is not compared


# --- parity: no rows, only --model-url ------------------------------------------------------------


@pytest.mark.parametrize(
    ("model_url", "passages", "search"),
    [
        (OUR_SERVER, True, True),
        (LAPTOP, True, False),  # the laptop's own model is private by nature; it does not search
        ("https://models.example.com", False, False),
        (f"{OUR_SERVER}/v1", False, False),  # refused by the client: no chat, nothing else
    ],
)
def test_with_no_rows_the_flag_means_what_it_meant(model_url: str, passages: bool, search: bool) -> None:
    routes = flag_routes(model_url, lambda: NOW)
    assert routes.source == "model_url"
    assert data_allowed(routes.chat, "customer_data", now=NOW) is passages
    assert (routes.search is not None) is search
    assert data_allowed(routes.search, "search_words", now=NOW) is search


def test_with_no_flag_and_no_rows_there_is_no_model() -> None:
    assert flag_routes(None, lambda: NOW) is NO_ROUTES
    assert flag_routes("", lambda: NOW) is NO_ROUTES
    assert NO_ROUTES.chat is NO_ROUTES.embed is NO_ROUTES.search is None
    assert not data_allowed(None, "customer_data", now=NOW)


def test_a_refused_address_is_kept_as_given_so_the_chat_still_says_why() -> None:
    host = flag_routes("https://models.example.com/v1", lambda: NOW).chat
    assert host is not None
    assert (host.base_url, host.trust) == ("https://models.example.com/v1", "cloud")
    with pytest.raises(NetError) as caught:
        model_client(host, None, timeout_s=5.0, transport=None)
    assert caught.value.net_code is NetErrorCode.BLOCKED


def test_our_server_without_a_database_sends_no_slot() -> None:
    host = flag_routes(OUR_SERVER, lambda: NOW).chat
    assert host is not None
    request = _chat_once(host, None)
    assert "CF-Access-Client-Id" not in request.headers
    assert "Authorization" not in request.headers


# --- a cloud host ---------------------------------------------------------------------------------


def test_with_a_cloud_host_passages_folder_search_and_searxng_are_refused() -> None:
    routes = _routes(_imported(trust="cloud"))
    assert not data_allowed(routes.chat, "customer_data", now=NOW)
    assert not data_allowed(routes.search, "search_words", now=NOW)
    request = _chat_once(routes.chat, Switches())  # type: ignore[arg-type]  # the chat itself still works
    assert json.loads(request.content)["model"] == "local"


@pytest.mark.parametrize("kind", ["anthropic", "openai_cloud"])
def test_a_cloud_door_is_never_private_even_if_a_row_said_so(kind: str) -> None:
    host = _routes(_imported(kind=kind)).chat
    assert not data_allowed(host, "customer_data", now=NOW)


# --- data_allowed fails closed -------------------------------------------------------------------


def test_a_private_host_nobody_imported_needs_a_passed_test() -> None:
    signed = _imported(changed_by="user:owner", step_up_at=NOW)
    assert not data_allowed(_routes(signed).chat, "customer_data", now=NOW)  # untested
    tested = replace(signed, verdict=PASSED, tested_at=NOW - timedelta(days=1))
    assert data_allowed(_routes(tested).chat, "customer_data", now=NOW)


def test_an_imported_host_that_someone_signed_is_no_longer_the_untested_exception() -> None:
    assert not data_allowed(_routes(_imported(step_up_at=NOW)).chat, "customer_data", now=NOW)


@pytest.mark.parametrize(
    ("verdict", "age", "allowed"),
    [
        (PASSED, timedelta(0), True),
        (PASSED, STALE_AFTER, True),
        (PASSED, STALE_AFTER + timedelta(seconds=1), False),  # stale
        ("model_host.refused", timedelta(0), False),  # failed
        ("model_host.drifted", timedelta(hours=1), False),
    ],
)
def test_a_test_counts_only_when_it_passed_within_seven_days(
    verdict: str, age: timedelta, allowed: bool
) -> None:
    row = _imported(verdict=verdict, tested_at=NOW - age)
    assert data_allowed(_routes(row).chat, "customer_data", now=NOW) is allowed
    assert data_allowed(_routes(row).search, "search_words", now=NOW) is allowed


def test_a_verdict_without_a_time_is_not_trusted() -> None:
    row = _imported(verdict=PASSED)  # the database never allows this; the rule must not rely on that
    assert not data_allowed(_routes(row).chat, "customer_data", now=NOW)


# --- the resolver -------------------------------------------------------------------------------


def test_a_removed_host_does_no_job_and_no_live_host_means_none() -> None:
    row = _imported(removed_at=NOW)
    assert resolve([row], dict.fromkeys(ALL_JOBS, row.host_id)) is None
    assert resolve([], {}) is None
    assert resolve([_imported()], {}) is None  # a host that does no job


def test_each_job_gets_its_own_host() -> None:
    chat = _imported()
    embed = replace(_imported(LAPTOP), host_id=uuid4(), label="embed-box", upstream_model="embeddinggemma")
    routes = resolve([chat, embed], {"level2": chat.host_id, "embed": embed.host_id})
    assert routes is not None
    assert routes.chat is not None
    assert routes.embed is not None
    assert (routes.chat.label, routes.embed.label, routes.search) == (IMPORT_LABEL, "embed-box", None)
    assert routes.host_for("level3") is None
    assert routes.embed.host == "127.0.0.1"


def test_read_routes_asks_the_tenant_s_own_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    row = _imported()

    async def hosts(_self: object) -> list[ModelHostRow]:
        return [row]

    async def assignments(_self: object) -> dict[ModelJob, UUID]:
        return dict.fromkeys(ALL_JOBS, row.host_id)

    monkeypatch.setattr(ModelHostRows, "hosts", hosts)
    monkeypatch.setattr(ModelHostRows, "assignments", assignments)
    db = SimpleNamespace(scoped=lambda tenant: SimpleNamespace(tenant_id=tenant))
    routes = asyncio.run(read_routes(db, TENANT))  # type: ignore[arg-type]  # a stand-in
    assert routes is not None
    assert routes.chat is not None
    assert routes.chat.host_id == row.host_id


def test_from_model_url_is_the_importer_s_row() -> None:
    routes = from_model_url(OUR_SERVER, private=True, search=True, now=NOW)
    host = routes.chat
    assert host is not None
    assert (host.imported, host.key_ref, host.access_ref) == (True, KEY_REF, ACCESS_REF)
    assert set(routes.by_job) == set(ALL_JOBS)


# --- the wiring at start --------------------------------------------------------------------------


def _fake_db(monkeypatch: pytest.MonkeyPatch, found: ModelRoutes | Exception | None) -> list[str]:
    closed: list[str] = []

    async def fake_open(_settings: object) -> SimpleNamespace:
        if isinstance(found, Exception):
            raise found

        async def close() -> None:
            closed.append("closed")

        return SimpleNamespace(close=close)

    async def fake_read(_db: object, tenant: UUID) -> ModelRoutes | None:
        assert tenant == TENANT
        return None if isinstance(found, Exception) else found

    monkeypatch.setattr(Database, "open", fake_open)
    monkeypatch.setattr(dashboard_models, "read_routes", fake_read)
    return closed


def test_without_a_database_the_flag_decides(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_db(monkeypatch, AssertionError("never opened"))
    assert resolve_model_hosts(None, TENANT, OUR_SERVER, clock=lambda: NOW) == flag_routes(
        OUR_SERVER, lambda: NOW
    )


def test_the_rows_decide_and_say_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    routes = _routes(_imported())
    closed = _fake_db(monkeypatch, routes)
    assert resolve_model_hosts(PRETEND_DB, TENANT, OUR_SERVER, clock=lambda: NOW) is routes
    assert closed == ["closed"]
    err = capsys.readouterr().err
    assert _events(err, "model_url_ignored") == []  # the flag names the same host
    (line,) = _events(err, "model_hosts_resolved")
    assert (line["model"], line["host"], line["kind"]) == (IMPORT_LABEL, OUR_MODEL_HOST, "private")
    assert line["what"].startswith("The chat uses the model host local-gemma")  # plain words, what and why
    assert line["why"]


def _events(err: str, event: str) -> list[dict[str, Any]]:
    """The JSON log lines for ``event`` in already-read stderr."""
    found = [json.loads(raw) for raw in err.splitlines() if raw.startswith("{")]
    return [line for line in found if line.get("event") == event]


def test_a_flag_naming_another_address_is_said_and_not_used(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    routes = _routes(_imported())
    _fake_db(monkeypatch, routes)
    assert resolve_model_hosts(PRETEND_DB, TENANT, LAPTOP, clock=lambda: NOW) is routes
    (line,) = lines(capsys, "model_url_ignored")
    assert (line["host"], line["model"]) == ("127.0.0.1", IMPORT_LABEL)


def test_rows_with_no_chat_host_still_decide(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    routes = _routes(_imported(), ("embed",))
    _fake_db(monkeypatch, routes)
    assert resolve_model_hosts(PRETEND_DB, TENANT, None, clock=lambda: NOW) is routes
    (line,) = lines(capsys, "model_hosts_resolved")
    assert (line["model"], line["host"], line["kind"]) == ("none", "", "none")


def test_no_rows_falls_back_to_the_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_db(monkeypatch, None)
    assert resolve_model_hosts(PRETEND_DB, TENANT, LAPTOP, clock=lambda: NOW) == flag_routes(
        LAPTOP, lambda: NOW
    )


def test_a_database_that_cannot_be_read_falls_back_to_the_flag_and_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_db(monkeypatch, StoreError(StoreErrorCode.UNAVAILABLE, "down"))
    assert resolve_model_hosts(PRETEND_DB, TENANT, OUR_SERVER, clock=lambda: NOW) == flag_routes(
        OUR_SERVER, lambda: NOW
    )
    (line,) = lines(capsys, "model_hosts_unreadable")
    assert line["code"] == "store.unavailable"
    assert "pretend" not in str(line)


# --- how a call reaches a host ---------------------------------------------------------------------


def test_slots_come_from_the_row_and_plain_http_carries_none() -> None:
    switches = Switches()
    laptop = flag_routes(LAPTOP, lambda: NOW).chat
    assert laptop is not None
    assert model_reach(laptop, switches) == (frozenset(), None, None)
    no_slots = _routes(_imported(auth="none", key_ref=None, access_ref=None)).chat
    assert no_slots is not None
    assert model_reach(no_slots, switches) == (frozenset({OUR_MODEL_HOST}), None, None)
    key_only = _routes(_imported(auth="bearer", access_ref=None)).chat
    assert key_only is not None
    hosts, access, key = model_reach(key_only, switches)
    assert (hosts, access, key) == (frozenset({OUR_MODEL_HOST}), None, switches.model_key)


def test_a_slot_this_laptop_cannot_open_yet_stops_each_call_before_anything_is_sent() -> None:
    row = _imported(key_ref="model:office/api_key", access_ref="model:office/access_secret")
    host = _routes(row).chat
    assert host is not None
    _, access, key = model_reach(host, Switches())
    assert access is not None
    assert key is not None
    for source in (access, key):
        with pytest.raises(SourceError):
            asyncio.run(source())  # type: ignore[arg-type]
    seen: list[httpx.Request] = []
    laptop: Any = Switches()

    def server(request: httpx.Request) -> httpx.Response:  # pragma: no cover  # nothing may be sent
        seen.append(request)
        return httpx.Response(200)

    async def body() -> None:
        client = model_client(host, laptop, timeout_s=5.0, transport=httpx.MockTransport(server))
        async with client:
            await client.chat([{"role": "user", "content": "hi"}], max_tokens=5, temperature=0)

    with pytest.raises(NetError) as caught:
        asyncio.run(body())
    assert caught.value.net_code is NetErrorCode.AUTH
    assert seen == []


def test_an_imported_host_at_another_https_address_is_still_refused() -> None:
    """Only a host the tenant added on the Models page (slice 4) is reached by its own name."""
    host = _routes(_imported(base_url="https://gpu.example.com", upstream_model="qwen3:8b")).chat
    assert host is not None
    with pytest.raises(NetError) as caught:
        model_client(host, Switches(), timeout_s=5.0, transport=None)
    assert caught.value.net_code is NetErrorCode.BLOCKED
    added = replace(host, imported=False)
    model_client(added, Switches(), timeout_s=5.0, transport=None)  # built: its own name is allowed


def test_the_upstream_name_is_sent_and_the_label_is_what_records_name(
    ui: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    named = _routes(_imported(LAPTOP, label="office-gpu", upstream_model="qwen3:8b"), ("level2",))
    monkeypatch.setattr(dashboard, "resolve_model_hosts", lambda *_a, **_k: named)
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    apps: list[FastAPI] = []
    code = dashboard.main(
        [], static_dir=ui, serve=lambda app, _h, _p: apps.append(app), transport=httpx.MockTransport(server)
    )
    assert code == 0  # no --model-url: the saved host connects the chat
    assert "chat connected to your private model host" in capsys.readouterr().out
    client = TestClient(apps[0], base_url="http://127.0.0.1")
    response = client.post(
        "/api/chat",
        json={"model_id": "office-gpu", "question": "hi"},
        headers={"X-AgentZaaheen-Request": "1"},
    )
    assert response.status_code == 200
    assert json.loads(seen[0].content)["model"] == "qwen3:8b"


def test_a_cloud_chat_host_is_named_as_one_at_start(
    ui: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cloud = _routes(_imported(trust="cloud"))
    monkeypatch.setattr(dashboard, "resolve_model_hosts", lambda *_a, **_k: cloud)
    apps: list[FastAPI] = []
    assert dashboard.main([], static_dir=ui, serve=lambda app, _h, _p: apps.append(app)) == 0
    assert "chat connected to a model host that gets no customer data" in capsys.readouterr().out


@pytest.fixture
def ui(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    return tmp_path
