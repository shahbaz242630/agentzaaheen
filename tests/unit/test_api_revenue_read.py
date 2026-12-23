"""The Revenue card that fits the business: subscriptions, or one-off sales (``core.api.revenue_read``).

Read the way a connected Stripe is (``connect.py``'s reader through the core's
client) from a pretend Stripe on ``httpx.MockTransport``; no real request is
ever made and no real key is ever used.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api.live import build_card
from agentzaaheen.core.api.revenue_read import home_currency
from agentzaaheen.core.api.views import Card
from agentzaaheen.core.net import JsonClient, NetPolicy
from agentzaaheen.core.sdk import Payment, RevenueBatch, RevenueRead, Subscription
from agentzaaheen.plugins.connectors.stripe import ALLOWED_HOSTS, LIVE_BASE_URL
from agentzaaheen.plugins.connectors.stripe.connect import CONNECTABLE, HEADERS, RECIPE, key_headers
from tests.fixtures import stripe_world as world

FAKE_KEY = "rk_" + "live_" + "q" * 24  # built here, never a real key
LATER = world.NOW + timedelta(minutes=1)
HOUR = timedelta(hours=1)


def _read_from(serve: Callable[[httpx.Request], httpx.Response]) -> RevenueRead:
    async def body() -> RevenueRead:
        async with JsonClient(
            LIVE_BASE_URL,
            policy=NetPolicy(allowed_hosts=ALLOWED_HOSTS),
            headers=HEADERS,
            secret_headers=key_headers(SecretStr(FAKE_KEY)),
            transport=httpx.MockTransport(serve),
        ) as http:
            found = await CONNECTABLE.reader(http, {}, world.NOW)
        assert isinstance(found, RevenueRead)
        return found

    return asyncio.run(body())


def _card(read: RevenueRead, now: datetime = LATER, currency: str | None = None) -> Card:
    recipe = RECIPE.model_copy(update={"currency": currency})
    return build_card(recipe, read, read_at=world.NOW, schedule=HOUR, now=now)


def test_the_ex_tax_total_shows_when_every_tax_is_known() -> None:
    charges = [c for c in world.CHARGES if c["id"] not in {world.sid("ch", 4), world.sid("ch", 7)}]
    refunds = [r for r in world.REFUNDS if r["id"] != world.sid("re", 3)]
    stripe = world.StripeWorld(charges=charges, refunds=refunds)
    read = _read_from(stripe.serve)
    card = _card(read)
    values = {m.label: m.value.model_dump() for m in card.metrics}
    # 52 500 - 2 500 tax + 480 000 - (52 500 - 2 500) - 5 000 = 475 000 AED; USD 2 000 with no tax.
    assert values["Revenue excl. tax (AED)"] == {"kind": "money", "minor": 475_000, "currency": "AED"}
    assert values["Revenue excl. tax (USD)"] == {"kind": "money", "minor": 2_000, "currency": "USD"}


def test_payments_are_read_only_from_the_start_of_this_month() -> None:
    stripe = world.StripeWorld()
    _read_from(stripe.serve)
    dated = [
        r
        for r in stripe.requests
        if r.url.path in {"/v1/charges", "/v1/refunds"} and r.url.params["limit"] == "100"
    ]
    newest = [r for r in stripe.requests if r.url.params["limit"] == "10"]
    assert "created[gte]" not in newest[0].url.params  # the last payment may be older than this month
    assert {r.url.params["created[gte]"] for r in dated} == {str(int(world.MONTH_START.timestamp()))}


# ---------------------------------------------------------------- the home currency


def _read(subs: tuple[Subscription, ...] = (), pays: tuple[Payment, ...] = ()) -> RevenueRead:
    batch = RevenueBatch(source="stripe", subscriptions=subs, payments=pays, fetched_at=world.NOW)
    return RevenueRead(batch, frozenset())


def test_the_home_currency_comes_from_the_data_and_the_fallback_only_without_any() -> None:
    usd_sub = world.EXPECTED_SUBSCRIPTIONS[-1]
    assert home_currency(_read(subs=world.EXPECTED_SUBSCRIPTIONS), "GBP") == "AED"
    assert home_currency(_read(subs=(usd_sub,)), "GBP") == "USD"
    assert home_currency(_read(pays=(world.EXPECTED_PAYMENTS[1],)), "GBP") == "USD"
    assert home_currency(_read(), "SAR") == "SAR"
    last = RevenueRead(_read().batch, frozenset(), last_payment=world.EXPECTED_PAYMENTS[1])
    assert home_currency(last, "GBP") == "USD"
    empty = _card(_read(), currency="SAR")
    assert {m.label: m.value.model_dump() for m in empty.metrics}["Revenue this month"] == {
        "kind": "money",
        "minor": 0,
        "currency": "SAR",
    }


# ---------------------------------------------------------------- a business of one-off sessions


def _bookings_card(stripe: world.StripeWorld, now: datetime = LATER) -> Card:
    read = _read_from(stripe.serve)
    return _card(read, now)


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

    read = _read_from(serve)
    card = _plain(_card(read))
    assert card["Last payment"][0] == {"kind": "unknown", "reason": "revenue.last_payment_not_known"}
    assert card["Disputes (open)"][0] == {"kind": "unknown", "reason": "revenue.disputes_not_known"}


def test_an_old_bookings_read_is_unknown_everywhere() -> None:
    card = _bookings_card(world.bookings_world(), world.NOW + HOUR * 3)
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
