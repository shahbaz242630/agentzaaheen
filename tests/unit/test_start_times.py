"""Suggested start times keep clear of everything already planned on the install (S9)."""

from __future__ import annotations

from datetime import time

import pytest

from agentzaaheen.core.scheduler.start_times import Start, chain_starts, free_times, merged

DAILY = 127
SUNDAY = 64


def hhmm(times: tuple[time, ...]) -> list[str]:
    return [f"{t:%H:%M}" for t in times]


def test_an_install_with_nothing_planned_starts_at_eight_twenty_minutes_apart() -> None:
    assert hhmm(free_times((), 3)) == ["20:00", "20:20", "20:40"]


def test_the_next_project_starts_after_the_first_and_fills_no_gap_that_is_too_small() -> None:
    first = [Start(time(20, 0), DAILY), Start(time(20, 30), DAILY), Start(time(20, 50), 1)]
    assert hhmm(free_times(first, 2)) == ["21:10", "21:30"]


def test_a_full_evening_goes_to_earlier_hours_never_all_to_the_last_minute() -> None:
    evening = [Start(at, DAILY) for at in free_times((), 12)]
    assert hhmm(free_times(evening, 3)) == ["19:40", "19:20", "19:00"]


def test_near_midnight_counts_from_both_sides() -> None:
    assert time(0, 0) not in free_times([Start(time(23, 50), DAILY)], 71)


@pytest.mark.parametrize("projects", [1, 3, 10, 60])
def test_any_number_of_projects_gets_enough_different_times(projects: int) -> None:
    taken: list[Start] = []
    for _ in range(projects):
        found = free_times(taken, 40)
        assert len(set(found)) == 40
        taken += [Start(at, DAILY) for at in found[:5]]
    if projects <= 10:
        assert len({s.at for s in taken}) == len(taken)


def test_a_chain_takes_a_start_for_each_step_also_past_midnight() -> None:
    assert chain_starts(time(23, 30), SUNDAY | 1, 3) == [
        Start(time(23, 30), SUNDAY | 1),
        Start(time(23, 50), SUNDAY | 1),
        Start(time(0, 10), 1 | 2),  # Sunday's goes on into Monday, Monday's into Tuesday
    ]


def test_each_time_is_said_once_whoever_has_it() -> None:
    two = [Start(time(21, 0), 2), Start(time(20, 0), 1), Start(time(21, 0), 1)]
    assert merged(two) == (Start(time(20, 0), 1), Start(time(21, 0), 3))
