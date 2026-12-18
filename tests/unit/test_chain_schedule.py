"""When a chain starts on its own schedule (ADR-049 slice c): pure clock rules, in the tenant's zone."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from agentzaaheen.core.scheduler.chain_schedule import (
    DAY_NAMES,
    EVERY_DAY,
    day_names,
    days_mask,
    due_day,
    parse_time,
    passed_today,
    time_text,
)

DUBAI = ZoneInfo("Asia/Dubai")  # UTC+4 all year: no clock change
LONDON = ZoneInfo("Europe/London")  # clocks change in March and October
WEEKDAYS = days_mask(("monday", "tuesday", "wednesday", "thursday", "friday"))
SIX = time(6, 0)
FRIDAY = date(2026, 12, 18)  # a Friday


def at(day: date, hh: int, mm: int, zone: ZoneInfo) -> datetime:
    """The UTC moment of a local wall time."""
    return datetime.combine(day, time(hh, mm), tzinfo=zone).astimezone(UTC)


def test_weekdays_are_a_mask_monday_first() -> None:
    assert days_mask(()) == 0
    assert days_mask(("monday",)) == 1
    assert days_mask(("sunday",)) == 64
    assert WEEKDAYS == 31
    assert days_mask(DAY_NAMES) == EVERY_DAY
    assert days_mask(("friday", "monday", "monday")) == 17  # order and repeats do not matter
    assert day_names(31) == ("monday", "tuesday", "wednesday", "thursday", "friday")
    assert day_names(0) == ()
    assert day_names(EVERY_DAY) == DAY_NAMES
    with pytest.raises(ValueError, match="not a weekday"):
        days_mask(("mon",))
    with pytest.raises(ValueError, match="mask"):
        day_names(128)


@pytest.mark.parametrize(
    ("text", "wanted"), [("06:00", time(6, 0)), ("00:00", time(0, 0)), ("23:59", time(23, 59))]
)
def test_a_time_of_day_is_hh_mm(text: str, wanted: time) -> None:
    assert parse_time(text) == wanted
    assert time_text(wanted) == text


@pytest.mark.parametrize("text", ["6:00", "24:00", "12:60", "12:00:00", " 12:00", "noon", ""])
def test_anything_else_is_not_a_time(text: str) -> None:
    with pytest.raises(ValueError, match="HH:MM"):
        parse_time(text)


def test_in_dubai_it_is_due_from_its_time_on_its_days_once() -> None:
    # 05:59 local: not yet; 06:00: due; 23:59: still due (a restart later the same day starts it once).
    assert due_day(at(FRIDAY, 5, 59, DUBAI), DUBAI, at=SIX, days=WEEKDAYS, last=None) is None
    assert due_day(at(FRIDAY, 6, 0, DUBAI), DUBAI, at=SIX, days=WEEKDAYS, last=None) == FRIDAY
    assert due_day(at(FRIDAY, 23, 59, DUBAI), DUBAI, at=SIX, days=WEEKDAYS, last=None) == FRIDAY
    yesterday = FRIDAY - timedelta(days=1)
    assert due_day(at(FRIDAY, 15, 0, DUBAI), DUBAI, at=SIX, days=WEEKDAYS, last=yesterday) == FRIDAY
    # Already started today: not again.
    assert due_day(at(FRIDAY, 15, 0, DUBAI), DUBAI, at=SIX, days=WEEKDAYS, last=FRIDAY) is None


def test_the_local_day_decides_not_the_utc_day() -> None:
    # 02:00 on Saturday in Dubai is still Friday 22:00 in UTC: Saturday is not a weekday, so not due.
    saturday = FRIDAY + timedelta(days=1)
    early = at(saturday, 2, 0, DUBAI)
    assert early.date() == FRIDAY  # the UTC date
    assert due_day(early, DUBAI, at=time(1, 0), days=WEEKDAYS, last=FRIDAY) is None
    assert due_day(early, DUBAI, at=time(1, 0), days=days_mask(("saturday",)), last=FRIDAY) == saturday


def test_a_day_not_ticked_is_never_due_and_a_missed_day_is_not_caught_up() -> None:
    saturday, sunday, monday = (FRIDAY + timedelta(days=n) for n in (1, 2, 3))
    assert due_day(at(saturday, 9, 0, DUBAI), DUBAI, at=SIX, days=WEEKDAYS, last=FRIDAY) is None
    assert due_day(at(sunday, 9, 0, DUBAI), DUBAI, at=SIX, days=WEEKDAYS, last=FRIDAY) is None
    # Down all of Thursday and Friday: on Monday it starts once, for Monday only.
    thursday = FRIDAY - timedelta(days=1)
    wednesday = thursday - timedelta(days=1)
    assert due_day(at(monday, 6, 30, DUBAI), DUBAI, at=SIX, days=WEEKDAYS, last=wednesday) == monday


def test_in_london_the_local_time_counts_across_both_clock_changes() -> None:
    spring = date(2026, 3, 29)  # a Sunday: 01:00 GMT becomes 02:00 BST
    sundays = days_mask(("sunday",))
    # 06:00 local is 05:00 UTC in summer time.
    assert due_day(datetime(2026, 3, 29, 4, 59, tzinfo=UTC), LONDON, at=SIX, days=sundays, last=None) is None
    assert due_day(datetime(2026, 3, 29, 5, 0, tzinfo=UTC), LONDON, at=SIX, days=sundays, last=None) == spring
    # 01:30 does not exist that day: it is reached as soon as the clocks pass it (02:00 BST = 01:00 UTC).
    assert (
        due_day(datetime(2026, 3, 29, 0, 59, tzinfo=UTC), LONDON, at=time(1, 30), days=sundays, last=None)
        is None
    )
    assert (
        due_day(datetime(2026, 3, 29, 1, 0, tzinfo=UTC), LONDON, at=time(1, 30), days=sundays, last=None)
        == spring
    )
    autumn = date(2026, 10, 25)  # a Sunday: 02:00 BST becomes 01:00 GMT (01:30 happens twice)
    first = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 01:30 BST
    assert due_day(first, LONDON, at=time(1, 30), days=sundays, last=None) == autumn
    again = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)  # 01:30 GMT, the second time: already done today
    assert due_day(again, LONDON, at=time(1, 30), days=sundays, last=autumn) is None
    # In winter 06:00 local is 06:00 UTC.
    winter = date(2026, 12, 20)
    assert due_day(datetime(2026, 12, 20, 5, 59, tzinfo=UTC), LONDON, at=SIX, days=sundays, last=None) is None
    assert (
        due_day(datetime(2026, 12, 20, 6, 0, tzinfo=UTC), LONDON, at=SIX, days=sundays, last=None) == winter
    )


def test_a_schedule_saved_after_its_time_today_counts_today_as_done() -> None:
    assert passed_today(at(FRIDAY, 10, 0, DUBAI), DUBAI, at=SIX) == FRIDAY
    assert passed_today(at(FRIDAY, 6, 0, DUBAI), DUBAI, at=SIX) == FRIDAY
    assert passed_today(at(FRIDAY, 5, 0, DUBAI), DUBAI, at=SIX) is None


@pytest.mark.parametrize(
    ("now", "when", "days", "match"),
    [
        (datetime(2026, 12, 18, 6, 0), SIX, WEEKDAYS, "timezone-aware"),  # noqa: DTZ001  # naive on purpose
        (datetime(2026, 12, 18, 6, 0, tzinfo=UTC), time(6, 0, tzinfo=UTC), WEEKDAYS, "local time"),
        (datetime(2026, 12, 18, 6, 0, tzinfo=UTC), SIX, 0, "1 to 7 weekdays"),
        (datetime(2026, 12, 18, 6, 0, tzinfo=UTC), SIX, 128, "1 to 7 weekdays"),
    ],
)
def test_a_wrong_clock_or_schedule_is_refused(now: datetime, when: time, days: int, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        due_day(now, DUBAI, at=when, days=days, last=None)
