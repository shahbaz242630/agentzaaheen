"""The Board's own version of a single agent's result (migration 0079, ADR-051).

After two fixes that still need changes, the Board (Claude on the tenant's own key) may write the result
itself, **once per result**: :meth:`BoardFixes.start` claims it before the paid call and answers ``False``
ever after, so a crash or a restart never pays twice. :meth:`BoardFixes.finish` keeps what came of it, once:
the words, and ``refused``, why a person must decide (none: it passed every check and may be
the final result).

The words are a model's: shown as plain text to people with a role in the workspace, never logged. A version
goes with its review when the workspace is deleted for good.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from agentzaaheen.core.store.db import Scoped, require_aware

# Why the Board's own version waits when it failed the checks an agent's answer gets: it is never final then,
# even when a person accepts the result (``ChainResult.boards_words``, and the grading of lessons).
VERSION_FAILED = "board.fix_checks"


@dataclass(frozen=True)
class BoardFix:
    """The Board's own version of one result, as far as it got (``finished_at`` none: started, cut off)."""

    review_id: UUID
    started_at: datetime
    finished_at: datetime | None = None
    title: str | None = field(default=None, repr=False)
    body: str | None = field(default=None, repr=False)
    refused: str | None = None  # a "board.*" code: why it is not final without a person
    read_outside: bool = True  # some round read outside text: the result stays marked untrusted
    model: str | None = None
    cost_micro: int = 0


_COLUMNS = "review_id, started_at, finished_at, title, body, refused, read_outside, model, cost_micro"
_START = """
INSERT INTO agentzaaheen.board_fixes (tenant_id, project_id, review_id, started_at, read_outside)
VALUES ($1, $2, $3, $4, $5)
ON CONFLICT (tenant_id, project_id, review_id) DO NOTHING
"""
_FINISH = """
UPDATE agentzaaheen.board_fixes
SET finished_at = $4, title = $5, body = $6, refused = $7, model = $8, cost_micro = $9
WHERE tenant_id = $1 AND project_id = $2 AND review_id = $3 AND finished_at IS NULL
"""
_OF = f"""
SELECT {_COLUMNS} FROM agentzaaheen.board_fixes
WHERE tenant_id = $1 AND project_id = $2 AND review_id = ANY($3::uuid[])
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value


class BoardFixes:
    """The Board's own versions in the one workspace of its handle (ADR-039)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def start(self, review_id: UUID, *, read_outside: bool, at: datetime) -> bool:
        """Claim the one version this result may have; ``False`` when it was claimed before."""
        require_aware(at)
        async with self._scope.write("the Board's own version started") as conn:
            done = await conn.execute(_START, *self._key, review_id, at, read_outside)
        return done.split()[-1] == "1"

    async def finish(self, fix: BoardFix) -> bool:
        """Keep what came of a claimed version, once; ``False`` when it was finished (or never claimed)."""
        if fix.finished_at is None:
            raise ValueError("a finished version says when")
        require_aware(fix.finished_at)
        async with self._scope.write("the Board's own version") as conn:
            done = await conn.execute(
                _FINISH, *self._key, fix.review_id, fix.finished_at, fix.title, fix.body, fix.refused,
                fix.model, fix.cost_micro,
            )  # fmt: skip
        return done.split()[-1] == "1"

    async def of(self, review_ids: Sequence[UUID]) -> dict[UUID, BoardFix]:
        """The versions these results have, by their review."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_OF, *self._key, list(review_ids))
        return {row["review_id"]: BoardFix(**dict(row)) for row in rows}


__all__ = ["VERSION_FAILED", "BoardFix", "BoardFixes"]
