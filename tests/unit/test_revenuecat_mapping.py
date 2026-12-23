"""RevenueCat's JSON becomes our totals exactly, or is refused: nothing is guessed."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from agentzaaheen.core.sdk import MoneyTotal, SourceError, SourceErrorCode
from agentzaaheen.plugins.connectors.revenuecat import mapping
from tests.fixtures.revenuecat_world import metric


def _overview(*metrics: object) -> dict[str, object]:
    return {"object": "overview_metrics", "metrics": list(metrics), "currency": "USD"}


@pytest.mark.parametrize(
    ("amount", "code", "minor"),
    [("12.34", "USD", 1234), ("1200", "JPY", 1200), ("1.234", "KWD", 1234), ("-5.5", "EUR", -550),
     ("0.005", "USD", 1)],
)  # fmt: skip
def test_money_is_exact_minor_units_of_its_own_currency(amount: str, code: str, minor: int) -> None:
    assert mapping.money(Decimal(amount), code) == MoneyTotal(minor=minor, currency=code)


def test_a_metric_is_found_by_its_id_first_then_by_its_display_name() -> None:
    by_name = mapping.overview(_overview(metric("x1", "Active Subscriptions", 7), metric("x2", "MRR", 9.5)))
    assert by_name == {"active_subscriptions": Decimal(7), "mrr": Decimal("9.5")}
    both = mapping.overview(_overview(metric("other", "MRR", 1), metric("mrr", "Monthly revenue", 2)))
    assert both == {"mrr": Decimal(2)}


def test_other_metrics_are_left_alone_whatever_they_hold() -> None:
    odd = {"object": "overview_metric", "id": 5, "name": None}
    assert mapping.overview(_overview(metric("active_users", "Active Customers", "many"), odd)) == {}


@pytest.mark.parametrize("value", [True, "12", None, float("nan"), float("inf")])
def test_a_value_that_is_not_a_plain_number_is_refused(value: object) -> None:
    with pytest.raises(SourceError) as caught:
        mapping.overview(_overview(metric("mrr", "MRR", value)))
    assert caught.value.code is SourceErrorCode.BAD_RESPONSE


@pytest.mark.parametrize(
    "answer",
    [{}, {"object": "list", "metrics": []}, {"object": "overview_metrics"}, _overview("not an object")],
)
def test_an_answer_of_another_shape_is_refused(answer: dict[str, object]) -> None:
    with pytest.raises(SourceError):
        mapping.overview(answer)


@pytest.mark.parametrize("currency", [None, "usd", "US", "US1", "ÜSD", 5])
def test_money_in_no_known_currency_is_refused(currency: object) -> None:
    with pytest.raises(SourceError):
        mapping.currency({"currency": currency})


def test_a_count_is_a_whole_number_or_not_known() -> None:
    assert mapping.count(None) is None
    assert mapping.count(Decimal("34.0")) == 34
    for bad in ("1.5", "-1"):
        with pytest.raises(SourceError):
            mapping.count(Decimal(bad))


@pytest.mark.parametrize("change", ["object", "revenue_type", "start_date", "end_date"])
def test_revenue_must_answer_the_question_asked(change: str) -> None:
    answer: dict[str, object] = {
        "object": "revenue_metric",
        "start_date": "2026-10-01",
        "end_date": "2026-10-18",
        "currency": "USD",
        "value": 10,
        "revenue_type": "revenue",
    }
    asked = {"start": date(2026, 10, 1), "end": date(2026, 10, 18)}
    assert mapping.revenue(answer, kind="revenue", **asked) == MoneyTotal(minor=1000, currency="USD")
    with pytest.raises(SourceError):
        mapping.revenue({**answer, change: "other"}, kind="revenue", **asked)
