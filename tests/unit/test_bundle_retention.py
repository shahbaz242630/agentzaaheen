"""Which backups to keep (ADR-047 slice 4): 7 daily, 4 weekly, 6 monthly, and nothing else ever removed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from tools.bundle_retention import Keep, made_at, to_keep, to_remove

START = datetime(2026, 1, 1, 3, 30, tzinfo=UTC)


def name(when: datetime) -> str:
    return f"agentzaaheen-backup-{when:%Y-%m-%d-%H%M%S}.age"


def nightly(days: int, start: datetime = START) -> list[str]:
    return [name(start + timedelta(days=day)) for day in range(days)]


def test_a_backup_name_gives_its_time_and_anything_else_gives_none() -> None:
    assert made_at("agentzaaheen-backup-2026-02-03-040506.age") == datetime(2026, 2, 3, 4, 5, 6, tzinfo=UTC)
    for other in (
        "agentzaaheen-backup.log",
        "agentzaaheen-backup-2026-13-01-000000.age",  # the right shape, not a real time
        "agentzaaheen-backup-2026-01-01-000000.age.part",
        "../agentzaaheen-backup-2026-01-01-000000.age",
        "notes.txt",
    ):
        assert made_at(other) is None


def test_a_week_of_backups_is_all_kept() -> None:
    assert to_remove(nightly(7)) == []


def test_a_year_of_nightly_backups_keeps_7_days_4_weeks_and_6_months() -> None:
    names = nightly(365)
    kept = sorted(to_keep(names))
    newest = START + timedelta(days=364)
    assert kept[-7:] == nightly(7, newest - timedelta(days=6))  # the last 7 nights
    months = {(t.year, t.month) for t in (made_at(n) for n in kept) if t is not None}
    assert len(months) == 6  # one a month for the last 6 months (the newest month's is its newest night)
    assert len(kept) <= 7 + 4 + 6
    assert len(to_remove(names)) == 365 - len(kept)


def test_days_without_a_backup_do_not_count() -> None:
    # A box that was off for a fortnight keeps its last 7 good backups, not just the newest.
    names = [*nightly(10), *nightly(3, START + timedelta(days=25))]
    kept = to_keep(names, Keep(daily=7, weekly=0, monthly=0))
    assert kept == set(names[-7:])


def test_only_the_newest_backup_of_a_day_is_kept_by_the_daily_rule() -> None:
    morning, evening = START, START + timedelta(hours=12)
    assert to_remove([name(morning), name(evening)]) == [name(morning)]


def test_names_that_are_not_backups_are_never_removed() -> None:
    names = [*nightly(60), "agentzaaheen-backup.log", "my-own-file.age", "agentzaaheen-backup-x.age"]
    gone = to_remove(names)
    assert gone  # some backups go ...
    assert all(made_at(g) is not None for g in gone)  # ... and only backups


def test_the_rule_can_be_changed() -> None:
    assert to_keep(nightly(10), Keep(daily=2, weekly=0, monthly=0)) == set(nightly(10)[-2:])


@given(st.lists(st.integers(min_value=0, max_value=2000 * 24), max_size=80))
def test_the_newest_is_always_kept_and_pruning_twice_removes_nothing_more(hours: list[int]) -> None:
    names = [name(START + timedelta(hours=h)) for h in hours]
    gone = to_remove(names)
    left = [n for n in set(names) if n not in gone]
    if names:
        assert max(names) in left  # the stamps sort by time
    assert len(left) <= 7 + 4 + 6
    assert to_remove(left) == []
