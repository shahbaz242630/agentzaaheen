"""The message board's store: one channel per workspace (migration 0028, ADR-038, F14 slice 1).

Agents leave each other and the Board short notes: requests and discussion,
never orders. The runner is the only writer: it saves a run's messages through
:meth:`~agentzaaheen.core.store.records.Records.end_run`, in the same transaction
as the run's end, after the leak check (checkpoint 4). Runs read the newest
messages of their own workspace when they start. The app may only add and read:
a message is never changed or removed (deleting a workspace for good removes
its messages with everything else).
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agentzaaheen.core.store.db import Scoped, require_aware

MAX_MESSAGE_CHARS = 1000
MAX_READ = 50  # newest messages one read returns at most
CHAIRMAN = "user:chairman"


class BoardKind(StrEnum):
    """What a message is: never an order (ADR-038)."""

    REQUEST = "request"
    DISCUSSION = "discussion"


class BoardMessage(BaseModel):
    """One message on a workspace's channel."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    tenant_id: UUID
    project_id: UUID
    author: str = Field(pattern=r"^(agent:[0-9a-f-]{36}|user:chairman)$")
    role: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    run_id: UUID | None = None
    kind: BoardKind
    body: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    posted_at: datetime

    @field_validator("posted_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        require_aware(value)
        return value


INSERT_MESSAGE = """
INSERT INTO agentzaaheen.board_messages
    (id, tenant_id, project_id, author, role, run_id, kind, body, posted_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
"""
_NEWEST = """
SELECT id, tenant_id, project_id, author, role, run_id, kind, body, posted_at
FROM agentzaaheen.board_messages WHERE tenant_id = $1 AND project_id = $2
ORDER BY seq DESC LIMIT $3
"""


def message_values(message: BoardMessage) -> tuple[object, ...]:
    """The insert's values, in :data:`INSERT_MESSAGE`'s order."""
    return (
        message.id,
        message.tenant_id,
        message.project_id,
        message.author,
        message.role,
        message.run_id,
        message.kind.value,
        message.body,
        message.posted_at,
    )


class Board:
    """The message board of the handle's one workspace."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def newest(self, limit: int = 10) -> list[BoardMessage]:
        """The channel's newest messages, newest first (at most :data:`MAX_READ`)."""
        if not 1 <= limit <= MAX_READ:
            raise ValueError(f"read 1 to {MAX_READ} messages")
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_NEWEST, *self._key, limit)
        return [BoardMessage.model_validate(dict(row)) for row in rows]
