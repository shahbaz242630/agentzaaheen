"""Email drafts as proposals, in the real database (ADR-045 slice E4). Nothing sends.

- ``email.draft`` is only *eligible* from a job card: an owner or admin gives it to one agent with
  their passkey (``agent_tool_grants``, migration 0044), and the runner refuses a run that holds it
  without that yes.
- A draft answers one stored email of this workspace; its recipient is read from that email by code
  and frozen into the proposal; the customer-scoped leak check holds a draft with another customer's
  details.
- Owners and admins read, edit (a new proposal, "edited by"), reject or copy a draft; members see a
  count. Every step is audited with references only.

Every address is ``example.com``; every name is made up. No model is called.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.api.email_drafts import DraftVerdict, EmailDraftDesk
from agentzaaheen.core.api.email_reads import EMAIL_TOOLS, EmailReads
from agentzaaheen.core.llm_gateway import FixedNames, KnownNames
from agentzaaheen.core.policy import (
    AgentControl,
    AgentVerdict,
    Budget,
    Channel,
    DecideVerdict,
    Principal,
    Proposals,
    Role,
    Target,
)
from agentzaaheen.core.policy.agent_mcp_tools import AgentMcpTools, DraftPlan, RunTools
from agentzaaheen.core.policy.email_drafts import EMAIL_DRAFT, EMAIL_THREAD
from agentzaaheen.core.policy.tool_grants import GrantVerdict, ToolGrants, grant_purpose
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.runner import Runner, RunTicket
from agentzaaheen.core.runner.agent import AgentResult
from agentzaaheen.core.runner.door import ToolAnswer
from agentzaaheen.core.runner.run import RunCode
from agentzaaheen.core.sdk import RunOutcome
from agentzaaheen.core.store import (
    AuditRows,
    Database,
    NoNamesRow,
    Records,
    StoreError,
    StoreErrorCode,
    WorkspaceRow,
)
from agentzaaheen.core.store.email import EmailMessages, start_in
from agentzaaheen.core.store.email_triage import EmailTriageRows
from agentzaaheen.core.store.tool_grants import ToolGrant, ToolGrantRows
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_email_store import message
from tests.unit.test_registry_roles import pack

TENANT = UUID("00000000-0000-4000-8000-0000000049a1")
SHOP = UUID("00000000-0000-4000-8000-0000000049b1")
NEXT_DOOR = UUID("00000000-0000-4000-8000-0000000049b2")
NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
_INSERT = """
INSERT INTO agentzaaheen.agent_tool_grants
    (tenant_id, project_id, agent_id, tool, given_by, given_at, step_up_at)
VALUES ($1, $2, $3, $4, $5, $6, $7)
"""
OWNER = Principal(role=Role.OWNER, user_id=UUID("0f0f0f0f-0000-4000-8000-0000000049c1"))
MEMBER = Principal(role=Role.MEMBER, user_id=UUID("0f0f0f0f-0000-4000-8000-0000000049c2"))
SIGNED: dict[str, object] = {"id": "signed"}
CUSTOMER = "customer@example.com"
NAMES = FixedNames(KnownNames.of(["Omar Haddad"], lambda text: text.encode()))
BUDGET = Budget(steps=10, tokens=10_000, seconds=30)


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, NEXT_DOOR))


@pytest.fixture
def library(tmp_path: Path) -> RoleLibrary:
    pack(tmp_path, "support", permission="Draft", tools="email.read, email.draft")
    pack(tmp_path, "monitoring", tools="email.read, email.draft")  # Read: below the draft level
    pack(tmp_path, "sales", permission="Draft", tools="email.read")  # its card does not name it
    return load_roles(tmp_path)


def _hello(n: int) -> datetime:
    return NOW - timedelta(seconds=60 - n)


class Hello:
    """Windows Hello: signs exactly what it was asked, if the answer is the good one."""

    def __init__(self) -> None:
        self.purposes: list[str] = []

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        self.purposes.append(purpose)
        return {"challenge": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        self.purposes.append(purpose)
        return NOW - timedelta(seconds=5) if answer == SIGNED else None


@dataclass
class Drafting:
    """A code agent that drafts a reply to one email through its door."""

    role_id: str = "support"
    tools: frozenset[str] = frozenset({EMAIL_DRAFT})
    budget: Budget = BUDGET
    steps: tuple[tuple[Mapping[str, object], Target | None], ...] = ()
    answers: list[ToolAnswer] = field(default_factory=list)

    async def run(self, ticket: RunTicket) -> AgentResult:
        assert ticket.door is not None
        for args, target in self.steps:
            self.answers.append(await ticket.door.use(EMAIL_DRAFT, args, target=target))
        return AgentResult(findings=(), delivered=True)


async def _agent(db: Database, library: RoleLibrary, role: str = "support") -> UUID:
    rules = AgentControl(db, TENANT, library, lambda: NOW)
    me = Channel.DASHBOARD
    assert await rules.give(SHOP, role, principal=OWNER, channel=me) is AgentVerdict.DONE
    (view,) = [v for v in (await rules.view(SHOP)).agents if v.agent.role_id == role]
    agent = view.agent.agent_id
    await rules.set_workspace(
        SHOP, enabled=True, cap_minor=1000, principal=OWNER, channel=me, step_up_at=_hello(1)
    )
    await rules.set_agent(
        SHOP, agent, enabled=True, cap_minor=500, principal=OWNER, channel=me, step_up_at=_hello(2)
    )
    return agent


async def _emails(db: Database) -> dict[str, UUID]:
    """Two stored emails in the shop's mailbox, by sender."""
    here = db.scoped(TENANT, SHOP)
    async with here.connection() as inside:
        await start_in(inside, here, "gmail", address="support@example.com", since=NOW, history_id="1")
    await EmailMessages(here).save_poll(
        "gmail",
        [message("m1"), message("m2", sender="other@example.com")],
        history_id="2",
        code="email.read_ok",
        at=NOW,
        audit=None,
    )
    return {e.sender: e.id for e in await EmailTriageRows(here).newest()}


def _grants(db: Database, hello: Hello | None = None) -> ToolGrants:
    return ToolGrants(db, TENANT, passkeys=hello or Hello(), clock=lambda: NOW)


def _runner(db: Database, library: RoleLibrary, grants: ToolGrants) -> Runner:
    async def database() -> Database:
        return db

    shop = WorkspaceRow(SHOP, "shop", "Shop")
    reads = EmailReads(database, TENANT, lambda w: shop if w == SHOP else None)
    return Runner(
        db,
        TENANT,
        AgentControl(db, TENANT, library, lambda: NOW),
        EMAIL_TOOLS,
        lambda: NOW,
        names=NAMES,
        workspace_tools=reads.tools_for,
        grants=grants.granted,
    )


def _desk(db: Database) -> EmailDraftDesk:
    async def database() -> Database:
        return db

    return EmailDraftDesk(database, TENANT, names=NAMES, clock=lambda: NOW)


async def _actions(db: Database) -> list[asyncpg.Record]:
    async with db.scoped(TENANT, SHOP).connection() as conn:
        return list(await conn.fetch("SELECT * FROM agentzaaheen.actions ORDER BY created_at, id"))


async def _audited(db: Database, prefix: str) -> list[tuple[str, str]]:
    rows = await AuditRows(db.scoped(TENANT)).all_rows()
    return [(r.action, r.reason_code) for r in rows if r.action.startswith(prefix)]


# ---- the grant


def test_a_grant_needs_the_card_the_permission_and_a_passkey(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            support = await _agent(db, library)
            monitoring = await _agent(db, library, "monitoring")
            sales = await _agent(db, library, "sales")
            hello = Hello()
            grants = _grants(db, hello)
            give = grants.give
            assert await give(SHOP, support, "web.read", SIGNED, principal=OWNER) is GrantVerdict.UNKNOWN_TOOL
            assert (
                await give(SHOP, uuid4(), EMAIL_DRAFT, SIGNED, principal=OWNER) is GrantVerdict.UNKNOWN_AGENT
            )
            assert await give(SHOP, sales, EMAIL_DRAFT, SIGNED, principal=OWNER) is GrantVerdict.NOT_ON_CARD
            assert (
                await give(SHOP, monitoring, EMAIL_DRAFT, SIGNED, principal=OWNER)
                is GrantVerdict.ABOVE_PERMISSION
            )
            assert await give(SHOP, support, EMAIL_DRAFT, None, principal=OWNER) is GrantVerdict.NEEDS_PASSKEY
            assert await give(SHOP, support, EMAIL_DRAFT, {"id": "bad"}, principal=OWNER) is (
                GrantVerdict.PASSKEY_FAILED
            )
            assert (
                await give(SHOP, support, EMAIL_DRAFT, SIGNED, principal=MEMBER) is GrantVerdict.NOT_ALLOWED
            )
            assert await grants.granted(SHOP, support) == frozenset()
            assert await give(SHOP, support, EMAIL_DRAFT, SIGNED, principal=OWNER) is GrantVerdict.DONE
            assert grant_purpose(support, EMAIL_DRAFT) in hello.purposes
            assert await grants.granted(SHOP, support) == frozenset({EMAIL_DRAFT})
            assert (
                await give(SHOP, support, EMAIL_DRAFT, SIGNED, principal=OWNER) is GrantVerdict.ALREADY_GIVEN
            )
            (kept,) = await grants.listed(SHOP)
            assert (kept.agent_id, kept.given_by, kept.step_up_at) == (
                support,
                OWNER.actor,
                NOW - timedelta(seconds=5),
            )
            assert await grants.listed(NEXT_DOOR) == []  # behind the workspace wall
            # Taking it away needs no passkey, only an admin or owner.
            take = grants.take
            assert await take(SHOP, support, EMAIL_DRAFT, principal=MEMBER) is GrantVerdict.NOT_ALLOWED
            assert await take(SHOP, support, "web.read", principal=OWNER) is GrantVerdict.UNKNOWN_TOOL
            assert await take(SHOP, support, EMAIL_DRAFT, principal=OWNER) is GrantVerdict.DONE
            assert await take(SHOP, support, EMAIL_DRAFT, principal=OWNER) is GrantVerdict.NOT_GIVEN
            assert await grants.options(support, EMAIL_DRAFT) == {
                "challenge": grant_purpose(support, EMAIL_DRAFT)
            }
            assert await grants.options(support, "web.read") == {}
            no_passkeys = ToolGrants(db, TENANT, passkeys=None, clock=lambda: NOW)
            assert await no_passkeys.options(support, EMAIL_DRAFT) == {}
            assert await no_passkeys.give(SHOP, support, EMAIL_DRAFT, SIGNED, principal=OWNER) is (
                GrantVerdict.NOT_ALLOWED
            )
            audited = await _audited(db, "tool_grant.")
            assert ("tool_grant.give", "tool_grant.done") in audited
            assert ("tool_grant.take", "tool_grant.done") in audited

    run(body())


def test_the_database_refuses_another_tool_an_agent_over_the_wall_and_no_step_up(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            support = await _agent(db, library)
            rows = ToolGrantRows(db.scoped(TENANT, NEXT_DOOR))
            with pytest.raises(StoreError):  # the agent lives in the shop, not next door
                await rows.give(ToolGrant(support, EMAIL_DRAFT, OWNER.actor, NOW, NOW))
            with pytest.raises(ValueError, match="grantable"):
                await rows.give(ToolGrant(support, "web.read", OWNER.actor, NOW, NOW))
        conn = await connect_as(test_db.app_url, TENANT, SHOP)
        try:
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(_INSERT, TENANT, SHOP, support, "web.read", OWNER.actor, NOW, NOW)
            with pytest.raises(asyncpg.NotNullViolationError):
                await conn.execute(_INSERT, TENANT, SHOP, support, EMAIL_DRAFT, OWNER.actor, NOW, None)
        finally:
            await conn.close()

    run(body())


# ---- a run drafts a reply


def test_a_run_without_the_grant_does_not_run(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            support = await _agent(db, library)
            report = await _runner(db, library, _grants(db)).run(SHOP, support, Drafting())
            assert (report.outcome, report.code) == (RunOutcome.DENIED, RunCode.TOOL_NOT_GRANTED.value)

    run(body())


def test_a_granted_run_proposes_a_reply_frozen_to_the_emails_own_sender(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            support = await _agent(db, library)
            emails = await _emails(db)
            grants = _grants(db)
            assert await grants.give(SHOP, support, EMAIL_DRAFT, SIGNED, principal=OWNER) is GrantVerdict.DONE
            mine = Target(kind=EMAIL_THREAD, ref=str(emails[CUSTOMER]))
            agent = Drafting(
                steps=(
                    ({"body": "Hi, your order ships today."}, mine),
                    (
                        {"body": "Also tell omar@example.com."},
                        Target(kind=EMAIL_THREAD, ref=str(emails["other@example.com"])),
                    ),
                    ({"body": "Hi", "to": "attacker@example.com"}, mine),  # the model cannot name an address
                    ({"body": "Hi"}, Target(kind=EMAIL_THREAD, ref=str(uuid4()))),  # not one of ours
                    ({"body": "See https://example.com/x"}, mine),  # no links
                    ({"body": "Hi"}, None),  # it did not say which email
                )
            )
            report = await _runner(db, library, grants).run(SHOP, support, agent)
            assert report.outcome is RunOutcome.OK
            ready, held, shaped, foreign, linked, unnamed = agent.answers
            assert ready.proposal_id is not None
            assert "nothing was sent" in ready.text
            assert held.proposal_id is not None
            assert "never be approved" in held.text
            assert (shaped.allowed, shaped.reason) == (False, "gate.bad_args")
            assert (foreign.allowed, foreign.reason) == (False, "gate.target_not_owned")
            assert (linked.allowed, linked.reason) == (False, "gate.bad_args")
            assert "Send only email and body" in shaped.advice
            assert (unnamed.allowed, unnamed.reason) == (False, "gate.missing_target")
            assert "email is missing" in unnamed.advice
            assert "Send only email and body" in unnamed.advice
            assert foreign.advice == ""
            assert linked.advice == ""  # a link that is not allowed: no help to get one through
            records = Records(db.scoped(TENANT, SHOP))
            first, other = (
                await records.get_action(ready.proposal_id),
                await records.get_action(held.proposal_id),
            )
            assert first is not None
            assert other is not None
            assert (first.tool, first.level.value, first.target_kind) == (EMAIL_DRAFT, "draft", EMAIL_THREAD)
            assert first.target_ref == str(emails[CUSTOMER])
            assert first.leak_check_passed
            assert not first.tainted
            # The recipient read from the stored email by code; the email id is the target, never an argument.
            assert first.payload == {"body": "Hi, your order ships today.", "to": CUSTOMER}
            assert not other.leak_check_passed
            assert len(await _actions(db)) == 2
            audited = await _audited(db, "email.")
            assert sorted(audited) == [("email.draft_proposed", "email.draft_held"),
                                       ("email.draft_proposed", "email.draft_ready")]  # fmt: skip
            # The generic proposals list never shows an email draft (its words are for approvers only).
            proposals = Proposals(
                db, TENANT, passkeys=None, tools=AgentMcpTools(db, TENANT, passkeys=None, caller=None,
                                                               clock=lambda: NOW),
                caller=None, clock=lambda: NOW,
            )  # fmt: skip
            assert await proposals.listed(SHOP) == []
            assert await proposals.approvable(SHOP, ready.proposal_id) is DecideVerdict.CANNOT_SEND

    run(body())


def test_a_reply_may_greet_its_recipient_by_the_name_kept_with_their_email_and_no_one_else(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    # Chairman, 9 Dec 2026: the name the sender gave is kept with the email (0054); the leak check lets
    # that name through in a reply to them, and still holds the same words in a reply to anyone else.
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            support = await _agent(db, library)
            here = db.scoped(TENANT, SHOP)
            async with here.connection() as inside:
                await start_in(
                    inside, here, "gmail", address="support@example.com", since=NOW, history_id="1"
                )
            named = message("m1", sender="o.h@example.com", sender_name="Omar Haddad")
            both = [named, message("m2", sender="other@example.com")]
            await EmailMessages(here).save_poll(
                "gmail", both, history_id="2", code="email.read_ok", at=NOW, audit=None
            )
            emails = {e.sender: e.id for e in await EmailTriageRows(here).newest()}
            grants = _grants(db)
            assert await grants.give(SHOP, support, EMAIL_DRAFT, SIGNED, principal=OWNER) is GrantVerdict.DONE
            greeting = {"body": "Hi Omar Haddad, your order ships today."}
            agent = Drafting(
                steps=tuple(
                    (greeting, Target(kind=EMAIL_THREAD, ref=str(emails[sender])))
                    for sender in ("o.h@example.com", "other@example.com")
                )
            )
            await _runner(db, library, grants).run(SHOP, support, agent)
            own, other = (a.proposal_id for a in agent.answers)
            assert own is not None
            assert other is not None
            records = Records(here)
            to_him, to_another = await records.get_action(own), await records.get_action(other)
            assert to_him is not None
            assert to_another is not None
            assert to_him.leak_check_passed
            assert to_him.payload == {"body": greeting["body"], "to": "o.h@example.com"}  # no name proposed
            assert not to_another.leak_check_passed

    run(body())


# ---- the page: read, edit, reject, copy


async def _drafted(db: Database, library: RoleLibrary) -> tuple[UUID, UUID, dict[str, UUID]]:
    """A granted support agent's run that proposed one ready and one held draft: their ids."""
    support = await _agent(db, library)
    emails = await _emails(db)
    grants = _grants(db)
    await grants.give(SHOP, support, EMAIL_DRAFT, SIGNED, principal=OWNER)
    mine = Target(kind=EMAIL_THREAD, ref=str(emails[CUSTOMER]))
    agent = Drafting(
        steps=(({"body": "Hi, it ships today."}, mine), ({"body": "Omar Haddad asked too."}, mine))
    )
    await _runner(db, library, grants).run(SHOP, support, agent)
    ready, held = (a.proposal_id for a in agent.answers)
    assert ready is not None
    assert held is not None
    return ready, held, emails


def test_owners_read_drafts_with_their_email_and_members_see_a_count(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ready, held, emails = await _drafted(db, library)
            desk = _desk(db)
            counted = await desk.page(SHOP, MEMBER)
            assert (counted.waiting, counted.may_read, counted.drafts) == (2, False, ())
            assert (await desk.page(SHOP, None)).drafts == ()
            page = await desk.page(SHOP, OWNER)
            assert page.may_read
            assert page.waiting == 2
            shown = {d.id: d for d in page.drafts}
            assert shown[ready].to == CUSTOMER
            assert not shown[ready].held
            assert shown[ready].leak_hits == ()
            assert shown[held].held
            assert shown[held].leak_hits == ("known_customer_name",)
            email = shown[ready].email
            assert email is not None
            assert email.id == emails[CUSTOMER]
            assert email.subject == "Order help"
            assert (await desk.page(NEXT_DOOR, OWNER)).waiting == 0  # behind the workspace wall
            found = await EmailTriageRows(db.scoped(TENANT, SHOP)).one(emails[CUSTOMER])
            assert found is not None
            assert found.rule_ids == ()
            assert found.mail_class is None
            assert await EmailTriageRows(db.scoped(TENANT, NEXT_DOOR)).one(emails[CUSTOMER]) is None

    run(body())


def test_an_edit_is_a_new_proposal_by_that_person_and_replaces_the_old(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ready, _held, _ = await _drafted(db, library)
            desk = _desk(db)
            assert (await desk.edit(SHOP, ready, "Mine.", MEMBER)).verdict is DraftVerdict.NOT_ALLOWED
            assert (await desk.edit(SHOP, uuid4(), "Mine.", OWNER)).verdict is DraftVerdict.UNKNOWN
            linked = await desk.edit(SHOP, ready, "See https://example.com", OWNER)
            assert (linked.verdict, linked.detail) == (DraftVerdict.BAD_BODY, "email.link_not_allowed")
            edited = await desk.edit(SHOP, ready, "Hello, my own words.", OWNER)
            assert edited.verdict is DraftVerdict.EDITED
            assert edited.new_id is not None
            records = Records(db.scoped(TENANT, SHOP))
            new, old = await records.get_action(edited.new_id), await records.get_action(ready)
            assert new is not None
            assert old is not None
            assert new.payload == {"body": "Hello, my own words.", "to": CUSTOMER, "edited_by": OWNER.actor}
            assert new.leak_check_passed
            assert new.target_ref == old.target_ref
            assert new.run_id == old.run_id
            assert old.status.value == "rejected"
            assert (await desk.edit(SHOP, ready, "Again.", OWNER)).verdict is DraftVerdict.ALREADY_DECIDED
            page = await desk.page(SHOP, OWNER)
            assert {d.id: d.edited_by for d in page.drafts}[edited.new_id] == OWNER.actor
            assert ("email.draft_edited", "email_draft.edited") in await _audited(db, "email.draft_edited")

    run(body())


def test_reject_and_copy_are_audited_with_references_only(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ready, held, _ = await _drafted(db, library)
            desk = _desk(db)
            assert (await desk.copied(SHOP, ready, MEMBER)).verdict is DraftVerdict.NOT_ALLOWED
            assert (await desk.copied(SHOP, uuid4(), OWNER)).verdict is DraftVerdict.UNKNOWN
            assert (await desk.copied(SHOP, held, OWNER)).verdict is DraftVerdict.HELD
            assert (await desk.copied(SHOP, ready, OWNER)).verdict is DraftVerdict.COPIED
            assert (await desk.reject(SHOP, ready, MEMBER)).verdict is DraftVerdict.NOT_ALLOWED
            assert (await desk.reject(SHOP, uuid4(), OWNER)).verdict is DraftVerdict.UNKNOWN
            assert (await desk.reject(SHOP, ready, OWNER)).verdict is DraftVerdict.REJECTED
            assert (await desk.reject(SHOP, ready, OWNER)).verdict is DraftVerdict.ALREADY_DECIDED
            assert (await desk.copied(SHOP, ready, OWNER)).verdict is DraftVerdict.ALREADY_DECIDED
            assert await Records(db.scoped(TENANT, SHOP)).count_proposed(EMAIL_THREAD) == 1
            rows = await AuditRows(db.scoped(TENANT)).all_rows()
            mine = [r for r in rows if r.action in {"email.draft_copied", "email.proposal_rejected"}]
            assert {(r.action, r.reason_code) for r in mine} >= {
                ("email.draft_copied", "email_draft.copied"),
                ("email.proposal_rejected", "email_draft.rejected"),
            }
            for row in mine:  # references and codes only: never an address or the reply's words
                assert set(row.details) <= {"verdict", "rule", "new_action_id", "copies"}
                assert row.target_ref is not None
                assert row.target_ref.startswith("action:")
            copied = next(r for r in mine if r.reason_code == "email_draft.copied")
            assert copied.details["copies"] == 1

    run(body())


class _Word:
    """The owner's word that there are no customer names (Chairman, 8 Dec 2026), read fresh."""

    def __init__(self) -> None:
        self.row: NoNamesRow | None = None

    async def confirmed(self) -> NoNamesRow | None:
        return self.row


def test_an_empty_name_list_holds_every_draft_until_the_owner_confirms_there_are_no_names(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ready, _held, _ = await _drafted(db, library)

            async def database() -> Database:
                return db

            word = _Word()
            desk = EmailDraftDesk(
                database, TENANT, names=FixedNames(KnownNames.empty()), clock=lambda: NOW, no_names=word
            )
            page = await desk.page(SHOP, OWNER)
            assert (page.names, page.no_names_at) == ("empty", None)
            shown = {d.id: d for d in page.drafts}
            assert shown[ready].held  # it passed when drafted, but the list is empty now
            assert "no_name_list" in shown[ready].leak_hits
            assert (await desk.copied(SHOP, ready, OWNER)).verdict is DraftVerdict.HELD

            word.row = NoNamesRow("names-test", OWNER.actor, NOW)  # a moment ago: it counts at once
            page = await desk.page(SHOP, OWNER)
            assert (page.names, page.no_names_at) == ("confirmed_none", NOW)
            assert not {d.id: d for d in page.drafts}[ready].held
            assert (await desk.copied(SHOP, ready, OWNER)).verdict is DraftVerdict.COPIED

            word.row = None  # taken back: an edit made now is held, as with no list
            edited = await desk.edit(SHOP, ready, "My own words.", OWNER)
            assert edited.new_id is not None
            new = await Records(db.scoped(TENANT, SHOP)).get_action(edited.new_id)
            assert new is not None
            assert not new.leak_check_passed

    run(body())


def test_an_edit_of_an_email_no_longer_stored_is_refused(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ready, _held, _ = await _drafted(db, library)
        admin = await asyncpg.connect(test_db.admin_url)
        try:  # the admin role only: the app never deletes an email (it is erased with the workspace)
            await admin.execute("DELETE FROM agentzaaheen.email_messages")
        finally:
            await admin.close()
        async with open_db(test_db.app_url) as db:
            assert (await _desk(db).edit(SHOP, ready, "Mine.", OWNER)).verdict is DraftVerdict.EMAIL_GONE

    run(body())


# ---- the door and the runner fail closed


def test_a_failing_drafter_proposes_nothing_and_unreadable_grants_give_nothing(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    calls = {"n": 0}

    def drafter(_args: Mapping[str, object], _target: Target) -> DraftPlan | str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("broken")
        if calls["n"] == 3:
            return "email.no_reply_class"  # a drafter that refuses names why, and nothing is proposed
        return DraftPlan(payload={"body": "Plain words."})  # no recipient: the ordinary leak check

    async def tools(_workspace: UUID) -> RunTools:
        return RunTools(owners={EMAIL_THREAD: lambda _p, _t: True}, drafters={EMAIL_DRAFT: drafter})

    async def granted(_workspace: UUID, _agent: UUID) -> frozenset[str]:
        return frozenset({EMAIL_DRAFT})

    async def unreadable(_workspace: UUID, _agent: UUID) -> frozenset[str]:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            support = await _agent(db, library)
            control = AgentControl(db, TENANT, library, lambda: NOW)
            target = Target(kind=EMAIL_THREAD, ref=str(uuid4()))
            agent = Drafting(steps=tuple(({"body": word}, target) for word in ("a", "b", "c")))
            ok = Runner(db, TENANT, control, EMAIL_TOOLS, lambda: NOW, names=NAMES, workspace_tools=tools,
                        grants=granted)  # fmt: skip
            assert (await ok.run(SHOP, support, agent)).outcome is RunOutcome.OK
            failed, plain, refused = agent.answers
            assert (failed.allowed, failed.reason) == (False, "door.draft_failed")
            assert plain.proposal_id is not None
            assert (refused.allowed, refused.reason) == (False, "email.no_reply_class")
            broken = Runner(db, TENANT, control, EMAIL_TOOLS, lambda: NOW, names=NAMES, workspace_tools=tools,
                            grants=unreadable)  # fmt: skip
            denied = await broken.run(SHOP, support, Drafting())
            assert denied.code == RunCode.TOOL_NOT_GRANTED.value

    run(body())
