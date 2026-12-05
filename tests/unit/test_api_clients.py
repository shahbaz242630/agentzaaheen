"""The Clients card: live counts while fresh, unknown once old or empty, never a customer id."""

from datetime import UTC, datetime, timedelta

import pytest

from agentzaaheen.core.api.clients import CARD_ID, LABELS, NO_SUBSCRIPTIONS, clients_card
from agentzaaheen.core.api.views import Card, Count, NotKnown
from agentzaaheen.core.metrics import START_MISSING, Freshness
from agentzaaheen.core.sdk import BillingCycle, Interval, Subscription, SubscriptionStatus

READ_AT = datetime(2026, 12, 5, 6, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
S = SubscriptionStatus
CUSTOMER_REFS = (
    "ctm_01aaaaaaaaaaaaaaaaaaaaaaaa",
    "ctm_01bbbbbbbbbbbbbbbbbbbbbbbb",
    "ctm_01cccccccccccccccccccccc",
)


def sub(
    n: int,
    status: SubscriptionStatus,
    customer: int,
    *,
    started: datetime | None = READ_AT - timedelta(days=90),
    canceled: datetime | None = None,
) -> Subscription:
    return Subscription(
        source="paddle",
        provider_id=f"sub_{n}",
        customer_ref=CUSTOMER_REFS[customer],
        status=status,
        cycle=BillingCycle(interval=Interval.MONTH, frequency=1),
        currency="USD",
        recurring_minor=500,
        started_at=started,
        canceled_at=canceled,
        vendor_updated_at=READ_AT,
    )


ROWS = (
    sub(1, S.ACTIVE, 0),
    sub(2, S.PAST_DUE, 0),
    sub(3, S.TRIALING, 1, started=READ_AT - timedelta(days=2)),
    sub(4, S.CANCELED, 2, canceled=READ_AT - timedelta(days=4)),
)


def card(rows: tuple[Subscription, ...] = ROWS, *, age: timedelta = timedelta(minutes=5)) -> Card:
    return clients_card(rows, read_at=READ_AT, now=READ_AT + age, schedule=HOUR, source_label="Paddle (live)")


def test_a_fresh_read_shows_counts_with_what_each_one_means() -> None:
    shown = card()
    assert (shown.id, shown.title, shown.source) == (CARD_ID, "Clients", "Paddle (live)")
    assert shown.sample is False
    assert shown.freshness is Freshness.FRESH
    assert shown.last_success_at == READ_AT
    assert [m.label for m in shown.metrics] == list(LABELS)
    by_label = {m.label: m for m in shown.metrics}
    assert by_label["Paying customers"].value == Count(value=1)
    assert by_label["Paying customers"].detail == "Active or past due; trials not counted"
    assert by_label["Ever subscribed"].value == Count(value=3)
    assert by_label["New this week"].value == Count(value=1)
    assert by_label["New this week"].detail == "First subscription or trial, last 7 days"
    assert by_label["Cancelled"].value == Count(value=1)
    assert by_label["Cancelled"].detail == "Subscriptions, last 30 days"
    assert shown.entries == ()


def test_the_windows_end_at_the_read_not_at_the_moment_it_is_shown() -> None:
    six_days = (sub(1, S.ACTIVE, 0, started=READ_AT - timedelta(days=6, hours=23)),)
    # Shown 59 minutes later: still "new this week" as of the read, the time the card is dated.
    by_label = {m.label: m for m in card(six_days, age=timedelta(minutes=59)).metrics}
    assert by_label["New this week"].value == Count(value=1)


@pytest.mark.parametrize("age", [timedelta(hours=2, minutes=1), timedelta(hours=7)])
def test_an_old_read_hides_every_number(age: timedelta) -> None:
    shown = card(age=age)
    assert shown.freshness in {Freshness.STALE, Freshness.ALERT}
    assert shown.last_success_at == READ_AT  # still honestly dated
    assert all(isinstance(m.value, NotKnown) for m in shown.metrics)
    assert {m.value.reason for m in shown.metrics if isinstance(m.value, NotKnown)} == {
        f"freshness.{shown.freshness.value}"
    }


def test_an_empty_read_is_unknown_never_zero() -> None:
    shown = card(())
    assert shown.freshness is Freshness.FRESH
    assert [m.value for m in shown.metrics] == [NotKnown(reason=NO_SUBSCRIPTIONS)] * len(LABELS)
    assert "no subscriptions" in shown.entries[0].text


def test_one_missing_date_makes_only_its_own_count_unknown() -> None:
    rows = (*ROWS, sub(5, S.ACTIVE, 1, started=None))
    by_label = {m.label: m.value for m in card(rows).metrics}
    assert by_label["New this week"] == NotKnown(reason=START_MISSING)
    assert by_label["Paying customers"] == Count(value=2)
    assert by_label["Cancelled"] == Count(value=1)


def test_no_customer_id_ever_reaches_the_card() -> None:
    for shown in (card(), card(()), card(age=timedelta(hours=3))):
        as_json = shown.model_dump_json()
        assert not any(ref in as_json for ref in CUSTOMER_REFS)
        assert "ctm_" not in as_json
