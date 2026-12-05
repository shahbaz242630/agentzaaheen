"""Client metrics for the Clients card: who pays, who is new, who left. Pure code, no AI.

Every number is computed from the same subscriptions the Revenue card reads
(the connector lists every subscription, whatever its status, so a window of
7 or 30 days is complete). Customers are counted once each, by their vendor
id; the ids themselves never leave this module, only the counts.

A date the vendor did not give is never guessed: if one row that could change
a windowed count has no date, that count is :class:`Unknown`, not a smaller
number.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime

from agentzaaheen.core.metrics.revenue import COUNTED_STATUSES, Unknown
from agentzaaheen.core.sdk import Subscription, SubscriptionStatus

START_MISSING = "clients.start_date_missing"
CANCEL_MISSING = "clients.cancel_date_missing"


def _in_window(moment: datetime, start: datetime, end: datetime) -> bool:
    return start <= moment < end


def paying_customers(subscriptions: Iterable[Subscription]) -> int:
    """Distinct customers with an active or past-due subscription. Trials are not paying yet."""
    return len({(s.source, s.customer_ref) for s in subscriptions if s.status in COUNTED_STATUSES})


def ever_subscribed(subscriptions: Iterable[Subscription]) -> int:
    """Distinct customers who have ever had a subscription or trial, in any status."""
    return len({(s.source, s.customer_ref) for s in subscriptions})


def new_customers(subscriptions: Sequence[Subscription], start: datetime, end: datetime) -> int | Unknown:
    """Distinct customers whose first subscription (or trial) started in ``[start, end)``.

    A returning customer's second subscription does not make them new. Unknown if
    any subscription has no start date: it could be someone's first.
    """
    first: dict[tuple[str, str], datetime] = {}
    for s in subscriptions:
        if s.started_at is None:
            return Unknown(START_MISSING)
        key = (s.source, s.customer_ref)
        if key not in first or s.started_at < first[key]:
            first[key] = s.started_at
    return sum(1 for moment in first.values() if _in_window(moment, start, end))


def cancelled(subscriptions: Sequence[Subscription], start: datetime, end: datetime) -> int | Unknown:
    """Subscriptions (trials included) cancelled in ``[start, end)``.

    Unknown if a cancelled subscription has no cancel date: it could fall in the window.
    """
    gone = [s for s in subscriptions if s.status is SubscriptionStatus.CANCELED]
    if any(s.canceled_at is None for s in gone):
        return Unknown(CANCEL_MISSING)
    return sum(
        1 for s in subscriptions if s.canceled_at is not None and _in_window(s.canceled_at, start, end)
    )
