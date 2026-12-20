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

The setup helper's kinds (ADR-SEC-021, ``policy.chat_setup``) add four things
a kind may have, all asked again at every step (ask, answer, run), never only
once: ``offer`` (the closed choices for this person in this chat, or none),
``scope`` (where the person's role is judged: tenant-wide, or the project the
target names, inside the walls), ``card`` (the card's words, from our own
template) and ``act`` (the change itself, with the time the passkey signed it).
``also`` lists more operations the same change needs: one passkey covers them
all, or nothing is done. A ``link`` kind changes nothing: it only shows a card
that opens one of our screens (audited, never asked).

The next kinds (ADR-SEC-021 amendment, ``policy.chat_manage``) add three more:
``operations_by`` (the operations depend on the target, as on the page:
switching an agent off is a member's brake, switching it on needs an admin's
passkey), ``stems`` (the offered choices are ``<project>/<thing>`` and the
model adds one typed value after a ``/``, checked by ``accepts``: an agent's
new cap) and ``resolve_by`` (a kind's own way to read the model's words, e.g.
an email's place on the Needs you list).

The chat's reply draft (ADR-SEC-002 amendment e, ``policy.chat_reply``) adds
two: ``texts`` (the target is ``<choice>/<free text>``: the choice must be on
the closed list, and the text, kept exactly as the model wrote it, is checked
by ``accepts``: the reply's body) and ``quote`` (the exact text the card shows
word for word before Allow, outside the card's own words).

**The prompt never lists the choices.** An offered tool is described once (its
``hint``); the model writes free text (``shop/sales``, ``Shop / Sales``, or just
``sales`` in Shop's chat) and :meth:`ActionKind.resolve` matches it against the
same closed list made for this person (exactly, or ignoring case and spaces;
in a project's chat the project may be left out). No match, or more than one,
is a plain sentence back to the model with at most :data:`MAX_SUGGESTIONS`
suggestions, never an action. Only a value on the closed list becomes an ask,
and it is judged again at answer time, as before.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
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
MAX_SAYS = 600  # a card's words at most (the page's limit); a longer one is cut, never refused


class Level(StrEnum):
    """How far an action reaches: ``draft`` stays inside and can be undone; ``act`` goes out or cannot."""

    DRAFT = "draft"
    ACT = "act"
    LINK = "link"  # changes nothing: a card that opens one of our screens (ADR-SEC-021)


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
    LINKED = "chat_allow.linked"  # a link card was shown (nothing to allow: it changes nothing)


class TenantWide:
    """A kind's scope when the person's tenant-wide role counts (adding a project)."""


TENANT_WIDE = TenantWide()


class ActFailed(Exception):  # noqa: N818  # a refusal with its own plain sentence, not a crash
    """The allowed action did not happen, for a reason the page may show (our own sentence)."""

    def __init__(self, says: str) -> None:
        super().__init__(says)
        self.says = says


# Which chat a kind is asked in: the project's slug, or ``None`` for the Board's.
type Offer = Callable[[Principal, str | None], Awaitable[tuple[str, ...] | None]]
type Scope = Callable[[Principal, str | None, str], Awaitable[WorkspaceRow | TenantWide | None]]
type Card = Callable[[str | None, str], Awaitable[str]]
type Act = Callable[[Principal, str | None, str, datetime | None], Awaitable[str]]
type ResolveBy = Callable[[str, tuple[str, ...], str | None], str | None]
STEM = "/"  # a stem kind's target: ``<stem>/<typed value>``
MAX_SUGGESTIONS = 3  # "did you mean" names at most this many choices
MAX_ECHO = 80  # of the model's own words said back to it
_AROUND_SLASH = re.compile(r"\s*/\s*")


def plain(text: str) -> str:
    """The model's words as a choice is written: trimmed, ``/`` without spaces, case and spaces folded."""
    return _AROUND_SLASH.sub("/", " ".join(text.split())).casefold().replace(" ", "-")


@dataclass(frozen=True)
class ActionKind:
    """One kind of action the chat may ask to do, from a closed list in code.

    ``says`` is what the card shows, in our own words, with ``{target}`` for the chosen value.
    ``operation`` is what the same change needs when made by hand (the access table), and ``also``
    any more it needs (one passkey covers them all).
    ``run`` does it and returns one short plain sentence for the page.
    ``always``: whether "Always allow" may ever be offered (still only for a draft kind with no passkey).
    The rest are the setup helper's (ADR-SEC-021, see the module text); a kind without them keeps
    its fixed ``choices`` and is judged where its chat is.
    """

    kind: str
    tool: str
    level: Level
    operation: Operation
    choices: tuple[str, ...]
    description: str
    says: str
    run: Callable[[str], Awaitable[str]] | None = None
    also: tuple[Operation, ...] = ()
    always: bool = True
    offer: Offer | None = None
    accepts: Callable[[str], bool] | None = None
    hint: str = ""
    scope: Scope | None = None
    card: Card | None = None
    act: Act | None = None
    asked: str | None = None
    operations_by: Callable[[str], tuple[Operation, ...]] | None = None
    stems: bool = False
    resolve_by: ResolveBy | None = None
    example: tuple[str, str] | None = None  # (what a person asks, the arg): shown to the model as a block
    texts: bool = False  # the target is ``<choice>/<free text>`` (the choice listed, the text ``accepts``'s)
    quote: Callable[[str], str | None] | None = None  # the exact text the card shows word for word

    @property
    def operations(self) -> tuple[Operation, ...]:
        """Every operation the change needs by hand (for a kind with ``operations_by``: its strictest)."""
        return (self.operation, *self.also)

    def operations_for(self, target: str) -> tuple[Operation, ...]:
        """Every operation the change to ``target`` needs by hand (``operations_by``, else the kind's)."""
        return self.operations if self.operations_by is None else self.operations_by(target)

    def may_always_for(self, target: str) -> bool:
        """Whether "Always allow" may ever be given for this target (see :attr:`may_always`)."""
        return (
            self.always
            and self.level is Level.DRAFT
            and not any(ACCESS[op].step_up for op in self.operations_for(target))
        )

    def once_needs_passkey_for(self, target: str) -> bool:
        """Whether "Allow once" needs a passkey for this target (see :attr:`once_needs_passkey`)."""
        return self.level is Level.ACT or any(ACCESS[op].step_up for op in self.operations_for(target))

    def resolve(self, words: str, choices: tuple[str, ...], chat: str | None) -> tuple[str | None, str]:
        """The one target on ``choices`` the model's ``words`` name, or ``None`` and why, in plain words."""
        echo = words.strip()[:MAX_ECHO]
        found = self._found(words, choices, chat)
        if isinstance(found, str):
            return found, ""
        if found:
            some = " | ".join(found[:MAX_SUGGESTIONS])
            return None, f"'{echo}' fits more than one choice: {some}. Say which. Nothing was asked."
        if self.accepts is not None and not self.stems and not self.texts and self.accepts(words):
            return words, ""  # a typed value (a new project's name): checked as the form checks it
        near = difflib.get_close_matches(plain(words), choices, n=MAX_SUGGESTIONS, cutoff=0.5)
        if self.resolve_by is not None or not near:
            return None, f"I couldn't find '{echo}'. Write it as: {self.hint}. Nothing was asked."
        return None, f"I couldn't find '{echo}'. Did you mean: {' | '.join(near)}? Nothing was asked."

    def _found(self, words: str, choices: tuple[str, ...], chat: str | None) -> str | list[str]:
        """The one choice ``words`` name (a string), or every one they might (none, or more than one)."""
        if self.resolve_by is not None:
            one = self.resolve_by(words, choices, chat)
            return one if one is not None else []
        wanted, value = plain(words), ""
        if self.stems:  # ``<stem>/<value>``: the stem is matched, the typed value kept as written
            stem, sep, value = wanted.rpartition(STEM)
            if not sep:
                return []
            wanted, value = stem, STEM + words.strip().rpartition(STEM)[2].strip().casefold()
        exact = [c for c in choices if c.casefold() == wanted]
        if not exact and chat is not None:  # in a project's chat its name may be left out
            exact = [c for c in choices if c.casefold() == f"{chat}{STEM}{wanted}"]
        if not exact:  # in the Board's chat too, when only one project has it
            exact = [c for c in choices if c.casefold().partition(STEM)[2] == wanted]
        if len(exact) != 1:
            return exact
        target = exact[0] + value
        return target if self.lists(choices, target) else []

    def lists(self, choices: tuple[str, ...], target: str) -> bool:
        """Whether ``target`` is on the closed list ``choices`` made for the person (or typed as allowed)."""
        if self.stems:
            stem, sep, _ = target.rpartition(STEM)
            return bool(sep) and stem in choices and self.accepts is not None and self.accepts(target)
        if self.texts:  # ``<choice>/<text>``: the choice on the list, the text checked as a whole
            listed = any(target.startswith(choice + STEM) for choice in choices)
            return listed and self.accepts is not None and self.accepts(target)
        return target in choices or (self.accepts is not None and self.accepts(target))

    def quoted(self, target: str) -> str | None:
        """The exact text the card shows word for word for ``target`` (``None``: none)."""
        return None if self.quote is None else self.quote(target)

    @property
    def may_always(self) -> bool:
        """Whether "Always allow" may ever be given: inside only, and no passkey for it by hand."""
        return (
            self.always
            and self.level is Level.DRAFT
            and not any(ACCESS[op].step_up for op in self.operations)
        )

    @property
    def once_needs_passkey(self) -> bool:
        """Whether "Allow once" needs a passkey: every outward action, and what needs one by hand."""
        return self.level is Level.ACT or any(ACCESS[op].step_up for op in self.operations)

    def tool_for_chat(self, acting: Callable[[], Principal | None] | None = None) -> Tool:
        """The chat's tool for this kind: it acts, so the chat only asks for it and never runs it.

        With an ``offer``, the tool is narrowed for each question to the person ``acting`` returns
        (hidden when nobody acts, or nothing is offered to them in that chat).
        """
        tool = Tool(
            name=self.tool,
            description=self.description,
            choices=self.choices,
            run=self.run or _never_here,
            trusted=True,
            label=self.kind,
            acts=True,
            accepts=self.accepts,
            hint=self.hint,
            asked=self.asked,
            example=self.example,
        )
        if self.offer is None:
            return tool
        offer = self.offer

        async def offered(chat: str | None) -> Tool | None:
            principal = None if acting is None else acting()
            if principal is None or principal.user_id is None:
                return None
            choices = await offer(principal, chat)
            if choices is None or (not choices and (self.accepts is None or self.stems or self.texts)):
                return None
            # Described once, never with every choice listed: the model's words are matched to the list.
            return replace(
                tool,
                choices=(),
                accepts=lambda arg: self.lists(choices, arg),
                resolve=lambda words: self.resolve(words, choices, chat),
            )

        return replace(tool, offer=offered)


async def _never_here(_target: str) -> str:
    raise RuntimeError("an acting tool is never run by the chat")  # pragma: no cover  # the chat never does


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
    link: str | None = None  # a link kind's target: the card opens that screen (nothing to allow)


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
            if (
                kind is None
                or principal.user_id is None
                or not await self._askable(principal, place, kind, want.arg)
            ):
                say(self._log, "chat_action_refused", tool=want.name, reason="not_askable")
                continue
            outcomes.append(await self._one(principal, principal.user_id, place, kind, want.arg, tainted))
        return outcomes

    async def _askable(self, principal: Principal, place: Place, kind: ActionKind, target: str) -> bool:
        """Whether this person may be asked about this target here: on the closed list now, in their walls."""
        if kind.offer is None:
            listed = target in kind.choices
        else:
            choices = await kind.offer(principal, _chat(place))
            listed = choices is not None and kind.lists(choices, target)
        return listed and await self._where(principal, place, kind, target) is not None

    async def _where(self, principal: Principal, place: Place, kind: ActionKind, target: str) -> Place | None:
        """Where the person's role counts for this target (``None``: refused, e.g. a project not theirs)."""
        if kind.scope is None:
            return place
        found = await kind.scope(principal, _chat(place), target)
        if found is None:
            return None
        return self.place(None) if isinstance(found, TenantWide) else self.place(found)

    async def _says(self, kind: ActionKind, place: Place, target: str) -> str:
        """The card's words: our own template, filled with the chosen target (cut to :data:`MAX_SAYS`)."""
        if kind.card is not None:
            says = await kind.card(_chat(place), target)
        else:
            says = kind.says.format(target=target)
        return says if len(says) <= MAX_SAYS else says[: MAX_SAYS - 1].rstrip() + "…"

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
        says = await self._says(kind, place, target)
        if kind.level is Level.LINK:  # nothing to allow: the card only opens one of our screens
            linked = AllowVerdict.LINKED
            say(self._log, "chat_allow_asked", kind=kind.kind, workspace=place.name, verdict=linked.value)
            await self._audit(principal, linked, place, kind, target, uuid4(), now, action="link")
            return Outcome(kind.kind, says, link=target)
        grant = None
        if kind.may_always_for(target) and not tainted:
            grant = await self._rows(place).live(principal.actor, kind.kind, target, now)
        if grant is not None and await self._may_by_hand(principal, place, kind, target, now):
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
        elif answer is Answer.ONCE and pending.kind.once_needs_passkey_for(pending.target):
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
        signed = judged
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
        return await self._run(
            principal, pending.place, pending.kind, pending.target, ask_id, answer.value, signed=signed
        )

    async def _judged(  # noqa: PLR0911  # one return per rule, read top to bottom
        self,
        principal: Principal,
        pending: Pending,
        answer: Answer,
        credential: dict[str, object] | None,
        now: datetime,
    ) -> AllowVerdict | datetime | None:
        """Why this answer may not be given, or when the passkey signed it (``None``: none was needed).

        The walls and the role are judged again now, for where the target is (never only at ask time).
        """
        kind = pending.kind
        operations = kind.operations_for(pending.target)
        if answer is Answer.ALWAYS and not kind.may_always_for(pending.target):
            return AllowVerdict.NEVER_ALWAYS
        if not await self._askable(principal, pending.place, kind, pending.target):
            return AllowVerdict.NOT_ALLOWED  # off the closed list now, or outside this person's walls
        where = await self._where(principal, pending.place, kind, pending.target)
        role = None if where is None else self._role(principal, where)
        if answer is Answer.ALWAYS:
            if role is None or not _signed_may(role, (Operation.ALWAYS_ALLOW_CHAT_ACTION, *operations), now):
                return AllowVerdict.NOT_ALLOWED
            purpose = always_purpose(pending.ask_id, kind.kind, pending.target)
        elif not kind.once_needs_passkey_for(pending.target):
            allowed = role is not None and all(
                authorize(role, op, Channel.DASHBOARD, step_up_at=None, now=now).allowed for op in operations
            )
            return None if allowed else AllowVerdict.NOT_ALLOWED
        elif role is None or not _signed_may(role, operations, now):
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
        self,
        principal: Principal,
        place: Place,
        kind: ActionKind,
        target: str,
        ask_id: UUID,
        how: str,
        *,
        signed: datetime | None = None,
    ) -> Answered:
        """Do the allowed action once (``signed``: when its passkey signed); its end is written down."""
        said: str | None = None
        try:
            if kind.act is not None:
                result = await kind.act(principal, _chat(place), target, signed)
            elif kind.run is not None:
                result = await kind.run(target)
            else:  # pragma: no cover  # every kind but a link has one; a link is never asked
                raise ActFailed(FAILED_TEXT)
        except Exception as exc:  # noqa: BLE001  # whatever failed, the page and the audit log say it failed
            said = exc.says if isinstance(exc, ActFailed) else None
            say(self._log, "chat_allow_ran", kind=kind.kind, action=how, verdict=AllowVerdict.FAILED.value)
            await self._audit(
                principal, AllowVerdict.FAILED, place, kind, target, ask_id, self._clock(), action="done"
            )
            return Answered(AllowVerdict.FAILED, said)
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
                says = grant.kind if kind is None else await self._says(kind, place, grant.target)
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

    async def _may_by_hand(  # who, where, what, on which target, when
        self, principal: Principal, place: Place, kind: ActionKind, target: str, now: datetime
    ) -> bool:
        """Whether the person may still do the kind's operations by hand (a grant never widens a role)."""
        where = await self._where(principal, place, kind, target)
        role = None if where is None else self._role(principal, where)
        return role is not None and all(
            authorize(role, op, Channel.DASHBOARD, step_up_at=None, now=now).allowed
            for op in kind.operations_for(target)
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


def _chat(place: Place) -> str | None:
    """How a kind names the chat: the project's slug, or ``None`` for the Board's."""
    return None if place.board else place.name


def _signed_may(role: Role, operations: Sequence[Operation], now: datetime) -> bool:
    """Whether ``role`` may do every one of ``operations`` on the dashboard with a passkey signed just now."""
    return all(authorize(role, op, Channel.DASHBOARD, step_up_at=now, now=now).allowed for op in operations)


__all__ = [
    "ASK_FOR",
    "BOARD",
    "FAILED_TEXT",
    "GRANT_DAYS",
    "TENANT_WIDE",
    "TEST_NOTE",
    "ActFailed",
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
    "TenantWide",
    "always_purpose",
    "once_purpose",
    "target_print",
]
