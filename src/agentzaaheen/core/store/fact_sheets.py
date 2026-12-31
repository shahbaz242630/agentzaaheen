"""Each workspace's fact sheets (migration 0082, 31 Dec 2026).

A workspace has at most one sheet that nobody was given yet: a newer one replaces it. Once handed out, a
sheet stays exactly as it is under its own id, so the Board can read what an agent read. The sheets a
night's agents were given are marked: the next one counts its changes from there.

Sheets are kept :data:`KEEP_DAYS` days; the newest a night's agents were given is kept however old it is,
unless the workspace is archived. Of those only agents that a person asked were given, :data:`KEEP_ASKED`
of each day are kept, the newest; the others go once a day has passed, so the Board had time to read them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from agentzaaheen.core.store.db import Scoped, changed, require_aware, written

KEEP_DAYS = 90  # a quarter to compare with; the numbers of every day stay in the daily summaries
KEEP_ASKED = 3  # the database's own rule (migration 0082) allows no fewer

_COLUMNS = "sheet_id, day, made_at, used_at, night_at, sheet, base, checkpoint"
_PUT = """
INSERT INTO agentzaaheen.fact_sheets
    (tenant_id, project_id, sheet_id, day, made_at, sheet, base, checkpoint)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
ON CONFLICT (tenant_id, project_id) WHERE used_at IS NULL DO UPDATE
SET sheet_id = EXCLUDED.sheet_id, day = EXCLUDED.day, made_at = EXCLUDED.made_at, sheet = EXCLUDED.sheet,
    base = EXCLUDED.base, checkpoint = EXCLUDED.checkpoint
"""
_USE = f"""
UPDATE agentzaaheen.fact_sheets
SET used_at = coalesce(used_at, greatest($4, made_at)),
    night_at = CASE WHEN $5 THEN coalesce(night_at, greatest($4, made_at, used_at)) ELSE night_at END
WHERE tenant_id = $1 AND project_id = $2 AND sheet_id = $3
    AND (used_at IS NULL OR ($5 AND night_at IS NULL))
RETURNING {_COLUMNS}
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_GET = f"""
SELECT {_COLUMNS} FROM agentzaaheen.fact_sheets WHERE tenant_id = $1 AND project_id = $2 AND sheet_id = $3
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_NEWEST = f"""
SELECT {_COLUMNS} FROM agentzaaheen.fact_sheets WHERE tenant_id = $1 AND project_id = $2
ORDER BY made_at DESC, sheet_id LIMIT 1
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_NIGHT = f"""
SELECT {_COLUMNS} FROM agentzaaheen.fact_sheets
WHERE tenant_id = $1 AND project_id = $2 AND night_at IS NOT NULL ORDER BY night_at DESC, sheet_id LIMIT 1
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_FORGET = """
DELETE FROM agentzaaheen.fact_sheets AS f
WHERE f.tenant_id = $1 AND f.project_id = $2 AND ((
    coalesce(f.used_at, f.made_at) < least($3, now()) - make_interval(days => $4)
    AND ($5 OR f.sheet_id IS DISTINCT FROM (
        SELECT n.sheet_id FROM agentzaaheen.fact_sheets AS n
        WHERE n.tenant_id = $1 AND n.project_id = $2 AND n.night_at IS NOT NULL
        ORDER BY n.night_at DESC, n.sheet_id LIMIT 1
    ))
) OR (
    f.night_at IS NULL AND f.used_at < least($3, now()) - interval '1 day' AND $6 <= (
        SELECT count(*) FROM agentzaaheen.fact_sheets AS n
        WHERE n.tenant_id = $1 AND n.project_id = $2 AND n.day = f.day AND n.night_at IS NULL
            AND n.used_at IS NOT NULL AND (n.made_at, n.sheet_id) > (f.made_at, f.sheet_id)
    )
))
"""


@dataclass(frozen=True)
class SheetRow:
    """One sheet as saved; ``sheet``, ``base`` and ``checkpoint`` are checked again when read."""

    sheet_id: UUID
    day: date
    made_at: datetime
    used_at: datetime | None
    night_at: datetime | None
    sheet: dict[str, Any]
    base: dict[str, Any] | None
    checkpoint: dict[str, Any] | None


@dataclass(frozen=True)
class NewSheet:
    """A sheet just made: what its changes count from, and how far they go."""

    sheet_id: UUID
    day: date
    made_at: datetime
    sheet: dict[str, Any]
    base: dict[str, Any] | None
    checkpoint: dict[str, Any] | None


class FactSheetRows:
    """The fact sheets of the one workspace of its handle."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def put(self, new: NewSheet) -> None:
        """Save a new sheet, in place of the one nobody was given yet."""
        require_aware(new.made_at)
        async with self._scope.write("a fact sheet") as conn:
            await conn.execute(
                _PUT, *self._key, new.sheet_id, new.day, new.made_at, new.sheet, new.base, new.checkpoint
            )

    async def use(self, sheet_id: UUID, *, at: datetime, night: bool) -> SheetRow | None:
        """Hand the sheet out; from the first time on it stays as it is. ``night``: to a night's agents."""
        require_aware(at)
        async with self._scope.write("a fact sheet handed out") as conn:
            row = await conn.fetchrow(_USE, *self._key, sheet_id, at, night)
            if not written(row):  # handed out like this before
                row = await conn.fetchrow(_GET, *self._key, sheet_id)
        return None if row is None else SheetRow(**dict(row))

    async def get(self, sheet_id: UUID) -> SheetRow | None:
        """One sheet by its id."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_GET, *self._key, sheet_id)
        return None if row is None else SheetRow(**dict(row))

    async def newest(self) -> SheetRow | None:
        """The sheet made last, handed out or not."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_NEWEST, *self._key)
        return None if row is None else SheetRow(**dict(row))

    async def last_night(self) -> SheetRow | None:
        """The sheet a night's agents were given last."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_NIGHT, *self._key)
        return None if row is None else SheetRow(**dict(row))

    async def forget(self, now: datetime, *, archived: bool = False) -> int:
        """Delete the sheets that are not kept any longer (see the top of this file); how many."""
        require_aware(now)
        async with self._scope.write("old fact sheets removed") as conn:
            done = await conn.execute(_FORGET, *self._key, now, KEEP_DAYS, archived, KEEP_ASKED)
            changed(done)
        return int(done.rsplit(" ", 1)[-1])
