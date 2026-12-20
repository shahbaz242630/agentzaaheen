"""The email drafts routes (ADR-045 E4): behind the workspace door; counts for all, drafts for approvers.

Stand-ins for the desk and the grants: no database. The real rules are held by
``tests/integration/test_email_drafts.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.email_drafts import (
    SENDING_LATER,
    DraftOut,
    DraftStep,
    DraftVerdict,
    EmailDraftsOut,
    _draft_out,
)
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.llm_gateway import KnownNames
from agentzaaheen.core.policy import Principal, Role
from agentzaaheen.core.policy.tool_grants import GrantVerdict
from agentzaaheen.core.sdk import Action, ActionLevel, DataClass
from agentzaaheen.core.store import StoreError, StoreErrorCode
from agentzaaheen.core.store.email_triage import EmailForReview
from agentzaaheen.core.store.tool_grants import ToolGrant

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
DRAFT = UUID("11111111-2222-4333-8444-555555555555")
OTHER = UUID("33333333-4444-4555-8666-777777777777")
AGENT = UUID("44444444-5555-4666-8777-888888888888")
OWNER = Principal(role=Role.OWNER, user_id=UUID("55555555-6666-4777-8888-999999999999"))


def shown() -> DraftOut:
    return DraftOut(
        id=DRAFT,
        created_at=NOW,
        to="customer@example.com",
        body="<b>Thanks</b>, we are on it.",
        edited_by=None,
        tainted=True,
        held=False,
        leak_hits=(),
        email=None,
    )


class FakeDrafts:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.fail: Exception | None = None

    async def page(self, workspace_id: UUID, principal: Principal | None) -> EmailDraftsOut:
        self.calls.append(("page", None if principal is None else principal.role))
        if self.fail is not None:
            raise self.fail
        if principal is None or principal.role is Role.MEMBER:
            return EmailDraftsOut(waiting=1, may_read=False)
        return EmailDraftsOut(waiting=1, may_read=True, drafts=(shown(),))

    async def edit(self, workspace_id: UUID, action_id: UUID, body: str, principal: Principal) -> DraftStep:
        self.calls.append(("edit", (action_id, body)))
        if body.startswith("see "):
            return DraftStep(DraftVerdict.BAD_BODY, "email.link_not_allowed")
        return DraftStep(DraftVerdict.EDITED, new_id=OTHER)

    async def reject(self, workspace_id: UUID, action_id: UUID, principal: Principal) -> DraftStep:
        self.calls.append(("reject", action_id))
        return DraftStep(DraftVerdict.REJECTED if action_id == DRAFT else DraftVerdict.UNKNOWN)

    async def copied(self, workspace_id: UUID, action_id: UUID, principal: Principal) -> DraftStep:
        self.calls.append(("copied", action_id))
        return DraftStep(DraftVerdict.COPIED if action_id == DRAFT else DraftVerdict.HELD)

    async def write(self, workspace_id: UUID, email_id: UUID, body: str, principal: Principal) -> DraftStep:
        self.calls.append(("write", (email_id, body, principal.role)))
        if principal.role is Role.VIEWER:
            return DraftStep(DraftVerdict.NOT_ALLOWED)
        if email_id == OTHER:
            return DraftStep(DraftVerdict.NO_SENDER)
        return DraftStep(DraftVerdict.WRITTEN, new_id=DRAFT)


class FakeGrants:
    def __init__(self) -> None:
        self.given: list[ToolGrant] = []
        self.calls: list[tuple[str, Any]] = []

    async def listed(self, workspace_id: UUID) -> list[ToolGrant]:
        return list(self.given)

    async def options(self, agent_id: UUID, tool: str) -> dict[str, object]:
        self.calls.append(("options", (agent_id, tool)))
        return {"challenge": "c"}

    async def give(
        self,
        workspace_id: UUID,
        agent_id: UUID,
        tool: str,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> GrantVerdict:
        self.calls.append(("give", (agent_id, tool, credential)))
        if credential is None:
            return GrantVerdict.NEEDS_PASSKEY
        self.given.append(ToolGrant(agent_id, tool, principal.actor, NOW, NOW))
        return GrantVerdict.DONE

    async def take(
        self, workspace_id: UUID, agent_id: UUID, tool: str, *, principal: Principal
    ) -> GrantVerdict:
        self.calls.append(("take", (agent_id, tool)))
        before = len(self.given)
        self.given = [g for g in self.given if g.agent_id != agent_id]
        return GrantVerdict.DONE if len(self.given) < before else GrantVerdict.NOT_GIVEN


def client(drafts: FakeDrafts | None, grants: FakeGrants | None = None, who: Principal = OWNER) -> TestClient:
    async def owner() -> Principal:
        return who

    app = create_app(SamplePortfolio(NOW), email_drafts=drafts, draft_grants=grants, owner=owner)
    return TestClient(app, base_url="http://127.0.0.1")


def post(c: TestClient, path: str, body: object | None = None) -> httpx.Response:
    response: httpx.Response = c.post(path, json=body or {}, headers=OURS)
    return response


def test_an_owner_reads_the_drafts_as_data_and_how_sending_works() -> None:
    page = post(client(FakeDrafts()), "/api/workspaces/eva/email-drafts/read").json()
    assert (page["waiting"], page["may_read"], page["sending"]) == (1, True, SENDING_LATER)
    (draft,) = page["drafts"]
    assert draft["body"] == "<b>Thanks</b>, we are on it."  # data: the page shows it as plain text
    assert "Connectors tab" in page["sending"]  # sending needs a sender (ADR-SEC-002); else copy the text


def test_a_read_names_nobody_so_it_answers_the_count_only() -> None:
    fake = FakeDrafts()
    page = client(fake).get("/api/workspaces/eva/email-drafts").json()
    assert page == {
        "waiting": 1,
        "may_read": False,
        "sending": SENDING_LATER,
        "drafts": [],
        "name_check": None,
        "names": None,
        "no_names_at": None,
    }
    assert fake.calls == [("page", None)]


def test_a_member_sees_the_count_only() -> None:
    member = Principal(role=Role.MEMBER, user_id=OTHER)
    page = post(client(FakeDrafts(), who=member), "/api/workspaces/eva/email-drafts/read").json()
    assert page == {
        "waiting": 1,
        "may_read": False,
        "sending": SENDING_LATER,
        "drafts": [],
        "name_check": None,
        "names": None,
        "no_names_at": None,
    }


def test_without_a_database_there_is_nothing_and_nothing_can_be_done() -> None:
    c = client(None)
    assert c.get("/api/workspaces/eva/email-drafts").json()["waiting"] == 0
    assert c.get("/api/workspaces/eva/email-draft-grants").json() == {"agents": []}
    refused = post(c, f"/api/workspaces/eva/email-drafts/{DRAFT}/reject")
    assert (refused.status_code, refused.json()["detail"]) == (503, "email_draft.read_only")
    refused = post(c, f"/api/workspaces/eva/agents/{AGENT}/email-draft")
    assert (refused.status_code, refused.json()["detail"]) == (503, "tool_grant.read_only")


def test_edit_reject_and_copy_answer_with_the_page_after() -> None:
    fake = FakeDrafts()
    c = client(fake)
    edited = post(c, f"/api/workspaces/eva/email-drafts/{DRAFT}/edit", {"body": "My own words."})
    assert (edited.json()["verdict"], edited.json()["page"]["waiting"]) == ("email_draft.edited", 1)
    linked = post(c, f"/api/workspaces/eva/email-drafts/{DRAFT}/edit", {"body": "see http://x"})
    assert (linked.status_code, linked.json()["detail"]) == (409, "email.link_not_allowed")
    empty = post(c, f"/api/workspaces/eva/email-drafts/{DRAFT}/edit", {"body": ""})
    assert empty.status_code == 422
    assert (
        post(c, f"/api/workspaces/eva/email-drafts/{DRAFT}/reject").json()["verdict"]
        == "email_draft.rejected"
    )
    unknown = post(c, f"/api/workspaces/eva/email-drafts/{OTHER}/reject")
    assert (unknown.status_code, unknown.json()["detail"]) == (409, "email_draft.unknown")
    assert (
        post(c, f"/api/workspaces/eva/email-drafts/{DRAFT}/copied").json()["verdict"] == "email_draft.copied"
    )
    held = post(c, f"/api/workspaces/eva/email-drafts/{OTHER}/copied")
    assert (held.status_code, held.json()["detail"]) == (409, "email_draft.held")


def test_a_store_or_passkey_failure_is_a_clear_answer() -> None:
    fake = FakeDrafts()
    fake.fail = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    c = client(fake)
    assert c.get("/api/workspaces/eva/email-drafts").json()["detail"] == "email_draft.store_unavailable"
    fake.fail = PasskeyError("passkey.expired")
    assert post(c, "/api/workspaces/eva/email-drafts/read").status_code == 409


def test_a_grant_needs_options_then_a_signed_answer_and_taking_it_is_at_once() -> None:
    grants = FakeGrants()
    c = client(FakeDrafts(), grants)
    assert post(c, f"/api/workspaces/eva/agents/{AGENT}/email-draft/options").json() == {
        "options": {"challenge": "c"}
    }
    unsigned = post(c, f"/api/workspaces/eva/agents/{AGENT}/email-draft")
    assert (unsigned.status_code, unsigned.json()["detail"]) == (409, "tool_grant.needs_passkey")
    signed = post(c, f"/api/workspaces/eva/agents/{AGENT}/email-draft", {"credential": {"id": "x"}})
    assert signed.json() == {"agents": [str(AGENT)]}
    assert c.get("/api/workspaces/eva/email-draft-grants").json() == {"agents": [str(AGENT)]}
    assert post(c, f"/api/workspaces/eva/agents/{AGENT}/email-draft/remove").json() == {"agents": []}
    again = post(c, f"/api/workspaces/eva/agents/{AGENT}/email-draft/remove")
    assert (again.status_code, again.json()["detail"]) == (409, "tool_grant.not_given")
    assert ("options", (AGENT, "email.draft")) in grants.calls


# ---- a person writes a reply themselves (ADR-SEC-002 amendment d) ---------------------------------------


def test_a_person_writes_a_reply_with_the_words_only_and_gets_the_page_after() -> None:
    fake = FakeDrafts()
    c = client(fake)
    path = f"/api/workspaces/eva/emails/{DRAFT}/reply-draft"
    written = post(c, path, {"body": "Hello, it ships today."})
    assert written.status_code == 200
    assert (written.json()["verdict"], written.json()["page"]["waiting"]) == ("email_draft.written", 1)
    assert ("write", (DRAFT, "Hello, it ships today.", Role.OWNER)) in fake.calls
    # The recipient, the mailbox and the thread are never the request's: any such field is refused.
    for extra in ({"to": "else@example.com"}, {"from": "else@example.com"}, {"thread": "t9"}):
        refused = post(c, path, {"body": "Hi.", **extra})
        assert refused.status_code == 422
    assert post(c, path, {"body": ""}).status_code == 422
    no_sender = post(c, f"/api/workspaces/eva/emails/{OTHER}/reply-draft", {"body": "Hi."})
    assert (no_sender.status_code, no_sender.json()["detail"]) == (409, "email_draft.no_sender")
    viewer = Principal(role=Role.VIEWER, user_id=OTHER)
    refused = post(client(FakeDrafts(), who=viewer), path, {"body": "Hi."})
    assert (refused.status_code, refused.json()["detail"]) == (409, "email_draft.not_allowed")
    assert post(client(None), path, {"body": "Hi."}).status_code == 503


def test_a_persons_reply_names_its_writer_on_the_page() -> None:
    action = Action(
        tenant_id=OTHER, project_id=OTHER, run_id=None, tool="email.draft", level=ActionLevel.DRAFT,
        payload={"body": "Hello, thanks.", "to": "c@example.com", "written_by": OWNER.actor},
        target_kind="email_thread", target_ref=str(DRAFT), data_classes=(DataClass.CUSTOMER_PII,),
        leak_check_passed=True, idempotency_key="written",
    )  # fmt: skip
    out = _draft_out(action, None, KnownNames.of([], lambda text: text.encode()))
    assert (out.written_by, out.edited_by) == (OWNER.actor, None)


def test_a_reply_the_chat_wrote_names_the_person_it_wrote_for() -> None:
    def action(payload: dict[str, object]) -> Action:
        return Action(
            tenant_id=OTHER, project_id=OTHER, run_id=None, tool="email.draft", level=ActionLevel.DRAFT,
            payload={"body": "Hello, thanks.", "to": "c@example.com", "written_by": OWNER.actor, **payload},
            target_kind="email_thread", target_ref=str(DRAFT), data_classes=(DataClass.CUSTOMER_PII,),
            leak_check_passed=True, idempotency_key="chat", tainted=True,
        )  # fmt: skip

    names = KnownNames.of([], lambda text: text.encode())
    out = _draft_out(action({"via": "chat"}), None, names, {OWNER.actor: "Sam Example"})
    assert (out.written_by, out.via, out.writer_name, out.tainted) == (
        OWNER.actor,
        "chat",
        "Sam Example",
        True,
    )
    unnamed = _draft_out(action({"via": "chat"}), None, names, {})
    assert (unnamed.via, unnamed.writer_name) == ("chat", None)  # the page then says "a person"
    other = _draft_out(action({"via": "somewhere"}), None, names, {OWNER.actor: "Sam Example"})
    assert (other.via, other.writer_name) == (None, None)  # only our own word counts


# ---- the page's leak check knows the name the recipient gave (Chairman, 9 Dec 2026) ---------------------


def _greeting_draft(email: EmailForReview | None) -> DraftOut:
    action = Action(
        tenant_id=OTHER, project_id=OTHER, run_id=AGENT, tool="email.draft", level=ActionLevel.DRAFT,
        payload={"body": "Hi Sarah Example, thanks.", "to": "s.e@example.com"}, target_kind="email_thread",
        target_ref=str(DRAFT), data_classes=(DataClass.CUSTOMER_PII,), leak_check_passed=True,
        idempotency_key="greeting",
    )  # fmt: skip
    return _draft_out(action, email, KnownNames.of(["Sarah Example"], lambda text: text.encode()))


def test_the_page_lets_the_recipients_own_name_through_only_from_their_stored_email() -> None:
    email = EmailForReview(
        id=DRAFT, received_at=NOW, sender="s.e@example.com", subject="Help", body="Hi.", attachments=0,
        mail_class="L2", category="how_to", rule_ids=(), connector="gmail", sender_name="Sarah Example",
    )  # fmt: skip
    assert _greeting_draft(email).leak_hits == ()
    assert _greeting_draft(None).leak_hits == ("known_customer_name",)  # the email is gone: no name to allow
