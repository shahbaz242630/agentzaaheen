"""Zaaheen's coaching revenue from Stripe on the dashboard: read at start and hourly, like Paddle.

``--stripe-key-env NAME`` names the environment variable holding the
restricted, read-only Stripe key (on the laptop:
``STRIPE_READ_KEY_ZAAHEEN_COACHING``). The key is never printed or logged.
Every read is GET only, through the core's one HTTP client, to
``api.stripe.com``. A missing, unusable or refused key, or a read that fails,
says why and leaves the Stripe card as it was ("not connected"); the
dashboard still starts.

The card's home currency (which labels an MRR of zero) is taken from the data:
the currency most subscriptions are in, else most payments. Only when the
account has neither is ``--stripe-currency`` used (default AED: the coaching
business is in the UAE). Amounts in different currencies are never added.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections import Counter
from collections.abc import Mapping
from datetime import datetime

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api import Portfolio
from agentzaaheen.core.api.overlay import CardMaker, OverlayPortfolio
from agentzaaheen.core.api.revenue import revenue_card
from agentzaaheen.core.api.views import Card
from agentzaaheen.core.metrics import Unknown
from agentzaaheen.core.net import JsonClient, NetPolicy
from agentzaaheen.core.scheduler import snapshot_from_rows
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
TAX_NOT_KNOWN = "revenue.tax_not_known"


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
        return revenue_card(
            snapshot,
            card_id=CARD_ID,
            title="Revenue",
            source_label="Stripe (live)",
            home_currency=home_currency(read, fallback_currency),
            period_label="This month",
        )

    return make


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
