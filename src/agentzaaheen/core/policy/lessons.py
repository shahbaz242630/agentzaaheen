"""Lessons agents learn from "Not important" marks: proposed by code, decided by a person (ADR-050 slice 1).

Nothing becomes active on its own. :class:`LessonDesk`:

- :meth:`~LessonDesk.round` (the daily job, one workspace): proposes new **candidates**, at most
  :data:`NEW_PER_WEEK` a week, and re-checks the active ones
  (:func:`~agentzaaheen.core.policy.lesson_round.daily_round`);
- owners and admins read the lessons and their evidence (``READ_EMAIL_DRAFT``: the card shows sender
  domains and the emails' subjects) and decide (``MARK_EMAIL``: accept, with or without an edit, set
  aside, switch off, switch on, delete, export); members may not. No passkey: slice 1 makes only
  ``trusted`` lessons, and a lesson only *suggests*. Accept and switch on re-check the threshold first
  (``lesson.evidence_gone``). An edited sentence passes :func:`text_problem` (300 characters, no control
  characters, no links, no email address or other customer detail, none of our customers' names: G24);
- :meth:`~LessonDesk.dismiss` records "Not this one" on a suggestion.

Every change, and every refusal, is audited (``lesson.*``) and said in plain words, with codes and counts
only: never an address, a domain or a subject.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from agentzaaheen.core.llm_gateway import KnownNames, NameSource, customer_details_in
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.lesson_round import NEW_PER_WEEK, SYSTEM, RoundDone, daily_round
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database, WorkspaceRow
from agentzaaheen.core.store.lesson_groups import groups_of
from agentzaaheen.core.store.lessons import EvidenceRow, Lesson, Lessons, LessonStatus

MAX_TEXT = 300
READ = Operation.READ_EMAIL_DRAFT  # the card shows sender domains, the evidence the emails' subjects
DECIDE = Operation.MARK_EMAIL  # a lesson only suggests a mark: deciding one is a marker's (an admin's)


class LessonVerdict(StrEnum):
    """How a request about a lesson ended. Safe to log, audit and show."""

    DONE = "lesson.done"
    NOT_ALLOWED = "lesson.not_allowed"  # owners and admins only
    UNKNOWN = "lesson.unknown"
    WRONG_STATUS = "lesson.wrong_status"  # e.g. accepting a lesson that is not a candidate
    EVIDENCE_GONE = "lesson.evidence_gone"  # below the threshold now: marks were taken back or contradicted
    TEXT_REFUSED = "lesson.text_refused"


@dataclass(frozen=True)
class Decided:
    """A verdict, and the lesson as it stands after it (when there is one)."""

    verdict: LessonVerdict
    lesson: Lesson | None = None


def text_problem(text: str, names: KnownNames | None = None) -> str | None:
    """Why a lesson's sentence is refused (a short code), or ``None`` when it may be kept.

    ``names`` is the customer-name list when there is one (G24): a name on it refuses the text.
    """
    if not text.strip() or len(text) > MAX_TEXT:
        return "length"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):  # the control characters
        return "control"
    folded = text.casefold()
    if "://" in folded or "www." in folded:
        return "link"
    if customer_details_in(text) is not None:
        return "customer_detail"
    if names is not None and names.match_in(text) is not None:
        return "customer_name"
    return None


class LessonDesk:
    """One tenant's lessons: proposed by the daily round, decided by owners and admins."""

    def __init__(
        self,
        database: Callable[[], Awaitable[Database]],
        tenant_id: UUID,
        *,
        clock: Callable[[], datetime],
        names: Callable[[], Awaitable[NameSource | None]] | None = None,
    ) -> None:
        self._database = database
        self._tenant = tenant_id
        self._clock = clock
        self._names = names
        self._log = get_logger("agentzaaheen.lessons")

    def may_read(self, principal: Principal) -> bool:
        """Whether this person may read lessons and their evidence (owners and admins)."""
        return self._may(principal, READ)

    def may_decide(self, principal: Principal) -> bool:
        """Whether this person may accept, set aside, switch off or on, delete and export."""
        return self._may(principal, READ) and self._may(principal, DECIDE)

    def _may(self, principal: Principal, operation: Operation) -> bool:
        now = self._clock()
        return authorize(principal.role, operation, Channel.DASHBOARD, step_up_at=None, now=now).allowed

    async def _rows(self, workspace_id: UUID) -> tuple[Lessons, Ledger]:
        db = await self._database()
        return Lessons(db.scoped(self._tenant, workspace_id)), Ledger(db, self._tenant)

    # ---- reading ---------------------------------------------------------------------------------------

    async def listed(self, workspace_id: UUID, principal: Principal) -> list[Lesson] | None:
        """Every lesson of the workspace for an owner or admin; ``None`` for anyone else."""
        if not self.may_read(principal):
            return None
        rows, _ = await self._rows(workspace_id)
        return await rows.listed()

    async def evidence(
        self, workspace_id: UUID, principal: Principal, lesson_id: UUID
    ) -> tuple[LessonVerdict, list[EvidenceRow]]:
        """The marked emails behind a lesson, for an owner or admin."""
        if not self.may_read(principal):
            return LessonVerdict.NOT_ALLOWED, []
        rows, _ = await self._rows(workspace_id)
        if await rows.one(lesson_id) is None:
            return LessonVerdict.UNKNOWN, []
        return LessonVerdict.DONE, await rows.evidence(lesson_id)

    async def export(self, workspace_id: UUID, principal: Principal) -> list[Lesson] | None:
        """Every lesson, to keep as a file (audited ``lesson.exported``); ``None`` for anyone else."""
        allowed = self.may_decide(principal)
        rows, ledger = await self._rows(workspace_id)
        found = await rows.listed() if allowed else []
        verdict = LessonVerdict.DONE if allowed else LessonVerdict.NOT_ALLOWED
        await ledger.record(
            self._draft("lesson.exported", principal.actor, workspace_id, None, verdict, count=len(found))
        )
        self._said("exported", principal.actor, workspace_id, verdict)
        return found if allowed else None

    # ---- deciding --------------------------------------------------------------------------------------

    async def accept(
        self, workspace_id: UUID, principal: Principal, lesson_id: UUID, text: str | None
    ) -> Decided:
        """Make a candidate active, with its sentence kept or edited; the threshold is re-checked first."""
        text = None if text is None else text.strip()
        problem = None if text is None else await self._text_problem(text)
        return await self._decide(
            workspace_id, principal, lesson_id, action="lesson.accepted", to="active",
            allowed_from=("candidate",), recheck=True, text=text, problem=problem,
        )  # fmt: skip

    async def set_aside(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> Decided:
        """Set a lesson aside: its group is never proposed again (also how a lesson is retired)."""
        return await self._decide(
            workspace_id, principal, lesson_id, action="lesson.set_aside", to="set_aside",
            allowed_from=("candidate", "active", "off"),
        )  # fmt: skip

    async def switch_off(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> Decided:
        """Stop an active lesson's suggestions at once."""
        return await self._decide(
            workspace_id,
            principal,
            lesson_id,
            action="lesson.switched_off",
            to="off",
            allowed_from=("active",),
        )

    async def switch_on(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> Decided:
        """Turn a switched-off lesson back on; the threshold is re-checked first."""
        return await self._decide(
            workspace_id, principal, lesson_id, action="lesson.switched_on", to="active",
            allowed_from=("off",), recheck=True,
        )  # fmt: skip

    async def _decide(  # noqa: PLR0913  # where, who, which, the action and its move, then the checks
        self,
        workspace_id: UUID,
        principal: Principal,
        lesson_id: UUID,
        *,
        action: str,
        to: LessonStatus,
        allowed_from: Sequence[LessonStatus],
        recheck: bool = False,
        text: str | None = None,
        problem: str | None = None,
    ) -> Decided:
        rows, ledger = await self._rows(workspace_id)
        now, actor = self._clock(), principal.actor
        lesson = await rows.one(lesson_id) if self.may_decide(principal) else None
        verdict = await self._refusal(principal, rows, lesson, allowed_from, recheck=recheck, problem=problem)
        if verdict is LessonVerdict.DONE and lesson is not None:
            drafts = [self._draft(action, actor, workspace_id, lesson_id, verdict)]
            if text is not None and text != lesson.text:
                drafts.append(self._draft("lesson.edited", actor, workspace_id, lesson_id, verdict))
            moved = await rows.move(
                lesson_id, to=to, allowed_from=allowed_from, by=actor, at=now, text=text,
                audits=[ledger.chained(d) for d in drafts],
            )  # fmt: skip
            verdict = LessonVerdict.DONE if moved else LessonVerdict.WRONG_STATUS
        if verdict is not LessonVerdict.DONE:
            extra = {"problem": problem} if problem is not None else {}
            await ledger.record(self._draft(action, actor, workspace_id, lesson_id, verdict, **extra))
        self._said(action.removeprefix("lesson."), actor, workspace_id, verdict)
        return Decided(verdict, await rows.one(lesson_id) if verdict is LessonVerdict.DONE else lesson)

    async def _refusal(  # noqa: PLR0911, PLR0913  # one return per refusal, in the order they are checked
        self,
        principal: Principal,
        rows: Lessons,
        lesson: Lesson | None,
        allowed_from: Sequence[LessonStatus],
        *,
        recheck: bool,
        problem: str | None,
    ) -> LessonVerdict:
        if not self.may_decide(principal):
            return LessonVerdict.NOT_ALLOWED
        if lesson is None:
            return LessonVerdict.UNKNOWN
        if lesson.status not in allowed_from:
            return LessonVerdict.WRONG_STATUS
        if problem is not None:
            return LessonVerdict.TEXT_REFUSED
        if not recheck:
            return LessonVerdict.DONE
        group = groups_of(await rows.facts()).get(lesson.group_hash)
        if group is None or not group.qualifies:
            return LessonVerdict.EVIDENCE_GONE
        await rows.add_evidence(lesson.id, (f.message_id for f in group.evidence))
        return LessonVerdict.DONE

    async def delete(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> LessonVerdict:
        """Delete a lesson with its evidence and uses (audited ``lesson.deleted``)."""
        rows, ledger = await self._rows(workspace_id)
        actor = principal.actor
        verdict = LessonVerdict.DONE if self.may_decide(principal) else LessonVerdict.NOT_ALLOWED
        if verdict is LessonVerdict.DONE:
            entry = ledger.chained(self._draft("lesson.deleted", actor, workspace_id, lesson_id, verdict))
            if not await rows.delete(lesson_id, audit=entry):
                verdict = LessonVerdict.UNKNOWN
        if verdict is not LessonVerdict.DONE:
            await ledger.record(self._draft("lesson.deleted", actor, workspace_id, lesson_id, verdict))
        self._said("deleted", actor, workspace_id, verdict)
        return verdict

    async def dismiss(
        self, workspace_id: UUID, principal: Principal, lesson_id: UUID, message_id: UUID
    ) -> LessonVerdict:
        """Not this one, on a suggestion: recorded once per email, and the lesson counts a contradiction."""
        rows, ledger = await self._rows(workspace_id)
        actor = principal.actor
        lesson = await rows.one(lesson_id) if self.may_decide(principal) else None
        if not self.may_decide(principal):
            verdict = LessonVerdict.NOT_ALLOWED
        elif lesson is None:
            verdict = LessonVerdict.UNKNOWN
        elif lesson.status != "active":
            verdict = LessonVerdict.WRONG_STATUS
        else:
            verdict = LessonVerdict.DONE
            draft = self._draft(
                "lesson.dismissed", actor, workspace_id, lesson_id, verdict, message=message_id
            )
            await rows.record_use(
                lesson_id, message_id, "dismissed", by=actor, at=self._clock(), audit=ledger.chained(draft)
            )  # recorded already (or not an email here): nothing more to count
        if verdict is not LessonVerdict.DONE:
            await ledger.record(
                self._draft("lesson.dismissed", actor, workspace_id, lesson_id, verdict, message=message_id)
            )
        self._said("dismissed", actor, workspace_id, verdict)
        return verdict

    async def _text_problem(self, text: str) -> str | None:
        names = None
        if self._names is not None:
            try:
                source = await self._names()
                names = None if source is None else await source.known_names()
            except Exception:  # noqa: BLE001  # without the list the edit cannot be checked: refuse it
                say(self._log, "lesson_names_unreadable")
                return "names_unreadable"
        return text_problem(text, names)

    # ---- the daily round -------------------------------------------------------------------------------

    async def round(self, workspace_id: UUID, slug: str) -> RoundDone:
        """One workspace's daily round (:func:`~agentzaaheen.core.policy.lesson_round.daily_round`).

        ``slug`` is the workspace's address, so the log line names the project in plain words.
        """
        rows, ledger = await self._rows(workspace_id)

        def entry(action: str, lesson_id: UUID, /, **details: int) -> AuditDraft:
            return self._draft(action, SYSTEM, workspace_id, lesson_id, LessonVerdict.DONE, **details)

        done = await daily_round(rows, ledger, self._clock(), entry)
        say(
            self._log, "lesson_round_done", project=slug, project_id=str(workspace_id), count=done.proposed,
            removed=done.back_to_candidate, checked=done.retire_suggested,
        )  # fmt: skip
        return done

    async def round_all(self, workspaces: Sequence[WorkspaceRow]) -> int:
        """The daily round in each workspace in turn; one that fails is said and the others still run."""
        proposed = 0
        for workspace in workspaces:
            try:
                proposed += (await self.round(workspace.workspace_id, workspace.slug)).proposed
            except Exception as exc:  # noqa: BLE001  # one workspace failing must never stop the others
                say(
                    self._log, "lesson_round_failed", project=workspace.slug,
                    project_id=str(workspace.workspace_id), kind=type(exc).__name__,
                )  # fmt: skip
        return proposed

    # ---- audit and logs --------------------------------------------------------------------------------

    def _draft(  # the action, who, where, which, how it ended, and its counts
        self,
        action: str,
        actor: str,
        workspace_id: UUID,
        lesson_id: UUID | None,
        verdict: LessonVerdict,
        **details: str | int | UUID,
    ) -> AuditDraft:
        return AuditDraft(
            at=self._clock(),
            actor=actor,
            action=action,
            outcome=AuditOutcome.ALLOW if verdict is LessonVerdict.DONE else AuditOutcome.DENY,
            reason_code=verdict.value,
            correlation_id=uuid4(),
            project_id=workspace_id,
            target_ref=None if lesson_id is None else f"lesson:{lesson_id}",
            details={k: str(v) if isinstance(v, UUID) else v for k, v in details.items()},
        )

    def _said(self, action: str, actor: str, workspace_id: UUID, verdict: LessonVerdict) -> None:
        say(
            self._log, "lesson_decided", action=action, actor=actor, project_id=str(workspace_id),
            verdict=verdict.value,
        )  # fmt: skip


__all__ = [
    "MAX_TEXT",
    "NEW_PER_WEEK",
    "Decided",
    "LessonDesk",
    "LessonVerdict",
    "RoundDone",
    "text_problem",
]
