"""Asking an agent: behind the workspace door, only from our page; a refusal is a plain code."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.sdk import DataClass, Evidence, Finding, FindingKind, Severity, Trust
from agentzaaheen.core.store import AgentRun, StoreError, StoreErrorCode, WorkspaceRow

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
AGENT = UUID("11111111-2222-4333-8444-555555555555")


class FakeAsk:
    def __init__(self, verdict: str = "ask.started") -> None:
        self.verdict = verdict
        self.asked: list[tuple[str, UUID, str]] = []
        self.fail = False

    async def answers(self, workspace: WorkspaceRow, agent_id: UUID) -> tuple[bool, list[AgentRun]]:
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        run_id = UUID(int=7)
        finding = Finding(
            tenant_id=UUID(int=1),
            project_id=UUID(int=2),
            run_id=run_id,
            kind=FindingKind.INFO,
            severity=Severity.P3,
            title="Status pages",
            body="<b>plain</b> text",
            evidence=(Evidence(url="https://a.example/page"), Evidence(metric_id=f"agent_run:{run_id}")),
            trust=Trust.UNTRUSTED,
            data_class=DataClass.INTERNAL,
        )
        return True, [
            AgentRun(run_id, NOW, "ok", None, (finding,)),
            AgentRun(UUID(int=8), NOW, "could_not_run", "run.needs_a_look", ()),
        ]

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


def test_an_agents_answers_come_with_their_sources_and_say_when_it_is_working() -> None:
    shown = client(FakeAsk()).get(f"/api/workspaces/eva/agents/{AGENT}/answers").json()
    assert shown["working"] is True
    first, second = shown["runs"]
    assert first["answers"] == [
        {
            "title": "Status pages",
            "body": "<b>plain</b> text",
            "sources": ["https://a.example/page"],
            "untrusted": True,
        }
    ]
    assert (second["outcome"], second["code"], second["answers"]) == ("could_not_run", "run.needs_a_look", [])


def test_answers_without_the_parts_or_the_store() -> None:
    assert client(None).get(f"/api/workspaces/eva/agents/{AGENT}/answers").json() == {
        "working": False,
        "runs": [],
    }
    fake = FakeAsk()
    fake.fail = True
    down = client(fake).get(f"/api/workspaces/eva/agents/{AGENT}/answers")
    assert (down.status_code, down.json()["detail"]) == (503, "ask.store_unavailable")
