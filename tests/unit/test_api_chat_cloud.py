"""The chat on Claude or GPT with the owner's own key (V1-REVIEW item 7, ADR-048 step 1).

A cloud model answers only once its key is saved and its notice accepted; a key
pasted into the chat goes to no model and is never kept; Our server folders'
passages never go to a cloud model. Fakes stand in for the models and the
database; no server and no network.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER, ChatBackend, CloudState
from agentzaaheen.core.api.knowledge import Documents
from agentzaaheen.core.llm_gateway import ChatReply, Exchange
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.store import StoreError, StoreErrorCode, WorkspaceRow

NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
ZAAHEEN = "/api/workspaces/zaaheen/chat"
BOARD = "/api/chat"
CLAUDE_KEY = "sk-ant-api03-" + "k" * 40  # built here, never a real key
OPENAI_KEY = "sk-proj-" + "q" * 40  # built here, never a real key


class FakeChat:
    def __init__(self, model_id: str, error: SourceError | None = None) -> None:
        self.model_id = model_id
        self.error = error
        self.asked: list[tuple[str, str]] = []

    async def ask(
        self,
        question: str,
        facts: str,
        workspace: str | None = None,
        history: Sequence[Exchange] = (),
        *,
        documents: str = "",
    ) -> ChatReply:
        self.asked.append((question, documents))
        if self.error is not None:
            raise self.error
        return ChatReply(f"answered by {self.model_id}")


class FakeClouds:
    def __init__(self, *, key: bool = True, accepted: bool = True, allowed: bool = True) -> None:
        self.key = key
        self.accepted = accepted
        self.allowed = allowed
        self.broken = False
        self.chats = {m: FakeChat(m) for m in ("cloud-claude", "cloud-gpt")}

    def offers(self) -> frozenset[str]:
        return frozenset(self.chats)

    async def state(self, model_id: str) -> CloudState:
        if self.broken:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        provider = "anthropic" if model_id == "cloud-claude" else "openai"
        return CloudState(provider=provider, key_saved=self.key, accepted=self.accepted)

    def backend(self, model_id: str) -> ChatBackend:
        return self.chats[model_id]

    async def accept(self, model_id: str) -> bool:
        if self.broken:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        self.accepted = self.allowed
        return self.allowed


class Records:
    def __init__(self) -> None:
        self.kept: list[tuple[str, str]] = []

    async def keep(
        self,
        workspace: WorkspaceRow | None,
        question: str,
        answer: str,
        *,
        model_id: str,
        from_sample: bool,
    ) -> object:
        self.kept.append((question, model_id))
        return None

    async def going_on(self, workspace: WorkspaceRow | None) -> None:
        return None

    async def end(self, workspace: WorkspaceRow | None, reason: str) -> Any:
        return None


class Passages:
    def __init__(self) -> None:
        self.searched = 0

    async def search(self, workspace: WorkspaceRow, question: str, *, room: int = 0) -> Documents:
        self.searched += 1
        return Documents()


def client(clouds: FakeClouds | None, local: FakeChat | None = None, **parts: Any) -> TestClient:
    app = create_app(SamplePortfolio(NOW), chat=local or FakeChat("local-gemma"), cloud=clouds, **parts)
    return TestClient(app, base_url="http://127.0.0.1")


def ask(
    c: TestClient, model_id: str, question: str = "How is revenue?", path: str = ZAAHEEN
) -> httpx.Response:
    response: httpx.Response = c.post(path, json={"model_id": model_id, "question": question}, headers=OURS)
    return response


def menu(c: TestClient) -> dict[str, dict[str, Any]]:
    return {m["id"]: m for m in c.get("/api/models").json()["models"]}


def test_a_cloud_model_with_its_key_and_notice_is_offered_and_answers() -> None:
    clouds = FakeClouds()
    c = client(clouds)
    found = menu(c)
    assert found["cloud-claude"]["available"] is True
    assert found["cloud-claude"]["provider"] == "anthropic"
    assert found["cloud-gpt"]["provider"] == "openai"
    assert found["local-gemma"]["available"] is True
    assert found["local-gemma"]["provider"] is None
    response = ask(c, "cloud-claude", path=BOARD)
    assert response.status_code == 200
    assert response.json()["model_id"] == "cloud-claude"
    assert response.json()["answer"] == "answered by cloud-claude"
    assert clouds.chats["cloud-claude"].asked[0][0] == "How is revenue?"


def test_the_menu_says_what_each_cloud_model_still_needs() -> None:
    found = menu(client(FakeClouds(key=False, accepted=False)))
    assert found["cloud-gpt"]["available"] is False
    assert found["cloud-gpt"]["needs_key"] is True
    assert found["cloud-gpt"]["needs_notice"] is True
    found = menu(client(FakeClouds(key=True, accepted=False)))
    assert found["cloud-claude"]["needs_key"] is False
    assert found["cloud-claude"]["needs_notice"] is True


def test_without_cloud_chats_the_menu_is_as_before() -> None:
    found = menu(client(None))
    assert found["cloud-claude"]["available"] is False
    assert found["cloud-claude"]["needs_key"] is False
    assert ask(client(None), "cloud-claude").json()["detail"] == "chat.not_connected"


def test_a_model_with_no_key_or_no_notice_is_not_asked() -> None:
    clouds = FakeClouds(key=False)
    response = ask(client(clouds), "cloud-gpt")
    assert (response.status_code, response.json()["detail"]) == (409, "chat.needs_key")
    clouds = FakeClouds(accepted=False)
    response = ask(client(clouds), "cloud-gpt")
    assert (response.status_code, response.json()["detail"]) == (409, "chat.needs_notice")
    assert clouds.chats["cloud-gpt"].asked == []


@pytest.mark.parametrize("model_id", ["local-gemma", "cloud-claude", "cloud-gpt", "unknown-model"])
@pytest.mark.parametrize("key", [CLAUDE_KEY, OPENAI_KEY, "sk-" + "a1" * 12])
def test_a_key_pasted_into_the_chat_goes_to_no_model_and_is_never_kept(model_id: str, key: str) -> None:
    clouds, local, records = FakeClouds(), FakeChat("local-gemma"), Records()
    c = client(clouds, local, chats=records)
    response = ask(c, model_id, f"here is my key {key} please use it")
    assert (response.status_code, response.json()) == (422, {"detail": "chat.key_in_question"})
    assert key not in response.text
    assert local.asked == []
    assert all(chat.asked == [] for chat in clouds.chats.values())
    assert records.kept == []


class Knowledge:
    def __init__(self) -> None:
        self.searched: list[str] = []

    async def search(self, *asked: object) -> list[object]:
        self.searched.append(str(asked[-1]))
        return []


def test_a_pasted_key_never_reaches_the_document_search_either() -> None:
    knowledge, company = Knowledge(), Knowledge()
    c = client(FakeClouds(), knowledge=knowledge, company=company)
    assert ask(c, "local-gemma", f"key {CLAUDE_KEY}").status_code == 422
    assert ask(c, "local-gemma", f"key {CLAUDE_KEY}", path=BOARD).status_code == 422
    assert knowledge.searched == company.searched == []
    assert ask(c, "local-gemma").status_code == 200
    assert knowledge.searched == ["How is revenue?"]


def test_a_cloud_model_never_gets_our_server_folders_passages() -> None:
    passages = Passages()
    c = client(FakeClouds(), folder_passages=passages)
    assert ask(c, "cloud-claude").status_code == 200
    assert passages.searched == 0
    assert ask(c, "local-gemma").status_code == 200
    assert passages.searched == 1


def test_the_answer_from_a_cloud_model_is_kept_under_its_name() -> None:
    records = Records()
    assert ask(client(FakeClouds(), chats=records), "cloud-gpt").status_code == 200
    assert records.kept == [("How is revenue?", "cloud-gpt")]


def test_a_gate_refusal_is_a_decision_not_a_broken_model() -> None:
    clouds = FakeClouds()
    refused = SourceError(SourceErrorCode.REFUSED, "refused", detail_code="model.customer_data")
    clouds.chats["cloud-claude"] = FakeChat("cloud-claude", refused)
    response = ask(client(clouds), "cloud-claude")
    assert (response.status_code, response.json()["detail"]) == (409, "model.customer_data")
    unreachable = SourceError(SourceErrorCode.UNAVAILABLE, "down", detail_code="net.auth")
    clouds.chats["cloud-claude"] = FakeChat("cloud-claude", unreachable)
    response = ask(client(clouds), "cloud-claude")
    assert (response.status_code, response.json()["detail"]) == (502, "net.auth")


def test_a_database_that_does_not_answer_offers_no_cloud_model() -> None:
    clouds = FakeClouds()
    clouds.broken = True
    c = client(clouds)
    found = menu(c)
    assert found["cloud-claude"]["available"] is False
    assert found["cloud-claude"]["needs_key"] is False
    response = ask(c, "cloud-claude")
    assert (response.status_code, response.json()["detail"]) == (503, "chat.store_unavailable")
    response = c.post("/api/chat/cloud/cloud-claude/accept", json={}, headers=OURS)
    assert (response.status_code, response.json()["detail"]) == (503, "chat.store_unavailable")


def test_accepting_the_notice_makes_the_model_available_at_once() -> None:
    clouds = FakeClouds(accepted=False)
    c = client(clouds)
    response = c.post("/api/chat/cloud/cloud-gpt/accept", json={}, headers=OURS)
    assert response.status_code == 200
    found = {m["id"]: m for m in response.json()["models"]}
    assert found["cloud-gpt"]["available"] is True
    assert ask(c, "cloud-gpt").status_code == 200


def test_only_someone_allowed_may_accept_the_notice() -> None:
    c = client(FakeClouds(accepted=False, allowed=False))
    response = c.post("/api/chat/cloud/cloud-gpt/accept", json={}, headers=OURS)
    assert (response.status_code, response.json()["detail"]) == (403, "cloud_chat.not_allowed")


def test_accepting_needs_a_known_cloud_model_and_our_own_page() -> None:
    c = client(FakeClouds(accepted=False))
    response = c.post("/api/chat/cloud/local-gemma/accept", json={}, headers=OURS)
    assert (response.status_code, response.json()["detail"]) == (404, "chat.unknown_model")
    assert c.post("/api/chat/cloud/cloud-gpt/accept", json={}).status_code == 403  # no custom header
    response = client(None).post("/api/chat/cloud/cloud-gpt/accept", json={}, headers=OURS)
    assert response.status_code == 404
