r"""The chat offers to keep a person's correction as a lesson (ADR-050, Chairman 21 Dec 2026).

When the person corrects how an agent or the chat should work from now on ("no, always do it this way",
"don't write so formally", "next time check X first"), the chat may offer to keep it as a lesson. One
kind for the chat's Deny / Allow once (``policy.chat_allow``), **never "Always allow"**:

- ``lesson.keep`` (tool ``keep_lesson``): ``<project>/<applies to>/<sentence>``. Its operations are the
  Lessons card's own (``MARK_EMAIL`` to decide, ``READ_EMAIL_DRAFT`` to read): an owner's or admin's, no
  passkey. A member is never offered it (the tool is hidden from them).

**A closed choice of who.** The choices are made fresh for the person and the chat, as the reply draft's:
for each project this chat may name where the person may decide lessons (a project's chat: that project
only; the Board's: every one of theirs, and the model must name the project), one choice per agent role
in that project (``role:<id>``) and ``task:email_reply`` (the chat's email replies), exactly the "Teach
your agents" form's list (:meth:`~agentzaaheen.core.policy.lessons.LessonDesk.roles`). The model names
who in the person's words ("support", "the email replies"), matched here in code
(:meth:`ChatLesson.which`).

**Words only from the model, checked before and after.** The sentence is the model's summary of the
person's correction. It is checked by the lessons' own text filter at ask time (300 characters, no
control characters, no links, no customer detail: :func:`~agentzaaheen.core.policy.lessons.text_problem`)
and again by :meth:`~agentzaaheen.core.policy.lessons.LessonDesk.teach` after Allow, which also runs the
customer-name check (G24) and fails closed when the list cannot be read.

**Allow keeps exactly the words shown.** The card shows who, the project and the sentence word for word;
Allow once teaches it as the person's own lesson (``person.taught``, trusted, active at once: the person
approved the exact words), audited ``lesson.taught`` with ``via: chat``. The card has no edit box: the
target is fixed when asked (it is what the ask's audit entry hashes), so a different sentence is a new
question to the chat. A kept lesson can be switched off or deleted on the "What your agents learned" card.

A lesson is advice only: it never changes a tool, a permission or a safety rule (the agents' prompt says
so: ``policy.lesson_advice``). Logs carry codes and counts only, never the sentence.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from agentzaaheen.core.llm_gateway.chat import LESSON_TOOL
from agentzaaheen.core.policy.access import Operation
from agentzaaheen.core.policy.chat_allow import ActFailed, ActionKind, Level, plain
from agentzaaheen.core.policy.chat_setup import SEP, ChatSetup, SetupDoors, may
from agentzaaheen.core.policy.lessons import LessonVerdict, RoleChoice, text_problem, who_label
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import WorkspaceRow
from agentzaaheen.core.store.work_groups import EMAIL_REPLY, applies_label, role_of

LESSON_KEEP = "lesson.keep"
BAR = "|"  # between who the model names and the sentence it writes
TAUGHT = LessonVerdict.DONE.value  # the desk's own verdict when the lesson was kept
DECIDE = Operation.MARK_EMAIL  # deciding a lesson, as on the Lessons card
READ = Operation.READ_EMAIL_DRAFT
_APPLIES = re.compile(r"^(role:[a-z0-9]+(-[a-z0-9]+)*|task:email_reply)$")
_QUOTES = "\"'\u201c\u201d\u2018\u2019"  # straight and curly quotes
# Words the model may use for the chat's email replies.
_EMAIL_WORDS = frozenset(
    {"email_reply", "email-reply", "email-replies", "email", "emails", "replies", "reply", "chat", "the-chat",
     "email-replies-(chat)", "chat-email-replies", "email-replies-chat"}
)  # fmt: skip

_NOT_ALLOWED = "Your role can't keep lessons there, so nothing was kept."
_FAILED: dict[str, str] = {
    "lesson.not_allowed": _NOT_ALLOWED,
    "lesson.unknown_role": "That agent is no longer in the project, so nothing was kept.",
    "lesson.text_refused": (
        "That sentence can't be kept as a lesson (too long, a link, or a customer's name or details), "
        "so nothing was kept."
    ),
}


class LessonDoors(SetupDoors, Protocol):
    """The setup helper's doors, plus the Lessons card's own list of who and its Teach (the laptop's)."""

    async def lesson_roles(self, workspace_id: UUID) -> Sequence[RoleChoice]:
        """Who a lesson can be for in the project: its agent roles, then the chat's email replies."""
        ...

    async def teach_lesson(self, workspace_id: UUID, principal: Principal, applies_to: str, text: str) -> str:
        """Keep the sentence as the person's own lesson (``via: chat``): the desk's verdict."""
        ...


def lesson_parts(target: str) -> tuple[str, str, str] | None:
    """``(project, applies to, sentence)`` from ``<project>/<applies to>/<sentence>``; ``None``: not one."""
    parts = target.split(SEP, 2)
    if len(parts) != 3 or not parts[0] or not _APPLIES.match(parts[1]) or not parts[2]:
        return None
    return parts[0], parts[1], parts[2]


def sentence_ok(target: str) -> bool:
    """Whether ``target`` names who and a sentence the lessons' text filter accepts (names: after Allow)."""
    parts = lesson_parts(target)
    return parts is not None and text_problem(parts[2]) is None


def cleaned(sentence: str) -> str:
    """The model's sentence as it is kept: one line, spaces folded, outer quotes taken off."""
    return " ".join(sentence.split()).strip(_QUOTES).strip()


def _aliases(applies_to: str, title: str) -> frozenset[str]:
    """The ways the model may name who, folded by :func:`plain`; ``title`` is the name the pages show."""
    if applies_to == EMAIL_REPLY:
        return _EMAIL_WORDS | {applies_to}
    role = role_of(applies_to) or applies_to
    from_id = applies_label(applies_to) or applies_to
    return frozenset({applies_to, role, plain(from_id), plain(title)})


def _named(words: str) -> frozenset[str]:
    """The model's who, folded: as written, and without "the" before or "agent" after it."""
    folded = plain(words).removeprefix("the-")
    bare = folded.removesuffix("-agents").removesuffix("-agent")
    return frozenset({folded, bare} if bare else {folded})


class ChatLesson:
    """``lesson.keep`` over the dashboard's own doors (read fresh at every use)."""

    def __init__(self, doors: LessonDoors, clock: Callable[[], datetime]) -> None:
        self._doors = doors
        self._clock = clock
        self._setup = ChatSetup(doors, clock)  # its walls: which projects this chat may name, for whom
        self._log = get_logger("agentzaaheen.chat_setup")

    def kinds(self) -> tuple[ActionKind, ...]:
        """``lesson.keep``."""
        return (
            ActionKind(
                kind=LESSON_KEEP,
                tool=LESSON_TOOL,
                level=Level.DRAFT,
                operation=DECIDE,
                also=(READ,),  # the Lessons card's own lock
                choices=(),
                description=(
                    "Keep the person's correction as a lesson that one agent (or the chat's email replies) "
                    "reads as advice before it works in that project. It never changes any tool or "
                    "permission; the person allows it on our card."
                ),
                says="Keep a lesson.",
                always=False,
                hint=(
                    "<project>/<who> | <the lesson>, who = the agent's role as the person named it, or "
                    "email replies for the chat's own replies; in a project's chat leave the project out. "
                    "The lesson: one plain sentence of at most 300 characters, no names, links or details"
                ),
                example=(
                    "no, the support agent should always answer in short sentences",
                    "Shop/support | Answer in short, plain sentences.",
                ),
                asked="I can keep that as a lesson: see the card below. Nothing is kept unless you allow it.",
                offer=self._offer,
                accepts=sentence_ok,
                texts=True,
                resolve_by=self.which,
                scope=self._project_of,
                card=self._card,
                act=self._keep,
            ),
        )

    def _who(self, applies_to: str) -> str:
        return who_label(applies_to, self._doors.library())

    # ---- which project, who

    async def _project_of(self, principal: Principal, chat: str | None, target: str) -> WorkspaceRow | None:
        return await self._setup.project_of(principal, chat, target)

    def _workspace(self, slug: str) -> WorkspaceRow | None:
        return next((w for w in self._doors.workspaces() if w.slug == slug), None)

    async def _offer(self, principal: Principal, chat: str | None) -> tuple[str, ...] | None:
        now = self._clock()
        choices: list[str] = []
        for workspace in self._setup.projects(principal, chat):
            if not may(principal.role_in(workspace.workspace_id), now, DECIDE, READ):
                continue
            roles = await self._doors.lesson_roles(workspace.workspace_id)
            choices += [f"{workspace.slug}{SEP}{r.applies_to}" for r in roles]
        say(self._log, "chat_setup_offered", kind=LESSON_KEEP, count=len(choices))
        return tuple(choices) or None

    def which(self, words_given: str, choices: tuple[str, ...], chat: str | None) -> str | None:
        """The target ``<who> | <sentence>`` names: ``<project>/<applies to>/<sentence>``, or ``None``.

        Who is an agent's role (its id or its label, "the support agent" too) or the chat's email
        replies, matched against ``choices`` (made for this person). In the Board's chat the project must
        be named; only one choice may match.
        """
        named, bar, sentence = words_given.partition(BAR)
        text = cleaned(sentence)
        if not bar or not text:
            return None
        project, who = chat, named.strip()
        head, sep, rest = who.partition(SEP)
        if sep and plain(head) in {c.partition(SEP)[0] for c in choices}:
            project, who = plain(head), rest.strip()
        if project is None or not who:  # the Board's chat: which project?
            return None
        wanted = _named(who)
        found = []
        for choice in choices:
            where, _, applies_to = choice.partition(SEP)
            if where == project and wanted & _aliases(applies_to, self._who(applies_to)):
                found.append(choice)
        return f"{found[0]}{SEP}{text}" if len(found) == 1 else None

    # ---- the card, in our own words (the sentence word for word)

    async def _card(self, _chat: str | None, target: str) -> str:
        parts = lesson_parts(target)
        workspace = None if parts is None else self._workspace(parts[0])
        if parts is None or workspace is None:
            return "Keep a lesson."
        return (
            f"Keep as a lesson for {self._who(parts[1])} in {workspace.name}: “{parts[2]}” It is advice "
            "only: it never changes what anyone may do. You can switch it off or delete it on the project's "
            '"What your agents learned" card.'
        )

    # ---- the lesson, checked again by the Lessons card's own Teach

    async def _keep(
        self, principal: Principal, chat: str | None, target: str, _signed: datetime | None
    ) -> str:
        workspace = await self._project_of(principal, chat, target)
        parts = lesson_parts(target)
        if workspace is None or parts is None:  # outside this person's walls now, or not this chat's project
            self._refused("not_allowed")
            raise ActFailed(_NOT_ALLOWED)
        _, applies_to, sentence = parts
        verdict = await self._doors.teach_lesson(
            workspace.workspace_id, principal.in_workspace(workspace.workspace_id), applies_to, sentence
        )
        if verdict != TAUGHT:
            self._refused(verdict.rpartition(".")[2] or "failed")
            raise ActFailed(_FAILED.get(verdict, "The lesson was not kept."))
        return (
            f"Kept as a lesson for {self._who(applies_to)} in {workspace.name}. It is on the project's "
            '"What your agents learned" card, where you can switch it off or delete it.'
        )

    def _refused(self, reason: str) -> None:
        say(self._log, "chat_lesson_refused", reason=reason)


__all__ = [
    "BAR",
    "LESSON_KEEP",
    "TAUGHT",
    "ChatLesson",
    "LessonDoors",
    "cleaned",
    "lesson_parts",
    "sentence_ok",
]
