"""The chat's agent.switch, agent.caps and email.mark against a real Postgres (ADR-SEC-021 amended).

Asked and allowed through the real ask-and-answer rules; each change made by its
page's own rules (``AgentControl.set_agent``, the Email tab's desk), so the
database keeps its own checks (a switch-on or a higher cap needs a fresh
step-up) and the audit log gets the page's entries (``agents.set``,
``email.marked``). A mark made in the chat is undone from the Email tab.

Every address is example.com; every name is made up here.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest

from agentzaaheen.core.api.email_needs_you import UNMARKED, EmailNeedsYouDesk, why_flagged
from agentzaaheen.core.llm_gateway import ToolCall
from agentzaaheen.core.policy import AgentControl, Channel, Principal, WorkspaceControl
from agentzaaheen.core.policy.chat_allow import AllowVerdict, Answer, ChatAllowControl
from agentzaaheen.core.policy.chat_manage import MAX_EMAILS, ChatManage, WaitingEmail
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.store import AgentRows, AuditRows, Database, WorkspaceRow
from agentzaaheen.core.store.email_marks import EmailMark
from agentzaaheen.core.store.email_report import EmailReportRows
from tests.fixtures.principals import MEMBER, OWNER
from tests.integration.conftest import ScratchDb, open_db, run
from tests.integration.test_email_marks import _inbox
from tests.integration.test_email_sends import (
    NOW,
    SHOP,
    TENANT,
    _workspaces,  # noqa: F401  # the autouse fixture: the tenant and both workspaces exist first
)
from tests.unit.test_registry_roles import pack

SHOP_ROW = WorkspaceRow(workspace_id=SHOP, slug="shop", name="Shop")
SINCE = NOW - timedelta(days=7)
CREDENTIAL: dict[str, object] = {"id": "signed"}


@dataclass
class _Passkeys:
    """Windows Hello stand-in: each signature is fresh (a second later than the last)."""

    signed: list[str] = field(default_factory=list)

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        return {"challenge": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        self.signed.append(purpose)
        return NOW - timedelta(seconds=30 - len(self.signed))


@dataclass
class _Doors:
    db: Database
    lib: RoleLibrary

    def workspaces(self) -> Sequence[WorkspaceRow]:
        return [SHOP_ROW]

    def library(self) -> RoleLibrary:  # pragma: no cover  # not used by these kinds
        return self.lib

    def connectors(self, slug: str) -> Sequence[tuple[str, str]]:  # pragma: no cover  # not used here
        return ()

    async def agent_control(self) -> AgentControl:
        return AgentControl(self.db, TENANT, self.lib, lambda: NOW)

    async def workspace_control(self) -> WorkspaceControl:  # pragma: no cover  # not used here
        raise AssertionError

    async def refresh(self) -> None:  # pragma: no cover  # not used here
        raise AssertionError

    async def waiting_emails(self, workspace_id: UUID) -> list[WaitingEmail]:
        found = await EmailReportRows(self.db.scoped(TENANT, workspace_id)).needs_you(
            since=SINCE, limit=MAX_EMAILS
        )
        return [
            WaitingEmail(
                g.message_id,
                g.mail_class,
                g.received_at,
                g.repeats,
                why_flagged(g.mail_class, g.rule_ids, ""),
            )
            for g in found.groups
        ]

    async def mark_email(
        self, workspace_id: UUID, principal: Principal, message_id: UUID, mark: EmailMark
    ) -> int | None:
        done = await _desk(self.db).mark(workspace_id, principal, message_id, mark)
        return None if done.verdict == "email_marks.not_allowed" else done.marked


def _desk(db: Database) -> EmailNeedsYouDesk:
    async def opened() -> Database:
        return db

    return EmailNeedsYouDesk(opened, TENANT, clock=lambda: NOW)


@pytest.fixture
def library(tmp_path: Path) -> RoleLibrary:
    pack(tmp_path, "monitoring")
    return load_roles(tmp_path)


def _allow(db: Database, library: RoleLibrary, passkeys: _Passkeys) -> ChatAllowControl:
    doors = _Doors(db, library)
    return ChatAllowControl(
        db,
        TENANT,
        SHOP,
        kinds=ChatManage(doors, lambda: NOW).kinds(),
        passkeys=passkeys,
        clock=lambda: NOW,
    )


async def _allowed(
    allow: ChatAllowControl, who: Principal, tool: str, words: str, credential: dict[str, object] | None
) -> tuple[AllowVerdict, str | None]:
    (outcome,) = await allow.wanted(who, SHOP_ROW, [ToolCall(tool, words)])
    assert outcome.ask is not None
    answered = await allow.answer(outcome.ask.ask_id, Answer.ONCE, credential, principal=who)
    return answered.verdict, answered.result


def test_the_chat_switches_an_agent_and_sets_its_cap(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            rules = AgentControl(db, TENANT, library, lambda: NOW)
            await rules.give(SHOP, "monitoring", principal=OWNER, channel=Channel.DASHBOARD)
            passkeys = _Passkeys()
            allow = _allow(db, library, passkeys)
            rows = AgentRows(db.scoped(TENANT, SHOP))

            on = await _allowed(allow, OWNER, "switch_agent", "shop/monitoring/on", CREDENTIAL)
            assert on[0] is AllowVerdict.ALLOWED_ONCE
            (agent,) = await rows.agents()
            assert (agent.enabled, agent.cap_minor) == (True, None)

            cap = await _allowed(allow, OWNER, "set_agent_cap", "shop/monitoring/12.50", CREDENTIAL)
            assert cap == (
                AllowVerdict.ALLOWED_ONCE,
                "The Monitoring agent's monthly cap in Shop is now USD 12.50.",
            )
            (agent,) = await rows.agents()
            assert (agent.enabled, agent.cap_minor) == (True, 1250)

            off = await _allowed(allow, MEMBER, "switch_agent", "shop/monitoring/off", None)  # a brake
            assert off[0] is AllowVerdict.ALLOWED_ONCE
            (agent,) = await rows.agents()
            assert (agent.enabled, agent.cap_minor) == (False, 1250)
            assert [p.split(":")[3] for p in passkeys.signed] == ["agent.switch", "agent.caps"]

            actions = [e.action for e in await AuditRows(db.scoped(TENANT)).all_rows()]
            assert actions.count("agents.set") == 3  # the Agents tab's own entries

    run(body())


def test_the_chat_marks_an_email_and_the_email_tab_undoes_it(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ids = await _inbox(db)
            allow = _allow(db, library, _Passkeys())
            report = EmailReportRows(db.scoped(TENANT, SHOP))
            groups = (await report.needs_you(since=SINCE)).groups
            alerts = next(g for g in groups if g.repeats == 3)  # the three repeated alerts

            target = f"shop/{alerts.message_id}/not_important"
            verdict, result = await _allowed(allow, OWNER, "mark_email", target, None)
            assert verdict is AllowVerdict.ALLOWED_ONCE
            assert result is not None
            assert result.startswith('Marked 3 emails in Shop "Not important".')
            assert await report.waiting_for_a_person(since=SINCE) == 2

            undone = await _desk(db).unmark(SHOP, OWNER, ids["a1"], None)  # Unmark on the Marked list
            assert (undone.verdict, undone.marked) == (UNMARKED, 3)
            assert await report.waiting_for_a_person(since=SINCE) == 3

            actions = [e.action for e in await AuditRows(db.scoped(TENANT)).all_rows()]
            assert "email.marked" in actions
            assert "email.unmarked" in actions

    run(body())
