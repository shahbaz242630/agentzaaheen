"""The chat switches agents, sets their caps and marks emails (ADR-SEC-021 amendment, ADR-048 step 3).

The next kinds after the setup helper (``policy.chat_setup``), for the chat's
Deny / Allow once / Always allow (``policy.chat_allow``), each behind exactly
the lock of the page action it mirrors, and none of them ever "Always allow":

- ``agent.switch`` (tool ``switch_agent``): ``<project>/<role>/on`` or
  ``.../off``, the Agents tab's switch (``AgentControl.set_agent``, the cap kept
  as it is). Off is a brake (``PAUSE_AGENT``: a member's, no passkey); on is
  ``RESUME`` (an admin's, with their passkey for exactly this ask). Only the
  direction that changes something is offered: ``on`` for an agent that is
  off, ``off`` for one that is on.
- ``agent.caps`` (tool ``set_agent_cap``): ``<project>/<role>/<amount>``, the
  Agents tab's monthly cap for one agent (same route, the switch kept as it
  is), an amount in USD from 0 to the page's own limit, or ``none`` to remove
  the cap (then it spends nothing). A cap is money, so it **always** takes
  the passkey and an admin's role (``RESUME``), even to lower it: stricter
  than the page (which lets a member lower a cap without one), never looser.
- ``email.mark`` (tool ``mark_email``): ``<project>/<email>/dealt_with`` or
  ``.../not_important``, the Email tab's mark (``MARK_EMAIL``, an owner's or
  admin's, no passkey), through the same desk, so the same ``email.marked``
  audit entry and the same repeat group. Undo stays on the Email tab (Unmark
  on its Marked list). The model names an email by its place on the
  project's Needs you list (1 = top), as the person sees it there; the card
  then says which one in our own words (its class, when it came, its
  repeats, why our rules flagged it), never its sender or subject: those are
  a customer's words and never reach the model or the card.

Choices are made fresh for the person and the chat (SP-2), as the setup
helper's, and judged again at answer time; each change checks once more by its
own page's rules. A project's settings page (name, description) has no route
that edits them today, so there is no ``project.settings`` kind.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Protocol
from uuid import UUID

from agentzaaheen.core.policy.access import Channel, Operation
from agentzaaheen.core.policy.agents import AgentVerdict, AgentView
from agentzaaheen.core.policy.chat_allow import ActFailed, ActionKind, Level, plain
from agentzaaheen.core.policy.chat_setup import SEP, ChatSetup, SetupDoors, may, usd
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import WorkspaceRow
from agentzaaheen.core.store.email_marks import EmailMark

AGENT_SWITCH = "agent.switch"
AGENT_CAPS = "agent.caps"
EMAIL_MARK = "email.mark"
ON, OFF, NO_CAP = "on", "off", "none"
MAX_CAP_MINOR = 100_000_000  # the Agents tab's own limit (``api.agents.MAX_CAP_MINOR``): USD 1,000,000
MAX_EMAILS = 12  # waiting email groups offered per project (the newest, severe first)
_MAX_AMOUNT_CHARS = 16
_MARK_WORDS = {EmailMark.DEALT_WITH: "Dealt with", EmailMark.NOT_IMPORTANT: "Not important"}
_CLASS_WORDS = {"L4": "severe (L4)", "L3": "high priority (L3)"}

_SWITCH_FAILED = {
    AgentVerdict.NOT_ALLOWED: "Your role can't switch that agent, so nothing changed.",
    AgentVerdict.NEEDS_PASSKEY: "Switching an agent on needs Windows Hello, so nothing changed.",
    AgentVerdict.UNKNOWN_AGENT: "That agent is no longer in the project, so nothing changed.",
}
_CAP_FAILED = {
    AgentVerdict.NOT_ALLOWED: "Your role can't change that agent's cap, so nothing changed.",
    AgentVerdict.NEEDS_PASSKEY: "Changing a cap here needs Windows Hello, so nothing changed.",
    AgentVerdict.UNKNOWN_AGENT: "That agent is no longer in the project, so nothing changed.",
    AgentVerdict.BAD_CAP: "That cap can't be used, so nothing changed.",
}
_MARK_NOT_ALLOWED = "Your role can't mark emails there, so nothing changed."
_MARK_NOTHING = "That email no longer waits for a person (marked or answered meanwhile), so nothing changed."


@dataclass(frozen=True)
class WaitingEmail:
    """One group on the Email tab's "Needs you" list, in our own words only (never a sender or subject)."""

    message_id: UUID  # the group's newest email of its highest class: marking it marks the group
    mail_class: str  # "L3" or "L4"
    received_at: datetime
    repeats: int
    why: tuple[str, ...]  # our own phrases for our own rule codes (``api.email_needs_you.why_flagged``)


class ManageDoors(SetupDoors, Protocol):
    """The setup helper's doors, and the Email tab's list and mark (``tools.dashboard_chat_setup``)."""

    async def waiting_emails(self, workspace_id: UUID) -> Sequence[WaitingEmail]:
        """The project's email groups waiting for a person, severe first, at most :data:`MAX_EMAILS`."""
        ...

    async def mark_email(
        self, workspace_id: UUID, principal: Principal, message_id: UUID, mark: EmailMark
    ) -> int | None:
        """Mark the email's group as the Email tab does (audited there); ``None``: the role may not."""
        ...


def cap_minor(amount: str) -> int | None:
    """An amount in USD (``25``, ``25.50``) in cents; ``-1``: the page would refuse it (``none``: None)."""
    if amount == NO_CAP:
        return None
    if not amount or len(amount) > _MAX_AMOUNT_CHARS or not all(c.isdigit() or c == "." for c in amount):
        return -1
    try:
        cents = Decimal(amount) * 100
    except InvalidOperation:
        return -1
    if cents != cents.to_integral_value() or not 0 <= cents <= MAX_CAP_MINOR:
        return -1
    return int(cents)


def split3(target: str) -> tuple[str, str, str]:
    """``(project, thing, value)`` from ``<project>/<thing>/<value>`` (``("", "", "")`` if it is not one)."""
    parts = target.split(SEP)
    return (parts[0], parts[1], parts[2]) if len(parts) == 3 and all(parts) else ("", "", "")


def _cap_words(cap: int | None) -> str:
    return "no cap (it spends nothing)" if cap is None else usd(cap)


def _when(at: datetime) -> str:
    return at.strftime("%d %b %Y, %H:%M UTC")


def _email_words(email: WaitingEmail) -> str:
    """One waiting email in our own words: its class, when it came, its repeats and why it was flagged."""
    group = f", {email.repeats} emails in its group" if email.repeats > 1 else ""
    why = f", flagged: {'; '.join(email.why)}" if email.why else ""
    kind = _CLASS_WORDS.get(email.mail_class, "flagged")
    return f"{kind} email received {_when(email.received_at)}{group}{why}"


class ChatManage:
    """``agent.switch``, ``agent.caps`` and ``email.mark`` over the dashboard's own doors (read fresh)."""

    def __init__(self, doors: ManageDoors, clock: Callable[[], datetime]) -> None:
        self._doors = doors
        self._clock = clock
        self._setup = ChatSetup(doors, clock)  # its walls: which projects this chat may name, for whom
        self._log = get_logger("agentzaaheen.chat_setup")

    def kinds(self) -> tuple[ActionKind, ...]:
        """``agent.switch``, ``agent.caps`` and ``email.mark``."""
        return (
            ActionKind(
                kind=AGENT_SWITCH,
                tool="switch_agent",
                level=Level.DRAFT,
                operation=Operation.RESUME,  # the strictest; off is judged as the page's brake
                choices=(),
                description=(
                    "Switch one agent of a project on or off, as the Agents tab does (its cap stays as it "
                    "is). Switching on needs Windows Hello. The arg is <project>/<role>/on or "
                    "<project>/<role>/off."
                ),
                says="Switch the agent {target}.",
                always=False,
                hint="<project>/<role>/on or <project>/<role>/off (in a project's chat, <role>/on or /off)",
                example=("switch off the writer agent in Shop", "Shop/writer/off"),
                offer=self._offer_switch,
                scope=self._project_of,
                card=self._card_switch,
                act=self._switch,
                operations_by=_switch_operations,
            ),
            ActionKind(
                kind=AGENT_CAPS,
                tool="set_agent_cap",
                level=Level.DRAFT,
                operation=Operation.RESUME,  # a cap is money: an admin's passkey every time
                choices=(),
                description=(
                    "Set one agent's monthly spending cap, as the Agents tab does (its switch stays as it "
                    "is). It always needs Windows Hello."
                ),
                says="Set the agent's cap {target}.",
                always=False,
                offer=self._offer_caps,
                accepts=lambda target: cap_minor(split3(target)[2]) != -1,
                stems=True,
                hint=(
                    "<project>/<role>/<amount in USD, like 25 or 25.50, up to 1000000; or none to remove the "
                    "cap> (in a project's chat, <role>/<amount>)"
                ),
                scope=self._project_of,
                card=self._card_caps,
                act=self._set_cap,
            ),
            ActionKind(
                kind=EMAIL_MARK,
                tool="mark_email",
                level=Level.DRAFT,
                operation=Operation.MARK_EMAIL,
                choices=(),
                description=(
                    'Mark one waiting email (and its repeats) "Dealt with" or "Not important", as the Email '
                    "tab does: it leaves the Needs you list; nothing is sent. Undo: Unmark on the Email tab."
                ),
                says="Mark the email {target}.",
                always=False,
                offer=self._offer_emails,
                hint=(
                    "<project>/<n>/dealt_with or <project>/<n>/not_important, where n is the email's place "
                    "on the project's Needs you list on the Email tab (1 = top); in a project's chat, "
                    "<n>/<mark>"
                ),
                resolve_by=_email_by_place,
                scope=self._project_of,
                card=self._card_email,
                act=self._mark,
            ),
        )

    # ---- which project, and the agents in it

    async def _project_of(self, principal: Principal, chat: str | None, target: str) -> WorkspaceRow | None:
        return await self._setup.project_of(principal, chat, target)

    def _workspace(self, slug: str) -> WorkspaceRow | None:
        return next((w for w in self._doors.workspaces() if w.slug == slug), None)

    async def _agent(self, workspace: WorkspaceRow, role_id: str) -> AgentView | None:
        view = await (await self._doors.agent_control()).view(workspace.workspace_id)
        return next((a for a in view.agents if a.agent.role_id == role_id), None)

    # ---- the closed choices, made for the person acting in this chat

    async def _offer_switch(self, principal: Principal, chat: str | None) -> tuple[str, ...] | None:
        control, now = await self._doors.agent_control(), self._clock()
        choices: list[str] = []
        for workspace in self._setup.projects(principal, chat):
            role = principal.role_in(workspace.workspace_id)
            for agent in (await control.view(workspace.workspace_id)).agents:
                to = OFF if agent.agent.enabled else ON
                if may(role, now, *_switch_operations(to)):
                    choices.append(f"{workspace.slug}{SEP}{agent.agent.role_id}{SEP}{to}")
        say(self._log, "chat_setup_offered", kind=AGENT_SWITCH, count=len(choices))
        return tuple(choices) or None

    async def _offer_caps(self, principal: Principal, chat: str | None) -> tuple[str, ...] | None:
        control, now = await self._doors.agent_control(), self._clock()
        choices = [
            f"{workspace.slug}{SEP}{agent.agent.role_id}"
            for workspace in self._setup.projects(principal, chat)
            if may(principal.role_in(workspace.workspace_id), now, Operation.RESUME)
            for agent in (await control.view(workspace.workspace_id)).agents
        ]
        say(self._log, "chat_setup_offered", kind=AGENT_CAPS, count=len(choices))
        return tuple(choices) or None

    async def _offer_emails(self, principal: Principal, chat: str | None) -> tuple[str, ...] | None:
        now = self._clock()
        choices: list[str] = []
        for workspace in self._setup.projects(principal, chat):
            role = principal.role_in(workspace.workspace_id)
            if not may(role, now, Operation.MARK_EMAIL, Operation.READ_EMAIL_DRAFT):  # the list's own lock
                continue
            for email in await self._doors.waiting_emails(workspace.workspace_id):
                choices += [f"{workspace.slug}{SEP}{email.message_id}{SEP}{mark.value}" for mark in EmailMark]
        say(self._log, "chat_setup_offered", kind=EMAIL_MARK, count=len(choices))
        return tuple(choices) or None

    # ---- the cards, in our own words

    async def _card_switch(self, _chat: str | None, target: str) -> str:
        slug, role_id, to = split3(target)
        workspace = self._workspace(slug)
        agent = None if workspace is None else await self._agent(workspace, role_id)
        if workspace is None or agent is None:
            return "Switch an agent of a project on or off."
        if to == ON:
            own = _cap_words(agent.agent.cap_minor)
            return (
                f"Switch the {agent.title} agent in {workspace.name} on. It runs only while "
                f"{workspace.name} is on and within its caps; its own cap: {own}. Allowing needs Windows "
                "Hello. To undo, switch it off on the Agents tab."
            )
        return (
            f"Switch the {agent.title} agent in {workspace.name} off. It takes no new runs until switched on "
            "again (that needs Windows Hello, on the Agents tab or here)."
        )

    async def _card_caps(self, _chat: str | None, target: str) -> str:
        slug, role_id, amount = split3(target)
        workspace = self._workspace(slug)
        agent = None if workspace is None else await self._agent(workspace, role_id)
        new = cap_minor(amount)
        if workspace is None or agent is None or new == -1:
            return "Change an agent's monthly cap."
        return (
            f"Change the {agent.title} agent's monthly cap in {workspace.name} from "
            f"{_cap_words(agent.agent.cap_minor)} to {_cap_words(new)} ({usd(agent.spent_minor)} spent this "
            "month). A cap is money, so allowing needs Windows Hello. To undo, set it back on the Agents tab."
        )

    async def _card_email(self, _chat: str | None, target: str) -> str:
        slug, message, mark = split3(target)
        workspace = self._workspace(slug)
        email = None if workspace is None else await self._waiting(workspace, message)
        if workspace is None or email is None or mark not in EmailMark:
            return "Mark a waiting email."
        return (
            f'Mark the {_email_words(email)} in {workspace.name} "{_MARK_WORDS[EmailMark(mark)]}". It and '
            "its repeats leave the Needs you list and Home's Action required; its class does not change and "
            "nothing is sent. To undo, use Unmark on the Email tab's Marked list."
        )

    async def _waiting(self, workspace: WorkspaceRow, message: str) -> WaitingEmail | None:
        emails = await self._doors.waiting_emails(workspace.workspace_id)
        return next((e for e in emails if str(e.message_id) == message), None)

    # ---- the changes, each checked again by its own page's rules

    async def _switch(
        self, principal: Principal, chat: str | None, target: str, signed: datetime | None
    ) -> str:
        workspace = await self._project_of(principal, chat, target)
        _, role_id, to = split3(target)
        agent = None if workspace is None else await self._agent(workspace, role_id)
        if workspace is None:
            raise ActFailed(_SWITCH_FAILED[AgentVerdict.NOT_ALLOWED])
        if agent is None:
            raise ActFailed(_SWITCH_FAILED[AgentVerdict.UNKNOWN_AGENT])
        verdict = await (await self._doors.agent_control()).set_agent(
            workspace.workspace_id,
            agent.agent.agent_id,
            enabled=to == ON,
            cap_minor=agent.agent.cap_minor,
            principal=principal.in_workspace(workspace.workspace_id),
            channel=Channel.DASHBOARD,
            step_up_at=signed if to == ON else None,
        )
        if verdict is not AgentVerdict.DONE:
            raise ActFailed(_SWITCH_FAILED.get(verdict, "The agent was not switched, so nothing changed."))
        if to == ON:
            return f"Switched the {agent.title} agent in {workspace.name} on. To undo, switch it off."
        return f"Switched the {agent.title} agent in {workspace.name} off. It takes no new runs."

    async def _set_cap(
        self, principal: Principal, chat: str | None, target: str, signed: datetime | None
    ) -> str:
        workspace = await self._project_of(principal, chat, target)
        _, role_id, amount = split3(target)
        agent = None if workspace is None else await self._agent(workspace, role_id)
        new = cap_minor(amount)
        if workspace is None:
            raise ActFailed(_CAP_FAILED[AgentVerdict.NOT_ALLOWED])
        if agent is None:
            raise ActFailed(_CAP_FAILED[AgentVerdict.UNKNOWN_AGENT])
        if new == -1:
            raise ActFailed(_CAP_FAILED[AgentVerdict.BAD_CAP])
        if signed is None:  # the money rule: never without the passkey, even to lower it
            raise ActFailed(_CAP_FAILED[AgentVerdict.NEEDS_PASSKEY])
        verdict = await (await self._doors.agent_control()).set_agent(
            workspace.workspace_id,
            agent.agent.agent_id,
            enabled=agent.agent.enabled,
            cap_minor=new,
            principal=principal.in_workspace(workspace.workspace_id),
            channel=Channel.DASHBOARD,
            step_up_at=signed,
        )
        if verdict is not AgentVerdict.DONE:
            raise ActFailed(_CAP_FAILED.get(verdict, "The cap was not changed, so nothing changed."))
        return f"The {agent.title} agent's monthly cap in {workspace.name} is now {_cap_words(new)}."

    async def _mark(
        self, principal: Principal, chat: str | None, target: str, _signed: datetime | None
    ) -> str:
        workspace = await self._project_of(principal, chat, target)
        _, message, mark = split3(target)
        if workspace is None:
            raise ActFailed(_MARK_NOT_ALLOWED)
        if mark not in EmailMark:
            raise ActFailed(_MARK_NOTHING)
        try:
            message_id = UUID(message)
        except ValueError:
            raise ActFailed(_MARK_NOTHING) from None
        marked = await self._doors.mark_email(
            workspace.workspace_id,
            principal.in_workspace(workspace.workspace_id),
            message_id,
            EmailMark(mark),
        )
        if marked is None:
            raise ActFailed(_MARK_NOT_ALLOWED)
        if not marked:
            raise ActFailed(_MARK_NOTHING)
        emails = "1 email" if marked == 1 else f"{marked} emails"
        return (
            f'Marked {emails} in {workspace.name} "{_MARK_WORDS[EmailMark(mark)]}". To undo, use Unmark '
            "on the Email tab's Marked list."
        )


def _email_by_place(words: str, choices: tuple[str, ...], chat: str | None) -> str | None:
    """The target ``<project>/<n>/<mark>`` names: the n-th email on that project's Needs you list.

    ``choices`` are the closed list in the list's own order (severe first, newest first), two marks
    each; an email's own id is taken too. In a project's chat the project may be left out.
    """
    parts = plain(words).split(SEP)
    if len(parts) == 2 and chat is not None:  # <n>/<mark>
        parts = [chat, *parts]
    if len(parts) != 3:  # <project>/<n>/<mark>
        return None
    project, which, mark = parts[0], parts[1], parts[2].replace("-", "_")
    emails = list(dict.fromkeys(split3(c)[1] for c in choices if split3(c)[0] == project))
    if which.isdigit() and 1 <= int(which) <= len(emails):
        which = emails[int(which) - 1]
    target = f"{project}{SEP}{which}{SEP}{mark}"
    return target if target in choices else None


def _switch_operations(target: str) -> tuple[Operation, ...]:
    """The Agents tab's lock: on is ``RESUME`` (with a passkey), off is the ``PAUSE_AGENT`` brake."""
    to = target.rpartition(SEP)[2]
    return (Operation.PAUSE_AGENT,) if to == OFF else (Operation.RESUME,)


__all__ = [
    "AGENT_CAPS",
    "AGENT_SWITCH",
    "EMAIL_MARK",
    "MAX_CAP_MINOR",
    "MAX_EMAILS",
    "ChatManage",
    "ManageDoors",
    "WaitingEmail",
    "cap_minor",
    "split3",
]
