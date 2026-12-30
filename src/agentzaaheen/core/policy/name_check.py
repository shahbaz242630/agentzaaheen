"""The customer-name check, set up and filled from the dashboard (white label G24, ADR-023).

Agents' findings, email reply drafts, model calls and custom tools are checked
for our customers' names. The names are never kept: each is turned at once
into a keyed fingerprint (``prints_of``) and only the fingerprints are saved
(``customer_name_prints``, insert-only). Before G24 the key could only be made
from a terminal; here a customer's admin does it alone:

- **Turn on** (:meth:`NameCheck.turn_on`): makes the key file once (never
  overwriting one, :class:`KeyFile`), loads it, and swaps it into the running
  :class:`~agentzaaheen.core.llm_gateway.NameKey`, so every check after that uses
  it with no restart. Then every project is filled once.
- **Fill** (:meth:`NameCheck.refresh`, the daily :meth:`NameCheck.refresh_all`):
  each source the project has (its connected Paddle and Stripe, read only,
  :data:`NameFeeds`) is read in turn. A source that fails says so in plain
  English and the others still run.
- **Email senders** (:meth:`NameCheck.seen`): the name each sender gave, as
  each email arrives (the mailbox reader hands them over; the list keeps only
  the fingerprints, while the email itself keeps the name, blanked with its
  body, so a reply to that sender may greet them by it: ``core.runner.leak``).
  Only people outside our team: the reader leaves out automated and list mail
  and our own domain (``core.sdk.email_triage.from_a_person``), and here a name
  that is a member's own display name is left out too (14 Dec 2026), and so is a well-known service's
  ("Supabase", 30 Dec 2026).
- **Typed names** (:meth:`NameCheck.add_typed`): one per line, fingerprinted in
  the request at once. The text is never stored, logged or audited.

- **Removing names** that were never customers' (14 Dec 2026: "GitHub",
  "Google", our own people's names had made every cloud chat about our own
  tech stack refused). :meth:`NameCheck.remove` takes names off one project's
  list (the server's terminal, ``tools.name_prints_clean``);
  :meth:`NameCheck.remove_not_customers` works out which, from the emails still
  kept; :meth:`NameCheck.remove_names` is the owner's, with their own passkey
  (``REMOVE_CUSTOMER_NAMES``). Only whole-name fingerprints go
  (:func:`whole_prints`). Audited as ``name_check.removed`` with counts only.
  From the dashboard (15 Dec 2026) the owner takes typed names, or the
  senders' names the terminal's ``--automated-senders`` finds, off every
  project's list at once (:meth:`NameCheck.remove_everywhere`), after their own
  passkey signed exactly that change (:meth:`NameCheck.removal_options`).

More names only make every check stricter, so filling needs no passkey;
it is an admin's (``TURN_ON_NAME_CHECK``, ``FILL_NAME_CHECK``). Logs and audit
entries carry counts and codes only. The last fill of each project is read
back from its audit entry (``name_check.filled``), so no table is needed.

- **No customer names** (Chairman, 8 Dec 2026): while the list is empty, email
  replies are held as with no list (:mod:`~agentzaaheen.core.policy.reply_names`).
  :meth:`NameCheck.confirm_no_names` lets the owner say "we have no customer
  names" for the key in use (the owner's alone, with their own passkey:
  ``CONFIRM_NO_CUSTOMER_NAMES``), only while the list is empty;
  :meth:`NameCheck.withdraw_no_names` takes it back at once (an admin's). Both
  are audited (``name_check.no_names_confirmed``, ``name_check.no_names_withdrawn``).
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.llm_gateway import (
    KeyedPrinter,
    NameKey,
    NamePrint,
    PrintKind,
    names_a_service,
    prints_of,
)
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome, DetailValue
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.policy.reply_names import NoNamesRead
from agentzaaheen.core.sdk import SourceError, get_logger, say
from agentzaaheen.core.sdk.email_triage import MailFacts, from_a_person
from agentzaaheen.core.store import (
    AllNamePrints,
    AuditRows,
    Database,
    NamePrints,
    NoNamesRow,
    NoNamesRows,
    StoreError,
    UserRows,
    WorkspaceRow,
    WorkspaceRows,
)
from agentzaaheen.core.store.email import AllEmail, EmailMessages, Mailboxes

TURNED_ON = "name_check.turned_on"
FILLED = "name_check.filled"
EMAIL_NAMES = "name_check.email_names"
TYPED = "name_check.typed"
NO_NAMES_CONFIRMED = "name_check.no_names_confirmed"  # the owner said there are no customer names
NO_NAMES_WITHDRAWN = "name_check.no_names_withdrawn"  # that word was taken back: replies are held again
REMOVED = "name_check.removed"  # names that were never customers' taken off a project's list
REFUSED = "name_check.refresh_refused"  # a Refresh that was not allowed, or came while the check was off
SYSTEM = "system:name-check"  # the daily fill and the mailbox reader act as this
TERMINAL = "system:ops-terminal"  # the server's terminal command (python -m tools.name_prints_clean)
MAX_TYPED_NAMES = 5_000  # lines in one typed batch
MAX_TYPED_CHARS = 200_000  # characters in one typed batch
SOURCE_READ = "name_check.read"  # a source that was read
SOURCE_FAILED = "name_check.source_failed"  # a source that failed in a way it did not name
NOT_SAVED = "name_check.not_saved"  # the names were read but their prints could not be saved
_SOURCE_ID = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


class NameCheckVerdict(StrEnum):
    """How a step on the customer-name check ended. Safe to log, audit and show."""

    DONE = "name_check.done"
    NOT_ALLOWED = "name_check.not_allowed"
    OFF = "name_check.off"  # there is no key yet: turn the check on first
    KEY_UNUSABLE = "name_check.key_unusable"  # a key file is there, but it could not be read
    NO_NAMES = "name_check.no_names"  # the typed box held no line
    TOO_MANY = "name_check.too_many"  # more than MAX_TYPED_NAMES lines or MAX_TYPED_CHARS characters
    HAS_NAMES = "name_check.has_names"  # the list holds names: there is nothing to confirm
    NEEDS_PASSKEY = "name_check.needs_passkey"  # sign it with the owner's own passkey, then send it again
    PASSKEY_FAILED = "name_check.passkey_failed"
    NO_VAULT = "name_check.no_vault"  # no passkeys here to sign with


class NoNamesSigner(Protocol):
    """The owner's own passkey signing one exact change (``PasskeyApprovals`` in real use)."""

    async def step_up_options(self, purpose: str, by: Principal | None = None) -> dict[str, object]:
        """Options to sign exactly ``purpose``, offering only ``by``'s own passkeys."""
        ...

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        """When ``by``'s good signature for exactly ``purpose`` was checked, or ``None``."""
        ...


class KeyFile(Protocol):
    """The name key's file on this machine (``tools.name_prints``'s, in real use)."""

    def make(self) -> bool:
        """Create it if there is none (never overwrite); ``True`` if it was made now. Never raises."""
        ...

    def load(self) -> KeyedPrinter | None:
        """The printer made from it; ``None`` if it is missing or cannot be used. Never raises."""
        ...


class NameFeed(Protocol):
    """One source of one project's customer names (its Paddle, its Stripe), read only."""

    @property
    def source(self) -> str:
        """Our own short id for it (``paddle``, ``stripe``)."""
        ...

    async def customer_names(self) -> list[str]:
        """Every customer name it holds; raises ``SourceError`` (or anything) when it cannot be read."""
        ...


type NameFeeds = Callable[[UUID], Awaitable[Sequence[NameFeed]]]


async def no_feeds(_workspace_id: UUID) -> Sequence[NameFeed]:
    """No connected source anywhere (a dashboard with no connections)."""
    return ()


@dataclass(frozen=True)
class SourceFill:
    """What one source gave in one fill: how it went (a code), names read, and new prints saved."""

    source: str
    outcome: str
    names: int
    new: int


@dataclass(frozen=True)
class TypedCount:
    """What a typed batch gave: lines read, fingerprints made, and how many of those were new."""

    names: int
    prints: int
    new: int


@dataclass(frozen=True)
class RemovedCount:
    """What a removal gave: names read, their whole-name fingerprints, and how many went (or would)."""

    names: int
    prints: int
    removed: int


_NONE_REMOVED = RemovedCount(0, 0, 0)


def _lines(names: Iterable[str]) -> list[str]:
    """Each name once, trimmed, in the order given; blank lines dropped."""
    return list(dict.fromkeys(name.strip() for name in names if name.strip()))


def whole_prints(names: Iterable[str], printer: KeyedPrinter) -> set[NamePrint]:
    """The fingerprints of ``names`` written whole (case and accents ignored), without first-word hints.

    Two names are the same name when they share one of these. Taking them off the list stops every match
    the name made: a first-word hint alone never matches (it only says which whole names to try), and it is
    shared by every name that starts with the same word ("Grace Example" and "Grace Other"), so it stays.
    """
    return {p for p in prints_of(names, printer) if p.kind is not PrintKind.FIRST}


@dataclass(frozen=True)
class ProjectNames:
    """One project's side of the check: counts and times only, never a name."""

    workspace: WorkspaceRow
    prints: int
    refreshed_at: datetime | None
    sources: tuple[SourceFill, ...]
    email_at: datetime | None  # when names of email senders last added new prints
    typed_at: datetime | None  # when names were last typed in


@dataclass(frozen=True)
class NameCheckStatus:
    """Whether the check is on, each active project's counts, and where the whole list stands.

    ``codes``: the fingerprints email replies are checked against (every project, archived ones too).
    ``no_names``: the owner's word that there are no customer names, for the key in use (``None``: not given).
    """

    on: bool
    projects: tuple[ProjectNames, ...]
    codes: int = 0
    no_names: NoNamesRow | None = None


def no_names_purpose(tenant_id: UUID, key_id: str) -> str:
    """The challenge's purpose: the owner's word for exactly this tenant and this name key."""
    return f"step:no_customer_names:{tenant_id}:{key_id}"


class NameCheck:
    """One tenant's customer-name check: turn on, fill (sources, email senders, typed names), status."""

    def __init__(  # noqa: PLR0913  # where, the key and its file, where names come from, and the clock
        self,
        database: Callable[[], Awaitable[Database]],
        tenant_id: UUID,
        *,
        key: NameKey,
        key_file: KeyFile,
        feeds: NameFeeds = no_feeds,
        clock: Callable[[], datetime],
        passkeys: Callable[[], Awaitable[NoNamesSigner | None]] | None = None,
    ) -> None:
        self._database = database
        self._tenant = tenant_id
        self._key = key
        self._file = key_file
        self._feeds = feeds
        self._clock = clock
        self._passkeys = passkeys  # the owner's own passkey, for saying there are no customer names
        self._no_names = NoNamesRead(database, tenant_id, key)
        self._lock = asyncio.Lock()  # one fill at a time: the daily one and a button never interleave
        self._log = get_logger("agentzaaheen.name_check")

    @property
    def on(self) -> bool:
        """Whether the check is set up (a key is in use)."""
        return self._key.on

    def connect_feeds(self, feeds: NameFeeds) -> None:
        """Where each project's connected sources come from (wired once the connections are)."""
        self._feeds = feeds

    # ---- reading

    async def status(self) -> NameCheckStatus:
        """Whether the check is on, and each active project's prints, last fill and its sources."""
        db = await self._database()
        printer = self._key.printer
        projects = []
        for workspace in await WorkspaceRows(db.scoped(self._tenant)).workspaces():
            audit = AuditRows(db.scoped(self._tenant))
            filled = await audit.newest(workspace.workspace_id, FILLED)
            email = await audit.newest(workspace.workspace_id, EMAIL_NAMES)
            typed = await audit.newest(workspace.workspace_id, TYPED)
            prints = 0
            if printer is not None:
                prints = await NamePrints(db.scoped(self._tenant, workspace.workspace_id)).count(
                    printer.key_id
                )
            projects.append(
                ProjectNames(
                    workspace=workspace,
                    prints=prints,
                    refreshed_at=None if filled is None else filled.at,
                    sources=() if filled is None else _fills_of(filled.details),
                    email_at=None if email is None else email.at,
                    typed_at=None if typed is None else typed.at,
                )
            )
        if printer is None:
            return NameCheckStatus(on=False, projects=tuple(projects))
        return NameCheckStatus(
            on=True,
            projects=tuple(projects),
            codes=await self._codes(printer),
            no_names=await self._no_names.confirmed(),
        )

    async def _codes(self, printer: KeyedPrinter) -> int:
        """How many fingerprints email replies are checked against (as the leak check reads them)."""
        db = await self._database()
        return len(await AllNamePrints(db.scoped(self._tenant)).made_with(printer.key_id))

    # ---- the owner's word that there are no customer names (Chairman, 8 Dec 2026)

    async def _confirmable(self, principal: Principal, now: datetime) -> KeyedPrinter | NameCheckVerdict:
        """The key the owner may confirm for now, or why not (as if signing at ``now``)."""
        if not authorize(
            principal.role, Operation.CONFIRM_NO_CUSTOMER_NAMES, Channel.DASHBOARD, step_up_at=now, now=now
        ).allowed:
            return NameCheckVerdict.NOT_ALLOWED
        printer = self._key.printer
        if printer is None:
            return NameCheckVerdict.OFF
        if await self._codes(printer):
            return NameCheckVerdict.HAS_NAMES
        return printer

    async def _signer(self) -> NoNamesSigner | None:
        return None if self._passkeys is None else await self._passkeys()

    async def no_names_options(self, principal: Principal) -> dict[str, object]:
        """Options for the owner's own passkey to confirm there are no customer names; refused if not now."""
        found = await self._confirmable(principal, self._clock())
        if isinstance(found, NameCheckVerdict):
            raise PasskeyError(found.value)
        signer = await self._signer()
        if signer is None:
            raise PasskeyError(NameCheckVerdict.NO_VAULT.value)
        return await signer.step_up_options(no_names_purpose(self._tenant, found.key_id), by=principal)

    async def confirm_no_names(
        self, credential: dict[str, object] | None, principal: Principal
    ) -> NameCheckVerdict:
        """Save the owner's word that there are no customer names, once their own passkey signed it."""
        now = self._clock()
        verdict = await self._confirmed(credential, principal, now)
        if verdict is not NameCheckVerdict.NEEDS_PASSKEY:
            say(self._log, "name_check_no_names_decided", action="confirm", verdict=verdict.value)
            await self._audit(NO_NAMES_CONFIRMED, verdict, principal.actor, now, None, {})
        return verdict

    async def _confirmed(  # noqa: PLR0911  # one return per rule
        self, credential: dict[str, object] | None, principal: Principal, now: datetime
    ) -> NameCheckVerdict:
        found = await self._confirmable(principal, now)
        if isinstance(found, NameCheckVerdict):
            return found
        signer = await self._signer()
        if signer is None or principal.user_id is None:
            return NameCheckVerdict.NO_VAULT
        if credential is None:
            return NameCheckVerdict.NEEDS_PASSKEY
        signed = await signer.step_up(no_names_purpose(self._tenant, found.key_id), credential, by=principal)
        if signed is None:
            return NameCheckVerdict.PASSKEY_FAILED
        # Judged again at the signature (made after this request began): still the owner, with a fresh
        # signature, the same key, and still no names (a name added meanwhile makes the word moot).
        if not authorize(
            principal.role,
            Operation.CONFIRM_NO_CUSTOMER_NAMES,
            Channel.DASHBOARD,
            step_up_at=signed,
            now=max(self._clock(), signed),
        ).allowed:
            return NameCheckVerdict.NOT_ALLOWED
        again = await self._confirmable(principal, signed)
        if isinstance(again, NameCheckVerdict):
            return again
        if again.key_id != found.key_id:
            return NameCheckVerdict.OFF
        row = NoNamesRow(key_id=found.key_id, confirmed_by=principal.actor, confirmed_at=now)
        await NoNamesRows((await self._database()).scoped(self._tenant)).put(row, step_up_at=signed)
        return NameCheckVerdict.DONE

    async def withdraw_no_names(self, principal: Principal) -> NameCheckVerdict:
        """Take back the word that there are no customer names: while the list is empty, replies are held."""
        now = self._clock()
        removed = False
        if not self._may(principal, Operation.WITHDRAW_NO_CUSTOMER_NAMES, now):
            verdict = NameCheckVerdict.NOT_ALLOWED
        else:
            verdict = NameCheckVerdict.DONE
            removed = await NoNamesRows((await self._database()).scoped(self._tenant)).clear()
        say(self._log, "name_check_no_names_decided", action="withdraw", verdict=verdict.value)
        await self._audit(NO_NAMES_WITHDRAWN, verdict, principal.actor, now, None, {"removed": removed})
        return verdict

    # ---- turning it on

    async def turn_on(self, principal: Principal) -> NameCheckVerdict:
        """Make the key (once), use it at once, then fill every project. Already on: fill again."""
        now = self._clock()
        made = False
        if not self._may(principal, Operation.TURN_ON_NAME_CHECK, now):
            verdict = NameCheckVerdict.NOT_ALLOWED
        else:
            async with self._lock:
                verdict = NameCheckVerdict.DONE
                if not self._key.on:
                    made = self._file.make()
                    printer = self._file.load()
                    if printer is None:
                        verdict = NameCheckVerdict.KEY_UNUSABLE
                    else:
                        self._key.use(printer)
        say(self._log, "name_check_turned_on", verdict=verdict.value, changes=int(made))
        await self._audit(TURNED_ON, verdict, principal.actor, now, None, {"made": made})
        if verdict is NameCheckVerdict.DONE:
            await self.refresh_all(actor=principal.actor)
        return verdict

    # ---- filling

    async def refresh(self, workspace: WorkspaceRow, principal: Principal) -> NameCheckVerdict:
        """Read the project's sources again now (the Refresh button)."""
        now = self._clock()
        if not self._may(principal, Operation.FILL_NAME_CHECK, now):
            await self._audit(REFUSED, NameCheckVerdict.NOT_ALLOWED, principal.actor, now, workspace, {})
            return NameCheckVerdict.NOT_ALLOWED
        printer = self._key.printer
        if printer is None:
            await self._audit(REFUSED, NameCheckVerdict.OFF, principal.actor, now, workspace, {})
            return NameCheckVerdict.OFF
        async with self._lock:
            await self._fill(workspace, printer, principal.actor)
        return NameCheckVerdict.DONE

    async def refresh_all(self, *, actor: str = SYSTEM) -> int:
        """Fill every active project from its sources (daily, and at turn-on); how many were filled."""
        printer = self._key.printer
        if printer is None:
            return 0
        db = await self._database()
        workspaces = await WorkspaceRows(db.scoped(self._tenant)).workspaces()
        async with self._lock:
            for workspace in workspaces:
                await self._fill(workspace, printer, actor)
        return len(workspaces)

    async def seen(self, workspace_id: UUID, names: Sequence[str]) -> int:
        """Fingerprint the names email senders gave (the mailbox reader, as emails arrive); new prints.

        Quiet while the check is off. A name that is a member's own display name is left out (our own
        people are never customers), and so is a well-known service's. The names are dropped as
        soon as they are fingerprinted.
        """
        printer = self._key.printer
        if printer is None or not names:
            return 0
        now = self._clock()
        db = await self._database()
        ours = whole_prints(await self._members(db), printer)  # our own people are never customers
        kept = [
            name for name in names if not names_a_service(name) and not whole_prints([name], printer) & ours
        ]
        prints = prints_of(kept, printer)
        rows = NamePrints(db.scoped(self._tenant, workspace_id))
        new = await rows.add(((p.kind.value, p.print) for p in prints), key_id=printer.key_id, at=now)
        say(
            self._log,
            "name_check_email_names",
            count=len(prints),
            changes=new,
            skipped=len(names) - len(kept),
        )
        if new:
            details: dict[str, DetailValue] = {"names": len(names), "prints": len(prints), "new": new}
            await self._ledger_record(EMAIL_NAMES, NameCheckVerdict.DONE, SYSTEM, now, workspace_id, details)
        return new

    async def add_typed(
        self, workspace: WorkspaceRow, text: str, principal: Principal
    ) -> tuple[NameCheckVerdict, TypedCount]:
        """Fingerprint names typed one per line, at once; only the counts are kept or said."""
        now = self._clock()
        lines = list(dict.fromkeys(line.strip() for line in text.splitlines() if line.strip()))
        verdict, counted = await self._typed(workspace, lines, principal, now)
        del lines  # the names go no further than this request
        say(self._log, "name_check_typed", verdict=verdict.value, count=counted.names, changes=counted.new)
        details: dict[str, DetailValue] = {
            "names": counted.names,
            "prints": counted.prints,
            "new": counted.new,
        }
        await self._audit(TYPED, verdict, principal.actor, now, workspace, details)
        return verdict, counted

    async def _typed(
        self, workspace: WorkspaceRow, lines: list[str], principal: Principal, now: datetime
    ) -> tuple[NameCheckVerdict, TypedCount]:
        none = TypedCount(0, 0, 0)
        if not self._may(principal, Operation.FILL_NAME_CHECK, now):
            return NameCheckVerdict.NOT_ALLOWED, none
        printer = self._key.printer
        if printer is None:
            return NameCheckVerdict.OFF, none
        if not lines:
            return NameCheckVerdict.NO_NAMES, none
        if len(lines) > MAX_TYPED_NAMES or sum(len(line) for line in lines) > MAX_TYPED_CHARS:
            return NameCheckVerdict.TOO_MANY, TypedCount(len(lines), 0, 0)
        prints = prints_of(lines, printer)
        rows = NamePrints((await self._database()).scoped(self._tenant, workspace.workspace_id))
        new = await rows.add(((p.kind.value, p.print) for p in prints), key_id=printer.key_id, at=now)
        return NameCheckVerdict.DONE, TypedCount(len(lines), len(prints), new)

    # ---- taking names that were never customers' off the list (14 Dec 2026)

    async def remove_names(
        self, workspace: WorkspaceRow, text: str, principal: Principal, *, step_up_at: datetime | None
    ) -> tuple[NameCheckVerdict, RemovedCount]:
        """Take names typed one per line off one project's list: the owner's, with their own passkey."""
        now = self._clock()
        if not authorize(
            principal.role, Operation.REMOVE_CUSTOMER_NAMES, Channel.DASHBOARD, step_up_at=step_up_at, now=now
        ).allowed:
            await self._said_removed(workspace.workspace_id, NameCheckVerdict.NOT_ALLOWED, _NONE_REMOVED,
                                     principal.actor, now, dry_run=False)  # fmt: skip
            return NameCheckVerdict.NOT_ALLOWED, _NONE_REMOVED
        return await self.remove(workspace.workspace_id, text.splitlines(), actor=principal.actor)

    async def remove(
        self, workspace_id: UUID, names: Sequence[str], *, actor: str = TERMINAL, dry_run: bool = False
    ) -> tuple[NameCheckVerdict, RemovedCount]:
        """Take ``names`` off one project's list, for code that already holds the database (the terminal).

        Only their whole-name fingerprints go (:func:`whole_prints`). With ``dry_run`` nothing changes and
        nothing is audited: the count says how many would go. Only counts are said or audited, never a name.
        """
        now = self._clock()
        lines = _lines(names)
        verdict, counted = await self._removed(workspace_id, lines, dry_run)
        del lines  # the names go no further than this call
        await self._said_removed(workspace_id, verdict, counted, actor, now, dry_run=dry_run)
        return verdict, counted

    async def remove_not_customers(
        self, workspace_id: UUID, *, actor: str = TERMINAL, dry_run: bool = False
    ) -> tuple[NameCheckVerdict, RemovedCount]:
        """Take off one project's list the names it learned from people and mail that are not customers.

        Read from the emails still kept there (their bodies' 30 days): each name given on mail no person
        outside our team wrote (:func:`~agentzaaheen.core.sdk.email_triage.from_a_person`: automated mail,
        list mail, our own address or domain, or any mailbox the tenant connected), unless a person
        outside our team gave that same name on another email; and our own people's display names.
        """
        printer = self._key.printer
        names: list[str] = []
        if printer is not None:
            db = await self._database()
            here = db.scoped(self._tenant, workspace_id)
            own = await Mailboxes(here).addresses()
            ours = await AllEmail(db.scoped(self._tenant)).addresses()  # every workspace's mailboxes
            people: list[str] = []
            machines: list[str] = []
            for row in await EmailMessages(here).senders():
                facts = MailFacts(sender=row.sender, subject="", body=None, auto_submitted=row.auto_submitted,
                                  list_id=row.list_id, precedence=row.precedence)  # fmt: skip
                (people if from_a_person(facts, own, ours=ours) else machines).append(row.sender_name)
            by_people = whole_prints(people, printer)
            names = [name for name in machines if not whole_prints([name], printer) & by_people]
            names += await self._members(db)
        return await self.remove(workspace_id, names, actor=actor, dry_run=dry_run)

    # ---- the owner takes names off every project's list from the dashboard (15 Dec 2026)

    def _removable(
        self, principal: Principal, text: str | None, now: datetime
    ) -> KeyedPrinter | NameCheckVerdict:
        """The key names may be taken off with now (as if signing at ``now``), or why not."""
        if not authorize(
            principal.role, Operation.REMOVE_CUSTOMER_NAMES, Channel.DASHBOARD, step_up_at=now, now=now
        ).allowed:
            return NameCheckVerdict.NOT_ALLOWED
        printer = self._key.printer
        if printer is None:
            return NameCheckVerdict.OFF
        if text is not None:
            lines = _lines(text.splitlines())
            if not lines:
                return NameCheckVerdict.NO_NAMES
            if len(lines) > MAX_TYPED_NAMES or sum(len(line) for line in lines) > MAX_TYPED_CHARS:
                return NameCheckVerdict.TOO_MANY
        return printer

    def _removal_purpose(self, printer: KeyedPrinter, text: str | None) -> str:
        """The challenge's purpose: exactly these names (their fingerprints, never the names) and this key.

        ``text`` ``None``: the senders' way (the names are worked out here, so only the way is named).
        """
        digest = hashlib.sha256(printer.key_id.encode())
        if text is None:
            digest.update(b"\x00senders")
        else:
            found = whole_prints(_lines(text.splitlines()), printer)
            for kind, value in sorted((p.kind.value, p.print) for p in found):
                digest.update(b"\x00" + kind.encode() + b"\x00" + value)
        return f"step:remove_names:{self._tenant}:{digest.hexdigest()[:32]}"

    async def removal_options(self, text: str | None, principal: Principal) -> dict[str, object]:
        """Options for the owner's own passkey to take these names (or the senders') off every list."""
        found = self._removable(principal, text, self._clock())
        if isinstance(found, NameCheckVerdict):
            raise PasskeyError(found.value)
        signer = await self._signer()
        if signer is None:
            raise PasskeyError(NameCheckVerdict.NO_VAULT.value)
        return await signer.step_up_options(self._removal_purpose(found, text), by=principal)

    async def remove_everywhere(
        self, text: str | None, credential: dict[str, object] | None, principal: Principal
    ) -> tuple[NameCheckVerdict, RemovedCount]:
        """Take names off every project's list (archived ones too), once the owner's own passkey signed it.

        ``text``: names typed one per line; ``None``: the names automated, list and own mail gave, and our
        own people's (:meth:`remove_not_customers`). Each project's removal is audited on its own
        (``name_check.removed``, counts only); a refusal is audited once, for no project.
        """
        now = self._clock()
        how = "senders" if text is None else "typed"
        verdict = await self._signed_removal(text, credential, principal, now)
        if verdict is not NameCheckVerdict.DONE:
            if verdict is not NameCheckVerdict.NEEDS_PASSKEY:
                say(self._log, "name_check_removed_everywhere", verdict=verdict.value, how=how, count=0,
                    removed=0, checked=0)  # fmt: skip
                await self._audit(REMOVED, verdict, principal.actor, now, None, {"names": 0, "removed": 0})
            return verdict, _NONE_REMOVED
        rows = WorkspaceRows((await self._database()).scoped(self._tenant))
        projects = [*await rows.workspaces(), *await rows.archived()]
        names = prints = removed = 0
        for project in projects:
            if text is None:
                ended, counted = await self.remove_not_customers(project.workspace_id, actor=principal.actor)
                names += counted.names
            else:
                typed = text.splitlines()
                ended, counted = await self.remove(project.workspace_id, typed, actor=principal.actor)
                names = max(names, counted.names)
            if ended is NameCheckVerdict.OFF:  # the key was taken away meanwhile: nothing more can go
                verdict = ended
                break
            prints, removed = prints + counted.prints, removed + counted.removed
        say(self._log, "name_check_removed_everywhere", verdict=verdict.value, how=how, count=names,
            removed=removed, checked=len(projects))  # fmt: skip
        return verdict, RemovedCount(names, prints, removed)

    async def _signed_removal(  # noqa: PLR0911  # one return per rule
        self, text: str | None, credential: dict[str, object] | None, principal: Principal, now: datetime
    ) -> NameCheckVerdict:
        found = self._removable(principal, text, now)
        if isinstance(found, NameCheckVerdict):
            return found
        signer = await self._signer()
        if signer is None or principal.user_id is None:
            return NameCheckVerdict.NO_VAULT
        if credential is None:
            return NameCheckVerdict.NEEDS_PASSKEY
        signed = await signer.step_up(self._removal_purpose(found, text), credential, by=principal)
        if signed is None:
            return NameCheckVerdict.PASSKEY_FAILED
        # Judged again at the signature (made after this request began): still the owner, with a fresh
        # signature, and the same key.
        if not authorize(
            principal.role,
            Operation.REMOVE_CUSTOMER_NAMES,
            Channel.DASHBOARD,
            step_up_at=signed,
            now=max(self._clock(), signed),
        ).allowed:
            return NameCheckVerdict.NOT_ALLOWED
        if self._key.printer is None or self._key.printer.key_id != found.key_id:
            return NameCheckVerdict.OFF
        return NameCheckVerdict.DONE

    async def _removed(
        self, workspace_id: UUID, lines: list[str], dry_run: bool
    ) -> tuple[NameCheckVerdict, RemovedCount]:
        printer = self._key.printer
        if printer is None:
            return NameCheckVerdict.OFF, _NONE_REMOVED
        if not lines:
            return NameCheckVerdict.NO_NAMES, _NONE_REMOVED
        if len(lines) > MAX_TYPED_NAMES or sum(len(line) for line in lines) > MAX_TYPED_CHARS:
            return NameCheckVerdict.TOO_MANY, RemovedCount(len(lines), 0, 0)
        pairs = [(p.kind.value, p.print) for p in whole_prints(lines, printer)]
        rows = NamePrints((await self._database()).scoped(self._tenant, workspace_id))
        if dry_run:
            gone = await rows.held(pairs, key_id=printer.key_id)
        else:
            gone = await rows.remove(pairs, key_id=printer.key_id)
        return NameCheckVerdict.DONE, RemovedCount(len(lines), len(pairs), gone)

    async def _said_removed(  # noqa: PLR0913  # where, how it ended, the counts, who, when, and whether for real
        self,
        workspace_id: UUID,
        verdict: NameCheckVerdict,
        counted: RemovedCount,
        actor: str,
        now: datetime,
        *,
        dry_run: bool,
    ) -> None:
        how = "dry run" if dry_run else "removed"
        say(self._log, "name_check_removed", verdict=verdict.value, how=how, count=counted.names,
            removed=counted.removed)  # fmt: skip
        if dry_run:
            return
        details: dict[str, DetailValue] = {
            "verdict": verdict.value,
            "names": counted.names,
            "prints": counted.prints,
            "removed": counted.removed,
        }
        await self._ledger_record(REMOVED, verdict, actor, now, workspace_id, details)

    async def _members(self, db: Database) -> list[str]:
        """Our own people's display names (every person of the tenant)."""
        return [user.display_name for user in await UserRows(db.scoped(self._tenant)).users()]

    async def _fill(
        self, workspace: WorkspaceRow, printer: KeyedPrinter, actor: str
    ) -> tuple[SourceFill, ...]:
        """Read each of the project's sources in turn; one failing never stops the others."""
        now = self._clock()
        try:
            feeds = [
                feed for feed in await self._feeds(workspace.workspace_id) if _SOURCE_ID.match(feed.source)
            ]
        except Exception as exc:  # noqa: BLE001  # without the list there is nothing to read; say so
            say(self._log, "name_check_sources_unlisted", workspace=workspace.slug, kind=type(exc).__name__)
            feeds = []
        rows = NamePrints((await self._database()).scoped(self._tenant, workspace.workspace_id))
        fills = [await self._one(feed, rows, printer, workspace, now) for feed in feeds]
        new = sum(fill.new for fill in fills)
        failing = sum(fill.outcome != SOURCE_READ for fill in fills)
        say(self._log, "name_check_filled", workspace=workspace.slug, checked=len(fills), failing=failing,
            changes=new)  # fmt: skip
        details: dict[str, DetailValue] = {"sources": ",".join(fill.source for fill in fills)}
        for fill in fills[:6]:  # the audit entry holds at most 20 details
            details |= {f"{fill.source}_outcome": fill.outcome, f"{fill.source}_names": fill.names,
                        f"{fill.source}_new": fill.new}  # fmt: skip
        await self._audit(FILLED, NameCheckVerdict.DONE, actor, now, workspace, details)
        return tuple(fills)

    async def _one(
        self, feed: NameFeed, rows: NamePrints, printer: KeyedPrinter, workspace: WorkspaceRow, now: datetime
    ) -> SourceFill:
        source = feed.source
        try:
            names = await feed.customer_names()
        except SourceError as exc:
            say(self._log, "name_check_source_failed", workspace=workspace.slug, source=source,
                code=exc.reason_code)  # fmt: skip
            return SourceFill(source, exc.reason_code, 0, 0)
        except Exception as exc:  # noqa: BLE001  # one source failing must not stop the others
            say(self._log, "name_check_source_failed", workspace=workspace.slug, source=source,
                code=SOURCE_FAILED, kind=type(exc).__name__)  # fmt: skip
            return SourceFill(source, SOURCE_FAILED, 0, 0)
        count = len(names)
        prints = prints_of(names, printer)
        del names  # only the fingerprints go on
        try:
            new = await rows.add(((p.kind.value, p.print) for p in prints), key_id=printer.key_id, at=now)
        except StoreError as exc:
            say(self._log, "name_check_source_failed", workspace=workspace.slug, source=source,
                code=NOT_SAVED, kind=exc.code.value)  # fmt: skip
            return SourceFill(source, NOT_SAVED, count, 0)
        return SourceFill(source, SOURCE_READ, count, new)

    # ---- inside

    def _may(self, principal: Principal, operation: Operation, now: datetime) -> bool:
        return authorize(principal.role, operation, Channel.DASHBOARD, step_up_at=None, now=now).allowed

    async def _audit(  # noqa: PLR0913, PLR0917  # each is a separate audit field
        self,
        action: str,
        verdict: NameCheckVerdict,
        actor: str,
        now: datetime,
        workspace: WorkspaceRow | None,
        details: dict[str, DetailValue],
    ) -> None:
        where = None if workspace is None else workspace.workspace_id
        await self._ledger_record(action, verdict, actor, now, where, {"verdict": verdict.value, **details})

    async def _ledger_record(  # noqa: PLR0913, PLR0917  # each is a separate audit field
        self,
        action: str,
        verdict: NameCheckVerdict,
        actor: str,
        now: datetime,
        workspace_id: UUID | None,
        details: dict[str, DetailValue],
    ) -> None:
        await Ledger(await self._database(), self._tenant).record(
            AuditDraft(
                at=now,
                actor=actor,
                action=action,
                outcome=AuditOutcome.ALLOW if verdict is NameCheckVerdict.DONE else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                project_id=workspace_id,
                details=details,
            )
        )


def _fills_of(details: dict[str, DetailValue]) -> tuple[SourceFill, ...]:
    """The sources of a fill, read back from its audit entry (only our own ids, codes and counts)."""
    listed = details.get("sources")
    if not isinstance(listed, str) or not listed:
        return ()
    out = []
    for source in listed.split(","):
        outcome = details.get(f"{source}_outcome")
        names, new = details.get(f"{source}_names"), details.get(f"{source}_new")
        if not _SOURCE_ID.match(source) or not isinstance(outcome, str):
            continue
        out.append(SourceFill(source, outcome, _count(names), _count(new)))
    return tuple(out)


def _count(value: DetailValue) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


__all__ = [
    "EMAIL_NAMES",
    "FILLED",
    "MAX_TYPED_CHARS",
    "MAX_TYPED_NAMES",
    "NOT_SAVED",
    "NO_NAMES_CONFIRMED",
    "NO_NAMES_WITHDRAWN",
    "REFUSED",
    "REMOVED",
    "SOURCE_FAILED",
    "SOURCE_READ",
    "SYSTEM",
    "TERMINAL",
    "TURNED_ON",
    "TYPED",
    "KeyFile",
    "NameCheck",
    "NameCheckStatus",
    "NameCheckVerdict",
    "NameFeed",
    "NameFeeds",
    "NoNamesSigner",
    "ProjectNames",
    "RemovedCount",
    "SourceFill",
    "TypedCount",
    "no_feeds",
    "no_names_purpose",
    "whole_prints",
]
