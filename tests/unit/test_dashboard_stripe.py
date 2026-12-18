"""Zaaheen's Stripe Revenue card on the dashboard: live, hourly, never the key, and not connected on failure.

A pretend Stripe (``tests.fixtures.stripe_world``) answers on ``httpx.MockTransport``;
no real request is ever made and no real key is ever used.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.api import SamplePortfolio
from agentzaaheen.core.api.views import Card
from agentzaaheen.core.sdk import Payment, RevenueBatch, Subscription
from agentzaaheen.plugins.connectors.stripe import StripeRead
from tests.fixtures import stripe_world as world
from tools import dashboard, dashboard_stripe
from tools.dashboard_reread import HourlyReads, Reread

FAKE_KEY = "rk_" + "live_" + "q" * 24  # built here, never a real key
LATER = world.NOW + timedelta(minutes=1)


class Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def ui(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    return tmp_path


def _start(
    ui: Path, transport: httpx.AsyncBaseTransport, environ: dict[str, str], clock: Clock, *extra: str
) -> tuple[int, list[FastAPI]]:
    apps: list[FastAPI] = []
    code = dashboard.main(
        ["--stripe-key-env", "S", *extra],
        static_dir=ui,
        serve=lambda app, _h, _p: apps.append(app),
        environ=environ,
        transport=transport,
        clock=clock,
    )
    return code, apps


def _cards(app: FastAPI, project: str = "zaaheen") -> dict[str, dict[str, object]]:
    detail = TestClient(app, base_url="http://127.0.0.1").get(f"/api/workspaces/{project}").json()
    return {card["id"]: card for card in detail["cards"]}


def _values(card: dict[str, object]) -> dict[str, object]:
    metrics = card["metrics"]
    assert isinstance(metrics, list)
    return {m["label"]: m["value"] for m in metrics}


def test_live_mode_shows_real_stripe_numbers_on_zaaheen_only_and_never_the_key(
    ui: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stripe = world.StripeWorld()
    code, apps = _start(ui, httpx.MockTransport(stripe.serve), {"S": FAKE_KEY}, Clock(LATER))
    assert code == 0
    out = capsys.readouterr().out
    assert "read 9 Stripe subscriptions, 6 payment attempts and 3 refunds" in out
    assert "real numbers from Stripe for Zaaheen" in out
    assert FAKE_KEY not in out
    assert {r.url.host for r in stripe.requests} == {"api.stripe.com"}
    assert {r.method for r in stripe.requests} == {"GET"}

    card = _cards(apps[0])["stripe"]
    assert card["sample"] is False
    assert card["freshness"] == "fresh"
    assert (card["title"], card["source"]) == ("Revenue", "Stripe (live)")
    values = _values(card)
    assert values["MRR (AED)"] == {"kind": "money", "minor": 150_000, "currency": "AED"}  # home first
    assert values["MRR (USD)"] == {"kind": "money", "minor": 2_000, "currency": "USD"}
    assert values["Active subscribers"] == {"kind": "count", "value": 4}
    assert values["Trials"] == {"kind": "count", "value": 1}
    assert values["Failed payments"] == {"kind": "count", "value": 1}
    assert values["Refunds"] == {"kind": "count", "value": 2}
    # The one-off session paid without an invoice has no known tax, so no ex-tax total is guessed.
    assert values["Revenue excl. tax"] == {"kind": "unknown", "reason": "revenue.tax_not_known"}
    # Every other project keeps its own cards; the Paddle card stays sample.
    assert _cards(apps[0])["paddle"]["sample"] is True
    assert all("stripe" not in _cards(apps[0], p) for p in ("eva",))


def test_the_ex_tax_total_shows_when_every_tax_is_known() -> None:
    charges = [c for c in world.CHARGES if c["id"] not in {world.sid("ch", 4), world.sid("ch", 7)}]
    refunds = [r for r in world.REFUNDS if r["id"] != world.sid("re", 3)]
    stripe = world.StripeWorld(charges=charges, refunds=refunds)
    key = SecretStr(FAKE_KEY)
    read = asyncio.run(dashboard_stripe.read_stripe(key, world.NOW, httpx.MockTransport(stripe.serve)))
    card = dashboard_stripe.stripe_card(read, world.NOW, Clock(LATER))()
    values = {m.label: m.value.model_dump() for m in card.metrics}
    # 52 500 - 2 500 tax + 480 000 - (52 500 - 2 500) - 5 000 = 475 000 AED; USD 2 000 with no tax.
    assert values["Revenue excl. tax (AED)"] == {"kind": "money", "minor": 475_000, "currency": "AED"}
    assert values["Revenue excl. tax (USD)"] == {"kind": "money", "minor": 2_000, "currency": "USD"}


def test_payments_are_read_only_from_the_start_of_this_month(ui: Path) -> None:
    stripe = world.StripeWorld()
    assert _start(ui, httpx.MockTransport(stripe.serve), {"S": FAKE_KEY}, Clock(LATER))[0] == 0
    dated = [
        r
        for r in stripe.requests
        if r.url.path in {"/v1/charges", "/v1/refunds"} and r.url.params["limit"] == "100"
    ]
    newest = [r for r in stripe.requests if r.url.params["limit"] == "10"]
    assert "created[gte]" not in newest[0].url.params  # the last payment may be older than this month
    assert {r.url.params["created[gte]"] for r in dated} == {str(int(world.MONTH_START.timestamp()))}


def test_live_numbers_turn_unknown_once_they_are_old(ui: Path) -> None:
    clock = Clock(world.NOW)
    code, apps = _start(ui, httpx.MockTransport(world.StripeWorld().serve), {"S": FAKE_KEY}, clock)
    assert code == 0
    clock.now = world.NOW + dashboard_stripe.STRIPE_SCHEDULE * 3
    card = _cards(apps[0])["stripe"]
    assert card["freshness"] == "stale"
    assert {v["kind"] for v in _values(card).values()} == {"unknown"}  # type: ignore[index]


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_key_explains_itself_and_leaves_the_card_not_connected(
    ui: Path, status: int, capsys: pytest.CaptureFixture[str]
) -> None:
    refused = httpx.MockTransport(lambda _r: httpx.Response(status, json={"error": {"message": FAKE_KEY}}))
    code, apps = _start(ui, refused, {"S": FAKE_KEY}, Clock(world.NOW))
    assert code == 0  # the dashboard still starts
    said = capsys.readouterr()
    assert "the Stripe read failed with net.auth at GET /v1/subscriptions" in said.out
    assert "What to do:" in said.out
    assert "real numbers from Stripe" not in said.out
    assert FAKE_KEY not in said.out + said.err
    (failed,) = _events(said.err, "stripe_read_failed")
    assert (failed["code"], failed["http_status"], failed["source"]) == ("net.auth", status, "Stripe")
    assert "stays not connected" in str(failed["what"])
    assert _cards(apps[0])["stripe"]["sample"] is True


def _events(err: str, name: str) -> list[dict[str, object]]:
    lines = [json.loads(raw) for raw in err.splitlines() if raw.startswith("{")]
    return [line for line in lines if line.get("event") == name]


def test_a_good_read_logs_totals_only(ui: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _start(ui, httpx.MockTransport(world.StripeWorld().serve), {"S": FAKE_KEY}, Clock(LATER))[0] == 0
    err = capsys.readouterr().err
    (done,) = _events(err, "stripe_read_done")
    assert (done["subscriptions"], done["payments"], done["refunds"]) == (9, 6, 3)
    assert FAKE_KEY not in err
    # Timestamps and trace ids are ours, not Stripe's, and may hold any digits ("...42.525006Z").
    ours = {"timestamp", "trace_id", "span_id"}
    lines = [json.loads(raw) if raw.startswith("{") else raw for raw in err.splitlines()]
    said = "\n".join(
        json.dumps({k: v for k, v in line.items() if k not in ours}) if isinstance(line, dict) else line
        for line in lines
    )
    for private in ("cus_", "sub_", "ch_Fake", "52500", "Never Read"):
        assert private not in said  # no customer, subscription, charge or amount in any log line


@pytest.mark.parametrize(("environ", "words"), [({}, "S is not set"), ({"S": "rk live"}, "spaces or")])
def test_a_missing_or_unusable_key_never_reads_and_still_starts(
    ui: Path, environ: dict[str, str], words: str, capsys: pytest.CaptureFixture[str]
) -> None:
    stripe = world.StripeWorld()
    code, apps = _start(ui, httpx.MockTransport(stripe.serve), environ, Clock(world.NOW))
    assert code == 0
    assert words in capsys.readouterr().out
    assert stripe.requests == []
    assert _cards(apps[0])["stripe"]["sample"] is True


def test_a_reread_that_fails_keeps_the_last_read_and_the_next_one_refreshes() -> None:
    clock = Clock(world.NOW)
    stripe = world.StripeWorld()
    down = {"now": False}

    def serve(request: httpx.Request) -> httpx.Response:  # a revoked key: refused at once, never retried
        return httpx.Response(401) if down["now"] else stripe.serve(request)

    reads: list[Reread] = []
    portfolio = dashboard_stripe.stripe_portfolio(
        SamplePortfolio(world.NOW),
        "S",
        {"S": FAKE_KEY},
        clock=clock,
        transport=httpx.MockTransport(serve),
        reads=reads,
    )
    assert [r.source for r in reads] == ["Stripe"]

    def card() -> Card:
        detail = portfolio.project("zaaheen")
        assert detail is not None
        return next(c for c in detail.cards if c.id == "stripe")

    down["now"] = True
    clock.now = world.NOW + timedelta(minutes=90)
    asyncio.run(HourlyReads(reads).round())
    assert card().freshness.value == "fresh"  # the last good read, still within two hours
    assert card().last_success_at == world.NOW
    down["now"] = False
    clock.now = world.NOW + timedelta(hours=3)
    asyncio.run(HourlyReads(reads).round())
    assert card().last_success_at == clock.now


def test_switched_off_stripe_is_never_read(ui: Path, capsys: pytest.CaptureFixture[str]) -> None:
    stripe = world.StripeWorld()
    ns = dashboard._parser().parse_args(["--stripe-key-env", "S"])
    portfolio, live = dashboard._real_data(
        ns, {"S": FAKE_KEY}, Clock(world.NOW), httpx.MockTransport(stripe.serve), off=frozenset({"stripe"})
    )
    assert (portfolio, live) == (None, [])
    assert stripe.requests == []
    assert "stripe is switched off" in capsys.readouterr().out


def test_the_customize_page_shows_stripe_feeding_zaaheen(ui: Path) -> None:
    code, apps = _start(ui, httpx.MockTransport(world.StripeWorld().serve), {"S": FAKE_KEY}, Clock(LATER))
    assert code == 0
    page = TestClient(apps[0], base_url="http://127.0.0.1").get("/api/registry").json()
    stripe = next(c for c in page["connectors"] if c["id"] == "stripe")
    assert [(u["project_id"], u["status"]) for u in stripe["uses"]] == [("zaaheen", "live")]
    assert stripe["endpoints"] == [
        "GET /v1/subscriptions",
        "GET /v1/charges",
        "GET /v1/refunds",
        "GET /v1/disputes",
        "GET /v1/customers",
    ]


# ---------------------------------------------------------------- the home currency and the flag


def _read(subs: tuple[Subscription, ...] = (), pays: tuple[Payment, ...] = ()) -> StripeRead:
    batch = RevenueBatch(source="stripe", subscriptions=subs, payments=pays, fetched_at=world.NOW)
    return StripeRead(batch, frozenset())


def test_the_home_currency_comes_from_the_data_and_the_flag_only_without_any() -> None:
    usd_sub = world.EXPECTED_SUBSCRIPTIONS[-1]
    assert dashboard_stripe.home_currency(_read(subs=world.EXPECTED_SUBSCRIPTIONS)) == "AED"
    assert dashboard_stripe.home_currency(_read(subs=(usd_sub,))) == "USD"
    assert dashboard_stripe.home_currency(_read(pays=(world.EXPECTED_PAYMENTS[1],))) == "USD"
    assert dashboard_stripe.home_currency(_read(), "SAR") == "SAR"
    last = StripeRead(_read().batch, frozenset(), last_payment=world.EXPECTED_PAYMENTS[1])
    assert dashboard_stripe.home_currency(last) == "USD"
    empty = dashboard_stripe.stripe_card(_read(), world.NOW, Clock(LATER), "SAR")()
    assert {m.label: m.value.model_dump() for m in empty.metrics}["Revenue this month"] == {
        "kind": "money",
        "minor": 0,
        "currency": "SAR",
    }


# ---------------------------------------------------------------- a business of one-off sessions


def _bookings_card(stripe: world.StripeWorld, clock: Clock | None = None) -> Card:
    key = SecretStr(FAKE_KEY)
    read = asyncio.run(dashboard_stripe.read_stripe(key, world.NOW, httpx.MockTransport(stripe.serve)))
    return dashboard_stripe.stripe_card(read, world.NOW, clock or Clock(LATER))()


def _plain(card: Card) -> dict[str, tuple[dict[str, object], str | None]]:
    return {m.label: (m.value.model_dump(), m.detail) for m in card.metrics}


def test_without_subscriptions_the_card_shows_bookings_not_mrr() -> None:
    # An account with no subscriptions and one older one-off payment (made-up values).
    card = _plain(_bookings_card(world.bookings_world()))
    assert list(card) == [
        "Revenue this month",
        "Revenue excl. tax",
        "Payments this month",
        "Refunds this month",
        "Failed payments this month",
        "Last payment",
        "Disputes (open)",
    ]
    aed_zero = {"kind": "money", "minor": 0, "currency": "AED"}  # a real 0: nothing paid this month
    assert card["Revenue this month"] == (aed_zero, "Tax included, after refunds")
    assert card["Revenue excl. tax"] == (aed_zero, "This month")
    assert card["Payments this month"][0] == {"kind": "count", "value": 0}
    assert card["Refunds this month"][0] == {"kind": "count", "value": 0}
    assert card["Failed payments this month"][0] == {"kind": "count", "value": 0}
    # The October payment is older than this month's read, and still found.
    assert card["Last payment"] == (
        {"kind": "money", "minor": 75_000, "currency": "AED"},
        "12 Oct 2026 (UTC)",
    )
    assert card["Disputes (open)"][0] == {"kind": "count", "value": 0}
    assert not {"MRR", "Active subscribers", "Trials"} & set(card)


def test_bookings_this_month_count_payments_refunds_and_failures() -> None:
    paid = world.charge(21, "succeeded", 75_000, world.ts(2))  # a session, no invoice: tax not known
    taxed = world.charge(22, "succeeded", 52_500, world.ts(3), bill=world.invoice(22, None, 52_500, 2_500))
    declined = world.charge(23, "failed", 75_000, world.ts(4), failure_code="card_declined")
    charges = [declined, taxed, paid, world.BOOKING]
    refunds = [world.refund(21, "succeeded", 75_000, world.ts(4, 12), paid)]
    card = _plain(_bookings_card(world.bookings_world(charges, refunds)))
    # 129 900 + 52 500 - 129 900 refunded = 52 500 AED, tax included.
    assert card["Revenue this month"][0] == {"kind": "money", "minor": 52_500, "currency": "AED"}
    # The untaxed session was refunded in full, but its tax was never known: no ex-tax total is guessed.
    assert card["Revenue excl. tax"][0] == {"kind": "unknown", "reason": "revenue.tax_not_known"}
    assert card["Payments this month"][0] == {"kind": "count", "value": 2}
    assert card["Refunds this month"][0] == {"kind": "count", "value": 1}
    assert card["Failed payments this month"][0] == {"kind": "count", "value": 1}
    newest_paid = {"kind": "money", "minor": 52_500, "currency": "AED"}  # the declined one is newer
    assert card["Last payment"][0] == newest_paid


def test_bookings_ex_tax_shows_when_every_tax_is_known() -> None:
    taxed = world.charge(22, "succeeded", 52_500, world.ts(3), bill=world.invoice(22, None, 52_500, 2_500))
    card = _plain(_bookings_card(world.bookings_world([taxed, world.BOOKING])))
    assert card["Revenue excl. tax"][0] == {"kind": "money", "minor": 50_000, "currency": "AED"}


def test_an_account_with_no_payment_ever_says_so_and_never_shows_a_zero_payment() -> None:
    card = _plain(_bookings_card(world.bookings_world(charges=[])))
    assert card["Last payment"][0] == {"kind": "unknown", "reason": "revenue.no_payments_yet"}


def test_unknown_last_payment_and_disputes_stay_unknown() -> None:
    declined = [world.charge(n, "failed", 1_000, world.ts(n)) for n in (3, 2, 1)]
    stripe = world.bookings_world(charges=declined)

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/disputes":
            return httpx.Response(403)  # a key without Disputes read
        return stripe.serve(request)

    key = SecretStr(FAKE_KEY)
    read = asyncio.run(dashboard_stripe.read_stripe(key, world.NOW, httpx.MockTransport(serve)))
    card = _plain(dashboard_stripe.stripe_card(read, world.NOW, Clock(LATER))())
    assert card["Last payment"][0] == {"kind": "unknown", "reason": "revenue.last_payment_not_known"}
    assert card["Disputes (open)"][0] == {"kind": "unknown", "reason": "revenue.disputes_not_known"}


def test_an_old_bookings_read_is_unknown_everywhere() -> None:
    card = _bookings_card(world.bookings_world(), Clock(world.NOW + dashboard_stripe.STRIPE_SCHEDULE * 3))
    assert card.freshness.value == "stale"
    assert {m.value.kind for m in card.metrics} == {"unknown"}


def test_with_subscriptions_the_card_keeps_its_rows_and_adds_the_last_payment_and_disputes() -> None:
    card = _plain(_bookings_card(world.StripeWorld()))
    assert list(card) == [
        "MRR (AED)",
        "MRR (USD)",
        "Active subscribers",
        "Trials",
        "Failed payments",
        "Refunds",
        "Revenue excl. tax",
        "Last payment",
        "Disputes (open)",
    ]
    assert card["Last payment"] == ({"kind": "money", "minor": 2_000, "currency": "USD"}, "04 Dec 2026 (UTC)")
    assert card["Disputes (open)"][0] == {"kind": "count", "value": 2}


def test_the_currency_flag_takes_three_letters_only() -> None:
    assert dashboard._parser().parse_args(["--stripe-currency", "sar"]).stripe_currency == "SAR"
    assert dashboard._parser().parse_args([]).stripe_currency == "AED"
    with pytest.raises(SystemExit):
        dashboard._parser().parse_args(["--stripe-currency", "dirham"])


def test_without_a_reread_list_the_card_shows_the_read_at_start_only() -> None:
    stripe = world.StripeWorld()
    portfolio = dashboard_stripe.stripe_portfolio(
        SamplePortfolio(world.NOW),
        "S",
        {"S": FAKE_KEY},
        clock=Clock(world.NOW),
        transport=httpx.MockTransport(stripe.serve),
    )
    detail = portfolio.project("zaaheen")
    assert detail is not None
    card = next(c for c in detail.cards if c.id == "stripe")
    assert card.last_success_at == world.NOW  # read once at start, nothing scheduled to read it again
