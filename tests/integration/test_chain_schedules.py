"""Agent chains on their own schedule against a real Postgres (migration 0065, ADR-049 slice c).

A schedule is a local time and 1 to 7 weekdays (both or neither, the database checks it). Setting
or clearing it is an admin's own passkey for exactly that time and those days. The scheduler claims
the day in one UPDATE before it starts a run, so however many claim at once, one wins; then the run
starts as ``system:schedule-<id>``, or a refusal is audited and noted on the board, not retried today.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import asyncpg
import pytest

from agentzaaheen.core.policy.chains import (
    ChainControl,
    ChainSchedule,
    ChainVerdict,
    schedule_purpose,
)
from agentzaaheen.core.policy.fact_sheets import FactSheetControl
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.runner import WorkBoard
from agentzaaheen.core.store import (
    AgentChains,
    AgentSchedule,
    AgentSchedules,
    AgentTasks,
    AuditRows,
    ChainState,
    WorkspaceRow,
)
from tests.fixtures.principals import MEMBER, OWNER
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_agent_chains import CAFE, SHOP, TENANT, Clock, Hello, _agents, _chain, signed
from tests.integration.test_agent_mcp_tools import Rig, rig
from tests.integration.test_chain_runs import ChainSwitches, asker, chain_audit, chain_of, notes, two_agents
from tests.integration.test_dashboard_ask import WORKSPACE, library
from tests.integration.test_runner import EVA, ZAAHEEN
from tests.integration.test_runner import TENANT as RIG_TENANT
from tests.integration.test_tool_loop import SEARCH, ScriptedModel, answer
from tools.dashboard_chain_schedules import ChainSchedules

__all__ = ["library"]  # the role library fixture, shared with the ask's tests

DUBAI = ZoneInfo("Asia/Dubai")
NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)  # Friday 13:00 in Dubai
FRIDAY = date(2026, 12, 18)
WEEKDAYS = 31


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, CAFE))
    run(add_workspaces(test_db.app_url, RIG_TENANT, EVA, ZAAHEEN))


# ---- the store and the rules (the shop and cafe workspaces of test_agent_chains)


def test_a_projects_nights_go_by_its_chains_and_its_agents(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            a, b, _, _ = await _agents(db, tmp_path)
            chains, chain = AgentChains(db.scoped(TENANT, SHOP)), _chain((a, b))
            await chains.add(chain)
            sheets, shop = FactSheetControl(db, TENANT), WorkspaceRow(SHOP, "shop", "Shop")
            assert await sheets.starts(shop) == []
            assert await chains.set_schedule(
                chain.chain_id, at=time(6, 0), days=WEEKDAYS, done_on=None, step_up_at=NOW
            )
            await AgentSchedules(db.scoped(TENANT, SHOP)).put(
                AgentSchedule(a, "Write.", time(20, 0), 127, True, OWNER.actor, NOW, NOW, None)
            )
            assert await sheets.starts(shop) == [(time(20, 0), 127), (time(6, 0), 31)]
            assert await sheets.starts(WorkspaceRow(CAFE, "cafe", "Cafe")) == []  # behind the wall

    run(body())


def test_a_schedule_is_kept_listed_claimed_once_and_cleared(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            a, b, _, _ = await _agents(db, tmp_path)
            shop = AgentChains(db.scoped(TENANT, SHOP))
            plain, timed = _chain((a, b)), _chain((b, a), name="Evening news")
            await shop.add(plain)
            await shop.add(timed)
            assert await shop.scheduled() == []
            assert await shop.set_schedule(
                timed.chain_id, at=time(6, 0), days=WEEKDAYS, done_on=None, step_up_at=NOW
            )
            (listed,) = await shop.scheduled()
            assert (listed.chain_id, listed.schedule_time, listed.schedule_days) == (
                timed.chain_id,
                time(6, 0),
                31,
            )
            assert listed.last_scheduled_on is None
            assert not await shop.claim_day(plain.chain_id, FRIDAY)  # no schedule: nothing to claim

            # Five claimers at once: exactly one wins the day; the next day is a new claim.
            wins = await asyncio.gather(*(shop.claim_day(timed.chain_id, FRIDAY) for _ in range(5)))
            assert sorted(wins) == [False, False, False, False, True]
            assert not await shop.claim_day(timed.chain_id, FRIDAY)
            assert await shop.claim_day(timed.chain_id, FRIDAY + timedelta(days=3))

            # Saved again with a day already done: that day stays done; none given keeps what was there.
            assert await shop.set_schedule(
                timed.chain_id, at=time(7, 0), days=1, done_on=None, step_up_at=NOW
            )
            kept = await shop.get(timed.chain_id)
            assert kept is not None
            assert kept.last_scheduled_on == FRIDAY + timedelta(days=3)
            later = FRIDAY + timedelta(days=4)
            assert await shop.set_schedule(
                timed.chain_id, at=time(7, 0), days=1, done_on=later, step_up_at=NOW
            )
            kept = await shop.get(timed.chain_id)
            assert kept is not None
            assert kept.last_scheduled_on == FRIDAY + timedelta(days=4)

            # A paused chain is not listed nor claimed; on again, it is.
            assert await shop.move(timed.chain_id, ChainState.ON, ChainState.PAUSED, by=OWNER.actor, now=NOW)
            assert await shop.scheduled() == []
            assert not await shop.claim_day(timed.chain_id, FRIDAY + timedelta(days=7))
            assert await shop.move(timed.chain_id, ChainState.PAUSED, ChainState.ON, by=OWNER.actor, now=NOW)

            assert await shop.clear_schedule(timed.chain_id, step_up_at=NOW)
            assert await shop.scheduled() == []
            cleared = await shop.get(timed.chain_id)
            assert cleared is not None
            assert (cleared.schedule_time, cleared.schedule_days) == (None, None)
            assert not await shop.claim_day(timed.chain_id, FRIDAY + timedelta(days=7))

            # A removed chain's schedule never changes; the cafe sees none of the shop's.
            assert await shop.move(plain.chain_id, ChainState.ON, ChainState.REMOVED, by=OWNER.actor, now=NOW)
            assert not await shop.set_schedule(
                plain.chain_id, at=time(6, 0), days=1, done_on=None, step_up_at=NOW
            )
            assert not await shop.clear_schedule(plain.chain_id, step_up_at=NOW)
            cafe = AgentChains(db.scoped(TENANT, CAFE))
            assert not await cafe.set_schedule(
                timed.chain_id, at=time(6, 0), days=1, done_on=None, step_up_at=NOW
            )
            assert not await cafe.claim_day(timed.chain_id, FRIDAY)
            with pytest.raises(ValueError, match="list 1 to"):
                await shop.scheduled(limit=0)
            with pytest.raises(ValueError, match="local time"):
                await shop.set_schedule(timed.chain_id, at=time(6, 0, tzinfo=UTC), days=1, done_on=None,
                                        step_up_at=NOW)  # fmt: skip

    run(body())


def test_the_database_holds_a_schedule_to_a_time_and_1_to_7_days_together(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            a, b, _, _ = await _agents(db, tmp_path)
            chain = _chain((a, b))
            await AgentChains(db.scoped(TENANT, SHOP)).add(chain)
        conn = await connect_as(test_db.app_url, TENANT, SHOP)
        try:
            for change in (
                "schedule_time = '06:00'",  # a time without days
                "schedule_days = 31",  # days without a time
                "schedule_time = '06:00', schedule_days = 0",
                "schedule_time = '06:00', schedule_days = 128",
            ):
                with pytest.raises(asyncpg.CheckViolationError):
                    await conn.execute(
                        f"UPDATE agentzaaheen.agent_chains SET {change} WHERE chain_id = $1",  # noqa: S608
                        chain.chain_id,
                    )
            with pytest.raises(asyncpg.InsufficientPrivilegeError):  # what made it never changes
                await conn.execute("UPDATE agentzaaheen.agent_chains SET created_by = 'user:x'")
        finally:
            await conn.close()

    run(body())


def test_setting_a_schedule_needs_an_admins_passkey_for_exactly_that_time_and_those_days(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> list[object]:
        async with open_db(test_db.app_url) as db:
            a, b, _, _ = await _agents(db, tmp_path)
            clock = Clock()  # Friday 13:00 in Dubai
            hello = Hello(clock)
            rules = ChainControl(db, TENANT, passkeys=hello, clock=clock)
            chain = _chain((a, b))
            shop = AgentChains(db.scoped(TENANT, SHOP))
            await shop.add(chain)
            cid = chain.chain_id
            early, late = ChainSchedule(time(6, 0), WEEKDAYS), ChainSchedule(time(18, 0), WEEKDAYS)
            said: list[object] = [
                await rules.set_schedule(SHOP, cid, early, None, principal=OWNER, zone=DUBAI),
                await rules.set_schedule(
                    SHOP, cid, early, signed(schedule_purpose(cid, late)), principal=OWNER, zone=DUBAI
                ),
                await rules.set_schedule(
                    SHOP,
                    cid,
                    early,
                    signed(schedule_purpose(cid, early), MEMBER),
                    principal=MEMBER,
                    zone=DUBAI,
                ),
                await rules.set_schedule(
                    SHOP, cid, ChainSchedule(time(6, 0, 30), 1), None, principal=OWNER, zone=DUBAI
                ),
                await rules.set_schedule(
                    SHOP, cid, ChainSchedule(time(6, 0), 0), None, principal=OWNER, zone=DUBAI
                ),
                await rules.set_schedule(SHOP, UUID(int=5), None, None, principal=OWNER, zone=DUBAI),
            ]
            # 06:00 has passed today in Dubai: saved now, today counts as done (it starts on Monday).
            said.append(await rules.set_schedule(SHOP, cid, early, signed(schedule_purpose(cid, early)),
                                                 principal=OWNER, zone=DUBAI))  # fmt: skip
            saved = await shop.get(cid)
            assert saved is not None
            said.append((saved.schedule_time, saved.schedule_days, saved.last_scheduled_on, saved.step_up_at))
            # 18:00 has not: today stays open, so it starts today at 18:00 (the day already done stays done).
            await shop.clear_schedule(cid, step_up_at=NOW)
            said.append(await rules.set_schedule(SHOP, cid, late, signed(schedule_purpose(cid, late)),
                                                 principal=OWNER, zone=DUBAI))  # fmt: skip
            said.append(await rules.set_schedule(SHOP, cid, None, signed(schedule_purpose(cid, None)),
                                                 principal=OWNER, zone=DUBAI))  # fmt: skip
            cleared = await shop.get(cid)
            assert cleared is not None
            said.append((cleared.schedule_time, cleared.schedule_days))
            assert await rules.schedule_options(cid, early) == {"challenge": schedule_purpose(cid, early)}
            assert await shop.move(cid, ChainState.ON, ChainState.REMOVED, by=OWNER.actor, now=NOW)
            said.append(await rules.set_schedule(SHOP, cid, early, signed(schedule_purpose(cid, early)),
                                                 principal=OWNER, zone=DUBAI))  # fmt: skip
            audit = await AuditRows(db.scoped(TENANT)).all_rows()
            said.append([(r.action, r.reason_code) for r in audit if r.action.startswith("chain.schedule")])
            said.append([r.details.get("days") for r in audit if r.action == "chain.schedule_set"])
            without = ChainControl(db, TENANT, passkeys=None, clock=clock)
            said.append(await without.schedule_options(cid, early))
            return said

    said = run(body())
    assert said[:6] == [
        ChainVerdict.NEEDS_PASSKEY,
        ChainVerdict.PASSKEY_FAILED,  # signed for 18:00, sent for 06:00
        ChainVerdict.NOT_ALLOWED,  # a member may not, even signed
        ChainVerdict.BAD_SCHEDULE,  # whole minutes only
        ChainVerdict.BAD_SCHEDULE,  # at least one day
        ChainVerdict.UNKNOWN,
    ]
    assert said[6] == ChainVerdict.DONE
    assert said[7] == (time(6, 0), WEEKDAYS, FRIDAY, NOW)
    assert said[8:10] == [ChainVerdict.DONE, ChainVerdict.DONE]
    assert said[10] == (None, None)
    assert said[11] == ChainVerdict.REMOVED
    actions = said[12]
    assert isinstance(actions, list)
    assert ("chain.schedule_set", "chain.done") in actions
    assert ("chain.schedule_clear", "chain.done") in actions
    assert ("chain.schedule_set", "chain.needs_passkey") in actions
    assert ("chain.schedule_clear", "chain.unknown") in actions
    assert 31 in said[13]  # type: ignore[operator]  # the weekday mask, never the words
    assert said[14] == {}


def test_a_schedule_purpose_names_the_chain_and_the_exact_time_and_days() -> None:
    chain = UUID(int=9)
    six = schedule_purpose(chain, ChainSchedule(time(6, 0), 31))
    assert six.startswith(f"step:chain:schedule:{chain}:")
    assert six != schedule_purpose(chain, ChainSchedule(time(6, 0), 30))
    assert six != schedule_purpose(chain, ChainSchedule(time(6, 1), 31))
    assert six != schedule_purpose(UUID(int=8), ChainSchedule(time(6, 0), 31))
    assert schedule_purpose(chain, None) != six


# ---- the job, with the laptop's real task worker, runner and board (the rig's eva workspace)


class Directory:
    def all(self) -> list[object]:
        return [WORKSPACE]


def schedules(r: Rig, switches: ChainSwitches, asking: object) -> ChainSchedules:
    async def zone() -> ZoneInfo:
        return DUBAI

    async def board() -> WorkBoard:
        return (await switches.runner(None)).work_board()

    return ChainSchedules(
        chains=switches.agent_chains,
        starter=asking.chains,  # type: ignore[attr-defined]
        board=board,
        directory=Directory(),  # type: ignore[arg-type]
        clock=r.clock,
        zone=zone,
    )


def test_a_due_chain_starts_once_as_its_schedule(test_db: ScratchDb, library: RoleLibrary) -> None:
    model = ScriptedModel([SEARCH, answer(), SEARCH, answer()])

    async def use(r: Rig) -> tuple[list[int], list[str], list[tuple[str, str, str]]]:
        first, second = await two_agents(r)
        chain = await chain_of(r, (first, second))
        shop = AgentChains(r.db.scoped(RIG_TENANT, EVA))
        assert await shop.set_schedule(
            chain.chain_id, at=time(0, 0), days=127, done_on=None, step_up_at=r.clock()
        )
        switches = ChainSwitches(r)
        asking = asker(r, model)
        job = schedules(r, switches, asking)
        counts = [await job.tick()]
        await asking.wait()
        counts.append(await job.tick())  # the same local day: not again
        tasks = await AgentTasks(r.db.scoped(RIG_TENANT, EVA)).of_agent(first)
        return counts, [t.asked_by for t in tasks], await chain_audit(r)

    counts, asked_by, audit = rig(test_db, library, use)
    assert counts == [1, 0]
    (by,) = asked_by
    assert by.startswith("system:schedule-")
    assert [a[:2] for a in audit] == [
        ("chain.run", "chain.started"),
        ("chain.step_queued", "chain.step_queued"),
        ("chain.finished", "chain.finished"),
    ]
    assert audit[0][2] == by


def test_a_refused_scheduled_start_says_why_on_the_board_and_waits_for_its_next_day(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> tuple[list[int], list[str], list[tuple[str, str, str]]]:
        first = await r.agent("research")  # never switched on (nor its workspace)
        second = await r.agent("ops")
        chain = await chain_of(r, (first, second))
        shop = AgentChains(r.db.scoped(RIG_TENANT, EVA))
        assert await shop.set_schedule(
            chain.chain_id, at=time(0, 0), days=127, done_on=None, step_up_at=r.clock()
        )
        switches = ChainSwitches(r)
        job = schedules(r, switches, asker(r, ScriptedModel([])))
        counts = [await job.tick(), await job.tick()]
        return counts, await notes(r), await chain_audit(r)

    counts, said, audit = rig(test_db, library, use)
    assert counts == [0, 0]
    skipped = [n for n in said if "did not start on its schedule" in n]
    assert len(skipped) == 1  # not tried again today
    assert skipped[0].startswith("The chain 'Morning news' did not start on its schedule: ")
    assert [a[:2] for a in audit] == [
        ("chain.run", "run.workspace_off"),
        ("chain.schedule_skipped", "run.workspace_off"),
    ]
    assert audit[1][2].startswith("system:schedule-")
