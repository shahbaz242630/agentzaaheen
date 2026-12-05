"""Zaaheen's coaching revenue from Stripe on the dashboard: read at start and hourly, like Paddle.

``--stripe-key-env NAME`` names the environment variable holding the
restricted, read-only Stripe key (on the laptop:
``STRIPE_READ_KEY_ZAAHEEN_COACHING``). The key is never printed or logged.
Every read is GET only, through the core's one HTTP client, to
``api.stripe.com``. A missing, unusable or refused key, or a read that fails,
says why and leaves the Stripe card as it was ("not connected"); the
dashboard still starts.

The card fits the business. With subscriptions it is the same Revenue card as
Paddle's (MRR, subscribers, trials, failed payments, refunds, revenue excluding
tax). With none at all, as the coaching business sells one-off sessions, MRR,
subscribers and trials would be zeros that say nothing, so it shows this
month's revenue (tax included, after refunds; and excluding tax where Stripe
says the tax exactly), payments, refunds and failed payments instead. Both
add the last payment of any date and the disputes still open.

The card's home currency (which labels a zero) is taken from the data: the
currency most subscriptions are in, else most payments, else the last
payment's. Only when the account has none is ``--stripe-currency`` used
(default AED: the coaching business is in the UAE). Amounts in different
currencies are never added.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api import Portfolio
from agentzaaheen.core.api.overlay import CardMaker, OverlayPortfolio
from agentzaaheen.core.api.revenue import revenue_card
from agentzaaheen.core.api.views import Card, Count, Metric, Money, NotKnown
from agentzaaheen.core.metrics import CountAndAmounts, Unknown
from agentzaaheen.core.net import JsonClient, NetPolicy
from agentzaaheen.core.scheduler import RevenueSnapshot, snapshot_from_rows
from agentzaaheen.core.sdk import PaymentStatus, RefundStatus, SourceError, explain, get_logger, say
from agentzaaheen.plugins.connectors.stripe import (
    ALLOWED_HOSTS,
    API_VERSION_HEADER,
    LIVE_BASE_URL,
    StripeRead,
    StripeSource,
)
from tools.dashboard_reread import REREAD, Latest, Reread
from tools.dashboard_sources import Clock, month_start, usable_secret, utc_now

CARD_ID = "stripe"
PROJECT = "zaaheen"
# Read at start, then again every hour: "unknown" after two hours without a read.
STRIPE_SCHEDULE = REREAD
DEFAULT_CURRENCY = "AED"
PERIOD = "This month"
TAX_NOT_KNOWN = "revenue.tax_not_known"
NO_PAYMENTS_YET = "revenue.no_payments_yet"
LAST_PAYMENT_NOT_KNOWN = "revenue.last_payment_not_known"
DISPUTES_NOT_KNOWN = "revenue.disputes_not_known"


async def read_stripe(
    key: SecretStr, now: datetime, transport: httpx.AsyncBaseTransport | None = None
) -> StripeRead:
    """One read-only fetch from the live Stripe account, payments from the start of this month."""
    async with JsonClient(
        LIVE_BASE_URL,
        policy=NetPolicy(allowed_hosts=ALLOWED_HOSTS),
        headers=API_VERSION_HEADER,
        secret_headers={"Authorization": SecretStr(f"Bearer {key.get_secret_value()}")},
        transport=transport,
    ) as http:
        return await StripeSource(http).read(payments_since=month_start(now), now=now)


def home_currency(read: StripeRead, fallback: str = DEFAULT_CURRENCY) -> str:
    """The account's main currency, from its subscriptions, else its payments, else ``fallback``."""
    for currencies in (
        [s.currency for s in read.batch.subscriptions],
        [p.currency for p in read.batch.payments],
        [] if read.last_payment is None else [read.last_payment.currency],
    ):
        if currencies:
            counts = Counter(currencies)
            return min(counts, key=lambda currency: (-counts[currency], currency))
    return fallback


def _tax_unknown_in(read: StripeRead, start: datetime, end: datetime) -> bool:
    """True if money counted in ``[start, end)`` has a tax Stripe did not say exactly."""
    unknown = read.tax_unknown
    paid = any(
        p.provider_id in unknown and p.status is PaymentStatus.SUCCEEDED and start <= p.occurred_at < end
        for p in read.batch.payments
    )
    back = any(
        r.provider_id in unknown and r.status is RefundStatus.APPROVED and start <= r.created_at < end
        for r in read.batch.refunds
    )
    return paid or back


def stripe_card(
    read: StripeRead, read_at: datetime, clock: Clock = utc_now, fallback_currency: str = DEFAULT_CURRENCY
) -> CardMaker:
    """Builds the Zaaheen Stripe Revenue card from ``read``, judging freshness each time it is shown."""

    def make() -> Card:
        now = clock()
        start = month_start(read_at)
        batch = read.batch
        snapshot = snapshot_from_rows(
            CARD_ID,
            batch.subscriptions,
            batch.payments,
            batch.refunds,
            now=now,
            last_success=read_at,
            schedule=STRIPE_SCHEDULE,
            start=start,
            end=now,
        )
        if snapshot.freshness.usable and _tax_unknown_in(read, start, now):
            snapshot = dataclasses.replace(snapshot, cash_revenue_ex_tax=Unknown(TAX_NOT_KNOWN))
        home = home_currency(read, fallback_currency)
        card = revenue_card(
            snapshot,
            card_id=CARD_ID,
            title="Revenue",
            source_label="Stripe (live)",
            home_currency=home,
            period_label="This month",
        )
        if batch.subscriptions:  # a subscription business: the card above, as Paddle's
            metrics = (*card.metrics, *_extras(read))
        else:  # one-off bookings only: MRR, subscribers and trials would be zeros that say nothing
            metrics = (*_bookings(read, snapshot, home, start, now), *_extras(read))
        if not snapshot.freshness.usable:  # an old read: every number unknown, never an old one as new
            gone = NotKnown(reason=f"freshness.{snapshot.freshness.value}")
            metrics = tuple(m.model_copy(update={"value": gone}) for m in metrics)
        return card.model_copy(update={"metrics": metrics})

    return make


def _bookings(
    read: StripeRead, snapshot: RevenueSnapshot, home: str, start: datetime, end: datetime
) -> tuple[Metric, ...]:
    """This month's money for a business that sells one-off sessions (a stale card is blanked later)."""
    paid = sum(
        1 for p in read.batch.payments if p.status is PaymentStatus.SUCCEEDED and start <= p.occurred_at < end
    )
    return (
        *_money("Revenue this month", snapshot.cash_revenue, home, "Tax included, after refunds"),
        *_money("Revenue excl. tax", snapshot.cash_revenue_ex_tax, home, PERIOD),
        Metric(label="Payments this month", value=Count(value=paid)),
        _count("Refunds this month", snapshot.refunds),
        _count("Failed payments this month", snapshot.failed_payments),
    )


def _extras(read: StripeRead) -> tuple[Metric, ...]:
    """The last payment of any date, and the disputes still open."""
    last = read.last_payment
    if last is not None:
        when = f"{last.occurred_at.astimezone(UTC):%d %b %Y} (UTC)"
        newest = Metric(
            label="Last payment", value=Money(minor=last.amount_minor, currency=last.currency), detail=when
        )
    else:
        reason = NO_PAYMENTS_YET if read.no_payments_yet else LAST_PAYMENT_NOT_KNOWN
        newest = Metric(label="Last payment", value=NotKnown(reason=reason))
    disputes = (
        Metric(label="Disputes (open)", value=NotKnown(reason=DISPUTES_NOT_KNOWN))
        if read.open_disputes is None
        else Metric(label="Disputes (open)", value=Count(value=read.open_disputes))
    )
    return (newest, disputes)


def _count(label: str, value: CountAndAmounts | Unknown) -> Metric:
    if isinstance(value, Unknown):
        return Metric(label=label, value=NotKnown(reason=value.reason), detail=PERIOD)
    return Metric(label=label, value=Count(value=value.count))


def _money(label: str, value: dict[str, int] | Unknown, home: str, detail: str) -> tuple[Metric, ...]:
    """One metric per currency, the home currency first; none at all is a real 0 in the home currency."""
    if isinstance(value, Unknown):
        return (Metric(label=label, value=NotKnown(reason=value.reason), detail=detail),)
    if not value:
        return (Metric(label=label, value=Money(minor=0, currency=home), detail=detail),)
    order = sorted(value, key=lambda currency: (currency != home, currency))
    named = len(order) > 1
    return tuple(
        Metric(
            label=f"{label} ({currency})" if named else label,
            value=Money(minor=value[currency], currency=currency),
            detail=detail,
        )
        for currency in order
    )


def stripe_portfolio(  # noqa: PLR0913  # the base, the key's name, the fallback currency, the outside world
    base: Portfolio,
    key_env: str,
    environ: Mapping[str, str],
    *,
    currency: str = DEFAULT_CURRENCY,
    clock: Clock = utc_now,
    transport: httpx.AsyncBaseTransport | None = None,
    reads: list[Reread] | None = None,
) -> Portfolio:
    """``base`` with Zaaheen's real Stripe card, or ``base`` itself (after saying why) if it cannot be read.

    Given ``reads``, its hourly re-read is added there.
    """
    log = get_logger("agentzaaheen.dashboard")
    raw = environ.get(key_env, "").strip()
    if not raw or not usable_secret(raw):
        if not raw:
            print(f"dashboard: {key_env} is not set, so Stripe was not read; its card stays not connected.")
        else:
            print("dashboard: the Stripe key contains spaces or control characters; copy it again.")
        say(log, "stripe_not_read", source="Stripe")
        return base
    read_at = clock()
    print("dashboard: reading the Zaaheen coaching Stripe account (live, read-only)...")
    try:
        first = asyncio.run(read_stripe(SecretStr(raw), read_at, transport))
    except SourceError as exc:
        said = explain(exc.reason_code, vendor="Stripe")
        where = f" at {exc.operation}" if exc.operation else ""
        print(f"dashboard: the Stripe read failed with {exc.reason_code}{where}; its card is not connected.")
        print(f"  What: {said.what}")
        print(f"  Why: {said.why}")
        print(f"  What to do: {said.fix}")
        say(log, "stripe_read_failed", source="Stripe", code=exc.reason_code, http_status=exc.status)
        return base
    batch = first.batch
    print(
        f"dashboard: read {len(batch.subscriptions)} Stripe subscriptions, {len(batch.payments)} payment "
        f"attempts and {len(batch.refunds)} refunds."
    )
    say(
        log,
        "stripe_read_done",
        source="Stripe",
        subscriptions=len(batch.subscriptions),
        payments=len(batch.payments),
        refunds=len(batch.refunds),
    )
    latest = Latest((first, read_at))
    if reads is not None:
        key = SecretStr(raw)

        async def reread() -> int:
            now = clock()
            latest.value = (await read_stripe(key, now, transport), now)  # a failure keeps the last read
            return 0

        reads.append(Reread("Stripe", reread))

    def newest() -> Card:  # built from ``latest`` on every request, never from the read at start
        return stripe_card(*latest.value, clock, currency)()

    return OverlayPortfolio(base, {(PROJECT, CARD_ID): newest})
