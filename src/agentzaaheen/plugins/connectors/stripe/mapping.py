"""Stripe JSON → the SDK's Subscription, Payment and Refund.

Vendor JSON is untrusted. Only typed fields survive: ids, known enum values,
integer amounts and Unix times. Stripe's objects also carry names, emails,
addresses and card details (a charge's ``billing_details``, an invoice's
``customer_email``); none of those keys is ever read. A status we have never
seen raises ``SourceError(UNKNOWN_VALUE)`` so the read fails loudly instead of
guessing.

Two numbers Stripe does not always say exactly, and we never invent:

- **A subscription's price for one cycle.** Exact only for plain per-unit
  prices on the subscription's own cycle and currency, with every item seen,
  no tax inside the price and no discount in force. Anything else (metered or
  tiered prices, a tax-inclusive price, a coupon, more than the items Stripe
  embedded) gives ``recurring_minor=None``, which the metrics show as unknown.
- **The tax inside a payment or refund.** A charge carries no tax; its
  invoice does. The tax is exact when the invoice had no tax, or when the
  charge collected the whole invoice. Otherwise the row is marked
  ``tax_known=False`` and its ``tax_minor`` is a 0 placeholder the caller must
  not use (the dashboard then shows "revenue excluding tax" as unknown).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from agentzaaheen.core.sdk import (
    BillingCycle,
    Interval,
    Payment,
    PaymentStatus,
    Refund,
    RefundKind,
    RefundStatus,
    SourceError,
    SourceErrorCode,
    Subscription,
    SubscriptionStatus,
)

SOURCE = "stripe"

Json = Mapping[str, object]

_SUBSCRIPTION_STATUS = {
    "trialing": SubscriptionStatus.TRIALING,
    "active": SubscriptionStatus.ACTIVE,
    "past_due": SubscriptionStatus.PAST_DUE,
    # Retries ran out: still open, but no money is being collected. Counted like a pause
    # (not in MRR or subscribers), so it can only understate revenue, never overstate it.
    "unpaid": SubscriptionStatus.PAUSED,
    "paused": SubscriptionStatus.PAUSED,
    "canceled": SubscriptionStatus.CANCELED,
    "incomplete": SubscriptionStatus.INCOMPLETE,
    # The first payment never succeeded and the 23-hour window closed: never a paying customer.
    "incomplete_expired": SubscriptionStatus.INCOMPLETE,
}
# A subscription whose collection is paused stays "active" in Stripe but pays nothing.
_PAUSABLE = frozenset({SubscriptionStatus.ACTIVE, SubscriptionStatus.PAST_DUE})
_CHARGE_STATUSES = frozenset({"succeeded", "pending", "failed"})
_REFUND_STATUS = {
    "succeeded": RefundStatus.APPROVED,
    "pending": RefundStatus.PENDING,
    "requires_action": RefundStatus.PENDING,
    # No money went back in either case.
    "failed": RefundStatus.REJECTED,
    "canceled": RefundStatus.REJECTED,
}
# A dispute still waiting on us or on the bank; the rest are closed one way or the other.
_OPEN_DISPUTES = frozenset(
    {"warning_needs_response", "warning_under_review", "needs_response", "under_review"}
)
_CLOSED_DISPUTES = frozenset({"warning_closed", "won", "lost", "prevented"})
_INTERVALS = {i.value: i for i in Interval}
_ERROR_CODE_OK = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")


# ---------------------------------------------------------------- field readers


def _bad(what: str) -> SourceError:
    return SourceError(SourceErrorCode.BAD_RESPONSE, f"stripe sent an unusable {what}")


def obj(value: object, what: str) -> Json:
    """``value`` as a JSON object, or raise."""
    if not isinstance(value, Mapping):
        raise _bad(what)
    return value


def objects(value: object, what: str) -> list[Json]:
    """``value`` as a list of JSON objects, or raise."""
    if not isinstance(value, list):
        raise _bad(what)
    return [obj(item, what) for item in value]


def text(data: Json, key: str) -> str:
    """A required string field."""
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise _bad(key)
    return value


def whole(data: Json, key: str) -> int:
    """A required non-negative integer (Stripe sends amounts as integers of the smallest unit)."""
    value = data.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise _bad(key)
    return value


def stamp(data: Json, key: str) -> datetime:
    """A required Unix time in seconds."""
    return datetime.fromtimestamp(whole(data, key), tz=UTC)


def optional_stamp(data: Json, key: str) -> datetime | None:
    """A Unix time that may be null or missing."""
    if data.get(key) is None:
        return None
    return stamp(data, key)


def currency(data: Json, key: str = "currency") -> str:
    """Stripe's lower-case currency code, upper-cased (``aed`` → ``AED``)."""
    return text(data, key).upper()


def _ref(value: object, what: str) -> str | None:
    """An id that Stripe may send as a string, as an expanded object, or as null."""
    if value is None:
        return None
    if isinstance(value, str) and value:
        return value
    return text(obj(value, what), "id")


# ---------------------------------------------------------------- subscriptions


def subscription(data: Json, now: datetime) -> Subscription:
    """Map one Stripe subscription (API version pinned by the adapter)."""
    raw_status = text(data, "status")
    if raw_status not in _SUBSCRIPTION_STATUS:
        raise SourceError(SourceErrorCode.UNKNOWN_VALUE, "stripe sent a subscription status we do not know")
    status = _SUBSCRIPTION_STATUS[raw_status]
    if status in _PAUSABLE and data.get("pause_collection") is not None:
        status = SubscriptionStatus.PAUSED
    listing = obj(data.get("items"), "items")
    items = objects(listing.get("data"), "items")
    if not items:
        raise _bad("subscription with no items")
    sub_cycle = cycle(obj(items[0].get("price"), "price"))
    sub_currency = currency(data)
    return Subscription(
        source=SOURCE,
        provider_id=text(data, "id"),
        customer_ref=text(data, "customer"),
        status=status,
        cycle=sub_cycle,
        currency=sub_currency,
        recurring_minor=recurring_minor(
            data, items, every_item_seen=listing.get("has_more") is False, sub_cycle=sub_cycle, now=now
        ),
        started_at=optional_stamp(data, "start_date"),
        canceled_at=optional_stamp(data, "canceled_at"),
        trial_ends_at=optional_stamp(data, "trial_end"),
        # Stripe keeps no "updated" time on a subscription. The list is its state when we read
        # it, so the read time is when this version was true.
        vendor_updated_at=now,
    )


def cycle(price: Json) -> BillingCycle:
    """A recurring price's cycle: every ``interval_count`` ``recurring.interval``s."""
    recurring = obj(price.get("recurring"), "recurring")
    interval = text(recurring, "interval")
    if interval not in _INTERVALS:
        raise SourceError(SourceErrorCode.UNKNOWN_VALUE, "stripe sent a billing interval we do not know")
    count = recurring.get("interval_count")
    if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 366:
        raise _bad("interval_count")
    return BillingCycle(interval=_INTERVALS[interval], frequency=count)


def recurring_minor(
    data: Json, items: Sequence[Json], *, every_item_seen: bool, sub_cycle: BillingCycle, now: datetime
) -> int | None:
    """One cycle's price, excluding tax, or ``None`` when Stripe's set-up does not give it exactly."""
    if not every_item_seen or _discounted(data, now):
        return None
    automatic_tax = data.get("automatic_tax")
    automatic = isinstance(automatic_tax, Mapping) and automatic_tax.get("enabled") is True
    if _any_inclusive_rate(data.get("default_tax_rates")):
        return None
    sub_currency = currency(data)
    total = 0
    for item in items:
        line = _item_amount(item, sub_cycle=sub_cycle, sub_currency=sub_currency, automatic_tax=automatic)
        if line is None:
            return None
        total += line
    return total


def _item_amount(
    item: Json, *, sub_cycle: BillingCycle, sub_currency: str, automatic_tax: bool
) -> int | None:
    price = obj(item.get("price"), "price")
    recurring = obj(price.get("recurring"), "recurring")
    plain = (
        price.get("type") == "recurring"
        and price.get("billing_scheme") == "per_unit"
        and recurring.get("usage_type") == "licensed"
    )
    if not plain or cycle(price) != sub_cycle or currency(price) != sub_currency:
        return None  # metered, tiered, another cycle or another currency: no exact figure
    behaviour = price.get("tax_behavior")
    if behaviour == "inclusive" or (behaviour != "exclusive" and automatic_tax):
        return None  # tax inside the price, or Stripe Tax deciding with the account's default
    if _any_inclusive_rate(item.get("tax_rates")):
        return None
    unit, quantity = _count(price.get("unit_amount")), _count(item.get("quantity"))
    if unit is None or quantity is None:
        return None  # a missing amount or quantity is unknown, never 0
    return unit * quantity


def _count(value: object) -> int | None:
    """``value`` if it is a plain non-negative integer, else ``None``."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _any_inclusive_rate(rates: object) -> bool:
    """True if any tax rate puts tax inside the price (or the rates cannot be read)."""
    if rates is None:
        return False
    if not isinstance(rates, list):
        return True
    return any(not isinstance(rate, Mapping) or rate.get("inclusive") is not False for rate in rates)


def _discounted(data: Json, now: datetime) -> bool:
    """True if a discount is (or may be) in force: we do not read coupons' product lists yet."""
    others = data.get("discounts")
    ids = [] if others is None else others
    if not isinstance(ids, list) or len(ids) > 1:
        return True  # several discounts (or a list we cannot read): no exact figure
    single = data.get("discount")
    if single is None:
        return bool(ids)  # a discount we were only given the id of
    window = obj(single, "discount")
    starts, ends = optional_stamp(window, "start"), optional_stamp(window, "end")
    return not ((starts is not None and now < starts) or (ends is not None and now >= ends))


# ---------------------------------------------------------------- payments and refunds


@dataclass(frozen=True)
class Mapped[T]:
    """A mapped row, and whether its ``tax_minor`` is exact (``False``: a 0 placeholder)."""

    row: T
    tax_known: bool


def _invoice_tax(invoice: Json | None, charged: int) -> int | None:
    """The tax inside ``charged`` from its invoice, or ``None`` if Stripe does not say it exactly."""
    if invoice is None or "tax" not in invoice:
        return None
    if invoice.get("tax") is None:
        return 0  # Stripe sends null when no tax was applied to the invoice at all
    tax = whole(invoice, "tax")
    if tax == 0:
        return 0
    if charged == _count(invoice.get("total")) and tax <= charged:
        return tax
    return None  # part of an invoice: the tax share is Stripe's to say, not ours to guess


def _expanded_invoice(charge: Json) -> Json | None:
    invoice = charge.get("invoice")
    return invoice if isinstance(invoice, Mapping) else None  # an id alone: not expanded


def _charge_status(charge: Json) -> PaymentStatus:
    status = text(charge, "status")
    if status not in _CHARGE_STATUSES:
        raise SourceError(SourceErrorCode.UNKNOWN_VALUE, "stripe sent a charge status we do not know")
    if status == "failed":
        return PaymentStatus.FAILED
    if status == "pending":
        return PaymentStatus.PENDING
    if charge.get("captured") is True:
        return PaymentStatus.SUCCEEDED
    # Authorised only: released (refunded before capture) means it never collected anything.
    return PaymentStatus.CANCELED if charge.get("refunded") is True else PaymentStatus.PENDING


def _collected(charge: Json, status: PaymentStatus) -> int:
    if status is PaymentStatus.SUCCEEDED and charge.get("amount_captured") is not None:
        return whole(charge, "amount_captured")
    return whole(charge, "amount")


def transaction_of(charge: Json) -> str:
    """The transaction a charge belongs to: its payment intent, or the charge itself."""
    return _ref(charge.get("payment_intent"), "payment_intent") or text(charge, "id")


def payment(charge: Json) -> Mapped[Payment]:
    """Map one Stripe charge: one attempt to collect money."""
    status = _charge_status(charge)
    charged = _collected(charge, status)
    invoice = _expanded_invoice(charge)
    tax = _invoice_tax(invoice, charged)
    return Mapped(
        Payment(
            source=SOURCE,
            provider_id=text(charge, "id"),
            transaction_ref=transaction_of(charge),
            subscription_ref=None if invoice is None else _ref(invoice.get("subscription"), "subscription"),
            customer_ref=_ref(charge.get("customer"), "customer"),
            status=status,
            currency=currency(charge),
            amount_minor=charged,
            tax_minor=0 if tax is None else tax,
            error_code=_error_code(charge.get("failure_code")),
            occurred_at=stamp(charge, "created"),
        ),
        tax_known=tax is not None,
    )


def _error_code(raw: object) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, str) and 0 < len(raw) <= 64 and set(raw) <= _ERROR_CODE_OK:
        return raw
    return "unrecognised"


def refund(data: Json, now: datetime) -> Mapped[Refund]:
    """Map one Stripe refund (its charge and that charge's invoice expanded, where Stripe has them)."""
    raw_status = text(data, "status")
    if raw_status not in _REFUND_STATUS:
        raise SourceError(SourceErrorCode.UNKNOWN_VALUE, "stripe sent a refund status we do not know")
    amount = whole(data, "amount")
    raw_charge = data.get("charge")
    charge = raw_charge if isinstance(raw_charge, Mapping) else None
    invoice = None if charge is None else _expanded_invoice(charge)
    tax = None
    if charge is not None:
        charge_tax = _invoice_tax(invoice, whole(charge, "amount"))
        if charge_tax == 0:
            tax = 0
        elif charge_tax is not None and amount == whole(charge, "amount"):
            tax = charge_tax  # the whole charge came back, so all of its tax did too
    transaction = _ref(data.get("payment_intent"), "payment_intent") or _ref(raw_charge, "charge")
    if transaction is None:
        raise _bad("refund with no charge or payment intent")
    return Mapped(
        Refund(
            source=SOURCE,
            provider_id=text(data, "id"),
            kind=RefundKind.REFUND,
            status=_REFUND_STATUS[raw_status],
            transaction_ref=transaction,
            subscription_ref=None if invoice is None else _ref(invoice.get("subscription"), "subscription"),
            currency=currency(data),
            amount_minor=amount,
            tax_minor=0 if tax is None else tax,
            created_at=stamp(data, "created"),
            # Stripe keeps no "updated" time on a refund; the read time is when this status was true.
            vendor_updated_at=now,
        ),
        tax_known=tax is not None,
    )


def open_disputes(disputes: Sequence[Json]) -> int | None:
    """How many disputes are still open; ``None`` if any has a status we do not know (never a guess)."""
    statuses = [text(dispute, "status") for dispute in disputes]
    if any(status not in _OPEN_DISPUTES | _CLOSED_DISPUTES for status in statuses):
        return None
    return sum(1 for status in statuses if status in _OPEN_DISPUTES)
