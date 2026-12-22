"""The chat's setup helper on the laptop (ADR-SEC-021): its doors are bound late, and offer nothing before."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, cast
from uuid import UUID

import pytest

from agentzaaheen.core.api.email_needs_you import NOT_ALLOWED
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.chat_lesson import LESSON_KEEP
from agentzaaheen.core.policy.chat_manage import AGENT_CAPS, AGENT_SWITCH, EMAIL_MARK, WaitingEmail
from agentzaaheen.core.policy.chat_reply import EMAIL_REPLY_DRAFT, ReplyEmail
from agentzaaheen.core.policy.chat_setup import AGENT_ADD, CONNECT_OPEN, PROJECT_CREATE
from agentzaaheen.core.policy.lessons import Decided, LessonVerdict, RoleChoice
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.store import WorkspaceRow
from agentzaaheen.core.store.email_marks import EmailMark
from tests.fixtures.principals import ADMIN
from tests.unit.test_registry_roles import pack
from tools import dashboard_chat_setup, laptop_db
from tools.dashboard_chat_setup import LaptopSetupDoors, setup_kinds
from tools.dashboard_switches import LaptopSwitches

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
SHOP = WorkspaceRow(workspace_id=UUID("00000000-0000-4000-8000-0000000064c1"), slug="shop", name="Shop")
NEW = WorkspaceRow(
    workspace_id=UUID("00000000-0000-4000-8000-0000000064c2"), slug="new-site", name="New site"
)


@dataclass
class _Projects:
    rows: list[WorkspaceRow] = field(default_factory=lambda: [SHOP, NEW])

    async def active(self) -> list[WorkspaceRow]:
        return self.rows


@dataclass
class _Switches:
    projects: _Projects = field(default_factory=_Projects)
    drafts: object = None

    async def email_drafts(self) -> object:
        return self.drafts

    async def database(self) -> object:
        return _Database()

    async def name_source(self) -> object:  # pragma: no cover  # handed to the desk, never called here
        return None

    async def agent_control(self) -> str:
        return "agents"

    async def workspace_control(self) -> _Projects:
        return self.projects


class _Database:
    def scoped(self, tenant_id: UUID, workspace_id: UUID | None = None) -> tuple[UUID, UUID | None]:
        return tenant_id, workspace_id


MAIL = UUID("00000000-0000-4000-8000-0000000064c3")


@dataclass
class _Report:
    scope: object
    asked: list[tuple[datetime, int]] = field(default_factory=list)

    async def needs_you(self, *, since: datetime, limit: int) -> Any:
        self.asked.append((since, limit))
        group = SimpleNamespace(
            message_id=MAIL,
            mail_class="L4",
            received_at=NOW,
            repeats=2,
            rule_ids=("severe.money",),
            model_outcome="triage.model_answered",
        )
        return SimpleNamespace(groups=(group,), total=1)


@dataclass
class _Desk:
    verdict: str
    marks: list[tuple[UUID, str, UUID, EmailMark]] = field(default_factory=list)

    async def mark(self, workspace_id: UUID, principal: Principal, message_id: UUID, mark: EmailMark) -> Any:
        self.marks.append((workspace_id, principal.actor, message_id, mark))
        return SimpleNamespace(verdict=self.verdict, marked=2)


def _spec(name: str, applies_to: object) -> ConnectSpec:
    return cast(ConnectSpec, SimpleNamespace(display_name=name, applies_to=applies_to))


def test_the_kinds_are_the_setup_helpers(tmp_path: Path) -> None:
    pack(tmp_path, "monitoring")
    doors, kinds = setup_kinds(load_roles(tmp_path), lambda: NOW)
    assert [k.kind for k in kinds] == [
        PROJECT_CREATE,
        AGENT_ADD,
        CONNECT_OPEN,
        AGENT_SWITCH,
        AGENT_CAPS,
        EMAIL_MARK,
        EMAIL_REPLY_DRAFT,
        LESSON_KEEP,
    ]
    assert [p.id for p in doors.library().packs] == ["monitoring"]


def test_unbound_doors_offer_nothing_and_refuse_to_change_anything(tmp_path: Path) -> None:
    doors = LaptopSetupDoors(load_roles(tmp_path))
    assert doors.workspaces() == ()
    assert doors.connectors("shop") == ()
    asyncio.run(doors.refresh())  # nothing to refresh yet
    with pytest.raises(RuntimeError, match="laptop database"):
        asyncio.run(doors.agent_control())


def test_bound_doors_read_the_dashboards_own_lists(tmp_path: Path) -> None:
    doors = LaptopSetupDoors(load_roles(tmp_path))
    switches = _Switches()
    directory = WorkspaceDirectory([SHOP])
    catalogue: Mapping[str, ConnectSpec] = {
        "paddle": _spec("Paddle", ("shop",)),
        "github": _spec("GitHub", "any"),
        "stripe": _spec("Stripe", ("blog",)),
    }
    doors.bind_switches(cast(LaptopSwitches, switches))
    doors.bind(directory, lambda: catalogue)
    assert doors.workspaces() == (SHOP,)
    assert doors.connectors("shop") == [("github", "GitHub"), ("paddle", "Paddle")]

    async def body() -> tuple[Any, Any]:
        await doors.refresh()  # a project was just added in the chat: the list is read again
        return await doors.agent_control(), await doors.workspace_control()

    agents, projects = asyncio.run(body())
    assert (agents, projects) == ("agents", switches.projects)
    assert directory.find("new-site") == NEW


def test_bound_doors_read_and_mark_emails_as_the_email_tab_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dashboard_chat_setup, "EmailReportRows", _Report)
    doors = LaptopSetupDoors(load_roles(tmp_path), lambda: NOW)
    doors.bind_switches(cast(LaptopSwitches, _Switches()))
    waiting = asyncio.run(doors.waiting_emails(SHOP.workspace_id))
    assert waiting == [WaitingEmail(MAIL, "L4", NOW, 2, ("mentions a payment or money",))]
    marked = _Desk("email_marks.marked")
    doors._emails = cast(Any, marked)
    assert asyncio.run(doors.mark_email(SHOP.workspace_id, ADMIN, MAIL, EmailMark.DEALT_WITH)) == 2
    assert marked.marks == [(SHOP.workspace_id, ADMIN.actor, MAIL, EmailMark.DEALT_WITH)]
    doors._emails = cast(Any, _Desk(NOT_ALLOWED))
    assert asyncio.run(doors.mark_email(SHOP.workspace_id, ADMIN, MAIL, EmailMark.DEALT_WITH)) is None


# ---- the chat's reply draft (ADR-SEC-002 amendment e) ------------------------------------------------------

LIVE = UUID("00000000-0000-4000-8000-0000000064c4")
SHARED = UUID("00000000-0000-4000-8000-0000000064c5")
NO_SENDER = UUID("00000000-0000-4000-8000-0000000064c6")


def _recent(
    message_id: UUID, connector: str, mailbox: str | None, *, subject: str = "Order <b>help</b>"
) -> Any:
    return SimpleNamespace(
        message_id=message_id,
        connector=connector,
        mailbox=mailbox,
        received_at=NOW,
        sender="jane@example.com",
        subject=subject,
    )


@dataclass
class _Recent:
    scope: object
    asked: list[datetime] = field(default_factory=list)

    async def recent(self, *, since: datetime) -> Any:
        self.asked.append(since)
        emails = (
            _recent(LIVE, "gmail", None, subject="\u202eOrder <b>help</b>"),
            _recent(SHARED, "outlook", "team@example.com", subject=""),
            _recent(NO_SENDER, "imap", None),
        )
        return SimpleNamespace(emails=emails, total=3)


@dataclass
class _State:
    """The Email tab's reply rule, as a stand-in: gmail and outlook's shared mailbox can send; imap can't."""

    addresses: dict[str, str | None] = field(
        default_factory=lambda: {"gmail": "support@example.com", "outlook": None, "imap": None}
    )

    def ready(self, connector: str, mailbox: str | None) -> bool:
        return connector in {"gmail", "outlook"}


@dataclass
class _Drafts:
    calls: list[tuple[UUID, UUID, str, str, str | None]] = field(default_factory=list)

    async def write(
        self, workspace_id: UUID, email_id: UUID, body: str, principal: Principal, *, via: str | None = None
    ) -> Any:
        self.calls.append((workspace_id, email_id, body, principal.actor, via))
        return SimpleNamespace(
            verdict=SimpleNamespace(value="email_draft.bad_body"), detail="email.not_plain_text"
        )


def test_bound_doors_list_only_emails_a_reply_can_go_to_and_write_through_the_email_tab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def state(scope: object, emails: Any) -> _State:
        assert {c for c, _ in emails} == {"gmail", "outlook", "imap"}
        return _State()

    monkeypatch.setattr(dashboard_chat_setup, "EmailReportRows", _Recent)
    monkeypatch.setattr(dashboard_chat_setup, "reply_state", state)
    doors = LaptopSetupDoors(load_roles(tmp_path), lambda: NOW)
    drafts = _Drafts()
    switches = _Switches()
    switches.drafts = drafts
    doors.bind_switches(cast(LaptopSwitches, switches))
    emails = asyncio.run(doors.reply_emails(SHOP.workspace_id))
    assert emails == [
        # The subject cleaned to one plain line (no markup, no control or format characters).
        ReplyEmail(LIVE, NOW, "jane@example.com", "Order help", "support@example.com"),
        # A shared mailbox's email is answered from that mailbox.
        ReplyEmail(SHARED, NOW, "jane@example.com", "(no subject)", "team@example.com"),
    ]
    said = asyncio.run(doors.write_reply(SHOP.workspace_id, ADMIN, LIVE, "Hello."))
    assert said == ("email_draft.bad_body", "email.not_plain_text")
    assert drafts.calls == [(SHOP.workspace_id, LIVE, "Hello.", ADMIN.actor, "chat")]


class _LessonDesk:
    """The Lessons card's desk as the chat's door uses it: who, and Teach (``via: chat``)."""

    made: ClassVar[list[tuple[object, UUID, object, object]]] = []
    taught: ClassVar[list[tuple[UUID, str, str, str, str | None]]] = []

    def __init__(
        self, database: object, tenant_id: UUID, *, clock: object, names: object, library: object
    ) -> None:
        self.made.append((database, tenant_id, names, library))

    async def roles(self, workspace_id: UUID) -> list[RoleChoice]:
        return [RoleChoice("role:writer", "Writer"), RoleChoice("task:email_reply", "Email replies (chat)")]

    async def teach(
        self, workspace_id: UUID, principal: Principal, applies_to: str, text: str, *, via: str | None = None
    ) -> Decided:
        self.taught.append((workspace_id, principal.actor, applies_to, text, via))
        return Decided(LessonVerdict.TEXT_REFUSED)


def test_bound_doors_list_who_and_teach_through_the_lessons_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dashboard_chat_setup, "LessonDesk", _LessonDesk)
    _LessonDesk.made, _LessonDesk.taught = [], []
    doors = LaptopSetupDoors(load_roles(tmp_path), lambda: NOW)
    with pytest.raises(RuntimeError, match="laptop database"):
        asyncio.run(doors.lesson_roles(SHOP.workspace_id))
    switches = _Switches()
    doors.bind_switches(cast(LaptopSwitches, switches))
    roles = asyncio.run(doors.lesson_roles(SHOP.workspace_id))
    assert [r.applies_to for r in roles] == ["role:writer", "task:email_reply"]
    said = asyncio.run(doors.teach_lesson(SHOP.workspace_id, ADMIN, "role:writer", "Be brief."))
    assert said == "lesson.text_refused"
    assert _LessonDesk.taught == [(SHOP.workspace_id, ADMIN.actor, "role:writer", "Be brief.", "chat")]
    # One desk, on the laptop's database, its text checked with the customer-name list, the roles' own titles.
    assert _LessonDesk.made == [
        (switches.database, laptop_db.LAPTOP_TENANT, switches.name_source, doors.library())
    ]
