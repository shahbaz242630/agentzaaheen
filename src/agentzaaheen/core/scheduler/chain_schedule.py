"""When an agent chain starts on its own schedule (ADR-049 slice c, F22).

Pure clock rules, no database or network, like :func:`~agentzaaheen.core.scheduler.briefing.plan`.
A chain's schedule is a local time of day and a set of weekdays, both in the
tenant's own time zone (the settings' zone, the one the morning briefing uses;
a workspace has no zone of its own). A single agent's schedule
(migration 0077) follows the same rules. The weekdays are a bitmask: Monday is 1,
Tuesday 2, ... Sunday 64 (``1 << date.weekday()``), so 1 to 127.

A chain is **due** (:func:`due_day`) when today (local) is one of its days,
the local time now is at or after its time, and it has not started on its
schedule today (``last_scheduled_on`` before today). So a dashboard started
later the same day still starts it, once; a day missed entirely is not caught
up (the next scheduled day runs as usual). Across a clock change the local
time is what counts: a time skipped by the clocks going forward is reached as
soon as the local time passes it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from agentzaaheen.core.scheduler.briefing import WEEKDAYS

# In date.weekday() order: 0 is Monday. What the API and the page call each day (as the settings do).
DAY_NAMES = WEEKDAYS
EVERY_DAY = 127
_HHMM = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")


def days_mask(names: Iterable[str]) -> int:
    """The bitmask of these weekdays ("monday" ... "sunday"); 0 when none; an unknown one: ``ValueError``."""
    mask = 0
    for name in names:
        if name not in DAY_NAMES:
            raise ValueError(f"not a weekday: {name!r}")
        mask |= 1 << DAY_NAMES.index(name)
    return mask


def day_names(mask: int) -> tuple[str, ...]:
    """The weekdays in a bitmask, Monday first."""
    if not 0 <= mask <= EVERY_DAY:
        raise ValueError("weekdays are a mask of 0 to 127")
    return tuple(name for bit, name in enumerate(DAY_NAMES) if mask & (1 << bit))


def parse_time(text: str) -> time:
    """A time of day written "HH:MM" (24 hours, two digits each); anything else is a ``ValueError``."""
    found = _HHMM.match(text)
    if found is None:
        raise ValueError("a time of day is HH:MM, from 00:00 to 23:59")
    return time(int(found.group(1)), int(found.group(2)))


def time_text(at: time) -> str:
    """A time of day as "HH:MM"."""
    return at.strftime("%H:%M")


def due_day(now: datetime, zone: ZoneInfo, *, at: time, days: int, last: date | None) -> date | None:
    """The local day a chain is due to start on its schedule at ``now``, or ``None`` when it is not due."""
    _check(now, at, days)
    local = now.astimezone(zone)
    today = local.date()
    if not days & (1 << today.weekday()):
        return None
    if local.time().replace(tzinfo=None) < at:
        return None
    if last is not None and last >= today:
        return None
    return today


def passed_today(now: datetime, zone: ZoneInfo, *, at: time) -> date | None:
    """Today (local), when ``at`` has already passed today; else ``None``.

    A schedule set (or changed) after its time today counts today as done, so saving "06:00" at 10:00
    does not start the chain at once: it first starts on its next day.
    """
    _check(now, at, 1)
    local = now.astimezone(zone)
    return local.date() if local.time().replace(tzinfo=None) >= at else None


def _check(now: datetime, at: time, days: int) -> None:
    if now.tzinfo is None:
        raise ValueError("the time must be timezone-aware")
    if at.tzinfo is not None:
        raise ValueError("a schedule's time is a local time, without a zone of its own")
    if not 1 <= days <= EVERY_DAY:
        raise ValueError("a schedule has 1 to 7 weekdays (a mask of 1 to 127)")
