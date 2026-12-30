"""A project set up with one approval, against a real Postgres (migration 0078).

One passkey signs exactly the brief, documents, agents, schedules, cap and the
Board a person saw. Each part then goes through its own control. The project's
own switch comes last, so a setup that stops half way runs nothing, and
approving again finishes it.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg
import pytest

from agentzaaheen.core.policy import Channel
from agentzaaheen.core.policy.agent_schedules import AgentScheduleControl, ScheduleVerdict, WantedSchedule
from agentzaaheen.core.policy.agents import AgentControl, AgentVerdict
from agentzaaheen.core.policy.board_approvals import BoardApprovals, BoardVerdict
from agentzaaheen.core.policy.chains import ChainSchedule
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.policy.project_setup import (
    SetupControl,
    SetupVerdict,
    WantedAgent,
    WantedSetup,
    setup_purpose,
)
from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.scheduler.start_times import Start
from agentzaaheen.core.store import (
    AgentSchedules,
    AuditRows,
    Database,
    ProjectSetup,
    ProjectSetups,
    WorkspaceRow,
)
from tests.fixtures.principals import ADMIN, MEMBER, OWNER, VIEWER
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_agent_chains import CAFE, ROLES, SHOP, TENANT, Clock, Hello, signed
from tests.unit.test_registry_roles import pack
from tools import dashboard_setup
from tools.dashboard_setup import LaptopSetups

DUBAI = ZoneInfo("Asia/Dubai")
FIRST, SECOND = ROLES[0], ROLES[1]
DAILY = WantedSchedule(ChainSchedule(time(20, 0), 127), "Write today's post.", True)
WANTED = WantedSetup(
    "What it is: a corner shop online.",
    ("README.md", "docs/pricing.md"),
    (WantedAgent(FIRST, DAILY), WantedAgent(SECOND, None)),
    2000,
    True,
)


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, CAFE))


class Desk:
    """The setup's rules with every part's real control, and what each part then holds."""

    def __init__(self, db: Database, folder: Path) -> None:
        for role in ROLES:
            if not (folder / role).exists():
                pack(folder, role)
        self.db, self.clock, self.key = db, Clock(), True
        library, hello = load_roles(folder), Hello(self.clock)
        self.agents = AgentControl(db, TENANT, library, self.clock)
        self.schedules = AgentScheduleControl(db, TENANT, passkeys=hello, clock=self.clock)
        self.board = BoardApprovals(db, TENANT, passkeys=hello, key_saved=self._saved, clock=self.clock)
        self.rules = SetupControl(
            db, TENANT, agents=self.agents, schedules=self.schedules, board=self.board,
            role_ids=frozenset(ROLES), passkeys=hello, clock=self.clock,
        )  # fmt: skip

    async def _saved(self) -> bool:
        return self.key

    async def approve(
        self, wanted: WantedSetup, who: Principal = OWNER, *, signs: WantedSetup | None = None
    ) -> SetupVerdict:
        credential = signed(setup_purpose(SHOP, signs or wanted), who)
        return await self.rules.approve(SHOP, wanted, credential, principal=who, zone=DUBAI)


def test_one_signature_sets_everything_up_and_only_in_that_project(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            desk = Desk(db, tmp_path)
            assert await desk.rules.approved(SHOP) is None
            assert await desk.rules.approve(SHOP, WANTED, None, principal=OWNER, zone=DUBAI) is (
                SetupVerdict.NEEDS_PASSKEY
            )
            assert await desk.rules.approved(SHOP) is None  # a prompt keeps nothing
            assert await desk.rules.options(SHOP, WANTED) == {"challenge": setup_purpose(SHOP, WANTED)}

            assert await desk.approve(WANTED) is SetupVerdict.DONE
            kept = await desk.rules.approved(SHOP)
            assert kept is not None
            assert (kept.brief, kept.documents, kept.set_by) == (WANTED.brief, WANTED.documents, OWNER.actor)
            seen = await desk.agents.view(SHOP)
            assert (seen.enabled, seen.cap_minor) == (True, 2000)
            assert {(a.agent.role_id, a.agent.enabled, a.agent.cap_minor) for a in seen.agents} == {
                (FIRST, True, 2000),
                (SECOND, True, 2000),
            }
            (schedule,) = await AgentSchedules(db.scoped(TENANT, SHOP)).scheduled()
            assert (schedule.task, schedule.schedule_time) == (DAILY.task, time(20, 0))
            assert (await desk.board.read(SHOP, OWNER)).settings.on

            # Behind the wall: the other project has nothing.
            assert await desk.rules.approved(CAFE) is None
            assert not (await desk.agents.view(CAFE)).enabled

            # Approved again later, changed: the brief is replaced, agents already there stay.
            desk.clock.now += timedelta(minutes=5)
            again = replace(WANTED, brief="  A bakery. ", documents=(), agents=(WantedAgent(FIRST, None),))
            assert await desk.approve(again) is SetupVerdict.DONE
            changed = await desk.rules.approved(SHOP)
            assert changed is not None
            assert (changed.brief, changed.documents) == ("A bakery.", ())
            assert len((await desk.agents.view(SHOP)).agents) == 2

            rows = await AuditRows(db.scoped(TENANT)).all_rows()
            setups = [r.reason_code for r in rows if r.action == "project.setup"]
            assert setups.count(SetupVerdict.DONE.value) == 2
            assert WANTED.brief not in str(rows)

    run(body())


def test_the_next_project_is_offered_times_clear_of_the_first_ones(
    test_db: ScratchDb, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dashboard_setup, "LAPTOP_TENANT", TENANT)
    shop, cafe = WorkspaceRow(SHOP, "shop", "Shop"), WorkspaceRow(CAFE, "cafe", "Cafe")

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            desk = Desk(db, tmp_path)

            class Switches:
                async def database(self) -> Database:
                    return db

            switches: Any = Switches()
            setups = LaptopSetups(
                switches, load_roles(tmp_path), clock=desk.clock, workspaces=lambda: [shop, cafe]
            )
            assert (await setups.around(cafe)).starts == {}
            assert await desk.approve(WANTED) is SetupVerdict.DONE
            assert (await setups.around(cafe)).starts == {SHOP: [Start(time(20, 0), 127)]}
            # Its agent switched off starts nothing, so its time is free again.
            agent = await desk.agents.agent_of(SHOP, FIRST)
            assert agent is not None
            off = await desk.agents.set_agent(
                SHOP, agent, enabled=False, cap_minor=2000, principal=OWNER,
                channel=Channel.DASHBOARD, step_up_at=None,
            )  # fmt: skip
            assert off is AgentVerdict.DONE
            assert (await setups.around(cafe)).starts == {}

    run(body())


def test_setup_puts_scheduled_results_on_the_boards_list_where_it_was_on_before(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            desk = Desk(db, tmp_path)
            assert await desk.approve(WANTED) is SetupVerdict.DONE
            both_off = {"agent_result": False, "chain_result": False}
            off = await desk.board.change(SHOP, kinds=both_off, credential=None, principal=OWNER)
            assert off is BoardVerdict.SAVED

            desk.clock.now += timedelta(minutes=5)
            assert await desk.approve(WANTED) is SetupVerdict.DONE
            # Only the kind this approval is about: what else the owner took off stays off.
            assert (await desk.board.read(SHOP, OWNER)).settings.kinds_off == ("chain_result",)

    run(body())


@pytest.mark.parametrize(
    "other",
    [
        replace(WANTED, brief="Another brief."),
        replace(WANTED, documents=("README.md",)),
        replace(WANTED, agents=WANTED.agents[:1]),
        replace(WANTED, agents=(WantedAgent(FIRST, replace(DAILY, task="Spam everyone.")), WANTED.agents[1])),
        replace(WANTED, cap_minor=2001),
        replace(WANTED, board=False),
    ],
)
def test_a_signature_for_anything_else_keeps_nothing(
    test_db: ScratchDb, tmp_path: Path, other: WantedSetup
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            desk = Desk(db, tmp_path)
            assert await desk.approve(WANTED, signs=other) is SetupVerdict.PASSKEY_FAILED
            assert await desk.rules.approved(SHOP) is None
            assert (await desk.agents.view(SHOP)).agents == ()

    run(body())


def test_who_may_approve_and_the_board_is_the_owners(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            desk = Desk(db, tmp_path)
            quiet = replace(WANTED, board=False)
            for who in (VIEWER, MEMBER):
                assert await desk.approve(quiet, who) is SetupVerdict.NOT_ALLOWED
            assert await desk.approve(WANTED, ADMIN) is SetupVerdict.NOT_ALLOWED
            assert await desk.rules.approved(SHOP) is None
            assert await desk.approve(quiet, ADMIN) is SetupVerdict.DONE
            assert not (await desk.board.read(SHOP, OWNER)).settings.on

            desk.key = False
            assert not await desk.rules.claude_key()
            assert await desk.approve(WANTED) is SetupVerdict.NO_CLAUDE_KEY
            no_passkeys = SetupControl(
                db, TENANT, agents=desk.agents, schedules=desk.schedules, board=desk.board,
                role_ids=frozenset(ROLES), passkeys=None, clock=desk.clock,
            )  # fmt: skip
            assert await no_passkeys.options(SHOP, quiet) == {}
            assert await no_passkeys.approve(SHOP, quiet, {}, principal=OWNER, zone=DUBAI) is (
                SetupVerdict.NOT_ALLOWED
            )

    run(body())


BAD_TIME = replace(DAILY, when=ChainSchedule(time(20, 0), 0))


@pytest.mark.parametrize(
    ("wrong", "verdict"),
    [
        ({"brief": "  "}, SetupVerdict.BAD_BRIEF),
        ({"brief": "x" * 4001}, SetupVerdict.BAD_BRIEF),
        ({"brief": "The key is " + "ghp_" + "a1B2" * 9}, SetupVerdict.BRIEF_HOLDS_SECRET),
        ({"documents": ("../up.md",)}, SetupVerdict.BAD_DOCUMENTS),
        ({"documents": ("src/app.py",)}, SetupVerdict.BAD_DOCUMENTS),
        ({"documents": ("README.md", "README.md")}, SetupVerdict.BAD_DOCUMENTS),
        ({"documents": tuple(f"{n}.md" for n in range(13))}, SetupVerdict.BAD_DOCUMENTS),
        ({"agents": tuple(WantedAgent(f"r{n}", None) for n in range(41))}, SetupVerdict.BAD_AGENTS),
        ({"agents": (WantedAgent(FIRST, None),) * 2}, SetupVerdict.BAD_AGENTS),
        ({"agents": (WantedAgent("nobody", None),)}, SetupVerdict.BAD_AGENTS),
        ({"agents": (WantedAgent(FIRST, BAD_TIME),)}, SetupVerdict.BAD_SCHEDULE),
        ({"cap_minor": 0}, SetupVerdict.BAD_CAP),
    ],
)
def test_a_setup_that_is_not_usable_is_refused_before_anything_is_kept(
    test_db: ScratchDb, tmp_path: Path, wrong: dict[str, object], verdict: SetupVerdict
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            desk = Desk(db, tmp_path)
            assert await desk.approve(replace(WANTED, **wrong)) is verdict  # type: ignore[arg-type]
            assert await desk.rules.approved(SHOP) is None

    run(body())


def test_a_setup_that_stops_half_way_runs_nothing_and_approving_again_finishes_it(
    test_db: ScratchDb, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            desk = Desk(db, tmp_path)

            async def refused(*_: object, **__: object) -> object:
                return BoardVerdict.CHANGED_MEANWHILE

            async def no_schedule(*_: object, **__: object) -> object:
                return ScheduleVerdict.UNKNOWN_AGENT

            with monkeypatch.context() as broken:
                broken.setattr(desk.board, "change", refused)
                assert await desk.approve(WANTED) is SetupVerdict.PART_DONE
            seen = await desk.agents.view(SHOP)
            assert (len(seen.agents), seen.enabled) == (2, False)  # the project itself is still off
            desk.clock.now += timedelta(minutes=1)
            with monkeypatch.context() as broken:
                broken.setattr(desk.schedules, "save", no_schedule)
                assert await desk.approve(WANTED) is SetupVerdict.PART_DONE
            desk.clock.now += timedelta(minutes=1)
            assert await desk.approve(WANTED) is SetupVerdict.DONE
            assert (await desk.agents.view(SHOP)).enabled

    run(body())


def test_a_signature_gone_stale_changes_no_part(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            desk = Desk(db, tmp_path)
            await desk.agents.give(SHOP, FIRST, principal=OWNER, channel=Channel.DASHBOARD)
            agent = await desk.agents.agent_of(SHOP, FIRST)
            assert agent is not None
            assert await desk.agents.agent_of(SHOP, "nobody") is None
            old = desk.clock() - timedelta(days=1)
            board = await desk.board.change(SHOP, on=True, credential=None, principal=OWNER, signed_at=old)
            assert board is BoardVerdict.NOT_ALLOWED
            assert await desk.schedules.save(
                SHOP, agent, DAILY, None, principal=OWNER, zone=DUBAI, signed_at=old
            ) is ScheduleVerdict.NOT_ALLOWED  # fmt: skip

    run(body())


def test_the_database_holds_a_setup_to_its_shape(test_db: ScratchDb) -> None:
    now = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await ProjectSetups(db.scoped(TENANT, SHOP)).put(ProjectSetup("A shop.", (), "user:x", now, now))
        conn = await connect_as(test_db.app_url, TENANT, SHOP)
        try:
            for change in ("brief = ''", "set_by = 'system:board'", "documents = ARRAY[NULL]::text[]"):
                with pytest.raises(asyncpg.CheckViolationError):
                    await conn.execute(f"UPDATE agentzaaheen.project_setups SET {change}")  # noqa: S608
        finally:
            await conn.close()

    run(body())


def test_the_purpose_names_the_project() -> None:
    assert setup_purpose(SHOP, WANTED) != setup_purpose(CAFE, WANTED)
    assert setup_purpose(SHOP, WANTED).startswith(f"step:project-setup:{SHOP}:")
