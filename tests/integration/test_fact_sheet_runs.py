"""Agents and the Board work from the same fact sheet (1 Jan 2027): real database, runner and gate.

The models are scripted; every project and number is made up.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.llm_gateway import PromptPart
from agentzaaheen.core.llm_gateway.board_review import ReviewRefused, ReviewReply, ReviewSkip
from agentzaaheen.core.policy import Budget
from agentzaaheen.core.policy.fact_sheets import FactSheetControl
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.runner.agent import AgentResult, RunTicket
from agentzaaheen.core.runner.today_facts import BOARD_HEADING, HEADING, NOT_COLLECTED, Collected
from agentzaaheen.core.runner.tool_loop import GIVEN_ONLY, NOTHING_READ
from agentzaaheen.core.sdk.fact_sheet import FactSheet
from agentzaaheen.core.store import (
    AgentChain,
    AgentChains,
    AgentTask,
    AgentTasks,
    ChainLink,
    ChainState,
    NewSheet,
    StoreError,
    StoreErrorCode,
    TaskState,
    WorkspaceRow,
)
from tests.integration.conftest import ScratchDb, add_workspaces, run
from tests.integration.test_agent_mcp_tools import Rig, rig
from tests.integration.test_board_send_back import NEEDS, READY
from tests.integration.test_chain_runs import notes
from tests.integration.test_check_before_work import (
    CARD,
    READ,
    SAID,
    Claude,
    Nights,
    Project,
    nights,
)
from tests.integration.test_dashboard_ask import ME, WORKSPACE
from tests.integration.test_runner import EVA, TENANT, ZAAHEEN
from tests.integration.test_tool_loop import ScriptedModel, findings
from tests.unit.test_connector_reads import github_card
from tests.unit.test_fact_sections import FINE, count, live, sheet
from tests.unit.test_fact_sections import card as fact_card

ANSWER = SAID.format("Seven issues open", "Open issues: 7 (GitHub).")
NUMBER = "4177"


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, EVA, ZAAHEEN))


@pytest.fixture
def library(tmp_path: Path) -> RoleLibrary:
    cards = {
        "coder": ("Coder", "github.read", "| **Fact sheet** | all |\n"),
        "scout": ("Scout", "web.read", ""),
        "mixed": ("Mixed", "web.read, github.read", "| **Fact sheet** | numbers |\n"),
    }
    for name, (title, tools, row) in cards.items():
        folder = tmp_path / name
        folder.mkdir()
        (folder / "ROLE.md").write_text(CARD.format(title=title, tools=tools, needs=row), encoding="utf-8")
        (folder / "authority.md").write_text("# Authority\n\nRead only.\n", encoding="utf-8")
    return load_roles(tmp_path)


class Desk:
    """Hands out a new sheet each time it is asked for one, kept in the real table."""

    def __init__(self, r: Rig) -> None:
        self.control, self.r = FactSheetControl(r.db, TENANT), r
        self.asked: list[bool] = []
        self.given: list[FactSheet] = []
        self.fails: Exception | None = None
        self.none = False
        self.lost = False  # a sheet handed out before can not be read

    async def for_run(self, workspace: WorkspaceRow, *, asked: bool = False) -> FactSheet | None:
        self.asked.append(asked)
        if self.fails is not None:
            raise self.fails
        if self.none:
            return None
        now = self.r.clock()
        cards = [
            fact_card("shop-pay", FINE, metrics=[count("Subscribers", int(NUMBER))], last_success_at=now)
        ]
        made = sheet(cards, {"shop-pay": live(now)}, now=now, day=now.date())
        new = NewSheet(made.id, made.day, now, made.model_dump(mode="json"), None, None)
        await self.control.save(workspace, new)
        await self.control.use(workspace, made.id, at=now, night=not asked)
        self.given.append(made)
        return made

    async def on(self, workspace: WorkspaceRow, sheet_id: UUID) -> FactSheet | None:
        row = None if self.lost else await self.control.get(workspace, sheet_id)
        return None if row is None else FactSheet.model_validate(row.sheet)


async def ready(r: Rig, role: str, model: ScriptedModel, claude: Claude) -> tuple[Nights, Desk]:
    n, desk = await nights(r, role, Project(github_card()), model, claude), Desk(r)
    n.asking._sheets = desk
    reviewer = n.asking.results._reviewer  # type: ignore[union-attr]
    reviewer._sheets = desk.on  # type: ignore[union-attr]
    return n, desk


def board_facts(claude: Claude, n: int) -> str:
    return next(text for text in claude.shown[n] if text.startswith(BOARD_HEADING))


def test_an_agent_and_the_board_read_the_same_sheet_in_every_round(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([READ.format("github.read"), ANSWER] * 2)

    async def use(r: Rig) -> None:
        n, desk = await ready(r, "coder", model, claude := Claude(NEEDS, READY))
        await n.night()
        assert desk.asked == [False]  # once: the second round was given the first one's sheet
        (made,) = desk.given
        tasks = await n.tasks()
        assert [(t.sheet_id, t.sheet_public) for t in tasks] == [(made.id, False)] * 2
        assert tasks[0].sheet_parts == ("changes", "health", "numbers", "connected", "open")
        for talk in (model.seen[0], model.seen[2]):
            assert HEADING in talk[0]["content"]
            assert NUMBER in talk[0]["content"]
        for round_no in (0, 1):
            shown = claude.shown[round_no]
            assert shown[-1].startswith("## The result to review")  # the facts stand before it
            assert NUMBER in board_facts(claude, round_no)
            assert "is ever an approval" in board_facts(claude, round_no)

    rig(test_db, library, use)


@pytest.mark.parametrize("how", ["lost", "custom tool"])
def test_a_round_done_again_stays_closed_when_the_one_before_had_internal_facts(
    test_db: ScratchDb, library: RoleLibrary, how: str
) -> None:
    model = ScriptedModel([READ.format("github.read"), ANSWER] * 2)

    async def use(r: Rig) -> None:
        n, desk = await ready(r, "mixed", model, claude := Claude(NEEDS, READY))
        server = await r.approve()
        first = claude.ask

        async def between(_system: str, parts: Sequence[PromptPart]) -> ReviewReply:
            if not claude.shown:  # the first round was worked: now something changes
                desk.lost = how == "lost"
                if how == "custom tool":
                    await r.give(n.agent, server, "search")
            return await first(_system, parts)

        claude.ask = between  # type: ignore[method-assign]
        await n.night()
        again = model.seen[2][0]["content"]
        assert "<reviewer_notes" in again
        closed = ["web.read"] if how == "lost" else ["mcp.example.search", "web.read"]
        assert f"closed in this run: {', '.join(closed)}." in again
        for tool in closed:
            assert f"- {tool} (" not in again
        assert (NOT_COLLECTED in again) is (how == "lost")
        newest = (await n.tasks())[0]
        assert await AgentTasks(r.db.scoped(TENANT, EVA)).inside(newest.task_id)

    rig(test_db, library, use)


@pytest.mark.parametrize(("role", "shown"), [("coder", False), ("scout", True)])
def test_the_reviewers_words_reach_the_message_board_only_for_a_web_agent(
    test_db: ScratchDb, library: RoleLibrary, role: str, shown: bool
) -> None:
    model = ScriptedModel([READ.format("github.read"), ANSWER] if role == "coder" else [ANSWER] * 4)

    async def use(r: Rig) -> None:
        n, _desk = await ready(r, role, model, Claude(READY))
        await n.night()
        said = [m for m in await notes(r) if m.startswith("Board review of")]
        note = next(m for m in said if "Ready" in m or "Needs changes" in m)
        assert ("It answers the task with sources." in note) is shown
        assert ("under Results on the Proposals tab" in note) is not shown

    rig(test_db, library, use)


def test_a_web_agent_keeps_the_web_and_nobody_sends_it_internal_facts(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SAID.format("Nothing new", "No page was given.")] * 4)

    async def use(r: Rig) -> None:
        n, _desk = await ready(r, "scout", model, claude := Claude(READY))
        await n.night()
        prompt = model.seen[0][0]["content"]
        assert "- web.read (only reads)" in prompt
        assert "About this project's public pages" in prompt
        assert "closed in this run" not in prompt
        assert NUMBER not in prompt + board_facts(claude, 0)
        assert (await n.tasks())[0].sheet_public is True

    rig(test_db, library, use)


class Prober:
    """An agent that only asks the door for the web, whatever it is offered."""

    role_id = "mixed"
    budget = Budget(steps=5, tokens=10_000, seconds=60)
    tools = frozenset({"web.read", "github.read"})

    def __init__(self, sheet: FactSheet | None) -> None:
        self.facts = Collected(sheet)
        self.said: list[tuple[tuple[str, ...], tuple[str, ...], str | None]] = []

    async def run(self, ticket: RunTicket) -> AgentResult:
        door = ticket.door
        assert door is not None
        answer = await door.use("web.read", {"url": "https://example.com/"})
        self.said.append((tuple(t.name for t in door.tools), door.closed, answer.reason))
        return AgentResult()


def test_internal_facts_close_the_web_at_the_gate_whatever_the_card_says(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> None:
        n, desk = await ready(r, "mixed", ScriptedModel([]), Claude())
        tasks = AgentTasks(r.db.scoped(TENANT, EVA))
        runner = await n.switches.runner(None, workspace_tools=n.project.tools())

        async def probe(found: FactSheet | None) -> tuple[tuple[str, ...], tuple[str, ...], str | None]:
            task = AgentTask(uuid4(), n.agent, "Look.", ME, r.clock(), TaskState.QUEUED)
            await tasks.add(task)
            assert await tasks.claim(n.agent, r.clock()) is not None
            work = Prober(found)
            report = await runner.run(EVA, n.agent, work, run_id=task.task_id)
            await tasks.end(task.task_id, TaskState.FINISHED, r.clock(), run_id=report.run_id)
            assert report.closed == work.said[0][1]
            return work.said[0]

        offered, closed, reason = await probe(await desk.for_run(WORKSPACE))
        assert (offered, closed, reason) == (("github.read",), ("web.read",), "gate.split_run_required")
        offered, closed, reason = await probe(None)  # nothing was given, so nothing is closed
        assert (offered, closed) == (("github.read", "web.read"), ())
        assert reason != "gate.split_run_required"

    rig(test_db, library, use)


def test_an_agent_told_of_a_closed_tool_is_not_told_that_it_can_be_used(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([READ.format("github.read"), ANSWER])

    async def use(r: Rig) -> None:
        n, _desk = await ready(r, "mixed", model, claude := Claude(READY))
        await n.night()
        prompt = model.seen[0][0]["content"]
        assert "these tools are closed in this run: web.read." in prompt
        assert "- web.read" not in prompt
        assert "(web.read)" not in prompt + "".join(claude.shown[0])

    rig(test_db, library, use)


def test_a_custom_tool_a_person_gave_still_works(test_db: ScratchDb, library: RoleLibrary) -> None:
    model = ScriptedModel([READ.format("github.read"), ANSWER])

    async def use(r: Rig) -> None:
        n, _desk = await ready(r, "scout", model, Claude(READY))
        await r.give(n.agent, await r.approve(), "search")
        await n.night()
        prompt = model.seen[0][0]["content"]
        assert "- mcp.example.search" in prompt
        assert NUMBER not in prompt

    rig(test_db, library, use)


@pytest.mark.parametrize("how", ["none", "database", "bug"])
def test_without_a_sheet_the_run_goes_on_and_both_are_told(
    test_db: ScratchDb, library: RoleLibrary, how: str
) -> None:
    model = ScriptedModel([READ.format("github.read"), ANSWER])

    async def use(r: Rig) -> None:
        n, desk = await ready(r, "coder", model, claude := Claude(READY))
        desk.none = how == "none"
        desk.fails = {"database": StoreError(StoreErrorCode.UNAVAILABLE, "down"), "bug": KeyError("x")}.get(
            how
        )
        await n.night()
        (task,) = await n.tasks()
        assert (task.outcome, task.sheet_id, task.sheet_public) == ("ok", None, None)
        assert NOT_COLLECTED in model.seen[0][0]["content"]
        assert "No fact sheet can be shown" in board_facts(claude, 0)

    rig(test_db, library, use)


def test_a_persons_task_gets_the_newest_sheet_and_never_fixes_the_nights(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([READ.format("github.read"), ANSWER])

    async def use(r: Rig) -> None:
        n, desk = await ready(r, "coder", model, Claude())
        await n.asking.ask(WORKSPACE, n.agent, "What is open?", actor=ME)
        await n.asking.wait()
        assert desk.asked == [True]
        assert await desk.control.last_night(WORKSPACE) is None
        assert (await n.tasks())[0].sheet_id == desk.given[0].id

    rig(test_db, library, use)


def test_a_name_in_the_facts_never_costs_a_result_its_review(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    class Strict(Claude):
        async def ask(self, system: str, parts: object) -> ReviewReply:
            if any(p.text.startswith(BOARD_HEADING) for p in parts):  # type: ignore[attr-defined]
                raise ReviewRefused(ReviewSkip.CUSTOMER_DATA)
            return await super().ask(system, parts)  # type: ignore[arg-type]

    model = ScriptedModel([READ.format("github.read"), ANSWER])

    async def use(r: Rig) -> None:
        n, _desk = await ready(r, "coder", model, claude := Strict(READY))
        await n.night()
        assert len(claude.shown) == 1

    rig(test_db, library, use)


def test_a_task_keeps_one_sheet_of_its_own_workspace_while_it_runs(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> None:
        n, desk = await ready(r, "coder", ScriptedModel([]), Claude())
        tasks = AgentTasks(r.db.scoped(TENANT, EVA))
        task = AgentTask(uuid4(), n.agent, "Look.", ME, r.clock(), TaskState.QUEUED)
        await tasks.add(task)
        first = await desk.for_run(WORKSPACE)
        r.clock.now += timedelta(hours=1)
        second = await desk.for_run(WORKSPACE)
        foreign = await desk.for_run(WorkspaceRow(workspace_id=ZAAHEEN, slug="other", name="Other"))
        assert first is not None
        assert second is not None
        assert foreign is not None
        assert not await tasks.give_sheet(task.task_id, first.id, public=False)  # not running yet
        await tasks.claim(n.agent, r.clock())
        for wrong in (foreign.id, uuid4()):
            with pytest.raises(StoreError):
                await tasks.give_sheet(task.task_id, wrong, public=False)
        assert not await tasks.inside(task.task_id)
        assert await tasks.give_sheet(task.task_id, first.id, public=False, parts=["health"])
        assert await tasks.inside(task.task_id)
        assert not await tasks.give_sheet(task.task_id, second.id, public=True)
        kept = await tasks.get(task.task_id)
        assert kept is not None
        assert (kept.sheet_id, kept.sheet_public, kept.sheet_parts) == (first.id, False, ("health",))
        assert await tasks.work_sheet(task.task_id) == (True, None)
        assert await tasks.work_sheet(uuid4()) == (False, None)
        with pytest.raises(StoreError):
            async with r.db.scoped(TENANT, EVA).connection() as conn:
                await conn.execute("UPDATE agentzaaheen.agent_tasks SET sheet_public = true")

    rig(test_db, library, use)


def test_an_answer_from_the_facts_alone_says_so_and_not_that_nothing_was_checked(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    """A person's task of 1 Jan 2027: true numbers from the sheet, under a note that none was checked."""
    said = SAID.format("Subscribers", f"Subscribers: {NUMBER} (facts, {{day}}).")

    async def use(r: Rig) -> None:
        day = r.clock().date().isoformat()
        model = ScriptedModel([said.replace("{day}", day)])
        n, _desk = await ready(r, "coder", model, Claude())
        await n.asking.ask(WORKSPACE, n.agent, "How many subscribers?", actor=ME)
        await n.asking.wait()
        (found,) = await findings(r)
        assert GIVEN_ONLY.format(day=day) in found["body"]
        assert NOTHING_READ not in found["body"]
        assert "rests on no source" not in found["body"]
        assert f"only on the facts code collected on {day}" in found["body"]

    rig(test_db, library, use)


def test_all_steps_of_a_chain_run_are_given_its_first_sheet(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> None:
        n, desk = await ready(r, "coder", ScriptedModel([]), Claude())
        second = await r.agent("scout", switched_on=True)
        scope = r.db.scoped(TENANT, EVA)
        chain = AgentChain(uuid4(), "Two steps", "Look.", (n.agent, second), ChainState.ON, ME, r.clock(), ME,
                           r.clock(), r.clock())  # fmt: skip
        await AgentChains(scope).add(chain)
        tasks, run_id = AgentTasks(scope), uuid4()
        first = AgentTask(uuid4(), n.agent, "Look.", ME, r.clock(), TaskState.QUEUED,
                          chain=ChainLink(chain.chain_id, run_id, 0))  # fmt: skip
        assert await tasks.add_step(first)
        await tasks.claim(n.agent, r.clock())
        made = await desk.for_run(WORKSPACE, asked=True)
        assert made is not None
        assert await tasks.give_sheet(first.task_id, made.id, public=False)
        await tasks.end(first.task_id, TaskState.FINISHED, r.clock())
        step = ChainLink(chain.chain_id, run_id, 1, first.task_id)
        by = f"system:chain-{chain.chain_id}"
        then = AgentTask(uuid4(), second, "Look.", by, r.clock(), TaskState.QUEUED, chain=step)
        assert await tasks.add_step(then)
        assert await tasks.work_sheet(then.task_id) == (True, made.id)  # a person started the chain

    rig(test_db, library, use)
