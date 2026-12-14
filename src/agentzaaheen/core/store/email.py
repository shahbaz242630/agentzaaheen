"""Connected mailboxes and the emails read from them (migrations 0039, 0041, 0047, 0048, 0054; ADR-045 E1-E2).

Each email also keeps its own Message-ID header (0048), so an approved reply can thread (ADR-SEC-002).

Each email keeps the name its sender gave in From (0054), so a reply greets them by it and the leak check lets
that name, and only that one, through in a reply to them (Chairman, 9 Dec 2026). It is ``customer-pii`` and
lives exactly as long as the body: blanked with it after 30 days, never back.

Each email keeps its Reply-To beside its sender (0047): the first address and a flag when it named several
or none readable. Like the sender, it is never blanked (only the body is) and goes with the workspace.

Outlook (E2) uses the same tables: its Graph ids are longer and its delta reads go on from a state token kept
in ``sync_cursor`` (0041); Microsoft rotates its refresh tokens, and :meth:`Mailboxes.rotate_token` swaps the
new one in.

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
- :meth:`Mailboxes.addresses` and :meth:`EmailMessages.senders` give the server's clean-up of the
  customer-name list (``tools.name_prints_clean``, 14 Dec 2026) who wrote the kept emails: each From,
  its name and its list headers, never a subject or a body.
- :class:`AllEmail` is the tenant-wide job: the blanking, one workspace at a
  time behind each wall, archived workspaces included (their emails stay until
  the workspace is deleted, their bodies do not).

Log lines name only the kind of record (``core.store.db``), never an address, a
subject or a body.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from uuid import uuid4

import asyncpg

from agentzaaheen.core.sdk.email import SYNC_CURSOR, MailMessage
from agentzaaheen.core.store.audit import append_in
from agentzaaheen.core.store.connections import AuditBuild, check_code, check_connector
from agentzaaheen.core.store.db import Connection, Scoped, require_aware, written
from agentzaaheen.core.store.errors import StoreError, StoreErrorCode
from agentzaaheen.core.store.sealed import SealedRow
from agentzaaheen.core.store.workspaces import WorkspaceRows

_HISTORY = re.compile(r"^[0-9]{1,20}$")
_CURSOR = re.compile(SYNC_CURSOR)
MAX_BATCH = 200


@dataclass(frozen=True)
class SenderRow:
    """Who wrote a kept email: its From, the name given (``customer-pii``, not in repr), its list headers."""

    sender: str
    sender_name: str = field(repr=False)
    auto_submitted: str | None
    list_id: str | None
    precedence: str | None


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
    sync_cursor: str | None = None  # Graph's delta state token (Outlook, migration 0041); None for Gmail


_MAILBOX = """
SELECT connector, address, since, history_id, last_poll_at, last_poll_code, refresh_failures, sync_cursor
FROM agentzaaheen.email_mailboxes WHERE tenant_id = $1 AND project_id = $2 AND connector = $3
"""
# Connecting (again) starts the mailbox afresh: read from now on, from this history id (or no delta token).
_START = """
INSERT INTO agentzaaheen.email_mailboxes AS m (tenant_id, project_id, connector, address, since, history_id)
VALUES ($1, $2, $3, $4, $5, $6)
ON CONFLICT (tenant_id, project_id, connector) DO UPDATE SET address = EXCLUDED.address,
    since = EXCLUDED.since, history_id = EXCLUDED.history_id, sync_cursor = NULL, last_poll_at = NULL,
    last_poll_code = NULL, refresh_failures = 0, updated_at = now()
"""
_POLLED = """
UPDATE agentzaaheen.email_mailboxes SET history_id = COALESCE($4, history_id),
    sync_cursor = COALESCE($7, sync_cursor), last_poll_at = $5, last_poll_code = $6, updated_at = now()
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3
RETURNING connector
"""
# Microsoft rotates refresh tokens (E2): the new ciphertext replaces the old in its slot, in one statement.
# Only a slot that is still there, of a connection that is still live: a disconnect that deleted it wins, and
# a rotation never brings a deleted token back.
_ROTATE = """
UPDATE agentzaaheen.sealed_secrets AS s SET format_version = $6, master_key_id = $7, wrapped_dek = $8,
    ciphertext = $9, expires_at = $10, access = $11, updated_at = now()
WHERE s.tenant_id = $1 AND s.project_id = $2 AND s.connector = $3 AND s.name = $4 AND s.environment = $5
    AND EXISTS (SELECT 1 FROM agentzaaheen.workspace_connectors AS c WHERE c.tenant_id = $1
        AND c.project_id = $2 AND c.connector = $3 AND c.status = 'live')
RETURNING s.name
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
    attachments, spf, dkim, dmarc, auto_submitted, list_id, precedence, reply_to, reply_to_flag,
    internet_message_id, sender_name)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22,
    $23, $24)
ON CONFLICT (tenant_id, project_id, connector, provider_message_id) DO NOTHING
RETURNING id
"""
_COUNT_SINCE = """
SELECT count(*) FROM agentzaaheen.email_messages
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 AND fetched_at >= $4
"""
_ADDRESSES = "SELECT address FROM agentzaaheen.email_mailboxes WHERE tenant_id = $1 AND project_id = $2"
_SENDERS = """
SELECT DISTINCT sender, sender_name, auto_submitted, list_id, precedence FROM agentzaaheen.email_messages
WHERE tenant_id = $1 AND project_id = $2 AND sender_name IS NOT NULL
"""
_BLANK = """
UPDATE agentzaaheen.email_messages SET body = NULL, sender_name = NULL, body_blanked_at = $3
WHERE tenant_id = $1 AND project_id = $2 AND body IS NOT NULL AND body_expires_at <= $3
"""


def _history(history_id: str | None) -> str | None:
    if history_id is not None and not _HISTORY.fullmatch(history_id):
        raise ValueError("a history id is a number of at most 20 digits")
    return history_id


def _cursor(cursor: str | None) -> str | None:
    if cursor is not None and not _CURSOR.fullmatch(cursor):
        raise ValueError("a sync cursor is 'skip:' or 'delta:' and a plain state token")
    return cursor


def _kept_name(name: str | None) -> str | None:
    """The sender's name as kept: ``None`` for none, an empty one or one holding an address (0054's floor)."""
    return name if name and "@" not in name else None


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

    async def addresses(self) -> frozenset[str]:
        """The addresses of every mailbox connected here (our own addresses)."""
        async with self._scope.connection() as conn:
            records = await conn.fetch(_ADDRESSES, *self._key)
        return frozenset(record["address"] for record in records)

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

    async def rotate_token(self, connector: str, sealed: SealedRow) -> bool:
        """Put a rotated refresh token in place of the old one and restart the refused count: one transaction.

        Only into a slot that is still there of a live connection (never one a disconnect deleted). False, and
        nothing written, otherwise. ``sealed`` must be this connector's slot in this workspace.
        """
        slot = sealed.slot
        name = check_connector(connector)
        if (slot.tenant_id, slot.project_id) != self._key or slot.connector != name:
            raise StoreError(StoreErrorCode.DENIED, "a key slot of another workspace or connector")
        values = (sealed.format_version, sealed.master_key_id, sealed.wrapped_dek, sealed.ciphertext,
                  sealed.expires_at, sealed.access)  # fmt: skip
        async with self._scope.write("a mailbox's rotated token") as conn:
            if not written(await conn.fetchval(_ROTATE, *slot.params(), *values)):
                return False
            await conn.fetchval(_REFRESHED, *self._key, name)
        return True

    async def polled(self, connector: str, code: str, *, at: datetime) -> bool:
        """Write down a poll that read nothing new (or failed): how it ended. False if no mailbox."""
        require_aware(at)
        async with self._scope.write("a mailbox's poll") as conn:
            return written(await conn.fetchval(_POLLED, *self._key, check_connector(connector), None, at,
                                               check_code(code), None))  # fmt: skip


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
        cursor: str | None = None,
    ) -> int:
        """Add the emails a poll read, move the history id and audit, in one transaction; how many were new.

        A message already kept is left as it is. ``audit`` (the poll's counts) is written only when given.
        ``cursor`` is where a Graph delta read goes on from (Outlook), kept like the history id.
        """
        require_aware(at)
        if len(messages) > MAX_BATCH:
            raise ValueError(f"a poll saves at most {MAX_BATCH} emails")
        name = check_connector(connector)
        values = (_history(history_id), at, check_code(code), _cursor(cursor))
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
            message.reply_to,
            message.reply_to_flag,
            message.internet_message_id,
            _kept_name(message.sender_name),  # blanked with the body (0054)
        )

    async def read_since(self, connector: str, since: datetime) -> int:
        """How many emails of ``connector`` were read at or after ``since`` (a count, never what)."""
        require_aware(since)
        async with self._scope.connection() as conn:
            return int(await conn.fetchval(_COUNT_SINCE, *self._key, check_connector(connector), since))

    async def senders(self) -> list[SenderRow]:
        """Who wrote the emails kept here that still hold a sender's name (each distinct From once)."""
        async with self._scope.connection() as conn:
            records = await conn.fetch(_SENDERS, *self._key)
        return [SenderRow(**dict(record)) for record in records]

    async def blank_expired(self, now: datetime) -> int:
        """Blank every body here whose 30 days are up, and the sender's name with it; how many."""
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

    async def addresses(self) -> frozenset[str]:
        """Every connected mailbox's address in every workspace, archived ones too (all our own addresses)."""
        rows = WorkspaceRows(self._scope)
        ids = sorted({w.workspace_id for w in [*await rows.workspaces(), *await rows.archived()]})
        found: set[str] = set()
        for workspace_id in ids:
            found |= await Mailboxes(self._scope.within(workspace_id)).addresses()
        return frozenset(found)


__all__ = ["AllEmail", "EmailMessages", "MailboxRow", "Mailboxes", "SenderRow", "start_in"]
