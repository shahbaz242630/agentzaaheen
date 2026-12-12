"""The chat asks before it acts: Deny / Allow once / Always allow (ADR-SEC-019, ADR-048 step 2).

The chat's model may ask for a tool that acts (``Tool.acts``); the chat never
runs it (``llm_gateway.chat``). After the answer, the door hands what the model
wanted here (:meth:`ChatAllowControl.wanted`). For each one:

- a **standing grant** for exactly this person, chat, kind and target (and no
  taint) runs it now, if the person may still do it by hand;
- otherwise a **pending ask** is written down (in memory, 10 minutes, bound to
  the person who asked) and the page shows a card in our own words.

The person answers on its own route (:meth:`ChatAllowControl.answer`); the
model's words never reach it. The rules, in order:

- the ask exists, is this person's, and has not expired (a second answer finds
  nothing: the ask is taken away before the action runs);
- **Deny** closes it;
- **Allow once**: the person's role may do the kind's operation by hand (the
  access table, ``policy.access``); where that needs a passkey (and for every
  ``act``-level kind) Windows Hello signs exactly this ask
  (:func:`once_purpose`);
- **Always allow**: only a kind that may ever be (``draft`` level, and no
  passkey by hand); an admin or owner (``ALWAYS_ALLOW_CHAT_ACTION``) who may
  also do the operation, with Windows Hello signing exactly this grant
  (:func:`always_purpose`). The grant is kept with its audit entry
  (``store.chat_allow``), for :data:`GRANT_DAYS` days at most, then the
  action runs once.

Every ask, answer, refusal, run and revoke is one audit entry, with the kind
and a short hash of the target (never its words). Revoking (Customize →
Access) is a member's brake and takes effect at the next check.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID, uuid4

from agentzaaheen.core.llm_gateway import Tool, ToolCall
from agentzaaheen.core.policy.access import ACCESS, Channel, Operation, Role, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database, WorkspaceRow
from agentzaaheen.core.store.chat_allow import AllowGrant, ChatAllowRows

ASK_FOR = timedelta(minutes=10)  # a pending ask's life
GRANT_DAYS = 30  # a standing grant's life (the database refuses longer)
MAX_PENDING = 20  # pending asks kept per person; the oldest goes first
_HASH_CHARS = 16
BOARD = "board"  # how logs and the page name the Board's chat
FAILED_TEXT = "It was allowed, but it failed. Nothing more was done."


class Level(StrEnum):
    """How far an action reaches: ``draft`` stays inside and can be undone; ``act`` goes out or cannot."""

    DRAFT = "draft"
    ACT = "act"


class Answer(StrEnum):
    """The three buttons."""

    DENY = "deny"
    ONCE = "once"
    ALWAYS = "always"


class AllowVerdict(StrEnum):
    """How an ask, an answer or a revoke ended. Safe to log, audit and show."""

    ASKED = "chat_allow.asked"
    USED_GRANT = "chat_allow.used_grant"
    DENIED = "chat_allow.denied"
    ALLOWED_ONCE = "chat_allow.allowed_once"
    ALWAYS_ALLOWED = "chat_allow.always_allowed"
    FAILED = "chat_allow.failed"  # allowed, but the action itself failed
    UNKNOWN = "chat_allow.unknown"  # no such ask (never made, already answered, or the dashboard restarted)
    NOT_YOURS = "chat_allow.not_yours"
    EXPIRED = "chat_allow.expired"
    NOT_ALLOWED = "chat_allow.not_allowed"
    NEEDS_PASSKEY = "chat_allow.needs_passkey"
    PASSKEY_FAILED = "chat_allow.passkey_failed"
    NEVER_ALWAYS = "chat_allow.never_always"
    REVOKED = "chat_allow.revoked"
    NOT_FOUND = "chat_allow.not_found"  # revoke: no live grant with that id here


@dataclass(frozen=True)
class ActionKind:
    """One kind of action the chat may ask to do, from a closed list in code.

    ``says`` is what the card shows, in our own words, with ``{target}`` for the chosen value.
    ``operation`` is what the same change needs when made by hand (the access table).
    ``run`` does it and returns one short plain sentence for the page.
    """

    kind: str
    tool: str
    level: Level
    operation: Operation
    choices: tuple[str, ...]
    description: str
    says: str
    run: Callable[[str], Awaitable[str]]

    @property
    def may_always(self) -> bool:
        """Whether "Always allow" may ever be given: inside only, and no passkey for it by hand."""
        return self.level is Level.DRAFT and not ACCESS[self.operation].step_up

    @property
    def once_needs_passkey(self) -> bool:
        """Whether "Allow once" needs a passkey: every outward action, and what needs one by hand."""
        return self.level is Level.ACT or ACCESS[self.operation].step_up

    def tool_for_chat(self) -> Tool:
        """The chat's tool for this kind: it acts, so the chat only asks for it and never runs it."""
        return Tool(
            name=self.tool,
            description=self.description,
            choices=self.choices,
            run=self.run,
            trusted=True,
            label=self.kind,
            acts=True,
        )


async def _write_test_note(_target: str) -> str:
    return "The test note was written to the audit log. Nothing else changed."


# The one kind of step 2 (offered only behind the operator's flag): it changes nothing but the audit log.
TEST_NOTE = ActionKind(
    kind="test.note",
    tool="test_note",
    level=Level.DRAFT,
    operation=Operation.CHAT_TEST_NOTE,
    choices=("first", "second"),
    description="Write a harmless test note to the audit log (nothing else changes).",
    says='Write the test note "{target}" to the audit log. Nothing else changes.',
    run=_write_test_note,
)


def target_print(target: str) -> str:
    """A short hash of a target, for audit entries (never its words)."""
    return hashlib.sha256(target.encode("utf-8")).hexdigest()[:_HASH_CHARS]


def once_purpose(ask_id: UUID, kind: str, target: str) -> str:
    """The challenge's purpose for "Allow once": exactly this ask, kind and target."""
    return f"step:chat-ask:{ask_id}:{kind}:{target_print(target)}"


def always_purpose(ask_id: UUID, kind: str, target: str) -> str:
    """The challenge's purpose for "Always allow": a grant for exactly this ask's kind and target."""
    return f"step:chat-always:{ask_id}:{kind}:{target_print(target)}"


@dataclass(frozen=True)
class Place:
    """Which chat: a project's (its workspace) or the Board's (kept in Agent Zaaheen's own workspace)."""

    workspace_id: UUID
    board: bool
    name: str  # the project's slug, or ``board``


@dataclass(frozen=True)
class Pending:
    """One question waiting for the person's click."""

    ask_id: UUID
    user_id: UUID
    place: Place
    kind: ActionKind
    target: str
    asked_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class Outcome:
    """What became of one wanted action: a card to show (``ask``), or what ran under a standing grant."""

    kind: str
    says: str
    ask: Pending | None = None
    ran: str | None = None


@dataclass(frozen=True)
class Answered:
    """How an answer ended, and the action's own sentence when it ran."""

    verdict: AllowVerdict
    result: str | None = None


@dataclass(frozen=True)
class GrantView:
    """One standing grant as Customize → Access shows it."""

    grant: AllowGrant
    place: Place
    says: str
    may_revoke: bool


@dataclass
class _Asks:
    """The pending asks, by id (in memory: a restart forgets them, and their cards say so)."""

    by_id: dict[UUID, Pending] = field(default_factory=dict)

    def add(self, pending: Pending) -> None:
        mine = sorted(
            (p for p in self.by_id.values() if p.user_id == pending.user_id), key=lambda p: p.asked_at
        )
        for old in mine[: max(0, len(mine) - MAX_PENDING + 1)]:
            del self.by_id[old.ask_id]
        self.by_id[pending.ask_id] = pending


class ChatAllowControl:
    """One tenant's chat actions: ask, answer, the standing grants, and revoking them."""

    def __init__(  # noqa: PLR0913  # the database, the tenant, the Board's place, the kinds, passkeys, time
        self,
        db: Database,
        tenant_id: UUID,
        board: UUID,
        *,
        kinds: Sequence[ActionKind],
        passkeys: StepUp | None,
        clock: Callable[[], datetime],
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._board = board
        self._kinds: Mapping[str, ActionKind] = {k.tool: k for k in kinds}
        self._by_kind: Mapping[str, ActionKind] = {k.kind: k for k in kinds}
        self._passkeys = passkeys
        self._clock = clock
        self._asks = _Asks()
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.chat_allow")

    def tools(self) -> list[Tool]:
        """The chat's acting tools: one per kind (none when no kind is offered)."""
        return [kind.tool_for_chat() for kind in self._kinds.values()]

    def place(self, workspace: WorkspaceRow | None) -> Place:
        """The chat a question was asked in, from the API door (``None``: the Board's)."""
        if workspace is None:
            return Place(self._board, board=True, name=BOARD)
        return Place(workspace.workspace_id, board=False, name=workspace.slug)

    def _rows(self, place: Place) -> ChatAllowRows:
        # The workspace comes from the API door's address (or the Board's own place), never a request body.
        return ChatAllowRows(self._db.scoped(self._tenant, place.workspace_id), board=place.board)

    # ---- asking

    async def wanted(
        self,
        principal: Principal,
        workspace: WorkspaceRow | None,
        wants: Sequence[ToolCall],
        *,
        tainted: bool = False,
    ) -> list[Outcome]:
        """Ask about each wanted action, or run it under a standing grant (never while ``tainted``)."""
        place = self.place(workspace)
        outcomes: list[Outcome] = []
        for want in wants:
            kind = self._kinds.get(want.name)
            if kind is None or want.arg not in kind.choices or principal.user_id is None:
                say(self._log, "chat_action_refused", tool=want.name, reason="not_askable")
                continue
            outcomes.append(await self._one(principal, principal.user_id, place, kind, want.arg, tainted))
        return outcomes

    async def _one(  # noqa: PLR0913, PLR0917  # who, where, what, and the taint
        self,
        principal: Principal,
        user_id: UUID,
        place: Place,
        kind: ActionKind,
        target: str,
        tainted: bool,
    ) -> Outcome:
        now = self._clock()
        says = kind.says.format(target=target)
        grant = None
        if kind.may_always and not tainted:
            grant = await self._rows(place).live(principal.actor, kind.kind, target, now)
        if grant is not None and self._may_by_hand(principal, place, kind, now):
            say(
                self._log,
                "chat_allow_asked",
                kind=kind.kind,
                workspace=place.name,
                verdict=AllowVerdict.USED_GRANT.value,
            )
            await self._audit(
                principal, AllowVerdict.USED_GRANT, place, kind, target, grant.ask_id, now, action="ask"
            )
            ran = await self._run(principal, place, kind, target, grant.ask_id, "always")
            return Outcome(kind.kind, says, ran=ran.result or FAILED_TEXT)
        pending = Pending(uuid4(), user_id, place, kind, target, now, now + ASK_FOR)
        self._asks.add(pending)
        say(
            self._log,
            "chat_allow_asked",
            kind=kind.kind,
            workspace=place.name,
            verdict=AllowVerdict.ASKED.value,
        )
        await self._audit(
            principal, AllowVerdict.ASKED, place, kind, target, pending.ask_id, now, action="ask"
        )
        return Outcome(kind.kind, says, ask=pending)

    # ---- answering

    async def options(self, ask_id: UUID, answer: Answer, principal: Principal) -> dict[str, object]:
        """Options for Windows Hello to sign exactly this answer (empty if none is needed or possible)."""
        pending = self._asks.by_id.get(ask_id)
        if pending is None or self._passkeys is None or pending.user_id != principal.user_id:
            return {}
        if answer is Answer.ALWAYS:
            purpose = always_purpose(ask_id, pending.kind.kind, pending.target)
        elif answer is Answer.ONCE and pending.kind.once_needs_passkey:
            purpose = once_purpose(ask_id, pending.kind.kind, pending.target)
        else:
            return {}
        return await self._passkeys.step_up_options(purpose)

    async def answer(  # noqa: PLR0911  # one return per rule, read top to bottom
        self, ask_id: UUID, answer: Answer, credential: dict[str, object] | None, *, principal: Principal
    ) -> Answered:
        """The person's own answer to one ask: Deny, Allow once or Always allow (see the module text)."""
        now = self._clock()
        pending = self._asks.by_id.get(ask_id)
        if pending is None:
            return await self._refused(principal, AllowVerdict.UNKNOWN, None, answer, now)
        if pending.user_id != principal.user_id:  # the ask stays for the person who was asked
            return await self._refused(principal, AllowVerdict.NOT_YOURS, pending, answer, now)
        if now >= pending.expires_at:
            self._asks.by_id.pop(ask_id, None)
            return await self._refused(principal, AllowVerdict.EXPIRED, pending, answer, now)
        if answer is Answer.DENY:
            return await self._closed(principal, pending, AllowVerdict.DENIED, answer, now)
        judged = await self._judged(principal, pending, answer, credential, now)
        if judged is AllowVerdict.NEEDS_PASSKEY or judged is AllowVerdict.PASSKEY_FAILED:
            return Answered(judged)  # the ask stays: sign again (a passkey prompt is not yet a decision)
        if isinstance(judged, AllowVerdict) and answer is Answer.ALWAYS:
            return await self._refused(principal, judged, pending, answer, now)  # Allow once is still open
        if isinstance(judged, AllowVerdict):
            return await self._closed(principal, pending, judged, answer, now)
        if self._asks.by_id.pop(ask_id, None) is None:  # answered meanwhile: never twice
            return await self._refused(principal, AllowVerdict.UNKNOWN, pending, answer, now)
        if answer is Answer.ALWAYS:
            await self._keep_grant(principal, pending, judged, now)
            verdict = AllowVerdict.ALWAYS_ALLOWED
        else:
            verdict = AllowVerdict.ALLOWED_ONCE
            await self._audit(
                principal,
                verdict,
                pending.place,
                pending.kind,
                pending.target,
                ask_id,
                now,
                action="answer",
                answer=answer.value,
            )
        say(
            self._log,
            "chat_allow_answered",
            kind=pending.kind.kind,
            action=answer.value,
            verdict=verdict.value,
        )
        return await self._run(principal, pending.place, pending.kind, pending.target, ask_id, answer.value)

    async def _judged(  # noqa: PLR0911  # one return per rule, read top to bottom
        self,
        principal: Principal,
        pending: Pending,
        answer: Answer,
        credential: dict[str, object] | None,
        now: datetime,
    ) -> AllowVerdict | datetime | None:
        """Why this answer may not be given, or when the passkey signed it (``None``: none was needed)."""
        kind, role = pending.kind, self._role(principal, pending.place)
        if answer is Answer.ALWAYS:
            if not kind.may_always:
                return AllowVerdict.NEVER_ALWAYS
            if role is None or not _signed_may(
                role, (Operation.ALWAYS_ALLOW_CHAT_ACTION, kind.operation), now
            ):
                return AllowVerdict.NOT_ALLOWED
            purpose = always_purpose(pending.ask_id, kind.kind, pending.target)
        elif not kind.once_needs_passkey:
            allowed = (
                role is not None
                and authorize(role, kind.operation, Channel.DASHBOARD, step_up_at=None, now=now).allowed
            )
            return None if allowed else AllowVerdict.NOT_ALLOWED
        elif role is None or not _signed_may(role, (kind.operation,), now):
            return AllowVerdict.NOT_ALLOWED
        else:
            purpose = once_purpose(pending.ask_id, kind.kind, pending.target)
        if self._passkeys is None:
            return AllowVerdict.NOT_ALLOWED
        if credential is None:
            return AllowVerdict.NEEDS_PASSKEY
        signed = await self._passkeys.step_up(purpose, credential, by=principal)
        return AllowVerdict.PASSKEY_FAILED if signed is None else signed

    async def _keep_grant(
        self, principal: Principal, pending: Pending, signed: datetime | None, now: datetime
    ) -> None:
        """Keep the standing grant with its audit entry (a live one already there is simply kept)."""
        grant = AllowGrant(
            grant_id=uuid4(),
            person=principal.actor,
            kind=pending.kind.kind,
            target=pending.target,
            ask_id=pending.ask_id,
            granted_at=now,
            step_up_at=signed or now,
            expires_at=now + timedelta(days=GRANT_DAYS),
        )
        draft = self._draft(
            principal,
            AllowVerdict.ALWAYS_ALLOWED,
            pending.place,
            pending.kind.kind,
            pending.target,
            pending.ask_id,
            now,
            action="answer",
            answer=Answer.ALWAYS.value,
            grant_id=grant.grant_id,
        )
        if not await self._rows(pending.place).give(grant, audit=self._ledger.chained(draft)):
            await self._ledger.record(draft)  # one was live already: the answer is still written down

    async def _run(  # noqa: PLR0913, PLR0917  # who, where, what, from which ask, and how it was allowed
        self, principal: Principal, place: Place, kind: ActionKind, target: str, ask_id: UUID, how: str
    ) -> Answered:
        """Do the allowed action once; its end is written down either way."""
        try:
            result = await kind.run(target)
        except Exception:  # noqa: BLE001  # whatever failed, the page and the audit log say it failed
            say(self._log, "chat_allow_ran", kind=kind.kind, action=how, verdict=AllowVerdict.FAILED.value)
            await self._audit(
                principal, AllowVerdict.FAILED, place, kind, target, ask_id, self._clock(), action="done"
            )
            return Answered(AllowVerdict.FAILED)
        done = AllowVerdict.ALWAYS_ALLOWED if how == "always" else AllowVerdict.ALLOWED_ONCE
        say(self._log, "chat_allow_ran", kind=kind.kind, action=how, verdict="done")
        draft = self._draft(principal, done, place, kind.kind, target, ask_id, self._clock(), action="done")
        await self._ledger.record(draft)
        return Answered(done, result)

    async def _closed(  # who, which ask, how it ended, the answer, when
        self, principal: Principal, pending: Pending, verdict: AllowVerdict, answer: Answer, now: datetime
    ) -> Answered:
        """A final no (Deny, or a role that may not): the ask is closed and written down."""
        self._asks.by_id.pop(pending.ask_id, None)
        return await self._refused(principal, verdict, pending, answer, now)

    async def _refused(  # who, how it ended, which ask, the answer, when
        self,
        principal: Principal,
        verdict: AllowVerdict,
        pending: Pending | None,
        answer: Answer,
        now: datetime,
    ) -> Answered:
        kind = "unknown" if pending is None else pending.kind.kind
        say(self._log, "chat_allow_answered", kind=kind, action=answer.value, verdict=verdict.value)
        if pending is None:
            draft = AuditDraft(
                at=now,
                actor=principal.actor,
                action="chat_allow.answer",
                outcome=AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                project_id=None,
                target_ref="chat-ask",
                details={"verdict": verdict.value, "answer": answer.value},
            )
            await self._ledger.record(draft)
        else:
            await self._audit(
                principal,
                verdict,
                pending.place,
                pending.kind,
                pending.target,
                pending.ask_id,
                now,
                action="answer",
                answer=answer.value,
            )
        return Answered(verdict)

    # ---- the standing grants (Customize → Access)

    async def grants(self, principal: Principal, workspaces: Sequence[WorkspaceRow]) -> list[GrantView]:
        """Every live grant in the chats this person can see: the Board's, then each project's."""
        now = self._clock()
        places = [self.place(None)] if principal.role_in(None) is not None else []
        places += [self.place(w) for w in workspaces if principal.sees(w.workspace_id)]
        shown: list[GrantView] = []
        for place in places:
            role = self._role(principal, place)
            may = (
                role is not None
                and authorize(
                    role, Operation.REVOKE_CHAT_ALLOW, Channel.DASHBOARD, step_up_at=None, now=now
                ).allowed
            )
            for grant in await self._rows(place).listed(now):
                kind = self._by_kind.get(grant.kind)
                says = grant.kind if kind is None else kind.says.format(target=grant.target)
                shown.append(GrantView(grant, place, says, may))
        return shown

    async def revoke(
        self, principal: Principal, workspace: WorkspaceRow | None, grant_id: UUID
    ) -> AllowVerdict:
        """Revoke one live grant at once (no passkey: it only takes power away)."""
        now = self._clock()
        place = self.place(workspace)
        role = self._role(principal, place)
        if (
            role is None
            or not authorize(
                role, Operation.REVOKE_CHAT_ALLOW, Channel.DASHBOARD, step_up_at=None, now=now
            ).allowed
        ):
            verdict = AllowVerdict.NOT_ALLOWED
        else:
            draft = AuditDraft(
                at=now,
                actor=principal.actor,
                action="chat_allow.revoke",
                outcome=AuditOutcome.ALLOW,
                reason_code=AllowVerdict.REVOKED.value,
                correlation_id=uuid4(),
                project_id=place.workspace_id,
                target_ref=f"chat-allow:{grant_id}",
                details={"verdict": AllowVerdict.REVOKED.value, "board": place.board},
            )
            revoked = await self._rows(place).revoke(
                grant_id, by=principal.actor, at=now, audit=self._ledger.chained(draft)
            )
            verdict = AllowVerdict.REVOKED if revoked else AllowVerdict.NOT_FOUND
        say(self._log, "chat_allow_revoked", kind="grant", verdict=verdict.value)
        if verdict is not AllowVerdict.REVOKED:
            await self._ledger.record(
                AuditDraft(
                    at=now,
                    actor=principal.actor,
                    action="chat_allow.revoke",
                    outcome=AuditOutcome.DENY,
                    reason_code=verdict.value,
                    correlation_id=uuid4(),
                    project_id=place.workspace_id,
                    target_ref=f"chat-allow:{grant_id}",
                    details={"verdict": verdict.value, "board": place.board},
                )
            )
        return verdict

    # ---- helpers

    def _role(self, principal: Principal, place: Place) -> Role | None:
        """The person's role where the chat is: tenant-wide for the Board's, else in that project."""
        if principal.user_id is None:
            return None
        return principal.role_in(None if place.board else place.workspace_id)

    def _may_by_hand(self, principal: Principal, place: Place, kind: ActionKind, now: datetime) -> bool:
        """Whether the person may still do the kind's operation by hand here (a grant never widens a role)."""
        role = self._role(principal, place)
        return (
            role is not None
            and authorize(role, kind.operation, Channel.DASHBOARD, step_up_at=None, now=now).allowed
        )

    async def _audit(  # noqa: PLR0913, PLR0917  # each is a separate audit field
        self,
        principal: Principal,
        verdict: AllowVerdict,
        place: Place,
        kind: ActionKind,
        target: str,
        ask_id: UUID,
        now: datetime,
        *,
        action: str,
        answer: str | None = None,
    ) -> None:
        draft = self._draft(
            principal, verdict, place, kind.kind, target, ask_id, now, action=action, answer=answer
        )
        await self._ledger.record(draft)

    def _draft(  # noqa: PLR0913, PLR0917  # each is a separate audit field
        self,
        principal: Principal,
        verdict: AllowVerdict,
        place: Place,
        kind: str,
        target: str,
        ask_id: UUID,
        now: datetime,
        *,
        action: str,
        answer: str | None = None,
        grant_id: UUID | None = None,
    ) -> AuditDraft:
        allowed = verdict in {
            AllowVerdict.ASKED,
            AllowVerdict.USED_GRANT,
            AllowVerdict.ALLOWED_ONCE,
            AllowVerdict.ALWAYS_ALLOWED,
        }
        return AuditDraft(
            at=now,
            actor=principal.actor,
            action=f"chat_allow.{action}",
            outcome=AuditOutcome.ALLOW if allowed else AuditOutcome.DENY,
            reason_code=verdict.value,
            correlation_id=ask_id,
            project_id=place.workspace_id,
            target_ref=f"chat-ask:{ask_id}",
            details={
                "verdict": verdict.value,
                "kind": kind,
                "target_print": target_print(target),
                "board": place.board,
                "answer": answer,
                "grant_id": None if grant_id is None else str(grant_id),
            },
        )


def _signed_may(role: Role, operations: Sequence[Operation], now: datetime) -> bool:
    """Whether ``role`` may do every one of ``operations`` on the dashboard with a passkey signed just now."""
    return all(authorize(role, op, Channel.DASHBOARD, step_up_at=now, now=now).allowed for op in operations)


__all__ = [
    "ASK_FOR",
    "BOARD",
    "FAILED_TEXT",
    "GRANT_DAYS",
    "TEST_NOTE",
    "ActionKind",
    "AllowVerdict",
    "Answer",
    "Answered",
    "ChatAllowControl",
    "GrantView",
    "Level",
    "Outcome",
    "Pending",
    "Place",
    "always_purpose",
    "once_purpose",
    "target_print",
]
