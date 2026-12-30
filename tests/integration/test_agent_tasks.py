"""Tasks given to agents against a real Postgres (migration 0058, Agents tab revamp).

A task is kept queued behind its workspace's wall, taken oldest first one at a
time, ended once, marked seen once; it only moves forward, its words and who
gave it never change, the app never deletes one, and another workspace or
tenant sees none of it.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest

from agentzaaheen.core.policy import AgentControl, AgentVerdict
from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.store import AgentTask, AgentTasks, StoreError, TaskState, Waiting
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_policy_agents import ME
from tests.unit.test_registry_roles import pack

TENANT = UUID("00000000-0000-4000-8000-0000000000d1")
SHOP = UUID("00000000-0000-4000-8000-0000000000d2")
CAFE = UUID("00000000-0000-4000-8000-0000000000d3")
OTHER_TENANT = UUID("00000000-0000-4000-8000-0000000000d4")
NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
WHO = "user:0f0f0f0f-0000-4000-8000-000000000001"


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, CAFE))


async def _agent(url: str, tmp_path: Path) -> UUID:
    pack(tmp_path, "monitoring")
    async with open_db(url) as db:
        rules = AgentControl(db, TENANT, load_roles(tmp_path), lambda: NOW)
        assert await rules.give(SHOP, "monitoring", **ME) is AgentVerdict.DONE
        (view,) = (await rules.view(SHOP)).agents
        return view.agent.agent_id


def _task(n: int, agent: UUID, at: datetime = NOW) -> AgentTask:
    return AgentTask(UUID(int=n), agent, f"Task number {n}.", WHO, at, TaskState.QUEUED)


def test_tasks_are_taken_oldest_first_ended_once_and_seen_once(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> None:
        agent = await _agent(test_db.app_url, tmp_path)
        async with open_db(test_db.app_url) as db:
            shop = AgentTasks(db.scoped(TENANT, SHOP))
            await shop.add(_task(2, agent, NOW + timedelta(seconds=1)))
            await shop.add(_task(1, agent))
            assert await shop.waiting(agent) == 2
            assert await shop.queued_agents() == {agent: NOW}
            first = await shop.claim(agent, NOW + timedelta(minutes=1))
            assert first is not None
            assert (first.task_id, first.state, first.started_at) == (
                UUID(int=1),
                TaskState.RUNNING,
                NOW + timedelta(minutes=1),
            )
            await shop.end(first.task_id, TaskState.FINISHED, NOW + timedelta(minutes=2), outcome="ok")
            await shop.end(first.task_id, TaskState.FAILED, NOW + timedelta(minutes=3), code="x.y")  # no-op
            (latest,) = (await shop.latest()).values()
            assert latest.task_id == UUID(int=2)  # the newest given
            (ended,) = await shop.unseen()
            assert (ended.state, ended.outcome, ended.code) == (TaskState.FINISHED, "ok", None)
            assert await shop.mark_seen(NOW + timedelta(minutes=4)) == 1
            assert await shop.mark_seen(NOW + timedelta(minutes=5)) == 0  # seen once
            assert await shop.unseen() == []
            # The second is cut off by a stop: interrupted at the next start.
            assert await shop.claim(agent, NOW + timedelta(minutes=6)) is not None
            assert await shop.claim(agent, NOW + timedelta(minutes=6)) is None  # nothing else waits
            assert len(await shop.interrupt(NOW + timedelta(minutes=7))) == 1
            states = [(t.task_id, t.state, t.code) for t in await shop.of_agent(agent)]
            assert states == [
                (UUID(int=2), TaskState.FAILED, "task.interrupted"),
                (UUID(int=1), TaskState.FINISHED, None),
            ]
            assert await shop.waiting(agent) == 0
            # The wall: the cafe sees none of the shop's tasks.
            cafe = AgentTasks(db.scoped(TENANT, CAFE))
            assert await cafe.of_agent(agent) == []
            assert await cafe.unseen() == []
            with pytest.raises(StoreError):
                AgentTasks(db.scoped(TENANT))  # a tenant-only handle cannot read a workspace's tasks
            with pytest.raises(ValueError, match="finished or failed"):
                await shop.end(UUID(int=2), TaskState.RUNNING, NOW)
            with pytest.raises(ValueError, match="list 1 to"):
                await shop.of_agent(agent, limit=21)

    run(body())


def test_a_task_only_moves_forward_and_keeps_its_words(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> None:
        agent = await _agent(test_db.app_url, tmp_path)
        async with open_db(test_db.app_url) as db:
            await AgentTasks(db.scoped(TENANT, SHOP)).add(_task(1, agent))
        conn = await connect_as(test_db.app_url, TENANT, SHOP)
        try:
            with pytest.raises(Exception, match="row-level security"):
                await conn.execute(
                    "INSERT INTO agentzaaheen.agent_tasks"
                    " (tenant_id, project_id, task_id, agent_id, task, asked_by, asked_at, state)"
                    " VALUES ($1, $2, $3, $4, 'x', $5, $6, 'queued')",
                    TENANT, CAFE, UUID(int=9), agent, WHO, NOW,
                )  # fmt: skip
            with pytest.raises(Exception, match="permission denied"):
                await conn.execute("UPDATE agentzaaheen.agent_tasks SET task = 'changed'")
            with pytest.raises(Exception, match="permission denied"):
                await conn.execute("UPDATE agentzaaheen.agent_tasks SET asked_by = 'user:someone'")
            with pytest.raises(Exception, match="permission denied"):
                await conn.execute("DELETE FROM agentzaaheen.agent_tasks")
            with pytest.raises(Exception, match="only moves forward"):
                await conn.execute(
                    "UPDATE agentzaaheen.agent_tasks SET state = 'finished', finished_at = $1", NOW
                )  # queued cannot jump to finished
            with pytest.raises(Exception, match="check constraint"):
                await conn.execute("UPDATE agentzaaheen.agent_tasks SET seen_at = $1", NOW)  # not ended
            await conn.execute("UPDATE agentzaaheen.agent_tasks SET state = 'running', started_at = $1", NOW)
            await conn.execute("UPDATE agentzaaheen.agent_tasks SET state = 'failed', finished_at = $1", NOW)
            with pytest.raises(Exception, match="only moves forward"):
                await conn.execute("UPDATE agentzaaheen.agent_tasks SET state = 'queued', started_at = NULL")
            with pytest.raises(Exception, match="keeps how it ended"):
                await conn.execute("UPDATE agentzaaheen.agent_tasks SET code = 'other.code'")
            await conn.execute("UPDATE agentzaaheen.agent_tasks SET seen_at = $1", NOW)
            with pytest.raises(Exception, match="stays seen"):
                await conn.execute("UPDATE agentzaaheen.agent_tasks SET seen_at = NULL")
        finally:
            await conn.close()
        other = await connect_as(test_db.app_url, OTHER_TENANT, SHOP)
        try:  # another tenant naming the same workspace sees nothing
            assert await other.fetchval("SELECT count(*) FROM agentzaaheen.agent_tasks") == 0
        finally:
            await other.close()

    run(body())


def test_a_persons_task_is_taken_before_older_ones_that_started_by_themselves(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        agent = await _agent(test_db.app_url, tmp_path)
        by_itself = f"system:agent-schedule-{agent}"
        async with open_db(test_db.app_url) as db:
            shop = AgentTasks(db.scoped(TENANT, SHOP))
            await shop.add(replace(_task(1, agent), asked_by=by_itself))
            await shop.add(replace(_task(2, agent, NOW + timedelta(seconds=1)), asked_by=by_itself))
            await shop.add(_task(3, agent, NOW + timedelta(seconds=3)))
            why = [Waiting.PERSON, Waiting.SCHEDULE, Waiting.SCHEDULE]
            assert await shop.queued(agent) == why
            assert await AgentTasks(db.scoped(TENANT, CAFE)).queued(agent) == []  # behind the wall
            persons = await shop.claim(agent, NOW + timedelta(minutes=1), persons=True)
            assert await shop.claim(agent, NOW + timedelta(minutes=1), persons=True) is None
            taken = [persons, *[await shop.claim(agent, NOW + timedelta(minutes=1)) for _ in range(2)]]
            assert [t.task_id.int for t in taken if t is not None] == [3, 1, 2]
            assert await shop.queued(agent) == []

    run(body())
