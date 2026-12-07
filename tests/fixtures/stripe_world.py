"""A synthetic Stripe account: vendor JSON in Stripe's real shape, plus the SDK shapes it must map to.

Shapes follow Stripe's API reference for the pinned version (2024-06-20):
list objects with ``data`` and ``has_more``, Unix times, lower-case currencies,
amounts as integers of the smallest unit, ``expand[]`` turning an id into the
object. Every id, amount and time is invented. Personal fields Stripe really
sends (billing details, emails, card digits) are filled with markers the
mapping must never let through.

``serve`` answers like Stripe's list endpoints, two items per page, so cursor
paging is always exercised. The coaching business bills in AED; one
subscriber pays in USD so several currencies are always in play.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

import httpx

from agentzaaheen.core.sdk import (
    BillingCycle,
    Interval,
    Payment,
    PaymentStatus,
    Refund,
    RefundKind,
    RefundStatus,
    Subscription,
    SubscriptionStatus,
)

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
MONTH_START = datetime(2026, 12, 1, tzinfo=UTC)
PAGE_SIZE = 2
MONTHLY = BillingCycle(interval=Interval.MONTH, frequency=1)
YEARLY = BillingCycle(interval=Interval.YEAR, frequency=1)
# What the mapping must never let through (the personal fields Stripe really sends).
NEVER = ("Never Read", "never-read@example.invalid", "4242", "Al Barsha", "+971500000000")

type Obj = dict[str, object]


def sid(prefix: str, n: int) -> str:
    """A Stripe-shaped id: prefix, underscore, 24 letters and digits."""
    return f"{prefix}_Fake{str(n).rjust(20, '0')}"


def when(day: int, hour: int = 9, month: int = 12) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=UTC)


def ts(day: int, hour: int = 9, month: int = 12) -> int:
    return int(when(day, hour, month).timestamp())


def price(n: int, amount: int | None, currency: str = "aed", interval: str = "month", **extra: object) -> Obj:
    return {
        "id": sid("price", n),
        "object": "price",
        "active": True,
        "billing_scheme": "per_unit",
        "currency": currency,
        "nickname": "free text we never read",
        "product": sid("prod", 1),
        "recurring": {"interval": interval, "interval_count": 1, "usage_type": "licensed"},
        "tax_behavior": "exclusive",
        "type": "recurring",
        "unit_amount": amount,
        "unit_amount_decimal": None if amount is None else str(amount),
        "metadata": {"note": "never read"},
        **extra,
    }


def item(n: int, item_price: Obj, quantity: int | None = 1, **extra: object) -> Obj:
    return {
        "id": sid("si", n),
        "object": "subscription_item",
        "price": item_price,
        "quantity": quantity,
        "tax_rates": [],
        "metadata": {},
        **extra,
    }


def sub(n: int, status: str, items: list[Obj], currency: str = "aed", **extra: object) -> Obj:
    return {
        "id": sid("sub", n),
        "object": "subscription",
        "customer": sid("cus", n),
        "status": status,
        "currency": currency,
        "created": ts(1, month=11),
        "start_date": ts(1, month=11),
        "canceled_at": None,
        "ended_at": None,
        "trial_end": None,
        "trial_start": None,
        "pause_collection": None,
        "discount": None,
        "discounts": [],
        "default_tax_rates": [],
        "automatic_tax": {"enabled": False, "liability": None},
        "description": "free text we never read",
        "metadata": {"coach": "Never Read"},
        "items": {"object": "list", "data": items, "has_more": False, "url": "/v1/subscription_items"},
        **extra,
    }


def invoice(n: int, subscription: int | None, total: int, tax: int | None, currency: str = "aed") -> Obj:
    return {
        "id": sid("in", n),
        "object": "invoice",
        "subscription": None if subscription is None else sid("sub", subscription),
        "currency": currency,
        "total": total,
        "tax": tax,
        "customer_email": "never-read@example.invalid",
        "customer_name": "Never Read",
        "customer_phone": "+971500000000",
    }


def charge(  # one Stripe charge's fields that matter
    n: int,
    status: str,
    amount: int,
    created: int,
    *,
    bill: Obj | None = None,
    currency: str = "aed",
    captured: bool = True,
    failure_code: str | None = None,
) -> Obj:
    return {
        "id": sid("ch", n),
        "object": "charge",
        "amount": amount,
        "amount_captured": amount if status == "succeeded" and captured else 0,
        "amount_refunded": 0,
        "captured": captured,
        "created": created,
        "currency": currency,
        "customer": sid("cus", n),
        "invoice": bill,
        "payment_intent": sid("pi", n),
        "status": status,
        "paid": status == "succeeded",
        "refunded": False,
        "failure_code": failure_code,
        "failure_message": "free text we never read",
        "billing_details": {
            "name": "Never Read",
            "email": "never-read@example.invalid",
            "phone": "+971500000000",
            "address": {"line1": "Al Barsha", "country": "AE"},
        },
        "payment_method_details": {"card": {"brand": "visa", "last4": "4242"}},
        "receipt_email": "never-read@example.invalid",
        "metadata": {},
    }


def dispute(n: int, status: str, of: Obj) -> Obj:
    return {
        "id": sid("dp", n),
        "object": "dispute",
        "amount": of["amount"],
        "charge": of["id"],
        "currency": of["currency"],
        "created": ts(4),
        "status": status,
        "reason": "fraudulent",
        "evidence": {"customer_name": "Never Read", "customer_email_address": "never-read@example.invalid"},
    }


def refund(n: int, status: str, amount: int, created: int, of: Obj, currency: str = "aed") -> Obj:
    return {
        "id": sid("re", n),
        "object": "refund",
        "amount": amount,
        "charge": of,
        "payment_intent": of["payment_intent"],
        "created": created,
        "currency": currency,
        "status": status,
        "reason": "requested_by_customer",
        "metadata": {"why": "free text we never read"},
    }


# ---------------------------------------------------------------- the account

SUBSCRIPTIONS: list[Obj] = [
    sub(1, "active", [item(1, price(1, 50_000))]),
    sub(2, "active", [item(2, price(2, 480_000, interval="year", tax_behavior="unspecified"))]),
    sub(3, "trialing", [item(3, price(1, 50_000))], trial_start=ts(1), trial_end=ts(12)),
    sub(4, "past_due", [item(4, price(4, 30_000), quantity=2)]),
    sub(5, "canceled", [item(5, price(1, 50_000))], canceled_at=ts(20, month=11), ended_at=ts(20, month=11)),
    sub(6, "incomplete", [item(6, price(1, 50_000))]),
    sub(7, "unpaid", [item(7, price(1, 50_000))]),
    sub(8, "active", [item(8, price(1, 50_000))], pause_collection={"behavior": "void", "resumes_at": None}),
    sub(9, "active", [item(9, price(9, 2_000, currency="usd"))], currency="usd"),
]

CH1 = charge(1, "succeeded", 52_500, ts(1), bill=invoice(1, 1, 52_500, 2_500))
CH2 = charge(2, "succeeded", 480_000, ts(2), bill=invoice(2, 2, 480_000, None))
CH4 = charge(4, "succeeded", 20_000, ts(4))  # a one-off session paid without an invoice
CH6 = charge(6, "succeeded", 50_000, ts(25, month=11), bill=invoice(6, 5, 50_000, None))
CHARGES: list[Obj] = [
    charge(7, "pending", 10_000, ts(5, 1)),
    charge(5, "succeeded", 2_000, ts(4, 10), bill=invoice(5, 9, 2_000, 0, "usd"), currency="usd"),
    CH4,
    charge(3, "failed", 63_000, ts(3), bill=invoice(3, 4, 63_000, 3_000), failure_code="card_declined"),
    CH2,
    CH1,
    CH6,
]
REFUNDS: list[Obj] = [
    refund(3, "failed", 1_000, ts(5, 2), CH4),
    refund(2, "succeeded", 5_000, ts(4), CH2),
    refund(1, "succeeded", 52_500, ts(3), CH1),
    refund(4, "succeeded", 50_000, ts(26, month=11), CH6),
]
DISPUTES: list[Obj] = [
    dispute(1, "needs_response", CH2),
    dispute(2, "won", CH6),
    dispute(3, "warning_under_review", CH4),
]
EXPECTED_OPEN_DISPUTES = 2
# The coaching business as it really is today: no subscriptions, one session paid in October.
BOOKING = charge(11, "succeeded", 75_000, ts(12, 14, month=10))


def bookings_world(charges: list[Obj] | None = None, refunds: list[Obj] | None = None) -> StripeWorld:
    """An account that sells one-off sessions only: never a subscription, no dispute."""
    return StripeWorld(
        subscriptions=[],
        charges=[BOOKING] if charges is None else charges,
        refunds=[] if refunds is None else refunds,
        disputes=[],
    )


# ---------------------------------------------------------------- what it must map to


def _sub(  # one expected subscription
    n: int,
    status: SubscriptionStatus,
    recurring: int | None,
    *,
    cycle: BillingCycle = MONTHLY,
    currency: str = "AED",
    canceled: datetime | None = None,
    trial_end: datetime | None = None,
) -> Subscription:
    return Subscription(
        source="stripe",
        provider_id=sid("sub", n),
        customer_ref=sid("cus", n),
        status=status,
        cycle=cycle,
        currency=currency,
        recurring_minor=recurring,
        started_at=when(1, month=11),
        canceled_at=canceled,
        trial_ends_at=trial_end,
        vendor_updated_at=NOW,
    )


EXPECTED_SUBSCRIPTIONS: tuple[Subscription, ...] = (
    _sub(1, SubscriptionStatus.ACTIVE, 50_000),
    _sub(2, SubscriptionStatus.ACTIVE, 480_000, cycle=YEARLY),
    _sub(3, SubscriptionStatus.TRIALING, 50_000, trial_end=when(12)),
    _sub(4, SubscriptionStatus.PAST_DUE, 60_000),
    _sub(5, SubscriptionStatus.CANCELED, 50_000, canceled=when(20, month=11)),
    _sub(6, SubscriptionStatus.INCOMPLETE, 50_000),
    _sub(7, SubscriptionStatus.PAUSED, 50_000),
    _sub(8, SubscriptionStatus.PAUSED, 50_000),
    _sub(9, SubscriptionStatus.ACTIVE, 2_000, currency="USD"),
)


def _pay(  # one expected payment
    n: int,
    status: PaymentStatus,
    amount: int,
    tax: int,
    occurred: datetime,
    *,
    sub_n: int | None = None,
    currency: str = "AED",
    error: str | None = None,
) -> Payment:
    return Payment(
        source="stripe",
        provider_id=sid("ch", n),
        transaction_ref=sid("pi", n),
        subscription_ref=None if sub_n is None else sid("sub", sub_n),
        customer_ref=sid("cus", n),
        status=status,
        currency=currency,
        amount_minor=amount,
        tax_minor=tax,
        error_code=error,
        occurred_at=occurred,
    )


EXPECTED_PAYMENTS: tuple[Payment, ...] = (
    _pay(7, PaymentStatus.PENDING, 10_000, 0, when(5, 1)),
    _pay(5, PaymentStatus.SUCCEEDED, 2_000, 0, when(4, 10), sub_n=9, currency="USD"),
    _pay(4, PaymentStatus.SUCCEEDED, 20_000, 0, when(4)),
    _pay(3, PaymentStatus.FAILED, 63_000, 3_000, when(3), sub_n=4, error="card_declined"),
    _pay(2, PaymentStatus.SUCCEEDED, 480_000, 0, when(2), sub_n=2),
    _pay(1, PaymentStatus.SUCCEEDED, 52_500, 2_500, when(1), sub_n=1),
    _pay(6, PaymentStatus.SUCCEEDED, 50_000, 0, when(25, month=11), sub_n=5),
)


def _refund(  # one expected refund
    n: int, status: RefundStatus, of: int, amount: int, tax: int, created: datetime, sub_n: int | None
) -> Refund:
    return Refund(
        source="stripe",
        provider_id=sid("re", n),
        kind=RefundKind.REFUND,
        status=status,
        transaction_ref=sid("pi", of),
        subscription_ref=None if sub_n is None else sid("sub", sub_n),
        currency="AED",
        amount_minor=amount,
        tax_minor=tax,
        created_at=created,
        vendor_updated_at=NOW,
    )


EXPECTED_REFUNDS: tuple[Refund, ...] = (
    _refund(3, RefundStatus.REJECTED, 4, 1_000, 0, when(5, 2), None),
    _refund(2, RefundStatus.APPROVED, 2, 5_000, 0, when(4), 2),
    _refund(1, RefundStatus.APPROVED, 1, 52_500, 2_500, when(3), 1),
    _refund(4, RefundStatus.APPROVED, 6, 50_000, 0, when(26, month=11), 5),
)
# Stripe lists newest first: the pending charge, then the USD renewal, the newest that succeeded.
EXPECTED_LAST_PAYMENT = EXPECTED_PAYMENTS[1]
# The one-off charge and the pending one have no invoice, so neither has a known tax; nor the refund of one.
EXPECTED_TAX_UNKNOWN = frozenset({sid("ch", 4), sid("ch", 7), sid("re", 3)})


# ---------------------------------------------------------------- the pretend API


# Made-up customers (G24); only their names are read, and only to fingerprint them. No name: skipped.
CUSTOMERS: list[Obj] = [
    {"id": f"cus_{n:014d}", "object": "customer", "name": name, "email": f"c{n}@example.com"}
    for n, name in enumerate(["Nadia Quellmoor", None, "Orrin", "  ", "Zoë Vantrell", ""])
]


class StripeWorld:
    """Answers Stripe's five list endpoints like Stripe (newest first, as given), and records each request."""

    def __init__(  # each list it can serve
        self,
        subscriptions: list[Obj] | None = None,
        charges: list[Obj] | None = None,
        refunds: list[Obj] | None = None,
        disputes: list[Obj] | None = None,
        customers: list[Obj] | None = None,
    ) -> None:
        self.lists: Mapping[str, list[Obj]] = {
            "/v1/subscriptions": SUBSCRIPTIONS if subscriptions is None else subscriptions,
            "/v1/charges": CHARGES if charges is None else charges,
            "/v1/refunds": REFUNDS if refunds is None else refunds,
            "/v1/disputes": DISPUTES if disputes is None else disputes,
            "/v1/customers": CUSTOMERS if customers is None else customers,
        }
        self.requests: list[httpx.Request] = []

    def serve(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method != "GET" or request.url.path not in self.lists:
            return httpx.Response(404, json={"error": {"type": "invalid_request_error"}})
        params = request.url.params
        rows = [_expanded(row, params.get("expand[]")) for row in self.lists[request.url.path]]
        if "created[gte]" in params:
            floor = int(params["created[gte]"])
            rows = [row for row in rows if _int(row["created"]) >= floor]
        if "starting_after" in params:
            ids = [row["id"] for row in rows]
            rows = rows[ids.index(params["starting_after"]) + 1 :]
        page = rows[:PAGE_SIZE]
        body = {"object": "list", "url": request.url.path, "data": page, "has_more": len(rows) > PAGE_SIZE}
        return httpx.Response(200, json=body)


def _int(value: object) -> int:
    assert isinstance(value, int)
    return value


def _expanded(row: Obj, expand: str | None) -> Obj:
    """Without ``expand[]`` Stripe sends ids, not objects; this pretend API does the same."""
    out = dict(row)
    if row.get("object") == "charge" and expand != "data.invoice":
        out["invoice"] = _id_of(row.get("invoice"))
    if row.get("object") == "refund" and expand != "data.charge.invoice":
        out["charge"] = _id_of(row["charge"])
    return out


def _id_of(value: object) -> object:
    return value.get("id") if isinstance(value, Mapping) else value
