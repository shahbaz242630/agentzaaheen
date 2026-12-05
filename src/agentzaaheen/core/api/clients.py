"""Turn one read's subscriptions into the Clients card: counts only, never who.

The numbers come from ``core.metrics.clients``. Freshness is judged when the
card is shown, by the same rule as the Revenue card: once the read is older
than its schedule allows, every number turns "unknown", so an old count never
looks current. A read that returned no subscriptions at all says "unknown",
not 0: an empty list is not proof of no customers. No customer id, name or
email is ever put on the card.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from agentzaaheen.core import metrics
from agentzaaheen.core.api.views import Card, Count, Entry, Metric, NotKnown, Tone
from agentzaaheen.core.sdk import Subscription

CARD_ID = "clients"
TITLE = "Clients"
PAYING = "Paying customers"
EVER = "Ever subscribed"
NEW = "New this week"
CANCELLED = "Cancelled"
LABELS = (PAYING, EVER, NEW, CANCELLED)
NEW_WINDOW = timedelta(days=7)
CANCEL_WINDOW = timedelta(days=30)
NO_SUBSCRIPTIONS = "clients.no_subscriptions"
DETAILS = {
    PAYING: "Active or past due; trials not counted",
    EVER: "Any subscription or trial, ever",
    NEW: "First subscription or trial, last 7 days",
    CANCELLED: "Subscriptions, last 30 days",
}


def clients_card(
    subscriptions: Sequence[Subscription],
    *,
    read_at: datetime,
    now: datetime,
    schedule: timedelta,
    source_label: str,
) -> Card:
    """The Clients card for one read: windows end at ``read_at``, freshness is judged at ``now``."""
    fresh = metrics.freshness(read_at, schedule, now)
    if not fresh.usable:
        return _card(_all_unknown(f"freshness.{fresh.value}"), (), fresh, read_at, source_label)
    if not subscriptions:
        line = Entry(text="The read returned no subscriptions, so these counts are unknown.", tone=Tone.WARN)
        return _card(_all_unknown(NO_SUBSCRIPTIONS), (line,), fresh, read_at, source_label)
    numbers = (
        _metric(PAYING, metrics.paying_customers(subscriptions)),
        _metric(EVER, metrics.ever_subscribed(subscriptions)),
        _metric(NEW, metrics.new_customers(subscriptions, read_at - NEW_WINDOW, read_at)),
        _metric(CANCELLED, metrics.cancelled(subscriptions, read_at - CANCEL_WINDOW, read_at)),
    )
    return _card(numbers, (), fresh, read_at, source_label)


def _metric(label: str, value: int | metrics.Unknown) -> Metric:
    if isinstance(value, metrics.Unknown):
        return Metric(label=label, value=NotKnown(reason=value.reason), detail=DETAILS[label])
    return Metric(label=label, value=Count(value=value), detail=DETAILS[label])


def _all_unknown(reason: str) -> tuple[Metric, ...]:
    return tuple(_metric(label, metrics.Unknown(reason)) for label in LABELS)


def _card(
    numbers: tuple[Metric, ...],
    lines: tuple[Entry, ...],
    fresh: metrics.Freshness,
    read_at: datetime,
    source_label: str,
) -> Card:
    return Card(
        id=CARD_ID,
        title=TITLE,
        source=source_label,
        freshness=fresh,
        last_success_at=read_at,
        sample=False,
        metrics=numbers,
        entries=lines,
    )
