"""RevenueCat JSON → the SDK's RevenueTotals.

Vendor JSON is untrusted: only known fields survive (a metric's id, name and
number, a currency, the dates and kind of revenue asked for), and its own
words are never kept. An answer that is not to the question asked (another
month, another kind of revenue) is refused. A metric that is not there gives
``None`` ("not known"), never 0.

RevenueCat documents the overview's metrics by their display names (Active
Trials, Active Subscriptions, MRR...) and gives one id as an example
(``active_trials``). So a metric is found by its id, else by its display name
written the same way: "Active Subscriptions" is ``active_subscriptions``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from agentzaaheen.core.sdk import MoneyTotal, SourceError, SourceErrorCode, minor_digits

SOURCE = "revenuecat"

MRR = "mrr"
ACTIVE_SUBSCRIPTIONS = "active_subscriptions"
ACTIVE_TRIALS = "active_trials"

Json = Mapping[str, object]


def _bad(what: str) -> SourceError:
    return SourceError(SourceErrorCode.BAD_RESPONSE, f"revenuecat sent an unusable {what}")


def _kind(data: Json, expected: str) -> None:
    if data.get("object") != expected:
        raise _bad("object")


def number(data: Json, key: str) -> Decimal:
    """A required finite number, exactly as RevenueCat wrote it."""
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _bad(key)
    exact = Decimal(str(value))
    if not exact.is_finite():
        raise _bad(key)
    return exact


def currency(data: Json) -> str:
    """The three-letter currency an answer's money is in."""
    value = data.get("currency")
    if not isinstance(value, str) or not (
        len(value) == 3 and value.isascii() and value.isalpha() and value.isupper()
    ):
        raise _bad("currency")
    return value


def money(amount: Decimal, code: str) -> MoneyTotal:
    """``amount`` whole units of ``code`` in its minor units (12.34 USD is 1234)."""
    minor = amount.scaleb(minor_digits(code)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return MoneyTotal(minor=int(minor), currency=code)


def overview(data: Json) -> dict[str, Decimal]:
    """The three overview metrics we show, by id; one that is not in the answer is left out."""
    _kind(data, "overview_metrics")
    listed = data.get("metrics")
    if not isinstance(listed, list):
        raise _bad("metrics")
    by_id: dict[str, Json] = {}
    by_name: dict[str, Json] = {}
    for item in listed:
        if not isinstance(item, Mapping):
            raise _bad("metrics")
        metric_id, name = item.get("id"), item.get("name")
        if isinstance(metric_id, str):
            by_id.setdefault(metric_id, item)
        if isinstance(name, str):
            by_name.setdefault("_".join(name.lower().split()), item)
    found: dict[str, Decimal] = {}
    for key in (MRR, ACTIVE_SUBSCRIPTIONS, ACTIVE_TRIALS):
        metric = by_id.get(key) or by_name.get(key)
        if metric is not None:
            found[key] = number(metric, "value")
    return found


def count(value: Decimal | None) -> int | None:
    """A whole number of subscriptions, or ``None`` when RevenueCat gave none."""
    if value is None:
        return None
    if value < 0 or value != value.to_integral_value():
        raise _bad("count")
    return int(value)


def revenue(data: Json, *, kind: str, start: date, end: date) -> MoneyTotal:
    """The revenue total asked for: this ``kind`` of revenue, for exactly these dates."""
    _kind(data, "revenue_metric")
    asked = {"revenue_type": kind, "start_date": start.isoformat(), "end_date": end.isoformat()}
    for key, value in asked.items():
        if data.get(key) != value:
            raise _bad(key)
    return money(number(data, "value"), currency(data))
