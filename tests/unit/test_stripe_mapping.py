"""Stripe JSON → SDK shapes: every price, tax and status rule, and never a guessed number."""

from __future__ import annotations

import pytest

from agentzaaheen.core.sdk import (
    BillingCycle,
    Interval,
    PaymentStatus,
    RefundStatus,
    SourceError,
    SourceErrorCode,
    SubscriptionStatus,
)
from agentzaaheen.plugins.connectors.stripe import mapping
from tests.fixtures import stripe_world as world
from tests.fixtures.stripe_world import Obj, charge, invoice, item, price, refund, sub, ts

NOW = world.NOW
METERED = {"interval": "month", "interval_count": 1, "usage_type": "metered"}


def recurring(data: Obj) -> int | None:
    return mapping.subscription(data, NOW).recurring_minor


# ---------------------------------------------------------------- subscriptions


@pytest.mark.parametrize(
    ("raw", "mapped"),
    [
        ("trialing", SubscriptionStatus.TRIALING),
        ("active", SubscriptionStatus.ACTIVE),
        ("past_due", SubscriptionStatus.PAST_DUE),
        ("unpaid", SubscriptionStatus.PAUSED),
        ("paused", SubscriptionStatus.PAUSED),
        ("canceled", SubscriptionStatus.CANCELED),
        ("incomplete", SubscriptionStatus.INCOMPLETE),
        ("incomplete_expired", SubscriptionStatus.INCOMPLETE),
    ],
)
def test_every_stripe_status_maps(raw: str, mapped: SubscriptionStatus) -> None:
    assert mapping.subscription(sub(1, raw, [item(1, price(1, 100))]), NOW).status is mapped


def test_paused_collection_counts_as_paused_even_when_stripe_says_active() -> None:
    paused = sub(1, "past_due", [item(1, price(1, 100))], pause_collection={"behavior": "void"})
    assert mapping.subscription(paused, NOW).status is SubscriptionStatus.PAUSED
    trial = sub(1, "trialing", [item(1, price(1, 100))], pause_collection={"behavior": "void"})
    assert mapping.subscription(trial, NOW).status is SubscriptionStatus.TRIALING


def test_an_unseen_status_fails_loudly() -> None:
    with pytest.raises(SourceError) as caught:
        mapping.subscription(sub(1, "hibernating", [item(1, price(1, 100))]), NOW)
    assert caught.value.code is SourceErrorCode.UNKNOWN_VALUE


def test_several_items_on_one_cycle_add_up_price_times_quantity() -> None:
    data = sub(1, "active", [item(1, price(1, 10_000), quantity=3), item(2, price(2, 2_500))])
    assert recurring(data) == 32_500


def test_the_cycle_comes_from_the_price_interval_and_count() -> None:
    fortnightly = price(1, 700, recurring={"interval": "week", "interval_count": 2, "usage_type": "licensed"})
    mapped = mapping.subscription(sub(1, "active", [item(1, fortnightly)]), NOW)
    assert mapped.cycle == BillingCycle(interval=Interval.WEEK, frequency=2)
    assert mapped.recurring_minor == 700


@pytest.mark.parametrize(
    "items",
    [
        [item(1, price(1, 100)), item(2, price(2, 100, currency="usd"))],  # mixed currencies
        [item(1, price(1, 100)), item(2, price(2, 100, interval="year"))],  # mixed cycles
        [item(1, price(1, None))],  # tiered or decimal: no unit amount
        [item(1, price(1, 100, billing_scheme="tiered"))],
        [item(1, price(1, 100, recurring=METERED))],
        [item(1, price(1, 100, tax_behavior="inclusive"))],
        [item(1, price(1, 100), quantity=None)],  # missing quantity: unknown, never 0
        [item(1, price(1, 100), tax_rates=[{"id": "txr_1", "inclusive": True}])],
        [item(1, price(1, 100), tax_rates="odd")],
    ],
)
def test_set_ups_without_an_exact_price_are_unknown_never_invented(items: list[Obj]) -> None:
    assert recurring(sub(1, "active", items)) is None


def test_an_exclusive_tax_rate_keeps_the_price_exact() -> None:
    data = sub(1, "active", [item(1, price(1, 100))], default_tax_rates=[{"id": "txr_1", "inclusive": False}])
    assert recurring(data) == 100


def test_stripe_tax_with_an_unspecified_price_is_unknown() -> None:
    plain = [item(1, price(1, 100, tax_behavior="unspecified"))]
    assert recurring(sub(1, "active", plain)) == 100
    assert recurring(sub(1, "active", plain, automatic_tax={"enabled": True})) is None
    exclusive = [item(1, price(1, 100))]
    assert recurring(sub(1, "active", exclusive, automatic_tax={"enabled": True})) == 100


def test_items_stripe_did_not_send_make_the_price_unknown() -> None:
    data = sub(1, "active", [item(1, price(1, 100))])
    data["items"] = {"object": "list", "data": [item(1, price(1, 100))], "has_more": True}
    assert recurring(data) is None


def test_discounts_make_the_price_unknown_while_in_force() -> None:
    items = [item(1, price(1, 100))]
    in_force = {"coupon": {"percent_off": 20}, "start": ts(1), "end": None}
    assert recurring(sub(1, "active", items, discount=in_force, discounts=["di_1"])) is None
    ended = {"coupon": {"percent_off": 20}, "start": ts(1, month=10), "end": ts(1, month=11)}
    assert recurring(sub(1, "active", items, discount=ended, discounts=["di_1"])) == 100
    later = {"coupon": {"amount_off": 50}, "start": ts(20), "end": None}
    assert recurring(sub(1, "active", items, discount=later)) == 100
    assert recurring(sub(1, "active", items, discounts=["di_1"])) is None  # an id only
    assert recurring(sub(1, "active", items, discount=ended, discounts=["di_1", "di_2"])) is None
    assert recurring(sub(1, "active", items, discounts="odd")) is None


def test_a_subscription_without_items_or_customer_is_a_bad_response() -> None:
    with pytest.raises(SourceError) as caught:
        mapping.subscription(sub(1, "active", []), NOW)
    assert caught.value.code is SourceErrorCode.BAD_RESPONSE
    with pytest.raises(SourceError):
        mapping.subscription(sub(1, "active", [item(1, price(1, 100))], customer=None), NOW)


@pytest.mark.parametrize(
    "recurring_part",
    [
        {"interval": "fortnight", "interval_count": 1, "usage_type": "licensed"},
        {"interval": "month", "interval_count": 0, "usage_type": "licensed"},
        {"interval": "month", "interval_count": True, "usage_type": "licensed"},
    ],
)
def test_an_odd_interval_never_becomes_a_guess(recurring_part: Obj) -> None:
    with pytest.raises(SourceError):
        mapping.subscription(sub(1, "active", [item(1, price(1, 100, recurring=recurring_part))]), NOW)


def test_times_are_unix_seconds_in_utc() -> None:
    mapped = mapping.subscription(world.SUBSCRIPTIONS[4], NOW)
    assert mapped.canceled_at == world.when(20, month=11)
    assert mapped.started_at == world.when(1, month=11)
    with pytest.raises(SourceError):
        mapping.subscription(dict(world.SUBSCRIPTIONS[0], start_date="2026-11-01"), NOW)


# ---------------------------------------------------------------- charges


def test_an_authorised_but_uncaptured_charge_is_pending_and_a_released_one_canceled() -> None:
    held = charge(1, "succeeded", 1_000, ts(1), captured=False)
    assert mapping.payment(held).row.status is PaymentStatus.PENDING
    released = dict(held, refunded=True)
    assert mapping.payment(released).row.status is PaymentStatus.CANCELED


def test_a_partly_captured_charge_counts_what_was_captured() -> None:
    partly = dict(charge(1, "succeeded", 1_000, ts(1)), amount_captured=600)
    assert mapping.payment(partly).row.amount_minor == 600


def test_tax_is_known_only_when_stripe_says_it_exactly() -> None:
    whole_invoice = mapping.payment(charge(1, "succeeded", 10_500, ts(1), bill=invoice(1, 1, 10_500, 500)))
    assert (whole_invoice.row.tax_minor, whole_invoice.tax_known) == (500, True)
    part = mapping.payment(charge(1, "succeeded", 5_000, ts(1), bill=invoice(1, 1, 10_500, 500)))
    assert part.tax_known is False
    no_tax_line = dict(invoice(1, 1, 10_000, None))
    del no_tax_line["tax"]
    assert mapping.payment(charge(1, "succeeded", 10_000, ts(1), bill=no_tax_line)).tax_known is False
    only_an_id = charge(1, "succeeded", 10_000, ts(1), bill=None)
    only_an_id["invoice"] = "in_FakeNotExpanded"
    assert mapping.payment(only_an_id).tax_known is False
    assert mapping.payment(only_an_id).row.subscription_ref is None


def test_a_negative_or_odd_amount_is_a_bad_response() -> None:
    for odd in (-1, "100", 1.5, True):
        with pytest.raises(SourceError):
            mapping.payment(dict(charge(1, "failed", 1, ts(1)), amount=odd))


def test_an_unseen_charge_status_fails_loudly() -> None:
    with pytest.raises(SourceError) as caught:
        mapping.payment(charge(1, "reversed", 100, ts(1)))
    assert caught.value.code is SourceErrorCode.UNKNOWN_VALUE


def test_failure_codes_pass_only_as_plain_codes() -> None:
    assert mapping.payment(charge(1, "failed", 1, ts(1), failure_code="expired_card")).row.error_code == (
        "expired_card"
    )
    odd = charge(1, "failed", 1, ts(1), failure_code="Card <declined> for Never Read")
    assert mapping.payment(odd).row.error_code == "unrecognised"


def test_a_charge_without_a_payment_intent_is_its_own_transaction() -> None:
    alone = dict(charge(1, "succeeded", 1, ts(1)), payment_intent=None, customer=None)
    mapped = mapping.payment(alone).row
    assert mapped.transaction_ref == world.sid("ch", 1)
    assert mapped.customer_ref is None


# ---------------------------------------------------------------- refunds


@pytest.mark.parametrize(
    ("raw", "mapped"),
    [
        ("succeeded", RefundStatus.APPROVED),
        ("pending", RefundStatus.PENDING),
        ("requires_action", RefundStatus.PENDING),
        ("failed", RefundStatus.REJECTED),
        ("canceled", RefundStatus.REJECTED),
    ],
)
def test_every_refund_status_maps(raw: str, mapped: RefundStatus) -> None:
    assert mapping.refund(refund(1, raw, 100, ts(1), world.CH1), NOW).row.status is mapped


def test_a_partial_refund_of_a_taxed_charge_has_unknown_tax() -> None:
    partial = mapping.refund(refund(1, "succeeded", 10_000, ts(3), world.CH1), NOW)
    assert partial.tax_known is False
    full = mapping.refund(refund(1, "succeeded", 52_500, ts(3), world.CH1), NOW)
    assert (full.row.tax_minor, full.tax_known) == (2_500, True)


def test_a_refund_of_an_unexpanded_charge_keeps_its_transaction_but_not_its_tax() -> None:
    data = refund(1, "succeeded", 100, ts(3), world.CH1)
    data["charge"] = world.sid("ch", 1)
    data["payment_intent"] = None
    mapped = mapping.refund(data, NOW)
    assert mapped.row.transaction_ref == world.sid("ch", 1)
    assert mapped.tax_known is False


def test_a_refund_with_nothing_to_point_at_is_a_bad_response() -> None:
    data = dict(refund(1, "succeeded", 100, ts(3), world.CH1), charge=None, payment_intent=None)
    with pytest.raises(SourceError) as caught:
        mapping.refund(data, NOW)
    assert caught.value.code is SourceErrorCode.BAD_RESPONSE


def test_an_unseen_refund_status_fails_loudly() -> None:
    with pytest.raises(SourceError) as caught:
        mapping.refund(refund(1, "lost", 100, ts(1), world.CH1), NOW)
    assert caught.value.code is SourceErrorCode.UNKNOWN_VALUE
