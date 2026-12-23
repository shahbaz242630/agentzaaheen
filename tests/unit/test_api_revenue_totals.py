"""The Revenue card of a vendor that gives only its own totals: what it did not give is said, never 0."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from agentzaaheen.core.api.revenue_totals import revenue_totals_card
from agentzaaheen.core.sdk import MoneyTotal, RevenueTotals

NOW = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
NOTHING = RevenueTotals(source="acme", period_start=NOW.replace(day=1, hour=0), fetched_at=NOW)
FULL = NOTHING.model_copy(
    update={
        "mrr": MoneyTotal(minor=5_000, currency="USD"),
        "active_subscribers": 5,
        "trials": 0,
        "revenue": MoneyTotal(minor=-250, currency="USD"),
        "revenue_ex_tax": MoneyTotal(minor=-200, currency="USD"),
    }
)


def _values(totals: RevenueTotals, now: datetime = NOW) -> dict[str, dict[str, object]]:
    card = revenue_totals_card(totals, schedule=HOUR, now=now)
    assert (card.title, card.sample, card.last_success_at) == ("Revenue", False, NOW)
    return {m.label: m.value.model_dump() for m in card.metrics}


def test_the_rows_are_the_usual_revenue_cards_and_what_is_missing_is_unknown() -> None:
    gone = {"kind": "unknown", "reason": "revenue.not_given"}
    assert _values(FULL) == {
        "MRR": {"kind": "money", "minor": 5_000, "currency": "USD"},
        "Active subscribers": {"kind": "count", "value": 5},
        "Trials": {"kind": "count", "value": 0},  # a real 0
        "Failed payments": gone,
        "Refunds": gone,
        "Revenue this month": {"kind": "money", "minor": -250, "currency": "USD"},  # more refunded than sold
        "Revenue excl. tax": {"kind": "money", "minor": -200, "currency": "USD"},
    }
    assert set(map(str, _values(NOTHING).values())) == {str(gone)}


@pytest.mark.parametrize(("hours", "state"), [(3, "stale"), (30, "alert")])
def test_an_old_read_is_unknown_everywhere(hours: int, state: str) -> None:
    old = _values(FULL, NOW + timedelta(hours=hours))
    assert all(v == {"kind": "unknown", "reason": f"freshness.{state}"} for v in old.values())
