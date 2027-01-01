"""An agent's scheduled task is checked against what its project has before it is worked (31 Dec 2026).

Real database, runner and gate; the models are scripted and every project, card and number is made up. Three
set-ups: everything connected, nothing connected, and connected but failing or paused.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.api.connector_reads import CONNECTOR_TOOLS, ConnectorReads
from agentzaaheen.core.api.payment_reads import REVENUE_TOOLS, PaymentReads
from agentzaaheen.core.api.views import Card
from agentzaaheen.core.llm_gateway import ChatModel, FixedNames, PromptPart
from agentzaaheen.core.llm_gateway.board_review import ReviewReply
from agentzaaheen.core.policy import AuditDraft, Ledger, RunTools
from agentzaaheen.core.policy.data_sources import NOT_CONNECTED
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.runner import Runner, WorkspaceTools
from agentzaaheen.core.runner.board_decide import BoardDecider
from agentzaaheen.core.runner.brief import ProjectBrief
from agentzaaheen.core.runner.chain_review import BoardReviewer
from agentzaaheen.core.runner.tool_loop import NOTHING_READ, ToolLoopWork
from agentzaaheen.core.runner.work_posts import NotePosted, NoteVerdict, WorkBoard, WorkNote, WorkStep
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.store import (
    TASK_NOT_CONNECTED,
    AgentSchedule,
    AgentTask,
    AgentTasks,
    AuditRows,
    ResultDecision,
    StoreError,
    StoreErrorCode,
    TaskState,
    WorkspaceRow,
)
from agentzaaheen.core.store.board_settings import BoardChange, BoardSettings, BoardSettingsRows
from tests.fixtures.later_rounds import in_round
from tests.fixtures.principals import OWNER
from tests.integration.conftest import ScratchDb, add_workspaces, run
from tests.integration.test_agent_mcp_tools import NAMES, Rig, rig
from tests.integration.test_board_loop import LoopSwitches
from tests.integration.test_board_send_back import MODEL, NEEDS, READY
from tests.integration.test_chain_runs import notes
from tests.integration.test_dashboard_ask import ME, WORKSPACE
from tests.integration.test_policy_ledger import draft
from tests.integration.test_runner import EVA, TENANT, ZAAHEEN
from tests.integration.test_tool_loop import ScriptedModel, findings
from tests.unit.test_connector_reads import Cards, github_card
from tests.unit.test_data_sources import paused_backend
from tests.unit.test_payment_reads import card, unread_card
from tools import dashboard
from tools.dashboard_ask import LaptopAsk
from tools.dashboard_web import web_runs, web_tools

CARD = """# {title}

| | |
|---|---|
| **Held by** | AI agent |
| **Model** | Local open-source model |
| **Highest permission** | Read |
| **Tools** | {tools} |
{needs}
## Mission
Know the numbers.
"""
TOOLS = "revenue.read, supabase.read, github.read"
OPEN_WRONG = '```tool\nname: web.read\nargs: {"address": "x"}\n```'
OPEN_FORBIDDEN = '```tool\nname: web.read\nargs: {"url": "https://127.0.0.1/"}\n```'
READ = "```tool\nname: {}\nargs: {{}}\n```"
SAID = "```answer\ntitle: {}\nsources: none\n{}\n```"
GAP = SAID.format(
    "No revenue numbers here", "No payment service is connected, so there is no revenue to report."
)
HELD = SAID.format("Revenue held", "MRR is USD 100.00 (Stripe).")
BRIEF = "Teapot keeps recipes on your own phone."  # what the owner approved about the project
TASK = "Report revenue and usage trends."


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, EVA, ZAAHEEN))


@pytest.fixture
def library(tmp_path: Path) -> RoleLibrary:
    cards = {
        "money": ("Money", "revenue.read", "| **Needs one of** | revenue.read |\n"),
        "trends": ("Trends", TOOLS, f"| **Needs one of** | {TOOLS} |\n"),
        "scout": ("Scout", "web.search, web.read", "| **Needs one of** | web.search |\n"),
        "plain": ("Plain", "revenue.read", ""),  # a card from before the row, or a customer's own
    }
    for name, (title, tools, needs) in cards.items():
        folder = tmp_path / name
        folder.mkdir()
        text = CARD.format(title=title, tools=tools, needs=needs)
        (folder / "ROLE.md").write_text(text, encoding="utf-8")
        (folder / "authority.md").write_text("# Authority\n\nRead only.\n", encoding="utf-8")
    return load_roles(tmp_path)


class Project:
    """What one made-up project has connected; a test changes it between two nights."""

    def __init__(self, *cards: Card, statuses: Mapping[str, str] | None = None) -> None:
        self.cards = cards
        self.statuses = dict(statuses or {})
        self.down = False
        self.fails: set[str] = set()  # the tools whose source stops answering once the run is going

    async def standing(self, _workspace: WorkspaceRow) -> Mapping[str, str]:
        if self.down:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return self.statuses

    def tools(self) -> WorkspaceTools:
        def now() -> Any:
            return Cards("eva", *self.cards)

        def mine(wid: UUID) -> WorkspaceRow | None:
            return WORKSPACE if wid == EVA else None

        connectors = ConnectorReads(now, mine, statuses=self.standing)
        payments = PaymentReads(now, mine, statuses=self.standing)
        both = dashboard._workspace_tools(connectors.tools_for, payments.tools_for)

        async def fails(_args: object, _target: object) -> str:
            raise SourceError(SourceErrorCode.UNAVAILABLE, "down")

        async def tools_for(workspace_id: UUID) -> RunTools:
            found = await both(workspace_id)
            return replace(found, runs={**found.runs, **dict.fromkeys(self.fails, fails)})

        return tools_for


class Claude:
    """The reviewer: keeps what it was shown."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.shown: list[list[str]] = []  # each time, without the project's name
        self.names: list[str] = []

    async def ask(self, _system: str, parts: Sequence[PromptPart]) -> ReviewReply:
        texts = [p.text for p in parts]
        self.names = [t for t in texts if t.startswith("## The project's name")]
        self.shown.append([t for t in texts if t not in self.names])
        return ReviewReply(in_round(self.answers.pop(0), parts), MODEL, 2_000)

    async def write(self, _system: str, _parts: Sequence[PromptPart]) -> ReviewReply:  # pragma: no cover
        raise AssertionError("the Board never had to finish it")


class Laptop(LoopSwitches):
    async def runner(
        self, model: ChatModel | None, *, workspace_tools: WorkspaceTools | None = None
    ) -> Runner:
        r = self._r
        tools = {**CONNECTOR_TOOLS, **REVENUE_TOOLS, **web_tools(search=False)}
        return Runner(
            r.db, TENANT, self.control, tools, r.clock,
            model=model, tool_runs=web_runs(),
            names=FixedNames(NAMES), mcp_tools=r.tools, workspace_tools=workspace_tools,
        )  # fmt: skip


class Nights:
    """One agent, its schedule, and what each night left behind."""

    def __init__(self, r: Rig, agent: UUID, project: Project, model: ScriptedModel, claude: Claude) -> None:
        self.r, self.agent, self.project, self.model, self.claude = r, agent, project, model, claude
        self.phone: list[tuple[str, str]] = []
        self.task = TASK
        self.brief: str | ProjectBrief = ""  # what the project is, as its owner approved it
        self.switches = Laptop(r)

        async def told(title: str, message: str) -> None:
            self.phone.append((title, message))

        async def reviewer_model() -> Claude:
            return claude

        reviewer = BoardReviewer(
            self.switches, reviewer_model, rules={"ROLE.md": "# Board Reviewer"}, clock=r.clock,
            board=BoardDecider(self.switches, clock=r.clock),
        )  # fmt: skip
        self.asking = LaptopAsk(
            self.switches, model, r.library, clock=r.clock, chains=self.switches, reviewer=reviewer,
            agent_reviewer=reviewer, workspace_tools=project.tools(), phone=told,
            briefs=lambda _slug: self.brief if isinstance(self.brief, str) else "",
            approved_brief=self._approved,
        )  # fmt: skip

    async def _approved(self, _workspace: WorkspaceRow) -> ProjectBrief | None:
        return self.brief if isinstance(self.brief, ProjectBrief) else None

    async def night(self) -> str:
        """Its schedule wakes it once, and whatever comes of that is done."""
        self.r.clock.now += timedelta(minutes=5)
        now = self.r.clock()
        schedule = AgentSchedule(self.agent, self.task, time(1, 0), 127, True, OWNER.actor, now, now)
        board = (await self.switches.runner(None)).work_board()
        asked = await self.asking.start_scheduled(WORKSPACE, schedule, board)
        await self.asking.wait()
        return asked.verdict

    async def tasks(self) -> list[AgentTask]:
        """Its tasks, the newest first."""
        return [v.task for v in await self.asking.tasks(WORKSPACE, self.agent)]


async def nights(r: Rig, role: str, project: Project, model: ScriptedModel, claude: Claude) -> Nights:
    agent = await r.agent(role, switched_on=True)
    now = r.clock()
    change = BoardChange(True, 25, (), OWNER.actor, now, step_up_at=now)
    rows = BoardSettingsRows(r.db.scoped(TENANT, EVA))
    assert await rows.change(change, before=BoardSettings(), audit=Ledger(r.db, TENANT).chained(draft(0)))
    return Nights(r, agent, project, model, claude)


# ---- nothing connected


def test_with_nothing_to_work_on_no_model_runs_it_is_said_once_and_it_goes_on_when_connected(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel(
        [READ.format("revenue.read"), SAID.format("Revenue held", "MRR is USD 100.00 (Stripe).")]
    )

    async def use(r: Rig) -> None:
        project = Project(github_card())
        n = await nights(r, "money", project, model, claude := Claude(READY))
        assert await n.night() == "ask.started"
        (task,) = await n.tasks()
        assert (task.state, task.outcome, task.code, task.run_id) == (
            TaskState.FINISHED, TASK_NOT_CONNECTED, "task.not_connected.payments", None,
        )  # fmt: skip
        said = [m for m in await notes(r) if "Connect a payment service and I can do this." in m]
        assert len(said) == 1
        assert n.phone == [("Money needs something connected", "In Eva. Open Agent Zaaheen to read it.")]
        assert len(await n.asking.unseen([WORKSPACE])) == 1  # the bell keeps it until it is read

        for _ in range(3):  # nothing changed: no task, no note, no phone, no bell
            assert await n.night() == NOT_CONNECTED
        assert [t.task_id for t in await n.tasks()] == [task.task_id]  # still the newest on its page
        assert len(await notes(r)) == 1
        assert len(n.phone) == 1
        assert (model.seen, claude.shown) == ([], [])  # neither model was ever asked
        audit = await AuditRows(r.db.scoped(TENANT)).all_rows()
        skipped = [a.reason_code for a in audit if a.action == "agent.schedule_skipped"]
        assert skipped == [NOT_CONNECTED] * 4  # every night is on the record

        project.cards = (github_card(), card("stripe"))  # connected: the next night works by itself
        assert await n.night() == "ask.started"
        newest = (await n.tasks())[0]
        assert (newest.state, newest.outcome) == (TaskState.FINISHED, "ok")
        assert len(model.seen) == 2
        assert len(claude.shown) == 1

        project.cards = (github_card(),)  # taken away again is a change: said once more
        assert await n.night() == "ask.started"
        assert await n.night() == NOT_CONNECTED
        assert len([m for m in await notes(r) if "Connect a payment service" in m]) == 2

    rig(test_db, library, use)


def test_a_task_a_person_gave_always_runs_and_leaves_the_note_said(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([READ.format("revenue.read"), GAP])

    async def use(r: Rig) -> None:
        n = await nights(r, "money", Project(), model, claude := Claude())
        await n.night()
        r.clock.now += timedelta(minutes=5)
        assert (await n.asking.ask(WORKSPACE, n.agent, TASK, actor=ME)).verdict == "ask.started"
        await n.asking.wait()
        newest = (await n.tasks())[0]
        assert (newest.asked_by, newest.state, newest.outcome) == (ME, TaskState.FINISHED, "ok")
        assert "(revenue.read): NOT SET UP in this app for this project" in model.seen[0][0]["content"]
        assert await n.night() == NOT_CONNECTED  # a person's task in between does not make it say it again
        assert claude.shown == []

    rig(test_db, library, use)


def test_a_card_that_names_no_need_runs_as_before_and_an_honest_gap_is_accepted(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    """The agents that keep their old frozen card: they run, know the gap, and the Board knows it too."""
    model = ScriptedModel([READ.format("revenue.read"), GAP] * 2)

    async def use(r: Rig) -> None:
        n = await nights(r, "plain", Project(), model, claude := Claude(READY))
        assert await n.night() == "ask.started"
        (shown,) = claude.shown
        assert "(revenue.read): NOT SET UP in this app for this project" in shown[1]
        assert "NOT connected, so nothing new comes in from them: " in shown[1]  # by name, too
        assert "<chain_result" not in shown[1]
        review = await _review(n)
        assert (review.verdict.value, review.decision) == ("ready", ResultDecision.ACCEPTED)
        await n.night()  # the same again is not news: not saved, not reviewed, not paid for
        assert len(claude.shown) == 1

    rig(test_db, library, use)


def test_a_custom_tool_a_person_gave_may_hold_the_numbers_so_it_runs(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([READ.format("revenue.read"), GAP])

    async def use(r: Rig) -> None:
        n = await nights(r, "money", Project(), model, Claude(READY))
        await r.give(n.agent, await r.approve(), "search")
        await n.night()
        assert (await n.tasks())[0].outcome == "ok"
        assert "tools of a custom server" in model.seen[0][0]["content"]

    rig(test_db, library, use)


# ---- connected, but failing or paused


@pytest.mark.parametrize(
    ("cards", "statuses"),
    [((unread_card("stripe"),), {}), ((), {"stripe": "failing"}), ((), {"paddle": "live"})],
)
def test_a_connected_source_that_gives_nothing_is_news_so_the_agent_runs(
    test_db: ScratchDb, library: RoleLibrary, cards: tuple[Card, ...], statuses: dict[str, str]
) -> None:
    news = SAID.format("Revenue cannot be read", "The payment service is connected but could not be read.")
    model = ScriptedModel([READ.format("revenue.read"), news])

    async def use(r: Rig) -> None:
        n = await nights(r, "money", Project(*cards, statuses=statuses), model, claude := Claude(READY))
        assert await n.night() == "ask.started"
        assert (await n.tasks())[0].outcome == "ok"
        for words in (model.seen[0][0]["content"], claude.shown[0][1]):
            assert "(revenue.read): CONNECTED, BUT IT GIVES NOTHING NOW" in words
            assert "NOT SET UP" not in words

    rig(test_db, library, use)


def test_what_could_not_be_checked_never_stops_a_task(test_db: ScratchDb, library: RoleLibrary) -> None:
    model = ScriptedModel([READ.format("revenue.read"), GAP])

    async def use(r: Rig) -> None:
        project = Project()
        n = await nights(r, "money", project, model, Claude(READY))
        assert await n.night() == "ask.started"  # said once
        project.down = True
        assert await n.night() == "ask.started"  # not known is not "still missing": it works
        assert (await n.tasks())[0].outcome == "ok"
        assert "could not be checked" in model.seen[0][0]["content"]

    rig(test_db, library, use)


def test_with_part_of_it_missing_it_runs_and_a_result_sent_back_reads_the_same_facts(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    short = SAID.format("Seven issues open", "Open issues: 7 (GitHub). No payment service is connected.")
    whole = SAID.format(
        "Seven issues open, backend paused",
        "Open issues: 7 (GitHub). The backend is paused, so its usage is not known (Supabase). "
        "No payment service is connected.",
    )
    turn = [READ.format("github.read"), READ.format("supabase.read")]
    model = ScriptedModel([*turn, short, *turn, whole])

    async def use(r: Rig) -> None:
        project = Project(github_card(), paused_backend())
        n = await nights(r, "trends", project, model, claude := Claude(NEEDS, READY))
        await n.night()
        first, again = model.seen[0][0]["content"], model.seen[3][0]["content"]
        facts = [line for line in claude.shown[0][1].splitlines() if ".read): " in line]
        assert len(facts) == 3
        for line in facts:
            assert line in first
            assert line in again
        assert claude.shown[0][1] == claude.shown[1][1]
        assert "(github.read): can be read" in first
        assert "(revenue.read): NOT SET UP" in first
        assert "(supabase.read): CONNECTED, AND IT IS PAUSED" in first
        assert "<reviewer_notes" in again
        review = await _review(n)
        assert (review.round, review.decision) == (2, ResultDecision.ACCEPTED)

    rig(test_db, library, use)


# ---- everything connected


def test_with_everything_connected_the_facts_say_so_and_nothing_else_changes(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel(
        [READ.format("revenue.read"), SAID.format("Revenue held", "MRR is USD 100.00 (Stripe).")]
    )

    async def use(r: Rig) -> None:
        project = Project(github_card(), card("stripe"), card("supabase", title="Backend"))
        n = await nights(r, "trends", project, model, claude := Claude(READY))
        await n.night()
        for words in (model.seen[0][0]["content"], claude.shown[0][1]):
            assert words.count("): can be read.") == 3
            assert "NOT SET UP" not in words
        assert (await _review(n)).decision is ResultDecision.ACCEPTED

    rig(test_db, library, use)


# ---- what an independent review found


def test_a_note_that_was_not_kept_is_said_again_the_next_night(
    test_db: ScratchDb, library: RoleLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = WorkBoard.post

    async def lost(*_args: Any) -> NotePosted:
        return NotePosted(NoteVerdict.NOT_SAVED)

    async def use(r: Rig) -> None:
        n = await nights(r, "money", Project(), ScriptedModel([]), Claude())
        monkeypatch.setattr(WorkBoard, "post", lost)
        assert await n.night() == "ask.started"
        (task,) = await n.tasks()
        assert (task.outcome, task.code) == (TASK_NOT_CONNECTED, "task.not_connected.payments.unsaid")
        monkeypatch.setattr(WorkBoard, "post", kept)
        assert await n.night() == "ask.started"  # it does not go quiet: nobody was told yet
        assert len([m for m in await notes(r) if "Connect a payment service" in m]) == 1
        assert await n.night() == NOT_CONNECTED
        assert len(n.phone) == 1  # the first night's: the note was new, the news was not

    rig(test_db, library, use)


def test_a_note_that_can_never_be_kept_alerts_once_and_rings_no_bell_after_that(
    test_db: ScratchDb, library: RoleLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def lost(*_args: Any) -> NotePosted:
        return NotePosted(NoteVerdict.HELD_BACK)

    async def use(r: Rig) -> None:
        n = await nights(r, "money", Project(), ScriptedModel([]), Claude())
        monkeypatch.setattr(WorkBoard, "post", lost)
        for _ in range(3):
            assert await n.night() == "ask.started"
        assert len(n.phone) == 1
        assert len(await n.asking.unseen([WORKSPACE])) == 1  # the first one, until it is read

    rig(test_db, library, use)


def test_a_passing_database_fault_after_the_note_says_nothing_twice_and_nothing_wrong(
    test_db: ScratchDb, library: RoleLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    end, faults = AgentTasks.end, [1]

    async def once(self: AgentTasks, *args: Any, **kw: Any) -> None:
        if faults:
            faults.pop()
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        await end(self, *args, **kw)

    async def use(r: Rig) -> None:
        n = await nights(r, "money", Project(), ScriptedModel([]), Claude())
        record = n.switches.record

        async def unrecorded(entry: AuditDraft) -> None:
            if entry.action == "agent.schedule_skipped":
                raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
            await record(entry)

        monkeypatch.setattr(AgentTasks, "end", once)
        monkeypatch.setattr(n.switches, "record", unrecorded)
        await n.night()
        (task,) = await n.tasks()
        assert (task.state, task.code) == (TaskState.FINISHED, "task.not_connected.payments")
        (note,) = await notes(r)  # one note, and none that says it is blocked
        assert "Connect a payment service" in note
        assert len(n.phone) == 1

    rig(test_db, library, use)


def test_the_same_note_posted_again_changes_nothing(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> None:
        n = await nights(r, "money", Project(), ScriptedModel([]), Claude())
        board = (await n.switches.runner(None)).work_board()
        note = WorkNote(uuid4(), n.agent, WorkStep.NOT_CONNECTED, "Connect it.", once=True)
        first, again = [await board.post("eva", EVA, note) for _ in range(2)]
        assert first.message_id is not None
        assert first == again
        assert await notes(r) == ["Connect it."]

    rig(test_db, library, use)


@pytest.mark.parametrize(
    ("task", "brief", "runs"),
    [
        ("Look around.", "", False),
        ("Read https://a.example/news and report.", "", True),
        ("Look around.", "Teapot lives at https://teapot.example.", True),
        ("Look around.", ProjectBrief("Teapot.", planned=("Maps at https://teapot.example",)), False),
    ],
)
def test_research_without_a_search_runs_when_the_task_or_the_brief_gives_an_address(
    test_db: ScratchDb, library: RoleLibrary, task: str, brief: str | ProjectBrief, runs: bool
) -> None:
    async def use(r: Rig) -> None:
        n = await nights(r, "scout", Project(), ScriptedModel([GAP, GAP]), Claude(NEEDS))
        n.brief, n.task = brief, task
        await n.night()
        (kept,) = [t for t in await n.tasks() if t.again is None]
        assert (kept.outcome != TASK_NOT_CONNECTED) is runs
        assert (await n.night() == NOT_CONNECTED) is not runs

    rig(test_db, library, use)


def test_a_refused_call_is_on_the_record_and_is_no_outage(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> None:
        agent = await r.agent("scout", switched_on=True)
        runner = await Laptop(r).runner(ScriptedModel([OPEN_FORBIDDEN, GAP]))
        await runner.run(EVA, agent, ToolLoopWork("scout", "Look."))
        (found,) = await findings(r)
        assert "tool_no_outage:web.read" in str(found["evidence"])
        assert "outage, for a time" not in found["body"]

    rig(test_db, library, use)


def test_a_wrongly_written_call_used_no_tool_and_none_failed(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> None:
        agent = await r.agent("scout", switched_on=True)
        runner = await Laptop(r).runner(ScriptedModel([OPEN_WRONG, GAP]))
        await runner.run(EVA, agent, ToolLoopWork("scout", "Look."))
        (found,) = await findings(r)
        assert "web.read" not in str(found["evidence"])
        assert NOTHING_READ in found["body"]
        assert "outage, for a time" not in found["body"]

    rig(test_db, library, use)


def test_a_source_that_fails_in_the_run_is_shown_to_the_reviewer_in_every_round(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    down = SAID.format("The backend could not be read", "The backend did not answer when I read it.")
    model = ScriptedModel([READ.format("supabase.read"), down, READ.format("supabase.read"), down])

    async def use(r: Rig) -> None:
        project = Project(github_card(), card("stripe"), card("supabase", title="Backend"))
        project.fails = {"supabase.read"}
        n = await nights(r, "trends", project, model, claude := Claude(NEEDS, READY))
        await n.night()
        assert len(claude.shown) == 2
        for shown in claude.shown:
            assert "(supabase.read): can be read" in shown[1]  # so it was, before the run
            assert "had an outage and did not answer: supabase.read (source.unavailable)" in shown[1]
        found = await findings(r)
        assert "(In this run supabase.read had an outage, for a time or for a part.)" in found[0]["body"]
        assert (await _review(n)).decision is ResultDecision.ACCEPTED

    rig(test_db, library, use)


def test_an_agent_with_no_tool_that_can_answer_may_say_so_without_calling_one(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([GAP])

    async def use(r: Rig) -> None:
        n = await nights(r, "plain", Project(), model, claude := Claude(READY))
        await n.night()
        assert len(model.seen) == 1  # never sent back to use a tool that has nothing
        assert "call none of them" in model.seen[0][0]["content"]
        assert "Not one of its tools has anything to answer from" in claude.shown[0][2]
        assert (await _review(n)).decision is ResultDecision.ACCEPTED

    rig(test_db, library, use)


def test_the_reviewer_reads_the_brief_the_agent_read_in_every_round(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([READ.format("revenue.read"), HELD, READ.format("revenue.read"), HELD])

    async def use(r: Rig) -> None:
        n = await nights(r, "money", Project(card("stripe")), model, claude := Claude(NEEDS, READY))
        n.brief = BRIEF
        await n.night()
        assert len(claude.shown) == 2
        block = f"<project_brief>\n{BRIEF}\n</project_brief>"
        assert all(block in shown[1] for shown in claude.shown)
        assert '"Eva"' in claude.names[0]  # and its name, as the agent has it
        assert block in model.seen[0][0]["content"]

    rig(test_db, library, use)


async def _review(n: Nights) -> Any:
    first = [t for t in await n.tasks() if t.again is None][-1]
    rounds = await (await n.switches.chain_reviews(EVA)).rounds([first.task_id])
    return rounds[first.task_id][0]
