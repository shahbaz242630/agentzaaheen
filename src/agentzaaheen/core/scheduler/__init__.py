"""Clock and event triggers that wake collectors and agents (debounced, once-only catch-up).

What it does (so far):
    Runs one revenue collector (:func:`sync_revenue`): fetch, save, and record
    success or the failure reason; and builds a project's revenue numbers from
    stored rows (:func:`revenue_snapshot`), all ``Unknown`` when the data is
    stale (:func:`snapshot_from_rows` does the same for rows already in hand);
    and checks every saved key's expiry once a day (:func:`check_keys`); and
    says when the morning summaries and briefing are due (:func:`plan`, F17 slice 6),
    on the tenant's own schedule (:func:`read_schedule`: zone, times, meeting day; white label A3).
    The clock and job queue arrive with the scheduler feature (ADR-018).

Public interface:
    ``sync_revenue``, ``SyncOutcome``, ``revenue_snapshot``,
    ``RevenueSnapshot``, ``snapshot_from_rows``, ``CURSOR_OVERLAP``, ``check_keys``, ``KeyAlert``,
    ``plan``, ``Plan``, ``local_day``, ``window_start``, ``DEFAULT_ZONE``, ``Schedule``,
    ``read_schedule``, ``schedule_of``, ``WEEKDAYS``.

How to test:
    ``uv run python -m tools.dev_db up`` then
    ``uv run pytest tests/integration/test_scheduler_collect.py tests/integration/test_scheduler_keys.py``

Must never:
    Run agent logic itself; mark a sync successful unless its rows are saved;
    show a stale number as if it were current.
"""

from agentzaaheen.core.scheduler.briefing import (
    BRIEF_AT,
    DEFAULT_ZONE,
    GATHER_AT,
    MEETING_DAY,
    WEEKDAYS,
    Plan,
    Schedule,
    day_start,
    is_meeting_day,
    local_day,
    meeting_start,
    plan,
    week_start,
    window_start,
)
from agentzaaheen.core.scheduler.collect import (
    CURSOR_OVERLAP,
    RevenueSnapshot,
    SyncOutcome,
    revenue_snapshot,
    snapshot_from_rows,
    sync_revenue,
)
from agentzaaheen.core.scheduler.keys import KeyAlert, check_keys
from agentzaaheen.core.scheduler.settings import read_schedule, schedule_of

__all__ = [
    "BRIEF_AT",
    "CURSOR_OVERLAP",
    "DEFAULT_ZONE",
    "GATHER_AT",
    "MEETING_DAY",
    "WEEKDAYS",
    "KeyAlert",
    "Plan",
    "RevenueSnapshot",
    "Schedule",
    "SyncOutcome",
    "check_keys",
    "day_start",
    "is_meeting_day",
    "local_day",
    "meeting_start",
    "plan",
    "read_schedule",
    "revenue_snapshot",
    "schedule_of",
    "snapshot_from_rows",
    "sync_revenue",
    "week_start",
    "window_start",
]
