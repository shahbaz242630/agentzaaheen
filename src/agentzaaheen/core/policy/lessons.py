"""Lessons agents learn from people's corrections: proposed by code, decided by a person (ADR-050 slices 1-2).

Nothing becomes active on its own. :class:`LessonDesk`:

- :meth:`~LessonDesk.round` (the daily job, one workspace): proposes new **candidates** from "Not important"
  marks (:func:`~agentzaaheen.core.policy.lesson_round.daily_round`) and from corrected work: edited and
  turned-down drafts, chains' and single agents' scheduled results sent back
  (:func:`~agentzaaheen.core.policy.lesson_work_round.work_round`),
  at most :data:`NEW_PER_WEEK` a week together, and re-checks the active ones;
- owners and admins read the lessons and their evidence (``READ_EMAIL_DRAFT``: the cards show sender domains,
  the emails' subjects and the drafts' words) and decide (``MARK_EMAIL``: accept, with or without an edit,
  set aside, switch off, switch on, delete, export, and **teach** a lesson of their own); members may not.
  Accept and switch on re-check the threshold first (``lesson.evidence_gone``). An edited or taught sentence
  passes :func:`text_problem` (300 characters, no control characters, no links, no email address or other
  customer detail, none of our customers' names: G24);
- an **untrusted** lesson (a Board reviewer's words, copied) is accepted by the owner only, with their own
  passkey for exactly that lesson and sentence (``ACCEPT_UNTRUSTED_LESSON``: ``lesson.owner_passkey``,
  ``lesson.needs_passkey``); switching one back on is the owner's too (no passkey: it was signed once);
- :meth:`~LessonDesk.dismiss` records "Not this one" on a suggestion.

Every change, and every refusal, is audited (``lesson.*``) and said in plain words, with codes and counts
only: never an address, a domain, a subject or a draft's words.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

from agentzaaheen.core.llm_gateway import KnownNames, NameSource, customer_details_in
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.lesson_round import NEW_PER_WEEK, SYSTEM, RoundDone, daily_round
from agentzaaheen.core.policy.lesson_work_round import work_round
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database, WorkspaceRow
from agentzaaheen.core.store.lesson_groups import KIND, groups_of
from agentzaaheen.core.store.lesson_work import LessonWork, WorkItem
from agentzaaheen.core.store.lessons import EvidenceRow, Lesson, Lessons, LessonStatus
from agentzaaheen.core.store.work_groups import (
    EMAIL_REPLY,
    PERSON_TAUGHT,
    ROLE_PREFIX,
    WORK_KINDS,
    applies_label,
    role_of,
    work_groups,
)

MAX_TEXT = 300
READ = Operation.READ_EMAIL_DRAFT  # the cards show sender domains, the evidence emails' subjects and drafts
DECIDE = Operation.MARK_EMAIL  # a lesson only advises: deciding one is a marker's (an admin's)
UNTRUSTED = Operation.ACCEPT_UNTRUSTED_LESSON  # the owner's, with their passkey


class LessonVerdict(StrEnum):
    """How a request about a lesson ended. Safe to log, audit and show."""

    DONE = "lesson.done"
    NOT_ALLOWED = "lesson.not_allowed"  # owners and admins only
    UNKNOWN = "lesson.unknown"
    WRONG_STATUS = "lesson.wrong_status"  # e.g. accepting a lesson that is not a candidate
    EVIDENCE_GONE = "lesson.evidence_gone"  # below the threshold now: taken back or contradicted
    TEXT_REFUSED = "lesson.text_refused"
    OWNER_PASSKEY = "lesson.owner_passkey"  # an untrusted lesson: the owner's to accept or switch on
    NEEDS_PASSKEY = "lesson.needs_passkey"  # sign exactly this acceptance with your passkey, then send again
    UNKNOWN_ROLE = "lesson.unknown_role"  # who a taught lesson is for is not an agent role of this project


@dataclass(frozen=True)
class Decided:
    """A verdict, and the lesson as it stands after it (when there is one)."""

    verdict: LessonVerdict
    lesson: Lesson | None = None


@dataclass(frozen=True)
class RoleChoice:
    """Who a lesson can be for in a project: an agent role or the chat's email replies, in plain words."""

    applies_to: str
    label: str


def who_label(applies_to: str, library: RoleLibrary | None) -> str:
    """Who a lesson is for, in plain words: a role by its pack's own title, as the Agents page shows it.

    A role that is not in the library (any more) is named from its id.
    """
    role = role_of(applies_to)
    pack = library.get(role) if library is not None and role is not None else None
    return pack.title if pack is not None else applies_label(applies_to) or applies_to


class LessonSigner(Protocol):
    """A person's own passkey signing one exact change (``PasskeyApprovals`` in real use)."""

    async def step_up_options(self, purpose: str, by: Principal | None = None) -> dict[str, object]:
        """Options to sign exactly ``purpose``, offering only ``by``'s own passkeys."""
        ...

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        """When ``by``'s good signature for exactly ``purpose`` was checked, or ``None``."""
        ...


def accept_purpose(lesson_id: UUID, text: str | None) -> str:
    """The challenge's purpose: accepting this lesson with exactly this sentence (``None``: kept as it is)."""
    said = hashlib.sha256(("" if text is None else text).encode("utf-8")).hexdigest()
    return f"step:lesson:accept:{lesson_id}:{said}"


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


def taught_hash(applies_to: str, lesson_id: UUID) -> str:
    """A taught lesson's ``group_hash``: its own (a person may teach many lessons to one role)."""
    canonical = json.dumps([PERSON_TAUGHT, applies_to, str(lesson_id)], separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class LessonDesk:
    """One tenant's lessons: proposed by the daily round, decided (or taught) by owners and admins."""

    def __init__(  # noqa: PLR0913  # its database and tenant, the clock, and who names, signs and titles
        self,
        database: Callable[[], Awaitable[Database]],
        tenant_id: UUID,
        *,
        clock: Callable[[], datetime],
        names: Callable[[], Awaitable[NameSource | None]] | None = None,
        passkeys: Callable[[], Awaitable[LessonSigner]] | None = None,
        library: RoleLibrary | None = None,
    ) -> None:
        self._database = database
        self._tenant = tenant_id
        self._clock = clock
        self._names = names
        self._passkeys = passkeys
        self._library = library  # the roles' own titles
        self._log = get_logger("agentzaaheen.lessons")

    def may_read(self, principal: Principal) -> bool:
        """Whether this person may read lessons and their evidence (owners and admins)."""
        return self._may(principal, READ)

    def may_decide(self, principal: Principal) -> bool:
        """Whether this person may accept, set aside, switch off or on, delete, export and teach."""
        return self._may(principal, READ) and self._may(principal, DECIDE)

    def _may(self, principal: Principal, operation: Operation) -> bool:
        now = self._clock()
        return authorize(principal.role, operation, Channel.DASHBOARD, step_up_at=None, now=now).allowed

    async def _rows(self, workspace_id: UUID) -> tuple[Lessons, Ledger]:
        db = await self._database()
        return Lessons(db.scoped(self._tenant, workspace_id)), Ledger(db, self._tenant)

    async def _work(self, workspace_id: UUID) -> LessonWork:
        return LessonWork((await self._database()).scoped(self._tenant, workspace_id))

    # ---- reading ---------------------------------------------------------------------------------------

    async def listed(self, workspace_id: UUID, principal: Principal) -> list[Lesson] | None:
        """Every lesson of the workspace for an owner or admin; ``None`` for anyone else."""
        if not self.may_read(principal):
            return None
        rows, _ = await self._rows(workspace_id)
        return await rows.listed()

    async def roles(self, workspace_id: UUID) -> list[RoleChoice]:
        """Who a lesson can be for here: each agent role (in name order), then the chat's email replies."""
        found = [f"{ROLE_PREFIX}{role}" for role in await (await self._work(workspace_id)).roles()]
        return [RoleChoice(x, who_label(x, self._library)) for x in (*found, EMAIL_REPLY)]

    async def evidence(
        self, workspace_id: UUID, principal: Principal, lesson_id: UUID
    ) -> tuple[LessonVerdict, Sequence[EvidenceRow | WorkItem]]:
        """What a lesson stands on: the marked emails, or the corrections of work (none for a taught one)."""
        if not self.may_read(principal):
            return LessonVerdict.NOT_ALLOWED, []
        rows, _ = await self._rows(workspace_id)
        lesson = await rows.one(lesson_id)
        if lesson is None:
            return LessonVerdict.UNKNOWN, []
        if lesson.kind == KIND:
            return LessonVerdict.DONE, await rows.evidence(lesson_id)
        return LessonVerdict.DONE, await (await self._work(workspace_id)).evidence(lesson_id)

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

    async def accept_options(
        self, workspace_id: UUID, principal: Principal, lesson_id: UUID, text: str | None
    ) -> tuple[LessonVerdict, dict[str, object]]:
        """Options for the owner's own passkey to accept exactly this lesson with exactly this sentence.

        A trusted lesson needs none (``{}``). Anyone but the owner: ``lesson.owner_passkey``.
        """
        rows, _ = await self._rows(workspace_id)
        lesson = await rows.one(lesson_id) if self.may_decide(principal) else None
        if not self.may_decide(principal):
            return LessonVerdict.NOT_ALLOWED, {}
        if lesson is None:
            return LessonVerdict.UNKNOWN, {}
        if lesson.trust != "untrusted":
            return LessonVerdict.DONE, {}
        if self._passkeys is None or not may_on_dashboard(principal.role, UNTRUSTED, self._clock()):
            return LessonVerdict.OWNER_PASSKEY, {}
        cleaned = None if text is None else text.strip()
        signer = await self._passkeys()
        options = await signer.step_up_options(accept_purpose(lesson_id, cleaned), by=principal)
        return LessonVerdict.DONE, options

    async def accept(
        self,
        workspace_id: UUID,
        principal: Principal,
        lesson_id: UUID,
        text: str | None,
        credential: dict[str, object] | None = None,
    ) -> Decided:
        """Make a candidate active, with its sentence kept or edited; the threshold is re-checked first.

        An untrusted one needs the owner, with their passkey for exactly this sentence (``credential``).
        """
        text = None if text is None else text.strip()
        problem = None if text is None else await self._text_problem(text)

        async def signed(lesson: Lesson) -> LessonVerdict | datetime | None:
            if lesson.trust != "untrusted":
                return None
            return await self._owner_signed(principal, accept_purpose(lesson.id, text), credential)

        return await self._decide(
            workspace_id, principal, lesson_id, action="lesson.accepted", to="active",
            allowed_from=("candidate",), recheck=True, text=text, problem=problem, sign=signed,
        )  # fmt: skip

    async def _owner_signed(
        self, principal: Principal, purpose: str, credential: dict[str, object] | None
    ) -> LessonVerdict | datetime:
        """When the owner's own passkey signed exactly ``purpose`` just now, or why not."""
        if self._passkeys is None or not may_on_dashboard(principal.role, UNTRUSTED, self._clock()):
            return LessonVerdict.OWNER_PASSKEY
        if credential is None:
            return LessonVerdict.NEEDS_PASSKEY
        at = await (await self._passkeys()).step_up(purpose, credential, by=principal)
        if at is None:
            return LessonVerdict.NEEDS_PASSKEY
        allowed = authorize(
            principal.role, UNTRUSTED, Channel.DASHBOARD, step_up_at=at, now=max(self._clock(), at)
        ).allowed
        return at if allowed else LessonVerdict.OWNER_PASSKEY

    async def set_aside(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> Decided:
        """Set a lesson aside: its group is never proposed again (also how a lesson is retired)."""
        return await self._decide(
            workspace_id, principal, lesson_id, action="lesson.set_aside", to="set_aside",
            allowed_from=("candidate", "active", "off"),
        )  # fmt: skip

    async def switch_off(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> Decided:
        """Stop an active lesson at once."""
        return await self._decide(
            workspace_id,
            principal,
            lesson_id,
            action="lesson.switched_off",
            to="off",
            allowed_from=("active",),
        )

    async def switch_on(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> Decided:
        """Turn a switched-off lesson back on (an untrusted one: the owner); the threshold is re-checked."""

        async def owner(lesson: Lesson) -> LessonVerdict | None:
            owners = may_on_dashboard(principal.role, UNTRUSTED, self._clock())
            return LessonVerdict.OWNER_PASSKEY if lesson.trust == "untrusted" and not owners else None

        return await self._decide(
            workspace_id, principal, lesson_id, action="lesson.switched_on", to="active",
            allowed_from=("off",), recheck=True, sign=owner,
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
        sign: Callable[[Lesson], Awaitable[LessonVerdict | datetime | None]] | None = None,
    ) -> Decided:
        rows, ledger = await self._rows(workspace_id)
        now, actor = self._clock(), principal.actor
        lesson = await rows.one(lesson_id) if self.may_decide(principal) else None
        verdict = self._refusal(principal, lesson, allowed_from, problem=problem)
        step_up_at = None
        if verdict is LessonVerdict.DONE and lesson is not None and sign is not None:
            signed = await sign(lesson)
            verdict = signed if isinstance(signed, LessonVerdict) else verdict
            step_up_at = signed if isinstance(signed, datetime) else None
        if verdict is LessonVerdict.DONE and lesson is not None and recheck:
            verdict = await self._recheck(workspace_id, rows, lesson)
        if verdict is LessonVerdict.DONE and lesson is not None:
            drafts = [self._draft(action, actor, workspace_id, lesson_id, verdict)]
            if text is not None and text != lesson.text:
                drafts.append(self._draft("lesson.edited", actor, workspace_id, lesson_id, verdict))
            moved = await rows.move(
                lesson_id, to=to, allowed_from=allowed_from, by=actor, at=now, text=text,
                step_up_at=step_up_at, audits=[ledger.chained(d) for d in drafts],
            )  # fmt: skip
            verdict = LessonVerdict.DONE if moved else LessonVerdict.WRONG_STATUS
        if verdict is not LessonVerdict.DONE:
            extra = {"problem": problem} if problem is not None else {}
            await ledger.record(self._draft(action, actor, workspace_id, lesson_id, verdict, **extra))
        self._said(action.removeprefix("lesson."), actor, workspace_id, verdict)
        return Decided(verdict, await rows.one(lesson_id) if verdict is LessonVerdict.DONE else lesson)

    def _refusal(
        self,
        principal: Principal,
        lesson: Lesson | None,
        allowed_from: Sequence[LessonStatus],
        *,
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
        return LessonVerdict.DONE

    async def _recheck(self, workspace_id: UUID, rows: Lessons, lesson: Lesson) -> LessonVerdict:
        """Whether the evidence still holds (and it is kept up to date); a taught lesson stands on its own."""
        if lesson.kind == KIND:
            group = groups_of(await rows.facts()).get(lesson.group_hash)
            if group is None or not group.qualifies:
                return LessonVerdict.EVIDENCE_GONE
            await rows.add_evidence(lesson.id, (f.message_id for f in group.evidence))
        elif lesson.kind in WORK_KINDS:
            work = await self._work(workspace_id)
            found = work_groups(await work.facts()).get(lesson.group_hash)
            if found is None or not found.qualifies:
                return LessonVerdict.EVIDENCE_GONE
            await work.add_evidence(lesson.id, found.evidence)
        return LessonVerdict.DONE

    async def teach(  # where, who, for whom, the words, and how it came
        self, workspace_id: UUID, principal: Principal, applies_to: str, text: str, *, via: str | None = None
    ) -> Decided:
        """A person's own lesson for one role (or the chat's email replies): active at once, trusted.

        ``via`` is ``chat`` when the person allowed the chat's offer to keep it (audited with it).
        """
        text, actor = text.strip(), principal.actor
        how = {"via": via} if via is not None else {}
        lesson_id = uuid4()
        _, ledger = await self._rows(workspace_id)
        problem: str | None = None
        if not self.may_decide(principal):
            verdict = LessonVerdict.NOT_ALLOWED
        elif applies_to not in {r.applies_to for r in await self.roles(workspace_id)}:
            verdict = LessonVerdict.UNKNOWN_ROLE
        else:
            problem = await self._text_problem(text)
            verdict = LessonVerdict.DONE if problem is None else LessonVerdict.TEXT_REFUSED
        if verdict is LessonVerdict.DONE:
            entry = ledger.chained(
                self._draft("lesson.taught", actor, workspace_id, lesson_id, verdict, **how)
            )
            await (await self._work(workspace_id)).teach(
                lesson_id, taught_hash(applies_to, lesson_id), applies_to, text, by=actor, at=self._clock(),
                audit=entry,
            )  # fmt: skip
        else:
            extra = {"problem": problem} if problem is not None else {}
            await ledger.record(
                self._draft("lesson.taught", actor, workspace_id, None, verdict, **extra, **how)
            )
        self._said("taught", actor, workspace_id, verdict)
        if verdict is not LessonVerdict.DONE:
            return Decided(verdict)
        rows, _ = await self._rows(workspace_id)
        return Decided(verdict, await rows.one(lesson_id))

    async def delete(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> LessonVerdict:
        """Delete a lesson with its evidence, uses and runs (audited ``lesson.deleted``)."""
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
            except Exception:  # noqa: BLE001  # without the list the text cannot be checked: refuse it
                say(self._log, "lesson_names_unreadable")
                return "names_unreadable"
        return text_problem(text, names)

    # ---- the daily round -------------------------------------------------------------------------------

    async def round(self, workspace_id: UUID, slug: str) -> RoundDone:
        """One workspace's daily round: the email lessons, then the lessons from corrected work.

        ``slug`` is the workspace's address, so the log line names the project in plain words.
        """
        rows, ledger = await self._rows(workspace_id)

        def entry(action: str, lesson_id: UUID, /, **details: int) -> AuditDraft:
            return self._draft(action, SYSTEM, workspace_id, lesson_id, LessonVerdict.DONE, **details)

        now = self._clock()
        email = await daily_round(rows, ledger, now, entry)
        work = await work_round(rows, await self._work(workspace_id), ledger, now, entry, self._text_problem)
        done = RoundDone(
            email.proposed + work.proposed,
            email.back_to_candidate + work.back_to_candidate,
            email.retire_suggested + work.retire_suggested,
        )
        say(
            self._log, "lesson_round_done", project=slug, project_id=str(workspace_id), count=done.proposed,
            removed=done.back_to_candidate, checked=done.retire_suggested,
        )  # fmt: skip
        if work.helped or work.contradicted:
            say(
                self._log, "lesson_runs_counted", project=slug, project_id=str(workspace_id),
                count=work.helped, removed=work.contradicted,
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
    "LessonSigner",
    "LessonVerdict",
    "RoleChoice",
    "RoundDone",
    "accept_purpose",
    "taught_hash",
    "text_problem",
]
