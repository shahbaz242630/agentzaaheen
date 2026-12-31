"""The project scorecard's rules: what is a pass, what is only a job, and what may be said of a role."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.policy.agents import SKIPPED_REASONS, RunRefusal
from agentzaaheen.core.sdk import RunOutcome
from agentzaaheen.core.store import (
    TASK_DECLINED,
    BoardFix,
    ChainReview,
    JobTask,
    ResultDecision,
    ReviewVerdict,
    TaskState,
)
from tools import project_scorecard_count as count
from tools.project_scorecard_count import Cell, Job, Result, RoleCard, cell_words, jobs_of, verdict_of

NOW = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
AGENT = UUID(int=7)
PIECE = UUID(int=1)


def task(**how: Any) -> JobTask:
    first: dict[str, Any] = {
        "piece": PIECE, "task_id": uuid4(), "agent_id": AGENT, "in_chain": False, "step": 0, "round": 1,
        "by_person": False, "state": TaskState.FINISHED, "outcome": "ok",
    }  # fmt: skip
    return JobTask(**{**first, **how})


def review(
    verdict: ReviewVerdict | None, round_no: int = 1, *, last: UUID | None = None, **how: Any
) -> ChainReview:
    return ChainReview(uuid4(), None, PIECE, last or uuid4(), NOW, verdict, round=round_no, **how)


def one(tasks: Sequence[JobTask], *reviews: ChainReview, fixes: dict[UUID, BoardFix] | None = None) -> Job:
    (job,) = jobs_of(tasks, {PIECE: reviews}, fixes or {})
    return job


NEEDS, READY = ReviewVerdict.NEEDS_CHANGES, ReviewVerdict.READY
SENT = ResultDecision.SENT_BACK
FAILED: dict[str, Any] = {"state": TaskState.FAILED, "outcome": "could_not_run", "code": "model.unreachable"}


def test_only_ready_from_the_board_is_a_pass() -> None:
    assert frozenset({Result.FIRST_TRY, Result.AFTER_FIX}) == count.PASSES
    assert one([task()], review(READY)).result is Result.FIRST_TRY
    fixed = one([task(), task(round=2)], review(READY, 2), review(NEEDS, decision=SENT))
    assert fixed.result is Result.AFTER_FIX
    assert fixed.verdicts == ((1, "needs_changes"), (2, "ready"))


def test_a_job_the_board_wrote_itself_is_tested_but_no_pass_and_its_cost_counts() -> None:
    third = review(NEEDS, 3, decision=ResultDecision.FIXED, cost_micro=20)
    job = one(
        [task(), task(round=2), task(round=3)],
        third,
        review(NEEDS, 2, decision=SENT, cost_micro=10),
        review(NEEDS, 1, decision=SENT, cost_micro=5),
        fixes={third.review_id: BoardFix(third.review_id, NOW, cost_micro=100)},
    )
    assert (job.result, job.board_cost_micro) == (Result.BOARD_WROTE, 135)
    card = RoleCard(here=True)
    card.add(job)
    assert cell_words(card) == "fail 0/1, 1 by the Board (small sample)"


@pytest.mark.parametrize(
    ("tasks", "reviews", "result", "code"),
    [
        ([task()], [review(NEEDS)], Result.TO_PERSON, "needs_changes"),
        ([task()], [review(ReviewVerdict.DO_NOT_USE)], Result.TO_PERSON, "do_not_use"),
        ([task()], [review(None, skipped="review.no_budget")], Result.NOT_JUDGED, "review.no_budget"),
        ([task()], [], Result.NOT_JUDGED, "no_review_kept"),
        ([task(by_person=True)], [], Result.NOT_JUDGED, "persons_own_task"),
        ([task(outcome="nothing_found")], [], Result.NOT_JUDGED, "nothing_found"),
        ([task(outcome="declined")], [], Result.NOT_JUDGED, "declined"),
        ([task(**FAILED)], [], Result.FAILED, "model.unreachable"),
        # A failed task stays failed, whatever a review or a kind outcome says.
        ([task(state=TaskState.FAILED)], [review(READY)], Result.FAILED, "ok"),
        ([task(state=TaskState.FAILED, outcome=None)], [], Result.FAILED, "no_code"),
        ([task(state=TaskState.FAILED, outcome=None, code="run.agent_off")], [], Result.NOT_STARTED,
         "run.agent_off"),
        ([task(state=TaskState.FAILED, outcome=None, code="source.not_connected")], [], Result.CANNOT_RUN,
         "source.not_connected"),
        ([task(state=TaskState.QUEUED, outcome=None)], [], Result.GOING, "no_code"),
        ([task(), task(round=2, state=TaskState.RUNNING, outcome=None)], [review(NEEDS, decision=SENT)],
         Result.GOING, "no_code"),
        # The fix ended and its review is not kept yet: the first round's verdict is not its verdict.
        ([task(), task(round=2)], [review(NEEDS, decision=SENT)], Result.NOT_JUDGED, "no_review_kept"),
        # Judged not ready once, then a fix that gave nothing: never "not tested".
        ([task(), task(round=2, outcome="declined")], [review(None, 2, skipped="review.fix_stopped")],
         Result.TO_PERSON, "declined"),
        ([task(), task(round=2)], [review(None, 2, skipped="review.fix_stopped")], Result.TO_PERSON,
         "review.fix_stopped"),
        ([task(), task(round=2, **FAILED)], [], Result.FAILED, "model.unreachable"),
    ],
)  # fmt: skip
def test_every_other_ending_is_no_pass(
    tasks: list[JobTask], reviews: list[ChainReview], result: Result, code: str
) -> None:
    job = one(tasks, *reviews)
    assert (job.result, job.code) == (result, code)
    assert job.result not in count.PASSES


def test_an_outcome_nobody_taught_it_is_shown_and_never_a_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    new = task(outcome="service_missing")
    assert one([new], review(READY)).result is Result.NOT_JUDGED
    assert one([new]).code == "service_missing"
    failed = task(state=TaskState.FAILED, outcome="service_missing", code="new.code")
    assert (one([failed]).result, one([failed]).code) == (Result.FAILED, "new.code")
    # One more line in the table is all it takes.
    monkeypatch.setattr(count, "ENDINGS", {**count.ENDINGS, "service_missing": Result.CANNOT_RUN})
    assert one([new]).result is one([failed]).result is Result.CANNOT_RUN


def test_the_table_knows_every_run_outcome_and_every_refusal_at_the_door() -> None:
    known = {*(o.value for o in RunOutcome), *(r.value for r in RunRefusal), *SKIPPED_REASONS, TASK_DECLINED}
    assert known <= set(count.ENDINGS)


def test_a_chains_last_step_is_judged_and_a_retry_is_the_same_job() -> None:
    writer, last = UUID(int=8), uuid4()
    tasks = [
        task(in_chain=True, by_person=True, **FAILED),
        task(in_chain=True, by_person=True),
        task(in_chain=True, by_person=True, step=1, agent_id=writer, task_id=last),
    ]
    scout, wrote = jobs_of(tasks, {PIECE: [review(READY, last=last, cost_micro=9)]}, {})
    assert (scout.agent_id, scout.result, scout.code) == (AGENT, Result.NOT_JUDGED, "earlier_chain_step")
    assert (wrote.agent_id, wrote.result, wrote.by_person) == (writer, Result.FIRST_TRY, True)
    assert (scout.board_cost_micro, wrote.board_cost_micro) == (0, 9)
    assert (scout.verdicts, wrote.verdicts) == ((), ((1, "ready"),))


def test_words_in_a_codes_place_and_a_customers_tool_name_are_never_shown() -> None:
    job = one([task(outcome="Dear Sir, call me", tools=("web.read", "mcp.my-shop.stock"))])
    assert job.code == "unreadable_code"
    assert job.tools == {"web.read", "an added tool"}
    assert count.shown_code("a" * 101) == "unreadable_code"
    assert count.shown_code("run.needs_a_look.loop.bad_marker") == "run.needs_a_look.loop.bad_marker"


# ---- what may be said of a role


def card(*results: Result, **how: Any) -> RoleCard:
    made = RoleCard(**{"here": True, "switched_on": True, **how})
    for result in results:
        done = None if result is Result.GOING else result not in {Result.FAILED, Result.CANNOT_RUN}
        made.add(Job(AGENT, False, result, done, "some.code"))
    return made


GOOD = [Result.FIRST_TRY] * 5


@pytest.mark.parametrize(
    ("made", "cell", "words"),
    [
        (card(*GOOD), Cell.PASS, "pass 5/5"),
        (card(Result.AFTER_FIX), Cell.PASS, "pass 1/1 (small sample)"),
        (card(*GOOD, Result.FAILED), Cell.FAIL, "fail 5/6"),
        (card(*GOOD, Result.CANNOT_RUN), Cell.PASS, "pass 5/5, 1 could not run"),
        (card(Result.NOT_JUDGED), Cell.NOT_TESTED, "not tested (1 job, none judged)"),
        (card(Result.GOING, Result.NOT_STARTED), Cell.NOT_TESTED, "not tested (2 jobs, none judged)"),
        (card(), Cell.NOT_TESTED, "not tested (no jobs)"),
        (card(switched_on=False), Cell.NOT_TESTED, "not tested (switched off)"),
        (RoleCard(), Cell.NOT_TESTED, "not tested (no such agent)"),
        (card(Result.CANNOT_RUN), Cell.CANNOT_RUN, "cannot run here (a service not connected)"),
        (
            card(lacks_all=True, missing=("github",)),
            Cell.CANNOT_RUN,
            "cannot run here (github not connected)",
        ),
        # It did answer here, so it can run: only nobody judged it.
        (card(Result.NOT_JUDGED, lacks_all=True), Cell.NOT_TESTED, "not tested (1 job, none judged)"),
    ],
)
def test_a_cell_always_says_what_it_rests_on(made: RoleCard, cell: Cell, words: str) -> None:
    assert (made.cell, cell_words(made)) == (cell, words)


def test_passes_everywhere_needs_every_project_tested_and_passed() -> None:
    good, few = card(*GOOD), card(Result.FIRST_TRY)
    assert verdict_of({"cafe": good, "shop": good}) == "passes everywhere"
    assert verdict_of({"cafe": good, "shop": few}) == "passes everywhere (small sample)"
    assert verdict_of({"cafe": good}) == "passes in the one project named"
    assert verdict_of({"cafe": good, "shop": card()}) == "passes only in cafe; not tested in shop"
    others = {"cafe": card(Result.FAILED), "shop": card(Result.CANNOT_RUN), "farm": good}
    assert verdict_of(others) == "fails in cafe; passes only in farm; cannot run in shop"


def test_what_a_role_misses_is_told_by_its_tools() -> None:
    tools = {"github.read", "revenue.read", "web.search"}
    assert count.missing_for(tools, {"stripe"}) == ("github",)
    assert count.missing_for(tools, set()) == ("github", "paddle or revenuecat or stripe")
    assert not count.lacks_all(tools, {"stripe"})
    assert count.lacks_all(tools, {"gmail"})
    assert not count.lacks_all({"web.search"}, set())
