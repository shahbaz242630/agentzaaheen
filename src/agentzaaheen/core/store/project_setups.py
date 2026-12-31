"""A project's approved setup: its brief and its product documents (migration 0078).

At most one per workspace, kept only once a person approved it with a passkey.
Until then the scout's draft is only advice (repository text is untrusted): no
agent reads it. The brief is given to the project's agents, and the documents
listed here are the ones read into its knowledge. ``planned`` and ``unclear``
(0081) hold what may not work: agents read them marked untrusted. Never written
to a log.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import asyncpg

from agentzaaheen.core.store.db import Scoped, require_aware


@dataclass(frozen=True)
class ProjectSetup:
    """What a person approved for a project, and when."""

    brief: str
    documents: tuple[str, ...]
    set_by: str
    set_at: datetime
    step_up_at: datetime
    planned: tuple[str, ...] = ()
    unclear: tuple[str, ...] = ()


_COLUMNS = "brief, documents, set_by, set_at, step_up_at, planned, unclear"
_GET = f"""
SELECT {_COLUMNS} FROM agentzaaheen.project_setups WHERE tenant_id = $1 AND project_id = $2
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_PUT = f"""
INSERT INTO agentzaaheen.project_setups (tenant_id, project_id, {_COLUMNS})
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
ON CONFLICT (tenant_id, project_id) DO UPDATE
SET brief = EXCLUDED.brief, documents = EXCLUDED.documents, set_by = EXCLUDED.set_by,
    set_at = EXCLUDED.set_at, step_up_at = EXCLUDED.step_up_at,
    planned = EXCLUDED.planned, unclear = EXCLUDED.unclear
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value


class ProjectSetups:
    """The approved setup of the one workspace of its handle."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def get(self) -> ProjectSetup | None:
        """The approved setup, or ``None`` while nobody approved one."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_GET, *self._key)
        return None if row is None else _setup(row)

    async def put(self, setup: ProjectSetup) -> None:
        """Keep an approved setup, in place of any before it."""
        require_aware(setup.set_at, setup.step_up_at)
        async with self._scope.write("a project's setup") as conn:
            await conn.execute(
                _PUT,
                *self._key,
                setup.brief,
                list(setup.documents),
                setup.set_by,
                setup.set_at,
                setup.step_up_at,
                list(setup.planned),
                list(setup.unclear),
            )


def _setup(row: asyncpg.Record) -> ProjectSetup:
    lists = {name: tuple(row[name]) for name in ("documents", "planned", "unclear")}
    return ProjectSetup(**{**dict(row), **lists})
