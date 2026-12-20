"""Mark all as Not important, on the Email tab's "Needs you" list (19 Dec 2026).

When the triage model rated hundreds of old emails high or severe, marking them one by one is impractical.
**Mark all** marks every email of the workspace that waits for a person
(:data:`~agentzaaheen.core.store.email_report.WAITING_FOR_A_PERSON`, the one definition) and was received at
or before ``before``: the moment the page read the list (``all_waiting.as_of``), so an email that came after
the person looked is never swept. Old ones count too: the list's 7-day window does not limit it. Only "Not
important" may be given in bulk ("Dealt with" says a person handled each one).

The rules, in order (the first that fails is the answer):

- the person may (``MARK_EMAIL_ALL``: an owner's or admin's, from the dashboard, with a fresh passkey);
- the mark is ``not_important`` (``email_marks.bulk_not_important_only``);
- ``before`` is not later than now (``email_marks.bad_time``);
- their own passkey signed exactly this press: the workspace, the mark and ``before``
  (:func:`mark_all_purpose`); without a signed answer it answers ``email_marks.needs_passkey`` and the page
  asks for options to sign it, then sends the same press again with the answer.

All the marks go in one transaction with **one** moment (``marked_at``), at most :data:`MAX_MARK_ALL` a press
(the oldest first; the answer says how many are left), with its audit entry (``email.marked_all``: the mark,
how many and how many are left; never an address or a subject). A refused press is audited too. **Undo**
names that moment and takes back every mark of that press (``MARK_EMAIL``: putting emails back on the list
needs no passkey), audited as ``email.unmarked_all``. The emails' class never changes.

:meth:`MarkAll.counts` gives the page the numbers for its confirm words: how many, how many from the list's
window and how many older, how many severe. Log lines name codes and counts only.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from agentzaaheen.core.policy import (
    AuditDraft,
    AuditOutcome,
    Channel,
    Ledger,
    Operation,
    Principal,
    authorize,
    may_on_dashboard,
)
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database
from agentzaaheen.core.store.connections import AuditBuild
from agentzaaheen.core.store.db import Scoped
from agentzaaheen.core.store.email_marks import MAX_MARK_ALL, EmailMark, EmailMarks, MarkedAll

MARK_ALL_ACTION = "email.marked_all"
UNDO_ALL_ACTION = "email.unmarked_all"
NOT_ALLOWED = "email_marks.not_allowed"
MARKED_ALL = "email_marks.marked_all"
NOTHING_WAITING = "email_marks.nothing_waiting"  # nothing waited up to that moment (or it was marked already)
NEEDS_PASSKEY = "email_marks.needs_passkey"  # sign exactly this press with your passkey, then send it again
PASSKEY_FAILED = "email_marks.passkey_failed"
ONLY_NOT_IMPORTANT = "email_marks.bulk_not_important_only"
BAD_TIME = "email_marks.bad_time"  # ``before`` is later than now
UNDONE_ALL = "email_marks.unmarked_all"
NONE_TO_UNDO = "email_marks.none_to_undo"  # that press of this person's marked nothing still kept here


def mark_all_purpose(workspace_id: UUID, mark: EmailMark, before: datetime) -> str:
    """The challenge's purpose: this workspace, this mark, up to exactly this moment (in UTC).

    The moment is written in lowercase with a ``z`` (never ``+00:00``): a passkey purpose may hold only the
    characters :data:`agentzaaheen.core.auth.passkeys._PURPOSE` allows: no ``+``, no capitals.
    """
    moment = before.astimezone(UTC).strftime("%Y-%m-%dt%H:%M:%S.%fz")
    return f"step:email:mark_all:{workspace_id}:{mark.value}:{moment}"


class MarkAllSigner(Protocol):
    """A person's own passkey signing one exact change (``PasskeyApprovals`` in real use)."""

    async def step_up_options(self, purpose: str, by: Principal | None = None) -> dict[str, object]:
        """Options to sign exactly ``purpose``, offering only ``by``'s own passkeys."""
        ...

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        """When ``by``'s good signature for exactly ``purpose`` was checked, or ``None``."""
        ...


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AllWaitingOut(_View):
    """What Mark all would take off the list now: the confirm step's numbers (emails, repeats each count)."""

    as_of: datetime  # send it back as ``before``: emails received after it are never swept
    total: int = Field(ge=0)
    recent: int = Field(ge=0)  # received within the list's window
    older: int = Field(ge=0)
    severe: int = Field(ge=0)  # L4
    limit: int = Field(gt=0)  # at most this many a press, the oldest first


class MarkAllOptionsIn(_View):
    """The press to sign: the mark and up to when."""

    mark: EmailMark
    before: AwareDatetime


class MarkAllIn(MarkAllOptionsIn):
    """The press, with the passkey's signed answer for exactly it."""

    credential: dict[str, Any] | None = None


class UndoAllIn(_View):
    """Undo names the press by its moment (``marked_at`` from its answer)."""

    marked_at: AwareDatetime


@dataclass(frozen=True)
class MarkAllResult:
    """How a press (or its Undo) ended, how many emails it took (or put back), and how many are left."""

    verdict: str
    marked: int = 0
    remaining: int = 0
    at: datetime | None = None  # the moment of the marks made (None when none were)


class MarkAll:
    """One tenant's Mark all and its Undo, on its database (opened on first use)."""

    def __init__(
        self,
        database: Callable[[], Awaitable[Database]],
        tenant_id: UUID,
        *,
        passkeys: Callable[[], Awaitable[MarkAllSigner]] | None,
        clock: Callable[[], datetime],
        window: timedelta,
    ) -> None:
        self._database = database
        self._tenant = tenant_id
        self._passkeys = passkeys
        self._clock = clock
        self._window = window
        self._log = get_logger("agentzaaheen.email")

    @property
    def signs(self) -> bool:
        """Whether passkeys can sign a press here at all (the chat's own desk has none)."""
        return self._passkeys is not None

    @staticmethod
    def may(principal: Principal, at: datetime) -> bool:
        """Whether this person may mark all on the dashboard, with a passkey signed at ``at``."""
        return may_on_dashboard(principal.role, Operation.MARK_EMAIL_ALL, at)

    async def counts(self, scope: Scoped, now: datetime) -> AllWaitingOut:
        """What a press now would take off the list (``scope``: the workspace the list is read in)."""
        found = await EmailMarks(scope).waiting_before(before=now, recent_since=now - self._window)
        return AllWaitingOut(
            as_of=now, total=found.total, recent=found.recent, older=found.older, severe=found.severe,
            limit=MAX_MARK_ALL,
        )  # fmt: skip

    async def _signer_for(
        self, principal: Principal, mark: EmailMark, before: datetime, now: datetime
    ) -> MarkAllSigner | str:
        """The person's passkeys to sign this press with; or why it may not be signed (a code)."""
        if not self.may(principal, now) or self._passkeys is None:
            return NOT_ALLOWED
        if mark is not EmailMark.NOT_IMPORTANT:
            return ONLY_NOT_IMPORTANT
        if before > now:
            return BAD_TIME
        return await self._passkeys()

    async def options(
        self, workspace_id: UUID, principal: Principal, mark: EmailMark, before: datetime
    ) -> tuple[str | None, dict[str, object]]:
        """Options for the person's own passkey to sign exactly this press; or why it may not be signed."""
        found = await self._signer_for(principal, mark, before, self._clock())
        if isinstance(found, str):
            return found, {}
        return None, await found.step_up_options(mark_all_purpose(workspace_id, mark, before), by=principal)

    async def mark_all(
        self,
        workspace_id: UUID,
        principal: Principal,
        mark: EmailMark,
        before: datetime,
        credential: dict[str, object] | None,
    ) -> MarkAllResult:
        """Mark every email waiting up to ``before``, once their passkey signed exactly that (audited)."""
        now = self._clock()
        found = await self._signer_for(principal, mark, before, now)
        if isinstance(found, str):
            refused: str | None = found
        elif credential is None:
            return MarkAllResult(NEEDS_PASSKEY)  # nothing was signed yet: not audited
        else:
            refused = await self._signed(
                found, mark_all_purpose(workspace_id, mark, before), credential, principal
            )
        db = await self._database()
        ledger = Ledger(db, self._tenant)
        if refused is not None:
            await ledger.record(self._draft(workspace_id, principal, mark, refused, MarkedAll(0, 0), now))
            self._said(workspace_id, principal, refused, MarkedAll(0, 0))
            return MarkAllResult(refused)

        def audit(done: MarkedAll) -> AuditBuild:
            return ledger.chained(self._draft(workspace_id, principal, mark, _verdict(done), done, now))

        done = await EmailMarks(db.scoped(self._tenant, workspace_id)).mark_all(
            mark, before=before, by=principal.actor, at=now, audit=audit
        )
        self._said(workspace_id, principal, _verdict(done), done)
        return MarkAllResult(_verdict(done), done.marked, done.remaining, now if done.marked else None)

    async def _signed(
        self, signer: MarkAllSigner, purpose: str, credential: dict[str, object], principal: Principal
    ) -> str | None:
        """``None`` when the person's own passkey signed exactly ``purpose`` just now; else why not."""
        signed = await signer.step_up(purpose, credential, by=principal)
        if signed is None:
            return PASSKEY_FAILED
        # Judged again at the signature: still an owner or admin, with a fresh signature.
        if not authorize(
            principal.role,
            Operation.MARK_EMAIL_ALL,
            Channel.DASHBOARD,
            step_up_at=signed,
            now=max(self._clock(), signed),
        ).allowed:
            return NOT_ALLOWED
        return None

    async def undo(self, workspace_id: UUID, principal: Principal, marked_at: datetime) -> MarkAllResult:
        """Take back every mark of this person's press at ``marked_at``, if they may mark (audited)."""
        now = self._clock()
        db = await self._database()
        ledger = Ledger(db, self._tenant)

        def entry(verdict: str, count: int) -> AuditDraft:
            return AuditDraft(
                at=now,
                actor=principal.actor,
                action=UNDO_ALL_ACTION,
                outcome=AuditOutcome.DENY if verdict == NOT_ALLOWED else AuditOutcome.ALLOW,
                reason_code=verdict,
                correlation_id=uuid4(),
                project_id=workspace_id,
                target_ref=f"project:{workspace_id}",
                details={"count": count},
            )

        if not authorize(
            principal.role, Operation.MARK_EMAIL, Channel.DASHBOARD, step_up_at=None, now=now
        ).allowed:
            await ledger.record(entry(NOT_ALLOWED, 0))
            say(self._log, "email_unmarked_all", actor=principal.actor, count=0,
                project_id=str(workspace_id), verdict=NOT_ALLOWED)  # fmt: skip
            return MarkAllResult(NOT_ALLOWED)
        taken = await EmailMarks(db.scoped(self._tenant, workspace_id)).unmark_click(
            at=marked_at,
            by=principal.actor,
            audit=lambda n: ledger.chained(entry(UNDONE_ALL if n else NONE_TO_UNDO, n)),
        )
        verdict = UNDONE_ALL if taken else NONE_TO_UNDO
        say(self._log, "email_unmarked_all", actor=principal.actor, count=taken,
            project_id=str(workspace_id), verdict=verdict)  # fmt: skip
        return MarkAllResult(verdict, taken)

    def _said(self, workspace_id: UUID, principal: Principal, verdict: str, done: MarkedAll) -> None:
        say(
            self._log,
            "email_marked_all",
            actor=principal.actor,
            count=done.marked,
            waiting=done.remaining,
            project_id=str(workspace_id),
            verdict=verdict,
        )

    @staticmethod
    def _draft(  # noqa: PLR0913, PLR0917  # where, who, the mark, how it ended, what was done, when
        workspace_id: UUID,
        principal: Principal,
        mark: EmailMark,
        verdict: str,
        done: MarkedAll,
        now: datetime,
    ) -> AuditDraft:
        return AuditDraft(
            at=now,
            actor=principal.actor,
            action=MARK_ALL_ACTION,
            outcome=AuditOutcome.ALLOW if verdict in {MARKED_ALL, NOTHING_WAITING} else AuditOutcome.DENY,
            reason_code=verdict,
            correlation_id=uuid4(),
            project_id=workspace_id,
            target_ref=f"project:{workspace_id}",
            details={"mark": mark.value, "count": done.marked, "remaining": done.remaining},
        )


def _verdict(done: MarkedAll) -> str:
    return MARKED_ALL if done.marked else NOTHING_WAITING


__all__ = [
    "BAD_TIME",
    "MARKED_ALL",
    "MARK_ALL_ACTION",
    "NEEDS_PASSKEY",
    "NONE_TO_UNDO",
    "NOTHING_WAITING",
    "NOT_ALLOWED",
    "ONLY_NOT_IMPORTANT",
    "PASSKEY_FAILED",
    "UNDONE_ALL",
    "UNDO_ALL_ACTION",
    "AllWaitingOut",
    "MarkAll",
    "MarkAllIn",
    "MarkAllOptionsIn",
    "MarkAllResult",
    "MarkAllSigner",
    "UndoAllIn",
    "mark_all_purpose",
]
