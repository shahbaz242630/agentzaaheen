"""The mailbox reader: code, not the model, reads each connected mailbox every few minutes (ADR-045 slice E1).

Every :data:`EVERY`, for each live sign-in connection (Gmail first):

1. **A fresh access token** from the sealed refresh token and client secret, kept
   in memory for this round only, never logged. The token endpoint's answer is
   checked again: the granted scopes must still equal the reader's **exactly**
   (ADR-SEC-016 amendment b). Wider: reading stops at once (status
   ``refused_now_writes``), the grant is revoked at the provider, both vault slots
   are deleted, and it is audited (``email.scope_refused``) and logged. Narrower: it
   cannot read and holds nothing wider, so it stops as needing reconnecting. Since
   every round refreshes, this re-check runs every few minutes, well inside "daily".
2. **Refused refreshes** (the customer revoked access, changed their password, or
   a personal Gmail in Testing ran out after 7 days) are counted; at
   :data:`REFRESH_LIMIT` in a row the connection stops as ``failing`` with the
   code ``email.reconnect_needed`` (the card says "needs reconnecting"), audited.
   A refresh that got no answer (the network) is not counted: it is tried again.
3. **New Inbox mail** since the mailbox's history id, one page at a time; when
   that id is too old, the Inbox newer than the connect time (at most
   :data:`BACKFILL` back). Each email is cut down in code (``core.net.gmail``) and
   stored with the new history id and one ``email.read_batch`` audit entry (counts
   only) in one transaction.

Once an hour every email body older than 30 days is blanked (archived
workspaces included). Log lines and audit entries carry counts, codes and the
project's slug: never an address, a subject or a body.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol
from uuid import uuid4

from pydantic import SecretStr

from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger
from agentzaaheen.core.policy.connections import ENVIRONMENT
from agentzaaheen.core.policy.email_connect import RECONNECT_CODE, WIDENED_CODE, MailboxFacts, OAuthProvider
from agentzaaheen.core.registry.connectors import OAUTH_SLOTS
from agentzaaheen.core.sdk import SourceError, SourceErrorCode, get_logger, say
from agentzaaheen.core.sdk.email import MailMessage, ScopeVerdict, TokenGrant, judge_scopes
from agentzaaheen.core.store import AllConnections, ConnectionRow, Connections, Scoped, SlotKey, WorkspaceRows
from agentzaaheen.core.store.email import AllEmail, EmailMessages, Mailboxes, MailboxRow

EVERY = timedelta(minutes=5)
BLANK_EVERY = timedelta(hours=1)
REFRESH_LIMIT = 3
BACKFILL = timedelta(days=30)
READER = "system:email-reader"
REFRESH_SLOT, SECRET_SLOT = OAUTH_SLOTS
READ_OK = "email.read_ok"
REFRESH_REFUSED = "email.refresh_refused"
NO_TOKEN = "email.no_token"  # noqa: S105  # nosec B105  # a reason code, not a secret
NO_MAILBOX = "email.no_mailbox"
_UNKNOWN = "unknown"
# One email whose read fails like this will fail the same way every time: it is skipped and counted.
_SKIPPABLE = frozenset({SourceErrorCode.TOO_MUCH_DATA, SourceErrorCode.BAD_RESPONSE, SourceErrorCode.REFUSED})

Sleep = Callable[[float], Awaitable[None]]


class NewIds(Protocol):
    """Message ids to read and where to go on from (``core.net.gmail.NewMail``)."""

    @property
    def ids(self) -> tuple[str, ...]:
        """The message ids, in order."""
        ...

    @property
    def history_id(self) -> str | None:
        """The history id to start from next time, if known."""
        ...


class MailReads(Protocol):
    """A mailbox's reads with an access token (``core.net.gmail.GmailClient`` in real use)."""

    async def history(self, token: SecretStr, start: str) -> NewIds | None:
        """Inbox messages added after ``start``; ``None`` if ``start`` is too old."""
        ...

    async def since(self, token: SecretStr, after: datetime) -> NewIds:
        """Inbox message ids newer than ``after``."""
        ...

    async def profile(self, token: SecretStr) -> MailboxFacts:
        """The mailbox's address and newest history id."""
        ...

    async def message(self, token: SecretStr, message_id: str) -> MailMessage | None:
        """One Inbox email, cut down; ``None`` if gone or not kept."""
        ...


@dataclass(frozen=True)
class Reader:
    """One sign-in connector's reading tools: what its token must hold, its provider and its reads."""

    connector: str
    scopes: frozenset[str]
    provider: OAuthProvider = field(repr=False)
    reads: MailReads = field(repr=False)


class MailStore(Protocol):
    """What the reader keeps and looks up (:class:`StoreMail` in real use)."""

    async def live(self) -> Sequence[ConnectionRow]:
        """Every live connection of the tenant's active workspaces."""
        ...

    async def slug(self, row: ConnectionRow) -> str:
        """The project's slug, for log lines."""
        ...

    async def mailbox(self, row: ConnectionRow) -> MailboxRow | None:
        """The connection's mailbox row."""
        ...

    async def secret(self, row: ConnectionRow, name: str) -> SecretStr | None:
        """One of the connection's vault slots, opened for this round; ``None`` if missing."""
        ...

    async def refresh_refused(self, row: ConnectionRow, at: datetime) -> int:
        """Count one more refused refresh in a row; how many now."""
        ...

    async def refreshed(self, row: ConnectionRow) -> None:
        """A refresh worked: the count starts again."""
        ...

    async def polled(self, row: ConnectionRow, code: str, at: datetime) -> None:
        """Write down how a poll ended when nothing was saved."""
        ...

    async def save(  # what was read, where to go on, when, and the counts
        self,
        row: ConnectionRow,
        messages: Sequence[MailMessage],
        history_id: str | None,
        at: datetime,
        skipped: int,
    ) -> int:
        """Keep what a poll read, with its history id and audit; how many were new."""
        ...

    async def reconnect_needed(self, row: ConnectionRow, at: datetime, failures: int) -> None:
        """Stop the connection as needing reconnecting, audited."""
        ...

    async def widened(self, row: ConnectionRow, at: datetime, verdict: ScopeVerdict, revoked: bool) -> None:
        """Stop the connection whose grant is no longer exact, delete its tokens, audited."""
        ...

    async def blank_expired(self, at: datetime) -> int:
        """Blank every body whose 30 days are up; how many."""
        ...


class MailPoller:
    """Polls every live sign-in connection of one tenant, every :data:`EVERY`, until cancelled."""

    def __init__(  # the store, the readers, then the clock and the timing
        self,
        store: MailStore,
        readers: Mapping[str, Reader],
        *,
        clock: Callable[[], datetime],
        sleep: Sleep = asyncio.sleep,
        every: timedelta = EVERY,
    ) -> None:
        self._store = store
        self._readers = dict(readers)
        self._clock = clock
        self._sleep = sleep
        self._every = every
        self._blanked_at: datetime | None = None
        self._log = get_logger("agentzaaheen.email")

    async def run(self) -> None:
        """One round now and then every :data:`EVERY`, until cancelled."""
        while True:
            try:
                await self.round()
            except Exception as exc:  # noqa: BLE001  # try again next round; one bad round never stops reading
                say(self._log, "email_poller_failed", stage="list the mailboxes", kind=type(exc).__name__)
            await self._sleep(self._every.total_seconds())

    async def round(self) -> None:
        """Poll each live sign-in connection once, then blank expired bodies if an hour has passed."""
        for row in await self._store.live():
            if row.connector not in self._readers:
                continue
            try:
                await self.poll(row)
            except Exception as exc:  # noqa: BLE001  # one mailbox's failure never stops the others
                say(self._log, "email_poller_failed", stage="read one mailbox", kind=type(exc).__name__)
        now = self._clock()
        if self._blanked_at is None or now - self._blanked_at >= BLANK_EVERY:
            self._blanked_at = now
            blanked = await self._store.blank_expired(now)
            if blanked:
                say(self._log, "email_bodies_blanked", count=blanked)

    async def poll(self, row: ConnectionRow) -> None:
        """One mailbox: a fresh token (scopes checked again), then its new Inbox mail."""
        reader = self._readers[row.connector]
        project, now = await self._store.slug(row), self._clock()
        token = await self._token(row, reader, project, now)
        if token is None:
            return
        mailbox = await self._store.mailbox(row)
        if mailbox is None:
            await self._failed(row, project, NO_MAILBOX, now)
            return
        try:
            messages, cursor, skipped = await self._new_mail(reader, token, mailbox, now)
        except SourceError as exc:
            await self._failed(row, project, exc.reason_code, now)
            return
        added = await self._store.save(row, messages, cursor, now, skipped)
        if added or skipped:
            say(
                self._log, "email_polled", source=row.connector, project=project, count=added, skipped=skipped
            )

    async def _token(
        self, row: ConnectionRow, reader: Reader, project: str, now: datetime
    ) -> SecretStr | None:
        """A fresh access token whose grant is still exactly the reader's; ``None`` (handled) otherwise."""
        client_id = row.settings.get("client_id")
        refresh = await self._store.secret(row, REFRESH_SLOT)
        secret = await self._store.secret(row, SECRET_SLOT)
        if not isinstance(client_id, str) or refresh is None or secret is None:
            await self._store.reconnect_needed(row, now, 0)
            say(self._log, "email_reconnect_needed", source=row.connector, project=project, count=0)
            return None
        try:
            answer = await reader.provider.refresh(
                client_id=client_id, client_secret=secret, refresh_token=refresh
            )
        except SourceError as exc:  # no answer: not counted, tried again next round
            await self._failed(row, project, exc.reason_code, now)
            return None
        if not isinstance(answer, TokenGrant):
            failures = await self._store.refresh_refused(row, now)
            say(self._log, "email_refresh_refused", source=row.connector, project=project,
                code=answer.code or "none", count=failures)  # fmt: skip
            if failures >= REFRESH_LIMIT:
                await self._store.reconnect_needed(row, now, failures)
                say(
                    self._log, "email_reconnect_needed", source=row.connector, project=project, count=failures
                )
            return None
        verdict = judge_scopes(reader.scopes, answer.scopes)
        if verdict is ScopeVerdict.EXTRA:  # wider than read-only: stop at once, cancel it, keep nothing
            try:
                revoked = await reader.provider.revoke(refresh)
            except SourceError:
                revoked = False
            await self._store.widened(row, now, verdict, revoked)
        elif verdict is ScopeVerdict.MISSING:  # narrower: it cannot read, and holds nothing wider
            await self._store.reconnect_needed(row, now, 0)
        if verdict is not ScopeVerdict.EXACT:
            say(self._log, "email_scope_refused", source=row.connector, project=project, reason=verdict.value,
                stage="refresh")  # fmt: skip
            return None
        await self._store.refreshed(row)
        return answer.access_token

    async def _new_mail(
        self, reader: Reader, token: SecretStr, mailbox: MailboxRow, now: datetime
    ) -> tuple[list[MailMessage], str | None, int]:
        """The new Inbox emails since the history id (or, if it is too old, since the connect time)."""
        found = await reader.reads.history(token, mailbox.history_id) if mailbox.history_id else None
        cursor: str | None
        if found is None:
            listed = await reader.reads.since(token, max(mailbox.since, now - BACKFILL))
            ids, cursor = listed.ids, (await reader.reads.profile(token)).history_id
        else:
            ids, cursor = found.ids, found.history_id
        messages: list[MailMessage] = []
        skipped = 0
        for message_id in ids:
            try:
                message = await reader.reads.message(token, message_id)
            except SourceError as exc:
                if exc.code not in _SKIPPABLE:  # Gmail itself is failing: try the whole round again later
                    raise
                message = (
                    None  # this one email can never be read (too big, odd): skipped, never retried forever
                )
            if message is None:
                skipped += 1
            elif message.received_at >= mailbox.since:  # never older than the connect time
                messages.append(message)
        return messages, cursor, skipped

    async def _failed(self, row: ConnectionRow, project: str, code: str, now: datetime) -> None:
        await self._store.polled(row, code, now)
        say(self._log, "email_poll_failed", source=row.connector, project=project, code=code)


type SecretOpener = Callable[[SlotKey], Awaitable[SecretStr | None]]


class StoreMail:
    """The reader's store: each workspace behind its own wall (ADR-039), audits in the same transaction."""

    def __init__(
        self, scope: Scoped, ledger: Ledger, opener: SecretOpener, connectors: frozenset[str]
    ) -> None:
        self._scope = scope
        self._ledger = ledger
        self._opener = opener
        self._connectors = connectors

    async def live(self) -> Sequence[ConnectionRow]:
        """Every live sign-in connection of the tenant's active workspaces."""
        rows = await AllConnections(self._scope).list_live_all()
        return [row for row in rows if row.connector in self._connectors]

    async def slug(self, row: ConnectionRow) -> str:
        """The project's slug (``unknown`` if it is no longer active)."""
        found = {w.workspace_id: w.slug for w in await WorkspaceRows(self._scope).workspaces()}
        return found.get(row.project_id, _UNKNOWN)

    def _here(self, row: ConnectionRow) -> Scoped:
        return self._scope.within(row.project_id)

    def _slot(self, row: ConnectionRow, name: str) -> SlotKey:
        return SlotKey(self._scope.tenant_id, row.project_id, row.connector, name, ENVIRONMENT)

    async def mailbox(self, row: ConnectionRow) -> MailboxRow | None:
        """The connection's mailbox row."""
        return await Mailboxes(self._here(row)).get(row.connector)

    async def secret(self, row: ConnectionRow, name: str) -> SecretStr | None:
        """One vault slot of the connection, opened for this round."""
        return await self._opener(self._slot(row, name))

    async def refresh_refused(self, row: ConnectionRow, at: datetime) -> int:
        """Count one more refused refresh."""
        return await Mailboxes(self._here(row)).refresh_refused(row.connector, REFRESH_REFUSED, at=at)

    async def refreshed(self, row: ConnectionRow) -> None:
        """The count of refused refreshes starts again."""
        await Mailboxes(self._here(row)).refreshed(row.connector)

    async def polled(self, row: ConnectionRow, code: str, at: datetime) -> None:
        """How a poll ended when nothing was saved."""
        await Mailboxes(self._here(row)).polled(row.connector, code, at=at)

    async def save(  # as MailStore.save
        self,
        row: ConnectionRow,
        messages: Sequence[MailMessage],
        history_id: str | None,
        at: datetime,
        skipped: int,
    ) -> int:
        """Keep a poll's emails, its history id and (when it read anything) its audit entry, in one go."""
        audit = None
        if messages or skipped:
            draft = self._draft(row, "email.read_batch", "email.read_ok", AuditOutcome.INFO, at,
                                read=len(messages), skipped=skipped)  # fmt: skip
            audit = self._ledger.chained(draft)
        return await EmailMessages(self._here(row)).save_poll(
            row.connector, messages, history_id=history_id, code=READ_OK, at=at, audit=audit
        )

    async def reconnect_needed(self, row: ConnectionRow, at: datetime, failures: int) -> None:
        """Stop as ``failing`` (code ``email.reconnect_needed``), audited; the dead tokens stay."""
        draft = self._draft(
            row, "email.reconnect_needed", RECONNECT_CODE, AuditOutcome.DENY, at, failures=failures
        )
        await Connections(self._here(row)).change(
            row.connector, "failing", slots=(), by=READER, at=at, audit=self._ledger.chained(draft),
            read_code=RECONNECT_CODE,
        )  # fmt: skip

    async def widened(self, row: ConnectionRow, at: datetime, verdict: ScopeVerdict, revoked: bool) -> None:
        """Stop as ``refused_now_writes``, delete both tokens, audited, in one transaction."""
        draft = self._draft(row, "email.scope_refused", WIDENED_CODE, AuditOutcome.DENY, at,
                            scopes=verdict.value, revoked=revoked)  # fmt: skip
        slots = (self._slot(row, REFRESH_SLOT), self._slot(row, SECRET_SLOT))
        await Connections(self._here(row)).change(
            row.connector, "refused_now_writes", slots=slots, by=READER, at=at,
            audit=self._ledger.chained(draft), read_code=WIDENED_CODE,
        )  # fmt: skip

    async def blank_expired(self, at: datetime) -> int:
        """Blank expired bodies in every workspace."""
        return await AllEmail(self._scope).blank_expired(at)

    def _draft(  # each is a separate audit field
        self,
        row: ConnectionRow,
        action: str,
        code: str,
        outcome: AuditOutcome,
        at: datetime,
        **details: str | int | bool | None,
    ) -> AuditDraft:
        return AuditDraft(
            at=at,
            actor=READER,
            action=action,
            outcome=outcome,
            reason_code=code,
            correlation_id=uuid4(),
            project_id=row.project_id,
            target_ref=f"connector:{row.connector}",
            details=dict(details),
        )


__all__ = ["EVERY", "REFRESH_LIMIT", "MailPoller", "MailReads", "MailStore", "Reader", "StoreMail"]
