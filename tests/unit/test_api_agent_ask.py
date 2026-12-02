"""Asking an agent: behind the workspace door, only from our page; a refusal is a plain code."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.store import StoreError, StoreErrorCode, WorkspaceRow

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
AGENT = UUID("11111111-2222-4333-8444-555555555555")


class FakeAsk:
    def __init__(self, verdict: str = "ask.started") -> None:
        self.verdict = verdict
        self.asked: list[tuple[str, UUID, str]] = []
        self.fail = False

    async def ask(self, workspace: WorkspaceRow, agent_id: UUID, task: str) -> str:
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        self.asked.append((workspace.slug, agent_id, task))
        return self.verdict


def client(asking: FakeAsk | None) -> TestClient:
    return TestClient(create_app(SamplePortfolio(NOW), asking=asking), base_url="http://127.0.0.1")


PATH = f"/api/workspaces/eva/agents/{AGENT}/ask"


def test_asking_starts_a_run_and_says_so() -> None:
    fake = FakeAsk()
    started = client(fake).post(PATH, json={"task": "Find status pages."}, headers=OURS)
    assert (started.status_code, started.json()) == (202, {"verdict": "ask.started"})
    assert fake.asked == [("eva", AGENT, "Find status pages.")]


def test_a_refusal_is_its_plain_code() -> None:
    refused = client(FakeAsk("run.agent_off")).post(PATH, json={"task": "x"}, headers=OURS)
    assert (refused.status_code, refused.json()["detail"]) == (409, "run.agent_off")


def test_without_the_dashboards_parts_or_the_store_it_says_why() -> None:
    off = client(None).post(PATH, json={"task": "x"}, headers=OURS)
    assert (off.status_code, off.json()["detail"]) == (503, "ask.not_connected")
    fake = FakeAsk()
    fake.fail = True
    down = client(fake).post(PATH, json={"task": "x"}, headers=OURS)
    assert (down.status_code, down.json()["detail"]) == (503, "ask.store_unavailable")


def test_only_our_page_may_ask_and_a_task_has_bounds() -> None:
    fake = FakeAsk()
    c = client(fake)
    assert c.post(PATH, json={"task": "x"}).status_code == 403
    assert c.post(PATH, json={"task": ""}, headers=OURS).status_code == 422
    assert c.post(PATH, json={"task": "x" * 2001}, headers=OURS).status_code == 422
    assert (
        c.post(f"/api/workspaces/nowhere/agents/{AGENT}/ask", json={"task": "x"}, headers=OURS).status_code
        == 404
    )
    assert fake.asked == []
