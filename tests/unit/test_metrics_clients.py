"""Client counts for the Clients card: distinct customers, honest windows, unknown never 0."""

from datetime import UTC, datetime, timedelta

from agentzaaheen.core.metrics import (
    CANCEL_MISSING,
    START_MISSING,
    Unknown,
    cancelled,
    ever_subscribed,
    new_customers,
    paying_customers,
)
from agentzaaheen.core.sdk import BillingCycle, Interval, Subscription, SubscriptionStatus

NOW = datetime(2026, 12, 5, 6, 0, tzinfo=UTC)
WEEK_AGO = NOW - timedelta(days=7)
MONTH_AGO = NOW - timedelta(days=30)
LONG_AGO = NOW - timedelta(days=400)
S = SubscriptionStatus


def sub(
    n: int,
    status: SubscriptionStatus = S.ACTIVE,
    *,
    customer: int | None = None,
    started: datetime | None = LONG_AGO,
    canceled: datetime | None = None,
    source: str = "paddle",
) -> Subscription:
    return Subscription(
        source=source,
        provider_id=f"sub_{n}",
        customer_ref=f"ctm_{customer if customer is not None else n}",
        status=status,
        cycle=BillingCycle(interval=Interval.MONTH, frequency=1),
        currency="USD",
        recurring_minor=500,
        started_at=started,
        canceled_at=canceled,
        vendor_updated_at=LONG_AGO,
    )


# ---------------------------------------------------------------- paying and ever


def test_paying_counts_each_customer_once_and_leaves_out_trials_and_leavers() -> None:
    rows = [
        sub(1, S.ACTIVE, customer=1),
        sub(2, S.PAST_DUE, customer=1),  # the same customer twice: counted once
        sub(3, S.PAST_DUE, customer=2),  # a failed renewal still in its grace period: still paying
        sub(4, S.TRIALING, customer=3),  # not paying yet
        sub(5, S.CANCELED, customer=4, canceled=LONG_AGO),
        sub(6, S.PAUSED, customer=5),
        sub(7, S.INCOMPLETE, customer=6),
    ]
    assert paying_customers(rows) == 2


def test_the_same_customer_id_in_two_sources_is_two_customers() -> None:
    rows = [sub(1, customer=1), sub(2, customer=1, source="stripe")]
    assert paying_customers(rows) == 2
    assert ever_subscribed(rows) == 2


def test_ever_subscribed_counts_every_status_once_per_customer() -> None:
    rows = [
        sub(1, S.ACTIVE, customer=1),
        sub(2, S.CANCELED, customer=1, canceled=LONG_AGO),
        sub(3, S.TRIALING, customer=2),
        sub(4, S.CANCELED, customer=3, canceled=LONG_AGO),
    ]
    assert ever_subscribed(rows) == 3


def test_no_rows_count_zero_here_the_card_decides_what_an_empty_read_means() -> None:
    assert paying_customers([]) == 0
    assert ever_subscribed([]) == 0
    assert new_customers([], WEEK_AGO, NOW) == 0
    assert cancelled([], MONTH_AGO, NOW) == 0


# ---------------------------------------------------------------- new this week


def test_new_counts_customers_whose_first_subscription_started_in_the_window() -> None:
    rows = [
        sub(1, customer=1, started=NOW - timedelta(days=2)),
        sub(2, S.TRIALING, customer=2, started=NOW - timedelta(hours=1)),  # a trial is a new client too
        sub(3, customer=3, started=NOW - timedelta(days=20)),
    ]
    assert new_customers(rows, WEEK_AGO, NOW) == 2


def test_new_window_includes_its_start_and_excludes_its_end() -> None:
    rows = [
        sub(1, customer=1, started=WEEK_AGO),  # exactly 7 days ago: in
        sub(2, customer=2, started=WEEK_AGO - timedelta(microseconds=1)),  # just before: out
        sub(3, customer=3, started=NOW),  # at the end: out (the next window has it)
        sub(4, customer=4, started=NOW - timedelta(microseconds=1)),  # just before the end: in
    ]
    assert new_customers(rows, WEEK_AGO, NOW) == 2


def test_a_returning_customer_is_not_new() -> None:
    rows = [
        sub(1, S.CANCELED, customer=1, started=LONG_AGO, canceled=MONTH_AGO - timedelta(days=5)),
        sub(2, customer=1, started=NOW - timedelta(days=1)),  # came back this week
    ]
    assert new_customers(rows, WEEK_AGO, NOW) == 0


def test_two_new_subscriptions_from_one_customer_are_one_new_client() -> None:
    rows = [
        sub(1, customer=1, started=NOW - timedelta(days=1)),
        sub(2, customer=1, started=NOW - timedelta(days=3)),
    ]
    assert new_customers(rows, WEEK_AGO, NOW) == 1


def test_new_is_unknown_when_any_start_date_is_missing() -> None:
    rows = [sub(1, started=NOW - timedelta(days=1)), sub(2, started=None)]
    assert new_customers(rows, WEEK_AGO, NOW) == Unknown(START_MISSING)


# ---------------------------------------------------------------- cancelled


def test_cancelled_counts_subscriptions_cancelled_in_the_last_30_days() -> None:
    rows = [
        sub(1, S.CANCELED, customer=1, canceled=NOW - timedelta(days=3)),
        sub(2, S.CANCELED, customer=1, canceled=NOW - timedelta(days=10)),  # same customer, two leave
        sub(3, S.CANCELED, customer=2, canceled=NOW - timedelta(days=45)),  # too long ago
        sub(4, S.ACTIVE, customer=3),
    ]
    assert cancelled(rows, MONTH_AGO, NOW) == 2


def test_cancelled_window_includes_its_start_and_excludes_its_end() -> None:
    rows = [
        sub(1, S.CANCELED, canceled=MONTH_AGO),
        sub(2, S.CANCELED, canceled=MONTH_AGO - timedelta(microseconds=1)),
        sub(3, S.CANCELED, canceled=NOW),
    ]
    assert cancelled(rows, MONTH_AGO, NOW) == 1


def test_a_cancelled_trial_counts_as_a_cancellation() -> None:
    rows = [sub(1, S.CANCELED, started=NOW - timedelta(days=5), canceled=NOW - timedelta(days=1))]
    assert cancelled(rows, MONTH_AGO, NOW) == 1


def test_cancelled_is_unknown_when_a_cancelled_subscription_has_no_date() -> None:
    rows = [sub(1, S.CANCELED, canceled=NOW - timedelta(days=1)), sub(2, S.CANCELED, canceled=None)]
    assert cancelled(rows, MONTH_AGO, NOW) == Unknown(CANCEL_MISSING)


def test_an_active_subscription_without_a_cancel_date_is_fine() -> None:
    assert cancelled([sub(1, S.ACTIVE, canceled=None)], MONTH_AGO, NOW) == 0
