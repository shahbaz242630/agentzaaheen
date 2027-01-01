"""Connected mailboxes and the emails read from them (migrations 0039, 0041, 0047, 0048, 0054; ADR-045 E1-E2).

Each email also keeps its own Message-ID header (0048), so an approved reply can thread (ADR-SEC-002).

Each email keeps the name its sender gave in From (0054), so a reply greets them by it and the leak check lets
that name, and only that one, through in a reply to them (Chairman, 9 Dec 2026). It is ``customer-pii`` and
lives exactly as long as the body: blanked with it after 30 days, never back.

**Shared mailboxes (0063, ADR-SEC-020).** A mailbox row remembers whether its connection asked for the
shared-mailbox permission (``shared_read``). Its owner may list up to :data:`MAX_SHARED_MAILBOXES` shared
mailboxes (:meth:`Mailboxes.add_shared`, :meth:`Mailboxes.remove_shared`, each with its audit entry in the
same transaction); each is read like the mailbox itself with its own delta cursor
(:meth:`EmailMessages.save_shared_poll`), and each email records which one it came from (``mailbox``; ``None``
for the connected mailbox). Connecting again starts afresh: the list is emptied with the mailbox's restart, so
a new sign-in proves each one again. Their addresses are the team's own (:meth:`Mailboxes.addresses`).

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
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import uuid4

import asyncpg

from agentzaaheen.core.sdk.email import (
    MAX_SHARED_MAILBOXES,
    SYNC_CURSOR,
    MailMessage,
    mailbox_name,
    shared_mailbox_address,
)
from agentzaaheen.core.store.audit import append_in
from agentzaaheen.core.store.connections import AuditBuild, check_actor, check_code, check_connector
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
    shared_read: bool = False  # the connection asked for the shared-mailbox permission (0063, ADR-SEC-020)


@dataclass(frozen=True)
class SharedMailboxRow:
    """One shared mailbox an owner listed on a connection (0063): the team's own address, its read state."""

    connector: str
    address: str
    since: datetime
    sync_cursor: str | None
    last_poll_at: datetime | None
    last_poll_code: str | None
    added_by: str
    added_at: datetime
    # Its own display name from Microsoft Graph (0070), cleaned; None: not known (the address alone).
    display_name: str | None = None


type SharedAdded = Literal["added", "already", "too_many", "not_opted_in"]

_MAILBOX = """
SELECT connector, address, since, history_id, last_poll_at, last_poll_code, refresh_failures, sync_cursor,
    shared_read
FROM agentzaaheen.email_mailboxes WHERE tenant_id = $1 AND project_id = $2 AND connector = $3
"""
_POLLS = """
SELECT connector, last_poll_at, last_poll_code FROM agentzaaheen.email_mailboxes
WHERE tenant_id = $1 AND project_id = $2
"""
# Connecting (again) starts the mailbox afresh: read from now on, from this history id (or no delta token),
# and with the permission set this sign-in asked for.
_START = """
INSERT INTO agentzaaheen.email_mailboxes AS m (tenant_id, project_id, connector, address, since, history_id,
    shared_read)
VALUES ($1, $2, $3, $4, $5, $6, $7)
ON CONFLICT (tenant_id, project_id, connector) DO UPDATE SET address = EXCLUDED.address,
    since = EXCLUDED.since, history_id = EXCLUDED.history_id, sync_cursor = NULL, last_poll_at = NULL,
    last_poll_code = NULL, refresh_failures = 0, shared_read = EXCLUDED.shared_read, updated_at = now()
"""
# ...and its shared mailboxes are forgotten: a new sign-in proves each one again (ADR-SEC-020).
_SHARED_FORGET = """
DELETE FROM agentzaaheen.email_shared_mailboxes WHERE tenant_id = $1 AND project_id = $2 AND connector = $3
"""
_SHARED_LIST = """
SELECT connector, address, since, sync_cursor, last_poll_at, last_poll_code, added_by, added_at, display_name
FROM agentzaaheen.email_shared_mailboxes WHERE tenant_id = $1 AND project_id = $2 AND connector = $3
ORDER BY added_at, address
"""
# The mailbox row, locked while one is added: two adds at once never pass the cap together.
_SHARED_OWNER = """
SELECT shared_read FROM agentzaaheen.email_mailboxes
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3
FOR UPDATE
"""
_SHARED_COUNT = """
SELECT count(*) FROM agentzaaheen.email_shared_mailboxes WHERE tenant_id = $1 AND project_id = $2
    AND connector = $3
"""
_SHARED_ADD = """
INSERT INTO agentzaaheen.email_shared_mailboxes (tenant_id, project_id, connector, address, since, added_by,
    added_at, display_name)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
ON CONFLICT (tenant_id, project_id, connector, address) DO NOTHING
RETURNING address
"""
_SHARED_REMOVE = """
DELETE FROM agentzaaheen.email_shared_mailboxes WHERE tenant_id = $1 AND project_id = $2 AND connector = $3
    AND address = $4
RETURNING address
"""
# A display name read later, for one listed before it was known (0070): only ever filled in, never changed.
_SHARED_NAMED = """
UPDATE agentzaaheen.email_shared_mailboxes SET display_name = $5
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 AND address = $4 AND display_name IS NULL
RETURNING address
"""
_SHARED_POLLED = """
UPDATE agentzaaheen.email_shared_mailboxes SET sync_cursor = COALESCE($7, sync_cursor), last_poll_at = $5,
    last_poll_code = $6
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 AND address = $4
RETURNING address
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
    internet_message_id, sender_name, mailbox)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22,
    $23, $24, $25)
ON CONFLICT (tenant_id, project_id, connector, provider_message_id) DO NOTHING
RETURNING id
"""
_COUNT_SINCE = """
SELECT count(*) FROM agentzaaheen.email_messages
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 AND fetched_at >= $4
"""
# Our own addresses here: every connected mailbox's, and every shared mailbox listed on one (ADR-SEC-020).
_ADDRESSES = """
SELECT address FROM agentzaaheen.email_mailboxes WHERE tenant_id = $1 AND project_id = $2
UNION
SELECT address FROM agentzaaheen.email_shared_mailboxes WHERE tenant_id = $1 AND project_id = $2
"""
_CONNECTOR_ADDRESSES = """
SELECT address FROM agentzaaheen.email_mailboxes WHERE tenant_id = $1 AND project_id = $2 AND connector = $3
UNION
SELECT address FROM agentzaaheen.email_shared_mailboxes WHERE tenant_id = $1 AND project_id = $2
    AND connector = $3
"""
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


def check_mailbox_name(name: str) -> str:
    """A shared mailbox's display name exactly as kept (cleaned, one line); ``ValueError`` otherwise."""
    if mailbox_name(name) != name:
        raise ValueError("a shared mailbox's display name is one clean line of at most 200 characters")
    return name


def check_shared(address: str) -> str:
    """A shared mailbox's address exactly as kept (strict, lowercase); ``ValueError`` otherwise."""
    if shared_mailbox_address(address) != address:
        raise ValueError("a shared mailbox's address is one plain lowercase address")
    return address


async def start_in(  # noqa: PLR0913  # where, which mailbox, where reading starts, the permission set
    conn: Connection,
    scope: Scoped,
    connector: str,
    *,
    address: str,
    since: datetime,
    history_id: str | None,
    shared_read: bool = False,
) -> None:
    """Start (or start again) a mailbox inside a transaction the caller holds (with its connection).

    ``shared_read``: the sign-in asked for the shared-mailbox permission too (ADR-SEC-020). Its shared
    mailboxes listed before are forgotten either way: a new sign-in proves each one again.
    """
    require_aware(since)
    key = (scope.tenant_id, scope.require_workspace())
    name = check_connector(connector)
    await conn.execute(_START, *key, name, address, since, _history(history_id), shared_read)
    await conn.execute(_SHARED_FORGET, *key, name)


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

    async def polls(self) -> dict[str, tuple[datetime | None, str | None]]:
        """When each mailbox here was last asked for new mail, and how that ended, by its connector."""
        async with self._scope.connection() as conn:
            records = await conn.fetch(_POLLS, *self._key)
        return {r["connector"]: (r["last_poll_at"], r["last_poll_code"]) for r in records}

    async def addresses(self) -> frozenset[str]:
        """The addresses of every mailbox connected here and every shared one listed (our own addresses)."""
        async with self._scope.connection() as conn:
            records = await conn.fetch(_ADDRESSES, *self._key)
        return frozenset(record["address"] for record in records)

    async def addresses_of(self, connector: str) -> frozenset[str]:
        """One connection's own addresses: its mailbox's and its shared mailboxes' (ADR-SEC-020)."""
        async with self._scope.connection() as conn:
            records = await conn.fetch(_CONNECTOR_ADDRESSES, *self._key, check_connector(connector))
        return frozenset(record["address"] for record in records)

    async def shared(self, connector: str) -> list[SharedMailboxRow]:
        """The shared mailboxes listed on ``connector`` here, the first added first."""
        async with self._scope.connection() as conn:
            records = await conn.fetch(_SHARED_LIST, *self._key, check_connector(connector))
        return [SharedMailboxRow(**dict(record)) for record in records]

    async def add_shared(  # noqa: PLR0913  # which, what, who, when, its audit and its name
        self,
        connector: str,
        address: str,
        *,
        by: str,
        at: datetime,
        audit: Callable[[SharedAdded], AuditBuild],
        name: str | None = None,
    ) -> SharedAdded:
        """List one shared mailbox on ``connector`` and audit how it went, in one transaction.

        The mailbox row is locked first, so two adds at once never pass the cap together.

        ``not_opted_in`` when the connection did not ask for the shared-mailbox permission (or has no
        mailbox), ``too_many`` at :data:`MAX_SHARED_MAILBOXES`, ``already`` when it is listed; only ``added``
        writes a row. Its mail is read from ``at`` on. ``name``: its display name from Microsoft (0070), if
        one was read.
        """
        require_aware(at)
        shown = None if name is None else check_mailbox_name(name)
        connection, kept = check_connector(connector), check_shared(address)
        async with self._scope.write("a shared mailbox added") as conn:
            opted = await conn.fetchval(_SHARED_OWNER, *self._key, connection)
            verdict: SharedAdded
            if opted is not True:
                verdict = "not_opted_in"
            elif int(await conn.fetchval(_SHARED_COUNT, *self._key, connection)) >= MAX_SHARED_MAILBOXES:
                verdict = "too_many"
            elif written(
                await conn.fetchval(_SHARED_ADD, *self._key, connection, kept, at, check_actor(by), at, shown)
            ):
                verdict = "added"
            else:
                verdict = "already"
            await append_in(conn, self._key[0], audit(verdict))
        return verdict

    async def remove_shared(
        self, connector: str, address: str, *, audit: Callable[[bool], AuditBuild]
    ) -> bool:
        """Stop reading one shared mailbox at once (its row deleted) and audit it, in one transaction.

        False (and audited so) if it was not listed. Its emails already read stay, under the 30-day body rule.
        """
        name, kept = check_connector(connector), check_shared(address)
        async with self._scope.write("a shared mailbox removed") as conn:
            removed = written(await conn.fetchval(_SHARED_REMOVE, *self._key, name, kept))
            await append_in(conn, self._key[0], audit(removed))
        return removed

    async def shared_named(self, connector: str, address: str, name: str) -> bool:
        """Keep a listed shared mailbox's display name, if it has none yet. False if not listed (or named)."""
        values = (check_connector(connector), check_shared(address), check_mailbox_name(name))
        async with self._scope.write("a shared mailbox's name") as conn:
            return written(await conn.fetchval(_SHARED_NAMED, *self._key, *values))

    async def shared_polled(self, connector: str, address: str, code: str, *, at: datetime) -> bool:
        """Write down a shared mailbox's read that saved nothing (or failed). False if no longer listed."""
        require_aware(at)
        values = (check_connector(connector), check_shared(address), at, check_code(code), None)
        async with self._scope.write("a shared mailbox's poll") as conn:
            return written(await conn.fetchval(_SHARED_POLLED, *self._key, *values))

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

    async def save_shared_poll(  # noqa: PLR0913  # which, what was read, where to go on from, how, when, the audit
        self,
        connector: str,
        address: str,
        messages: Sequence[MailMessage],
        *,
        cursor: str,
        code: str,
        at: datetime,
        audit: AuditBuild | None,
    ) -> int | None:
        """Add the emails one shared mailbox's read gave, move its cursor and audit, in one transaction.

        ``None``, and nothing written, when the owner removed it meanwhile: a removed one is never read on.
        Each email records the shared mailbox it came from; one already kept is left as it is.
        """
        require_aware(at)
        if len(messages) > MAX_BATCH:
            raise ValueError(f"a poll saves at most {MAX_BATCH} emails")
        name, kept = check_connector(connector), check_shared(address)
        values = (at, check_code(code), _cursor(cursor))
        added = 0
        async with self._scope.write("a shared mailbox's new emails") as conn:
            if not written(await conn.fetchval(_SHARED_POLLED, *self._key, name, kept, *values)):
                return None
            for message in messages:
                added += written(await conn.fetchval(_ADD, *self._row(name, message, at, mailbox=kept)))
            if audit is not None:
                await append_in(conn, self._key[0], audit)
        return added

    def _row(
        self, connector: str, message: MailMessage, at: datetime, *, mailbox: str | None = None
    ) -> tuple[object, ...]:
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
            mailbox,  # the shared mailbox it came from (0063); None for the connected mailbox itself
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


__all__ = [
    "AllEmail",
    "EmailMessages",
    "MailboxRow",
    "Mailboxes",
    "SenderRow",
    "SharedAdded",
    "SharedMailboxRow",
    "check_mailbox_name",
    "check_shared",
    "start_in",
]
