"""What the Board sent back may suggest a lesson, on a real database (ADR-051 amendment 2).

- One run is one fact at most, a chain's or a single agent's scheduled one, however many rounds it took: sent
  back once, it stays the reviewer's correction whoever accepted it later, also when the Board finished it.
- The Board accepting a ready result says nothing.
- Only a person grades a lesson, and accepting the Board's own version never counts as "helped".
- The Board has no way to make a suggestion a lesson; the reviewer's words need the owner's passkey.

Projects, roles and words are made up.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger, Principal
from agentzaaheen.core.policy.access import Role
from agentzaaheen.core.policy.chain_results import ChainResults
from agentzaaheen.core.policy.lessons import LessonVerdict, accept_purpose
from agentzaaheen.core.runner.chain_review import agent_schedule_actor
from agentzaaheen.core.store import (
    Again,
    AgentChain,
    AgentTask,
    AgentTasks,
    BoardFix,
    BoardFixes,
    ChainLink,
    ChainReview,
    ChainReviews,
    ResultDecision,
    ReviewVerdict,
    SendBack,
    TaskState,
)
from agentzaaheen.core.store.board_settings import BOARD_ACTOR
from agentzaaheen.core.store.lesson_work import LessonWork, WorkItem
from agentzaaheen.core.store.work_groups import REVIEWER, Outcome, WorkFact, WorkKey, agent_target
from tests.fixtures.principals import ADMIN, OWNER
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tests.integration.test_lesson_work import (
    DAY1,
    DAY2,
    DAY3,
    OTHER,
    PERSON,
    SHOP,
    TENANT,
    Shop,
    _chain,
    _lessons,
    _round,
    _run,
    _shop,
)

NEEDS, READY = ReviewVerdict.NEEDS_CHANGES, ReviewVerdict.READY
BOARD = Principal.system(Role.BOARD)
HOUR = timedelta(hours=1)


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, OTHER))


@dataclass
class Result:
    """One run of a chain (its last step), or of the drafter's own schedule: its rounds, one after another."""

    shop: Shop
    at: datetime
    chain: AgentChain | None = None
    first: UUID = field(default_factory=uuid4)  # the chain's run, or the scheduled task
    before: UUID | None = None  # a chain's: its first step's task
    rounds: list[ChainReview] = field(default_factory=list)
    runs: list[UUID] = field(default_factory=list)

    @property
    def tasks(self) -> AgentTasks:
        return AgentTasks(self.shop.db.scoped(TENANT, SHOP))

    @property
    def reviews(self) -> ChainReviews:
        return ChainReviews(self.shop.db.scoped(TENANT, SHOP))

    @property
    def agent(self) -> UUID:
        return self.shop.drafter if self.chain is None else self.shop.checker

    def _task(self, round_no: int) -> AgentTask:
        by = BOARD_ACTOR if round_no > 1 else agent_schedule_actor(self.agent)
        if self.chain is not None:
            link = ChainLink(self.chain.chain_id, self.first, 1, self.before, round_no)
            return AgentTask(uuid4(), self.agent, "Step 2.", by, self.at, TaskState.QUEUED, chain=link)
        again = None if round_no == 1 else Again(self.first, round_no)
        task_id = self.first if again is None else uuid4()
        return AgentTask(task_id, self.agent, "Write a post.", by, self.at, TaskState.QUEUED, again=again)

    async def _done(self, agent: UUID, run_id: UUID | None = None) -> UUID:
        taken = await self.tasks.claim(agent, self.at)
        assert taken is not None
        await self.tasks.end(taken.task_id, TaskState.FINISHED, self.at, run_id=run_id, outcome="ok")
        return taken.task_id

    async def reviewed(
        self, verdict: ReviewVerdict | None, *points: str, skipped: str | None = None
    ) -> ChainReview:
        """The next round's result, reviewed: the Board sent the round before back first."""
        round_no = len(self.rounds) + 1
        task = self._task(round_no)
        if round_no > 1:
            sent = await self.reviews.send_back(self.rounds[-1].review_id, task, by=BOARD_ACTOR, at=self.at)
            assert sent is SendBack.SENT
        elif self.chain is None:
            await self.tasks.add(task)
        else:
            link = ChainLink(self.chain.chain_id, self.first, 0)
            start = AgentTask(
                uuid4(), self.shop.drafter, "Step 1.", PERSON, self.at, TaskState.QUEUED, chain=link
            )
            assert await self.tasks.add_step(start)
            self.before = await self._done(self.shop.drafter)
            assert await self.tasks.add_step(self._task(1))
        run_id = await _run(self.shop, self.agent, "drafter" if self.chain is None else "checker")
        last = await self._done(self.agent, run_id)
        review = ChainReview(
            uuid4(), None if self.chain is None else self.chain.chain_id, self.first, last,
            self.at + timedelta(minutes=round_no), verdict, None if verdict is None else "Summary.", points,
            skipped=skipped, untrusted=True, round=round_no,
            agent_id=self.agent if self.chain is None else None,
        )  # fmt: skip
        assert await self.reviews.add(review)
        self.rounds.append(review)
        self.runs.append(run_id)
        return review

    async def decide(self, decision: ResultDecision, by: str = PERSON) -> None:
        assert await self.reviews.decide(self.rounds[-1].review_id, decision, by=by, at=self.at + HOUR)

    async def boards_version(self, refused: str | None = None) -> None:
        fixes, review_id = BoardFixes(self.shop.db.scoped(TENANT, SHOP)), self.rounds[-1].review_id
        assert await fixes.start(review_id, read_outside=False, at=self.at)
        assert await fixes.finish(
            BoardFix(review_id, self.at, self.at, "Final", "Better.", refused, read_outside=False)
        )


async def _facts(shop: Shop, workspace: UUID = SHOP) -> list[WorkFact]:
    return await LessonWork(shop.db.scoped(TENANT, workspace)).facts()


@pytest.mark.parametrize("chained", [True, False])
@pytest.mark.parametrize(
    ("last", "decision", "by"),
    [
        (READY, ResultDecision.ACCEPTED, BOARD_ACTOR),  # fixed by the agent, and the Board accepted it
        (READY, ResultDecision.ACCEPTED, PERSON),
        (NEEDS, ResultDecision.ACCEPTED, PERSON),
        (NEEDS, ResultDecision.SET_ASIDE, PERSON),
        (NEEDS, None, ""),  # still waits for a person
        (None, None, ""),  # the last round was not reviewed
    ],
)
def test_a_run_sent_back_is_one_correction_by_the_reviewer_whoever_decided_it_later(
    test_db: ScratchDb,
    chained: bool,
    last: ReviewVerdict | None,
    decision: ResultDecision | None,
    by: str,
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            chain = await _chain(shop) if chained else None
            result = Result(shop, DAY1, chain)
            await result.reviewed(NEEDS, "First point.")
            await result.reviewed(NEEDS, "Second point.")
            skipped = "review.customer_data" if last is None else None
            await result.reviewed(last, *(["Third point."] if last is NEEDS else []), skipped=skipped)
            if decision is not None:
                await result.decide(decision, by)
            newest = result.rounds[2 if last is NEEDS else 1]  # the newest round with points
            target = agent_target(shop.drafter) if chain is None else str(chain.chain_id)
            role = "role:drafter" if chain is None else "role:checker"
            assert await _facts(shop) == [
                WorkFact(
                    None, newest.review_id, role, target, Outcome.SENT_BACK, REVIEWER, newest.created_at,
                    newest.points,
                )
            ]  # fmt: skip
            assert await _facts(shop, OTHER) == []  # never seen from another workspace

    run(body())


def test_a_remark_on_a_later_ready_round_is_not_the_correction(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            result = Result(shop, DAY1)
            sent_back = await result.reviewed(NEEDS, "Name the source.")
            await result.reviewed(READY, "A shorter title would be nice.")
            await result.decide(ResultDecision.ACCEPTED)
            (fact,) = await _facts(shop)
            assert (fact.review_id, fact.points) == (sent_back.review_id, ("Name the source.",))

    run(body())


def test_a_result_the_board_finished_itself_is_one_correction(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            result = Result(shop, DAY1)
            for n in range(1, 4):
                await result.reviewed(NEEDS, f"Point {n}.")
            await result.boards_version()
            await result.decide(ResultDecision.FIXED, BOARD_ACTOR)
            (fact,) = await _facts(shop)
            assert (fact.outcome, fact.by, fact.points) == (Outcome.SENT_BACK, REVIEWER, ("Point 3.",))

    run(body())


def test_a_single_agents_result_never_sent_back_counts_as_a_chains_does(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            cases: list[tuple[ReviewVerdict | None, ResultDecision | None, str]] = [
                (READY, ResultDecision.ACCEPTED, BOARD_ACTOR),  # says nothing
                (READY, None, ""),  # nor does one that waits
                (READY, ResultDecision.ACCEPTED, PERSON),
                (READY, ResultDecision.SET_ASIDE, PERSON),
                (ReviewVerdict.DO_NOT_USE, None, ""),
                (None, ResultDecision.SET_ASIDE, PERSON),
            ]
            seen: dict[UUID, int] = {}
            for n, (verdict, decision, by) in enumerate(cases):
                result = Result(shop, DAY1 + n * HOUR)
                # Points on a review that was skipped (nothing in the app keeps any) are never used.
                points = () if verdict is READY else ("Words.",)
                skipped = "review.customer_data" if verdict is None else None
                review = await result.reviewed(verdict, *points, skipped=skipped)
                seen[review.review_id] = n
                if decision is not None:
                    await result.decide(decision, by)
            found = {seen[f.review_id]: f for f in await _facts(shop) if f.review_id is not None}
            assert {n: (f.outcome, f.by, f.points) for n, f in found.items()} == {
                2: (Outcome.ACCEPTED, PERSON, ()),
                3: (Outcome.SENT_BACK, PERSON, ()),
                4: (Outcome.SENT_BACK, REVIEWER, ("Words.",)),
                5: (Outcome.SENT_BACK, PERSON, ()),
            }

    run(body())


def test_three_sent_back_results_suggest_a_lesson_only_a_person_can_accept(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            going = Result(shop, DAY1)
            await going.reviewed(NEEDS, "Old point.")
            await going.reviewed(NEEDS, "Say the date.")
            await going.reviewed(READY)
            await going.decide(ResultDecision.ACCEPTED, BOARD_ACTOR)
            assert await _round(shop, DAY1 + 2 * HOUR) == 0  # three rounds are one correction, not three
            aside = Result(shop, DAY1 + HOUR)
            await aside.reviewed(READY)
            await aside.decide(ResultDecision.SET_ASIDE)
            late = Result(shop, DAY2)
            await late.reviewed(NEEDS, "Cite every price.")
            assert await _round(shop, DAY2 + HOUR) == 1
            (lesson,) = await _lessons(shop)
            assert (lesson.status, lesson.trust, lesson.text, lesson.applies_to, lesson.clicks) == (
                "candidate", "untrusted", "Cite every price.", "role:drafter", 3,
            )  # fmt: skip

            # Its newer round takes the older one's place: still three corrections, not four.
            await late.reviewed(NEEDS, "Cite every price and date.")
            assert await _round(shop, DAY2 + 2 * HOUR) == 0
            assert [x.clicks for x in await _lessons(shop)] == [3]
            _, items = await shop.desk.evidence(SHOP, OWNER, lesson.id)
            assert [(x.by, x.verdict, x.points) for x in items if isinstance(x, WorkItem)] == [
                (REVIEWER, "needs_changes", ("Cite every price and date.",)),
                (PERSON, "set_aside", ()),
                (REVIEWER, "needs_changes", ("Say the date.",)),
            ]

            # The Board can do nothing with it, whatever it signs; an admin may not accept its words either.
            shop.clock.at = DAY3
            signed: dict[str, object] = {"ok": accept_purpose(lesson.id, None)}
            for refused in (
                await shop.desk.accept(SHOP, BOARD, lesson.id, None, signed),
                await shop.desk.switch_on(SHOP, BOARD, lesson.id),
                await shop.desk.teach(SHOP, BOARD, "role:drafter", "Be brief."),
            ):
                assert refused.verdict is LessonVerdict.NOT_ALLOWED
            assert (await shop.desk.accept_options(SHOP, BOARD, lesson.id, None))[0] is (
                LessonVerdict.NOT_ALLOWED
            )
            by_admin = await shop.desk.accept(SHOP, ADMIN, lesson.id, None, signed)
            assert by_admin.verdict is LessonVerdict.OWNER_PASSKEY
            assert [x.status for x in await _lessons(shop)] == ["candidate"]
            by_owner = await shop.desk.accept(SHOP, OWNER, lesson.id, None, signed)
            assert by_owner.verdict is LessonVerdict.DONE

    run(body())


def test_a_trusted_suggestion_is_not_the_boards_to_accept_either(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            for at in (DAY1, DAY1 + HOUR, DAY2):  # no point passes the filter: our own template
                await Result(shop, at).reviewed(NEEDS, "Read www.example.com first.")
            assert await _round(shop, DAY2 + HOUR) == 1
            (lesson,) = await _lessons(shop)
            assert lesson.trust == "trusted"
            assert lesson.text.startswith("3 results of this agent's own scheduled work were sent back")
            assert lesson.group_hash == WorkKey("chain.review", "role:drafter", f"agent:{shop.drafter}").hash
            refused = await shop.desk.accept(SHOP, BOARD, lesson.id, None)
            assert refused.verdict is LessonVerdict.NOT_ALLOWED
            assert (await shop.desk.accept(SHOP, ADMIN, lesson.id, None)).verdict is LessonVerdict.DONE

    run(body())


def test_only_a_persons_decision_on_the_agents_own_words_grades_a_lesson(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            taught = (await shop.desk.teach(SHOP, ADMIN, "role:drafter", "Keep posts short.")).lesson
            assert taught is not None
            work, ledger = LessonWork(db.scoped(TENANT, SHOP)), Ledger(db, TENANT)
            effects: list[tuple[str, UUID, str | None]] = []

            async def graded(name: str, result: Result, effect: str | None) -> None:
                audit = ledger.chained(
                    AuditDraft(
                        at=DAY1, actor="system:runner", action="lesson.given", outcome=AuditOutcome.INFO,
                        reason_code="lesson.given", correlation_id=uuid4(), project_id=SHOP,
                    )
                )  # fmt: skip
                assert await work.give(result.runs[-1], [taught.id], at=DAY1, audits=[audit]) == 1
                effects.append((name, result.runs[-1], effect))

            for n, (decision, by, effect) in enumerate(
                [
                    (ResultDecision.ACCEPTED, BOARD_ACTOR, None),
                    (ResultDecision.ACCEPTED, PERSON, "helped"),
                    (ResultDecision.SET_ASIDE, PERSON, "contradicted"),
                ]
            ):
                result = Result(shop, DAY1 + n * HOUR)
                await result.reviewed(READY)
                await result.decide(decision, by)
                await graded(f"{decision.value} by {by}", result, effect)

            # After both fixes the Board wrote a version of its own, and a person decides.
            results = ChainResults(db, TENANT, clock=lambda: DAY3)
            for n, (refused, decision, effect) in enumerate(
                [
                    ("board.always_person", ResultDecision.ACCEPTED, None),  # the Board's words, not its
                    ("board.fix_checks", ResultDecision.ACCEPTED, "helped"),  # that version is never final
                    ("board.always_person", ResultDecision.SET_ASIDE, "contradicted"),
                ]
            ):
                result = Result(shop, DAY2 + n * HOUR)
                for _ in range(3):
                    await result.reviewed(NEEDS, "Point.")
                await result.boards_version(refused)
                await result.decide(decision)
                await graded(f"{refused} {decision.value}", result, effect)
                shown = next(
                    r for r in await results.listed(SHOP) if r.review.review_id == result.rounds[-1].review_id
                )
                if decision is ResultDecision.ACCEPTED:  # the page's rule and the grading's are one
                    assert (shown.boards_words is None) == (effect == "helped")

            so_far = {r.run_id: r.effect for r in await work.uncounted()}
            assert {name: so_far[run_id] for name, run_id, _ in effects} == {n: e for n, _, e in effects}
            await _round(shop, DAY3)
            lesson = next(x for x in await _lessons(shop) if x.id == taught.id)
            assert (lesson.helped, lesson.contradicted) == (2, 2)

    run(body())
