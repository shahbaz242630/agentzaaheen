"""Which bundle backups to keep (ADR-047 slice 4): 7 daily, 4 weekly, 6 monthly.

A pure choice over backup file names (``agentzaaheen-backup-YYYY-MM-DD-HHMMSS.age``,
the time in UTC, as ``deploy/backup.sh`` names them), used for the local backup
folder and for the off-box copy alike (``tools.bundle_offsite``).

**The rule** (the same as borg's and restic's ``--keep-daily/weekly/monthly``):

- **daily**: the newest backup of each of the 7 most recent *days that have a
  backup*;
- **weekly**: the newest backup of each of the 4 most recent ISO weeks that have
  one;
- **monthly**: the newest backup of each of the 6 most recent months that have
  one.

A backup kept by any rule stays. Counting days *with a backup* (not calendar
days) means a box that was off for a fortnight does not lose its last good
backups the night it comes back. The newest backup is always kept (it is the
newest of its day). A name that is not a backup's (a log file, someone's own
file) is never chosen: only what this module recognises is ever removed.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

NAME = re.compile(r"^agentzaaheen-backup-(\d{4}-\d{2}-\d{2}-\d{6})\.age$")
STAMP = "%Y-%m-%d-%H%M%S"


@dataclass(frozen=True)
class Keep:
    """How many days, weeks and months to keep one backup of."""

    daily: int = 7
    weekly: int = 4
    monthly: int = 6


RULE = Keep()


def made_at(name: str) -> datetime | None:
    """When the backup called ``name`` was made (UTC); ``None`` when it is not a backup's name."""
    found = NAME.match(name)
    if not found:
        return None
    try:
        return datetime.strptime(found.group(1), STAMP).replace(tzinfo=UTC)
    except ValueError:  # the right shape but not a real time (month 13)
        return None


def _newest_per_period(
    backups: list[tuple[datetime, str]], period: Callable[[datetime], tuple[int, ...]], count: int
) -> set[str]:
    """The newest backup of each of the ``count`` most recent periods that have one."""
    kept: set[str] = set()
    seen: set[tuple[int, ...]] = set()
    for when, name in backups:  # newest first
        if len(seen) >= count:
            break
        key = period(when)
        if key not in seen:
            seen.add(key)
            kept.add(name)
    return kept


def to_keep(names: Iterable[str], keep: Keep = RULE) -> set[str]:
    """The backup names the rule keeps."""
    backups = sorted(
        ((when, name) for name in set(names) if (when := made_at(name)) is not None), reverse=True
    )
    return (
        _newest_per_period(backups, lambda t: (t.year, t.month, t.day), keep.daily)
        | _newest_per_period(backups, lambda t: tuple(t.isocalendar())[:2], keep.weekly)
        | _newest_per_period(backups, lambda t: (t.year, t.month), keep.monthly)
    )


def to_remove(names: Iterable[str], keep: Keep = RULE) -> list[str]:
    """The backup names the rule lets go, oldest first. Names that are not backups' are never in it."""
    listed = set(names)
    kept = to_keep(listed, keep)
    gone = [name for name in listed if made_at(name) is not None and name not in kept]
    return sorted(gone)
