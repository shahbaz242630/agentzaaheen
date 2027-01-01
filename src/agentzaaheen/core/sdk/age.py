"""How old something is, in plain words, beside its date (1 Jan 2027).

An agent told a day-old finding as today's news: its date was there, and a small model does not do the sum.
So whatever an agent reads from an earlier time says both when it was written and how long ago that is.
"""

from __future__ import annotations

from datetime import datetime, timedelta

_HOUR = timedelta(hours=1)
_IN_HOURS = 48  # up to two days, hours say more than "yesterday"


def age_text(at: datetime, now: datetime) -> str:
    """How long before ``now`` ``at`` was: "20 minutes ago", "26 hours ago", "3 days ago"."""
    passed = now - at
    if passed < timedelta(minutes=1):
        return "just now"
    if passed < _HOUR:
        return _ago(passed // timedelta(minutes=1), "minute")
    hours = passed // _HOUR
    return _ago(hours, "hour") if hours < _IN_HOURS else _ago(hours // 24, "day")


def _ago(count: int, unit: str) -> str:
    return f"{count} {unit}{'' if count == 1 else 's'} ago"


__all__ = ["age_text"]
