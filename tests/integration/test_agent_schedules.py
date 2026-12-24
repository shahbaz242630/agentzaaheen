"""A single agent's own schedule against a real Postgres (migration 0077).

At most one per agent, behind its workspace's wall. Setting it, or switching
it on or off, is an admin's own passkey for exactly that. The job claims the
day in one UPDATE before it queues the task, so however many look at once, one
wins; the task is then an ordinary one, asked by ``system:agent-schedule-<id>``,
or its refusal is audited and noted on the board, not tried again that day.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import asyncpg
import pytest

from agentzaaheen.core.policy.agent_schedules import (
    AgentScheduleControl,
    ScheduleVerdict,
    WantedSchedule,
    agent_schedule_purpose,
)
from agentzaaheen.core.policy.chains import ChainSchedule
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.runner import WorkBoard
from agentzaaheen.core.store import (
    AgentSchedule,
    AgentSchedules,
    AgentTasks,
    AuditRows,
    TaskState,
    WorkspaceRow,
)
from tests.fixtures.principals import ADMIN, MEMBER, OWNER, VIEWER
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_agent_chains import CAFE, SHOP, TENANT, Clock, Hello, _agents, signed
from tests.integration.test_agent_mcp_tools import Rig, rig
from tests.integration.test_chain_runs import notes
from tests.integration.test_custom_mcp_calls import Answer
from tests.integration.test_dashboard_ask import WORKSPACE, Switches, asker, library, research_agent
from tests.integration.test_runner import EVA, ZAAHEEN
from tests.integration.test_runner import TENANT as RIG_TENANT
from tests.integration.test_tool_loop import PAGE, SEARCH, ScriptedModel, answer
from tools.dashboard_agent_schedules import AgentScheduleJob

__all__ = ["library"]  # the role library fixture, shared with the ask's tests

DUBAI = ZoneInfo("Asia/Dubai")
NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)  # Friday 13:00 in Dubai
FRIDAY = date(2026, 12, 18)
EVERY_DAY = 127
EIGHT_PM = WantedSchedule(ChainSchedule(time(20, 0), EVERY_DAY), "Write today's post.", True)


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, CAFE))
    run(add_workspaces(test_db.app_url, RIG_TENANT, EVA, ZAAHEEN))


def kept(agent: UUID, *, at: time = time(20, 0), on: bool = True, last: date | None = None) -> AgentSchedule:
    return AgentSchedule(agent, "Write today's post.", at, EVERY_DAY, on, OWNER.actor, NOW, NOW, last)


# ---- the store


def test_an_agent_has_one_schedule_claimed_once_a_day(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            a, b, _, _ = await _agents(db, tmp_path)
            shop = AgentSchedules(db.scoped(TENANT, SHOP))
            await shop.put(kept(a))
            await shop.put(kept(b, on=False))
            assert {s.agent_id for s in await shop.listed()} == {a, b}
            assert await shop.scheduled() == [kept(a)]
            assert await shop.claim_day(b, FRIDAY) is None  # off: nothing to claim

            # Five claimers at once: exactly one wins the day; the next day is a new claim.
            wins = await asyncio.gather(*(shop.claim_day(a, FRIDAY) for _ in range(5)))
            assert [w for w in wins if w is not None] == [kept(a, last=FRIDAY)]
            assert await shop.claim_day(a, FRIDAY + timedelta(days=1)) is not None

            # Set again: in place of the one before; the day already done stays done.
            await shop.put(kept(a, at=time(7, 30)))
            assert await shop.scheduled() == [kept(a, at=time(7, 30), last=FRIDAY + timedelta(days=1))]
            later = FRIDAY + timedelta(days=2)
            await shop.put(kept(a, last=later))
            assert await shop.scheduled() == [kept(a, last=later)]

            cafe = AgentSchedules(db.scoped(TENANT, CAFE))  # behind the wall: none of the shop's
            assert await cafe.listed() == []
            assert await cafe.claim_day(a, FRIDAY + timedelta(days=5)) is None
            with pytest.raises(ValueError, match="local time"):
                await shop.put(kept(a, at=time(6, 0, tzinfo=UTC)))

    run(body())


def test_the_database_holds_a_schedule_to_its_shape_and_its_own_projects_agent(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            a, _, _, _ = await _agents(db, tmp_path)
            await AgentSchedules(db.scoped(TENANT, SHOP)).put(kept(a))
        conn = await connect_as(test_db.app_url, TENANT, SHOP)
        try:
            for change in ("schedule_days = 0", "schedule_days = 128", "task = ''", "set_by = 'someone'"):
                with pytest.raises(asyncpg.CheckViolationError):
                    await conn.execute(f"UPDATE agentzaaheen.agent_schedules SET {change}")  # noqa: S608
        finally:
            await conn.close()
        cafe = await connect_as(test_db.app_url, TENANT, CAFE)
        try:
            with pytest.raises(asyncpg.ForeignKeyViolationError):  # the shop's agent, from the cafe
                await cafe.execute(
                    "INSERT INTO agentzaaheen.agent_schedules (tenant_id, project_id, agent_id, task,"
                    " schedule_time, schedule_days, enabled, set_by, set_at, step_up_at)"
                    " VALUES ($1, $2, $3, 'x', '06:00', 1, true, 'user:x', now(), now())",
                    TENANT,
                    CAFE,
                    a,
                )
        finally:
            await cafe.close()

    run(body())


# ---- who may set it


def test_setting_or_switching_off_needs_an_admins_passkey_for_exactly_that(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            a, b, _, _ = await _agents(db, tmp_path)
            clock = Clock()  # Friday 13:00 in Dubai
            rules = AgentScheduleControl(db, TENANT, passkeys=Hello(clock), clock=clock)

            async def save(wanted: WantedSchedule, credential: object, who: object = OWNER, agent: UUID = a,
                           workspace: UUID = SHOP) -> ScheduleVerdict:  # fmt: skip
                return await rules.save(workspace, agent, wanted, credential, principal=who, zone=DUBAI)  # type: ignore[arg-type]

            good = signed(agent_schedule_purpose(a, EIGHT_PM))
            off = replace(EIGHT_PM, on=False)
            assert await save(EIGHT_PM, None) is ScheduleVerdict.NEEDS_PASSKEY
            for other in (
                off,
                replace(EIGHT_PM, task="Something else."),
                replace(EIGHT_PM, when=ChainSchedule(time(20, 0), 1)),
            ):  # signed for 20:00 every day, on, with these words: nothing else
                assert await save(other, good) is ScheduleVerdict.PASSKEY_FAILED
            assert await save(EIGHT_PM, good, agent=b) is ScheduleVerdict.PASSKEY_FAILED
            for person in (MEMBER, VIEWER):  # even signed
                theirs = signed(agent_schedule_purpose(a, EIGHT_PM), person)
                assert await save(EIGHT_PM, theirs, person) is ScheduleVerdict.NOT_ALLOWED
            for when in (ChainSchedule(time(20, 0, 30), 1), ChainSchedule(time(20, 0), 0)):
                assert await save(replace(EIGHT_PM, when=when), None) is ScheduleVerdict.BAD_TIME
            for task in ("  ", "x" * 2001):
                assert await save(replace(EIGHT_PM, task=task), None) is ScheduleVerdict.BAD_TASK
            assert await save(EIGHT_PM, None, agent=UUID(int=5)) is ScheduleVerdict.UNKNOWN_AGENT
            assert await save(EIGHT_PM, good, workspace=CAFE) is ScheduleVerdict.UNKNOWN_AGENT
            assert await rules.listed(SHOP) == []

            # 20:00 has not come yet today: it starts today. The words are kept without the space around them.
            assert await save(replace(EIGHT_PM, task=" Write today's post. "), good) is ScheduleVerdict.DONE
            assert await rules.listed(SHOP) == [kept(a)]
            # Off needs the same signature as on: the chain schedule's own rule.
            assert await save(off, None) is ScheduleVerdict.NEEDS_PASSKEY
            assert (
                await save(off, signed(agent_schedule_purpose(a, off), ADMIN), ADMIN) is ScheduleVerdict.DONE
            )
            (stored,) = await rules.listed(SHOP)
            assert (stored.enabled, stored.set_by, stored.last_scheduled_on) == (False, ADMIN.actor, None)
            # 06:00 has passed today: saved now, today counts as done.
            early = replace(EIGHT_PM, when=ChainSchedule(time(6, 0), EVERY_DAY))
            assert await save(early, signed(agent_schedule_purpose(a, early))) is ScheduleVerdict.DONE
            assert (await rules.listed(SHOP))[0].last_scheduled_on == FRIDAY

            assert await rules.options(a, early) == {"challenge": agent_schedule_purpose(a, early)}
            without = AgentScheduleControl(db, TENANT, passkeys=None, clock=clock)
            assert await without.options(a, early) == {}
            assert (
                await without.save(SHOP, a, early, good, principal=OWNER, zone=DUBAI)
                is ScheduleVerdict.NOT_ALLOWED
            )

            audit = [
                r for r in await AuditRows(db.scoped(TENANT)).all_rows() if r.action == "agent.schedule_set"
            ]
            done = [r for r in audit if r.reason_code == "agent_schedule.done"]
            assert [(r.target_ref, r.details["days"], r.details["on"]) for r in done] == [
                (f"agent:{a}", EVERY_DAY, True),
                (f"agent:{a}", EVERY_DAY, False),
                (f"agent:{a}", EVERY_DAY, True),
            ]
            assert len(audit) > len(done)  # each refusal is written down too
            assert not any("post" in str(r.details) for r in audit)  # never the task's words

    run(body())


# ---- the job, with the laptop's real task worker, runner and board


class Directory:
    def all(self) -> list[WorkspaceRow]:
        return [WORKSPACE]


def job(r: Rig, asking: object) -> AgentScheduleJob:
    async def zone() -> ZoneInfo:
        return DUBAI

    async def board() -> WorkBoard:
        return (await Switches(r).runner(None)).work_board()

    async def schedules(workspace_id: UUID) -> AgentSchedules:
        return AgentSchedules(r.db.scoped(RIG_TENANT, workspace_id))

    return AgentScheduleJob(
        schedules=schedules,
        starter=asking,  # type: ignore[arg-type]
        board=board,
        directory=Directory(),
        clock=r.clock,
        zone=zone,
    )


async def _audit(r: Rig, agent: UUID) -> list[tuple[str, str]]:
    rows = await AuditRows(r.db.scoped(RIG_TENANT)).all_rows()
    return [(a.action, a.reason_code) for a in rows if a.actor == f"system:agent-schedule-{agent}"]


def test_a_due_agent_does_its_standing_task_once_that_day(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> None:
        agent = await research_agent(r)
        await AgentSchedules(r.db.scoped(RIG_TENANT, EVA)).put(kept(agent, at=time(0, 0)))
        r.server.answer = Answer(f"See {PAGE}.")
        asking = asker(r, ScriptedModel([SEARCH, answer()]))
        assert await job(r, asking).tick() == 1
        await asking.wait()
        assert await job(r, asking).tick() == 0  # after a restart, the same local day: not again
        (task,) = await AgentTasks(r.db.scoped(RIG_TENANT, EVA)).of_agent(agent)
        assert (task.asked_by, task.task) == (f"system:agent-schedule-{agent}", "Write today's post.")
        assert task.state is TaskState.FINISHED
        assert await _audit(r, agent) == [("agents.task_given", "ask.started")]

    rig(test_db, library, use)


def test_a_scheduled_task_that_finds_the_same_again_says_so_and_keeps_one_finding(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> None:
        agent = await research_agent(r)
        await AgentSchedules(r.db.scoped(RIG_TENANT, EVA)).put(kept(agent, at=time(0, 0)))
        r.server.answer = Answer(f"See {PAGE}.")
        asking = asker(r, ScriptedModel([SEARCH, answer(), SEARCH, answer()]))
        for _ in range(2):
            assert await job(r, asking).tick() == 1
            await asking.wait()
            r.clock.now += timedelta(days=1)
        newest, first = await asking.tasks(WORKSPACE, agent)
        assert (first.task.outcome, first.task.code) == ("ok", None)
        assert (newest.task.state, newest.task.outcome) == (TaskState.FINISHED, "nothing_found")
        assert newest.task.code == "run.nothing_new"
        assert [len(v.run.findings) for v in (newest, first) if v.run is not None] == [0, 1]
        assert "Research finished: nothing new found." in await notes(r)

    rig(test_db, library, use)


def test_a_refused_agent_says_why_on_the_board_and_waits_for_its_next_day(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> None:
        agent = await r.agent("research")  # never switched on (nor its workspace)
        await AgentSchedules(r.db.scoped(RIG_TENANT, EVA)).put(kept(agent, at=time(0, 0)))
        the_job = job(r, asker(r, ScriptedModel([])))
        assert [await the_job.tick(), await the_job.tick()] == [0, 0]
        assert await AgentTasks(r.db.scoped(RIG_TENANT, EVA)).of_agent(agent) == []
        (said,) = [n for n in await notes(r) if "scheduled task" in n]  # once: not tried again today
        assert said.startswith("Research did not start its scheduled task: ")
        assert await _audit(r, agent) == [
            ("agents.task_given", "run.workspace_off"),
            ("agent.schedule_skipped", "run.workspace_off"),
        ]

    rig(test_db, library, use)
