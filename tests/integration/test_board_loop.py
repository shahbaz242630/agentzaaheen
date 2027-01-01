"""A scheduled agent's result goes through the Board, against a real Postgres (migration 0079, ADR-051).

The database's own rules (whose result it may be, two fixes at most, the Board's own version once and final
only when nothing refused it), and whole runs on the laptop. All names and data are made up.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.llm_gateway import PromptPart
from agentzaaheen.core.llm_gateway.board_review import ReviewReply
from agentzaaheen.core.policy import Ledger
from agentzaaheen.core.policy.chain_results import ChainResults, ResultVerdict
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.runner.board_decide import BoardDecider
from agentzaaheen.core.runner.chain_review import BoardReviewer, agent_schedule_actor
from agentzaaheen.core.runner.chains import FIX_STOPPED
from agentzaaheen.core.store import (
    MIGRATIONS,
    Again,
    AgentTask,
    AgentTasks,
    AuditRows,
    BoardFix,
    BoardFixes,
    ChainReview,
    ChainReviews,
    Database,
    ResultDecision,
    ReviewVerdict,
    SendBack,
    StoreError,
    TaskState,
    Waiting,
    migrate,
)
from agentzaaheen.core.store.board_settings import BOARD_ACTOR, BoardChange, BoardSettings, BoardSettingsRows
from agentzaaheen.core.store.lesson_work import LessonWork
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
from tests.integration.test_agent_chains import CAFE, NOW, SHOP, TENANT, _agents
from tests.integration.test_agent_mcp_tools import Rig, rig
from tests.integration.test_board_send_back import MODEL, NEEDS, READY, BoardSwitches
from tests.integration.test_chain_runs import notes, two_agents
from tests.integration.test_dashboard_ask import WORKSPACE, library
from tests.integration.test_policy_ledger import draft
from tests.integration.test_runner import EVA, ZAAHEEN
from tests.integration.test_runner import TENANT as RIG_TENANT
from tests.integration.test_tool_loop import SEARCH, ScriptedModel, answer
from tools.dashboard_ask import LaptopAsk

__all__ = ["library"]  # the role library fixture, shared with the ask's tests

POINTS = ("Cite the second page.",)
OWN = json.dumps({"title": "Final post", "body": "Two open-source status pages.", "person": False})


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, CAFE))
    run(add_workspaces(test_db.app_url, RIG_TENANT, EVA, ZAAHEEN))


class Shop:
    """A scheduled agent of the shop, whose first task finished and was reviewed."""

    def __init__(self, db: Database, agent: UUID, other: UUID) -> None:
        self.scope = db.scoped(TENANT, SHOP)
        self.tasks, self.reviews = AgentTasks(self.scope), ChainReviews(self.scope)
        self.fixes = BoardFixes(self.scope)
        self.agent, self.other = agent, other
        self.first = uuid4()

    def task(self, *, by: str | None = None, agent: UUID | None = None) -> AgentTask:
        mine = agent or self.agent
        who = by or agent_schedule_actor(mine)
        return AgentTask(self.first, mine, "Write a post.", who, NOW, TaskState.QUEUED)

    def again(self, round_no: int, **how: Any) -> AgentTask:
        link = Again(self.first, round_no)
        return replace(self.task(**{"by": BOARD_ACTOR, **how}), task_id=uuid4(), again=link)

    async def finish(self) -> UUID:
        taken = await self.tasks.claim(self.agent, NOW)
        assert taken is not None
        await self.tasks.end(taken.task_id, TaskState.FINISHED, NOW, outcome="ok")
        return taken.task_id

    def review(self, last: UUID, round_no: int = 1, *, agent: UUID | None = None) -> ChainReview:
        at = NOW + timedelta(minutes=round_no)
        return ChainReview(
            uuid4(), None, self.first, last, at, ReviewVerdict.NEEDS_CHANGES, "Not yet.", POINTS,
            model=MODEL, untrusted=round_no > 1, round=round_no, agent_id=agent or self.agent,
        )  # fmt: skip

    async def third(self, *, untrusted: bool | None = True) -> ChainReview:
        """Both fixes done: its third round, still not right."""
        review = self.review(self.first)
        assert await self.reviews.add(review)
        for round_no in (2, 3):
            sent = await self.reviews.send_back(
                review.review_id, self.again(round_no), by=BOARD_ACTOR, at=NOW
            )
            assert sent is SendBack.SENT
            review = replace(self.review(await self.finish(), round_no), untrusted=untrusted)
            assert await self.reviews.add(review)
        return review


async def _shop(db: Database, tmp_path: Path) -> Shop:
    a, b, _, _ = await _agents(db, tmp_path)
    shop = Shop(db, a, b)
    await shop.tasks.add(shop.task())
    await shop.finish()
    return shop


def fix(review: ChainReview, **how: Any) -> BoardFix:
    kept = BoardFix(review.review_id, NOW, NOW, "Final post", "Better.", None, False, MODEL, 9_000)
    return replace(kept, **how)


def test_a_scheduled_result_is_fixed_twice_at_most_and_only_after_the_board_sent_it_back(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db, tmp_path)
            review = shop.review(shop.first)
            with pytest.raises(StoreError):  # never another agent's result
                await shop.reviews.add(shop.review(shop.first, agent=shop.other))
            with pytest.raises(StoreError):  # nor a round nobody sent back
                await shop.reviews.add(shop.review(shop.first, 2))
            assert await shop.reviews.add(review)
            for wrong in (shop.again(3), shop.again(2, by=OWNER.actor), shop.again(2, agent=shop.other)):
                with pytest.raises(StoreError):
                    await shop.reviews.send_back(review.review_id, wrong, by=BOARD_ACTOR, at=NOW)
            assert await shop.reviews.undecided() == 1  # each was undone with its decision
            again = shop.again(2)
            sent = await shop.reviews.send_back(review.review_id, again, by=BOARD_ACTOR, at=NOW)
            assert sent is SendBack.SENT
            kept = await shop.tasks.get(again.task_id)
            assert kept is not None
            assert kept.again == again.again
            assert await shop.reviews.stranded() == []  # still queued: going
            last = await shop.finish()
            assert [r.review_id for r in await shop.reviews.stranded()] == [review.review_id]
            assert [t.task_id for t in await shop.tasks.result_tasks(shop.first)] == [shop.first, last]
            second = shop.review(last, 2)
            assert await shop.reviews.add(second)
            await shop.reviews.send_back(second.review_id, shop.again(3), by=BOARD_ACTOR, at=NOW)
            third = shop.review(await shop.finish(), 3)
            assert await shop.reviews.add(third)
            with pytest.raises(StoreError):  # no third fix, whatever the code says
                await shop.reviews.send_back(third.review_id, shop.again(3), by=BOARD_ACTOR, at=NOW)
            # One result everywhere, never a chain's, and one correction towards a suggested lesson.
            assert await shop.reviews.undecided() == 1
            assert await shop.reviews.latest_by_chain() == {}
            facts = [f for f in await LessonWork(shop.scope).facts() if f.review_id is not None]
            assert [(f.review_id, f.target) for f in facts] == [(third.review_id, f"agent:{shop.agent}")]
            cafe = db.scoped(TENANT, CAFE)
            assert await ChainReviews(cafe).rounds([shop.first]) == {}
            assert await AgentTasks(cafe).result_tasks(shop.first) == []

    run(body())


def test_one_sent_back_is_taken_before_an_older_scheduled_task(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db, tmp_path)
            older = replace(shop.task(), task_id=uuid4(), asked_at=NOW - timedelta(minutes=5))
            await shop.tasks.add(older)
            review, again = shop.review(shop.first), shop.again(2)
            assert await shop.reviews.add(review)
            await shop.reviews.send_back(review.review_id, again, by=BOARD_ACTOR, at=NOW)
            assert await shop.tasks.queued(shop.agent) == [Waiting.SENT_BACK, Waiting.SCHEDULE]
            assert await shop.finish() == again.task_id
            assert await shop.finish() == older.task_id

    run(body())


def test_a_task_a_person_gave_has_no_board_review(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            a, b, _, _ = await _agents(db, tmp_path)
            shop = Shop(db, a, b)
            await shop.tasks.add(shop.task(by=OWNER.actor))
            await shop.finish()
            with pytest.raises(StoreError):
                await shop.reviews.add(shop.review(shop.first))

    run(body())


def test_the_boards_own_version_is_written_once_and_final_only_when_nothing_refused_it(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db, tmp_path)
            third = await shop.third()

            async def finish_it(by: str = BOARD_ACTOR) -> bool:
                return await shop.reviews.decide(third.review_id, ResultDecision.FIXED, by=by, at=NOW)

            with pytest.raises(StoreError):  # nothing written
                await finish_it()
            earlier = (await shop.reviews.rounds([shop.first]))[shop.first][-1]
            with pytest.raises(StoreError):  # only for the third round
                await shop.fixes.start(earlier.review_id, read_outside=False, at=NOW)
            assert await shop.fixes.start(third.review_id, read_outside=False, at=NOW)
            assert not await shop.fixes.start(third.review_id, read_outside=False, at=NOW)  # once, ever
            with pytest.raises(StoreError):  # begun, not finished
                await finish_it()
            with pytest.raises(ValueError, match="says when"):
                await shop.fixes.finish(fix(third, finished_at=None))
            assert await shop.fixes.finish(fix(third))
            assert not await _again(shop, third)
            assert await shop.fixes.of([third.review_id]) == {third.review_id: fix(third)}
            with pytest.raises(StoreError):  # never by a person
                await finish_it(OWNER.actor)
            assert await finish_it()
            cafe = BoardFixes(db.scoped(TENANT, CAFE))
            assert await cafe.of([third.review_id]) == {}
            with pytest.raises(StoreError):
                await cafe.start(third.review_id, read_outside=False, at=NOW)

            (shown,) = await ChainResults(db, TENANT, clock=lambda: NOW).listed(SHOP)
            assert (shown.review.decision, shown.task) == (ResultDecision.FIXED, "Write a post.")
            assert [e.review.round for e in shown.earlier] == [2, 1]
            assert shown.final == (("Final post", "Better."),)

    async def _again(shop: Shop, third: ChainReview) -> bool:
        try:
            return await shop.fixes.finish(fix(third, body="Changed."))
        except StoreError:
            return False

    run(body())


@pytest.mark.parametrize("untrusted", [None, False, True])
def test_a_version_made_from_outside_text_is_final_only_while_the_result_stays_untrusted(
    test_db: ScratchDb, tmp_path: Path, untrusted: bool | None
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db, tmp_path)
            third = await shop.third(untrusted=untrusted)
            assert await shop.fixes.start(third.review_id, read_outside=True, at=NOW)
            assert await shop.fixes.finish(fix(third, read_outside=True))
            results = ChainResults(db, TENANT, clock=lambda: NOW)
            if untrusted is not True:  # the taint was lost: refused, and a person decides
                with pytest.raises(StoreError):
                    await shop.reviews.decide(third.review_id, ResultDecision.FIXED, by=BOARD_ACTOR, at=NOW)
                assert await shop.reviews.undecided() == 1
                assert (await results.listed(SHOP))[0].final is None
                return
            assert await shop.reviews.decide(third.review_id, ResultDecision.FIXED, by=BOARD_ACTOR, at=NOW)
            (shown,) = await results.listed(SHOP)
            assert shown.final == (("Final post", "Better."),)
            assert shown.review.untrusted is True
            assert shown.own is not None
            assert shown.own.read_outside is True

    run(body())


@pytest.mark.parametrize("failed", [True, False])
def test_a_refused_version_waits_for_a_person_who_may_accept_it(
    test_db: ScratchDb, tmp_path: Path, failed: bool
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db, tmp_path)
            third = await shop.third()
            assert await shop.fixes.start(third.review_id, read_outside=False, at=NOW)
            with pytest.raises(StoreError):  # no words: it must say why a person decides
                await shop.fixes.finish(fix(third, title=None, body=None))
            code = "board.fix_checks" if failed else "board.always_person"
            assert await shop.fixes.finish(fix(third, refused=code))
            with pytest.raises(StoreError):
                await shop.reviews.decide(third.review_id, ResultDecision.FIXED, by=BOARD_ACTOR, at=NOW)
            results = ChainResults(db, TENANT, clock=lambda: NOW)
            (shown,) = await results.listed(SHOP)
            assert (shown.final, shown.own is None) == (None, False)
            done = await results.decide(SHOP, third.review_id, ResultDecision.ACCEPTED, principal=OWNER)
            assert done is ResultVerdict.DONE
            (shown,) = await results.listed(SHOP)
            # One that failed its checks is never final: accepting means the agent's (here it kept no run).
            assert shown.final == (() if failed else (("Final post", "Better."),))

    run(body())


def test_raw_sql_cannot_make_a_result_final_or_name_two_owners(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db, tmp_path)
            third = await shop.third()
        conn = await connect_as(test_db.app_url, TENANT, SHOP)
        fixed = (
            "UPDATE agentzaaheen.chain_reviews SET decision = 'fixed', decided_by = $1, decided_at = now() "
            "WHERE review_id = $2"
        )
        insert = (
            "INSERT INTO agentzaaheen.chain_reviews (tenant_id, project_id, review_id, chain_id, agent_id, "
            "chain_run, last_task, created_at, verdict, summary) "
            "VALUES ($1, $2, $3, $4, $5, $6, $6, now(), 'ready', 'x')"
        )
        try:
            for who in (BOARD_ACTOR, "system:other", OWNER.actor):
                with pytest.raises(Exception, match=r"nothing refused it|board_fixes"):
                    await conn.execute(fixed, who, third.review_id)
            with pytest.raises(Exception, match="of_a_chain_or_an_agent"):
                await conn.execute(insert, TENANT, SHOP, uuid4(), None, None, uuid4())
            with pytest.raises(Exception, match="only after both fixes"):  # finished as it is started
                await conn.execute(
                    "INSERT INTO agentzaaheen.board_fixes (tenant_id, project_id, review_id, started_at, "
                    "finished_at, title, body, read_outside) "
                    "VALUES ($1, $2, $3, now(), now(), 'x', 'y', false)",
                    TENANT, SHOP, third.review_id,
                )  # fmt: skip
        finally:
            await conn.close()

    run(body())


def test_deleting_the_workspace_for_good_takes_the_reviews_fixes_and_versions(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> dict[str, int]:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db, tmp_path)
            third = await shop.third()
            assert await shop.fixes.start(third.review_id, read_outside=False, at=NOW)
            assert await shop.fixes.finish(fix(third))
        conn = await connect_as(test_db.app_url, TENANT, SHOP)
        try:
            async with conn.transaction():
                await conn.execute(
                    "UPDATE agentzaaheen.workspaces SET state = 'archived', state_changed_by = 'user:x', "
                    "step_up_at = now() - interval '1 minute' WHERE workspace_id = $1",
                    SHOP,
                )
            await conn.execute("SELECT agentzaaheen.erase_workspace($1, 'user:x', now(), now())", SHOP)
            return {
                t: await conn.fetchval(f"SELECT count(*) FROM agentzaaheen.{t}")  # noqa: S608  # fixed names
                for t in ("board_fixes", "chain_reviews", "agent_tasks")
            }
        finally:
            await conn.close()

    assert run(body()) == {"board_fixes": 0, "chain_reviews": 0, "agent_tasks": 0}


def test_where_the_board_is_on_already_the_new_kind_starts_off(test_db: ScratchDb) -> None:
    """The owner's passkey was for chain results; the new kind needs its own."""
    name = empty_database(test_db.server)

    async def body() -> dict[UUID, list[str]]:
        async with open_db(test_db.server.url(DB_OWNER, test_db.server.owner_password, name)) as db:
            await migrate(db, tuple(m for m in MIGRATIONS if m.version < 79))
            async with db.transaction() as conn:
                await conn.execute("ALTER TABLE agentzaaheen.workspace_settings NO FORCE ROW LEVEL SECURITY")
                await conn.execute("ALTER TABLE agentzaaheen.workspace_settings DISABLE TRIGGER USER")
                for fk in await conn.fetch(
                    "SELECT conname FROM pg_constraint WHERE contype = 'f' "
                    "AND conrelid = 'agentzaaheen.workspace_settings'::regclass"
                ):
                    await conn.execute(
                        f'ALTER TABLE agentzaaheen.workspace_settings DROP CONSTRAINT "{fk["conname"]}"'
                    )
                for project, on in ((SHOP, True), (CAFE, False)):
                    await conn.execute(
                        "INSERT INTO agentzaaheen.workspace_settings (tenant_id, project_id, enabled, "
                        "changed_by, changed_at, board_on, board_step_up_at) "
                        "VALUES ($1, $2, false, 'user:x', now(), $3, now())",
                        TENANT, project, on,
                    )  # fmt: skip
            await migrate(db, tuple(m for m in MIGRATIONS if m.version <= 79))
            async with db.connection() as conn:
                forced = await conn.fetchval(
                    "SELECT relforcerowsecurity FROM pg_class "
                    "WHERE oid = 'agentzaaheen.workspace_settings'::regclass"
                )
                assert forced  # the walls are back
                await conn.execute("ALTER TABLE agentzaaheen.workspace_settings NO FORCE ROW LEVEL SECURITY")
                rows = await conn.fetch(
                    "SELECT project_id, board_kinds_off FROM agentzaaheen.workspace_settings"
                )
                return {r["project_id"]: list(r["board_kinds_off"]) for r in rows}

    try:
        assert run(body()) == {SHOP: ["agent_result"], CAFE: []}
    finally:
        drop_database(test_db.server, name)


# ---- a whole run on the laptop


class Claude:
    def __init__(self, *answers: str, own: Sequence[str] = ()) -> None:
        self.answers, self.own = list(answers), list(own)
        self.wrote_from: list[str] = []  # what it was given to write its own version

    async def ask(self, system: str, parts: Sequence[PromptPart]) -> ReviewReply:
        return ReviewReply(in_round(self.answers.pop(0), parts), MODEL, 2_000)

    async def write(self, system: str, parts: Sequence[PromptPart]) -> ReviewReply:
        self.wrote_from = [p.text for p in parts]
        return ReviewReply(self.own.pop(0), MODEL, 9_000)


class LoopSwitches(BoardSwitches):
    async def board_fixes(self, workspace_id: UUID) -> BoardFixes:
        return BoardFixes(self._r.db.scoped(RIG_TENANT, workspace_id))


async def _asking(r: Rig, model: ScriptedModel, claude: Claude, *, on: bool = True) -> tuple[LaptopAsk, UUID]:
    """An agent whose schedule gave it a task that waits; Board approvals on, unless said."""
    agent, _ = await two_agents(r)
    now = r.clock()
    if on:
        change = BoardChange(True, 25, (), OWNER.actor, now, step_up_at=now)
        rows = BoardSettingsRows(r.db.scoped(RIG_TENANT, EVA))
        audit = Ledger(r.db, RIG_TENANT).chained(draft(0))
        assert await rows.change(change, before=BoardSettings(), audit=audit)
    switches = LoopSwitches(r)

    async def reviewer_model() -> Claude:
        return claude

    reviewer = BoardReviewer(
        switches, reviewer_model, rules={"ROLE.md": "# Board Reviewer"}, clock=r.clock,
        board=BoardDecider(switches, clock=r.clock),
    )  # fmt: skip
    asking = LaptopAsk(
        switches, model, r.library, clock=r.clock, chains=switches, reviewer=reviewer,
        agent_reviewer=reviewer, workspaces=lambda: [WORKSPACE],
    )  # fmt: skip
    task = AgentTask(uuid4(), agent, "Write up the status pages.", agent_schedule_actor(agent), now,
                     TaskState.QUEUED)  # fmt: skip
    await AgentTasks(r.db.scoped(RIG_TENANT, EVA)).add(task)
    return asking, task.task_id


async def _shown(r: Rig) -> Any:
    (shown,) = await ChainResults(r.db, RIG_TENANT, clock=r.clock).listed(EVA)
    return shown


def test_a_scheduled_result_is_sent_back_done_again_and_told_well_done(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, answer(), SEARCH, answer(body="Two pages, both cited.")])

    async def use(r: Rig) -> None:
        asking, _ = await _asking(r, model, Claude(NEEDS, READY))
        await asking.start()
        await asking.wait()
        shown = await _shown(r)
        assert (shown.review.round, shown.review.decision) == (2, ResultDecision.ACCEPTED)
        assert "both cited" in shown.final[0][1]
        assert shown.review.untrusted is True
        system = model.seen[2][0]["content"]
        assert '<reviewer_notes trust="untrusted">\n- Cite page two.\n</reviewer_notes>' in system
        assert "<previous_step" not in system  # there was no step before it
        said = await notes(r)
        assert any(n.startswith("Sent back by the Board, round 1 of 2") for n in said)
        assert any(n.startswith("Well done, ") for n in said)

    rig(test_db, library, use)


@pytest.mark.parametrize("tools", [True, False])
def test_after_both_fixes_the_board_finishes_it_and_outside_text_stays_marked(
    test_db: ScratchDb, library: RoleLibrary, tools: bool
) -> None:
    turn = [SEARCH, answer()] if tools else [answer(sources="none")] * 2  # read nothing: asked once more

    async def use(r: Rig) -> None:
        claude = Claude(NEEDS, NEEDS, NEEDS, own=[OWN])
        asking, _ = await _asking(r, ScriptedModel(turn * 3), claude)
        await asking.start()
        await asking.wait()
        await asking.start()  # a restart asks for nothing more
        await asking.wait()
        shown = await _shown(r)
        assert shown.review.round == 3
        (sections,) = [t for t in claude.wrote_from if t.startswith("## What this project can supply")]
        assert f"- answered: {'a custom server' if tools else 'none'}" in sections  # the run's record too
        assert shown.own is not None
        assert shown.own.title == "Final post"
        assert (shown.review.decision, shown.own.refused) == (ResultDecision.FIXED, None)
        assert "Two open-source status pages." in shown.final[0][1]
        assert (shown.own.read_outside, shown.review.untrusted) == (tools, True)
        said = next(n for n in await notes(r) if n.startswith("The Board finished "))
        assert ("made from outside text" in said) is tools
        actions = [a.action for a in await AuditRows(r.db.scoped(RIG_TENANT)).all_rows()]
        assert actions.count("board.fix_started") == 1

    rig(test_db, library, use)


def test_with_the_board_off_the_result_waits_and_claude_is_never_asked(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> None:
        asking, _ = await _asking(r, ScriptedModel([SEARCH, answer()]), Claude(), on=False)
        await asking.start()
        await asking.wait()
        shown = await _shown(r)
        assert (shown.review.skipped, shown.review.decision) == ("review.board_off", None)

    rig(test_db, library, use)


def test_a_fix_cut_off_by_a_stop_goes_to_a_person(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> None:
        asking, first = await _asking(r, ScriptedModel([]), Claude())
        tasks = AgentTasks(r.db.scoped(RIG_TENANT, EVA))
        reviews = ChainReviews(r.db.scoped(RIG_TENANT, EVA))
        task = await tasks.get(first)
        assert task is not None
        assert await tasks.claim(task.agent_id, r.clock()) is not None
        await tasks.end(first, TaskState.FINISHED, r.clock(), outcome="ok")
        review = ChainReview(
            uuid4(), None, first, first, r.clock(), ReviewVerdict.NEEDS_CHANGES, "Not yet.", POINTS,
            model=MODEL, agent_id=task.agent_id,
        )  # fmt: skip
        assert await reviews.add(review)
        assert asking.results is not None
        again = asking.results.fix_task(task, 2)
        assert await reviews.send_back(review.review_id, again, by=BOARD_ACTOR, at=r.clock()) is SendBack.SENT
        assert await tasks.claim(task.agent_id, r.clock()) is not None  # running when the app stopped
        for _ in range(2):
            await asking.start()
            await asking.wait()
        rounds = (await reviews.rounds([first]))[first]
        assert [(x.round, x.skipped) for x in rounds] == [(2, FIX_STOPPED), (1, None)]
        assert await reviews.undecided() == 1

    rig(test_db, library, use)
