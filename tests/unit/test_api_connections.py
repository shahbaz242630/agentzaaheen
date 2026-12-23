"""The Connectors tab's routes: the grid, the guide, connect, new key, disconnect, remove (F21 slice 6).

Most run through the real :class:`ConnectorControl` (the policy layer), with the
stand-in database, connector, probe client, sealer and Windows Hello of
``test_policy_connections``, so what the page sees is what the policy decided.
The key must never come back in an answer or reach a log line.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.connections import (
    ConnectionsDesk,
    SavedKey,
    ServiceAbout,
    control_maker,
    key_prefix,
    page_code,
    probe_line,
    services_view,
)
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import AttemptLimiter, ConnectPlan, ConnectVerdict, Principal
from agentzaaheen.core.policy.connections import MAX_ATTEMPTS, AddressCheck, connect_purpose, keyless_purpose
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.sdk import (
    ProbeAnswer,
    ProbeHttp,
    SourceError,
    SourceErrorCode,
    judge_read,
    judge_write,
    probe_failed,
)
from agentzaaheen.core.sdk.connect import ProbeKind, WriteRefusal
from agentzaaheen.core.store import ConnectionRow, Database, StoreError, StoreErrorCode, WorkspaceRow
from tests.fixtures.principals import ADMIN, as_owner
from tests.unit.test_policy_connections import (
    KEY,
    KEYLESS,
    NEW_KEY,
    NOW,
    SETTINGS,
    SIGNED,
    SPEC,
    TENANT,
    WATCH,
    _Acme,
    _Addresses,
    _Hello,
    _Http,
    _Pool,
    _row,
    _Sealer,
)

OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
SECRETS = (KEY.get_secret_value(), NEW_KEY.get_secret_value())
# A second service, offered to one project only.
ONLY_ZAAHEEN = SPEC.model_copy(update={"display_name": "Zaaheen Only", "applies_to": ("zaaheen",)})


class _ListPool(_Pool):
    """The policy tests' pool, answering a list of connections and a sealed key's end date too."""

    def __init__(self, row: dict[str, object] | None = None, *, ends: datetime | None = None) -> None:
        super().__init__(row)
        self.ends = ends

    def answer(self, sql: str, args: tuple[object, ...]) -> object:
        if "ORDER BY connector, created_at" in sql:
            return [] if self.row is None else [self.row]
        if "FROM agentzaaheen.sealed_secrets" in sql and sql.lstrip().startswith("SELECT"):
            if self.row is None or self.ends is None:
                return None
            return {
                "tenant_id": args[0],
                "project_id": args[1],
                "connector": args[2],
                "name": args[3],
                "environment": args[4],
                "format_version": 1,
                "master_key_id": "test-key",
                "wrapped_dek": b"w" * 60,
                "ciphertext": b"c" * 40,
                "expires_at": self.ends,
                "access": "read_only",
            }
        return super().answer(sql, args)


class _Saved:
    """The keys this server already holds, by connector (``SavedKeys``), or the error looking raises."""

    def __init__(self, keys: Mapping[str, SavedKey | Exception]) -> None:
        self._keys = keys
        self.asked: list[tuple[str, str, object]] = []

    async def saved(
        self, connector: str, workspace: WorkspaceRow, settings: Mapping[str, str | Sequence[str]] | None
    ) -> SavedKey | None:
        self.asked.append((connector, workspace.slug, settings))
        found = self._keys.get(connector)
        if isinstance(found, Exception):
            raise found
        return found


class _World:
    """The app with a real connections desk over stand-ins."""

    def __init__(
        self,
        *,
        row: dict[str, object] | None = None,
        read: ProbeAnswer | None = None,
        write: ProbeAnswer | None = None,
        hello: _Hello | None = None,
        ends: datetime | None = None,
        vault: bool = True,
        spec: ConnectSpec = SPEC,
        address_check: AddressCheck | None = None,
        saved: SecretStr | SavedKey | Exception | None = None,
        who: Callable[[], Awaitable[Principal]] = as_owner,
    ) -> None:
        held = SavedKey(saved) if isinstance(saved, SecretStr) else saved
        self.saved = _Saved({} if held is None else {"acme": held})
        self.pool = _ListPool(row, ends=ends)
        self.http = _Http({"GET": read or ProbeAnswer(200), "POST": write or ProbeAnswer(403)})
        self.sealer = _Sealer()
        self.hello = hello or _Hello()
        self.made: list[tuple[str, AttemptLimiter]] = []
        plan = ConnectPlan(
            connector="acme",
            spec=spec,
            connectable=_Acme(),
            host="api.acme.test",
            key_headers=lambda key: {"Authorization": SecretStr(f"Bearer {key.get_secret_value()}")},
            address_check=address_check,
        )

        @asynccontextmanager
        async def opener(
            _plan: ConnectPlan, _key: SecretStr, _routes: tuple[str, ...]
        ) -> AsyncIterator[ProbeHttp]:
            yield self.http

        make = control_maker(
            Database(self.pool),  # type: ignore[arg-type]  # a stand-in pool: no database needed
            TENANT,
            plans={"acme": plan},
            opener=opener,
            sealer=self.sealer if vault else None,
            passkeys=self.hello,
        )

        def recorded(workspace: WorkspaceRow, limiter: AttemptLimiter) -> Any:
            self.made.append((workspace.slug, limiter))
            return make(workspace, limiter)

        self.desk = ConnectionsDesk(
            {"acme": spec, "zonly": ONLY_ZAAHEEN},
            recorded,
            lambda: NOW,
            saved_keys=None if saved is None else self.saved,
        )
        self.app = create_app(SamplePortfolio(NOW), connections=self.desk, owner=who)
        self.client = TestClient(self.app, base_url="http://127.0.0.1")

    def workspace(self, slug: str) -> WorkspaceRow:
        found = self.app.state.workspaces.find(slug)
        assert isinstance(found, WorkspaceRow)
        return found

    def post(self, path: str, body: object = None, headers: dict[str, str] | None = None) -> httpx.Response:
        response: httpx.Response = self.client.post(
            path, json={} if body is None else body, headers=OURS if headers is None else headers
        )
        return response


def body(key: SecretStr = KEY, settings: Mapping[str, Any] | None = None, **more: object) -> dict[str, Any]:
    given = dict(SETTINGS if settings is None else settings)
    return {"settings": given, "key": key.get_secret_value(), **more}


def no_secret(*texts: str) -> None:
    for text in texts:
        for secret in SECRETS:
            assert secret not in text


# ---- small pieces ---------------------------------------------------------------------------------------


def test_policy_codes_become_connect_codes_and_others_stay() -> None:
    assert page_code("connections.bad_key") == "connect.bad_key"
    assert page_code("passkey.not_verified") == "passkey.not_verified"
    assert page_code("registry.no_passkey") == "registry.no_passkey"
    assert {page_code(v.value) for v in ConnectVerdict} == {
        "connect." + v.value.partition(".")[2] for v in ConnectVerdict
    }


@pytest.mark.parametrize(
    ("pattern", "prefix"),
    [
        (r"^rk_(live|test)_[A-Za-z0-9]{10,200}$", "rk_"),
        (r"^github_pat_[A-Za-z0-9_]{20,255}$", "github_pat_"),
        (r"\Apdl_[a-z]+\Z", "pdl_"),
        (r"^[A-Za-z0-9]{32}$", None),
        (r"^ab?c$", None),  # 'b' may be left out: only 'a' is sure, too short to help
        (r"^key-x*$", "key-"),
    ],
)
def test_the_key_hint_is_the_plain_letters_every_key_starts_with(pattern: str, prefix: str | None) -> None:
    assert key_prefix(pattern) == prefix


def test_each_probe_reads_as_one_plain_line() -> None:
    refusal = WriteRefusal(statuses=frozenset({403}))
    assert probe_line(judge_read(200)).says == "Read ✓: the key can read."
    assert probe_line(judge_read(401)).says == "Read failed (http 401): the key could not read."
    refused = probe_line(judge_write(403, None, refusal))
    assert refused.says == "Write refused ✓: the key cannot change anything."
    assert probe_line(judge_write(400, None, refusal)).good is False
    assert "allowed ✗" in probe_line(judge_write(422, None, refusal)).says
    assert "went through ✗" in probe_line(judge_write(201, None, refusal)).says
    assert "no clear answer (no answer)" in probe_line(probe_failed(ProbeKind.WRITE, "net.timeout")).says


# ---- the grid and the guide -----------------------------------------------------------------------------


def test_without_a_database_the_tab_says_it_cannot_connect_here() -> None:
    c = TestClient(create_app(SamplePortfolio(NOW)), base_url="http://127.0.0.1")
    assert c.get("/api/connections").json() == {"available": False, "projects": []}
    refused = c.post("/api/connections/zaaheen/acme/connect", json=body(), headers=OURS)
    assert (refused.status_code, refused.json()) == (503, {"detail": "connect.not_available"})
    guide = c.get("/api/connections/zaaheen/acme/guide")
    assert (guide.status_code, guide.json()) == (503, {"detail": "connect.not_available"})


def test_the_grid_lists_each_projects_services_and_how_each_stands() -> None:
    world = _World()
    page = world.client.get("/api/connections").json()
    assert page["available"] is True
    slugs = [p["slug"] for p in page["projects"]]
    assert slugs == ["zaaheen", "sandoq-kin", "agent-x", "eva", "family-checkin"]
    by_slug = {p["slug"]: p for p in page["projects"]}
    assert [s["connector"] for s in by_slug["zaaheen"]["services"]] == ["acme", "zonly"]
    assert [s["connector"] for s in by_slug["eva"]["services"]] == ["acme"]  # zonly is not offered to eva
    assert {s["status"] for p in page["projects"] for s in p["services"]} == {"not_connected"}
    # One limiter for every project's control.
    assert len({id(limiter) for _, limiter in world.made}) == 1


def test_a_live_connection_shows_its_reads_probes_and_key_end_date_but_never_a_key() -> None:
    ends = NOW + timedelta(days=30)
    row = _row("live") | {"last_read_at": NOW, "last_read_code": "read.ok"}
    world = _World(row=row, ends=ends)
    answer = world.client.get("/api/connections")
    acme = answer.json()["projects"][0]["services"][0]
    assert acme["status"] == "live"
    assert acme["display_name"] == "Acme Billing"
    assert acme["last_read_code"] == "read.ok"
    assert acme["last_probe_codes"] == ["probe.read.passed"]
    assert acme["key_expires_at"] == ends.isoformat().replace("+00:00", "Z")
    assert acme["settings"] == SETTINGS
    assert "key" not in {k for k in acme if k not in {"key_expires_at"}}
    no_secret(answer.text)


def test_a_connection_to_a_service_no_longer_offered_still_shows_so_it_can_be_removed() -> None:
    world = _World(row=_row("disconnected") | {"connector": "gone"})
    services = world.client.get("/api/connections").json()["projects"][0]["services"]
    gone = next(s for s in services if s["connector"] == "gone")
    assert (gone["display_name"], gone["status"], gone["key_expires_at"]) == ("gone", "disconnected", None)


def test_each_service_carries_its_category_and_description_for_the_add_a_service_list() -> None:
    about = {"acme": ServiceAbout("Revenue", "Payments, read-only.")}
    (acme,) = services_view("eva", {"acme": SPEC, "zonly": ONLY_ZAAHEEN}, [], {}, about=about)
    assert (acme.status, acme.category) == ("not_connected", "Revenue")
    assert acme.description == "Payments, read-only."
    (plain,) = services_view("eva", {"acme": SPEC}, [], {})
    assert (plain.category, plain.description) == (None, None)


def test_the_guide_says_how_to_make_the_key() -> None:
    world = _World()
    guide = world.client.get("/api/connections/zaaheen/acme/guide").json()
    assert guide["display_name"] == "Acme Billing"
    assert guide["steps"] == ["Make a read key."]
    assert guide["deep_link"] == "https://acme.test/keys"
    assert guide["required_read_permissions"] == ["Items: read"]
    assert [s["name"] for s in guide["settings"]] == ["account", "site", "repos"]
    assert guide["settings"][0] == {
        "name": "account",
        "label": "Account name",
        "kind": "string",
        "required": True,
        "pattern": r"^[a-z0-9-]{1,40}$",
        "public": False,
    }
    assert (guide["key_label"], guide["key_prefix"]) == ("Acme read key", "zk_")
    assert (guide["expiry"], guide["default_days"]) == ("default", 30)
    assert (guide["needs_key"], guide["key_refusals"]) == (True, [])


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("/api/connections/zaaheen/nope/guide", "connect.unknown_connector"),
        ("/api/connections/eva/zonly/guide", "connect.not_for_project"),
        ("/api/connections/nowhere/acme/guide", "workspace.not_found"),
    ],
)
def test_a_guide_for_something_not_offered_is_refused(path: str, code: str) -> None:
    answer = _World().client.get(path)
    assert (answer.status_code, answer.json()) == (404, {"detail": code})


# ---- only our own page --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [{}, {REQUEST_HEADER: "1", "Origin": "https://evil.example"}],
    ids=["no header", "another site"],
)
@pytest.mark.parametrize("action", ["options", "connect", "rotate", "rotate/options", "disconnect", "remove"])
def test_a_request_from_elsewhere_is_refused(headers: dict[str, str], action: str) -> None:
    world = _World()
    refused = world.post(f"/api/connections/zaaheen/acme/{action}", body(), headers=headers)
    assert refused.status_code == 403
    assert world.pool.statements() == []
    assert world.hello.purposes == []


# ---- connect ------------------------------------------------------------------------------------------


def test_connecting_asks_windows_hello_for_exactly_this_change_then_proves_and_saves_the_key(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _World()
    asked = world.post("/api/connections/zaaheen/acme/connect", body())
    assert (asked.status_code, asked.json()) == (409, {"detail": "connect.needs_passkey"})
    assert world.http.sent == []

    options = world.post("/api/connections/zaaheen/acme/options", body())
    assert options.json() == {"options": {"challenge": "x"}}
    zaaheen = world.workspace("zaaheen").workspace_id
    assert world.hello.purposes == [connect_purpose(zaaheen, "acme", SETTINGS, KEY)]

    done = world.post("/api/connections/zaaheen/acme/connect", body(credential=SIGNED))
    assert done.status_code == 200
    result = done.json()
    assert (result["accepted"], result["alarm"], result["code"]) == (True, False, "connect.accepted")
    assert [p["says"] for p in result["probes"]] == [
        "Read ✓: the key can read.",
        "Write refused ✓: the key cannot change anything.",
    ]
    assert result["page"]["available"] is True
    # Windows Hello signed exactly what was then checked: the same purpose, for the same workspace.
    assert world.hello.purposes[-1] == connect_purpose(zaaheen, "acme", SETTINGS, KEY)
    assert len(world.sealer.sealed) == 1
    assert world.sealer.sealed[0][0].project_id == zaaheen
    no_secret(asked.text, options.text, done.text, capsys.readouterr().err)


def test_a_signature_for_other_settings_or_another_key_fits_nothing() -> None:
    world = _World(hello=_Hello(good=False))
    refused = world.post("/api/connections/zaaheen/acme/connect", body(credential=SIGNED))
    assert (refused.status_code, refused.json()) == (409, {"detail": "connect.passkey_failed"})
    assert world.sealer.sealed == []
    assert world.http.sent == []


def test_a_key_that_can_write_is_not_saved_and_the_page_says_why_in_plain_words(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _World(write=ProbeAnswer(400))
    answer = world.post("/api/connections/zaaheen/acme/connect", body(credential=SIGNED))
    assert answer.status_code == 200
    result = answer.json()
    assert (result["accepted"], result["code"]) == (False, "connect.key_can_write")
    assert "was not stored" in result["says"]
    assert result["probes"][1]["good"] is False
    assert world.sealer.sealed == []
    no_secret(answer.text, capsys.readouterr().err)


def test_a_write_that_went_through_rings_the_alarm() -> None:
    world = _World(write=ProbeAnswer(201))
    result = world.post("/api/connections/zaaheen/acme/connect", body(credential=SIGNED)).json()
    assert (result["accepted"], result["alarm"]) == (False, True)
    assert result["code"] == "connect.write_went_through"
    assert world.sealer.sealed == []


def test_the_vendors_end_date_for_the_key_is_shown() -> None:
    ends = NOW + timedelta(days=7)
    world = _World(read=ProbeAnswer(200, headers={"x-key-ends": ends.isoformat()}))
    result = world.post("/api/connections/zaaheen/acme/connect", body(credential=SIGNED)).json()
    assert result["key_expires_at"] == ends.isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize(
    ("sent", "status", "code"),
    [
        (body(key=SecretStr("sk" + "_live_" + "abcdefghijklmnop")), 422, "connect.bad_key"),
        (body(settings={"account": "Not Valid!"}), 422, "connect.bad_settings"),
        (body(settings={"account": "acme", "site": "https://x.test/?password=hunter22"}), 422,
         "connect.secret_in_settings"),
        (body(expires_at=(NOW - timedelta(days=1)).isoformat()), 422, "connect.bad_expiry"),
    ],
)  # fmt: skip
def test_each_refusal_before_the_probes_has_a_plain_code_and_never_quotes_the_key(
    sent: dict[str, Any], status: int, code: str, capsys: pytest.CaptureFixture[str]
) -> None:
    world = _World()
    refused = world.post("/api/connections/zaaheen/acme/connect", {**sent, "credential": SIGNED})
    assert refused.status_code == status
    detail = refused.json()["detail"]
    assert (detail if isinstance(detail, str) else detail["code"]) == code
    if code in {"connect.bad_key", "connect.bad_settings", "connect.secret_in_settings"}:
        assert isinstance(detail, dict)
        assert len(detail["why"]) <= 200
    assert world.http.sent == []
    assert world.sealer.sealed == []
    no_secret(refused.text, json.dumps(sent["settings"]), capsys.readouterr().err)


def test_a_service_not_offered_to_the_project_is_refused() -> None:
    world = _World()
    refused = world.post("/api/connections/zaaheen/nope/connect", body(credential=SIGNED))
    assert (refused.status_code, refused.json()) == (404, {"detail": "connect.unknown_connector"})


def test_without_the_vault_the_options_say_so() -> None:
    world = _World(vault=False)
    refused = world.post("/api/connections/zaaheen/acme/options", body())
    assert (refused.status_code, refused.json()) == (409, {"detail": "connect.no_vault"})


def test_a_refused_body_never_echoes_the_key() -> None:
    world = _World()
    too_long = world.post(
        "/api/connections/zaaheen/acme/connect", body(settings={"account": "a" * 3000}, credential=SIGNED)
    )
    unknown = world.post("/api/connections/zaaheen/acme/connect", {**body(), "extra": "x"})
    no_key = world.post("/api/connections/zaaheen/acme/connect", {"settings": SETTINGS})
    for answer in (too_long, unknown, no_key):
        assert answer.status_code == 422
        no_secret(answer.text)


def test_the_limit_of_tries_is_shared_by_every_project() -> None:
    world = _World(write=ProbeAnswer(400))  # each try is refused by its probes, so it can be tried again
    for n in range(MAX_ATTEMPTS):
        slug = "zaaheen" if n % 2 == 0 else "eva"
        assert world.post(f"/api/connections/{slug}/acme/connect", body(credential=SIGNED)).status_code == 200
    limited = world.post("/api/connections/sandoq-kin/acme/connect", body(credential=SIGNED))
    assert (limited.status_code, limited.json()) == (429, {"detail": "connect.rate_limited"})
    assert len({id(limiter) for _, limiter in world.made}) == 1


def test_connecting_a_service_already_connected_says_use_a_new_key() -> None:
    world = _World(row=_row("live"))
    refused = world.post("/api/connections/zaaheen/acme/connect", body(credential=SIGNED))
    assert (refused.status_code, refused.json()) == (409, {"detail": "connect.already_connected"})


# ---- new key, disconnect, remove ----------------------------------------------------------------------


def test_a_new_key_keeps_the_saved_settings_and_is_proven_like_the_first(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _World(row=_row("live"))
    sent = {"key": NEW_KEY.get_secret_value()}
    options = world.post("/api/connections/zaaheen/acme/rotate/options", sent)
    assert options.status_code == 200
    zaaheen = world.workspace("zaaheen").workspace_id
    assert world.hello.purposes == [connect_purpose(zaaheen, "acme", SETTINGS, NEW_KEY)]
    done = world.post("/api/connections/zaaheen/acme/rotate", {**sent, "credential": SIGNED})
    assert (done.status_code, done.json()["accepted"]) == (200, True)
    no_secret(options.text, done.text, capsys.readouterr().err)


def test_a_new_key_for_a_service_not_connected_is_refused() -> None:
    world = _World()
    refused = world.post(
        "/api/connections/zaaheen/acme/rotate", {"key": NEW_KEY.get_secret_value(), "credential": SIGNED}
    )
    assert (refused.status_code, refused.json()) == (409, {"detail": "connect.not_connected"})


@pytest.mark.parametrize("action", ["disconnect", "remove"])
def test_disconnect_and_remove_need_no_passkey_and_answer_the_new_grid(action: str) -> None:
    world = _World(row=_row("live"))
    done = world.post(f"/api/connections/zaaheen/acme/{action}")
    assert done.status_code == 200
    assert done.json()["available"] is True
    assert world.hello.purposes == []
    assert world.pool.touching("sealed_secrets")


@pytest.mark.parametrize("action", ["disconnect", "remove"])
def test_taking_away_what_is_not_connected_is_refused(action: str) -> None:
    world = _World()
    refused = world.post(f"/api/connections/zaaheen/acme/{action}")
    assert (refused.status_code, refused.json()) == (409, {"detail": "connect.not_connected"})


# ---- the store or Windows Hello failing -----------------------------------------------------------------


class _Broken:
    """A project's control whose store does not answer, or whose Windows Hello refuses."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def connections(self) -> list[ConnectionRow]:
        raise self.error

    async def key_ends(self, rows: Sequence[ConnectionRow]) -> dict[str, datetime | None]:
        raise self.error

    async def connect_options(self, *_: object, **__: object) -> dict[str, object]:
        raise self.error

    async def rotate_options(self, *_: object, **__: object) -> dict[str, object]:
        raise self.error

    async def connect(self, *_: object, **__: object) -> Any:
        raise self.error

    async def rotate(self, *_: object, **__: object) -> Any:
        raise self.error

    async def disconnect(self, *_: object, **__: object) -> Any:
        raise self.error

    async def remove(self, *_: object, **__: object) -> Any:
        raise self.error


def _broken(error: Exception) -> TestClient:
    desk = ConnectionsDesk({"acme": SPEC}, lambda _w, _l: _Broken(error), lambda: NOW)
    return TestClient(
        create_app(SamplePortfolio(NOW), connections=desk, owner=as_owner), base_url="http://127.0.0.1"
    )


def test_a_database_that_does_not_answer_is_said_plainly(capsys: pytest.CaptureFixture[str]) -> None:
    c = _broken(StoreError(StoreErrorCode.UNAVAILABLE, "down"))
    grid = c.get("/api/connections")
    assert (grid.status_code, grid.json()) == (503, {"detail": "connect.store_unavailable"})
    acted = c.post("/api/connections/zaaheen/acme/disconnect", json={}, headers=OURS)
    assert (acted.status_code, acted.json()) == (503, {"detail": "connect.store_unavailable"})
    assert "connections_store_failed" in capsys.readouterr().err


def test_windows_hello_codes_pass_through() -> None:
    c = _broken(PasskeyError("passkey.not_verified"))
    refused = c.post("/api/connections/zaaheen/acme/options", json=body(), headers=OURS)
    assert (refused.status_code, refused.json()) == (409, {"detail": "passkey.not_verified"})


def test_every_project_gets_its_own_control_and_the_one_limiter() -> None:
    seen: list[tuple[str, AttemptLimiter]] = []
    limiter = AttemptLimiter()

    def make(workspace: WorkspaceRow, given: AttemptLimiter) -> Any:
        seen.append((workspace.slug, given))
        return _Broken(StoreError(StoreErrorCode.UNAVAILABLE, "down"))

    desk = ConnectionsDesk({"acme": SPEC}, make, lambda: NOW, limiter=limiter)
    c = TestClient(
        create_app(SamplePortfolio(NOW), connections=desk, owner=as_owner), base_url="http://127.0.0.1"
    )
    c.post("/api/connections/zaaheen/acme/disconnect", json={}, headers=OURS)
    c.post("/api/connections/eva/acme/disconnect", json={}, headers=OURS)
    assert [slug for slug, _ in seen] == ["zaaheen", "eva"]
    assert all(given is limiter for _, given in seen)


# ---- a service whose key cannot be proven read-only (S3: write_probe: unavailable) ----------------------

UNPROVABLE = SPEC.model_copy(
    update={"write_probe": "unavailable", "unverified_reason": "It checks a request's fields first."}
)


def _unprovable_world() -> _World:
    world = _World()
    world.desk.catalogue["acme"] = UNPROVABLE
    return world


def test_the_guide_and_grid_say_when_a_key_cannot_be_proven_read_only() -> None:
    world = _unprovable_world()
    guide = world.client.get("/api/connections/zaaheen/acme/guide").json()
    assert (guide["write_proof"], guide["unverified_reason"]) == (
        "unavailable",
        "It checks a request's fields first.",
    )
    acme = world.client.get("/api/connections").json()["projects"][0]["services"][0]
    assert acme["write_proof"] == "unavailable"
    plain = _World().client.get("/api/connections/zaaheen/acme/guide").json()
    assert (plain["write_proof"], plain["unverified_reason"]) == ("probe", None)


@pytest.mark.parametrize("action", ["options", "connect", "rotate", "rotate/options"])
def test_without_the_owners_word_such_a_key_is_refused_before_anything_is_sent(action: str) -> None:
    world = _unprovable_world()
    sent = body() if action.endswith("options") else body(credential=SIGNED)
    refused = world.post(f"/api/connections/zaaheen/acme/{action}", sent)
    assert (refused.status_code, refused.json()) == (422, {"detail": "connect.needs_attestation"})
    assert world.hello.purposes == []
    assert world.http.sent == []
    no_secret(refused.text)


def test_with_the_owners_word_it_goes_on_to_windows_hello() -> None:
    world = _unprovable_world()
    options = world.post("/api/connections/zaaheen/acme/options", body(attest_read_only=True))
    assert options.status_code == 200
    # The owner's word reaches the policy, so Windows Hello signs it too (ADR-SEC-016).
    assert world.hello.purposes
    assert all(p.endswith(":attested") for p in world.hello.purposes)


# ---- a service with no key (uptime) ---------------------------------------------------------------------


def _keyless_world(**kw: Any) -> _World:
    return _World(spec=KEYLESS, address_check=_Addresses(), vault=False, **kw)


def test_the_guide_of_a_service_with_no_key_asks_for_settings_only() -> None:
    guide = _keyless_world().client.get("/api/connections/zaaheen/acme/guide").json()
    assert (guide["needs_key"], guide["write_proof"], guide["key_label"], guide["key_prefix"]) == (
        False,
        "none",
        None,
        None,
    )
    assert (guide["deep_link"], guide["expiry"], guide["required_read_permissions"]) == (None, "none", [])
    assert [(s["name"], s["kind"], s["public"]) for s in guide["settings"]] == [("addresses", "list", True)]


def test_a_service_with_no_key_connects_once_windows_hello_signs_its_settings() -> None:
    world = _keyless_world()
    sent = {"settings": WATCH, "key": ""}
    asked = world.post("/api/connections/zaaheen/acme/connect", sent)
    assert (asked.status_code, asked.json()) == (409, {"detail": "connect.needs_passkey"})
    options = world.post("/api/connections/zaaheen/acme/options", sent)
    assert options.status_code == 200
    done = world.post("/api/connections/zaaheen/acme/connect", {**sent, "credential": SIGNED})
    assert done.status_code == 200
    answer = done.json()
    assert (answer["accepted"], answer["alarm"], answer["code"], answer["probes"]) == (
        True,
        False,
        "connect.keyless",
        [],
    )
    assert world.http.sent == []
    assert world.sealer.sealed == []
    workspace = world.workspace("zaaheen").workspace_id
    assert set(world.hello.purposes) == {keyless_purpose(workspace, "acme", WATCH)}


def test_a_private_address_is_refused_with_its_reason() -> None:
    world = _keyless_world()
    sent = {"settings": {"addresses": ["https://router.lan"]}, "key": "", "credential": SIGNED}
    refused = world.post("/api/connections/zaaheen/acme/connect", sent)
    assert refused.status_code == 422
    detail = refused.json()["detail"]
    assert detail["code"] == "connect.bad_settings"
    assert "private network" in detail["why"]
    assert world.hello.purposes == []


def test_a_service_with_no_key_has_no_new_key_and_shows_as_keyless() -> None:
    world = _keyless_world(row=_row("live", settings=dict(WATCH)))
    refused = world.post("/api/connections/zaaheen/acme/rotate", body(key=SecretStr(""), credential=SIGNED))
    assert (refused.status_code, refused.json()) == (409, {"detail": "connect.no_key_to_replace"})
    grid = world.client.get("/api/connections").json()
    (service,) = [
        s
        for p in grid["projects"]
        if p["slug"] == "zaaheen"
        for s in p["services"]
        if s["connector"] == "acme"
    ]
    assert (service["needs_key"], service["write_proof"], service["status"]) == (False, "none", "live")


# ---- probes plus the owner's word (attest: required) ----------------------------------------------------


def test_a_service_with_probes_and_the_owners_word_asks_for_both() -> None:
    world = _World(spec=SPEC.model_copy(update={"attest": "required"}))
    guide = world.client.get("/api/connections/zaaheen/acme/guide").json()
    assert (guide["write_proof"], guide["attest_required"]) == ("probe", True)
    refused = world.post("/api/connections/zaaheen/acme/connect", body(credential=SIGNED))
    assert (refused.status_code, refused.json()) == (422, {"detail": "connect.needs_attestation"})
    assert world.http.sent == []
    done = world.post("/api/connections/zaaheen/acme/connect", body(credential=SIGNED, attest_read_only=True))
    assert done.status_code == 200
    assert (done.json()["accepted"], done.json()["code"]) == (True, "connect.accepted_proven_and_attested")
    assert [line["kind"] for line in done.json()["probes"]] == ["read", "write"]
    plain = _World().client.get("/api/connections/zaaheen/acme/guide").json()
    assert plain["attest_required"] is False


# ---- the key already saved on this server ---------------------------------------------------------------


def test_the_guide_says_whether_a_key_is_saved_on_this_server_never_which() -> None:
    assert _World().client.get("/api/connections/zaaheen/acme/guide").json()["saved_key"] is False
    shown = _World(saved=KEY).client.get("/api/connections/zaaheen/acme/guide")
    assert shown.json()["saved_key"] is True
    no_secret(shown.text)
    # A service with no key never offers one, whatever is saved.
    keyless = _keyless_world(saved=KEY).client.get("/api/connections/zaaheen/acme/guide").json()
    assert keyless["saved_key"] is False


def test_connecting_with_the_saved_key_signs_it_proves_it_and_seals_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _World(saved=KEY)
    sent = body(key=SecretStr(""), use_saved_key=True)
    options = world.post("/api/connections/zaaheen/acme/options", sent)
    assert options.json() == {"options": {"challenge": "x"}}
    done = world.post("/api/connections/zaaheen/acme/connect", {**sent, "credential": SIGNED})
    assert done.status_code == 200
    assert done.json()["code"] == "connect.accepted"
    zaaheen = world.workspace("zaaheen").workspace_id
    saved = connect_purpose(zaaheen, "acme", SETTINGS, KEY, saved=True)
    assert world.hello.purposes == [saved, saved]
    assert world.http.sent == [("GET", "/v1/items"), ("POST", "/v1/items")]
    assert len(world.sealer.sealed) == 1
    no_secret(options.text, done.text, capsys.readouterr().err)


@pytest.mark.parametrize("action", ["options", "connect"])
def test_asking_for_the_saved_key_when_none_is_saved_says_so(action: str) -> None:
    world = _World()
    refused = world.post(
        f"/api/connections/zaaheen/acme/{action}", body(key=SecretStr(""), use_saved_key=True)
    )
    assert (refused.status_code, refused.json()) == (409, {"detail": "connect.no_saved_key"})
    assert world.hello.purposes == []
    assert world.pool.statements() == []


def test_the_saved_key_is_asked_for_by_project_and_settings_and_its_end_date_is_kept() -> None:
    ends = NOW + timedelta(days=20)
    world = _World(saved=SavedKey(KEY, ends))
    world.client.get("/api/connections/zaaheen/acme/guide")
    later = (NOW + timedelta(days=80)).isoformat()
    sent = body(key=SecretStr(""), use_saved_key=True, expires_at=later, credential=SIGNED)
    assert world.post("/api/connections/zaaheen/acme/connect", sent).json()["accepted"] is True
    assert world.saved.asked == [("acme", "zaaheen", None), ("acme", "zaaheen", SETTINGS)]
    assert [when for _, when, _ in world.sealer.sealed] == [ends]  # the key's own date, not the page's


def test_an_admin_never_connects_with_the_saved_key_and_nothing_is_looked_up() -> None:
    async def admin() -> Principal:
        return ADMIN

    world = _World(saved=KEY, who=admin)
    sent = body(key=SecretStr(""), use_saved_key=True)
    for asked in (sent, {**sent, "credential": SIGNED}):
        refused = world.post("/api/connections/zaaheen/acme/connect", asked)
        assert (refused.status_code, refused.json()) == (403, {"detail": "connect.not_allowed"})
    assert world.saved.asked == []
    assert (world.http.sent, world.sealer.sealed, world.hello.purposes) == ([], [], [])


@pytest.mark.parametrize(
    ("failure", "said"),
    [
        (SourceError(SourceErrorCode.UNAVAILABLE, "down"), "connect.read_failed"),
        (StoreError(StoreErrorCode.UNAVAILABLE, "down"), "connect.store_unavailable"),
    ],
)
def test_a_saved_key_that_cannot_be_looked_up_now_is_said_and_never_guessed(
    failure: Exception, said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    world = _World(saved=failure)
    guide = world.client.get("/api/connections/zaaheen/acme/guide")
    assert (guide.status_code, guide.json()["saved_key"]) == (200, False)  # a key can still be pasted
    assert "connector_saved_key_unchecked" in capsys.readouterr().err
    refused = world.post("/api/connections/zaaheen/acme/options", body(key=SecretStr(""), use_saved_key=True))
    assert (refused.status_code, refused.json()) == (503, {"detail": said})
    assert world.hello.purposes == []


def test_a_pasted_key_and_the_saved_key_together_are_refused() -> None:
    world = _World(saved=KEY)
    refused = world.post("/api/connections/zaaheen/acme/connect", body(use_saved_key=True))
    assert (refused.status_code, refused.json()) == (422, {"detail": "connect.key_and_saved_key"})
    no_secret(refused.text)
    assert world.sealer.sealed == []
