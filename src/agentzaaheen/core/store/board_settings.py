"""The Board's switch, daily cap and measure in one workspace (migration 0074, ADR-051 slice 1).

The switch lives on the workspace's ``workspace_settings`` row:

- :meth:`BoardSettingsRows.get`: whether the Board may decide here, its daily cap, the kinds the owner
  took off its list, and the model it decided with since it was switched on;
- :meth:`BoardSettingsRows.change`: a person's change, kept only if the row is still as they saw it
  (compare and swap), with its audit entry in the same transaction. The database refuses switching on, a
  higher cap or a kind put back without a fresh passkey step-up by a person (0074's trigger);
- :meth:`BoardSettingsRows.pin_model` and :meth:`BoardSettingsRows.pause`: the Board's own record of the
  model it decides with, and switching itself off when that model changes;
- :meth:`BoardSettingsRows.decided_since`: how many decisions the Board made since a moment (the cap; each
  result sent back counts too);
- :meth:`BoardSettingsRows.week`: the measure, decision points closed with and without a person since a
  moment, and what still waits (ADR-051 § Measures).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time

import asyncpg

from agentzaaheen.core.store.audit import append_in
from agentzaaheen.core.store.connections import AuditBuild
from agentzaaheen.core.store.db import Scoped, require_aware

BOARD_ACTOR = "system:board"
DEFAULT_DAILY_CAP = 25
MAX_DAILY_CAP = 200

_GET = """
SELECT board_on, board_daily_cap, board_kinds_off, board_model, board_changed_by, board_changed_at,
    board_step_up_at
FROM agentzaaheen.workspace_settings WHERE tenant_id = $1 AND project_id = $2
"""
# Kept only while the row is as the person saw it; a new switch-on forgets the model decided with before.
# A workspace with no settings row yet gets one first, switched off with no cap (as having none means) and
# the Board off, so the Board's columns have a home. (Not one upsert: the guard on a new row would read its
# wanted switch before the conflict is known.)
_ENSURE = """
INSERT INTO agentzaaheen.workspace_settings
    (tenant_id, project_id, enabled, cap_minor, changed_by, changed_at)
VALUES ($1, $2, false, NULL, $3, $4)
ON CONFLICT (tenant_id, project_id) DO NOTHING
"""
# Kept only while the switch is as the person saw it; a new switch-on forgets the model decided with before.
_CHANGE = """
UPDATE agentzaaheen.workspace_settings
SET board_on = $3, board_daily_cap = $4, board_kinds_off = $5, board_changed_by = $6, board_changed_at = $7,
    board_step_up_at = coalesce($8, board_step_up_at),
    board_model = CASE WHEN $3 AND NOT board_on THEN NULL ELSE board_model END
WHERE tenant_id = $1 AND project_id = $2
    AND board_on = $9 AND board_daily_cap = $10 AND board_kinds_off = $11
RETURNING project_id
"""
_PIN = """
UPDATE agentzaaheen.workspace_settings SET board_model = $3
WHERE tenant_id = $1 AND project_id = $2 AND board_on AND board_model IS NULL
RETURNING project_id
"""
_PAUSE = """
UPDATE agentzaaheen.workspace_settings SET board_on = false, board_changed_by = $3, board_changed_at = $4
WHERE tenant_id = $1 AND project_id = $2 AND board_on
RETURNING project_id
"""
_DECIDED_SINCE = """
SELECT count(*) FROM agentzaaheen.chain_reviews
WHERE tenant_id = $1 AND project_id = $2 AND decided_by = $3 AND decided_at >= $4
"""
# One chain result is one decision point however many rounds it took: a round the Board sent back is not
# closed, and only a run's newest round can wait.
# Decision points (proposals, chain results, lessons) closed since $3, by a system actor or a person, and
# what waits for a person now. A proposal that expired was never decided; an email reply is its own line.
_WEEK = """
SELECT
    (SELECT count(*) FROM agentzaaheen.chain_reviews
        WHERE tenant_id = $1 AND project_id = $2 AND decided_at >= $3 AND decided_by LIKE 'system:%'
            AND decision <> 'sent_back')
        AS by_board,
    (SELECT count(*) FROM agentzaaheen.chain_reviews
        WHERE tenant_id = $1 AND project_id = $2 AND decided_at >= $3 AND decided_by NOT LIKE 'system:%')
    + (SELECT count(*) FROM agentzaaheen.actions
        WHERE tenant_id = $1 AND project_id = $2 AND status IN ('approved', 'rejected', 'sent', 'failed')
            AND coalesce(approved_at, finished_at) >= $3)
    + (SELECT count(*) FROM agentzaaheen.lessons
        WHERE tenant_id = $1 AND project_id = $2 AND decided_at >= $3 AND decided_by NOT LIKE 'system:%')
        AS by_people,
    (SELECT count(*) FROM agentzaaheen.chain_reviews
        WHERE tenant_id = $1 AND project_id = $2 AND decision IS NULL)
    + (SELECT count(*) FROM agentzaaheen.actions
        WHERE tenant_id = $1 AND project_id = $2 AND status = 'proposed')
    + (SELECT count(*) FROM agentzaaheen.lessons
        WHERE tenant_id = $1 AND project_id = $2 AND status = 'candidate')
        AS waiting,
    (SELECT count(*) FROM agentzaaheen.actions
        WHERE tenant_id = $1 AND project_id = $2 AND target_kind = 'email_thread'
            AND status IN ('approved', 'rejected', 'sent', 'failed')
            AND coalesce(approved_at, finished_at) >= $3)
        AS email_replies
"""


@dataclass(frozen=True)
class BoardSettings:
    """A workspace's Board switch: on or off, its daily cap, kinds taken off its list, its pinned model."""

    on: bool = False
    daily_cap: int = DEFAULT_DAILY_CAP
    kinds_off: tuple[str, ...] = ()
    model: str | None = None  # the model it decided with first since it was switched on
    changed_by: str | None = None
    changed_at: datetime | None = None
    step_up_at: datetime | None = None


@dataclass(frozen=True)
class BoardChange:
    """A person's change of the switch, the cap and the kinds off, and the passkey step-up behind it."""

    on: bool
    daily_cap: int
    kinds_off: tuple[str, ...]
    by: str
    at: datetime
    step_up_at: datetime | None = None


@dataclass(frozen=True)
class BoardWeek:
    """Decision points closed since a moment, with and without a person, and what waits for a person now."""

    by_board: int
    by_people: int
    waiting: int
    email_replies: int  # email replies decided by people (on their own line: they stay a person's)

    @property
    def share_without_person(self) -> float | None:
        """The share of decisions closed without a person (``None`` while none was closed)."""
        closed = self.by_board + self.by_people
        return None if closed == 0 else self.by_board / closed


def day_start(now: datetime) -> datetime:
    """Midnight UTC of ``now``'s day: the Board's daily cap counts its decisions from there."""
    return datetime.combine(now.astimezone(UTC).date(), time(0), tzinfo=UTC)


def _settings(row: asyncpg.Record) -> BoardSettings:
    return BoardSettings(
        on=bool(row["board_on"]),
        daily_cap=int(row["board_daily_cap"]),
        kinds_off=tuple(sorted(row["board_kinds_off"])),
        model=row["board_model"],
        changed_by=row["board_changed_by"],
        changed_at=row["board_changed_at"],
        step_up_at=row["board_step_up_at"],
    )


class BoardSettingsRows:
    """The Board's switch and records in the one workspace of its handle (ADR-039)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def get(self) -> BoardSettings | None:
        """The workspace's Board switch, or ``None`` when it has no settings row (the Board is off)."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_GET, *self._key)
        return None if row is None else _settings(row)

    async def change(self, change: BoardChange, *, before: BoardSettings, audit: AuditBuild) -> bool:
        """Keep ``change`` with its audit entry; ``False`` when the switch changed since ``before``."""
        require_aware(change.at)
        async with self._scope.write("the Board's switch") as conn:
            await conn.execute(_ENSURE, *self._key, change.by, change.at)
            done = await conn.fetchval(
                _CHANGE, *self._key, change.on, change.daily_cap, list(change.kinds_off), change.by,
                change.at, change.step_up_at, before.on, before.daily_cap, list(before.kinds_off),
            )  # fmt: skip
            if done is None:
                return False
            await append_in(conn, self._key[0], audit)
        return True

    async def pin_model(self, model: str) -> bool:
        """Record the model the Board decides with, once per switch-on; ``False`` if one is recorded."""
        async with self._scope.write("the Board's model") as conn:
            return await conn.fetchval(_PIN, *self._key, model) is not None

    async def pause(self, *, at: datetime) -> bool:
        """Switch the Board off as itself (its model changed); ``False`` when it was off already."""
        require_aware(at)
        async with self._scope.write("the Board paused") as conn:
            return await conn.fetchval(_PAUSE, *self._key, BOARD_ACTOR, at) is not None

    async def decided_since(self, since: datetime) -> int:
        """How many decisions the Board made here since ``since`` (accepted, and each round sent back)."""
        require_aware(since)
        async with self._scope.connection() as conn:
            return int(await conn.fetchval(_DECIDED_SINCE, *self._key, BOARD_ACTOR, since))

    async def week(self, since: datetime) -> BoardWeek:
        """Decision points closed here since ``since``, with and without a person, and what waits now."""
        require_aware(since)
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_WEEK, *self._key, since)
        if row is None:  # pragma: no cover  # a SELECT of counts always returns its one row
            return BoardWeek(0, 0, 0, 0)
        return BoardWeek(
            int(row["by_board"]), int(row["by_people"]), int(row["waiting"]), int(row["email_replies"])
        )


__all__ = [
    "BOARD_ACTOR",
    "DEFAULT_DAILY_CAP",
    "MAX_DAILY_CAP",
    "BoardChange",
    "BoardSettings",
    "BoardSettingsRows",
    "BoardWeek",
    "day_start",
]
