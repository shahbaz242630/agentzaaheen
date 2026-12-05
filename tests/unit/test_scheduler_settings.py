"""The morning schedule comes from the tenant's own settings (white label A3).

No settings saved means exactly today's behaviour (Asia/Dubai, 05:00, 07:00,
Monday). Saved settings move the zone, both times and the meeting day; a zone
given at start still wins; a saved zone this computer does not know falls back
to Dubai and says so, rather than stopping the briefing.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from agentzaaheen.core.scheduler import (
    BRIEF_AT,
    DEFAULT_ZONE,
    GATHER_AT,
    MEETING_DAY,
    WEEKDAYS,
    Schedule,
    is_meeting_day,
    plan,
    schedule_of,
    week_start,
    window_start,
)
from agentzaaheen.core.store import SettingsRow

NEW_YORK = ZoneInfo("America/New_York")
SAVED_AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def row(**over: object) -> SettingsRow:
    values: dict[str, object] = {
        "time_zone": "America/New_York",
        "briefing_gather_time": time(6, 30),
        "briefing_send_time": time(8, 15),
        "weekly_meeting_day": "friday",
        "owner_display_name": "Founder",
        "product_name": "Acme Ops",
        "changed_by": "user:chairman",
        "changed_at": SAVED_AT,
    }
    return SettingsRow(**{**values, **over})  # type: ignore[arg-type]


def test_the_defaults_are_todays_behaviour() -> None:
    today = ("Asia/Dubai", time(5), time(7), 0)
    assert today == (DEFAULT_ZONE, GATHER_AT, BRIEF_AT, MEETING_DAY)
    assert WEEKDAYS[MEETING_DAY] == "monday"
    default = Schedule()
    assert (default.zone, default.gather_at, default.brief_at, default.meeting_day) == (
        ZoneInfo("Asia/Dubai"), time(5), time(7), 0,
    )  # fmt: skip
    assert schedule_of(None) == default


def test_saved_settings_move_the_zone_times_and_meeting_day() -> None:
    schedule = schedule_of(row())
    assert schedule == Schedule(zone=NEW_YORK, gather_at=time(6, 30), brief_at=time(8, 15), meeting_day=4)


def test_a_zone_given_at_start_wins_over_the_saved_one() -> None:
    dubai = ZoneInfo("Asia/Dubai")
    assert schedule_of(row(), zone=dubai).zone == dubai
    assert schedule_of(row(), zone=dubai).brief_at == time(8, 15)  # the times are still the saved ones
    assert schedule_of(None, zone=NEW_YORK) == Schedule(zone=NEW_YORK)


def test_a_saved_zone_this_computer_does_not_know_falls_back_to_dubai() -> None:
    assert schedule_of(row(time_zone="Mars/Olympus")).zone == ZoneInfo("Asia/Dubai")


def test_a_schedule_gathers_before_it_sends_and_meets_on_a_real_day() -> None:
    with pytest.raises(ValueError, match="gathered before"):
        Schedule(gather_at=time(7), brief_at=time(7))
    with pytest.raises(ValueError, match="meeting day"):
        Schedule(meeting_day=7)
    with pytest.raises(ValueError, match="local times"):
        Schedule(gather_at=time(5, tzinfo=UTC))


def test_plan_follows_the_saved_times_in_the_saved_zone() -> None:
    schedule = schedule_of(row())
    # 11:00 UTC on 25 Oct is 07:00 in New York (summer time): after gathering (06:30), before sending (08:15).
    at_seven = datetime(2026, 10, 25, 11, 0, tzinfo=UTC)
    due = plan(at_seven, schedule.zone, gathered=False, briefed="none",
               gather_at=schedule.gather_at, brief_at=schedule.brief_at)  # fmt: skip
    assert (due.day, due.gather, due.send, due.local_time) == (date(2026, 10, 25), True, False, "07:00")
    later = plan(datetime(2026, 10, 25, 12, 15, tzinfo=UTC), schedule.zone, gathered=True, briefed="none",
                 gather_at=schedule.gather_at, brief_at=schedule.brief_at)  # fmt: skip
    assert (later.gather, later.send, later.late) == (False, True, False)
    # The day summarised starts at the saved gathering time the day before, in the saved zone.
    assert due.window_start == datetime(2026, 10, 24, 10, 30, tzinfo=UTC)


def test_the_meeting_day_and_its_week_follow_the_settings() -> None:
    friday, monday = date(2026, 10, 30), date(2026, 10, 26)
    assert [is_meeting_day(monday), is_meeting_day(friday)] == [True, False]  # the default: Monday
    assert [is_meeting_day(monday, 4), is_meeting_day(friday, 4)] == [False, True]
    assert week_start(friday, NEW_YORK, time(6, 30)) == datetime(2026, 10, 23, 10, 30, tzinfo=UTC)
    assert window_start(friday, NEW_YORK) == datetime(2026, 10, 29, 9, 0, tzinfo=UTC)  # default 05:00
