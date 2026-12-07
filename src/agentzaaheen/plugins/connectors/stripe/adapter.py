"""The real Stripe source: named read-only GETs, paged, mapped to SDK shapes.

It only ever calls five list endpoints (subscriptions, charges, refunds,
disputes, customers) through the ``JsonGetter`` the core hands it, so it holds no key and opens no
socket itself. Paging follows Stripe's cursor (``has_more`` and
``starting_after`` = the last id on the page) and stops at a page cap rather
than looping forever on a misbehaving API.

The API version is pinned (``Stripe-Version``) so the shapes never change
under us when the account's default version moves: charges still carry their
invoice there, and invoices their tax. Charges are asked with their invoice
expanded, refunds with their charge and its invoice, so tax and the
subscription a payment belongs to come in the same pages.

Two small extras for a business that sells one-off sessions: one page of the
newest charges of any date (for "last payment", which may be older than this
month) and the disputes, counted when still open.

Customers are read for one thing only (white label G24): their names, which the
caller turns into fingerprints straight away (the customer-name check, ADR-023).
Nothing else about a customer is read, and the names are never part of a read.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from pydantic import ValidationError

from agentzaaheen.core.sdk import (
    JsonGetter,
    PaymentStatus,
    RevenueBatch,
    RevenueRead,
    SourceError,
    SourceErrorCode,
)
from agentzaaheen.plugins.connectors.stripe import mapping
from agentzaaheen.plugins.connectors.stripe.mapping import Json

LIVE_BASE_URL = "https://api.stripe.com"
ALLOWED_HOSTS = frozenset({"api.stripe.com"})
API_VERSION = "2024-06-20"
API_VERSION_HEADER = {"Stripe-Version": API_VERSION}

MAX_PAGES = 200
PAGE_SIZE = "100"  # Stripe's per-page maximum on every list endpoint
NEWEST_CHARGES = "10"  # enough to find the last successful payment past a few failed retries


# One read: the batch, plus the rows whose tax Stripe did not say exactly, the last payment of any date
# and the disputes still open. The SDK's shape (SDK 1.17.0), so the core can build the card from it.
StripeRead = RevenueRead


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
        newest = await self._newest_charges()
        open_disputes = await self._open_disputes()
        try:
            subs = tuple(mapping.subscription(s, now) for s in raw_subs)
            pays = [mapping.payment(c) for c in raw_charges]
            backs = [mapping.refund(r, now) for r in raw_refunds]
            recent = [mapping.payment(c).row for c in newest]
            last = next((p for p in recent if p.status is PaymentStatus.SUCCEEDED), None)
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
        return StripeRead(
            batch,
            frozenset(unknown),
            last_payment=last,
            no_payments_yet=not newest,
            open_disputes=open_disputes,
        )

    async def customer_names(self) -> list[str]:
        """Every customer's name, as Stripe holds it (customers without one are skipped).

        For fingerprinting only: the caller must not keep, log or show them.
        """
        raw = await self._pages("/v1/customers", {})
        try:
            return [mapping.text(c, "name").strip() for c in raw if _has_name(c)]
        except SourceError as exc:
            exc.at("read stripe customers")
            raise

    async def _newest_charges(self) -> list[Json]:
        """The newest few charges of any date (Stripe lists newest first): one page, never paged on."""
        try:
            query = {"limit": NEWEST_CHARGES, "expand[]": "data.invoice"}  # mapped like this month's
            page = await self._http.get_json("/v1/charges", query)
            return mapping.objects(page.get("data"), "data")
        except SourceError as exc:
            exc.at("GET /v1/charges (newest)")
            raise

    async def _open_disputes(self) -> int | None:
        """How many disputes are still open; ``None`` if the key may not read disputes."""
        try:
            raw = await self._pages("/v1/disputes", {})
        except SourceError as exc:
            if exc.code is SourceErrorCode.AUTH:
                return None  # the rest of the card still shows; this one row says "unknown"
            raise
        return mapping.open_disputes(raw)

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


def _has_name(customer: Json) -> bool:
    """Whether Stripe holds a name for this customer (null, empty or blank: none).

    Any other type is read as a name, so a broken one fails the read rather than being skipped.
    """
    value = customer.get("name")
    return value is not None and not (isinstance(value, str) and not value.strip())
