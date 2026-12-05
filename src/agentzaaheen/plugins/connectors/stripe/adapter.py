"""The real Stripe source: named read-only GETs, paged, mapped to SDK shapes.

It only ever calls three list endpoints (subscriptions, charges, refunds)
through the ``JsonGetter`` the core hands it, so it holds no key and opens no
socket itself. Paging follows Stripe's cursor (``has_more`` and
``starting_after`` = the last id on the page) and stops at a page cap rather
than looping forever on a misbehaving API.

The API version is pinned (``Stripe-Version``) so the shapes never change
under us when the account's default version moves: charges still carry their
invoice there, and invoices their tax. Charges are asked with their invoice
expanded, refunds with their charge and its invoice, so tax and the
subscription a payment belongs to come in the same pages.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from pydantic import ValidationError

from agentzaaheen.core.sdk import JsonGetter, RevenueBatch, SourceError, SourceErrorCode
from agentzaaheen.plugins.connectors.stripe import mapping
from agentzaaheen.plugins.connectors.stripe.mapping import Json

LIVE_BASE_URL = "https://api.stripe.com"
ALLOWED_HOSTS = frozenset({"api.stripe.com"})
API_VERSION = "2024-06-20"
API_VERSION_HEADER = {"Stripe-Version": API_VERSION}

MAX_PAGES = 200
PAGE_SIZE = "100"  # Stripe's per-page maximum on every list endpoint


@dataclass(frozen=True)
class StripeRead:
    """One read: the batch, plus the payments and refunds whose tax Stripe did not say exactly.

    Rows named in ``tax_unknown`` hold 0 as their ``tax_minor``: a placeholder,
    so anything that takes tax out of revenue must show "unknown" for them.
    """

    batch: RevenueBatch
    tax_unknown: frozenset[str]


class StripeSource:
    """Read-only revenue from one Stripe account. Implements the SDK's ``RevenueSource``."""

    def __init__(self, http: JsonGetter, *, max_pages: int = MAX_PAGES) -> None:
        self._http = http
        self._max_pages = max_pages

    @property
    def source(self) -> str:
        """The connector id."""
        return mapping.SOURCE

    async def fetch(self, *, payments_since: datetime | None, now: datetime) -> RevenueBatch:
        """The batch only. Prefer :meth:`read`, which also says which rows' tax is unknown."""
        return (await self.read(payments_since=payments_since, now=now)).batch

    async def read(self, *, payments_since: datetime | None, now: datetime) -> StripeRead:
        """Every subscription, plus charges and refunds created since ``payments_since``."""
        since = {} if payments_since is None else {"created[gte]": str(int(payments_since.timestamp()))}
        raw_subs = await self._pages("/v1/subscriptions", {"status": "all"})
        raw_charges = await self._pages("/v1/charges", {**since, "expand[]": "data.invoice"})
        raw_refunds = await self._pages("/v1/refunds", {**since, "expand[]": "data.charge.invoice"})
        try:
            subs = tuple(mapping.subscription(s, now) for s in raw_subs)
            pays = [mapping.payment(c) for c in raw_charges]
            backs = [mapping.refund(r, now) for r in raw_refunds]
            batch = RevenueBatch(
                source=mapping.SOURCE,
                subscriptions=subs,
                payments=tuple(p.row for p in pays),
                refunds=tuple(r.row for r in backs),
                fetched_at=now,
            )
        except ValidationError:
            raise SourceError(SourceErrorCode.BAD_RESPONSE, "stripe data broke a revenue rule").at(
                "read stripe data"
            ) from None
        except SourceError as exc:
            exc.at("read stripe data")
            raise
        unknown = {p.row.provider_id for p in pays if not p.tax_known}
        unknown |= {r.row.provider_id for r in backs if not r.tax_known}
        return StripeRead(batch, frozenset(unknown))

    async def _pages(self, path: str, params: Mapping[str, str]) -> list[Json]:
        out: list[Json] = []
        query = {**params, "limit": PAGE_SIZE}
        try:
            for _ in range(self._max_pages):
                page = await self._http.get_json(path, query)
                data = mapping.objects(page.get("data"), "data")
                out.extend(data)
                more = page.get("has_more")
                if more is False:
                    return out
                if more is not True or not data:
                    raise SourceError(SourceErrorCode.BAD_RESPONSE, "stripe's page gave no way to go on")
                query = {**query, "starting_after": mapping.text(data[-1], "id")}
            raise SourceError(SourceErrorCode.TOO_MUCH_DATA, f"more than {self._max_pages} pages from {path}")
        except SourceError as exc:
            exc.at(f"GET {path}")
            raise
