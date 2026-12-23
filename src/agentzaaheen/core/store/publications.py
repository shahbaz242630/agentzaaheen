"""A workspace's GitHub publisher and what it published (migration 0080, ADR-SEC-024).

Both work in the one workspace of their handle (ADR-039):

- :class:`Publishers`: the one repository and folder a workspace may publish to. :meth:`~Publishers.connect`
  seals its key and writes the row ``live`` with the audit entry in one transaction;
  :meth:`~Publishers.disconnect` deletes the key, marks it ``disconnected`` and audits, in one transaction;
  :meth:`~Publishers.set_folder` changes the folder; :meth:`~Publishers.seen` writes down what GitHub said
  about the repository.
- :class:`Publications`: each approval, at most once. :meth:`~Publications.begin` is one transaction, under a
  lock for the workspace: the day's cap counted, the publisher still live on that repository, the row written
  ``approved`` and moved to ``sending``, the audit entry. :meth:`~Publications.finish` and
  :meth:`~Publications.settle` move it on, with the audit entry, in one transaction each.

No text is kept: only where the file goes and the SHA-256 of its bytes. Log lines name only the kind of
record.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

import asyncpg

from agentzaaheen.core.sdk.publish import (
    CONNECTOR,
    DAILY_CAP,
    DAY,
    Protection,
    PublicationState,
    branch_name,
)
from agentzaaheen.core.store.audit import append_in
from agentzaaheen.core.store.connections import AuditBuild, check_actor, check_code
from agentzaaheen.core.store.db import Scoped, require_aware, written
from agentzaaheen.core.store.errors import StoreError, StoreErrorCode
from agentzaaheen.core.store.sealed import SealedRow, SlotKey, delete_in, put_in

MAX_LISTED = 50

BeginPublication = Literal["begun", "daily_cap", "already_live", "not_connected"]


@dataclass(frozen=True)
class PublisherRow:
    """A workspace's publisher. Nothing secret: the key is in ``sealed_secrets``."""

    repo: str
    folder: str
    status: Literal["live", "disconnected"]
    base: str
    public: bool
    protection: Protection
    checked_at: datetime
    connected_by: str
    connected_at: datetime
    changed_by: str
    changed_at: datetime


@dataclass(frozen=True)
class PublicationRow:
    """One publication: where the file went, its hash, its state and codes; never the text."""

    publication_id: UUID
    review_id: UUID
    repo: str
    public: bool
    base: str
    branch: str
    path: str
    file_hash: str
    untrusted: bool
    approved_by: UUID
    approved_at: datetime
    state: PublicationState
    sending_at: datetime | None
    finished_at: datetime | None
    code: str | None
    pull_number: int | None
    looked_at: datetime | None


@dataclass(frozen=True)
class NewPublication:
    """An approval about to begin: exactly what was signed, who signed it and when."""

    publication_id: UUID
    review_id: UUID
    repo: str
    public: bool
    base: str
    path: str
    file_hash: str
    untrusted: bool
    approved_by: UUID
    approved_at: datetime


_PUBLISHER = """
SELECT repo, folder, status, base, public, protection, checked_at, connected_by, connected_at, changed_by,
    changed_at
FROM agentzaaheen.publishers WHERE tenant_id = $1 AND project_id = $2
"""
_CONNECT = """
INSERT INTO agentzaaheen.publishers (tenant_id, project_id, repo, folder, status, base, public, protection,
    checked_at, connected_by, connected_at, changed_by, changed_at, step_up_at)
VALUES ($1, $2, $3, $4, 'live', $5, $6, $7, $9, $8, $9, $8, $9, $10)
ON CONFLICT (tenant_id, project_id) DO UPDATE SET repo = EXCLUDED.repo, folder = EXCLUDED.folder,
    status = 'live', base = EXCLUDED.base, public = EXCLUDED.public, protection = EXCLUDED.protection,
    checked_at = EXCLUDED.checked_at, connected_by = EXCLUDED.connected_by,
    connected_at = EXCLUDED.connected_at, changed_by = EXCLUDED.changed_by, changed_at = EXCLUDED.changed_at,
    step_up_at = EXCLUDED.step_up_at
"""
_FOLDER = """
UPDATE agentzaaheen.publishers SET folder = $3, changed_by = $4, changed_at = $5, step_up_at = $6
WHERE tenant_id = $1 AND project_id = $2 AND status = 'live'
RETURNING repo
"""
_DISCONNECT = """
UPDATE agentzaaheen.publishers SET status = 'disconnected', changed_by = $3, changed_at = $4
WHERE tenant_id = $1 AND project_id = $2 AND status = 'live'
RETURNING repo
"""
_SEEN = """
UPDATE agentzaaheen.publishers SET base = $4, public = $5, protection = $6, checked_at = $7
WHERE tenant_id = $1 AND project_id = $2 AND repo = $3 AND status = 'live'
RETURNING repo
"""
_LOCK = "SELECT pg_advisory_xact_lock(hashtext('publish:' || $1::text || ':' || $2::text))"
# Every approval of the last day counts, a failed one too: each may have left a branch at GitHub.
_TODAY = """
SELECT count(*) FROM agentzaaheen.publications WHERE tenant_id = $1 AND project_id = $2 AND approved_at > $3
"""
_LIVE = """
SELECT 1 FROM agentzaaheen.publications
WHERE tenant_id = $1 AND project_id = $2 AND review_id = $3 AND state <> 'failed'
"""
# Held until the end, so a disconnect waits its turn and never lands half way through a beginning.
_STILL_CONNECTED = """
SELECT 1 FROM agentzaaheen.publishers
WHERE tenant_id = $1 AND project_id = $2 AND repo = $3 AND folder = $4 AND changed_at = $5
    AND status = 'live' FOR UPDATE
"""
_INSERT = """
INSERT INTO agentzaaheen.publications (tenant_id, project_id, publication_id, review_id, repo, public, base,
    branch, path, file_hash, untrusted, approved_by, approved_at, state)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, 'approved')
"""
_SENDING = """
UPDATE agentzaaheen.publications SET state = 'sending', sending_at = $4
WHERE tenant_id = $1 AND project_id = $2 AND publication_id = $3 AND state = 'approved'
RETURNING publication_id
"""
_MOVE = """
UPDATE agentzaaheen.publications SET state = $4, code = $5, pull_number = $6,
    finished_at = CASE WHEN $4 IN ('opened', 'failed') THEN $7::timestamptz END
WHERE tenant_id = $1 AND project_id = $2 AND publication_id = $3 AND state = ANY($8::text[])
RETURNING publication_id
"""
_COLUMNS = """
SELECT publication_id, review_id, repo, public, base, branch, path, file_hash, untrusted, approved_by,
    approved_at, state, sending_at, finished_at, code, pull_number, looked_at
FROM agentzaaheen.publications WHERE tenant_id = $1 AND project_id = $2
"""
_RECENT = _COLUMNS + " ORDER BY approved_at DESC, publication_id LIMIT $3"
# The one looked at longest ago first, so rows that never become clear cannot keep the others waiting.
_OPEN = (
    _COLUMNS
    + " AND state IN ('maybe', 'sending') AND ($3::text IS NULL OR repo = $3)"
    + " ORDER BY looked_at NULLS FIRST, approved_at, publication_id LIMIT 20"
)
_ONE = _COLUMNS + " AND publication_id = $3"
_LOOKED = """
UPDATE agentzaaheen.publications SET looked_at = $4
WHERE tenant_id = $1 AND project_id = $2 AND publication_id = $3 AND state IN ('maybe', 'sending')
RETURNING publication_id
"""


def _publisher(record: asyncpg.Record) -> PublisherRow:
    values = dict(record)
    return PublisherRow(**{**values, "protection": Protection(values["protection"])})


def _publication(record: asyncpg.Record) -> PublicationRow:
    return PublicationRow(**dict(record))


class Publishers:
    """The GitHub publisher of the one workspace of its handle."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    def _own_slot(self, slot: SlotKey) -> None:
        if (slot.tenant_id, slot.project_id) != self._key or slot.connector != CONNECTOR:
            raise StoreError(StoreErrorCode.DENIED, "a key slot of another workspace or connector")

    async def get(self) -> PublisherRow | None:
        """The publisher here, live or disconnected, or None (never connected)."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_PUBLISHER, *self._key)
        return None if record is None else _publisher(record)

    async def connect(  # noqa: PLR0913  # what was proven, its sealed key, who, when, the signature, the audit
        self,
        *,
        repo: str,
        folder: str,
        base: str,
        public: bool,
        protection: Protection,
        sealed: SealedRow,
        by: str,
        at: datetime,
        step_up_at: datetime,
        audit: AuditBuild,
    ) -> None:
        """Seal the key, write the publisher ``live`` (in place of any before) and audit: all or none."""
        require_aware(at)
        require_aware(step_up_at)
        self._own_slot(sealed.slot)
        async with self._scope.write("a workspace's publisher") as conn:
            await put_in(conn, sealed)
            await conn.execute(
                _CONNECT, *self._key, repo, folder, base, public, protection.value, check_actor(by), at,
                step_up_at,
            )  # fmt: skip
            await append_in(conn, self._key[0], audit)

    async def set_folder(
        self, folder: str, *, by: str, at: datetime, step_up_at: datetime, audit: AuditBuild
    ) -> bool:
        """Change the approved folder, audited. False if there is no live publisher."""
        require_aware(at)
        require_aware(step_up_at)
        async with self._scope.write("a publisher's folder") as conn:
            changed = await conn.fetchval(_FOLDER, *self._key, folder, check_actor(by), at, step_up_at)
            if not written(changed):
                return False
            await append_in(conn, self._key[0], audit)
        return True

    async def disconnect(self, slot: SlotKey, *, by: str, at: datetime, audit: AuditBuild) -> bool:
        """Delete the key, mark it disconnected and audit: all or none. False if it was not live."""
        require_aware(at)
        self._own_slot(slot)
        async with self._scope.write("a publisher disconnected") as conn:
            if not written(await conn.fetchval(_DISCONNECT, *self._key, check_actor(by), at)):
                return False
            await delete_in(conn, slot)
            await append_in(conn, self._key[0], audit)
        return True

    async def seen(self, repo: str, *, base: str, public: bool, protection: Protection, at: datetime) -> bool:
        """What GitHub just said about the repository; False if the publisher is no longer that one."""
        require_aware(at)
        async with self._scope.write("what a publisher's repository is like") as conn:
            return written(await conn.fetchval(_SEEN, *self._key, repo, base, public, protection.value, at))


class Publications:
    """The publications of the one workspace of its handle: each sent at most once."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def begin(
        self, new: NewPublication, *, publisher: PublisherRow, audit: AuditBuild
    ) -> BeginPublication:
        """The cap, the row (approved, then sending) and its audit entry: one transaction, or nothing.

        ``publisher``: the one the plan was made with; one changed since then begins nothing.
        """
        require_aware(new.approved_at)
        key = self._key
        async with self._scope.write("a publication approved") as conn:
            await conn.execute(_LOCK, str(key[0]), str(key[1]))
            if await conn.fetchval(_LIVE, *key, new.review_id) is not None:
                return "already_live"
            if int(await conn.fetchval(_TODAY, *key, new.approved_at - DAY)) >= DAILY_CAP:
                return "daily_cap"
            same = (publisher.repo, publisher.folder, publisher.changed_at)
            if await conn.fetchval(_STILL_CONNECTED, *key, *same) is None:
                return "not_connected"
            await conn.execute(
                _INSERT, *key, new.publication_id, new.review_id, new.repo, new.public, new.base,
                branch_name(new.publication_id), new.path, new.file_hash, new.untrusted, new.approved_by,
                new.approved_at,
            )  # fmt: skip
            await conn.fetchval(_SENDING, *key, new.publication_id, new.approved_at)
            await append_in(conn, key[0], audit)
        return "begun"

    async def counts(self, review_id: UUID, now: datetime) -> tuple[int, bool]:
        """How many were approved here in the last day, and whether this result has a live one."""
        require_aware(now)
        async with self._scope.connection() as conn:
            today = int(await conn.fetchval(_TODAY, *self._key, now - DAY))
            live = await conn.fetchval(_LIVE, *self._key, review_id) is not None
        return today, live

    async def finish(  # noqa: PLR0913  # which, how it ended, why, its pull request, when, the audit
        self,
        publication_id: UUID,
        state: Literal["opened", "failed", "maybe"],
        *,
        code: str,
        pull_number: int | None,
        at: datetime,
        audit: AuditBuild,
    ) -> bool:
        """How the sending ended, with its audit entry. False if it was not being sent."""
        return await self._move(publication_id, state, code, pull_number, at, audit, ("sending",))

    async def settle(  # noqa: PLR0913  # which, how it ended, why, its pull request, when, the audit
        self,
        publication_id: UUID,
        state: Literal["opened", "failed"],
        *,
        code: str,
        pull_number: int | None,
        at: datetime,
        audit: AuditBuild,
    ) -> bool:
        """A maybe (or one a stop left sending) settled by looking. False if it was settled already."""
        return await self._move(publication_id, state, code, pull_number, at, audit, ("maybe", "sending"))

    async def _move(  # noqa: PLR0913, PLR0917  # which, to what, the facts, when, the audit, from where
        self,
        publication_id: UUID,
        state: str,
        code: str,
        pull_number: int | None,
        at: datetime,
        audit: AuditBuild,
        from_states: Sequence[str],
    ) -> bool:
        require_aware(at)
        async with self._scope.write("a publication's end") as conn:
            moved = await conn.fetchval(_MOVE, *self._key, publication_id, state, check_code(code),
                                        pull_number, at, list(from_states))  # fmt: skip
            if not written(moved):
                return False
            await append_in(conn, self._key[0], audit)
        return True

    async def recent(self, limit: int = MAX_LISTED) -> list[PublicationRow]:
        """The newest publications here, newest first."""
        if not 1 <= limit <= MAX_LISTED:
            raise ValueError(f"list 1 to {MAX_LISTED} publications")
        async with self._scope.connection() as conn:
            return [_publication(r) for r in await conn.fetch(_RECENT, *self._key, limit)]

    async def one(self, publication_id: UUID) -> PublicationRow | None:
        """One publication here, or None."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_ONE, *self._key, publication_id)
        return None if record is None else _publication(record)

    async def unsettled(self, repo: str | None) -> list[PublicationRow]:
        """The ones still open (maybe, or still sending), the one looked at longest ago first.

        ``repo``: only that repository's, so ones nobody can look up never stand in front (``None``: all).
        """
        async with self._scope.connection() as conn:
            return [_publication(r) for r in await conn.fetch(_OPEN, *self._key, repo)]

    async def looked(self, publication_id: UUID, *, at: datetime) -> bool:
        """Write down that GitHub was asked about one that is not clear. False if it is settled."""
        require_aware(at)
        async with self._scope.write("a look for a publication") as conn:
            return written(await conn.fetchval(_LOOKED, *self._key, publication_id, at))


__all__ = [
    "MAX_LISTED",
    "BeginPublication",
    "NewPublication",
    "PublicationRow",
    "Publications",
    "PublisherRow",
    "Publishers",
]
