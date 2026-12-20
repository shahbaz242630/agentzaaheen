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

**Outlook (E2)** reads the same way with three differences. The refresh goes to
the token endpoint of the connection's own directory (its ``tenant`` setting).
Microsoft **rotates** the refresh token: when a refresh answers a new one it is
sealed into the same vault slot in place of the old one, with the refused count
restarted, in one transaction (only while the connection is live; a failure to
keep it is logged and the old one, still valid, stays). And new mail comes from
Graph's delta query on the Inbox, one page per round, going on from the state
token kept in ``sync_cursor``; when Microsoft no longer knows that token, the
Inbox is read again from the connect time (at most :data:`BACKFILL` back) and
emails already kept are left as they are.

**Shared mailboxes (ADR-SEC-020).** A connection whose owner chose "Also read shared
mailboxes" must hold exactly the reader's scopes and ``Mail.Read.Shared`` at every refresh;
one that did not must hold the reader's alone (``Mail.Read.Shared`` is then one too many:
refused as wider). After the connected mailbox's read, each shared mailbox its owner listed
is read the same way, with the same token: Inbox only, new mail only, its own delta cursor,
the same cut-down, triage and name check; each email records the shared mailbox it came
from. A failure on one (its access was taken away, its cursor was lost) is written down on
that one only (its ``last_poll_code``) and never stops the connected mailbox or the others;
a lost cursor starts again from now (at most :data:`BACKFILL` back), like the main one.
Their addresses count as the team's own (never learned as customers' names). A shared mailbox listed with
no display name (migration 0070) has it read after a good read, with the same token, at most once every
:data:`NAME_RETRY` (Graph gives one only once it has sent mail kept in its own Sent Items); the name is
never logged.

Once an hour every email body older than 30 days is blanked (archived
workspaces included). Log lines and audit entries carry counts, codes and the
project's slug: never an address, a subject or a body.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol, cast, runtime_checkable
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger
from agentzaaheen.core.policy.connections import ENVIRONMENT, Sealer
from agentzaaheen.core.policy.email_connect import (
    RECONNECT_CODE,
    TOKEN_DAYS,
    WIDENED_CODE,
    MailboxFacts,
    OAuthProvider,
)
from agentzaaheen.core.policy.email_shared import SharedNamer
from agentzaaheen.core.registry.connectors import OAUTH_SLOTS
from agentzaaheen.core.sdk import SourceError, SourceErrorCode, elapsed_ms, get_logger, say
from agentzaaheen.core.sdk.email import MailMessage, ScopeVerdict, TokenGrant, asked_scopes, judge_grant
from agentzaaheen.core.sdk.email_triage import MailFacts, from_a_person
from agentzaaheen.core.store import AllConnections, ConnectionRow, Connections, Scoped, SlotKey, WorkspaceRows
from agentzaaheen.core.store.email import AllEmail, EmailMessages, Mailboxes, MailboxRow, SharedMailboxRow

EVERY = timedelta(minutes=5)
BLANK_EVERY = timedelta(hours=1)
REFRESH_LIMIT = 3
BACKFILL = timedelta(days=30)
NAME_RETRY = timedelta(hours=6)  # how often a shared mailbox with no display name yet is asked for one
READER = "system:email-reader"
REFRESH_SLOT, SECRET_SLOT = OAUTH_SLOTS
READ_OK = "email.read_ok"
REFRESH_REFUSED = "email.refresh_refused"
NO_TOKEN = "email.no_token"  # noqa: S105  # nosec B105  # a reason code, not a secret
NO_MAILBOX = "email.no_mailbox"
_UNKNOWN = "unknown"
# One email whose read fails like this will fail the same way every time: it is skipped and counted.
_SKIPPABLE = frozenset({SourceErrorCode.TOO_MUCH_DATA, SourceErrorCode.BAD_RESPONSE, SourceErrorCode.REFUSED})
ROTATING = frozenset({"microsoft"})  # providers whose refresh answers a new refresh token to keep

Sleep = Callable[[float], Awaitable[None]]
# The customer-name check (G24): the names senders gave, fingerprinted at once (no names in the list).
SenderNames = Callable[[UUID, Sequence[str]], Awaitable[int]]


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


class DeltaIds(Protocol):
    """One delta page (``core.net.outlook.DeltaPage``): ids to read, where to go on from, ids over the cap."""

    @property
    def ids(self) -> tuple[str, ...]:
        """The message ids, in order."""
        ...

    @property
    def cursor(self) -> str:
        """The state token to go on from (``skip:`` or ``delta:``)."""
        ...

    @property
    def over(self) -> int:
        """Ids beyond what one page reads (counted as skipped)."""
        ...


@runtime_checkable
class DeltaReads(Protocol):
    """A mailbox read by delta query (``core.net.outlook.OutlookClient`` in real use, E2).

    ``mailbox``: a shared mailbox's address (ADR-SEC-020), or ``None`` for the connected mailbox itself.
    """

    async def delta(
        self, token: SecretStr, cursor: str | None, since: datetime, *, mailbox: str | None = None
    ) -> DeltaIds | None:
        """One page of Inbox messages created since ``cursor`` (or ``since``); ``None`` if it is lost."""
        ...

    async def message(
        self, token: SecretStr, message_id: str, *, mailbox: str | None = None
    ) -> MailMessage | None:
        """One email, cut down; ``None`` if gone or not kept."""
        ...


@dataclass(frozen=True)
class Reader:
    """One sign-in connector's reading tools: what its token must hold, its provider and its reads.

    ``kind`` is the provider (how scopes are compared, whether refresh tokens rotate); ``tenants`` gives a
    provider whose addresses name the customer's directory (Microsoft) its calls for one directory.
    ``shared_scopes`` is what "Also read shared mailboxes" adds to ``scopes`` (ADR-SEC-020).
    """

    connector: str
    scopes: frozenset[str]
    provider: OAuthProvider = field(repr=False)
    reads: MailReads | DeltaReads = field(repr=False)
    kind: str = "google"
    tenants: Callable[[str], OAuthProvider] | None = field(default=None, repr=False)
    shared_scopes: frozenset[str] = frozenset()

    def scopes_for(self, mailbox: MailboxRow | None) -> frozenset[str]:
        """What a refreshed grant must hold, exactly, for this connection's choice (base alone if unknown)."""
        opted_in = mailbox is not None and mailbox.shared_read
        return asked_scopes(self.scopes, self.shared_scopes, opted_in=opted_in)

    def provider_for(self, tenant: object) -> OAuthProvider:
        """The provider's calls for one connection's directory (or the plain ones)."""
        if self.tenants is None or not isinstance(tenant, str):
            return self.provider
        return self.tenants(tenant)


@dataclass(frozen=True)
class _Batch:
    """What one round read: the emails, where to go on from, and how many could not be kept."""

    messages: list[MailMessage]
    history_id: str | None
    cursor: str | None
    skipped: int


def _facts(message: MailMessage) -> MailFacts:
    """What the loop rules read about who sent an email (its From and list headers; not its body)."""
    return MailFacts(
        sender=message.sender,
        subject=message.subject,
        body=None,
        auto_submitted=message.auto_submitted,
        list_id=message.list_id,
        precedence=message.precedence,
    )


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

    async def save(  # noqa: PLR0913  # what was read, where to go on, when, and the counts
        self,
        row: ConnectionRow,
        messages: Sequence[MailMessage],
        history_id: str | None,
        at: datetime,
        skipped: int,
        *,
        cursor: str | None = None,
    ) -> int:
        """Keep what a poll read, with its history id (or delta cursor) and audit; how many were new."""
        ...

    async def rotated(self, row: ConnectionRow, token: SecretStr, at: datetime) -> bool:
        """Seal a rotated refresh token in place of the old one (refused count restarted); False if not."""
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

    async def own_addresses(self) -> frozenset[str]:
        """Every connected mailbox's address in the tenant, in every workspace (our own addresses)."""
        ...

    async def shared(self, row: ConnectionRow) -> Sequence[SharedMailboxRow]:
        """The shared mailboxes listed on the connection (ADR-SEC-020)."""
        ...

    async def save_shared(  # noqa: PLR0913  # which, what was read, where to go on, when, and the counts
        self,
        row: ConnectionRow,
        address: str,
        messages: Sequence[MailMessage],
        *,
        cursor: str,
        at: datetime,
        skipped: int,
    ) -> int | None:
        """Keep what one shared mailbox's read gave; how many were new (``None``: removed meanwhile)."""
        ...

    async def shared_polled(self, row: ConnectionRow, address: str, code: str, at: datetime) -> None:
        """Write down how one shared mailbox's read ended when nothing was saved."""
        ...


@runtime_checkable
class SharedNames(Protocol):
    """Where a shared mailbox's display name is kept once read (``StoreMail`` in real use, migration 0070)."""

    async def shared_named(self, row: ConnectionRow, address: str, name: str) -> bool:
        """Keep it if the mailbox has none yet; False if it is no longer listed (or already named)."""
        ...


class AfterPoll(Protocol):
    """What runs on a mailbox after its poll (``core.runner.email_triage.TriageJob``, ADR-045 E3)."""

    async def round(self, row: ConnectionRow, project: str) -> int:
        """Classify the mailbox's new emails; how many."""
        ...


class AfterRead(Protocol):
    """What runs with a mailbox's fresh read token after its poll (``core.policy.email_send.EmailSending``).

    ADR-SEC-002: a send that may have gone out (``maybe``) is settled by looking for our reply in its
    thread, and the mailbox's sender gets its daily check.
    """

    async def after_read(self, workspace_id: UUID, connector: str, reader_token: SecretStr) -> int:
        """Settle this mailbox's open sends and check its sender; how many sends were settled."""
        ...


class MailPoller:
    """Polls every live sign-in connection of one tenant, every :data:`EVERY`, until cancelled.

    With ``triage``, each mailbox's new emails are classified right after its poll (ADR-045 E3); with
    ``sends``, its open sends are settled and its sender checked with the same fresh token (ADR-SEC-002).
    """

    def __init__(  # noqa: PLR0913  # the store, the readers, then the clock, the timing, triage and sends
        self,
        store: MailStore,
        readers: Mapping[str, Reader],
        *,
        clock: Callable[[], datetime],
        sleep: Sleep = asyncio.sleep,
        every: timedelta = EVERY,
        triage: AfterPoll | None = None,
        sender_names: SenderNames | None = None,
        sends: AfterRead | None = None,
    ) -> None:
        self._store = store
        self._readers = dict(readers)
        self._clock = clock
        self._sleep = sleep
        self._every = every
        self._triage = triage
        self._sender_names = sender_names
        self._sends = sends
        self._blanked_at: datetime | None = None
        # When each shared mailbox with no display name yet was last asked for one (this process only).
        self._name_asked: dict[tuple[UUID, str, str], datetime] = {}
        # Every mailbox address of the tenant, read once per round: their senders are never customers.
        self._ours: frozenset[str] | None = None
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
        rows = await self._store.live()
        self._ours = await self._our_addresses() if self._sender_names is not None else None
        for row in rows:
            if row.connector not in self._readers:
                continue
            try:
                await self.poll(row)
            except Exception as exc:  # noqa: BLE001  # one mailbox's failure never stops the others
                say(self._log, "email_poller_failed", stage="read one mailbox", kind=type(exc).__name__)
            if self._triage is not None:
                try:  # emails kept in earlier rounds that are still waiting are classified too
                    await self._triage.round(row, await self._store.slug(row))
                except Exception as exc:  # noqa: BLE001  # triage failing never stops reading
                    say(
                        self._log,
                        "email_poller_failed",
                        stage="classify one mailbox",
                        kind=type(exc).__name__,
                    )
        now = self._clock()
        if self._blanked_at is None or now - self._blanked_at >= BLANK_EVERY:
            self._blanked_at = now
            blanked = await self._store.blank_expired(now)
            if blanked:
                say(self._log, "email_bodies_blanked", count=blanked)

    async def poll(self, row: ConnectionRow) -> None:
        """One mailbox: a fresh token (scopes checked again), its new Inbox mail, then its shared ones."""
        started = time.monotonic()
        reader = self._readers[row.connector]
        project, now = await self._store.slug(row), self._clock()
        mailbox = await self._store.mailbox(row)  # its permission set says which scopes the grant must hold
        token = await self._token(row, reader, project, now, reader.scopes_for(mailbox))
        if token is None:
            return
        if mailbox is None:
            await self._failed(row, project, NO_MAILBOX, now)
            return
        try:
            batch = await self._new_mail(reader, token, mailbox, now)
        except SourceError as exc:
            await self._failed(row, project, exc.reason_code, now)
            batch = None
        if batch is not None:
            messages, skipped = batch.messages, batch.skipped
            if batch.cursor is None:
                added = await self._store.save(row, messages, batch.history_id, now, skipped)
            else:
                added = await self._store.save(row, messages, None, now, skipped, cursor=batch.cursor)
            # Every completed poll says so, quiet ones too: the line is how anyone sees the reader is alive.
            say(self._log, "email_polled", source=row.connector, project=project, count=added,
                skipped=skipped, duration_ms=elapsed_ms(started))  # fmt: skip
            await self._names_seen(row, mailbox, messages, project)
        if mailbox.shared_read and reader.shared_scopes and isinstance(reader.reads, DeltaReads):
            await self._read_shared(row, reader.reads, token, mailbox, (project, now))
        if batch is not None and self._sends is not None:
            try:  # with the same fresh read token: sends that may have left are settled, the sender checked
                await self._sends.after_read(row.project_id, row.connector, token)
            except Exception as exc:  # noqa: BLE001  # settling failing never stops reading
                say(self._log, "email_poller_failed", stage="settle sends", kind=type(exc).__name__)

    async def _our_addresses(self) -> frozenset[str] | None:
        """The tenant's own mailbox addresses for this round; ``None`` (names wait) if they cannot be read."""
        try:
            return await self._store.own_addresses()
        except Exception as exc:  # noqa: BLE001  # names are not learned this round; reading goes on
            say(self._log, "email_poller_failed", stage="list our own addresses", kind=type(exc).__name__)
            return None

    async def _read_shared(
        self,
        row: ConnectionRow,
        reads: DeltaReads,
        token: SecretStr,
        mailbox: MailboxRow,
        where: tuple[str, datetime],
    ) -> None:
        """Each shared mailbox listed on the connection in turn; one failing never stops the rest."""
        try:
            listed = await self._store.shared(row)
        except Exception as exc:  # noqa: BLE001  # the connected mailbox was read; these wait for next round
            say(self._log, "email_poller_failed", stage="list the shared mailboxes", kind=type(exc).__name__)
            return
        for box in listed:
            try:
                await self._one_shared(row, reads, token, mailbox, box=box, where=where)
            except Exception as exc:  # noqa: BLE001  # one shared mailbox's failure never stops the others
                say(
                    self._log, "email_poller_failed", stage="read one shared mailbox", kind=type(exc).__name__
                )

    async def _one_shared(  # noqa: PLR0913  # the connection, its reads and token, both mailboxes, where
        self,
        row: ConnectionRow,
        reads: DeltaReads,
        token: SecretStr,
        mailbox: MailboxRow,
        *,
        box: SharedMailboxRow,
        where: tuple[str, datetime],
    ) -> None:
        """One shared mailbox's new Inbox mail, from its own cursor (lost: from its start again)."""
        started = time.monotonic()
        project, now = where
        start = max(box.since, now - BACKFILL)
        try:
            page = (
                await reads.delta(token, box.sync_cursor, start, mailbox=box.address)
                if box.sync_cursor
                else None
            )
            if page is None:  # first read, or Microsoft no longer knows the token: from its start again
                page = await reads.delta(token, None, start, mailbox=box.address)
            if page is None:
                raise SourceError(SourceErrorCode.BAD_RESPONSE, "a fresh delta read was refused as lost")
            messages, skipped = await self._read_each(reads, token, page.ids, box.since, box.address)
        except SourceError as exc:
            await self._store.shared_polled(row, box.address, exc.reason_code, now)
            say(
                self._log,
                "email_shared_poll_failed",
                source=row.connector,
                project=project,
                code=exc.reason_code,
            )
            return
        skipped += page.over
        added = await self._store.save_shared(
            row, box.address, messages, cursor=page.cursor, at=now, skipped=skipped
        )
        if added is None:  # the owner removed it meanwhile: nothing was kept
            return
        say(self._log, "email_shared_polled", source=row.connector, project=project, count=added,
            skipped=skipped, duration_ms=elapsed_ms(started))  # fmt: skip
        await self._names_seen(row, mailbox, messages, project, also=box.address)
        await self._shared_name(row, reads, token, box, where)

    async def _shared_name(
        self,
        row: ConnectionRow,
        reads: DeltaReads,
        token: SecretStr,
        box: SharedMailboxRow,
        where: tuple[str, datetime],
    ) -> None:
        """Read and keep a listed shared mailbox's display name if it has none (at most every NAME_RETRY)."""
        project, now = where
        key = (row.project_id, row.connector, box.address)
        last = self._name_asked.get(key)
        named = isinstance(reads, SharedNamer) and isinstance(self._store, SharedNames)
        if box.display_name is not None or not named or (last is not None and now - last < NAME_RETRY):
            return
        self._name_asked[key] = now
        try:
            name = await cast("SharedNamer", reads).shared_name(token, mailbox=box.address)
        except SourceError as exc:
            say(self._log, "email_shared_name_unread", source=row.connector, code=exc.reason_code)
            return
        if name is None:
            say(self._log, "email_shared_name_none", source=row.connector, project=project)
            return
        if await cast("SharedNames", self._store).shared_named(row, box.address, name):
            self._name_asked.pop(key, None)
            say(self._log, "email_shared_named", source=row.connector, project=project)

    async def _names_seen(
        self,
        row: ConnectionRow,
        mailbox: MailboxRow,
        messages: Sequence[MailMessage],
        project: str,
        *,
        also: str | None = None,
    ) -> None:
        """Hand the names people gave to the customer-name check (the list keeps fingerprints only).

        Only people outside our team (:func:`~agentzaaheen.core.sdk.email_triage.from_a_person`): never the
        name of a newsletter, a no-reply notice ("GitHub", "Google") or our own mailbox's domain. ``also``:
        the shared mailbox the emails came to, one of our own addresses too (ADR-SEC-020).
        """
        ours = self._ours
        if ours is None:  # not read this round (or a poll outside a round): never learn without them
            return
        own = frozenset({mailbox.address} if also is None else {mailbox.address, also})
        names = [
            m.sender_name for m in messages if m.sender_name and from_a_person(_facts(m), own, ours=ours)
        ]
        if self._sender_names is None or not names:
            return
        try:
            await self._sender_names(row.project_id, names)
        except Exception as exc:  # noqa: BLE001  # the emails are kept; the names wait for the next emails
            say(self._log, "email_sender_names_failed", workspace=project, kind=type(exc).__name__)

    async def _token(
        self, row: ConnectionRow, reader: Reader, project: str, now: datetime, wanted: frozenset[str]
    ) -> SecretStr | None:
        """A fresh access token whose grant is still exactly ``wanted``; ``None`` (handled) otherwise."""
        client_id = row.settings.get("client_id")
        refresh = await self._store.secret(row, REFRESH_SLOT)
        secret = await self._store.secret(row, SECRET_SLOT)
        if not isinstance(client_id, str) or refresh is None or secret is None:
            await self._store.reconnect_needed(row, now, 0)
            say(self._log, "email_reconnect_needed", source=row.connector, project=project, count=0)
            return None
        provider = reader.provider_for(row.settings.get("tenant"))
        try:
            answer = await provider.refresh(client_id=client_id, client_secret=secret, refresh_token=refresh)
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
        verdict = judge_grant(reader.kind, wanted, answer.scopes)
        if verdict is ScopeVerdict.EXTRA:  # wider than read-only: stop at once, cancel it, keep nothing
            try:
                revoked = await provider.revoke(refresh)
            except SourceError:
                revoked = False
            await self._store.widened(row, now, verdict, revoked)
        elif verdict is ScopeVerdict.MISSING:  # narrower: it cannot read, and holds nothing wider
            await self._store.reconnect_needed(row, now, 0)
        if verdict is not ScopeVerdict.EXACT:
            say(self._log, "email_scope_refused", source=row.connector, project=project, reason=verdict.value,
                stage="refresh")  # fmt: skip
            return None
        if not await self._keep(row, reader, refresh, answer, project=project, now=now):
            return None
        return answer.access_token

    async def _keep(  # noqa: PLR0913  # the connection, its reader, the old token, the answer, where and when
        self,
        row: ConnectionRow,
        reader: Reader,
        refresh: SecretStr,
        answer: TokenGrant,
        *,
        project: str,
        now: datetime,
    ) -> bool:
        """The refresh worked: restart the refused count, keep a rotated refresh token. False: stop here."""
        new = answer.refresh_token
        if reader.kind not in ROTATING or new is None or new.get_secret_value() == refresh.get_secret_value():
            await self._store.refreshed(row)
            return True
        if await self._store.rotated(row, new, now):
            return True
        # Not kept: the connection is no longer live (disconnected meanwhile) or the vault cannot seal. The
        # old token is still valid at Microsoft, so nothing is lost; nothing is read on a dropped connection.
        say(self._log, "email_token_not_rotated", source=row.connector, project=project)
        return False

    async def _new_mail(self, reader: Reader, token: SecretStr, mailbox: MailboxRow, now: datetime) -> _Batch:
        """The new Inbox emails since the history id (or, if it is too old, since the connect time)."""
        reads = reader.reads
        start = max(mailbox.since, now - BACKFILL)
        history: str | None = None
        cursor: str | None = None
        over = 0
        if isinstance(reads, DeltaReads):
            page = await reads.delta(token, mailbox.sync_cursor, start) if mailbox.sync_cursor else None
            if page is None:  # first read, or Microsoft no longer knows the token: from the connect time
                page = await reads.delta(token, None, start)
            if page is None:
                raise SourceError(SourceErrorCode.BAD_RESPONSE, "a fresh delta read was refused as lost")
            ids, cursor, over = page.ids, page.cursor, page.over
        else:
            found = await reads.history(token, mailbox.history_id) if mailbox.history_id else None
            if found is None:
                listed = await reads.since(token, start)
                ids, history = listed.ids, (await reads.profile(token)).history_id
            else:
                ids, history = found.ids, found.history_id
        messages, skipped = await self._read_each(reads, token, ids, mailbox.since)
        return _Batch(messages=messages, history_id=history, cursor=cursor, skipped=skipped + over)

    @staticmethod
    async def _read_each(
        reads: MailReads | DeltaReads,
        token: SecretStr,
        ids: Sequence[str],
        since: datetime,
        shared: str | None = None,
    ) -> tuple[list[MailMessage], int]:
        """Each email by id, cut down; those older than ``since`` left out; how many could not be kept."""
        messages: list[MailMessage] = []
        skipped = 0
        for message_id in ids:
            try:
                if shared is None:
                    message = await reads.message(token, message_id)
                else:  # only a delta reader (Outlook) is ever handed a shared mailbox
                    message = await cast("DeltaReads", reads).message(token, message_id, mailbox=shared)
            except SourceError as exc:
                if (
                    exc.code not in _SKIPPABLE
                ):  # the provider itself is failing: try the whole round again later
                    raise
                message = (
                    None  # this one email can never be read (too big, odd): skipped, never retried forever
                )
            if message is None:
                skipped += 1
            elif message.received_at >= since:  # never older than the connect (or add) time
                messages.append(message)
        return messages, skipped

    async def _failed(self, row: ConnectionRow, project: str, code: str, now: datetime) -> None:
        await self._store.polled(row, code, now)
        say(self._log, "email_poll_failed", source=row.connector, project=project, code=code)


type SecretOpener = Callable[[SlotKey], Awaitable[SecretStr | None]]


class StoreMail:
    """The reader's store: each workspace behind its own wall (ADR-039), audits in the same transaction."""

    def __init__(  # where, the audit chain, the vault's two ways in, and which connectors
        self,
        scope: Scoped,
        ledger: Ledger,
        opener: SecretOpener,
        connectors: frozenset[str],
        sealer: Sealer | None = None,
    ) -> None:
        self._scope = scope
        self._ledger = ledger
        self._opener = opener
        self._connectors = connectors
        self._sealer = sealer  # seals a rotated refresh token (Outlook); without it a rotation is not kept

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

    async def save(  # noqa: PLR0913  # as MailStore.save
        self,
        row: ConnectionRow,
        messages: Sequence[MailMessage],
        history_id: str | None,
        at: datetime,
        skipped: int,
        *,
        cursor: str | None = None,
    ) -> int:
        """Keep a poll's emails, where to go on from and (if it read anything) its audit entry, in one go."""
        audit = None
        if messages or skipped:
            draft = self._draft(row, "email.read_batch", "email.read_ok", AuditOutcome.INFO, at,
                                read=len(messages), skipped=skipped)  # fmt: skip
            audit = self._ledger.chained(draft)
        return await EmailMessages(self._here(row)).save_poll(
            row.connector, messages, history_id=history_id, code=READ_OK, at=at, audit=audit, cursor=cursor
        )

    async def rotated(self, row: ConnectionRow, token: SecretStr, at: datetime) -> bool:
        """Seal the rotated refresh token into its slot in place of the old one; False if it was not kept."""
        if self._sealer is None:
            return False
        ends = at + timedelta(days=TOKEN_DAYS)
        sealed = self._sealer.seal(self._slot(row, REFRESH_SLOT), token, expires_at=ends, access="read_only")
        return await Mailboxes(self._here(row)).rotate_token(row.connector, sealed)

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

    async def own_addresses(self) -> frozenset[str]:
        """Every connected mailbox's address in every workspace of the tenant (shared ones listed too)."""
        return await AllEmail(self._scope).addresses()

    async def shared(self, row: ConnectionRow) -> Sequence[SharedMailboxRow]:
        """The shared mailboxes listed on the connection."""
        return await Mailboxes(self._here(row)).shared(row.connector)

    async def shared_named(self, row: ConnectionRow, address: str, name: str) -> bool:
        """Keep a shared mailbox's display name if it has none yet (as ``SharedNames.shared_named``)."""
        return await Mailboxes(self._here(row)).shared_named(row.connector, address, name)

    async def save_shared(  # noqa: PLR0913  # as MailStore.save_shared
        self,
        row: ConnectionRow,
        address: str,
        messages: Sequence[MailMessage],
        *,
        cursor: str,
        at: datetime,
        skipped: int,
    ) -> int | None:
        """Keep one shared mailbox's read with its cursor and (if it read anything) its audit, in one go.

        The audit entry says ``shared`` and the counts: never the shared mailbox's address.
        """
        audit = None
        if messages or skipped:
            draft = self._draft(row, "email.read_batch", "email.read_ok", AuditOutcome.INFO, at,
                                read=len(messages), skipped=skipped, shared=True)  # fmt: skip
            audit = self._ledger.chained(draft)
        return await EmailMessages(self._here(row)).save_shared_poll(
            row.connector, address, messages, cursor=cursor, code=READ_OK, at=at, audit=audit
        )

    async def shared_polled(self, row: ConnectionRow, address: str, code: str, at: datetime) -> None:
        """How one shared mailbox's read ended when nothing was saved."""
        await Mailboxes(self._here(row)).shared_polled(row.connector, address, code, at=at)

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


__all__ = [
    "EVERY",
    "NAME_RETRY",
    "REFRESH_LIMIT",
    "DeltaReads",
    "MailPoller",
    "MailReads",
    "MailStore",
    "Reader",
    "SharedNames",
    "StoreMail",
]
