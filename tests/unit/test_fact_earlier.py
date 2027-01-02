"""What a number was before: the last reading of an earlier day, always with its time. All made up.

On 1 Jan 2027 a sheet said "0 on 2026-12-31" of a number counted over 24 hours: one reading of that morning.
The evening's true reading was then called invented.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta

from agentzaaheen.core.api.views import Card, Metric, Money
from agentzaaheen.core.sdk.fact_sheet import Earlier, Fact, FactSheet, FactState, Section
from agentzaaheen.core.sdk.fact_view import view
from tests.fixtures.fact_projects import GARDEN, Kept, World
from tests.unit.test_fact_sections import DAY, NOW, broken, card, count, fact, sheet, summary

ID = "numbers.shop-pay.visits-24h"
YESTERDAY = DAY - timedelta(days=1)
EVENING = datetime(2026, 12, 30, 21, 40, tzinfo=UTC)
MORNING = summary(YESTERDAY, count("Visits 24h", 0))  # made at 01:00 UTC


def visits(value: int, at: datetime) -> Card:
    return card("shop-pay", metrics=[count("Visits 24h", value)], last_success_at=at)


def at(value: int, when: datetime, *before: FactSheet) -> FactSheet:
    return sheet([visits(value, when)], now=when, day=when.date(), earlier=[MORNING], before=before)


def was(found: FactSheet, name: str = ID) -> tuple[str, datetime | None] | None:
    one = fact(found, name).earlier
    return None if one is None else (one.value, one.read_at)


def test_the_last_reading_of_the_day_before_counts_not_the_morning_one() -> None:
    evening = at(34, EVENING)
    first = at(36, NOW - timedelta(hours=14), evening)
    assert was(first) == ("34", EVENING)
    later = at(40, NOW, first)  # the sheet of the evening is gone by now: a newer one took its place
    assert was(later) == ("34", EVENING)
    assert "(was 34 at 2026-12-30 21:40 UTC)" in view(later, [Section.NUMBERS], now=NOW).ours


def test_with_no_sheet_of_that_day_the_morning_reading_says_its_time() -> None:
    found = at(40, NOW)
    assert was(found) == ("0", datetime(2026, 12, 30, 1, 0, tzinfo=UTC))
    shown = view(found, [Section.NUMBERS], now=NOW).ours
    assert "(was 0 at 2026-12-30 01:00 UTC)" in shown
    assert "one reading at the time given, never that whole day's number" in shown


def test_the_newest_good_reading_wins_wherever_it_is_kept() -> None:
    older = at(7, EVENING - timedelta(days=3))
    assert was(at(40, NOW, older)) == ("0", datetime(2026, 12, 30, 1, 0, tzinfo=UTC))
    unread = sheet([broken("shop-pay")], now=EVENING, day=YESTERDAY)  # its last read failed
    night = at(21, EVENING - timedelta(hours=3))  # what that night's agents were given
    assert was(at(40, NOW, unread, night)) == ("21", EVENING - timedelta(hours=3))


def test_a_reading_of_the_same_day_is_never_the_earlier_one() -> None:
    assert was(sheet([visits(5, NOW)], before=[at(4, NOW - timedelta(hours=2))])) is not None
    bare = sheet([visits(4, NOW - timedelta(hours=2))], now=NOW - timedelta(hours=2))
    assert was(sheet([visits(5, NOW)], before=[bare])) is None


def test_a_sheets_reading_keeps_its_currency_and_its_month() -> None:
    def pay(currency: str, label: str, when: datetime, *before: FactSheet) -> FactSheet:
        money = Metric(label=label, value=Money(minor=500, currency=currency), detail="This month")
        return sheet([card("shop-pay", metrics=[money], last_success_at=when)], now=when, day=when.date(),
                     before=before)  # fmt: skip

    name, label = "numbers.shop-pay.revenue-this-month", "Revenue this month"
    assert was(pay("USD", label, NOW, pay("EUR", label, EVENING)), name) is None
    assert was(pay("USD", label, NOW, pay("USD", label, EVENING)), name) is not None
    january = datetime(2027, 1, 2, 9, 0, tzinfo=UTC)
    assert was(pay("USD", label, january, pay("USD", label, NOW)), name) is None


def test_a_sheet_kept_from_before_says_that_it_has_no_time() -> None:
    old = Earlier.model_validate({"day": "2026-12-30", "value": "8", "amount": 8})
    one = Fact(id=ID, section=Section.NUMBERS, state=FactState.KNOWN, says="Visits", source="Checks",
               read_at=NOW, value="9", amount=9, unit="count", earlier=old)  # fmt: skip
    kept = FactSheet(project="garden", day=DAY, made_at=NOW, facts=(one,))
    assert (
        "(was 8 in one reading of 2026-12-30, time not kept)" in view(kept, [Section.NUMBERS], now=NOW).ours
    )
    assert was(sheet([visits(5, NOW)], before=[kept])) is None  # without a time it is not passed on


def test_the_job_hands_on_the_last_reading_of_the_day_before() -> None:
    world, kept = World(), Kept()
    job = world.job(kept)
    world.clock.at = datetime(2026, 12, 11, 23, 0, tzinfo=UTC)
    asyncio.run(job.tick())
    for _ in range(3):
        world.clock.later(hours=2)
        asyncio.run(job.tick())
    found = FactSheet.model_validate(kept.rows[GARDEN.slug][-1].sheet)
    one = fact(found, "numbers.shop-pay.mrr").earlier
    assert one is not None
    assert (one.day, one.value) == (date(2026, 12, 11), "USD 960.00")
    assert one.read_at == datetime(2026, 12, 11, 22, 45, tzinfo=UTC)
