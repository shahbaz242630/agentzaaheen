"""Each workspace's fact sheets, one a day (migration 0081, 31 Dec 2026).

A day's sheet is made again and again until it is first used; then it stays as it is, so every agent of
a night and the Board read the same one. Sheets are kept for :data:`KEEP_DAYS` days; the newest with a
checkpoint is kept however old it is, because the next check of the code starts from it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from agentzaaheen.core.store.db import Scoped, changed, require_aware

KEEP_DAYS = 90  # a quarter to compare with; the numbers of every day stay in the daily summaries
MAX_LISTED = 100

_COLUMNS = "day, made_at, used_at, sheet, checkpoint"
_PUT = """
INSERT INTO agentzaaheen.fact_sheets AS f (tenant_id, project_id, day, made_at, sheet, checkpoint)
VALUES ($1, $2, $3, $4, $5, $6)
ON CONFLICT (tenant_id, project_id, day) DO UPDATE
SET made_at = EXCLUDED.made_at, sheet = EXCLUDED.sheet, checkpoint = EXCLUDED.checkpoint
WHERE f.used_at IS NULL
"""
_USE = """
UPDATE agentzaaheen.fact_sheets SET used_at = greatest($4, made_at)
WHERE tenant_id = $1 AND project_id = $2 AND day = $3 AND used_at IS NULL
"""
_ON = f"""
SELECT {_COLUMNS} FROM agentzaaheen.fact_sheets WHERE tenant_id = $1 AND project_id = $2 AND day = $3
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_CHECKED = f"""
SELECT {_COLUMNS} FROM agentzaaheen.fact_sheets
WHERE tenant_id = $1 AND project_id = $2 AND day < $3 AND checkpoint IS NOT NULL
ORDER BY day DESC LIMIT 1
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_DAYS = """
SELECT day FROM agentzaaheen.fact_sheets WHERE tenant_id = $1 AND project_id = $2 ORDER BY day DESC LIMIT $3
"""
_FORGET = """
DELETE FROM agentzaaheen.fact_sheets
WHERE tenant_id = $1 AND project_id = $2 AND day < $3 AND day IS DISTINCT FROM (
    SELECT max(day) FROM agentzaaheen.fact_sheets
    WHERE tenant_id = $1 AND project_id = $2 AND checkpoint IS NOT NULL
)
"""


@dataclass(frozen=True)
class SheetRow:
    """One day's sheet as saved; ``sheet`` and ``checkpoint`` are checked again when read."""

    day: date
    made_at: datetime
    used_at: datetime | None
    sheet: dict[str, Any]
    checkpoint: dict[str, Any] | None


class FactSheetRows:
    """The fact sheets of the one workspace of its handle."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def put(
        self, day: date, sheet: dict[str, Any], checkpoint: dict[str, Any] | None, *, made_at: datetime
    ) -> bool:
        """Save the day's sheet, in place of one made earlier; ``False`` if that one was used already."""
        require_aware(made_at)
        async with self._scope.write("a fact sheet") as conn:
            return changed(await conn.execute(_PUT, *self._key, day, made_at, sheet, checkpoint))

    async def use(self, day: date, *, at: datetime) -> SheetRow | None:
        """The day's sheet for a reader: from the first time on it stays as it is."""
        require_aware(at)
        async with self._scope.write("a fact sheet's first use") as conn:
            changed(await conn.execute(_USE, *self._key, day, at))
            row = await conn.fetchrow(_ON, *self._key, day)
        return None if row is None else SheetRow(**dict(row))

    async def on(self, day: date) -> SheetRow | None:
        """The sheet of ``day``, or ``None`` if there is none."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_ON, *self._key, day)
        return None if row is None else SheetRow(**dict(row))

    async def checked_before(self, day: date) -> SheetRow | None:
        """The newest sheet before ``day`` made when the code could be read."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_CHECKED, *self._key, day)
        return None if row is None else SheetRow(**dict(row))

    async def days(self) -> list[date]:
        """Every day that has a sheet, newest first (at most :data:`MAX_LISTED`)."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_DAYS, *self._key, MAX_LISTED)
        return [row["day"] for row in rows]

    async def forget(self, today: date) -> int:
        """Delete sheets older than :data:`KEEP_DAYS`, never the newest with a checkpoint; how many."""
        async with self._scope.write("old fact sheets removed") as conn:
            done = await conn.execute(_FORGET, *self._key, today - timedelta(days=KEEP_DAYS))
            changed(done)
        return int(done.rsplit(" ", 1)[-1])
