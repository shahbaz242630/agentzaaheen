"""A revenue card that fits the business: subscriptions, or one-off sales (Stripe's card, F21).

Built from a :class:`~agentzaaheen.core.sdk.RevenueRead`: the read plus the rows
whose tax is not known exactly, the last payment of any date and the disputes
still open. The same card whether the key came from a dashboard flag
(``tools.dashboard_stripe``) or was connected on the Customize page
(``core.api.live.build_card``).

- With subscriptions it is the usual Revenue card (MRR, subscribers, trials,
  failed payments, refunds, revenue excluding tax).
- With none at all (a business that sells one-off sessions), MRR, subscribers
  and trials would be zeros that say nothing, so it shows this month's revenue
  (tax included, after refunds; and excluding tax where the vendor says the tax
  exactly), payments, refunds and failed payments instead.

Both add the last payment of any date and the disputes still open. The home
currency (which labels a zero) comes from the data: the currency most
subscriptions are in, else most payments, else the last payment's; only an
account with none uses the fallback. Amounts in different currencies are never
added. An old read shows every number as unknown, never an old one as new.
"""

from __future__ import annotations

import dataclasses
from collections import Counter
from datetime import UTC, datetime, timedelta

from agentzaaheen.core.api.revenue import revenue_card
from agentzaaheen.core.api.views import Card, Count, Metric, Money, NotKnown
from agentzaaheen.core.metrics import CountAndAmounts, Unknown
from agentzaaheen.core.scheduler import RevenueSnapshot, snapshot_from_rows
from agentzaaheen.core.sdk import PaymentStatus, RefundStatus, RevenueRead

PERIOD = "This month"
TAX_NOT_KNOWN = "revenue.tax_not_known"
NO_PAYMENTS_YET = "revenue.no_payments_yet"
LAST_PAYMENT_NOT_KNOWN = "revenue.last_payment_not_known"
DISPUTES_NOT_KNOWN = "revenue.disputes_not_known"


def month_start(moment: datetime) -> datetime:
    """Midnight UTC on the first day of the month that ``moment`` falls in."""
    return moment.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def home_currency(read: RevenueRead, fallback: str) -> str:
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


def _tax_unknown_in(read: RevenueRead, start: datetime, end: datetime) -> bool:
    """True if money counted in ``[start, end)`` has a tax the vendor did not say exactly."""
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


def revenue_read_card(  # noqa: PLR0913  # what was read, which card, and when it is judged
    read: RevenueRead,
    *,
    card_id: str,
    title: str,
    source_label: str,
    read_at: datetime,
    schedule: timedelta,
    now: datetime,
    fallback_currency: str,
) -> Card:
    """The card for ``read``, its freshness judged at ``now`` against ``schedule`` (how often it is read)."""
    start = month_start(read_at)
    batch = read.batch
    snapshot = snapshot_from_rows(
        card_id,
        batch.subscriptions,
        batch.payments,
        batch.refunds,
        now=now,
        last_success=read_at,
        schedule=schedule,
        start=start,
        end=now,
    )
    if snapshot.freshness.usable and _tax_unknown_in(read, start, now):
        snapshot = dataclasses.replace(snapshot, cash_revenue_ex_tax=Unknown(TAX_NOT_KNOWN))
    home = home_currency(read, fallback_currency)
    card = revenue_card(
        snapshot,
        card_id=card_id,
        title=title,
        source_label=source_label,
        home_currency=home,
        period_label=PERIOD,
    )
    if batch.subscriptions:  # a subscription business: the usual card
        metrics = (*card.metrics, *_extras(read))
    else:  # one-off sales only: MRR, subscribers and trials would be zeros that say nothing
        metrics = (*_bookings(read, snapshot, home, start, now), *_extras(read))
    if not snapshot.freshness.usable:  # an old read: every number unknown, never an old one as new
        gone = NotKnown(reason=f"freshness.{snapshot.freshness.value}")
        metrics = tuple(m.model_copy(update={"value": gone}) for m in metrics)
    return card.model_copy(update={"metrics": metrics})


def _bookings(
    read: RevenueRead, snapshot: RevenueSnapshot, home: str, start: datetime, end: datetime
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


def _extras(read: RevenueRead) -> tuple[Metric, ...]:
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
