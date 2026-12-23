"""The dashboard's wiring for connected services, without a database (F21 slice 7).

The plans come from the real connectors on disk; the probe and read clients
reach only each connector's one host, with the key in its header; the flags'
keys already in the vault are ignored (said on the console); the import
banner reads each variable itself and signs only the ready keys; the reader
starts with the app, is told at once when a connection changes, and stops
with it. Every key here is made up.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.api import SamplePortfolio
from agentzaaheen.core.api.connections import SavedKey
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.policy import (
    Channel,
    ConnectOutcome,
    ConnectVerdict,
    ImportItem,
    ImportLine,
    Principal,
)
from agentzaaheen.core.registry import load_registry
from agentzaaheen.core.runner.connections import StoreLedger
from agentzaaheen.core.sdk import ProbeKind, ProbeVerdict, UptimeReport
from agentzaaheen.core.store import ConnectionRow, Database, StoreError, StoreErrorCode, WorkspaceRow
from agentzaaheen.core.vault import Keyring, MasterKey
from tests.fixtures.principals import OWNER, acting_as
from tests.unit.test_policy_connections import _Pool
from tests.unit.test_runner_email_poll import row as connection_row
from tools import dashboard
from tools.dashboard_connections import (
    PADDLE_PROJECT,
    Connectables,
    ConnectionsWiring,
    FlagKey,
    KeyedLedger,
    LaptopImport,
    ServerSavedKeys,
    Vaulted,
    _Later,
    connect_plans,
    connections_for,
    flag_keys,
    in_vault,
    joined_close,
    joined_start,
    keyless_client,
    probe_opener,
    public_hosts,
    reader_client,
    settings_of,
)
from tools.dashboard_email import EmailWiring, oauth_specs
from tools.dashboard_sources import GITHUB_REPOS

ROOT = Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins"
REGISTRY = load_registry(ROOT)
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
TENANT = UUID("00000000-0000-4000-8000-0000000021e1")
ZAAHEEN = WorkspaceRow(
    workspace_id=UUID("00000000-0000-4000-8000-0000000021e2"), slug="zaaheen", name="Zaaheen"
)
EVA = WorkspaceRow(workspace_id=UUID("00000000-0000-4000-8000-0000000021e3"), slug="eva", name="Eva")
# Made up, in each vendor's shape (never real keys).
HC_KEY = "hcr_" + "Ab3" * 9 + "x"
GH_KEY = "github_pat_" + "Zq9_" * 16
PADDLE_KEY = "pdl_live_apikey_" + "A1" * 13 + "_" + "B2" * 12
RING = Keyring([MasterKey.generate("wiring-test")], "wiring-test")


def run[T](coro: Awaitable[T]) -> T:
    async def go() -> T:
        return await coro

    return asyncio.run(go())


@pytest.fixture(scope="module")
def found() -> Connectables:
    return connect_plans(REGISTRY, ROOT)


# ---- the plans ------------------------------------------------------------------------------------


def test_every_connector_with_a_connect_block_and_a_connect_py_gets_a_plan(found: Connectables) -> None:
    assert set(found.plans) >= {"paddle", "github", "supabase", "healthchecks"}
    assert found.plans["github"].host == "api.github.com"
    assert found.plans["paddle"].host == "api.paddle.com"  # the first egress host, never the sandbox
    assert found.headers["paddle"] == {"Paddle-Version": "1"}
    assert found.catalogue["healthchecks"].display_name == "Healthchecks"
    # Every registry connector's words for "Add a service", sign-in ones too (they have no plan here).
    assert found.about["stripe"].category == "Revenue"
    assert "gmail" in found.about


def test_a_connector_switched_off_or_without_a_usable_connect_py_is_left_out(
    capsys: pytest.CaptureFixture[str],
) -> None:
    off = connect_plans(REGISTRY, ROOT, off=frozenset({"paddle"}))
    assert "paddle" not in off.plans
    assert "Paddle is switched off on the Customize page" in capsys.readouterr().out

    def broken(name: str) -> Any:
        raise ImportError(name)

    none = connect_plans(REGISTRY, ROOT, load=broken)
    assert none.plans == {}
    assert "no usable connect.py" in capsys.readouterr().out


def test_the_probe_client_reaches_only_the_connectors_host_with_the_key_in_its_header(
    found: Connectables,
) -> None:
    seen: list[httpx.Request] = []

    def vendor(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"checks": []})

    async def probe() -> int:
        opener = probe_opener(found, httpx.MockTransport(vendor))
        plan = found.plans["healthchecks"]
        async with opener(plan, SecretStr(HC_KEY), plan.spec.probe_routes({})) as http:
            return (await http.probe("GET", "/api/v3/checks/", params={}, body=None)).status

    assert run(probe()) == 200
    (request,) = seen
    assert request.url.host == "healthchecks.io"
    assert request.headers["X-Api-Key"] == HC_KEY


def test_the_read_client_reaches_only_the_connectors_host(found: Connectables) -> None:
    seen: list[httpx.Request] = []

    def vendor(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    async def read() -> dict[str, object]:
        client_for = reader_client(found, httpx.MockTransport(vendor))
        async with client_for("github", SecretStr(GH_KEY)) as http:
            return await http.get_json("/user/repos", {})

    assert run(read()) == {"ok": True}
    assert seen[0].url.host == "api.github.com"
    assert seen[0].headers["Authorization"] == f"Bearer {GH_KEY}"
    with pytest.raises(LookupError):
        reader_client(found, None)("nothing-here", SecretStr(GH_KEY))


def test_a_connections_settings_are_given_as_a_probe_takes_them() -> None:
    row = _row("supabase", settings={"ref": "abcdefgh", "unused": ["rest"], "odd": 3})
    assert settings_of(row) == {"ref": "abcdefgh", "unused": ("rest",)}


# ---- the flags' keys --------------------------------------------------------------------------------


class _Backend:
    def __init__(self, ref: str, token_env: str, unused: Sequence[str] = ()) -> None:
        self.ref, self.token_env, self.unused = ref, token_env, tuple(unused)


def test_the_flags_name_each_key_with_the_settings_its_connection_needs() -> None:
    keys = flag_keys(
        paddle_env="PADDLE_TEST",
        github_env="GITHUB_TEST",
        repos={"zaaheen": "acme/zaaheen", "eva": "acme/eva"},
        backends={"eva": _Backend("abcdefghij", "SUPA_TEST", ["rest"])},
    )
    assert [(k.id, k.env, dict(k.settings)) for k in keys] == [
        ("zaaheen/paddle", "PADDLE_TEST", {}),
        ("zaaheen/github", "GITHUB_TEST", {"repo": "acme/zaaheen"}),
        ("eva/github", "GITHUB_TEST", {"repo": "acme/eva"}),
        ("eva/supabase", "SUPA_TEST", {"ref": "abcdefghij", "unused": ("rest",)}),
    ]
    assert flag_keys(paddle_env=None, github_env=None, repos={"eva": "acme/eva"}, backends={}) == []


def test_a_flags_key_already_in_the_vault_is_ignored_and_said(capsys: pytest.CaptureFixture[str]) -> None:
    vaulted = Vaulted(frozenset({(PADDLE_PROJECT, "paddle"), ("eva", "github"), ("eva", "supabase")}))
    assert vaulted.paddle("PADDLE_TEST") is False
    assert vaulted.repos({"eva": "acme/eva", "zaaheen": "acme/z"}, "GITHUB_TEST") == {"zaaheen": "acme/z"}
    assert vaulted.backends({"eva": 1, "sandoq": 2}) == {"sandoq": 2}
    out = capsys.readouterr().out
    assert "--paddle-key-env PADDLE_TEST: Paddle for zaaheen is already in the vault" in out
    assert "GitHub for eva is already in the vault, ignored" in out
    assert "Supabase for eva is already in the vault, ignored" in out
    assert Vaulted().paddle("PADDLE_TEST") is True
    assert Vaulted().paddle(None) is False


def test_without_a_database_no_key_is_in_the_vault() -> None:
    assert in_vault(None, TENANT) == Vaulted()


def test_the_dashboard_does_not_read_a_flag_whose_key_is_in_the_vault(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def never(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not be called
        raise AssertionError(f"read {request.url}")

    ns = dashboard._parser().parse_args(
        ["--paddle-key-env", "PADDLE_TEST", "--github-token-env", "GITHUB_TEST"]
    )
    held = frozenset({(PADDLE_PROJECT, "paddle")} | {(p, "github") for p in GITHUB_REPOS})
    portfolio, live = dashboard._real_data(
        ns, {"PADDLE_TEST": PADDLE_KEY}, lambda: NOW, httpx.MockTransport(never), vaulted=Vaulted(held)
    )
    assert (portfolio, live) == (None, [])
    assert "already in the vault" in capsys.readouterr().out


# ---- Stripe and uptime (F21) ------------------------------------------------------------------------


def test_stripe_and_uptime_can_be_connected(found: Connectables) -> None:
    assert found.plans["stripe"].host == "api.stripe.com"
    assert found.headers["stripe"] == {"Stripe-Version": "2024-06-20"}
    assert found.plans["stripe"].address_check is None  # it fetches no address a person typed
    uptime = found.plans["uptime"]
    assert uptime.spec.keyless
    assert uptime.address_check is not None  # its addresses are checked to be public
    assert uptime.key_headers(SecretStr("")) == {}  # it has no key to place


def test_the_stripe_flag_is_offered_for_import_and_ignored_once_in_the_vault(
    capsys: pytest.CaptureFixture[str],
) -> None:
    keys = flag_keys(paddle_env=None, github_env=None, repos={}, backends={}, stripe_env="STRIPE_TEST")
    assert [(k.id, k.env) for k in keys] == [("zaaheen/stripe", "STRIPE_TEST")]
    vaulted = Vaulted(frozenset({("zaaheen", "stripe")}))
    assert vaulted.stripe("STRIPE_TEST") is False
    assert (
        "--stripe-key-env STRIPE_TEST: Stripe for zaaheen is already in the vault" in capsys.readouterr().out
    )
    assert Vaulted().stripe("STRIPE_TEST") is True
    assert Vaulted().stripe(None) is False


def test_the_dashboard_does_not_read_the_stripe_flag_once_its_key_is_in_the_vault() -> None:
    def never(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not be called
        raise AssertionError(f"read {request.url}")

    ns = dashboard._parser().parse_args(["--stripe-key-env", "STRIPE_TEST"])
    stripe_key = "rk_" + "live_" + "q" * 24  # made up
    portfolio, live = dashboard._real_data(
        ns,
        {"STRIPE_TEST": stripe_key},
        lambda: NOW,
        httpx.MockTransport(never),
        vaulted=Vaulted(frozenset({("zaaheen", "stripe")})),
    )
    assert (portfolio, live) == (None, [])


def _uptime_row(settings: dict[str, object]) -> ConnectionRow:
    return ConnectionRow(
        id=uuid4(),
        tenant_id=TENANT,
        project_id=ZAAHEEN.workspace_id,
        connector="uptime",
        status="live",
        settings=settings,
        connected_by="user:chairman",
        connected_at=NOW,
        rotated_at=None,
        status_by="user:chairman",
        status_at=NOW,
        last_probe_at=NOW,
        last_probe_codes=("probe.keyless", "probe.addresses_public"),
        last_read_at=None,
        last_read_code=None,
        created_at=NOW,
        updated_at=NOW,
    )


def test_an_uptime_connection_is_read_only_at_its_own_addresses(found: Connectables) -> None:
    seen: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    async def lookup(host: str) -> Sequence[str]:
        return ["93.184.216.34"]

    row = _uptime_row(
        {"addresses": ["https://shop.example.com"], "api_addresses": ["https://api.example.com/v1"]}
    )
    assert public_hosts(found.plans["uptime"].spec, row) == {"shop.example.com", "api.example.com"}
    client_for = keyless_client(found, httpx.MockTransport(serve), lookup)

    async def read() -> object:
        async with client_for(row) as http:
            return await found.plans["uptime"].connectable.reader(http, settings_of(row), NOW)

    report = run(read())
    assert isinstance(report, UptimeReport)
    assert [(site.url, site.up) for site in report.sites] == [
        ("https://shop.example.com", True),
        ("https://api.example.com/v1", True),
    ]
    assert [(r.url.host, r.headers["host"]) for r in seen] == [
        ("93.184.216.34", "shop.example.com"),
        ("93.184.216.34", "api.example.com"),
    ]
    with pytest.raises(LookupError):  # a connector with a key is never read without one
        client_for(replace(row, connector="stripe"))


# ---- the import banner ------------------------------------------------------------------------------


class _Importer:
    """Records the list it is asked to sign and import."""

    def __init__(self, done: list[ImportLine] | ConnectVerdict) -> None:
        self.done = done
        self.items: list[list[ImportItem]] = []

    async def options(self, items: Sequence[ImportItem]) -> dict[str, object]:
        self.items.append(list(items))
        return {"challenge": "c"}

    async def signed(
        self,
        items: Sequence[ImportItem],
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        now: datetime,
    ) -> list[ImportLine] | ConnectVerdict:
        assert principal == OWNER  # the person the request acts for
        self.items.append(list(items))
        return self.done


def _import(
    found: Connectables,
    env: dict[str, str],
    *,
    held: frozenset[tuple[str, str]] = frozenset(),
    importer: _Importer | None = None,
    changed: Callable[[], Awaitable[None]] | None = None,
) -> LaptopImport:
    keys = [
        FlagKey("zaaheen", "paddle", "PADDLE_TEST"),
        FlagKey("zaaheen", "github", "GITHUB_TEST", {"repo": "acme/zaaheen"}),
        FlagKey("eva", "github", "GITHUB_TEST", {"repo": "acme/eva"}),
        FlagKey("eva", "supabase", "SUPA_TEST", {"ref": "abcdefghij"}),
        FlagKey("eva", "nothing-here", "NOTHING_TEST"),
    ]

    async def holding() -> frozenset[tuple[str, str]]:
        return held

    async def made() -> Any:
        return importer or _Importer([])

    return LaptopImport(
        keys,
        env,
        found.catalogue,
        WorkspaceDirectory([ZAAHEEN, EVA]),
        held=holding,
        importer=made,
        changed=changed,
    )


def test_the_banner_says_how_each_flags_key_stands_reading_only_its_shape(found: Connectables) -> None:
    env = {"PADDLE_TEST": PADDLE_KEY, "GITHUB_TEST": "ghp_" + "x" * 36}
    offers = run(_import(found, env, held=frozenset({("eva", "github")})).offers())
    assert [(o.id, o.state) for o in offers] == [
        ("zaaheen/paddle", "ready"),
        ("zaaheen/github", "not_usable"),  # a classic token is not a fine-grained one
        ("eva/github", "in_vault"),
        ("eva/supabase", "not_set"),
    ]


def test_only_the_ready_keys_are_signed_with_the_owners_word_only_where_no_write_probe_exists(
    found: Connectables,
) -> None:
    importer = _Importer([])
    imports = _import(found, {"PADDLE_TEST": PADDLE_KEY, "GITHUB_TEST": GH_KEY}, importer=importer)
    word = frozenset({"zaaheen/paddle", "zaaheen/github"})
    run(imports.options(word))
    (items,) = importer.items
    assert [(i.workspace.slug, i.connector, i.attested, i.source) for i in items] == [
        ("zaaheen", "paddle", True, "PADDLE_TEST"),
        ("zaaheen", "github", False, "GITHUB_TEST"),  # its write probe proves it; a word is not signed
        ("eva", "github", False, "GITHUB_TEST"),
    ]
    assert items[2].settings == {"repo": "acme/eva"}
    assert items[0].key.get_secret_value() == PADDLE_KEY  # read by the server process, never sent by a page


def test_a_good_import_starts_the_readers_at_once(found: Connectables) -> None:
    told: list[str] = []

    async def changed() -> None:
        told.append("changed")

    line = ImportLine("zaaheen", "github", "GITHUB_TEST", ConnectOutcome(ConnectVerdict.DONE, "Done."))
    imports = _import(found, {"GITHUB_TEST": GH_KEY}, importer=_Importer([line]), changed=changed)
    assert run(acting_as(OWNER, imports.run(frozenset(), {"id": "c"}, NOW))) == [line]
    assert told == ["changed"]
    refused = _import(found, {"GITHUB_TEST": GH_KEY}, importer=_Importer(ConnectVerdict.PASSKEY_FAILED))
    assert run(acting_as(OWNER, refused.run(frozenset(), None, NOW))) is ConnectVerdict.PASSKEY_FAILED


# ---- the wiring ---------------------------------------------------------------------------------


class _Laptop:
    """The switches' database and Windows Hello, standing in."""

    def __init__(self, db: Database | None = None) -> None:
        self.db = db or Database(_Pool())  # type: ignore[arg-type]  # a stand-in pool
        self.purposes: list[str] = []

    async def database(self) -> Database:
        return self.db

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        self.purposes.append(purpose)
        return {"challenge": "c"}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        return NOW


def _wiring(found: Connectables, **extra: Any) -> ConnectionsWiring:
    return ConnectionsWiring(
        found,
        _Laptop(),
        TENANT,
        WorkspaceDirectory([ZAAHEEN, EVA]),
        clock=lambda: NOW,
        **{"keyring": RING, **extra},
    )


def test_the_board_offers_every_connectable_service_and_shows_only_real_cards(found: Connectables) -> None:
    board = _wiring(found).board(SamplePortfolio(NOW))
    detail = board.project("zaaheen")
    assert detail is not None
    assert all(not card.sample for card in detail.cards)  # no --demo: sample cards are left out
    titles = {card.id for card in detail.cards}
    assert {"paddle", "github", "supabase", "heartbeats"} <= titles
    assert detail.project.live is False
    demo = _wiring(found, demo=True).board(SamplePortfolio(NOW)).project("zaaheen")
    assert demo is not None
    assert any(card.sample for card in demo.cards)


def test_the_desk_has_every_connectable_service_and_the_banner_only_with_flags_keys(
    found: Connectables,
) -> None:
    plain = _wiring(found).desk()
    assert set(plain.catalogue) == set(found.plans)
    assert plain.importer is None
    keys = [FlagKey("zaaheen", "github", "GITHUB_TEST", {"repo": "acme/z"})]
    assert _wiring(found, keys=keys, env={"GITHUB_TEST": GH_KEY}).desk().importer is not None


def test_without_the_database_option_there_is_no_wiring(found: Connectables) -> None:
    ns = dashboard._parser().parse_args([])
    made = connections_for(
        ns, {}, REGISTRY, plugins_root=ROOT, laptop=None, directory=WorkspaceDirectory([]), tenant=TENANT,
        off=frozenset(), keyring=None, clock=lambda: NOW, transport=None, repos={}, backends={},
    )  # fmt: skip
    assert made is None
    wired = connections_for(
        ns, {}, REGISTRY, plugins_root=ROOT, laptop=_Laptop(), directory=WorkspaceDirectory([ZAAHEEN]),
        tenant=TENANT, off=frozenset(), keyring=RING, clock=lambda: NOW, transport=None, repos={},
        backends={},
    )  # fmt: skip
    assert isinstance(wired, ConnectionsWiring)


def test_without_the_vaults_master_key_the_reader_does_not_start(
    found: Connectables, capsys: pytest.CaptureFixture[str]
) -> None:
    wiring = _wiring(found, keyring=None)
    wiring.board(SamplePortfolio(NOW))
    run(wiring.start())
    assert "no vault master key" in capsys.readouterr().out
    run(wiring.close())


def test_a_database_not_ready_at_start_is_tried_again_until_the_reader_starts(
    found: Connectables, capsys: pytest.CaptureFixture[str]
) -> None:
    """8 Dec 2026: the database was still starting and the reader gave up for good; now it keeps trying."""
    waits: list[float] = []

    class _Starting(_Laptop):
        tries = 0

        async def database(self) -> Database:
            self.tries += 1
            if self.tries <= 2:
                raise StoreError(StoreErrorCode.UNAVAILABLE, "starting")
            return self.db

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    async def go() -> bool:
        wiring = ConnectionsWiring(
            found, _Starting(), TENANT, WorkspaceDirectory([]), keyring=RING, clock=lambda: NOW, sleep=sleep
        )
        wiring.board(SamplePortfolio(NOW))
        await wiring.start()
        for _ in range(10):
            await asyncio.sleep(0)
        started = wiring._manager is not None and wiring._task is not None and not wiring._task.done()
        await wiring.close()
        return started

    assert run(go())
    assert waits == [10.0, 30.0]
    printed = capsys.readouterr()
    assert "are read from the vault" in printed.out
    assert "connector reader is waiting for the laptop database" in printed.out
    assert "connector reader started" in printed.out


def test_closing_while_the_database_is_not_ready_stops_the_waiting(found: Connectables) -> None:
    class _Down(_Laptop):
        async def database(self) -> Database:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    async def go() -> bool:
        wiring = ConnectionsWiring(
            found, _Down(), TENANT, WorkspaceDirectory([]), keyring=RING, clock=lambda: NOW
        )
        wiring.board(SamplePortfolio(NOW))
        await wiring.start()
        await asyncio.sleep(0)
        await wiring.close()
        return wiring._manager is None and wiring._task is None

    assert run(go())


def test_without_a_vault_key_no_connection_key_opens_for_the_name_check(found: Connectables) -> None:
    wiring = _wiring(found, keyring=None)
    with pytest.raises(LookupError):
        run(wiring.open_key(_uptime_row({})))


def test_the_reader_starts_with_the_app_and_stops_with_it(found: Connectables) -> None:
    async def go() -> bool:
        wiring = _wiring(found)
        wiring.board(SamplePortfolio(NOW))
        await wiring.start()
        await asyncio.sleep(0)  # its first round runs (the stand-in database lists nothing)
        await wiring.changed()  # a connection changed: it checks again at once
        running = wiring._task is not None and not wiring._task.done()
        await wiring.close()
        return running and wiring._task is None

    assert run(go())


def test_a_change_wakes_every_listener_even_before_the_reader_runs(found: Connectables) -> None:
    woken: list[str] = []
    wiring = _wiring(found)
    wiring.on_change(lambda: woken.append("product documents"))  # read again at once (G25)
    run(wiring.changed())
    assert woken == ["product documents"]


def test_a_change_that_took_tells_the_reader_and_a_refused_one_does_not() -> None:
    told: list[str] = []

    class _Control:
        def __init__(self, verdict: ConnectVerdict) -> None:
            self.verdict = verdict

        async def disconnect(self, connector: str, **_: Any) -> ConnectOutcome:
            return ConnectOutcome(self.verdict, "x")

    async def changed() -> None:
        told.append("changed")

    def later(verdict: ConnectVerdict) -> _Later:
        async def made() -> Any:
            return _Control(verdict)

        return _Later(made, changed)

    me: dict[str, Any] = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": NOW}
    run(later(ConnectVerdict.NOT_CONNECTED).disconnect("github", **me))
    assert told == []
    run(later(ConnectVerdict.DONE).disconnect("github", **me))
    assert told == ["changed"]


def test_a_key_that_can_now_write_is_pushed_to_the_phone_without_any_secret(found: Connectables) -> None:
    sent: list[httpx.Request] = []

    def ntfy(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={})

    topic = SecretStr("t-" + "q" * 20)
    wiring = _wiring(found, topic=topic, transport=httpx.MockTransport(ntfy))
    run(wiring._now_writes(_row("github", project=EVA.workspace_id)))
    (push,) = sent
    assert push.headers["Priority"] == "high"
    assert "GitHub key can now change things" in push.headers["Title"]
    assert "for Eva" in push.content.decode()
    silent = _wiring(found)  # no topic: nothing is sent
    run(silent._now_writes(_row("github")))
    assert len(sent) == 1


def test_the_daily_recheck_runs_the_write_probe_again(found: Connectables) -> None:
    def vendor(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401 if request.method == "POST" else 200, json={})

    wiring = _wiring(found, transport=httpx.MockTransport(vendor))
    result = run(wiring._recheck(_row("healthchecks"), SecretStr(HC_KEY)))
    assert (result.probe, result.verdict) == (ProbeKind.WRITE, ProbeVerdict.REFUSED_AS_EXPECTED)
    gone = run(wiring._recheck(_row("nothing-here"), SecretStr(HC_KEY)))
    assert gone.verdict is not ProbeVerdict.REFUSED_AS_EXPECTED


def test_the_reader_starts_after_the_dashboards_jobs_and_stops_before_them(found: Connectables) -> None:
    order: list[str] = []

    class _Wiring(ConnectionsWiring):
        async def start(self) -> None:
            order.append("wiring start")

        async def close(self) -> None:
            order.append("wiring close")

    async def first() -> None:
        order.append("jobs start")

    async def last() -> None:
        order.append("jobs close")

    wiring = _Wiring(found, _Laptop(), TENANT, WorkspaceDirectory([]), keyring=None, clock=lambda: NOW)
    start, close = joined_start(first, wiring), joined_close(wiring, last)
    assert start is not None
    assert close is not None
    run(start())
    run(close())
    assert order == ["jobs start", "wiring start", "wiring close", "jobs close"]
    assert joined_start(first, None) is first
    assert joined_close(None, last) is last


def _row(
    connector: str, *, settings: dict[str, object] | None = None, project: UUID | None = None
) -> ConnectionRow:
    then = NOW - timedelta(days=1)
    return ConnectionRow(
        id=uuid4(),
        tenant_id=TENANT,
        project_id=project or ZAAHEEN.workspace_id,
        connector=connector,
        status="live",
        settings=settings or {},
        connected_by="user:chairman",
        connected_at=then,
        rotated_at=None,
        status_by="user:chairman",
        status_at=then,
        last_probe_at=then,
        last_probe_codes=(),
        last_read_at=None,
        last_read_code=None,
        created_at=then,
        updated_at=then,
    )


def test_no_key_reaches_the_console(found: Connectables, capsys: pytest.CaptureFixture[str]) -> None:
    run(_import(found, {"PADDLE_TEST": PADDLE_KEY}).offers())
    printed = capsys.readouterr()
    for key in (PADDLE_KEY, GH_KEY, HC_KEY):
        assert key not in printed.out + printed.err
    assert json.dumps({}) == "{}"


# ---- mailboxes (ADR-045 E1) ------------------------------------------------------------------------


def _email(laptop: _Laptop, keyring: Keyring | None = None) -> EmailWiring:
    return EmailWiring(oauth_specs(REGISTRY, ROOT), laptop.database, laptop, TENANT, keyring=keyring,
                       clock=lambda: NOW)  # fmt: skip


def test_mailboxes_join_the_desk_and_their_reader_starts_and_stops_with_the_wiring(
    found: Connectables, capsys: pytest.CaptureFixture[str]
) -> None:
    wiring = _wiring(found, email=_email(_Laptop()))
    desk = wiring.desk()
    assert "gmail" in desk.catalogue
    assert desk.oauth is not None
    wiring.board(SamplePortfolio(NOW))
    run(wiring.start())
    run(wiring.close())
    assert "connected mailboxes are not read" in capsys.readouterr().out  # this one had no master key


def test_with_no_sign_in_connector_there_is_no_mailbox_part(found: Connectables) -> None:
    empty = EmailWiring({}, _Laptop().database, _Laptop(), TENANT, keyring=RING, clock=lambda: NOW)
    assert _wiring(found, email=empty).email is None


def test_connections_for_wires_the_mailboxes_too() -> None:
    ns = dashboard._parser().parse_args([])
    wired = connections_for(
        ns, {}, REGISTRY, plugins_root=ROOT, laptop=_Laptop(), directory=WorkspaceDirectory([ZAAHEEN]),
        tenant=TENANT, off=frozenset(), keyring=RING, clock=lambda: NOW, transport=None, repos={},
        backends={},
    )  # fmt: skip
    assert wired is not None
    assert wired.email is not None
    assert set(wired.email.plans) == {"gmail", "outlook"}


def test_the_key_reader_never_lists_a_sign_in_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    async def live(_: StoreLedger) -> list[ConnectionRow]:
        return [connection_row("stripe"), connection_row("gmail")]

    monkeypatch.setattr(StoreLedger, "live", live)
    ledger = KeyedLedger(Database(_Pool()).scoped(TENANT), frozenset({"stripe"}))  # type: ignore[arg-type]
    assert [row.connector for row in run(ledger.live())] == ["stripe"]


# ---- the key already saved on this server ------------------------------------------------------------


def test_the_saved_healthchecks_key_is_the_one_monitoring_reads_from_the_environment() -> None:
    saved = ServerSavedKeys({"HC_TEST": f" {HC_KEY} ", "BAD": "two words"}, {"healthchecks": "HC_TEST"})

    def key(keys: ServerSavedKeys, connector: str = "healthchecks") -> SavedKey | None:
        return run(keys.saved(connector, EVA, None))

    # The same key for every project, with no end date of its own.
    assert (
        key(saved) == SavedKey(SecretStr(HC_KEY)) == run(saved.saved("healthchecks", ZAAHEEN, {"tag": "x"}))
    )
    assert key(saved, "github") is None  # only the connectors named
    assert key(saved, "stripe") is None
    assert key(ServerSavedKeys({}, {"healthchecks": "HC_TEST"})) is None  # not set
    assert key(ServerSavedKeys({"BAD": "two words"}, {"healthchecks": "BAD"})) is None
    assert key(ServerSavedKeys({"HC_TEST": HC_KEY}, {"healthchecks": None})) is None


def test_a_github_key_is_looked_for_by_project_and_repository() -> None:
    asked: list[tuple[str, object]] = []

    class _GitHub:
        async def saved(self, workspace: WorkspaceRow, settings: object) -> SavedKey | None:
            asked.append((workspace.slug, settings))
            return SavedKey(SecretStr(GH_KEY), NOW)

    keys = ServerSavedKeys({}, {}, _GitHub())  # type: ignore[arg-type]  # the one part it uses
    assert run(keys.saved("github", EVA, {"repo": "acme/eva"})) == SavedKey(SecretStr(GH_KEY), NOW)
    assert asked == [("eva", {"repo": "acme/eva"})]


def test_connections_for_offers_the_healthchecks_key_monitoring_reads(found: Connectables) -> None:
    ns = dashboard._parser().parse_args(["--healthchecks-key-env", "HC_TEST"])
    wired = connections_for(
        ns, {"HC_TEST": HC_KEY}, REGISTRY, plugins_root=ROOT, laptop=_Laptop(),
        directory=WorkspaceDirectory([ZAAHEEN]), tenant=TENANT, off=frozenset(), keyring=RING,
        clock=lambda: NOW, transport=None, repos={}, backends={},
    )  # fmt: skip
    assert wired is not None
    assert run(wired.desk().saved_key("healthchecks", ZAAHEEN)) == SavedKey(SecretStr(HC_KEY))
    assert run(_wiring(found).desk().saved_key("healthchecks", ZAAHEEN)) is None  # none handed in


def test_a_connect_with_the_saved_key_reaches_the_control_as_saved() -> None:
    seen: list[dict[str, Any]] = []

    class _Control:
        async def connect_options(self, *args: Any, **kw: Any) -> dict[str, object]:
            seen.append(kw)
            return {"challenge": "x"}

        async def connect(self, *args: Any, **kw: Any) -> ConnectOutcome:
            seen.append(kw)
            return ConnectOutcome(ConnectVerdict.NOT_ALLOWED, "x")

    async def made() -> Any:
        return _Control()

    async def changed() -> None:
        return None

    later = _Later(made, changed)
    key = SecretStr(HC_KEY)
    run(later.connect_options("healthchecks", {}, key, saved=True))
    run(later.connect("healthchecks", {}, key, None, principal=OWNER, channel=Channel.DASHBOARD, now=NOW,
                      saved=True))  # fmt: skip
    assert [kw["saved"] for kw in seen] == [True, True]
