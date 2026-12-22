"""The chat's setup helper on this laptop (ADR-SEC-021, amended): its kinds, over the dashboard's doors.

The kinds are made before the database opens and before the project list and
the Connect catalogue exist, so the doors are bound as each part is ready
(:meth:`LaptopSetupDoors.bind_switches`, :meth:`LaptopSetupDoors.bind`). Until
then the kinds offer nothing: the chat simply has no setup tools yet.

The amendment's kinds (``policy.chat_manage``: switch an agent, set its cap,
mark an email) use the same doors; an email is marked through the Email tab's
own desk (:class:`~agentzaaheen.core.api.email_needs_you.EmailNeedsYouDesk`), so
its audit entry and its repeat group are the tab's.

The chat's reply draft (``policy.chat_reply``, ADR-SEC-002 amendment e) reads the
Email tab's "Recent emails" and keeps only those its own rule says a reply could
be sent to now (:func:`~agentzaaheen.core.api.email_needs_you.reply_state`), and
writes the draft through the Email tab's own route
(:meth:`~agentzaaheen.core.api.email_drafts.EmailDraftDesk.write`, ``via="chat"``).

The chat's offer to keep a correction as a lesson (``policy.chat_lesson``, ADR-050) reads the Lessons
card's own list of who a lesson can be for and keeps it through the card's own Teach
(:meth:`~agentzaaheen.core.policy.lessons.LessonDesk.teach`, ``via="chat"``), with the customer-name list.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from uuid import UUID

from agentzaaheen.core.api.connections import offered
from agentzaaheen.core.api.email_drafts import VIA_CHAT
from agentzaaheen.core.api.email_needs_you import (
    NOT_ALLOWED,
    RECENT_WINDOW,
    EmailNeedsYouDesk,
    reply_state,
    why_flagged,
)
from agentzaaheen.core.api.email_report import clean
from agentzaaheen.core.api.emails_waiting import HOME_WAITING_WINDOW
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.policy import AgentControl, Principal, WorkspaceControl
from agentzaaheen.core.policy.chat_allow import ActionKind
from agentzaaheen.core.policy.chat_lesson import ChatLesson
from agentzaaheen.core.policy.chat_manage import MAX_EMAILS, ChatManage, WaitingEmail
from agentzaaheen.core.policy.chat_reply import MAX_REPLY_EMAILS, ChatReply, ReplyEmail
from agentzaaheen.core.policy.chat_setup import ChatSetup
from agentzaaheen.core.policy.lessons import LessonDesk, RoleChoice
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.store import WorkspaceRow
from agentzaaheen.core.store.email_marks import EmailMark
from agentzaaheen.core.store.email_report import EmailReportRows
from tools import laptop_db
from tools.dashboard_switches import LaptopSwitches

Catalogue = Callable[[], Mapping[str, ConnectSpec]]
# A card's room for an outsider's words: the card's own words stay under its 600 characters.
CARD_SENDER_CHARS = 70
CARD_SUBJECT_CHARS = 90
CARD_MAILBOX_CHARS = 80


class LaptopSetupDoors:
    """What the setup kinds read and change, bound late (see the module text)."""

    def __init__(self, library: RoleLibrary, clock: Callable[[], datetime] | None = None) -> None:
        self._library = library
        self._clock = clock or (lambda: datetime.now(UTC))
        self._switches: LaptopSwitches | None = None
        self._emails: EmailNeedsYouDesk | None = None
        self._directory: WorkspaceDirectory | None = None
        self._catalogue: Catalogue | None = None
        self._lessons: LessonDesk | None = None

    def bind_switches(self, switches: LaptopSwitches) -> None:
        """Use these switches' agents, projects and emails (the laptop database)."""
        self._switches = switches
        self._emails = EmailNeedsYouDesk(switches.database, laptop_db.LAPTOP_TENANT, clock=self._clock)

    def bind(self, directory: WorkspaceDirectory, catalogue: Catalogue | None) -> None:
        """Use the dashboard's own project list, and the Connect screen's catalogue (``None``: no Connect)."""
        self._directory = directory
        self._catalogue = catalogue

    def workspaces(self) -> Sequence[WorkspaceRow]:
        """The active projects (none until bound)."""
        return () if self._directory is None else self._directory.all()

    def library(self) -> RoleLibrary:
        """The role library."""
        return self._library

    def connectors(self, slug: str) -> Sequence[tuple[str, str]]:
        """The services the Connect screen offers this project, as its wizard lists them."""
        if self._catalogue is None:
            return ()
        return [
            (c, spec.display_name) for c, spec in sorted(self._catalogue().items()) if offered(spec, slug)
        ]

    async def agent_control(self) -> AgentControl:
        """The agents' rules (the Agents tab's)."""
        return await self._ready().agent_control()

    async def workspace_control(self) -> WorkspaceControl:
        """The projects' rules (the Add a project form's)."""
        return await self._ready().workspace_control()

    async def refresh(self) -> None:
        """Read the active projects again, as adding one on its page does."""
        if self._directory is not None:
            self._directory.replace(await (await self.workspace_control()).active())

    async def waiting_emails(self, workspace_id: UUID) -> list[WaitingEmail]:
        """The project's email groups waiting for a person, as the Email tab lists them (our words only)."""
        database = await self._ready().database()
        rows = EmailReportRows(database.scoped(laptop_db.LAPTOP_TENANT, workspace_id))
        found = await rows.needs_you(since=self._clock() - HOME_WAITING_WINDOW, limit=MAX_EMAILS)
        return [
            WaitingEmail(
                message_id=g.message_id,
                mail_class=g.mail_class,
                received_at=g.received_at,
                repeats=g.repeats,
                why=why_flagged(g.mail_class, g.rule_ids, g.model_outcome),
            )
            for g in found.groups
        ]

    async def mark_email(
        self, workspace_id: UUID, principal: Principal, message_id: UUID, mark: EmailMark
    ) -> int | None:
        """Mark the email's group through the Email tab's own desk (its audit entry); ``None``: may not."""
        self._ready()
        if self._emails is None:  # pragma: no cover  # bound with the switches
            raise RuntimeError("the chat's setup helper needs the laptop database")
        done = await self._emails.mark(workspace_id, principal, message_id, mark)
        return None if done.verdict == NOT_ALLOWED else done.marked

    async def reply_emails(self, workspace_id: UUID) -> list[ReplyEmail]:
        """The project's emails a reply could be sent to now (the Email tab's rule), newest first."""
        database = await self._ready().database()
        scope = database.scoped(laptop_db.LAPTOP_TENANT, workspace_id)
        found = await EmailReportRows(scope).recent(since=self._clock() - RECENT_WINDOW)
        state = await reply_state(scope, ((e.connector, e.mailbox) for e in found.emails))
        ready = [e for e in found.emails if state.ready(e.connector, e.mailbox)][:MAX_REPLY_EMAILS]
        return [
            ReplyEmail(
                message_id=e.message_id,
                received_at=e.received_at,
                sender=clean(e.sender, CARD_SENDER_CHARS),
                subject=clean(e.subject, CARD_SUBJECT_CHARS) or "(no subject)",
                mailbox=clean(
                    e.mailbox or state.addresses.get(e.connector) or e.connector,
                    CARD_MAILBOX_CHARS,
                ),
            )
            for e in ready
        ]

    async def write_reply(
        self, workspace_id: UUID, principal: Principal, email_id: UUID, body: str
    ) -> tuple[str, str | None]:
        """Keep the chat's reply as a draft through the Email tab's own route (``via: chat``, tainted)."""
        desk = await self._ready().email_drafts()
        step = await desk.write(workspace_id, email_id, body, principal, via=VIA_CHAT)
        return step.verdict.value, step.detail

    async def lesson_roles(self, workspace_id: UUID) -> list[RoleChoice]:
        """Who a lesson can be for in the project, as the Lessons card's Teach form lists them."""
        return await self._lesson_desk().roles(workspace_id)

    async def teach_lesson(self, workspace_id: UUID, principal: Principal, applies_to: str, text: str) -> str:
        """Keep the chat's sentence through the Lessons card's own Teach (``via: chat``): its verdict."""
        done = await self._lesson_desk().teach(workspace_id, principal, applies_to, text, via=VIA_CHAT)
        return done.verdict.value

    def _lesson_desk(self) -> LessonDesk:
        switches = self._ready()
        if self._lessons is None:  # its text checked with the customer-name list, as the card's own
            self._lessons = LessonDesk(
                switches.database,
                laptop_db.LAPTOP_TENANT,
                clock=self._clock,
                names=switches.name_source,
                library=self._library,
            )
        return self._lessons

    def _ready(self) -> LaptopSwitches:
        if self._switches is None:
            raise RuntimeError("the chat's setup helper needs the laptop database")
        return self._switches


def setup_kinds(
    library: RoleLibrary, clock: Callable[[], datetime]
) -> tuple[LaptopSetupDoors, tuple[ActionKind, ...]]:
    """The setup helper's kinds (and its amendment's) and the doors to bind once each part is ready."""
    doors = LaptopSetupDoors(library, clock)
    return doors, (
        *ChatSetup(doors, clock).kinds(),
        *ChatManage(doors, clock).kinds(),
        *ChatReply(doors, clock).kinds(),
        *ChatLesson(doors, clock).kinds(),
    )
