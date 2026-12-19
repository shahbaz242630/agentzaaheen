"""Sender connections and approved email sends (migration 0048, ADR-SEC-002, ADR-045 slice E5).

Both work in the one workspace of their handle (ADR-039):

- :class:`EmailSenders`: the mailbox's **sender** connection, beside its reader (and
  whether it may reply from shared mailboxes, ``shared_send``, 0066), with its own
  OAuth app (``client_id`` and ``tenant``, 0068, ADR-SEC-002 amendment c).
  :meth:`~EmailSenders.connect` seals the sender's refresh token (``oauth_sender``)
  and its app's client secret (``oauth_sender_secret``),
  writes the row ``live`` and the audit entry in one transaction, only while the
  reader is live; :meth:`~EmailSenders.stop` moves it to ``disconnected``,
  ``failing`` or ``refused_now_writes``, deleting the token, audited, in one
  transaction (:func:`stop_sender_in` does the same inside a reader's own
  disconnect); the daily check is written down by :meth:`~EmailSenders.checked`
  and :meth:`~EmailSenders.refresh_refused`; Microsoft's rotated refresh token is
  put in place of the old one by :meth:`~EmailSenders.rotate_token`.
- :class:`EmailSends`: each approved reply, at most once. :meth:`~EmailSends.target`
  reads what a reply needs from the stored email (never from the page or the
  model). :meth:`~EmailSends.begin` is one transaction, under a lock for the
  workspace: the caps (50 a day here, 3 a day to one recipient, one in flight per
  thread) are counted, the proposal moves proposed -> approved (only if still
  proposed and it passed the leak check), the send row is written ``approved`` and
  moved to ``sending`` (the per-action lock), and ``email.send_approved`` is
  audited. :meth:`~EmailSends.finish` and :meth:`~EmailSends.settle` move it on,
  with the proposal's own end and the audit entry, in one transaction each.

No address is kept here beyond the sender's own mailbox: the recipient is a
SHA-256, the content a SHA-256. Log lines name only the kind of record.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

import asyncpg

from agentzaaheen.core.sdk.email_send import (
    DAY,
    RECIPIENT_DAILY_CAP,
    WORKSPACE_DAILY_CAP,
    Reached,
    SendAnswer,
)
from agentzaaheen.core.store.audit import append_in
from agentzaaheen.core.store.connections import AuditBuild, check_actor, check_code, check_connector
from agentzaaheen.core.store.db import Connection, Scoped, require_aware, written
from agentzaaheen.core.store.errors import StoreError, StoreErrorCode
from agentzaaheen.core.store.sealed import SealedRow, SlotKey, delete_in, put_in

SenderStatus = Literal["live", "failing", "refused_now_writes", "disconnected"]
SENDER_STATUSES: frozenset[str] = frozenset({"live", "failing", "refused_now_writes", "disconnected"})
SENDER_OK = "email.sender_ok"
MAX_SENDS_LISTED = 50
_HASH = re.compile(r"^[0-9a-f]{64}$")
_THREAD = re.compile(r"^[A-Za-z0-9_-]{1,255}={0,2}$")
_OUTCOME = re.compile(r"^[a-z_]{1,32}\.[a-z_]{1,32}$")
_REF = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

BeginVerdict = Literal["begun", "already_decided", "workspace_cap", "recipient_cap", "thread_busy"]


@dataclass(frozen=True)
class SenderRow:
    """A mailbox's sender connection: its proven address (the mailbox's own) and how it stands."""

    connector: str
    address: str
    status: SenderStatus
    connected_by: str
    connected_at: datetime
    changed_by: str
    changed_at: datetime
    last_check_at: datetime | None
    last_check_code: str | None
    refresh_failures: int
    # It asked for Mail.Send.Shared too: "Also reply from shared mailboxes" (0066, ADR-SEC-002 amendment b).
    shared_send: bool = False
    # Its own OAuth app (0068, ADR-SEC-002 amendment c): None on a sender added before, which used the
    # reader's app and must be added again.
    client_id: str | None = None
    tenant: str | None = None  # the Microsoft directory of the sender's app (None for Google)


@dataclass(frozen=True)
class ReplyTarget:
    """What a reply needs from the stored email it answers: read by code, ``customer-pii``, never logged."""

    id: UUID
    connector: str
    message_ref: str  # the provider's id of the email
    thread_ref: str  # the provider's thread
    internet_message_id: str | None
    sender: str
    subject: str
    received_at: datetime
    mail_class: str | None  # L0-L4 from triage (None: not classified yet)
    sender_name: str | None = None  # the name the sender gave (0054): the leak check lets it through to them
    mailbox: str | None = None  # the shared mailbox it came to (0063); None: the connected mailbox itself

    def __repr__(self) -> str:  # never an address, a name or a subject
        return f"ReplyTarget(id={self.id}, connector={self.connector!r}, class={self.mail_class!r})"

    __str__ = __repr__


@dataclass(frozen=True)
class SendRow:
    """One send as the drafts page shows it: references, state and codes; never an address or a word."""

    action_id: UUID
    connector: str
    email_id: UUID
    thread_ref: str
    content_hash: str
    approved_by: UUID
    approved_at: datetime
    state: str
    sending_at: datetime | None
    finished_at: datetime | None
    reached: str | None
    code: str | None
    provider_ref: str | None


@dataclass(frozen=True)
class NewSend:
    """An approval about to begin: who, what, when; ``recipient_hash`` and ``content_hash`` are SHA-256s."""

    action_id: UUID
    connector: str
    email_id: UUID
    thread_ref: str
    recipient_hash: str
    content_hash: str
    approved_by: UUID
    approved_at: datetime

    def __post_init__(self) -> None:
        check_connector(self.connector)
        if not _HASH.fullmatch(self.recipient_hash) or not _HASH.fullmatch(self.content_hash):
            raise ValueError("the recipient and content are kept as SHA-256 hashes only")
        if not _THREAD.fullmatch(self.thread_ref):
            raise ValueError("a thread ref is one plain provider id")
        require_aware(self.approved_at)


_SENDER_COLUMNS = """
SELECT connector, address, status, connected_by, connected_at, changed_by, changed_at, last_check_at,
    last_check_code, refresh_failures, shared_send, client_id, tenant
FROM agentzaaheen.email_senders WHERE tenant_id = $1 AND project_id = $2
"""
_SENDER = _SENDER_COLUMNS + " AND connector = $3"
_READER_LIVE = """
SELECT 1 FROM agentzaaheen.workspace_connectors
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 AND status = 'live'
"""
_CONNECT_SENDER = """
INSERT INTO agentzaaheen.email_senders AS s (tenant_id, project_id, connector, address, status, connected_by,
    connected_at, changed_by, changed_at, last_check_at, last_check_code, shared_send, client_id, tenant)
VALUES ($1, $2, $3, $4, 'live', $5, $6, $5, $6, $6, $7, $8, $9, $10)
ON CONFLICT (tenant_id, project_id, connector) DO UPDATE SET address = EXCLUDED.address, status = 'live',
    connected_by = EXCLUDED.connected_by, connected_at = EXCLUDED.connected_at,
    changed_by = EXCLUDED.changed_by, changed_at = EXCLUDED.changed_at,
    last_check_at = EXCLUDED.last_check_at, last_check_code = EXCLUDED.last_check_code, refresh_failures = 0,
    shared_send = EXCLUDED.shared_send, client_id = EXCLUDED.client_id, tenant = EXCLUDED.tenant
RETURNING connector
"""
# Stopping: disconnect from any state; the checks stop only a live (or failing) sender.
_STOP_SENDER = """
UPDATE agentzaaheen.email_senders SET status = $4, changed_by = $5, changed_at = $6,
    last_check_at = $6, last_check_code = $7
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 AND status <> $4
    AND ($4 = 'disconnected' OR status IN ('live', 'failing'))
RETURNING connector
"""
_CHECKED = """
UPDATE agentzaaheen.email_senders SET last_check_at = $4, last_check_code = $5, refresh_failures = 0
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 AND status = 'live'
RETURNING connector
"""
_REFUSED = """
UPDATE agentzaaheen.email_senders SET refresh_failures = refresh_failures + 1, last_check_at = $4,
    last_check_code = $5
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 AND status = 'live'
RETURNING refresh_failures
"""
# Microsoft rotates refresh tokens: only into a slot that is still there, of a sender that is still live.
_ROTATE = """
UPDATE agentzaaheen.sealed_secrets AS s SET format_version = $6, master_key_id = $7, wrapped_dek = $8,
    ciphertext = $9, expires_at = $10, access = $11, updated_at = now()
WHERE s.tenant_id = $1 AND s.project_id = $2 AND s.connector = $3 AND s.name = $4 AND s.environment = $5
    AND EXISTS (SELECT 1 FROM agentzaaheen.email_senders AS e WHERE e.tenant_id = $1
        AND e.project_id = $2 AND e.connector = $3 AND e.status = 'live')
RETURNING s.name
"""
_SENDER_REFRESHED = """
UPDATE agentzaaheen.email_senders SET refresh_failures = 0
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 AND refresh_failures <> 0
RETURNING connector
"""

_TARGET = """
SELECT m.id, m.connector, m.provider_message_id AS message_ref, m.provider_thread_id AS thread_ref,
    m.internet_message_id, m.sender, m.subject, m.received_at, c.class AS mail_class, m.sender_name, m.mailbox
FROM agentzaaheen.email_messages AS m
LEFT JOIN agentzaaheen.email_classifications AS c
    ON c.tenant_id = m.tenant_id AND c.project_id = m.project_id AND c.message_id = m.id
WHERE m.tenant_id = $1 AND m.project_id = $2 AND m.id = $3
"""
_LOCK = "SELECT pg_advisory_xact_lock(hashtext('email-send:' || $1::text || ':' || $2::text))"
_COUNTS = """
SELECT
    count(*) FILTER (WHERE approved_at > $3 AND state <> 'failed') AS today,
    count(*) FILTER (WHERE approved_at > $3 AND state <> 'failed' AND recipient_hash = $4) AS to_recipient,
    count(*) FILTER (WHERE connector = $5 AND thread_ref = $6 AND state IN ('approved', 'sending', 'maybe'))
        AS in_flight
FROM agentzaaheen.email_sends WHERE tenant_id = $1 AND project_id = $2
"""
_APPROVE = """
UPDATE agentzaaheen.actions SET status = 'approved', approved_by = $4, approved_at = $5
WHERE tenant_id = $1 AND project_id = $2 AND id = $3 AND status = 'proposed' AND leak_check_passed
RETURNING id
"""
_INSERT_SEND = """
INSERT INTO agentzaaheen.email_sends (tenant_id, project_id, action_id, connector, email_id, thread_ref,
    recipient_hash, content_hash, approved_by, approved_at, state)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, 'approved')
"""
_MARK_SENDING = """
UPDATE agentzaaheen.email_sends SET state = 'sending', sending_at = $4
WHERE tenant_id = $1 AND project_id = $2 AND action_id = $3 AND state = 'approved'
RETURNING action_id
"""
_MOVE = """
UPDATE agentzaaheen.email_sends SET state = $4, reached = $5, code = $6, provider_ref = $7,
    finished_at = CASE WHEN $4 IN ('sent', 'failed') THEN $8::timestamptz END
WHERE tenant_id = $1 AND project_id = $2 AND action_id = $3 AND state = ANY($9::text[])
RETURNING action_id
"""
_FINISH_ACTION = """
UPDATE agentzaaheen.actions SET status = $4, finished_at = $5, outcome = $6
WHERE tenant_id = $1 AND project_id = $2 AND id = $3 AND status = 'approved'
RETURNING id
"""
_SEND_COLUMNS = """
SELECT action_id, connector, email_id, thread_ref, content_hash, approved_by, approved_at, state, sending_at,
    finished_at, reached, code, provider_ref
FROM agentzaaheen.email_sends WHERE tenant_id = $1 AND project_id = $2
"""
_RECENT = _SEND_COLUMNS + " ORDER BY approved_at DESC LIMIT $3"
_ONE_SEND = _SEND_COLUMNS + " AND action_id = $3"
# Sends the reader settles: maybe ones, and sending ones left behind by a stop (started before $4).
_UNSETTLED = (
    _SEND_COLUMNS
    + " AND connector = $3 AND (state = 'maybe' OR (state = 'sending' AND sending_at < $4))"
    + " ORDER BY approved_at LIMIT 20"
)


def _sender(record: asyncpg.Record) -> SenderRow:
    return SenderRow(**dict(record))


def _send(record: asyncpg.Record) -> SendRow:
    return SendRow(**dict(record))


def _check_status(status: str) -> SenderStatus:
    if status not in SENDER_STATUSES:
        raise ValueError(f"a sender's status is one of {sorted(SENDER_STATUSES)}")
    return status  # type: ignore[return-value]  # checked just above


def _slot_here(key: tuple[UUID, UUID], connector: str, slot: SlotKey) -> None:
    if (slot.tenant_id, slot.project_id) != key or slot.connector != connector:
        raise StoreError(StoreErrorCode.DENIED, "a key slot of another workspace or connector")


async def stop_sender_in(  # noqa: PLR0913  # where, which, its new status, who, when, why
    conn: Connection,
    scope: Scoped,
    connector: str,
    status: SenderStatus,
    *,
    by: str,
    at: datetime,
    code: str,
) -> bool:
    """Stop a sender inside a transaction the caller holds (a reader disconnecting). False if none moved."""
    require_aware(at)
    key = (scope.tenant_id, scope.require_workspace())
    values = (check_connector(connector), _check_status(status), check_actor(by), at, check_code(code))
    return written(await conn.fetchval(_STOP_SENDER, *key, *values))


class EmailSenders:
    """The sender connections of the one workspace of its handle (ADR-039)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def get(self, connector: str) -> SenderRow | None:
        """The sender of ``connector`` here, or None (never connected)."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_SENDER, *self._key, check_connector(connector))
        return None if record is None else _sender(record)

    async def listed(self) -> list[SenderRow]:
        """Every sender here (any status)."""
        async with self._scope.connection() as conn:
            records = await conn.fetch(_SENDER_COLUMNS + " ORDER BY connector", *self._key)
        return [_sender(r) for r in records]

    async def connect(  # noqa: PLR0913  # what, the proven address, its sealed keys, its app, who, when, the audit
        self,
        connector: str,
        *,
        address: str,
        sealed: SealedRow,
        client_id: str,
        by: str,
        at: datetime,
        audit: AuditBuild,
        more_keys: Sequence[SealedRow] = (),
        tenant: str | None = None,
        shared_send: bool = False,
    ) -> bool:
        """Seal the token (and ``more_keys``), write the sender ``live``, audit: all or none.

        False if the reader is not live. ``client_id`` and ``tenant``: the sender's own OAuth app (ADR-SEC-002
        amendment c); its client secret is one of ``more_keys``. ``shared_send``: the grant was proven to hold
        ``Mail.Send.Shared`` too (ADR-SEC-002 amendment b).
        """
        require_aware(at)
        name = check_connector(connector)
        for row in (sealed, *more_keys):
            _slot_here(self._key, name, row.slot)
        async with self._scope.write("a mailbox's sender connection") as conn:
            if await conn.fetchval(_READER_LIVE, *self._key, name) is None:
                return False
            for row in (sealed, *more_keys):
                await put_in(conn, row)
            await conn.fetchval(
                _CONNECT_SENDER, *self._key, name, address, check_actor(by), at, SENDER_OK, shared_send,
                client_id, tenant,
            )  # fmt: skip
            await append_in(conn, self._key[0], audit)
        return True

    async def stop(  # noqa: PLR0913  # what, its new status, its token, who, when, why, the audit
        self,
        connector: str,
        status: SenderStatus,
        *,
        slot: SlotKey | None,
        by: str,
        at: datetime,
        code: str,
        audit: AuditBuild,
        more_slots: Sequence[SlotKey] = (),
    ) -> bool:
        """Move the sender to ``status``, delete its token (``slot``, ``more_slots``) and audit: all or none.

        False (nothing written) if there is no such sender, it is already there, or a check may not stop it.
        """
        name = check_connector(connector)
        slots = (*(() if slot is None else (slot,)), *more_slots)
        for each in slots:
            _slot_here(self._key, name, each)
        async with self._scope.write("a mailbox's sender stopped") as conn:
            if not await stop_sender_in(conn, self._scope, name, status, by=by, at=at, code=code):
                return False
            for each in slots:
                await delete_in(conn, each)
            await append_in(conn, self._key[0], audit)
        return True

    async def checked(self, connector: str, code: str, *, at: datetime) -> bool:
        """The daily check passed (or wrote down a code): when, and refused refreshes start again."""
        require_aware(at)
        async with self._scope.write("a sender's daily check") as conn:
            return written(
                await conn.fetchval(_CHECKED, *self._key, check_connector(connector), at, check_code(code))
            )

    async def refresh_refused(self, connector: str, code: str, *, at: datetime) -> int:
        """Count one more refused refresh of a live sender; how many now (0 if none moved)."""
        require_aware(at)
        async with self._scope.write("a sender's refused refresh") as conn:
            count = await conn.fetchval(
                _REFUSED, *self._key, check_connector(connector), at, check_code(code)
            )
        return int(count or 0)

    async def rotate_token(self, connector: str, sealed: SealedRow) -> bool:
        """Put a rotated refresh token in place of the old one (only for a live sender); False if not kept."""
        name = check_connector(connector)
        slot = sealed.slot
        _slot_here(self._key, name, slot)
        values = (sealed.format_version, sealed.master_key_id, sealed.wrapped_dek, sealed.ciphertext,
                  sealed.expires_at, sealed.access)  # fmt: skip
        async with self._scope.write("a sender's rotated token") as conn:
            if not written(await conn.fetchval(_ROTATE, *slot.params(), *values)):
                return False
            await conn.fetchval(_SENDER_REFRESHED, *self._key, name)
        return True


class EmailSends:
    """The approved email replies of the one workspace of its handle (ADR-039): each sent at most once."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def target(self, email_id: UUID) -> ReplyTarget | None:
        """What a reply to this stored email needs, read here (never from a page), or None."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_TARGET, *self._key, email_id)
        return None if record is None else ReplyTarget(**dict(record))

    async def counts(
        self, connector: str, thread_ref: str, recipient_hash: str, now: datetime
    ) -> tuple[int, int, int]:
        """Sends here in the last day, to this recipient in the last day, and in flight on this thread."""
        require_aware(now)
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(
                _COUNTS, *self._key, now - DAY, recipient_hash, connector, thread_ref
            )
        return (0, 0, 0) if record is None else (int(record[0]), int(record[1]), int(record[2]))

    async def begin(self, new: NewSend, *, audit: AuditBuild) -> BeginVerdict:
        """Caps, approval, the send row (approved, then sending) and its audit: one transaction or nothing."""
        key = self._key
        async with self._scope.write("an email send approved") as conn:
            await conn.execute(_LOCK, str(key[0]), str(key[1]))
            record = await conn.fetchrow(
                _COUNTS, *key, new.approved_at - DAY, new.recipient_hash, new.connector, new.thread_ref
            )
            today, to_recipient, in_flight = (0, 0, 0) if record is None else tuple(int(v) for v in record)
            if in_flight:
                return "thread_busy"
            if today >= WORKSPACE_DAILY_CAP:
                return "workspace_cap"
            if to_recipient >= RECIPIENT_DAILY_CAP:
                return "recipient_cap"
            if not written(
                await conn.fetchval(_APPROVE, *key, new.action_id, new.approved_by, new.approved_at)
            ):
                return "already_decided"
            await conn.execute(
                _INSERT_SEND, *key, new.action_id, new.connector, new.email_id, new.thread_ref,
                new.recipient_hash, new.content_hash, new.approved_by, new.approved_at,
            )  # fmt: skip
            started = await conn.fetchval(_MARK_SENDING, *key, new.action_id, new.approved_at)
            if not written(started):  # pragma: no cover  # the row was written just above, in this one
                raise StoreError(StoreErrorCode.CONFLICT, "a new send did not start")
            await append_in(conn, key[0], audit)
        return "begun"

    async def finish(self, action_id: UUID, answer: SendAnswer, *, at: datetime, audit: AuditBuild) -> bool:
        """A send's end: sent, failed or maybe, with the proposal's own end (not for maybe) and the audit."""
        return await self._move(action_id, answer.state, answer.reached, answer.code, answer.provider_ref,
                                at=at, audit=audit, from_states=("sending",))  # fmt: skip

    async def settle(  # noqa: PLR0913  # which, how it ended, why, when, the audit
        self, action_id: UUID, *, sent: bool, reached: Reached, code: str, at: datetime, audit: AuditBuild
    ) -> bool:
        """A maybe (or a send left behind) settled by the reader: sent or failed. False if it was not open."""
        state: Literal["sent", "failed"] = "sent" if sent else "failed"
        return await self._move(action_id, state, "yes" if sent else reached, code, None, at=at, audit=audit,
                                from_states=("maybe", "sending"))  # fmt: skip

    async def _move(  # noqa: PLR0913  # which, to what, the facts, when, the audit, from where
        self,
        action_id: UUID,
        state: Literal["sent", "failed", "maybe"],
        reached: Reached,
        code: str,
        provider_ref: str | None,
        *,
        at: datetime,
        audit: AuditBuild,
        from_states: Sequence[str],
    ) -> bool:
        require_aware(at)
        if not _OUTCOME.fullmatch(code) or (provider_ref is not None and not _REF.fullmatch(provider_ref)):
            raise ValueError("a send keeps a short code and a plain provider id only")
        key = self._key
        async with self._scope.write("an email send's end") as conn:
            moved = await conn.fetchval(_MOVE, *key, action_id, state, reached, code, provider_ref, at,
                                        list(from_states))  # fmt: skip
            if not written(moved):
                return False
            if state != "maybe":
                status = "sent" if state == "sent" else "failed"
                await conn.fetchval(_FINISH_ACTION, *key, action_id, status, at, code)
            await append_in(conn, key[0], audit)
        return True

    async def one(self, action_id: UUID) -> SendRow | None:
        """One send here, or None."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_ONE_SEND, *self._key, action_id)
        return None if record is None else _send(record)

    async def recent(self, limit: int = MAX_SENDS_LISTED) -> list[SendRow]:
        """The newest sends here, newest first."""
        if not 1 <= limit <= MAX_SENDS_LISTED:
            raise ValueError(f"list 1 to {MAX_SENDS_LISTED} sends")
        async with self._scope.connection() as conn:
            records = await conn.fetch(_RECENT, *self._key, limit)
        return [_send(r) for r in records]

    async def unsettled(self, connector: str, *, started_before: datetime) -> list[SendRow]:
        """Sends of ``connector`` the reader should settle: maybe ones, and sending ones older than a time."""
        require_aware(started_before)
        async with self._scope.connection() as conn:
            records = await conn.fetch(_UNSETTLED, *self._key, check_connector(connector), started_before)
        return [_send(r) for r in records]


__all__ = [
    "MAX_SENDS_LISTED",
    "SENDER_OK",
    "BeginVerdict",
    "EmailSenders",
    "EmailSends",
    "NewSend",
    "ReplyTarget",
    "SendRow",
    "SenderRow",
    "SenderStatus",
    "stop_sender_in",
]
