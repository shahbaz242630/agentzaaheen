"""The chat asks before it acts, on the dashboard (ADR-SEC-019): the cards, the answer, the Access list.

Stand-ins for the model and the asking rules: no database. The rules themselves are
held by ``tests/unit/test_policy_chat_allow.py``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.llm_gateway import ChatReply, Exchange, ToolCall
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.chat_allow import (
    TEST_NOTE,
    AllowVerdict,
    Answer,
    Answered,
    GrantView,
    Outcome,
    Pending,
    Place,
)
from agentzaaheen.core.store import StoreError, StoreErrorCode, WorkspaceRow
from agentzaaheen.core.store.chat_allow import AllowGrant
from tests.fixtures.principals import MEMBER, OWNER

NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
QUESTION = {"model_id": "local-gemma", "question": "Write a test note"}
ASK = UUID("00000000-0000-4000-8000-0000000060e0")
BOARD_PLACE = Place(UUID("00000000-0000-4000-8000-0000000060b0"), board=True, name="board")


class WantingChat:
    model_id = "local-gemma"

    def __init__(self, wants: tuple[ToolCall, ...] = (ToolCall("test_note", "first"),)) -> None:
        self.wants = wants

    async def ask(
        self,
        question: str,
        facts: str,
        workspace: str | None = None,
        history: Sequence[Exchange] = (),
        *,
        documents: str = "",
    ) -> ChatReply:
        return ChatReply("I asked you first.", wants=self.wants)


class FakeAllow:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.answered = Answered(AllowVerdict.ALLOWED_ONCE, "The test note was written.")
        self.fail: Exception | None = None
        self.revoked = AllowVerdict.REVOKED
        self.kind = TEST_NOTE

    async def wanted(
        self, principal: Principal, workspace: WorkspaceRow | None, wants: Sequence[ToolCall]
    ) -> list[Outcome]:
        self.calls.append(("wanted", (principal.actor, None if workspace is None else workspace.slug)))
        if self.fail is not None:
            raise self.fail
        pending = Pending(ASK, OWNER.user_id or uuid4(), BOARD_PLACE, self.kind, "first", NOW, NOW)
        return [
            Outcome("test.note", 'Write the test note "first".', ask=pending),
            Outcome("test.note", 'Write the test note "second".', ran="Written."),
        ]

    async def options(self, ask_id: UUID, answer: Answer, principal: Principal) -> dict[str, object]:
        self.calls.append(("options", (ask_id, answer)))
        return {"challenge": "c"}

    async def answer(
        self, ask_id: UUID, answer: Answer, credential: dict[str, object] | None, *, principal: Principal
    ) -> Answered:
        self.calls.append(("answer", (ask_id, answer, credential, principal.actor)))
        if self.fail is not None:
            raise self.fail
        return self.answered

    async def grants(self, principal: Principal, workspaces: Sequence[WorkspaceRow]) -> list[GrantView]:
        self.calls.append(("grants", tuple(w.slug for w in workspaces)))
        grant = AllowGrant(
            uuid4(), OWNER.actor, "test.note", "first", ASK, NOW, NOW, NOW + timedelta(days=30)
        )
        return [GrantView(grant, BOARD_PLACE, 'Write the test note "first".', may_revoke=True)]

    async def revoke(
        self, principal: Principal, workspace: WorkspaceRow | None, grant_id: UUID
    ) -> AllowVerdict:
        self.calls.append(("revoke", (None if workspace is None else workspace.slug, grant_id)))
        return self.revoked


def client(
    allow: FakeAllow | None, chat: WantingChat | None = None, who: Principal | None = OWNER
) -> TestClient:
    async def owner() -> Principal | None:
        return who

    app = create_app(SamplePortfolio(NOW), chat=chat or WantingChat(), chat_allow=allow, owner=owner)
    return TestClient(app, base_url="http://127.0.0.1")


def post(c: TestClient, path: str, body: object | None = None) -> httpx.Response:
    response: httpx.Response = c.post(path, json=body if body is not None else {}, headers=OURS)
    return response


# ---- the chat's answer carries the cards -----------------------------------------------------------------


def test_the_answer_carries_a_card_for_each_ask_and_what_ran_under_a_grant() -> None:
    allow = FakeAllow()
    answer = post(client(allow), "/api/chat", QUESTION).json()
    assert answer["answer"] == "I asked you first."
    [card] = answer["asks"]
    assert card["ask_id"] == str(ASK)
    assert (card["kind"], card["may_always"], card["once_needs_passkey"]) == ("test.note", True, False)
    assert answer["done"] == [
        {"kind": "test.note", "says": 'Write the test note "second".', "result": "Written."}
    ]
    assert allow.calls == [("wanted", (OWNER.actor, None))]
    assert card["quote"] is None  # no word-for-word text for this kind


def test_a_card_shows_the_exact_text_the_action_would_keep() -> None:
    allow = FakeAllow()
    allow.kind = replace(TEST_NOTE, quote=lambda target: f"Hello,\n<b>{target}</b> word for word.")
    [card] = post(client(allow), "/api/chat", QUESTION).json()["asks"]
    assert card["quote"] == "Hello,\n<b>first</b> word for word."  # plain text: the page never renders it


def test_a_projects_chat_asks_in_that_project() -> None:
    allow = FakeAllow()
    post(client(allow), "/api/workspaces/zaaheen/chat", QUESTION)
    assert allow.calls == [("wanted", (OWNER.actor, "zaaheen"))]


def test_nothing_is_asked_without_a_person_or_without_the_rules() -> None:
    nobody = post(client(FakeAllow(), who=None), "/api/chat", QUESTION).json()
    assert (nobody["asks"], nobody["done"]) == ([], [])
    no_rules = post(client(None), "/api/chat", QUESTION).json()
    assert no_rules["asks"] == []


def test_an_answer_with_no_wants_asks_nothing() -> None:
    allow = FakeAllow()
    post(client(allow, WantingChat(())), "/api/chat", QUESTION)
    assert allow.calls == []


def test_a_store_failure_while_asking_still_answers() -> None:
    allow = FakeAllow()
    allow.fail = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    answer = post(client(allow), "/api/chat", QUESTION)
    assert answer.status_code == 200
    assert answer.json()["asks"] == []


# ---- the answer routes -----------------------------------------------------------------------------------


def test_the_persons_answer_reaches_the_rules_with_who_they_are() -> None:
    allow = FakeAllow()
    c = client(allow, who=MEMBER)
    done = post(c, f"/api/chat/asks/{ASK}", {"answer": "once"})
    assert done.json() == {"verdict": "chat_allow.allowed_once", "result": "The test note was written."}
    assert allow.calls == [("answer", (ASK, Answer.ONCE, None, MEMBER.actor))]
    options = post(c, f"/api/chat/asks/{ASK}/options", {"answer": "always"})
    assert options.json() == {"options": {"challenge": "c"}}


def test_a_refused_answer_is_a_409_with_its_code() -> None:
    allow = FakeAllow()
    allow.answered = Answered(AllowVerdict.NEEDS_PASSKEY)
    refused = post(client(allow), f"/api/chat/asks/{ASK}", {"answer": "always"})
    assert (refused.status_code, refused.json()["detail"]) == (409, "chat_allow.needs_passkey")


def test_only_the_three_answers_are_taken() -> None:
    assert post(client(FakeAllow()), f"/api/chat/asks/{ASK}", {"answer": "yes"}).status_code == 422
    assert post(client(FakeAllow()), f"/api/chat/asks/{ASK}/options", {"answer": "deny"}).status_code == 422


def test_without_the_rules_or_the_database_nothing_is_answered() -> None:
    assert post(client(None), f"/api/chat/asks/{ASK}", {"answer": "once"}).status_code == 503
    allow = FakeAllow()
    allow.fail = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    failed = post(client(allow), f"/api/chat/asks/{ASK}", {"answer": "once"})
    assert (failed.status_code, failed.json()["detail"]) == (503, "chat_allow.store_unavailable")


def test_another_page_may_not_answer() -> None:
    c = client(FakeAllow())
    response = c.post(
        f"/api/chat/asks/{ASK}", json={"answer": "once"}, headers={"Origin": "http://evil.test"}
    )
    assert response.status_code == 403


# ---- Customize -> Access ---------------------------------------------------------------------------------


def test_the_access_list_shows_each_grant_and_whether_it_is_mine() -> None:
    allow = FakeAllow()
    page = post(client(allow), "/api/chat-allow/grants/read").json()
    [grant] = page["grants"]
    assert (grant["chat"], grant["kind"], grant["mine"], grant["may_revoke"]) == (
        None,
        "test.note",
        True,
        True,
    )
    assert grant["granted_by"] == OWNER.actor
    assert allow.calls[0][0] == "grants"
    assert "zaaheen" in allow.calls[0][1]


def test_revoking_names_the_chat_by_its_project_address_among_those_the_person_sees() -> None:
    allow = FakeAllow()
    c = client(allow)
    grant = uuid4()
    done = post(c, "/api/chat-allow/grants/revoke", {"grant_id": str(grant), "chat": "zaaheen"})
    assert done.json() == {"verdict": "chat_allow.revoked"}
    board = post(c, "/api/chat-allow/grants/revoke", {"grant_id": str(grant)})
    assert board.status_code == 200
    assert allow.calls == [("revoke", ("zaaheen", grant)), ("revoke", (None, grant))]
    unknown = post(c, "/api/chat-allow/grants/revoke", {"grant_id": str(grant), "chat": "nowhere"})
    assert (unknown.status_code, unknown.json()["detail"]) == (404, "workspace.not_found")
    allow.revoked = AllowVerdict.NOT_FOUND
    gone = post(c, "/api/chat-allow/grants/revoke", {"grant_id": str(grant)})
    assert (gone.status_code, gone.json()["detail"]) == (409, "chat_allow.not_found")


# ---- the setup helper's Connect card (ADR-SEC-021) --------------------------------------------------------


class LinkingAllow(FakeAllow):
    async def wanted(
        self, principal: Principal, workspace: WorkspaceRow | None, wants: Sequence[ToolCall]
    ) -> list[Outcome]:
        says = "Open the Connect screen for Paddle in Shop. You type any key or sign in there."
        return [Outcome("connect.open", says, link="shop/paddle")]


def test_a_connect_card_goes_with_the_answer_and_asks_nothing() -> None:
    answer = post(client(LinkingAllow()), "/api/chat", QUESTION).json()
    assert answer["asks"] == []
    assert answer["done"] == []
    assert answer["opens"] == [
        {
            "kind": "connect.open",
            "says": "Open the Connect screen for Paddle in Shop. You type any key or sign in there.",
            "screen": "connect",
            "project": "shop",
            "connector": "paddle",
        }
    ]
