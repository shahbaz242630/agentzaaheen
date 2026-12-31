"""The project scorecard's rules: what a job is, when it is a pass, and what may be said of a role.

Pure code over what :mod:`tools.project_scorecard` read: no database, no model, no words of a task or answer.

**A job** is one piece of work of one agent: a task a person gave, a task its own schedule gave together with
each time the Board had it done again, or one step of one run of an agent chain (a step tried again is the
same job).

**A pass** (:data:`PASSES`, the only place that says so): the job finished without failure **and** the Board
said ready, at the first try or after the agent's own fix. A job the Board rewrote itself is not a pass.

**Tested** (:data:`TESTED`) means a job showed something about the agent: it passed, failed, was judged not
ready, or had to be rewritten by the Board. Anything else (nobody judged it, it never began, it still runs)
is counted and shown, but it is never a pass and never makes a role "tested". The Board does not review a
person's own tasks nor a chain's earlier steps, so those can show a failure but never a pass.

**A project's cell** for a role says "pass" only when every tested job passed; the counts are always there.

To teach it a new outcome or code, add one line to :data:`ENDINGS`; to say which connection a tool needs, one
line to :data:`NEEDS`.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

from agentzaaheen.core.runner.chains import FIX_STOPPED
from agentzaaheen.core.store import BoardFix, ChainReview, JobTask, ResultDecision, ReviewVerdict, TaskState


class Result(StrEnum):
    """How one job came out."""

    FIRST_TRY = "ready_first_time"
    AFTER_FIX = "ready_after_fix"
    BOARD_WROTE = "finished_by_board"
    TO_PERSON = "left_to_person"
    FAILED = "failed"
    NOT_JUDGED = "not_judged"
    CANNOT_RUN = "cannot_run_here"
    NOT_STARTED = "not_started"
    GOING = "still_going"


PASSES = frozenset({Result.FIRST_TRY, Result.AFTER_FIX})
TESTED = PASSES | {Result.BOARD_WROTE, Result.TO_PERSON, Result.FAILED}
SMALL_SAMPLE = 5  # fewer tested jobs than this is said to be a small sample

# What a task's code or outcome says about its job: the code is looked up first, then the outcome. ``None``:
# it answered, so the Board's review decides. One in neither is a failure if the task failed; if it finished,
# it is "not judged" and its name is shown.
ENDINGS: Mapping[str, Result | None] = {
    "ok": None,
    "nothing_found": Result.NOT_JUDGED,
    "declined": Result.NOT_JUDGED,  # the agent said it is outside its job card
    "could_not_run": Result.FAILED,
    "budget_exceeded": Result.FAILED,
    "denied": Result.NOT_STARTED,
    "source.not_connected": Result.CANNOT_RUN,
    # The job's door said no before the agent began: a switch or a cap, nothing the agent did.
    "run.stop_all": Result.NOT_STARTED,
    "run.workspace_frozen": Result.NOT_STARTED,
    "run.agent_paused": Result.NOT_STARTED,
    "run.no_agent": Result.NOT_STARTED,
    "run.agent_off": Result.NOT_STARTED,
    "run.workspace_off": Result.NOT_STARTED,
    "run.no_workspace_cap": Result.NOT_STARTED,
    "run.no_agent_cap": Result.NOT_STARTED,
    "run.workspace_cap_used": Result.NOT_STARTED,
    "run.agent_cap_used": Result.NOT_STARTED,
}

# The connections that serve a tool: any one of them is enough. Only services each project connects itself;
# a shared account (uptime, scheduled jobs) cannot be told from here, so it is never called missing.
_REVENUE = frozenset({"paddle", "stripe", "revenuecat"})
_MAIL = frozenset({"gmail", "outlook"})
NEEDS: Mapping[str, frozenset[str]] = {
    "github.read": frozenset({"github"}),
    "paddle.read": frozenset({"paddle"}),
    "supabase.read": frozenset({"supabase"}),
    "revenue.read": _REVENUE,
    "email.read": _MAIL,
    "email.draft": _MAIL,
}
# Tools whose names are our own. Any other was added by a customer, whose words are never printed.
OUR_TOOLS = frozenset(NEEDS) | {"web.search", "web.read", "folder.search", "findings.read"}
ADDED_TOOL = "an added tool"

_CODE = re.compile(r"[a-z0-9_]+([.-][a-z0-9_]+)*")
MAX_CODE = 100
UNREADABLE = "unreadable_code"
NO_CODE = "no_code"
# Why a finished job was not judged, when no review says why.
PERSONS_OWN = "persons_own_task"
EARLIER_STEP = "earlier_chain_step"
NO_REVIEW = "no_review_kept"


def shown_code(code: str | None) -> str:
    """The code if it has a code's shape, so free text in its place is never printed."""
    if code is None:
        return NO_CODE
    return code if len(code) <= MAX_CODE and _CODE.fullmatch(code) else UNREADABLE


def shown_tool(name: str) -> str:
    """Our own tool's name; :data:`ADDED_TOOL` for any other."""
    return name if name in OUR_TOOLS else ADDED_TOOL


def missing_for(tools: Collection[str], connected: Collection[str]) -> tuple[str, ...]:
    """The role's services this project has no connection for, like ``github`` or ``gmail or outlook``."""
    needed = {NEEDS[t] for t in tools if t in NEEDS}
    return tuple(sorted(" or ".join(sorted(any_of)) for any_of in needed if not any_of & set(connected)))


def lacks_all(tools: Collection[str], connected: Collection[str]) -> bool:
    """Whether the role reads services and this project has none of them."""
    needed = {NEEDS[t] for t in tools if t in NEEDS}
    return bool(needed) and all(not any_of & set(connected) for any_of in needed)


# ---- one job


@dataclass(frozen=True)
class Job:
    """One job of one agent, as it came out."""

    agent_id: UUID
    by_person: bool
    result: Result
    finished: bool | None  # its newest task finished, failed, or (``None``) still waits or runs
    code: str | None = None  # why, when it is no pass
    tools: frozenset[str] = frozenset()
    verdicts: tuple[tuple[int, str], ...] = ()  # each round's verdict, or why it was not reviewed
    board_cost_micro: int = 0


def _judged(newest: JobTask, reviews: Sequence[ChainReview], *, judged_step: bool) -> tuple[Result, str]:
    """What the Board made of a finished answer (``reviews``: the newest round first)."""
    if not judged_step or not reviews or reviews[0].round < newest.round:
        persons = PERSONS_OWN if newest.by_person and not newest.in_chain else NO_REVIEW
        return Result.NOT_JUDGED, persons if judged_step else EARLIER_STEP
    review = reviews[0]
    if review.decision is ResultDecision.FIXED:
        return Result.BOARD_WROTE, Result.BOARD_WROTE.value
    if review.verdict is ReviewVerdict.READY:
        passed = Result.FIRST_TRY if review.round == 1 else Result.AFTER_FIX
        return passed, review.verdict.value
    if review.verdict is not None:
        return Result.TO_PERSON, review.verdict.value
    stopped = review.skipped == FIX_STOPPED  # it was judged not ready, and its fix came to nothing
    return Result.TO_PERSON if stopped else Result.NOT_JUDGED, shown_code(review.skipped)


def _came_out(tasks: Sequence[JobTask], reviews: Sequence[ChainReview], *, judged_step: bool) -> Job:
    newest = tasks[-1]
    ended = newest.state in {TaskState.FINISHED, TaskState.FAILED}
    failed = newest.state is TaskState.FAILED
    known = next((k for k in (newest.code, newest.outcome) if k in ENDINGS), None)
    result: Result | None
    code = shown_code(newest.code or newest.outcome)
    if not ended:
        result = Result.GOING
    elif known is None:
        result = Result.FAILED if failed else Result.NOT_JUDGED
    else:
        result = ENDINGS[known]
        if result is None and failed:  # a failed task is never left to a review
            result = Result.FAILED
    if result is None:
        result, code = _judged(newest, reviews, judged_step=judged_step)
    elif ended and newest.round > 1 and result is not Result.FAILED:
        result = Result.TO_PERSON  # judged not ready before, and the fix gave nothing to judge
    return Job(
        agent_id=newest.agent_id,
        by_person=newest.by_person,
        result=result,
        finished=None if not ended else not failed,
        code=code,
        tools=frozenset(shown_tool(name) for task in tasks for name in task.tools),
    )


def jobs_of(
    tasks: Iterable[JobTask],
    reviews: Mapping[UUID, Sequence[ChainReview]],
    fixes: Mapping[UUID, BoardFix],
) -> list[Job]:
    """Every job in ``tasks`` (oldest first), with the reviews of its piece of work (newest round first)."""
    pieces: dict[UUID, dict[int, list[JobTask]]] = {}
    for task in tasks:
        pieces.setdefault(task.piece, {}).setdefault(task.step, []).append(task)
    out: list[Job] = []
    for piece, steps in pieces.items():
        kept = reviews.get(piece, ())
        reviewed = {r.last_task for r in kept}
        # The Board reads a chain's last step only; with no review yet, that is the step it got to.
        last = max(
            (s for s, of in steps.items() if any(t.task_id in reviewed for t in of)), default=max(steps)
        )
        for step, of_step in steps.items():
            job = _came_out(of_step, kept, judged_step=step == last)
            out.append(_with_board(job, kept, fixes) if step == last else job)
    return out


def _with_board(job: Job, reviews: Sequence[ChainReview], fixes: Mapping[UUID, BoardFix]) -> Job:
    """The job with what each round's review said, and what the reviews and the Board's own version cost."""
    said = tuple(
        (r.round, shown_code(r.skipped) if r.verdict is None else r.verdict.value) for r in reversed(reviews)
    )
    cost = sum(r.cost_micro + (fixes[r.review_id].cost_micro if r.review_id in fixes else 0) for r in reviews)
    return Job(
        job.agent_id, job.by_person, job.result, job.finished, job.code, job.tools, said, cost
    )  # fmt: skip


# ---- one role in one project


class Cell(StrEnum):
    """What one project shows about one role."""

    PASS = "pass"  # noqa: S105  # nosec B105  # a verdict, not a password
    FAIL = "fail"
    NOT_TESTED = "not tested"
    CANNOT_RUN = "cannot run here"


@dataclass
class Side:
    """The jobs begun one way: by the agent's own schedule or chain, or by a person."""

    results: Counter[Result] = field(default_factory=Counter)
    finished: int = 0
    failed: int = 0
    failure_codes: Counter[str] = field(default_factory=Counter)

    def add(self, job: Job) -> None:
        """Count one job."""
        self.results[job.result] += 1
        self.finished += job.finished is True
        if job.finished is False:
            self.failed += 1
            self.failure_codes[job.code or NO_CODE] += 1

    @property
    def jobs(self) -> int:
        """How many there were."""
        return sum(self.results.values())


@dataclass
class RoleCard:
    """One role in one project: every job of the window, counted."""

    here: bool = False  # the project has this agent
    switched_on: bool = False
    missing: tuple[str, ...] = ()  # services its job card reads that this project has not connected
    lacks_all: bool = False
    by_itself: Side = field(default_factory=Side)
    by_person: Side = field(default_factory=Side)
    tools: Counter[str] = field(default_factory=Counter)  # in how many jobs each tool answered
    verdicts: Counter[tuple[int, str]] = field(default_factory=Counter)
    not_judged: Counter[str] = field(default_factory=Counter)
    board_cost_micro: int = 0

    def add(self, job: Job) -> None:
        """Count one job."""
        (self.by_person if job.by_person else self.by_itself).add(job)
        self.tools.update(job.tools)
        self.verdicts.update(job.verdicts)
        self.board_cost_micro += job.board_cost_micro
        if job.result is Result.NOT_JUDGED:
            self.not_judged[job.code or NO_CODE] += 1

    def count(self, results: Collection[Result]) -> int:
        """How many jobs came out one of these ways, whoever began them."""
        return sum(side.results[r] for side in (self.by_itself, self.by_person) for r in results)

    @property
    def tested(self) -> int:
        """The jobs that showed something about the agent."""
        return self.count(TESTED)

    @property
    def passed(self) -> int:
        """The jobs that passed."""
        return self.count(PASSES)

    @property
    def cell(self) -> Cell:
        """Pass only when every tested job passed; no tested job is never a pass."""
        if self.tested:
            return Cell.PASS if self.passed == self.tested else Cell.FAIL
        never_ran = self.here and self.lacks_all and not self.by_itself.finished + self.by_person.finished
        return Cell.CANNOT_RUN if self.count({Result.CANNOT_RUN}) or never_ran else Cell.NOT_TESTED


def cell_words(card: RoleCard) -> str:
    """The cell as shown: its verdict, always with the count it rests on."""
    if card.tested:
        words = f"{card.cell.value} {card.passed}/{card.tested}"
        wrote = card.count({Result.BOARD_WROTE})
        words += f", {wrote} by the Board" if wrote else ""
        stuck = card.count({Result.CANNOT_RUN})
        words += f", {stuck} could not run" if stuck else ""
        return words + (" (small sample)" if card.tested < SMALL_SAMPLE else "")
    if card.cell is Cell.CANNOT_RUN:
        return f"{card.cell.value} ({', '.join(card.missing) or 'a service'} not connected)"
    if not card.here:
        return f"{card.cell.value} (no such agent)"
    jobs = card.by_itself.jobs + card.by_person.jobs
    if jobs:
        return f"{card.cell.value} ({jobs} job{'' if jobs == 1 else 's'}, none judged)"
    return f"{card.cell.value} ({'no jobs' if card.switched_on else 'switched off'})"


def verdict_of(cards: Mapping[str, RoleCard]) -> str:
    """One role's verdict over the projects named; "passes everywhere" only if each tested it and passed."""
    where = {cell: [slug for slug, card in cards.items() if card.cell is cell] for cell in Cell}
    if len(where[Cell.PASS]) == len(cards):
        small = any(card.tested < SMALL_SAMPLE for card in cards.values())
        words = "passes everywhere" if len(cards) > 1 else "passes in the one project named"
        return words + (" (small sample)" if small else "")
    parts = [
        f"{said} in {', '.join(where[cell])}"
        for cell, said in (
            (Cell.FAIL, "fails"),
            (Cell.PASS, "passes only"),
            (Cell.NOT_TESTED, "not tested"),
            (Cell.CANNOT_RUN, "cannot run"),
        )
        if where[cell]
    ]
    return "; ".join(parts)
