"""Giving an agent a task: behind the workspace door, only from our page; a refusal is a plain code.

Its tasks, each agent's newest task, and the bell's ended tasks are read behind the same door.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.agent_ask import Asked, TaskView, Unseen
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.sdk import DataClass, Evidence, Finding, FindingKind, Severity, Trust
from agentzaaheen.core.store import AgentRun, AgentTask, StoreError, StoreErrorCode, TaskState, WorkspaceRow
from tests.fixtures.principals import MEMBER, OWNER, VIEWER, as_owner

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
AGENT = UUID("11111111-2222-4333-8444-555555555555")


class FakeAsk:
    def __init__(self, verdict: str = "ask.started") -> None:
        self.verdict = verdict
        self.asked: list[tuple[str, UUID, str, str]] = []
        self.seen_calls: list[tuple[str, list[UUID] | None]] = []
        self.listed: list[str] = []
        self.fail = False

    async def answers(self, workspace: WorkspaceRow, agent_id: UUID) -> tuple[bool, list[AgentRun]]:
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return True, [
            AgentRun(RUN, NOW, "ok", None, (_finding(),)),
            AgentRun(UUID(int=8), NOW, "could_not_run", "run.needs_a_look", ()),
        ]

    async def ask(self, workspace: WorkspaceRow, agent_id: UUID, task: str, *, actor: str) -> Asked:
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        self.asked.append((workspace.slug, agent_id, task, actor))
        return Asked(self.verdict, TASK if self.verdict == "ask.started" else None)

    async def tasks(self, workspace: WorkspaceRow, agent_id: UUID) -> list[TaskView]:
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return [
            TaskView(_task(UUID(int=21), TaskState.QUEUED), None),
            TaskView(
                _task(TASK, TaskState.FINISHED, run_id=RUN), AgentRun(RUN, NOW, "ok", None, (_finding(),))
            ),
        ]

    async def latest(self, workspace: WorkspaceRow) -> dict[UUID, AgentTask]:
        return {AGENT: _task(TASK, TaskState.FINISHED, run_id=RUN)}

    async def unseen(self, workspaces: Sequence[WorkspaceRow]) -> list[Unseen]:
        self.listed = [w.slug for w in workspaces]
        long = _task(UUID(int=22), TaskState.FAILED, words="w" * 300)
        return [
            Unseen(workspaces[0], "Research", _task(TASK, TaskState.FINISHED)),
            Unseen(workspaces[0], "Ops", long),
        ]

    async def seen(self, workspace: WorkspaceRow, task_ids: list[UUID] | None) -> int:
        self.seen_calls.append((workspace.slug, task_ids))
        return 1 if task_ids else 2


RUN = UUID(int=7)
TASK = UUID(int=20)


def _task(
    task_id: UUID, state: TaskState, *, run_id: UUID | None = None, words: str = "Find status pages."
) -> AgentTask:
    ended = state in {TaskState.FINISHED, TaskState.FAILED}
    return AgentTask(
        task_id,
        AGENT,
        words,
        OWNER.actor,
        NOW,
        state,
        started_at=None if state is TaskState.QUEUED else NOW,
        finished_at=NOW if ended else None,
        run_id=run_id,
        outcome="ok" if state is TaskState.FINISHED else None,
    )


def _finding() -> Finding:
    return Finding(
        tenant_id=UUID(int=1),
        project_id=UUID(int=2),
        run_id=RUN,
        kind=FindingKind.INFO,
        severity=Severity.P3,
        title="Status pages",
        body="<b>plain</b> text",
        evidence=(Evidence(url="https://a.example/page"), Evidence(metric_id=f"agent_run:{RUN}")),
        trust=Trust.UNTRUSTED,
        data_class=DataClass.INTERNAL,
    )


def client(asking: FakeAsk | None) -> TestClient:
    return TestClient(
        create_app(SamplePortfolio(NOW), asking=asking, owner=as_owner), base_url="http://127.0.0.1"
    )


PATH = f"/api/workspaces/eva/agents/{AGENT}/ask"


def test_giving_a_task_keeps_it_and_says_so_with_who_gave_it() -> None:
    fake = FakeAsk()
    started = client(fake).post(PATH, json={"task": "Find status pages."}, headers=OURS)
    assert (started.status_code, started.json()) == (202, {"verdict": "ask.started", "task_id": str(TASK)})
    assert fake.asked == [("eva", AGENT, "Find status pages.", OWNER.actor)]


def test_a_member_may_give_a_task_and_a_viewer_may_not() -> None:
    async def as_member() -> Principal:
        return MEMBER

    async def as_viewer() -> Principal:
        return VIEWER

    for who, code in ((as_member, 202), (as_viewer, 403)):
        fake = FakeAsk()
        app = create_app(SamplePortfolio(NOW), asking=fake, owner=who)
        given = TestClient(app, base_url="http://127.0.0.1").post(PATH, json={"task": "x"}, headers=OURS)
        assert given.status_code == code
        assert len(fake.asked) == (1 if code == 202 else 0)  # a viewer's task is never kept
    assert given.json()["detail"] == "ask.not_allowed"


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


TASKS = f"/api/workspaces/eva/agents/{AGENT}/tasks"


def test_an_agents_tasks_come_newest_first_with_their_answers() -> None:
    shown = client(FakeAsk()).get(TASKS).json()
    assert shown["connected"] is True
    queued, finished = shown["tasks"]
    assert (queued["state"], queued["started_at"], queued["answers"]) == ("queued", None, [])
    assert (finished["state"], finished["outcome"], finished["seen"]) == ("finished", "ok", False)
    assert finished["task"] == "Find status pages."
    assert finished["answers"][0]["sources"] == ["https://a.example/page"]


def test_tasks_without_the_parts_or_the_store() -> None:
    assert client(None).get(TASKS).json() == {"connected": False, "tasks": []}
    fake = FakeAsk()
    fake.fail = True
    down = client(fake).get(TASKS)
    assert (down.status_code, down.json()["detail"]) == (503, "ask.store_unavailable")
    assert client(FakeAsk()).get(f"/api/workspaces/nowhere/agents/{AGENT}/tasks").status_code == 404


def test_each_agents_newest_task_for_its_card() -> None:
    shown = client(FakeAsk()).get("/api/workspaces/eva/agent-status").json()
    assert shown == {
        "agents": [
            {
                "agent_id": str(AGENT),
                "state": "finished",
                "finished_at": "2026-12-02T09:00:00Z",
                "seen": False,
            }
        ]
    }
    assert client(None).get("/api/workspaces/eva/agent-status").json() == {"agents": []}


def test_the_bell_lists_ended_tasks_with_only_the_start_of_their_words() -> None:
    fake = FakeAsk()
    shown = client(fake).get("/api/notifications").json()
    assert shown["connected"] is True
    first, second = shown["items"]
    assert (first["agent_title"], first["task"], first["state"]) == (
        "Research",
        "Find status pages.",
        "finished",
    )
    assert first["workspace"] == fake.listed[0]
    assert {"eva", "zaaheen"} <= set(fake.listed)  # every workspace the person may see
    assert second["state"] == "failed"
    assert len(second["task"]) == 120
    assert second["task"].endswith("…")
    assert client(None).get("/api/notifications").json() == {"connected": False, "items": []}


def test_marking_tasks_seen_is_behind_the_door_and_only_from_our_page() -> None:
    fake = FakeAsk()
    c = client(fake)
    one = c.post("/api/workspaces/eva/tasks/seen", json={"task_ids": [str(TASK)]}, headers=OURS)
    every = c.post("/api/workspaces/eva/tasks/seen", json={}, headers=OURS)
    assert (one.json(), every.json()) == ({"marked": 1}, {"marked": 2})
    assert fake.seen_calls == [("eva", [TASK]), ("eva", None)]
    assert c.post("/api/workspaces/eva/tasks/seen", json={}).status_code == 403
    assert c.post("/api/workspaces/nowhere/tasks/seen", json={}, headers=OURS).status_code == 404
    off = client(None).post("/api/workspaces/eva/tasks/seen", json={}, headers=OURS)
    assert (off.status_code, off.json()["detail"]) == (503, "ask.not_connected")
