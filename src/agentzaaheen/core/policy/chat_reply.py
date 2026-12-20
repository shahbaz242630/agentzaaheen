r"""The chat writes an email reply draft for the person asking (ADR-SEC-002 amendment e, 20 Dec 2026).

One kind for the chat's Deny / Allow once (``policy.chat_allow``), behind exactly
the lock of the Email tab's "Write a reply" (amendment d), and **never "Always
allow"**:

- ``email.reply_draft`` (tool ``write_email_reply``): ``<project>/<email>/<body>``.
  Its operation is ``WRITE_EMAIL_REPLY`` (an owner's or admin's, no passkey: it
  only makes a draft), with ``READ_EMAIL_DRAFT`` (the card shows the email's
  sender and subject, an admin's to read, as on the Email tab).

**A closed choice of email.** The choices are made fresh for the person and the
chat (SP-2), as the setup helper's: the stored emails of the projects this
person may write replies in (a project's chat: that project only; the Board's:
every one of theirs), the newest first, at most :data:`MAX_REPLY_EMAILS` per
project, and only those a reply could be sent to now (the mailbox's sender is
live; a shared mailbox's email: its sender replies from shared mailboxes and
the mailbox is still listed). The door reads them with the Email tab's own rule
(``core.api.email_needs_you.reply_state``). Judged again when asked, when
answered, and once more before the draft is written; the draft route itself
checks the role, the email and the sender a last time.

**The model never reads a sender or a subject.** Those are a customer's words
(``customer-pii``) and the chat may run on a cloud model (ADR-SEC-001: customer
data never goes). The model names the email in the person's own words ("the
invoice question", "jane"), or by its place among the newest (1 = newest), and
code matches them against each choice's sender and subject here
(:meth:`ChatReply.which`); no match, or more than one, is a plain sentence back
to the model, never a list of emails. The person sees the email's date, sender
and subject on the card (plain text, cleaned of markup and control characters
by the door) and checks it before Allow.

**Words only from the model.** The model writes ``<email> | <body>``: the body
only (``\n`` for a new line). The recipient (the stored email's sender), the
thread and the mailbox the reply goes from are read from the stored email by
code, exactly as amendment d. The body passes the same rules as a person's own
reply (plain text, no links or bare addresses, length) here at ask time and
again in the draft path, which also runs the customer-scoped leak check and
holds it while the customer-name list is empty.

**Tainted and labelled.** The draft is marked tainted (a model wrote it) and
``via: chat``, ``written_by`` the person who allowed it: the Email reply drafts
list shows "Written by the chat for <person>". The card shows the exact body
(``quote``), the recipient and the mailbox before Allow. Sending is unchanged:
only approve and send, with that person's passkey, one email; STOP ALL stops it.

Logs and audit entries carry codes and counts only: never an address, a
subject or a body (the chat's ask entries hash the target).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from agentzaaheen.core.llm_gateway.tools import words
from agentzaaheen.core.policy.access import Operation
from agentzaaheen.core.policy.chat_allow import ActFailed, ActionKind, Level, plain
from agentzaaheen.core.policy.chat_setup import SEP, ChatSetup, SetupDoors, may
from agentzaaheen.core.policy.email_drafts import body_problem
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import WorkspaceRow

EMAIL_REPLY_DRAFT = "email.reply_draft"
MAX_REPLY_EMAILS = 12  # emails offered per project: the newest a reply could be sent to now
BAR = "|"  # between the email the model names and the body it writes
NEW_LINE = "\\n"  # how the model writes a new line in its one-line tool argument
WRITTEN = "email_draft.written"  # the draft route's own verdict when the draft was kept
_NEWEST = frozenset({"latest", "newest", "last"})
_MIN_PREFIX = 4  # a word of the person's matches a longer one in the email from this many letters
_MAX_LABELS = 2_000  # emails whose words are kept for matching; past it, the oldest go
# Words that say nothing about which email: never counted when matching.
_FILLER = frozenset(
    {
        "a", "an", "the", "email", "emails", "mail", "message", "from", "about", "to", "reply", "re", "fw",
        "fwd", "customer", "client", "who", "asked", "asking", "of", "for", "on", "in", "and", "their",
        "that", "with", "is", "my", "our", "please", "one", "sent", "wrote", "his", "her", "them", "it",
        "this",
    }
)  # fmt: skip

_NOT_ALLOWED = "Your role can't write email replies there, so no draft was made."
_GONE = (
    "That email can no longer be answered from here (it is gone, or its mailbox has no live sender now), "
    "so no draft was made."
)
_FAILED: dict[str, str] = {
    "email_draft.not_allowed": _NOT_ALLOWED,
    "email_draft.bad_body": "The reply breaks a draft rule (plain text only, no links), so none was made.",
    "email_draft.email_gone": _GONE,
    "email_draft.no_sender": _GONE,
    "email_draft.shared_no_sender": _GONE,
    "email_draft.already_decided": "The same reply to that email is already in Email reply drafts.",
}


@dataclass(frozen=True)
class ReplyEmail:
    """One stored email a reply could be sent to now, as the card names it.

    ``sender`` and ``subject`` are a customer's words, cleaned by the door to one plain line (no markup,
    no control characters): shown to the person on the card, matched here, never given to the model,
    never logged. ``mailbox`` is the address the reply would go from.
    """

    message_id: UUID
    received_at: datetime
    sender: str
    subject: str
    mailbox: str


class ReplyDoors(SetupDoors, Protocol):
    """The setup helper's doors, plus the Email tab's emails and draft route (the laptop's doors)."""

    async def reply_emails(self, workspace_id: UUID) -> Sequence[ReplyEmail]:
        """The project's stored emails a reply could be sent to now, newest first, at most 12."""
        ...

    async def write_reply(
        self, workspace_id: UUID, principal: Principal, email_id: UUID, body: str
    ) -> tuple[str, str | None]:
        """Keep the chat's reply as a draft through the Email tab's own route: ``(verdict, rule code)``."""
        ...


def unescaped(body: str) -> str:
    r"""The model's one-line body as the reply is written: ``\n`` becomes a new line, ends trimmed."""
    return "\n".join(line.rstrip() for line in body.replace(NEW_LINE, "\n").split("\n")).strip()


def reply_parts(target: str) -> tuple[str, UUID, str] | None:
    """``(project, email id, body)`` from a ``<project>/<email id>/<body>`` target; ``None``: not one."""
    parts = target.split(SEP, 2)
    if len(parts) != 3 or not parts[0] or not parts[2]:  # project, email, body
        return None
    try:
        email_id = UUID(parts[1])
    except ValueError:
        return None
    return (parts[0], email_id, parts[2]) if str(email_id) == parts[1] else None


def body_ok(target: str) -> bool:
    """Whether ``target`` is ``<project>/<email>/<body>`` with a body the draft rules accept."""
    parts = reply_parts(target)
    return parts is not None and body_problem(parts[2]) is None


def quote(target: str) -> str | None:
    """The body the card shows word for word."""
    parts = reply_parts(target)
    return None if parts is None else parts[2]


def _when(at: datetime) -> str:
    return at.strftime("%d %b %Y, %H:%M UTC")


def _matches(asked: str, found: frozenset[str]) -> bool:
    """One word of the person's names one of the email's: the same, or the start of a longer one."""
    if asked in found:
        return True
    long_enough = [w for w in found if len(w) >= _MIN_PREFIX] if len(asked) >= _MIN_PREFIX else []
    return any(w.startswith(asked) or asked.startswith(w) for w in long_enough)


class ChatReply:
    """``email.reply_draft`` over the dashboard's own doors (read fresh at every use)."""

    def __init__(self, doors: ReplyDoors, clock: Callable[[], datetime]) -> None:
        self._doors = doors
        self._clock = clock
        self._setup = ChatSetup(doors, clock)  # its walls: which projects this chat may name, for whom
        self._labels: dict[str, frozenset[str]] = {}  # choice -> the words of its sender and subject
        self._log = get_logger("agentzaaheen.chat_setup")

    def kinds(self) -> tuple[ActionKind, ...]:
        """``email.reply_draft``."""
        return (
            ActionKind(
                kind=EMAIL_REPLY_DRAFT,
                tool="write_email_reply",
                level=Level.DRAFT,
                operation=Operation.WRITE_EMAIL_REPLY,
                also=(Operation.READ_EMAIL_DRAFT,),  # the card shows the email's sender and subject
                choices=(),
                description=(
                    "Write a plain-text reply to one stored email, kept as a draft in Email reply drafts. "
                    "It goes only to that email's sender, from the mailbox it came to; nothing is sent: "
                    "the person approves and sends it themselves."
                ),
                says="Write a reply draft to an email.",
                always=False,
                hint=(
                    "<project>/<which email> | <the reply>, which email = a few words from its sender or "
                    "subject as the person said them, or 1 for the newest; in a project's chat leave the "
                    "project out. The reply: plain text on one line, \\n for a new line, no links or web "
                    "addresses, open with a greeting"
                ),
                example=(
                    "reply to the invoice email in Shop: we will send it today",
                    "Shop/invoice | Hello,\\nThank you for your email. We will send the invoice today."
                    "\\nKind regards",
                ),
                offer=self._offer,
                accepts=body_ok,
                texts=True,
                resolve_by=self.which,
                scope=self._project_of,
                card=self._card,
                act=self._write,
                quote=quote,
            ),
        )

    # ---- which project, which email

    async def _project_of(self, principal: Principal, chat: str | None, target: str) -> WorkspaceRow | None:
        return await self._setup.project_of(principal, chat, target)

    def _workspace(self, slug: str) -> WorkspaceRow | None:
        return next((w for w in self._doors.workspaces() if w.slug == slug), None)

    async def _email(self, workspace: WorkspaceRow, email_id: UUID) -> ReplyEmail | None:
        emails = await self._doors.reply_emails(workspace.workspace_id)
        return next((e for e in emails if e.message_id == email_id), None)

    async def _offer(self, principal: Principal, chat: str | None) -> tuple[str, ...] | None:
        now = self._clock()
        choices: list[str] = []
        for workspace in self._setup.projects(principal, chat):
            role = principal.role_in(workspace.workspace_id)
            if not may(role, now, Operation.WRITE_EMAIL_REPLY, Operation.READ_EMAIL_DRAFT):
                continue
            emails = await self._doors.reply_emails(workspace.workspace_id)
            for email in emails[:MAX_REPLY_EMAILS]:
                choice = f"{workspace.slug}{SEP}{email.message_id}"
                choices.append(choice)
                self._remember(choice, email)
        say(self._log, "chat_setup_offered", kind=EMAIL_REPLY_DRAFT, count=len(choices))
        return tuple(choices) or None

    def _remember(self, choice: str, email: ReplyEmail) -> None:
        """Keep the words of an offered email's sender and subject, to match the model's words against."""
        if choice not in self._labels and len(self._labels) >= _MAX_LABELS:
            del self._labels[next(iter(self._labels))]
        self._labels[choice] = frozenset(words(f"{email.sender} {email.subject}"))

    def which(self, words_given: str, choices: tuple[str, ...], chat: str | None) -> str | None:
        """The target ``<email> | <body>`` names: ``<project>/<email id>/<body>``, or ``None``.

        The email is named by the person's own words (matched against each offered email's sender and
        subject: the one that matches best, if only one does), by its place among a project's newest
        (``1`` or ``latest``), or by its id. Only an email on ``choices`` (made for this person) is found.
        """
        named, bar, body = words_given.partition(BAR)
        text = unescaped(body)
        if not bar or not text:
            return None
        found = self._which_email(" ".join(named.split()), choices, chat)
        return None if found is None else f"{found}{SEP}{text}"

    def _which_email(self, named: str, choices: tuple[str, ...], chat: str | None) -> str | None:
        project = chat
        head, sep, rest = named.partition(SEP)
        if sep and plain(head) in {c.partition(SEP)[0] for c in choices}:
            project, named = plain(head), rest.strip()
        pool = [c for c in choices if project is None or c.partition(SEP)[0] == project]
        place = 1 if named.casefold() in _NEWEST else int(named) if named.isdigit() else 0
        if place:  # the n-th newest: only within one project
            one_project = len({c.partition(SEP)[0] for c in pool}) == 1
            return pool[place - 1] if one_project and place <= len(pool) else None
        by_id = [c for c in pool if c.partition(SEP)[2] == named.casefold()]
        if by_id:
            return by_id[0]
        asked = [w for w in words(named) if w not in _FILLER]
        if not asked:
            return None
        scores = {c: sum(_matches(w, self._labels.get(c, frozenset())) for w in asked) for c in pool}
        best = max(scores.values(), default=0)
        winners = [c for c, score in scores.items() if score == best]
        return winners[0] if best > 0 and len(winners) == 1 else None

    # ---- the card, in our own words (the email's sender and subject as plain text)

    async def _card(self, _chat: str | None, target: str) -> str:
        parts = reply_parts(target)
        workspace = None if parts is None else self._workspace(parts[0])
        email = None if parts is None or workspace is None else await self._email(workspace, parts[1])
        if workspace is None or email is None:
            return "Write a reply draft to an email."
        return (
            f"Write a reply draft to {email.sender}, from the mailbox {email.mailbox}, answering their email "
            f'of {_when(email.received_at)} in {workspace.name}: "{email.subject}". The reply is below, word '
            "for word. Nothing is sent: it waits in Email reply drafts, marked written by the chat for you, "
            "until someone approves and sends it with Windows Hello."
        )

    # ---- the draft, checked again by the Email tab's own route

    async def _write(
        self, principal: Principal, chat: str | None, target: str, _signed: datetime | None
    ) -> str:
        workspace = await self._project_of(principal, chat, target)
        parts = reply_parts(target)
        if workspace is None or parts is None:  # outside this person's walls now, or not this chat's project
            self._refused("not_allowed")
            raise ActFailed(_NOT_ALLOWED)
        _, email_id, body = parts
        if await self._email(workspace, email_id) is None:  # gone, or its sender is no longer live
            self._refused("email_gone")
            raise ActFailed(_GONE)
        verdict, _rule = await self._doors.write_reply(
            workspace.workspace_id, principal.in_workspace(workspace.workspace_id), email_id, body
        )
        if verdict != WRITTEN:
            self._refused(verdict.rpartition(".")[2] or "failed")
            raise ActFailed(_FAILED.get(verdict, "The reply draft was not made."))
        return (
            f"The reply draft is in Email reply drafts on {workspace.name}'s Email tab. Nothing was sent: "
            "check it there and approve and send it with Windows Hello."
        )

    def _refused(self, reason: str) -> None:
        say(self._log, "chat_reply_refused", reason=reason)


__all__ = [
    "BAR",
    "EMAIL_REPLY_DRAFT",
    "MAX_REPLY_EMAILS",
    "WRITTEN",
    "ChatReply",
    "ReplyDoors",
    "ReplyEmail",
    "body_ok",
    "quote",
    "reply_parts",
    "unescaped",
]
