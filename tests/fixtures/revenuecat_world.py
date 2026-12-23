"""A pretend RevenueCat project: the two answers the connector reads, in the API reference's shapes.

Every number, name and id is made up. The shapes are copied from RevenueCat's
public REST API v2 reference (Charts & Metrics); no real account was read.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx

from agentzaaheen.core.sdk import MoneyTotal, RevenueTotals

PROJECT = "projab12cd34"
NOW = datetime(2026, 10, 18, 12, 30, tzinfo=UTC)
MONTH_START = datetime(2026, 10, 1, tzinfo=UTC)
OVERVIEW = f"/v2/projects/{PROJECT}/metrics/overview"
REVENUE = f"/v2/projects/{PROJECT}/metrics/revenue"
WORDS = "Free text that is never kept"


def metric(metric_id: str, name: str, value: object, period: str = "P0D") -> dict[str, object]:
    """One overview metric."""
    return {
        "object": "overview_metric",
        "id": metric_id,
        "name": name,
        "description": WORDS,
        "unit": "$",
        "period": period,
        "value": value,
        "last_updated_at": 1658399423658,
        "last_updated_at_iso8601": "2022-07-21T10:30:23.658000+00:00",
    }


METRICS = [
    metric("active_trials", "Active Trials", 4),
    metric("active_subscriptions", "Active Subscriptions", 21),
    metric("mrr", "MRR", 105),
    metric("revenue", "Revenue", 130, "P28D"),  # the last 28 days: not this month, so never shown
    metric("active_users", "Active Customers", 900, "P28D"),
]
AMOUNTS = {"revenue": 98.76, "revenue_net_of_taxes": 90.5}

EXPECTED = RevenueTotals(
    source="revenuecat",
    mrr=MoneyTotal(minor=10_500, currency="EUR"),
    active_subscribers=21,
    trials=4,
    revenue=MoneyTotal(minor=9_876, currency="EUR"),
    revenue_ex_tax=MoneyTotal(minor=9_050, currency="EUR"),
    period_start=MONTH_START,
    fetched_at=NOW,
)


def error(kind: str, status: int) -> httpx.Response:
    """RevenueCat's error body."""
    body = {
        "object": "error",
        "type": kind,
        "message": WORDS,
        "retryable": False,
        "doc_url": "https://x.invalid",
    }
    return httpx.Response(status, json=body)


class RevenueCatWorld:
    """Answers the two reads; ``revenue_changes`` replaces fields of the revenue answers."""

    def __init__(
        self,
        *,
        metrics: object = None,
        currency: str = "EUR",
        overview_currency: str | None = None,
        amounts: dict[str, float] | None = None,
        revenue_changes: dict[str, object] | None = None,
    ) -> None:
        self.metrics = METRICS if metrics is None else metrics
        self.currency = currency
        self.overview_currency = overview_currency
        self.amounts = AMOUNTS if amounts is None else amounts
        self.revenue_changes = revenue_changes or {}
        self.requests: list[httpx.Request] = []

    def serve(self, request: httpx.Request) -> httpx.Response:
        """One answer, as the reference describes it."""
        self.requests.append(request)
        params = request.url.params
        if request.url.path == OVERVIEW:
            currency = self.overview_currency or params.get("currency", "USD")
            return httpx.Response(
                200, json={"object": "overview_metrics", "metrics": self.metrics, "currency": currency}
            )
        if request.url.path == REVENUE:
            kind = params["revenue_type"]
            answer = {
                "object": "revenue_metric",
                "start_date": params["start_date"],
                "end_date": params["end_date"],
                "currency": self.currency,
                "value": self.amounts[kind],
                "revenue_type": kind,
            }
            return httpx.Response(200, json={**answer, **self.revenue_changes})
        return error("resource_missing", 404)
