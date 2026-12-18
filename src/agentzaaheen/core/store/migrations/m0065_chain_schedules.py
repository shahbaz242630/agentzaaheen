"""Migration 0065: agent chain schedules (ADR-049 slice c, F22, 18 Dec 2026).

A chain may start on its own schedule: daily at a local time, on chosen
weekdays, in the tenant's time zone (the settings' zone; a workspace has none
of its own). Three new columns on ``agent_chains``:

- ``schedule_time``: the local time of day it starts (none: no schedule);
- ``schedule_days``: the weekdays, a bitmask (Monday 1, Tuesday 2, ... Sunday
  64), so 1 to 127; set exactly when ``schedule_time`` is (both or neither);
- ``last_scheduled_on``: the local day it last started on its schedule. The
  scheduler sets it to today *before* starting a run, in one UPDATE that only
  succeeds while it is not already today, so two loops (or a restart) never
  start the same chain twice on one day.

The app may change the three (a column grant); nothing else changes.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "chain_schedules"

SQL = r"""
ALTER TABLE agentzaaheen.agent_chains
    ADD COLUMN schedule_time     time,
    ADD COLUMN schedule_days     smallint CHECK (schedule_days BETWEEN 1 AND 127),
    ADD COLUMN last_scheduled_on date,
    ADD CONSTRAINT agent_chains_schedule_together CHECK ((schedule_time IS NULL) = (schedule_days IS NULL));

GRANT UPDATE (schedule_time, schedule_days, last_scheduled_on) ON agentzaaheen.agent_chains TO agentzaaheen_app;
"""
