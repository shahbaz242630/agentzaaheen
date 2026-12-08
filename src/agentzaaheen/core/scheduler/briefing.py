"""When the morning summaries are made and the briefing is sent (F17 slice 6, ADR-039).

Pure clock rules, no database or network: :func:`plan` is given the time now,
the owner's time zone, and what has been done today, and says what is due.
The zone, both times and the meeting day are the tenant's own settings
(:class:`Schedule`, white label A3); the defaults below are what they are when
nothing was saved:

- Summaries are **gathered at 05:00** local time, covering the day since 05:00
  the day before (23 or 25 hours across a clock change, never a wrong day).
- The briefing goes at **07:00** local time, after the summaries.
- On **Mondays** (the weekly meeting, ADR-038) the summaries also cover the
  message board's week, from 05:00 the Monday before (:func:`week_start`).
- Catch-up, once: a dashboard started later the same day still gathers and
  sends, and the briefing says it is late. A day that has passed is not sent
  afterwards (the next morning's briefing covers it).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

GATHER_AT = time(5, 0)
BRIEF_AT = time(7, 0)
LATE_AFTER = timedelta(minutes=30)  # sent later than 07:30 says it is late
DEFAULT_ZONE = "Asia/Dubai"  # the Chairman is in the UAE
MEETING_DAY = 0  # Monday: the board's weekly meeting (ADR-038, F14 slice 3)
# In date.weekday() order: 0 is Monday.
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

type Briefed = Literal["none", "waiting", "sent", "not_sent"]


def _default_zone() -> ZoneInfo:
    return ZoneInfo(DEFAULT_ZONE)


@dataclass(frozen=True)
class Schedule:
    """When the morning work happens, in the owner's own zone (the tenant's settings, white label A3).

    ``meeting_day`` counts like ``date.weekday()``: 0 is Monday. Gathering comes before sending.
    """

    zone: ZoneInfo = field(default_factory=_default_zone)
    gather_at: time = GATHER_AT
    brief_at: time = BRIEF_AT
    meeting_day: int = MEETING_DAY

    def __post_init__(self) -> None:
        if self.gather_at.tzinfo is not None or self.brief_at.tzinfo is not None:
            raise ValueError("the times are local times, without a zone of their own")
        if not self.gather_at < self.brief_at:
            raise ValueError("the summaries must be gathered before the briefing is sent")
        if not 0 <= self.meeting_day < len(WEEKDAYS):
            raise ValueError("the meeting day must be 0 (Monday) to 6 (Sunday)")


@dataclass(frozen=True)
class Plan:
    """What is due now. ``window_start`` is when the day being summarised began (UTC)."""

    day: date
    gather: bool
    send: bool
    late: bool
    local_time: str
    window_start: datetime


def local_day(now: datetime, zone: ZoneInfo) -> date:
    """The Chairman's date at ``now``."""
    _aware(now)
    return now.astimezone(zone).date()


def window_start(day: date, zone: ZoneInfo, gather_at: time = GATHER_AT) -> datetime:
    """When the day summarised on ``day`` began: the gathering time (05:00) the day before, in UTC."""
    return datetime.combine(day - timedelta(days=1), gather_at, tzinfo=zone).astimezone(UTC)


def is_meeting_day(day: date, meeting_day: int = MEETING_DAY) -> bool:
    """Whether ``day`` is the weekly meeting's day (Monday unless the settings say otherwise)."""
    return day.weekday() == meeting_day


def week_start(day: date, zone: ZoneInfo, gather_at: time = GATHER_AT) -> datetime:
    """When the week summarised on ``day`` began: the gathering time seven days before, in UTC."""
    return datetime.combine(day - timedelta(days=7), gather_at, tzinfo=zone).astimezone(UTC)


def day_start(day: date, zone: ZoneInfo) -> datetime:
    """Midnight starting ``day``, local, in UTC: a morning email report written since then is today's."""
    return datetime.combine(day, time(0, 0), tzinfo=zone).astimezone(UTC)


def meeting_start(day: date, zone: ZoneInfo) -> datetime:
    """Midnight starting the meeting day, local, in UTC: minutes written since then are this week's.

    Never :func:`week_start`: last Monday's minutes, written after 05:00, fall after it.
    """
    return day_start(day, zone)


def plan(  # noqa: PLR0913  # the time, the zone, what was done, and the two times of day
    now: datetime,
    zone: ZoneInfo,
    *,
    gathered: bool,
    briefed: Briefed,
    gather_at: time = GATHER_AT,
    brief_at: time = BRIEF_AT,
) -> Plan:
    """What is due at ``now``: gathering today's summaries, sending today's briefing, or nothing."""
    _aware(now)
    local = now.astimezone(zone)
    day = local.date()
    brief_time = datetime.combine(day, brief_at, tzinfo=zone)
    gather = local.time() >= gather_at and not gathered
    send = local >= brief_time and briefed in {"none", "waiting", "not_sent"}
    return Plan(
        day=day,
        gather=gather,
        send=send,
        late=send and briefed == "none" and local > brief_time + LATE_AFTER,
        local_time=local.strftime("%H:%M"),
        window_start=window_start(day, zone, gather_at),
    )


def _aware(now: datetime) -> None:
    if now.tzinfo is None:
        raise ValueError("the time must be timezone-aware")
