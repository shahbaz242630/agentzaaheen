import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.policy.model_hosts import IMPORT_LABEL
from agentzaaheen.core.store import WorkspaceRow
from tests.fixtures import paddle_world as world
from tools import dashboard, dashboard_knowledge, dashboard_sources
from tools.dashboard_models import LiveGate, flag_routes, model_reach

NOW = world.NOW


@pytest.fixture
def ui(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    return tmp_path


def test_serves_on_the_laptop_only(ui: Path, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[tuple[str, int]] = []

    def fake_serve(app: FastAPI, host: str, port: int) -> None:
        calls.append((host, port))

    assert dashboard.main([], static_dir=ui, serve=fake_serve) == 0
    assert calls == [("127.0.0.1", 8765)]  # listens on this laptop only
    assert "open http://localhost:8765" in capsys.readouterr().out  # passkeys need a name, not an IP


def test_takes_another_port(ui: Path) -> None:
    calls: list[int] = []
    assert dashboard.main(["--port", "9000"], static_dir=ui, serve=lambda _a, _h, p: calls.append(p)) == 0
    assert calls == [9000]


@pytest.mark.parametrize("port", ["80", "70000"])
def test_refuses_odd_ports(ui: Path, port: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert dashboard.main(["--port", port], static_dir=ui, serve=lambda *_: None) == 1
    assert "1024 and 65535" in capsys.readouterr().out


def test_says_how_to_build_the_ui_when_missing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert dashboard.main([], static_dir=tmp_path, serve=lambda *_: None) == 1
    assert "npm run build" in capsys.readouterr().out


def test_has_no_host_option() -> None:
    with pytest.raises(SystemExit):
        dashboard.main(["--host", "0.0.0.0"], serve=lambda *_: None)  # noqa: S104


def test_inside_the_bundles_container_it_listens_on_the_containers_addresses(ui: Path) -> None:
    calls: list[str] = []
    assert dashboard.main(["--listen-all"], static_dir=ui, serve=lambda _a, h, _p: calls.append(h)) == 0
    assert calls == ["0.0.0.0"]  # noqa: S104  # the bundle publishes the port on the host's 127.0.0.1 only


def test_the_gateway_reaches_the_first_passkey_only_with_listen_all(
    ui: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    apps: list[FastAPI] = []
    argv = ["--listen-all", "--local-peer", "172.18.0.1"]
    assert dashboard.main(argv, static_dir=ui, serve=lambda a, _h, _p: apps.append(a)) == 0
    assert len(apps) == 1
    assert dashboard.main(["--local-peer", "172.18.0.1"], static_dir=ui, serve=lambda *_: None) == 1
    assert "--local-peer only goes with --listen-all" in capsys.readouterr().out


@pytest.mark.parametrize("peer", ["8.8.8.8", "127.0.0.1", "0.0.0.0", "gateway"])  # noqa: S104
def test_a_local_peer_must_be_one_private_address(ui: Path, peer: str) -> None:
    with pytest.raises(SystemExit):
        dashboard.main(["--listen-all", "--local-peer", peer], static_dir=ui, serve=lambda *_: None)


def test_the_ui_contract_fixture_matches_the_api() -> None:
    # The UI's tests check this file against its zod shapes, so both sides agree.
    on_disk = dashboard.CONTRACT_FIXTURE.read_text(encoding="utf-8")
    assert on_disk == dashboard.contract_sample(), "run: uv run python -m tools.dashboard --export-contract"


def test_exports_the_contract_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "apps" / "dashboard" / "src" / "contract" / "sample.json"
    monkeypatch.setattr(dashboard, "UI_ROOT", tmp_path / "apps" / "dashboard")
    monkeypatch.setattr(dashboard, "CONTRACT_FIXTURE", target)
    assert dashboard.main(["--export-contract"], serve=lambda *_: None) == 0
    assert target.read_text(encoding="utf-8") == dashboard.contract_sample()


# --- live Paddle mode (a pretend Paddle; no real request is ever made) ---

FAKE_KEY = "pdl_live_apikey_" + "q" * 20  # built here, never a real key


class Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


def _live(
    ui: Path, transport: httpx.AsyncBaseTransport, environ: dict[str, str], clock: Clock
) -> tuple[int, list[FastAPI]]:
    apps: list[FastAPI] = []
    code = dashboard.main(
        ["--paddle-key-env", "K"],
        static_dir=ui,
        serve=lambda app, _h, _p: apps.append(app),
        environ=environ,
        transport=transport,
        clock=clock,
    )
    return code, apps


def _paddle_card(app: FastAPI) -> dict[str, object]:
    detail = TestClient(app, base_url="http://127.0.0.1").get("/api/workspaces/zaaheen").json()
    return next(card for card in detail["cards"] if card["id"] == "paddle")


def test_live_mode_shows_real_paddle_numbers_and_never_the_key(
    ui: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paddle = world.PaddleWorld()
    clock = Clock(world.NOW + timedelta(minutes=1))
    code, apps = _live(ui, httpx.MockTransport(paddle.serve), {"K": FAKE_KEY}, clock)
    assert code == 0
    out = capsys.readouterr().out
    assert "read 7 subscriptions, 5 payment attempts and 4 refunds" in out
    assert "real numbers from Paddle for Zaaheen" in out
    assert FAKE_KEY not in out
    assert {r.url.host for r in paddle.requests} <= {"api.paddle.com", "sandbox-api.paddle.com"}
    assert paddle.requests[0].url.host == "api.paddle.com"
    assert all(r.method == "GET" for r in paddle.requests)

    card = _paddle_card(apps[0])
    assert card["sample"] is False
    assert card["freshness"] == "fresh"
    assert card["source"] == "Paddle (live)"
    values = {m["label"]: m["value"] for m in card["metrics"]}  # type: ignore[attr-defined]
    assert values["MRR (USD)"] == {"kind": "money", "minor": 1300, "currency": "USD"}
    assert values["Active subscribers"] == {"kind": "count", "value": 3}


def test_live_numbers_turn_unknown_once_they_are_old(ui: Path) -> None:
    clock = Clock(world.NOW)
    code, apps = _live(ui, httpx.MockTransport(world.PaddleWorld().serve), {"K": FAKE_KEY}, clock)
    assert code == 0
    clock.now = world.NOW + dashboard_sources.PADDLE_SCHEDULE * 3
    card = _paddle_card(apps[0])
    assert card["freshness"] == "stale"
    assert all(m["value"]["kind"] == "unknown" for m in card["metrics"])  # type: ignore[attr-defined]


def _card(app: FastAPI, project: str, card_id: str) -> dict[str, object] | None:
    detail = TestClient(app, base_url="http://127.0.0.1").get(f"/api/workspaces/{project}").json()
    return next((card for card in detail["cards"] if card["id"] == card_id), None)


def test_live_mode_replaces_the_sample_clients_card_on_zaaheen_only(
    ui: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = Clock(world.NOW + timedelta(minutes=1))
    code, apps = _live(ui, httpx.MockTransport(world.PaddleWorld().serve), {"K": FAKE_KEY}, clock)
    assert code == 0
    card = _card(apps[0], "zaaheen", "clients")
    assert card is not None
    assert card["sample"] is False
    assert card["freshness"] == "fresh"
    assert card["source"] == "Paddle (live)"
    values = {m["label"]: m["value"] for m in card["metrics"]}  # type: ignore[attr-defined]
    # The pretend account: customers 1 (twice), 2 and 5 pay; 3 trials; 4 cancelled on 4 Oct.
    assert values["Paying customers"] == {"kind": "count", "value": 3}
    assert values["New this week"] == {"kind": "count", "value": 0}  # every one started on 1 Oct
    assert values["Cancelled"] == {"kind": "count", "value": 1}
    # Counts only: no customer id on the card or in what was printed.
    assert "ctm_" not in json.dumps(card)
    assert "ctm_" not in capsys.readouterr().out
    for project in ("eva", "sandoq-kin", "agent-x", "family-checkin"):
        other = _card(apps[0], project, "clients")
        assert other is None or other["sample"] is True


def test_the_live_clients_card_turns_unknown_once_the_read_is_old(ui: Path) -> None:
    clock = Clock(world.NOW)
    code, apps = _live(ui, httpx.MockTransport(world.PaddleWorld().serve), {"K": FAKE_KEY}, clock)
    assert code == 0
    clock.now = world.NOW + dashboard_sources.PADDLE_SCHEDULE * 3
    card = _card(apps[0], "zaaheen", "clients")
    assert card is not None
    assert card["freshness"] == "stale"
    assert all(m["value"]["kind"] == "unknown" for m in card["metrics"])  # type: ignore[attr-defined]


def test_stripe_says_not_connected_and_shows_no_numbers(ui: Path) -> None:
    clock = Clock(world.NOW + timedelta(minutes=1))
    code, apps = _live(ui, httpx.MockTransport(world.PaddleWorld().serve), {"K": FAKE_KEY}, clock)
    assert code == 0
    stripe = _card(apps[0], "zaaheen", "stripe")
    assert stripe is not None
    assert stripe["freshness"] == "never"
    assert all(m["value"] == {"kind": "unknown", "reason": "source.not_connected"} for m in stripe["metrics"])  # type: ignore[attr-defined]
    assert "not connected" in stripe["entries"][0]["text"]  # type: ignore[index]


def test_the_sample_clients_card_no_longer_claims_stripe() -> None:
    detail = SamplePortfolio(world.NOW).project("zaaheen")
    assert detail is not None
    clients = next(card for card in detail.cards if card.id == "clients")
    assert clients.source == "Paddle"
    assert "Stripe" not in clients.model_dump_json()


def test_a_refused_key_explains_itself_and_does_not_start(
    ui: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, apps = _live(
        ui, httpx.MockTransport(lambda r: httpx.Response(403)), {"K": FAKE_KEY}, Clock(world.NOW)
    )
    assert code == 1
    assert apps == []
    out = capsys.readouterr().out
    assert "failed with net.auth at GET /subscriptions" in out
    assert "What to do: Create a new read-only key in Paddle's settings" in out
    assert FAKE_KEY not in out


@pytest.mark.parametrize(
    ("environ", "words"),
    [({}, "K is not set"), ({"K": "pdl live key"}, "spaces or control characters")],
)
def test_a_missing_or_mangled_key_is_refused_before_any_request(
    ui: Path, environ: dict[str, str], words: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be sent")

    code, apps = _live(ui, httpx.MockTransport(serve), environ, Clock(world.NOW))
    assert code == 1
    assert apps == []
    assert words in capsys.readouterr().out


def test_the_month_starts_at_midnight_utc_on_the_first() -> None:
    assert dashboard_sources.month_start(datetime(2026, 10, 18, 12, 30, tzinfo=UTC)) == datetime(
        2026, 10, 1, tzinfo=UTC
    )


# ---------------------------------------------------------------- the chat's model (F05)


def test_the_chat_answers_through_the_model_server(ui: Path, capsys: pytest.CaptureFixture[str]) -> None:
    seen: list[httpx.Request] = []

    def model_server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "MRR is USD 1240.00 (sample)."}}]}
        )

    apps: list[FastAPI] = []
    code = dashboard.main(
        ["--model-url", "http://127.0.0.1:8766"],
        static_dir=ui,
        serve=lambda app, _h, _p: apps.append(app),
        transport=httpx.MockTransport(model_server),
    )
    assert code == 0
    assert "chat connected to your private model host" in capsys.readouterr().out
    client = TestClient(apps[0], base_url="http://127.0.0.1")
    models = client.get("/api/models").json()["models"]
    assert [m["id"] for m in models if m["available"]] == [IMPORT_LABEL]
    response = client.post(
        "/api/workspaces/zaaheen/chat",
        json={"model_id": IMPORT_LABEL, "question": "How is revenue?"},
        headers={"X-AgentZaaheen-Request": "1"},
    )
    assert response.status_code == 200
    assert response.json()["answer"] == "MRR is USD 1240.00 (sample)."
    assert str(seen[0].url) == "http://127.0.0.1:8766/v1/chat/completions"
    assert b"How is revenue?" in seen[0].content
    assert json.loads(seen[0].content)["model"] == "local"  # the same bytes as before (ADR-046 parity)


def test_a_stopped_model_server_is_reported_not_hidden(ui: Path) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    apps: list[FastAPI] = []
    dashboard.main(
        ["--model-url", "http://127.0.0.1:8766"],
        static_dir=ui,
        serve=lambda app, _h, _p: apps.append(app),
        transport=httpx.MockTransport(down),
    )
    response = TestClient(apps[0], base_url="http://127.0.0.1").post(
        "/api/chat",
        json={"model_id": IMPORT_LABEL, "question": "hi"},
        headers={"X-AgentZaaheen-Request": "1"},
    )
    assert response.status_code == 502
    assert response.json() == {"detail": "net.unavailable"}


@pytest.mark.parametrize(
    "url", ["http://10.0.0.5:8766", "http://localhost:8766", "https://models.example.com"]
)
def test_a_model_address_off_the_laptop_is_refused(
    ui: Path, url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    served: list[FastAPI] = []
    assert dashboard.main(["--model-url", url], static_dir=ui, serve=lambda a, *_: served.append(a)) == 1
    assert served == []
    assert "net.blocked" in capsys.readouterr().out


def test_our_server_through_the_tunnel_is_allowed_and_without_a_database_sends_no_token(
    ui: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"Location": "https://example.cloudflareaccess.com/"})

    apps: list[FastAPI] = []
    code = dashboard.main(
        ["--model-url", "https://llm.agentzaaheen.com"],
        static_dir=ui,
        serve=lambda app, _h, _p: apps.append(app),
        transport=httpx.MockTransport(server),
    )
    assert code == 0
    assert "chat connected to your private model host" in capsys.readouterr().out
    response = TestClient(apps[0], base_url="http://127.0.0.1").post(
        "/api/chat",
        json={"model_id": IMPORT_LABEL, "question": "hi"},
        headers={"X-AgentZaaheen-Request": "1"},
    )
    assert (response.status_code, response.json()) == (502, {"detail": "net.blocked"})  # Cloudflare's login
    assert str(seen[0].url) == "https://llm.agentzaaheen.com/v1/chat/completions"
    assert "CF-Access-Client-Id" not in seen[0].headers
    assert "Authorization" not in seen[0].headers


def test_only_our_server_is_reached_over_https_and_without_a_database_no_slot_is_opened() -> None:
    laptop = flag_routes("http://127.0.0.1:8766", lambda: NOW).chat
    ours = flag_routes("https://llm.agentzaaheen.com", lambda: NOW).chat
    assert laptop is not None
    assert ours is not None
    assert model_reach(laptop, None) == (frozenset(), None, None)
    assert model_reach(ours, None) == (frozenset({"llm.agentzaaheen.com"}), None, None)


def test_meaning_search_uses_the_model_address_and_says_so(
    ui: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    served: list[FastAPI] = []
    code = dashboard.main(
        ["--model-url", "http://127.0.0.1:8766", "--meaning"],
        static_dir=ui,
        serve=lambda app, _h, _p: served.append(app),
    )
    assert code == 0
    assert "documents searched by meaning and words" in capsys.readouterr().out


def test_meaning_search_without_a_model_address_says_it_searches_by_words(
    ui: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    served: list[FastAPI] = []
    assert dashboard.main(["--meaning"], static_dir=ui, serve=lambda app, _h, _p: served.append(app)) == 0
    out = capsys.readouterr().out
    assert "--meaning needs a model host (--model-url)" in out
    assert "searched by meaning" not in out


def test_meaning_and_search_at_their_own_addresses_are_used_from_the_first_start(
    ui: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Our server: chat, meaning and SearXNG each on its own loopback port, all three on at once."""
    seen: list[str] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"results": []})

    apps: list[FastAPI] = []
    code = dashboard.main(
        [
            *("--model-url", "http://127.0.0.1:8766"),
            *("--embed-url", "http://127.0.0.1:8767"),
            *("--search-url", "http://127.0.0.1:8768"),
            "--meaning",
        ],
        static_dir=ui,
        serve=lambda app, _h, _p: apps.append(app),
        transport=httpx.MockTransport(server),
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "chat connected to your private model host" in out
    assert "documents searched by meaning and words" in out
    assert "web.search tries searxng" in out


@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (["--embed-url", "http://127.0.0.1:8767"], "--embed-url only goes with --model-url"),
        (["--search-url", "http://127.0.0.1:8768"], "--search-url only goes with --model-url"),
        (["--model-key-local"], "--model-key-local only goes with --model-url"),
        (
            ["--model-url", "http://127.0.0.1:8766", "--search-url", "http://localhost:8768"],
            "--search-url http://localhost:8768 is not an address the model client accepts",
        ),
        (
            ["--model-url", "http://127.0.0.1:8766", "--embed-url", "http://127.0.0.1:8767/v1"],
            "--embed-url http://127.0.0.1:8767/v1 is not an address the model client accepts",
        ),
    ],
)
def test_an_own_address_that_cannot_be_used_stops_the_start(
    ui: Path, argv: list[str], said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    served: list[FastAPI] = []
    assert dashboard.main(argv, static_dir=ui, serve=lambda app, _h, _p: served.append(app)) == 1
    assert served == []
    assert said in capsys.readouterr().out


def test_our_own_documents_are_read_from_the_repository_unless_told_otherwise(tmp_path: Path) -> None:
    assert dashboard._parser().parse_args([]).company_root == dashboard_knowledge.ROOT
    given = dashboard._parser().parse_args(["--company-root", str(tmp_path)])
    assert given.company_root == tmp_path


def test_the_meaning_model_is_reached_like_the_chat_model() -> None:
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0] * 768}]})

    laptop = flag_routes("http://127.0.0.1:8766", lambda: NOW).embed
    meaning = dashboard._meaning(laptop, None, httpx.MockTransport(server))
    assert meaning is not None
    assert asyncio.run(meaning.of_question("hi")) is not None
    assert str(seen[0].url) == "http://127.0.0.1:8766/v1/embeddings"
    assert json.loads(seen[0].content)["model"] == "local"
    elsewhere = flag_routes("https://models.example.com", lambda: NOW).embed
    assert dashboard._meaning(elsewhere, None, None) is None  # refused like the chat's


def test_meanings_carry_the_model_and_size_and_an_untested_host_gives_none(
    capsys: pytest.CaptureFixture[str],
) -> None:
    laptop = flag_routes("http://127.0.0.1:8766", lambda: NOW).embed
    assert laptop is not None
    meaning = dashboard._meaning(laptop, None, None)
    assert meaning is not None
    assert meaning.name == "embeddinggemma-300m@768"  # the imported host: every meaning kept before
    tested = dashboard._meaning(replace(laptop, imported=False, host_id=uuid4(), embed_dims=384), None, None)
    assert tested is not None
    assert tested.name.endswith("@384")
    untested = replace(laptop, imported=False, host_id=uuid4(), embed_dims=None)
    assert dashboard._meaning(untested, None, None) is None
    captured = capsys.readouterr()
    assert "has not been tested yet, so documents are searched by words only" in captured.out
    assert '"event": "meaning_no_size"' in captured.err


def test_documents_go_to_the_meaning_host_only_while_data_allowed_says_so() -> None:
    laptop = LiveGate(flag_routes("http://127.0.0.1:8766", lambda: NOW), clock=lambda: NOW)
    assert asyncio.run(dashboard._documents_open(laptop))  # the imported host: today's trust
    cloud = LiveGate(flag_routes("https://models.example.com", lambda: NOW), clock=lambda: NOW)
    assert not asyncio.run(dashboard._documents_open(cloud))


def test_the_re_reading_job_works_through_the_boards_passages_and_each_workspaces() -> None:
    class Switches:
        async def company_knowledge(self) -> str:
            return "board"

        async def knowledge(self, workspace: WorkspaceRow) -> str:
            return workspace.slug

    rows = [WorkspaceRow(uuid4(), "one", "One"), WorkspaceRow(uuid4(), "two", "Two")]
    found = asyncio.run(dashboard._shelves(Switches(), WorkspaceDirectory(rows)))  # type: ignore[arg-type]
    assert [str(shelf) for shelf in found] == ["board", "one", "two"]


def test_the_email_classifier_uses_the_chats_host_and_a_refused_address_means_rules_only() -> None:
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        answer = json.dumps({"class": "L2", "category": "how_to", "confidence": 0.9})
        chunk = json.dumps({"choices": [{"delta": {"content": answer}}]})
        body = f"data: {chunk}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    chat = flag_routes("http://127.0.0.1:8766", lambda: NOW).chat
    classifier = dashboard._classifier(chat, None, httpx.MockTransport(server))
    assert classifier is not None
    assert classifier.label == IMPORT_LABEL
    answer = asyncio.run(classifier.classify(uuid4(), "Order", "Where is it?"))
    assert answer is not None
    assert str(seen[0].url) == "http://127.0.0.1:8766/v1/chat/completions"
    assert '<untrusted source=\\"email\\"' in seen[0].content.decode()
    elsewhere = flag_routes("https://models.example.com", lambda: NOW).chat
    assert dashboard._classifier(elsewhere, None, None) is None
    assert "email.read" in dashboard.agent_tools(search=False)


# ---------------------------------------------------------------- the Customize page (F06)


def test_the_customize_page_lists_what_is_on_disk(ui: Path) -> None:
    apps: list[FastAPI] = []
    assert dashboard.main([], static_dir=ui, serve=lambda app, *_: apps.append(app)) == 0
    page = TestClient(apps[0], base_url="http://127.0.0.1").get("/api/registry").json()
    assert [c["id"] for c in page["connectors"]] == [
        "availability",
        "expiry",
        "github",
        "gmail",
        "healthchecks",
        "outlook",
        "paddle",
        "stripe",
        "supabase",
        "uptime",
    ]
    assert {u["status"] for c in page["connectors"] for u in c["uses"]} == {"needs_key"}
    paddle = next(c for c in page["connectors"] if c["id"] == "paddle")
    assert [u["project_id"] for u in paddle["uses"]] == ["zaaheen"]
    assert [s["id"] for s in page["skills"]] == [
        "check-slo",
        "read-logs",
        "trace-request",
        "triage-failing-build",
        "triage-outage",
    ]


def test_bundles_are_shown_and_bad_ones_explained(
    ui: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = tmp_path / "bundles" / "kit" / ".claude-plugin"
    bad = tmp_path / "bundles" / "broken" / ".codex-plugin"
    good.mkdir(parents=True)
    bad.mkdir(parents=True)
    (good / "plugin.json").write_text('{"name": "kit"}', encoding="utf-8")
    (bad / "plugin.json").write_text('{"name": "Broken"}', encoding="utf-8")
    apps: list[FastAPI] = []
    argv = ["--bundles", str(tmp_path / "bundles")]
    assert dashboard.main(argv, static_dir=ui, serve=lambda app, *_: apps.append(app)) == 0
    page = TestClient(apps[0], base_url="http://127.0.0.1").get("/api/registry").json()
    assert [p["id"] for p in page["plugins"]] == ["kit"]
    assert [p["path"] for p in page["problems"]] == ["bundles/broken"]
    assert "the plugin at bundles/broken was not loaded" in capsys.readouterr().out


SLO_LIST = """\
apiVersion: openslo/v1
kind: SLO
metadata: {name: eva-availability}
spec:
  service: eva
  indicator: {metadata: {name: availability}}
  timeWindow: [{duration: 28d, isRolling: true}]
  budgetingMethod: Occurrences
  objectives: [{target: 0.995}]
"""


def test_the_slo_list_and_the_checker_database_are_read_at_start(
    ui: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    slo = tmp_path / "slo.yaml"
    slo.write_text(SLO_LIST, encoding="utf-8")
    checker_db = "a" * 32 + "/12345678-90ab-cdef-1234-567890abcdef"
    argv = ["--slo", str(slo), "--checker-db", checker_db, "--checker-db-key-env", "D1_KEY"]
    assert dashboard.main(argv, static_dir=ui, serve=lambda *_: None, environ={"D1_KEY": "k" * 40}) == 0
    assert "the SLO numbers read the checker's uptime counts (read-only key)" in capsys.readouterr().out


def test_a_broken_slo_list_stops_the_start(
    ui: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    slo = tmp_path / "slo.yaml"
    slo.write_text("not: [an, slo", encoding="utf-8")
    assert dashboard.main(["--slo", str(slo)], static_dir=ui, serve=lambda *_: None) == 1
    assert "dashboard: slo: the SLO list is not valid YAML." in capsys.readouterr().out
