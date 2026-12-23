"""An in-memory RevenueCat source for tests of anything that consumes its totals.

It passes the same contract suite as the real ``RevenueCatSource``
(``tests/contract/test_revenuecat_source_contract.py``), so code tested against
it behaves the same against RevenueCat.
"""

from __future__ import annotations

from datetime import UTC, datetime

from agentzaaheen.core.sdk import MoneyTotal, RevenueTotals, SourceError, SourceErrorCode
from agentzaaheen.plugins.connectors.revenuecat.mapping import SOURCE


class FakeRevenueCatSource:
    """Serves fixed totals (``None``: not known). Set ``fail_with`` to make the next fetches fail."""

    def __init__(
        self,
        *,
        mrr: MoneyTotal | None = None,
        active_subscribers: int | None = None,
        trials: int | None = None,
        revenue: MoneyTotal | None = None,
        revenue_ex_tax: MoneyTotal | None = None,
    ) -> None:
        self.mrr = mrr
        self.active_subscribers = active_subscribers
        self.trials = trials
        self.revenue = revenue
        self.revenue_ex_tax = revenue_ex_tax
        self.fail_with: SourceErrorCode | None = None
        self.calls: list[datetime] = []

    @property
    def source(self) -> str:
        """The connector id."""
        return SOURCE

    async def fetch(self, *, now: datetime) -> RevenueTotals:
        """The fixed totals, as read at ``now``."""
        self.calls.append(now)
        if self.fail_with is not None:
            raise SourceError(self.fail_with, "the fake was told to fail")
        return RevenueTotals(
            source=SOURCE,
            mrr=self.mrr,
            active_subscribers=self.active_subscribers,
            trials=self.trials,
            revenue=self.revenue,
            revenue_ex_tax=self.revenue_ex_tax,
            period_start=now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0),
            fetched_at=now,
        )
