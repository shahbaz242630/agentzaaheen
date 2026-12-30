"""Start times that keep out of each other's way, across every project of an install (S9).

All projects share one local model, and it has room for about two runs. So a
project's setup suggests starts that stay clear of every start already planned.

Pure clock rules, no database. All times are local, in the tenant's one time
zone, on weekday masks (Monday 1 ... Sunday 64). The suggestions are for every
day, so a start planned on any day counts as taken.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import time

from agentzaaheen.core.scheduler.chain_schedule import EVERY_DAY

APART = 20  # minutes between two starts: most runs are done by then
_CLOSER = (APART, 10, 5, 0)  # when a whole day is full: closer together, rather than all at one minute
_EVENING = 20 * 60  # the first one tried, 20:00
_LATEST = 23 * 60 + 40  # nothing is suggested later, so an evening's work stays on its own day
_STEP = 5
_DAY = 24 * 60


@dataclass(frozen=True, order=True)
class Start:
    """Something starts at this local time, on these weekdays."""

    at: time
    days: int


def chain_starts(at: time, days: int, steps: int) -> list[Start]:
    """About when each step of a chain starts: the first at its time, each next one after the one before."""
    found = []
    for step in range(steps):
        over, minute = divmod(_minutes(at) + step * APART, _DAY)
        found.append(Start(_time(minute), _later(days, over)))
    return found


def merged(starts: Iterable[Start]) -> tuple[Start, ...]:
    """Each time once, with every day anything starts then: says nothing of how many start, or whose."""
    days: dict[time, int] = {}
    for start in starts:
        days[start.at] = days.get(start.at, 0) | start.days
    return tuple(Start(at, days[at]) for at in sorted(days))


def free_times(taken: Sequence[Start], count: int) -> tuple[time, ...]:
    """``count`` different times clear of ``taken`` and of each other, the ones to use first in front.

    The evening from 20:00 comes first; when it is full, earlier and earlier the same day.
    """
    busy = [_minutes(start.at) for start in taken]
    chosen: list[int] = []
    for gap in _CLOSER:
        for minute in _tried():
            if len(chosen) == count:
                break
            if minute not in chosen and all(_between(minute, other) >= gap for other in (*busy, *chosen)):
                chosen.append(minute)
    return tuple(_time(minute) for minute in chosen)


def _tried() -> Iterator[int]:
    yield from range(_EVENING, _LATEST + 1, _STEP)
    yield from range(_EVENING - _STEP, -1, -_STEP)


def _between(one: int, other: int) -> int:
    """Minutes between two times of day, over midnight if that is shorter."""
    apart = abs(one - other)
    return min(apart, _DAY - apart)


def _later(days: int, over: int) -> int:
    """The same weekdays, ``over`` days later (Sunday's next is Monday)."""
    for _ in range(over):
        days = (days << 1 & EVERY_DAY) | days >> 6
    return days


def _minutes(at: time) -> int:
    return at.hour * 60 + at.minute


def _time(minute: int) -> time:
    return time(*divmod(minute, 60))


__all__ = ["APART", "Start", "chain_starts", "free_times", "merged"]
