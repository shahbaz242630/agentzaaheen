"""The Board sends a chain result back for fixes, against a real Postgres (migration 0075, ADR-051 slice 2).

The database's own rules on rounds, sending back as one change (the decision and the new task, or neither),
one run counted as one result everywhere, and a whole run on the laptop: sent back, done again from the
reviewer's points as an untrusted run, reviewed again. All names and data are made up.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.llm_gateway import FixedNames, PromptPart
from agentzaaheen.core.llm_gateway.board_review import ReviewReply
from agentzaaheen.core.llm_gateway.cloud_check import KnownNames
from agentzaaheen.core.policy import AuditDraft, Ledger
from agentzaaheen.core.policy.chain_results import ChainResults, ResultVerdict
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.runner.board_decide import BoardDecider
from agentzaaheen.core.runner.chain_review import BoardReviewer
from agentzaaheen.core.runner.chains import FIX_STOPPED
from agentzaaheen.core.store import (
    MIGRATIONS,
    AgentChains,
    AgentTask,
    AgentTasks,
    AuditRows,
    BoardFixes,
    ChainLink,
    ChainReview,
    ChainReviews,
    Database,
    ResultDecision,
    ReviewVerdict,
    SendBack,
    StoreError,
    TaskState,
    migrate,
)
from agentzaaheen.core.store.board_settings import BOARD_ACTOR, BoardChange, BoardSettings, BoardSettingsRows
from agentzaaheen.core.store.lesson_work import LessonWork
from agentzaaheen.core.store.switches import EngagedSwitch
from tests.fixtures.later_rounds import in_round
from tests.fixtures.principals import OWNER
from tests.integration.conftest import OWNER as DB_OWNER
from tests.integration.conftest import (
    ScratchDb,
    add_workspaces,
    connect_as,
    drop_database,
    empty_database,
    open_db,
    run,
)
from tests.integration.test_agent_chains import CAFE, NOW, SHOP, TENANT, _agents, _chain, _step
from tests.integration.test_agent_mcp_tools import Rig, rig
from tests.integration.test_chain_runs import ChainSwitches, chain_of, notes, two_agents
from tests.integration.test_dashboard_ask import ME, WORKSPACE, library
from tests.integration.test_policy_ledger import draft
from tests.integration.test_runner import EVA, ZAAHEEN
from tests.integration.test_runner import TENANT as RIG_TENANT
from tests.integration.test_tool_loop import SEARCH, ScriptedModel, answer
from tools.dashboard_ask import LaptopAsk

__all__ = ["library"]  # the role library fixture, shared with the ask's tests

MODEL = "claude-sonnet-5-5"
POINTS = ("Cite the second page.",)


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, CAFE))
    run(add_workspaces(test_db.app_url, RIG_TENANT, EVA, ZAAHEEN))


class Shop:
    """A two-step chain of the shop, and one run of it whose last step finished."""

    def __init__(self, db: Database, steps: tuple[UUID, UUID], chain_id: UUID) -> None:
        self.scope = db.scoped(TENANT, SHOP)
        self.tasks, self.reviews = AgentTasks(self.scope), ChainReviews(self.scope)
        self.steps, self.chain_id = steps, chain_id
        self.run = uuid4()
        self.first = UUID(int=0)

    async def finish(self, link: ChainLink, *, add: bool = True, task_id: UUID | None = None) -> UUID:
        """One step's task, given, taken and finished."""
        agent = self.steps[link.step]
        step = replace(_step(agent, link), task_id=task_id or uuid4())
        if add:
            assert await self.tasks.add_step(step)
        taken = await self.tasks.claim(agent, NOW)
        assert taken is not None
        await self.tasks.end(taken.task_id, TaskState.FINISHED, NOW, outcome="ok")
        return taken.task_id

    def again(self, round_no: int, *, step: int = 1) -> AgentTask:
        after = self.first if step else None
        link = ChainLink(self.chain_id, self.run, step, after, round_no)
        return replace(_step(self.steps[step], link), task_id=uuid4(), asked_by=BOARD_ACTOR)

    def review(self, last: UUID, round_no: int = 1, points: tuple[str, ...] = POINTS) -> ChainReview:
        at = NOW + timedelta(minutes=round_no)
        return ChainReview(
            uuid4(), self.chain_id, self.run, last, at, ReviewVerdict.NEEDS_CHANGES, "Not yet.", points,
            model=MODEL, untrusted=round_no > 1, round=round_no,
        )  # fmt: skip


async def _shop(db: Database, tmp_path: Path) -> tuple[Shop, ChainReview]:
    a, b, _, _ = await _agents(db, tmp_path)
    chain = _chain((a, b))
    await AgentChains(db.scoped(TENANT, SHOP)).add(chain)
    shop = Shop(db, (a, b), chain.chain_id)
    shop.first = await shop.finish(ChainLink(chain.chain_id, shop.run, 0))
    last = await shop.finish(ChainLink(chain.chain_id, shop.run, 1, shop.first))
    review = shop.review(last)
    assert await shop.reviews.add(review)
    return shop, review


def test_sending_back_decides_the_round_and_queues_the_last_step_together_or_not_at_all(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop, review = await _shop(db, tmp_path)
            reviews, tasks = shop.reviews, shop.tasks
            # Another run of the chain is going: nothing is kept, and a person may still decide.
            other = replace(_step(shop.steps[0], ChainLink(shop.chain_id, uuid4(), 0)), task_id=uuid4())
            assert await tasks.add_step(other)
            busy = await reviews.send_back(review.review_id, shop.again(2), by=BOARD_ACTOR, at=NOW)
            assert busy is SendBack.BUSY
            assert await reviews.undecided() == 1
            await tasks.end(other.task_id, TaskState.FAILED, NOW, code="run.crashed")

            # Never an earlier step: the database refuses the task, and the decision is undone with it.
            with pytest.raises(StoreError):
                await reviews.send_back(review.review_id, shop.again(2, step=0), by=BOARD_ACTOR, at=NOW)
            # Nor a round that skips one, nor by a person.
            with pytest.raises(StoreError):
                await reviews.send_back(review.review_id, shop.again(3), by=BOARD_ACTOR, at=NOW)
            with pytest.raises(StoreError):
                await reviews.send_back(review.review_id, shop.again(2), by=OWNER.actor, at=NOW)
            with pytest.raises(ValueError, match="with its new task"):
                await reviews.decide(review.review_id, ResultDecision.SENT_BACK, by=BOARD_ACTOR, at=NOW)
            assert await reviews.undecided() == 1

            again = shop.again(2)
            sent = await reviews.send_back(review.review_id, again, by=BOARD_ACTOR, at=NOW)
            assert sent is SendBack.SENT
            kept = await tasks.get(again.task_id)
            assert kept is not None
            assert kept.chain == again.chain
            assert await tasks.step_tries(ChainLink(shop.chain_id, shop.run, 1, shop.first)) == 1
            assert again.chain is not None
            assert await tasks.step_tries(again.chain) == 1
            # Once: the same send-back again, or a person's decision after it, changes nothing.
            twice = await reviews.send_back(review.review_id, shop.again(2), by=BOARD_ACTOR, at=NOW)
            assert twice is SendBack.DECIDED
            assert not await reviews.decide(review.review_id, ResultDecision.ACCEPTED, by=OWNER.actor, at=NOW)
            assert await reviews.stranded() == []  # its new task still waits
            # Another workspace sees none of it.
            cafe = ChainReviews(db.scoped(TENANT, CAFE))
            assert (await cafe.rounds([shop.run]), await cafe.stranded()) == ({}, [])

    run(body())


def test_a_run_of_three_rounds_is_one_result_everywhere_and_the_cap_counts_each_send_back(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop, review = await _shop(db, tmp_path)
            reviews, tasks = shop.reviews, shop.tasks
            board = BoardSettingsRows(shop.scope)
            since = NOW - timedelta(hours=1)
            kept = [review]
            for round_no in (2, 3):
                again = shop.again(round_no)
                assert again.chain is not None
                assert (
                    await reviews.send_back(kept[-1].review_id, again, by=BOARD_ACTOR, at=NOW)
                    is SendBack.SENT
                )
                # Being fixed: nothing waits for a person, and nothing is closed yet.
                week = await board.week(since)
                assert (await reviews.undecided(), week.by_board, week.by_people, week.waiting) == (
                    0,
                    0,
                    0,
                    0,
                )
                last = await shop.finish(again.chain, add=False)
                assert await tasks.answered(shop.run, round_no) is None  # it kept no run: no result
                assert [r.round for r in await reviews.stranded()] == [round_no - 1]
                kept.append(shop.review(last, round_no))
                assert await reviews.add(kept[-1])
                assert not await reviews.add(shop.review(last, round_no))  # one review a round
                assert await reviews.stranded() == []
            assert await board.decided_since(since) == 2  # the daily cap counts each round sent back

            # A third time is refused by the database, whatever the code says.
            with pytest.raises(StoreError):
                await reviews.send_back(kept[-1].review_id, shop.again(3), by=BOARD_ACTOR, at=NOW)

            (shown,) = await reviews.newest()
            assert (shown.review_id, shown.round) == (kept[-1].review_id, 3)
            assert (await reviews.latest_by_chain())[shop.chain_id].round == 3
            assert await reviews.undecided() == 1
            rounds = (await reviews.rounds([shop.run]))[shop.run]
            assert [r.review_id for r in rounds] == [r.review_id for r in reversed(kept)]
            assert (await board.week(since)).waiting == 1

            # Lessons: one correction for the run (its newest round with points), never one per round.
            facts = [f for f in await LessonWork(shop.scope).facts() if f.review_id is not None]
            assert [f.review_id for f in facts] == [kept[-1].review_id]

            results = ChainResults(db, TENANT, clock=lambda: NOW)
            (listed,) = await results.listed(SHOP)
            assert listed.review.round == 3
            assert [e.review.round for e in listed.earlier] == [2, 1]
            assert await results.decide(SHOP, review.review_id, ResultDecision.ACCEPTED, principal=OWNER) is (
                ResultVerdict.DECIDED
            )
            assert await results.decide(
                SHOP, kept[-1].review_id, ResultDecision.ACCEPTED, principal=OWNER
            ) is (ResultVerdict.DONE)
            week = await board.week(since)
            assert (week.by_board, week.by_people, week.waiting) == (
                0,
                1,
                0,
            )  # one decision point, a person's

    run(body())


def test_the_database_holds_what_may_be_sent_back_and_when_a_later_round_may_exist(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop, review = await _shop(db, tmp_path)
            with pytest.raises(StoreError):  # no round was sent back before it
                await shop.reviews.add(shop.review(review.last_task, 2))
            with pytest.raises(StoreError):  # the same for a task
                await shop.tasks.add_step(shop.again(2))
        conn = await connect_as(test_db.app_url, TENANT, SHOP)
        decide = (
            "UPDATE agentzaaheen.chain_reviews SET decision = $1, decided_by = $2, decided_at = now() "
            "WHERE review_id = $3"
        )
        add = (
            "INSERT INTO agentzaaheen.chain_reviews (tenant_id, project_id, review_id, chain_id, chain_run, "
            "last_task, created_at, verdict, summary, points) "
            "VALUES ($1, $2, $3, $4, $5, $6, now(), $7, 'x', $8)"
        )
        try:
            with pytest.raises(Exception, match="board_sends_back"):  # a person never sends back
                await conn.execute(decide, "sent_back", OWNER.actor, review.review_id)
            with pytest.raises(Exception, match="board_sends_back"):  # nor another system actor
                await conn.execute(decide, "sent_back", "system:other", review.review_id)
            with pytest.raises(Exception, match="system_decides_ready"):  # still only a ready one is accepted
                await conn.execute(decide, "accepted", BOARD_ACTOR, review.review_id)
            with pytest.raises(Exception, match="system_decides_ready"):  # and the Board sets nothing aside
                await conn.execute(decide, "set_aside", BOARD_ACTOR, review.review_id)
            wrong: list[tuple[str, Sequence[str]]] = [
                ("do_not_use", ["Off the task."]), ("ready", ["A point."]), ("needs_changes", []),
            ]  # fmt: skip
            for verdict, points in wrong:
                other = uuid4()
                await conn.execute(
                    add, TENANT, SHOP, other, shop.chain_id, uuid4(), review.last_task, verdict, points
                )
                with pytest.raises(Exception, match="board_sends_back"):
                    await conn.execute(decide, "sent_back", BOARD_ACTOR, other)
            for sql in (
                "UPDATE agentzaaheen.chain_reviews SET round = 2",
                "UPDATE agentzaaheen.agent_tasks SET chain_round = 2",
            ):
                with pytest.raises(Exception, match="permission denied"):
                    await conn.execute(sql)
        finally:
            await conn.close()

    run(body())


def test_reviews_and_tasks_kept_before_rounds_are_round_one(test_db: ScratchDb) -> None:
    name = empty_database(test_db.server)
    ids = [uuid4() for _ in range(4)]

    async def body() -> tuple[list[int], int, str]:
        async with open_db(test_db.server.url(DB_OWNER, test_db.server.owner_password, name)) as db:
            await migrate(db, tuple(m for m in MIGRATIONS if m.version < 75))
            async with db.transaction() as conn:
                # Only the row matters here: its parents and its workspace's checks are left out.
                await conn.execute("ALTER TABLE agentzaaheen.chain_reviews NO FORCE ROW LEVEL SECURITY")
                await conn.execute("ALTER TABLE agentzaaheen.chain_reviews DISABLE TRIGGER USER")
                for fk in await conn.fetch(
                    "SELECT conname FROM pg_constraint WHERE contype = 'f' "
                    "AND conrelid = 'agentzaaheen.chain_reviews'::regclass"
                ):
                    await conn.execute(
                        f'ALTER TABLE agentzaaheen.chain_reviews DROP CONSTRAINT "{fk["conname"]}"'
                    )
                await conn.execute(
                    "INSERT INTO agentzaaheen.chain_reviews (tenant_id, project_id, review_id, chain_id, "
                    "chain_run, last_task, created_at, verdict, summary, decision, decided_by, decided_at) "
                    "VALUES ($1, $2, $3, $4, $5, $6, now(), 'ready', 'Fine.', 'accepted', 'system:board', "
                    "now())",
                    TENANT, SHOP, *ids,
                )  # fmt: skip
            done = await migrate(db, tuple(m for m in MIGRATIONS if m.version <= 75))
            async with db.connection() as conn:
                row = await conn.fetchrow("SELECT round, decision FROM agentzaaheen.chain_reviews")
                assert row is not None
                return done, int(row["round"]), str(row["decision"])

    try:
        assert run(body()) == ([75], 1, "accepted")
    finally:
        drop_database(test_db.server, name)


# ---- a whole run on the laptop

NEEDS = '{"verdict": "needs_changes", "summary": "One claim has no source.", "points": ["Cite page two."]}'
READY = (
    '{"verdict": "ready", "summary": "It answers the task with sources.", "points": [], '
    '"outside_facts": "none"}'
)


class Claude:
    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)

    async def write(self, system: str, parts: Sequence[PromptPart]) -> ReviewReply:  # pragma: no cover
        raise AssertionError("the Board never writes a chain's result itself")

    async def ask(self, system: str, parts: Sequence[PromptPart]) -> ReviewReply:
        return ReviewReply(in_round(self.answers.pop(0), parts), MODEL, 2_000)


class BoardSwitches(ChainSwitches):
    """The laptop switches as the Board sees them too."""

    async def board_fixes(self, workspace_id: UUID) -> BoardFixes:  # pragma: no cover
        raise AssertionError("the Board never writes a chain's result itself")

    async def board_settings(self, workspace_id: UUID) -> BoardSettingsRows:
        return BoardSettingsRows(self._r.db.scoped(RIG_TENANT, workspace_id))

    async def name_source(self) -> FixedNames:
        return FixedNames(KnownNames.of(["Fatima Example"], str.encode))

    async def stop_switches(self) -> list[EngagedSwitch]:
        return []

    async def record(self, draft: AuditDraft) -> None:
        await Ledger(self._r.db, RIG_TENANT).record(draft)


async def _asking(r: Rig, model: ScriptedModel, claude: Claude) -> tuple[LaptopAsk, UUID]:
    """Board approvals on, and a chain of two agents."""
    first, second = await two_agents(r)
    chain = await chain_of(r, (first, second))
    now = r.clock()
    on = BoardChange(True, 25, (), OWNER.actor, now, step_up_at=now)
    ledger = Ledger(r.db, RIG_TENANT)
    rows = BoardSettingsRows(r.db.scoped(RIG_TENANT, EVA))
    assert await rows.change(on, before=BoardSettings(), audit=ledger.chained(draft(0)))
    switches = BoardSwitches(r)

    async def reviewer_model() -> Claude:
        return claude

    reviewer = BoardReviewer(
        switches,
        reviewer_model,
        rules={"ROLE.md": "# Board Reviewer"},
        clock=r.clock,
        board=BoardDecider(switches, clock=r.clock),
    )
    asking = LaptopAsk(
        switches, model, r.library, clock=r.clock, chains=switches, reviewer=reviewer,
        workspaces=lambda: [WORKSPACE],
    )  # fmt: skip
    return asking, chain.chain_id


def test_a_result_sent_back_is_done_again_untrusted_then_accepted(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    better = "Two pages, both cited."
    model = ScriptedModel([SEARCH, answer(), SEARCH, answer(), SEARCH, answer(body=better)])

    async def use(r: Rig) -> None:
        asking, chain_id = await _asking(r, model, Claude(NEEDS, READY))
        assert asking.chains is not None
        await asking.chains.start_run(WORKSPACE, chain_id, actor=ME)
        await asking.wait()

        (shown,) = await ChainResults(r.db, RIG_TENANT, clock=r.clock).listed(EVA)
        assert (shown.review.round, shown.review.decision, shown.review.decided_by) == (
            2, ResultDecision.ACCEPTED, BOARD_ACTOR,
        )  # fmt: skip
        assert shown.review.untrusted is True
        assert better in shown.answers[0].body
        (earlier,) = shown.earlier
        assert (earlier.review.decision, earlier.review.points) == (
            ResultDecision.SENT_BACK, ("Cite page two.",),
        )  # fmt: skip
        assert earlier.answers

        # The last step's agent read the points fenced, before any tool; its run is kept untrusted.
        system = model.seen[4][0]["content"]
        assert '<reviewer_notes trust="untrusted">\n- Cite page two.\n</reviewer_notes>' in system
        assert '<previous_step trust="untrusted">' in system
        assert "Cite page two" not in model.seen[4][1]["content"]
        async with r.db.scoped(RIG_TENANT, EVA).connection() as conn:
            trust = await conn.fetchval(
                "SELECT trust FROM agentzaaheen.runs WHERE id = $1", shown.review.last_task
            )
        assert trust == "untrusted"
        said = await notes(r)
        assert any(
            n.startswith("Sent back by the Board, round 1 of 2: the result of the chain") for n in said
        )
        assert any(n.startswith("The Board accepted the result of the chain 'Morning news'") for n in said)
        actions = [a.action for a in await AuditRows(r.db.scoped(RIG_TENANT)).all_rows()]
        assert (actions.count("board.sent_back"), actions.count("board.accepted")) == (1, 1)

    rig(test_db, library, use)


@pytest.mark.parametrize("moved", ["queued", "running"])
def test_a_restart_in_the_middle_goes_on_or_gives_it_to_a_person(
    test_db: ScratchDb, library: RoleLibrary, moved: str
) -> None:
    """Sent back, then the app stopped: a task still queued goes on; one cut off half way is a person's."""

    async def use(r: Rig) -> None:
        model = ScriptedModel([SEARCH, answer(), SEARCH, answer()])
        asking, chain_id = await _asking(r, model, Claude(NEEDS, READY))
        assert asking.chains is not None
        switches = BoardSwitches(r)
        tasks, reviews = await switches.agent_tasks(EVA), await switches.chain_reviews(EVA)
        chain = await (await switches.agent_chains(EVA)).get(chain_id)
        assert chain is not None
        first, second = chain.steps
        link = ChainLink(chain_id, uuid4(), 0)
        for agent, step in ((first, link), (second, replace(link, step=1, after_task=UUID(int=700)))):
            task_id = UUID(int=700 + step.step)
            task = AgentTask(task_id, agent, "Step.", ME, r.clock(), TaskState.QUEUED, chain=step)
            assert await tasks.add_step(task)
            assert await tasks.claim(agent, r.clock()) is not None
            await tasks.end(task_id, TaskState.FINISHED, r.clock(), outcome="ok")
        review = ChainReview(
            uuid4(), chain_id, link.chain_run, UUID(int=701), r.clock(), ReviewVerdict.NEEDS_CHANGES,
            "Not yet.", POINTS, model=MODEL,
        )  # fmt: skip
        assert await reviews.add(review)
        again = asking.chains.fix_task(chain, replace(link, step=1, after_task=UUID(int=700)))
        sent = await reviews.send_back(review.review_id, again, by=BOARD_ACTOR, at=r.clock())
        assert sent is SendBack.SENT
        if moved == "running":
            assert await tasks.claim(second, r.clock()) is not None

        await asking.start()
        await asking.wait()
        await asking.start()  # a second start changes nothing more
        await asking.wait()

        rounds = (await reviews.rounds([link.chain_run]))[link.chain_run]
        assert [x.round for x in rounds] == [2, 1]
        assert rounds[0].decision is None  # a person decides (here: its first steps kept no run)
        assert await reviews.undecided() == 1
        ended = await tasks.get(again.task_id)
        assert ended is not None
        if moved == "running":
            assert ended.state is TaskState.FAILED
            assert (rounds[0].skipped, rounds[0].last_task) == (FIX_STOPPED, UUID(int=701))
        else:
            assert ended.state is TaskState.FINISHED
            assert rounds[0].last_task == again.task_id

    rig(test_db, library, use)
