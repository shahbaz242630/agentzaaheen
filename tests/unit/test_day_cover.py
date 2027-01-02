"""Which days an answer's numbers cover, and this month's running totals: every number is made up."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

import pytest

from agentzaaheen.core.api.connector_reads import CardShown, changes_text, history_text
from agentzaaheen.core.api.running_totals import HEAD, running_lines
from agentzaaheen.core.api.summary import SourceFact
from agentzaaheen.core.api.views import Count, Metric, Money, NotKnown, Value
from agentzaaheen.core.sdk.day_cover import (
    DayCover,
    cover_line,
    cover_note,
    cover_of,
    covers_in,
    notes_for,
    without_cover_notes,
)
from tests.unit.test_connector_reads_more import _row, _summary

TODAY = date(2026, 6, 20)
START = TODAY - timedelta(days=29)  # 22 May
JUNE = date(2026, 6, 1)
TILL = CardShown("till", "Till", "Revenue")  # a payment service we do not have


def _sales(minor: int, currency: str = "AED") -> Metric:
    return Metric(label="Sales", value=Money(minor=minor, currency=currency), detail="This month")


def _history(numbers: dict[date, tuple[Metric, ...]], days: int = 30) -> str:
    rows = [
        _row(day, _summary(day, sources=[SourceFact(card="till", title="Revenue", metrics=m, flagged=())]))
        for day, m in numbers.items()
    ]
    return history_text(TILL, "Bakery", rows, days=days, today=TODAY)


def _days(count: int, first: date = JUNE) -> list[date]:
    return [first + timedelta(days=n) for n in range(count)]


# ---- which days have numbers


def test_an_answer_with_missing_days_says_where_its_numbers_really_start() -> None:
    text = _history({day: (Metric(label="MRR", value=Count(value=3)),) for day in _days(20)})
    assert (
        "Days with numbers: 20 of the 30 days asked for (Till, 2026-05-22 to 2026-06-20), the first "
        "2026-06-01 and the last 2026-06-20. There are no Till numbers before 2026-06-01: say so in your "
        "answer, and never call 2026-06-01 the start of the period." in text
    )
    assert covers_in(text) == (DayCover("Till", START, TODAY, 20, JUNE, TODAY),)


@pytest.mark.parametrize(
    ("days", "whole"),
    [
        ([], False),
        (_days(30, START), True),
        (_days(29, START), True),  # only today's summary is not made yet
        (_days(29, START + timedelta(days=1)), False),
        (_days(28, START), False),
    ],
)
def test_the_line_reads_back_as_written(days: Sequence[date], whole: bool) -> None:
    cover = cover_of("Till", START, TODAY, days)
    assert cover.whole is whole
    assert covers_in(f"before\n{cover_line(cover)}\nafter") == (cover,)


def test_a_line_with_no_real_day_is_not_ours() -> None:
    assert covers_in("Days with numbers: 1 of the 7 days asked for (Till, 2026-13-01 to 2026-13-07).") == ()


def test_the_note_goes_on_the_finding_that_names_the_source() -> None:
    till, kiosk = (cover_of(name, START, TODAY, _days(20)) for name in ("Till", "Kiosk"))
    week = cover_of("Till", TODAY - timedelta(days=6), TODAY, _days(3, TODAY - timedelta(days=2)))
    full = cover_of("Shop", START, TODAY, _days(30, START))
    notes = notes_for([week, till, kiosk, full], ["Backend is fine", "Sales (till) are steady"])
    assert notes == [(cover_note(kiosk),), (cover_note(till),)]  # nobody named Kiosk; Till's longer read
    assert notes_for([till, week], ["Till sales"]) == [(cover_note(till),)]  # whichever was read first
    assert cover_note(till) == (
        "Till had numbers for only 20 of the 30 days asked for, from 2026-05-22 to 2026-06-20. The first is "
        "from 2026-06-01 and the last from 2026-06-20."
    )
    none = cover_note(cover_of("Till", START, TODAY, []))
    assert none == "Till had no numbers for the 30 days asked for, from 2026-05-22 to 2026-06-20."
    assert without_cover_notes(f"Sales.\n({cover_note(till)})\n({none})").strip() == "Sales."


def test_each_day_says_when_its_one_reading_was_kept() -> None:
    day, mrr = TODAY - timedelta(days=1), Metric(label="Requests (24h)", value=Count(value=3))
    source = SourceFact(card="till", title="Revenue", metrics=(mrr,), flagged=())
    facts = _summary(day, sources=[source])
    text = history_text(TILL, "Bakery", [_row(day, facts)], days=7, today=TODAY)
    assert "one reading a day, at the time shown, never the whole day's number" in text
    assert "2026-06-19 at 05:00 UTC: Requests (24h): 3" in text
    early = {**facts, "made_at": "2026-06-18T21:30:00Z"}  # a day by the owner's clock starts before UTC's
    text = history_text(TILL, "Bakery", [_row(day, early)], days=7, today=TODAY)
    assert "2026-06-19 (read 2026-06-18 21:30 UTC): Requests (24h): 3" in text


# ---- running totals


def test_a_running_total_is_never_a_change_and_weeks_are_compared() -> None:
    sales = {day: (_sales(n * n * 100),) for n, day in enumerate(_days(20))}
    text = _history({**sales, date(2026, 5, 31): (_sales(777_00),)})
    assert "2026-06-20 at 05:00 UTC: Sales: AED 361.00; This month (running total since 2026-06-01)" in text
    assert "2026-05-31 at 05:00 UTC: Sales: AED 777.00; This month (running total since 2026-05-01)" in text
    assert "Change from" not in text  # the only number is a running total
    assert "up, from" not in text
    assert HEAD in text
    assert (
        "- Sales: May 2026 up to 2026-05-31: AED 777.00; June 2026 up to 2026-06-20: AED 361.00. Fair to "
        "compare: AED 217.00 came in during the 7 days to 2026-06-20, and AED 119.00 during the 7 days "
        "before that." in text
    )


def test_a_number_that_stands_on_its_own_is_still_compared() -> None:
    mrr = Metric(label="MRR", value=Count(value=4))
    days = [(JUNE, (mrr, _sales(0))), (TODAY, (mrr.model_copy(update={"value": Count(value=6)}), _sales(9)))]
    assert changes_text(days)[1:] == ["- MRR: up by 50%, from 4 to 6 (last changed 2026-06-20)"]


@pytest.mark.parametrize(
    "values",
    [
        {TODAY: Count(value=4)},
        {TODAY - timedelta(days=7): Count(value=1), TODAY: Count(value=4)},
        {  # the week before reaches into another currency
            TODAY - timedelta(days=14): Money(minor=1, currency="USD"),
            TODAY - timedelta(days=7): Money(minor=2, currency="AED"),
            TODAY: Money(minor=3, currency="AED"),
        },
    ],
)
def test_too_few_days_give_no_comparison(values: dict[date, Value]) -> None:
    days = [(day, [Metric(label="Refunds this month", value=v)]) for day, v in values.items()]
    said = running_lines(days)
    assert said[0] == HEAD
    assert said[1].endswith("There are not enough days in this month yet for a fair comparison.")


def test_a_comparison_never_crosses_the_first_of_a_month() -> None:
    days = [(day, [_sales(n)]) for n, day in enumerate(_days(20, date(2026, 5, 25)))]  # to 13 June
    assert "not enough days in this month" in running_lines(days)[1]


def test_counts_are_compared_too_and_an_unknown_number_says_nothing() -> None:
    days = [
        (day, [Metric(label="Refunds this month", value=Count(value=n))]) for n, day in enumerate(_days(20))
    ]
    assert "7 came in during the 7 days to 2026-06-20, and 7 during" in running_lines(days)[1]
    gone = Metric(label="Refunds this month", value=NotKnown(reason="source.auth"))
    assert running_lines([(TODAY, [gone])]) == []
    assert running_lines([]) == []
