"""Connected mailboxes and the emails read from them (migration 0039, ADR-045 slice E1).

- :class:`Mailboxes` keeps one row per connected mailbox of the workspace of its
  handle: its address, since when mail is read, the provider's history id the
  poller goes on from, how the last poll ended and how many token refreshes in a
  row were refused. :func:`start_in` writes it inside the transaction that seals
  the connection's tokens (``Connections.connect_sealed``), so a connection never
  exists without its mailbox row.
- :class:`EmailMessages` adds the emails a poll read (one row per provider
  message, a second read of the same one changes nothing), moves the history id
  and writes the poll's audit entry in one transaction, counts what was read, and
  blanks bodies whose 30 days are up.
- :class:`AllEmail` is the tenant-wide job: the blanking, one workspace at a
  time behind each wall, archived workspaces included (their emails stay until
  the workspace is deleted, their bodies do not).

Log lines name only the kind of record (``core.store.db``), never an address, a
subject or a body.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

import asyncpg

from agentzaaheen.core.sdk.email import MailMessage
from agentzaaheen.core.store.audit import append_in
from agentzaaheen.core.store.connections import AuditBuild, check_code, check_connector
from agentzaaheen.core.store.db import Connection, Scoped, require_aware, written
from agentzaaheen.core.store.workspaces import WorkspaceRows

_HISTORY = re.compile(r"^[0-9]{1,20}$")
MAX_BATCH = 200


@dataclass(frozen=True)
class MailboxRow:
    """One connected mailbox's state. The address is the customer's own mailbox, shown on its card."""

    connector: str
    address: str
    since: datetime
    history_id: str | None
    last_poll_at: datetime | None
    last_poll_code: str | None
    refresh_failures: int


_MAILBOX = """
SELECT connector, address, since, history_id, last_poll_at, last_poll_code, refresh_failures
FROM agentzaaheen.email_mailboxes WHERE tenant_id = $1 AND project_id = $2 AND connector = $3
"""
# Connecting (again) starts the mailbox afresh: read from now on, from this history id.
_START = """
INSERT INTO agentzaaheen.email_mailboxes AS m (tenant_id, project_id, connector, address, since, history_id)
VALUES ($1, $2, $3, $4, $5, $6)
ON CONFLICT (tenant_id, project_id, connector) DO UPDATE SET address = EXCLUDED.address,
    since = EXCLUDED.since, history_id = EXCLUDED.history_id, last_poll_at = NULL, last_poll_code = NULL,
    refresh_failures = 0, updated_at = now()
"""
_POLLED = """
UPDATE agentzaaheen.email_mailboxes SET history_id = COALESCE($4, history_id), last_poll_at = $5,
    last_poll_code = $6, updated_at = now()
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3
RETURNING connector
"""
_REFUSED = """
UPDATE agentzaaheen.email_mailboxes SET refresh_failures = refresh_failures + 1, last_poll_at = $4,
    last_poll_code = $5, updated_at = now()
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3
RETURNING refresh_failures
"""
_REFRESHED = """
UPDATE agentzaaheen.email_mailboxes SET refresh_failures = 0, updated_at = now()
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 AND refresh_failures <> 0
RETURNING connector
"""
_ADD = """
INSERT INTO agentzaaheen.email_messages (id, tenant_id, project_id, connector, provider_message_id,
    provider_thread_id, received_at, fetched_at, sender, subject, body, body_cut, body_expires_at,
    attachments, spf, dkim, dmarc, auto_submitted, list_id, precedence)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20)
ON CONFLICT (tenant_id, project_id, connector, provider_message_id) DO NOTHING
RETURNING id
"""
_COUNT_SINCE = """
SELECT count(*) FROM agentzaaheen.email_messages
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 AND fetched_at >= $4
"""
_BLANK = """
UPDATE agentzaaheen.email_messages SET body = NULL, body_blanked_at = $3
WHERE tenant_id = $1 AND project_id = $2 AND body IS NOT NULL AND body_expires_at <= $3
"""


def _history(history_id: str | None) -> str | None:
    if history_id is not None and not _HISTORY.fullmatch(history_id):
        raise ValueError("a history id is a number of at most 20 digits")
    return history_id


def _mailbox(record: asyncpg.Record) -> MailboxRow:
    return MailboxRow(**dict(record))


async def start_in(  # noqa: PLR0913  # where, which mailbox, and where reading starts
    conn: Connection, scope: Scoped, connector: str, *, address: str, since: datetime, history_id: str | None
) -> None:
    """Start (or start again) a mailbox inside a transaction the caller holds (with its connection)."""
    require_aware(since)
    key = (scope.tenant_id, scope.require_workspace())
    await conn.execute(_START, *key, check_connector(connector), address, since, _history(history_id))


class Mailboxes:
    """The connected mailboxes of the one workspace of its handle (ADR-039)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def get(self, connector: str) -> MailboxRow | None:
        """The mailbox of ``connector`` here, or None."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_MAILBOX, *self._key, check_connector(connector))
        return None if record is None else _mailbox(record)

    async def refresh_refused(self, connector: str, code: str, *, at: datetime) -> int:
        """Count one more refused token refresh in a row; how many there are now (0 if no mailbox)."""
        require_aware(at)
        async with self._scope.write("a mailbox's refused refresh") as conn:
            count = await conn.fetchval(
                _REFUSED, *self._key, check_connector(connector), at, check_code(code)
            )
        return int(count or 0)

    async def refreshed(self, connector: str) -> bool:
        """A refresh worked: the count of refused ones starts again. False if it was already zero."""
        async with self._scope.write("a mailbox's refresh") as conn:
            return written(await conn.fetchval(_REFRESHED, *self._key, check_connector(connector)))

    async def polled(self, connector: str, code: str, *, at: datetime) -> bool:
        """Write down a poll that read nothing new (or failed): how it ended. False if no mailbox."""
        require_aware(at)
        async with self._scope.write("a mailbox's poll") as conn:
            return written(await conn.fetchval(_POLLED, *self._key, check_connector(connector), None, at,
                                               check_code(code)))  # fmt: skip


class EmailMessages:
    """The emails read in the one workspace of its handle (ADR-039)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def save_poll(  # noqa: PLR0913  # what was read, where to go on from, how it ended, when, the audit
        self,
        connector: str,
        messages: Sequence[MailMessage],
        *,
        history_id: str | None,
        code: str,
        at: datetime,
        audit: AuditBuild | None,
    ) -> int:
        """Add the emails a poll read, move the history id and audit, in one transaction; how many were new.

        A message already kept is left as it is. ``audit`` (the poll's counts) is written only when given.
        """
        require_aware(at)
        if len(messages) > MAX_BATCH:
            raise ValueError(f"a poll saves at most {MAX_BATCH} emails")
        name = check_connector(connector)
        values = (_history(history_id), at, check_code(code))
        added = 0
        async with self._scope.write("a mailbox's new emails") as conn:
            for message in messages:
                added += written(await conn.fetchval(_ADD, *self._row(name, message, at)))
            await conn.fetchval(_POLLED, *self._key, name, *values)
            if audit is not None:
                await append_in(conn, self._key[0], audit)
        return added

    def _row(self, connector: str, message: MailMessage, at: datetime) -> tuple[object, ...]:
        # The pool's jsonb codec encodes it: passing a JSON string here would store a JSON *string*.
        attachments = [{"name": a.name, "type": a.mime_type, "size": a.size} for a in message.attachments]
        return (
            uuid4(),
            *self._key,
            connector,
            message.message_id,
            message.thread_id,
            message.received_at,
            at,
            message.sender,
            message.subject,
            message.body,
            message.body_cut,
            message.body_expires_at(),
            attachments,
            message.spf,
            message.dkim,
            message.dmarc,
            message.auto_submitted,
            message.list_id,
            message.precedence,
        )

    async def read_since(self, connector: str, since: datetime) -> int:
        """How many emails of ``connector`` were read at or after ``since`` (a count, never what)."""
        require_aware(since)
        async with self._scope.connection() as conn:
            return int(await conn.fetchval(_COUNT_SINCE, *self._key, check_connector(connector), since))

    async def blank_expired(self, now: datetime) -> int:
        """Blank every body here whose 30 days are up; how many."""
        require_aware(now)
        async with self._scope.write("expired email bodies blanked") as conn:
            status = await conn.execute(_BLANK, *self._key, now)
        return int(status.split()[-1]) if status.startswith("UPDATE") else 0


class AllEmail:
    """The tenant-wide email jobs, one workspace at a time behind each wall."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope

    async def blank_expired(self, now: datetime) -> int:
        """Blank every expired body in every workspace, archived ones too; how many in all."""
        rows = WorkspaceRows(self._scope)
        ids = sorted({w.workspace_id for w in [*await rows.workspaces(), *await rows.archived()]})
        total = 0
        for workspace_id in ids:
            total += await EmailMessages(self._scope.within(workspace_id)).blank_expired(now)
        return total


__all__ = ["AllEmail", "EmailMessages", "MailboxRow", "Mailboxes", "start_in"]
