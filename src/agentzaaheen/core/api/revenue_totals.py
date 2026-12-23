"""The Revenue card of a vendor that gives its own finished totals (RevenueCat).

The same rows as the usual Revenue card, so every project's revenue reads the
same way. The numbers are the vendor's, by its own definitions; a row it does
not give says "unknown" with the reason, never 0. An old read shows every
number as unknown, never an old one as new.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from agentzaaheen.core.api.views import Card, Count, Metric, Money, NotKnown
from agentzaaheen.core.metrics import freshness
from agentzaaheen.core.sdk import MoneyTotal, RevenueTotals

NOT_GIVEN = "revenue.not_given"
PERIOD = "This month"
WHOLE_UNITS = "May leave out the cents"  # RevenueCat's overview answers in whole units (its staff, Aug 2024)
GROSS = "Tax and store fees included, after refunds"
EX_TAX = "This month, tax as the service estimates it"


def _money(label: str, value: MoneyTotal | None, detail: str) -> Metric:
    if value is None:
        return Metric(label=label, value=NotKnown(reason=NOT_GIVEN))
    return Metric(label=label, value=Money(minor=value.minor, currency=value.currency), detail=detail)


def _count(label: str, value: int | None) -> Metric:
    return Metric(label=label, value=NotKnown(reason=NOT_GIVEN) if value is None else Count(value=value))


def revenue_totals_card(totals: RevenueTotals, *, schedule: timedelta, now: datetime) -> Card:
    """The card for ``totals``, its freshness judged at ``now`` by ``schedule`` (how often it is read)."""
    fresh = freshness(totals.fetched_at, schedule, now)
    metrics: tuple[Metric, ...] = (
        _money("MRR", totals.mrr, WHOLE_UNITS),
        _count("Active subscribers", totals.active_subscribers),
        _count("Trials", totals.trials),
        _count("Failed payments", None),  # not among the vendor's totals: said, never left at 0
        _count("Refunds", None),
        _money("Revenue this month", totals.revenue, GROSS),
        _money("Revenue excl. tax", totals.revenue_ex_tax, EX_TAX),
    )
    if not fresh.usable:
        gone = NotKnown(reason=f"freshness.{fresh.value}")
        metrics = tuple(m.model_copy(update={"value": gone, "detail": None}) for m in metrics)
    return Card(
        id=totals.source,
        title="Revenue",
        source=totals.source,
        freshness=fresh,
        last_success_at=totals.fetched_at,
        sample=False,
        metrics=metrics,
    )
