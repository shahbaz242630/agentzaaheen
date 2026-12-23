"""The real RevenueCat source: two named read-only GETs, mapped to the SDK's totals.

It calls only ``metrics/overview`` and ``metrics/revenue`` of one project
through the ``JsonGetter`` the core hands it, so it holds no key and opens no
socket itself. One read is three requests: this month's revenue, the same net
of taxes, and the overview (RevenueCat allows 25 a minute for these; the core's
client waits as ``Retry-After`` says when told to slow down). Nothing is paged.

Revenue comes in the project's own currency. The overview is then asked for in
that currency where RevenueCat offers it, so one card does not mix two; where
it does not, the overview keeps RevenueCat's default. Each amount always
carries the currency RevenueCat said it is in.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import ValidationError

from agentzaaheen.core.sdk import JsonGetter, RevenueTotals, SourceError, SourceErrorCode, fill_path
from agentzaaheen.plugins.connectors.revenuecat import mapping

BASE_URL = "https://api.revenuecat.com"
ALLOWED_HOSTS = frozenset({"api.revenuecat.com"})
OVERVIEW_PATH = "/v2/projects/{project}/metrics/overview"
REVENUE_PATH = "/v2/projects/{project}/metrics/revenue"
GROSS = "revenue"  # tax and store fees included, after refunds
NET_OF_TAXES = "revenue_net_of_taxes"  # the same less RevenueCat's estimate of the tax
# The currencies the API reference lists for the overview's ``currency`` parameter.
OVERVIEW_CURRENCIES = frozenset(
    {
        "USD", "EUR", "GBP", "AUD", "CAD", "JPY", "BRL", "KRW", "CNY", "MXN", "SEK", "PLN", "NZD", "CHF",
        "DKK", "HKD", "IDR", "INR", "KES", "MYR", "NOK", "PKR", "SGD", "TRY", "TWD", "ZAR",
    }
)  # fmt: skip


class RevenueCatSource:
    """Reads one RevenueCat project's totals. Implements the SDK's ``RevenueTotalsSource``."""

    def __init__(self, http: JsonGetter, project: str) -> None:
        self._http = http
        settings = {"project": project}
        self._overview = fill_path(OVERVIEW_PATH, settings)
        self._revenue = fill_path(REVENUE_PATH, settings)

    @property
    def source(self) -> str:
        """The connector id."""
        return mapping.SOURCE

    async def fetch(self, *, now: datetime) -> RevenueTotals:
        """MRR, active subscriptions and trials now, and revenue since the 1st of this month (UTC)."""
        today = now.astimezone(UTC)
        start = today.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        dates = {"start_date": start.date().isoformat(), "end_date": today.date().isoformat()}
        raw_gross = await self._http.get_json(self._revenue, {**dates, "revenue_type": GROSS})
        raw_net = await self._http.get_json(self._revenue, {**dates, "revenue_type": NET_OF_TAXES})
        try:
            span = {"start": start.date(), "end": today.date()}
            gross = mapping.revenue(raw_gross, kind=GROSS, **span)
            net = mapping.revenue(raw_net, kind=NET_OF_TAXES, **span)
        except SourceError as exc:
            exc.at("read revenuecat revenue")
            raise
        same = {"currency": gross.currency} if gross.currency in OVERVIEW_CURRENCIES else {}
        raw_overview = await self._http.get_json(self._overview, same)
        try:
            found = mapping.overview(raw_overview)
            mrr = found.get(mapping.MRR)
            return RevenueTotals(
                source=mapping.SOURCE,
                mrr=None if mrr is None else mapping.money(mrr, mapping.currency(raw_overview)),
                active_subscribers=mapping.count(found.get(mapping.ACTIVE_SUBSCRIPTIONS)),
                trials=mapping.count(found.get(mapping.ACTIVE_TRIALS)),
                revenue=gross,
                revenue_ex_tax=net,
                period_start=start,
                fetched_at=now,
            )
        except ValidationError:
            raise SourceError(SourceErrorCode.BAD_RESPONSE, "revenuecat data broke a revenue rule").at(
                "read revenuecat overview"
            ) from None
        except SourceError as exc:
            exc.at("read revenuecat overview")
            raise
