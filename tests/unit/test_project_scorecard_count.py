"""The project scorecard's rules: what is a pass, what is only a job, and what may be said of a role."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.policy.agents import SKIPPED_REASONS, RunRefusal
from agentzaaheen.core.registry.roles import load_roles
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
from agentzaaheen.plugins.roles import STARTER_ROLES
from tools import project_scorecard_count as count
from tools.project_scorecard_cells import Cell, RoleCard, cell_words, verdict_of
from tools.project_scorecard_count import Job, Result, jobs_of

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
        # Judged not ready, and then no verdict on the fix: that is never "nobody judged it".
        ([task(), task(round=2)], [review(NEEDS, decision=SENT)], Result.TO_PERSON, "no_review_kept"),
        *(
            ([task(), task(round=2)], [review(None, 2, skipped=code), review(NEEDS, decision=SENT)],
             Result.TO_PERSON, code)
            for code in ("review.daily_cap", "review.no_budget", "review.unreachable", "review.cut_off")
        ),
        # Ready, but with points or put aside by a person: the Board itself would not accept it either.
        ([task()], [review(READY, points=("Add a date.",))], Result.TO_PERSON, "ready_with_points"),
        ([task()], [review(READY, decision=ResultDecision.SET_ASIDE)], Result.TO_PERSON,
         "set_aside_by_person"),
        # The app stopped while it worked: nothing the agent did.
        ([task(state=TaskState.FAILED, outcome=None, code="task.interrupted")], [], Result.INTERRUPTED,
         "task.interrupted"),
        ([task(), task(round=2, state=TaskState.FAILED, outcome=None, code="task.interrupted")],
         [review(NEEDS, decision=SENT)], Result.TO_PERSON, "task.interrupted"),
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


def test_a_step_that_passed_on_its_second_try_is_one_job_and_says_so() -> None:
    last = uuid4()
    tasks = [
        task(in_chain=True),
        task(in_chain=True, step=1, **FAILED),
        task(in_chain=True, step=1, task_id=last),
        task(in_chain=True, step=1, round=2),
    ]
    first, wrote = jobs_of(tasks[:3], {PIECE: [review(READY, last=last)]}, {})
    assert (first.retries, wrote.retries, wrote.result) == (0, 1, Result.FIRST_TRY)
    made = RoleCard(here=True)
    made.add(wrote)
    assert cell_words(made) == "pass 1/1, 1 on a retry (small sample)"
    # Done again for the Board is a round, not a retry.
    assert jobs_of(tasks, {PIECE: [review(READY, 2)]}, {})[1].retries == 1


@pytest.mark.parametrize(
    ("got_to", "steps", "code"),
    [(0, 3, "chain_stopped_early"), (0, 0, "chain_stopped_early"), (1, 3, "chain_stopped_early"),
     (1, 2, "no_review_kept")],
)  # fmt: skip
def test_a_chain_that_stopped_half_way_says_so(got_to: int, steps: int, code: str) -> None:
    tasks = [task(in_chain=True, step=n, chain_steps=steps) for n in range(got_to + 1)]
    *earlier, last = jobs_of(tasks, {}, {})
    assert (last.result, last.code) == (Result.NOT_JUDGED, code)
    assert {j.code for j in earlier} <= {"earlier_chain_step"}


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
        done = None if result is Result.GOING else result not in {
            Result.FAILED, Result.CANNOT_RUN, Result.NOT_STARTED, Result.INTERRUPTED,
        }  # fmt: skip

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
        (card(*GOOD, *[Result.NOT_JUDGED] * 40), Cell.PASS, "pass 5/5, 40 not judged"),
        (card(*GOOD, Result.INTERRUPTED), Cell.PASS, "pass 5/5, 1 cut off by a restart"),
        (card(Result.INTERRUPTED), Cell.NOT_TESTED, "not tested (1 job, none judged)"),
        (card(*[Result.FAILED] * 5, missing=("github",)), Cell.FAIL, "fail 0/5 (github not connected)"),
        (card(*GOOD, missing=("github",)), Cell.PASS, "pass 5/5 (github not connected)"),
        (card(missing=("github",)), Cell.NOT_TESTED, "not tested (no jobs; github not connected)"),
        (
            card(watch_runs=Counter(nothing_found=287, ok=1)),
            Cell.NOT_TESTED,
            "not tested (288 watch runs, none judged)",
        ),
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
    assert verdict_of({"cafe": good, "shop": few}) == "passes everywhere (shop: small sample)"
    many = card(*GOOD, *[Result.NOT_JUDGED] * 6)
    bare = card(*GOOD, missing=("github",))
    assert verdict_of({"cafe": many, "shop": bare}) == (
        "passes everywhere (cafe: 6 not judged, 5 tested; shop: github not connected)"
    )
    assert verdict_of({"cafe": bare, "shop": card(Result.FAILED, missing=("github",))}) == (
        "fails in shop (small sample, github not connected); passes only in cafe (github not connected)"
    )
    assert verdict_of({"cafe": good}) == "passes in the one project named"
    assert verdict_of({"cafe": good, "shop": card()}) == "passes only in cafe; not tested in shop"
    others = {"cafe": card(Result.FAILED), "shop": card(Result.CANNOT_RUN), "farm": good}
    assert verdict_of(others) == "fails in cafe (small sample); passes only in farm; cannot run in shop"


def test_what_a_role_misses_is_told_by_its_tools() -> None:
    tools = {"github.read", "revenue.read", "web.search"}
    assert count.missing_for(tools, {"stripe"}) == ("github",)
    assert count.missing_for(tools, set()) == ("github", "paddle or revenuecat or stripe")


@pytest.mark.parametrize(
    ("role", "connected", "cannot"),
    [
        ("revenue-tracker", (), True),  # the team's notes are no source of numbers
        ("revenue-tracker", ("stripe",), False),
        ("code-reviewer", (), True),
        ("support-triage", (), False),  # its folders may hold what it needs
        ("developer", (), False),
        ("cost-watcher", (), False),
        ("monitoring", (), False),  # it watches with tools no connection here can speak for
        ("content-writer", (), False),
        ("head-of-operations", (), False),
        ("analytics", (), True),
        ("analytics", ("github",), False),
    ],
)
def test_a_role_cannot_run_only_when_every_source_on_its_card_is_unserved(
    role: str, connected: tuple[str, ...], cannot: bool
) -> None:
    pack = load_roles(STARTER_ROLES).get(role)
    assert pack is not None
    assert count.lacks_all(pack.tools, connected) is cannot


def test_every_tool_a_starter_card_names_is_known_as_our_own() -> None:
    named = {tool for pack in load_roles(STARTER_ROLES).packs for tool in pack.tools}
    assert {"uptime.read", "targets.read"} <= named
    assert named <= count.OUR_TOOLS
    assert set(count.NEEDS) <= count.OUR_TOOLS


def test_a_job_refused_before_it_began_is_not_counted_as_failed() -> None:
    made = card(Result.FAILED, Result.NOT_STARTED, Result.INTERRUPTED)
    assert made.by_itself.failed == 1
