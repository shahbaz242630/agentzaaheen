"""The project scorecard's rules: what a job is, how it came out and when it is a pass.

Pure code over what :mod:`tools.project_scorecard` read: no database, no model, no words of a task or answer.
What may be said of a role over all its jobs is :mod:`tools.project_scorecard_cells`.

**A job** is one piece of work of one agent: a task a person gave, a task its own schedule gave together with
each time the Board had it done again, or one step of one run of an agent chain (a step tried again is the
same job, and its retries are counted).

**A pass** (:data:`PASSES`, the only place that says so): the job finished without failure **and** the Board
said ready **with no points**, at the first try or after the agent's own fix, **and** no person set the result
aside. The Board itself accepts nothing less. A job the Board rewrote itself is not a pass.

**Tested** (:data:`TESTED`) means a job showed something about the agent: it passed, failed, was judged not
ready, or had to be rewritten by the Board. Once a round was judged not ready, the job stays tested, whatever
became of its fix: a fix nobody judged is never "nobody judged it". Anything else (nobody judged it, it never
began, an app restart cut it off, it still runs) is counted and shown, but it is never a pass and never makes
a role "tested". The Board does not review a person's own tasks nor a chain's earlier steps, so those can show
a failure but never a pass.

To teach it a new outcome or code, add one line to :data:`ENDINGS`; to say which connection a tool needs, one
line to :data:`NEEDS`.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from uuid import UUID

from agentzaaheen.core.api.findings_reads import FINDINGS_READ
from agentzaaheen.core.api.folder_passages import FOLDER_SEARCH
from agentzaaheen.core.store import (
    TASK_INTERRUPTED,
    BoardFix,
    ChainReview,
    JobTask,
    ResultDecision,
    ReviewVerdict,
    TaskState,
)
from tools.dashboard import agent_tools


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
    INTERRUPTED = "cut_off_by_restart"
    GOING = "still_going"


PASSES = frozenset({Result.FIRST_TRY, Result.AFTER_FIX})
TESTED = PASSES | {Result.BOARD_WROTE, Result.TO_PERSON, Result.FAILED}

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
    TASK_INTERRUPTED: Result.INTERRUPTED,  # the app stopped while it waited or ran: nothing the agent did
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
OUR_TOOLS = frozenset(agent_tools(search=True)) | {FOLDER_SEARCH}
ADDED_TOOL = "an added tool"

_CODE = re.compile(r"[a-z0-9_]+([.-][a-z0-9_]+)*")
MAX_CODE = 100
UNREADABLE = "unreadable_code"
NO_CODE = "no_code"
# Why a finished job was not judged, when no review says why.
PERSONS_OWN = "persons_own_task"
EARLIER_STEP = "earlier_chain_step"
NO_REVIEW = "no_review_kept"
CHAIN_STOPPED = "chain_stopped_early"  # the run ended before its last step, the only one the Board reads
MIN_CHAIN_STEPS = 2
# Why a "ready" is not a pass.
WITH_POINTS = "ready_with_points"
SET_ASIDE = "set_aside_by_person"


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
    """Whether every source of facts on the role's card is a service this project has not connected.

    The team's own findings are notes, not a source. A source no connection here speaks for (the web, the
    project's folders, the watch's checks, an added tool) may work, so a role with one is never cut off.
    """
    sources = set(tools) - {FINDINGS_READ}
    return bool(sources) and all(t in NEEDS and not NEEDS[t] & set(connected) for t in sources)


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
    retries: int = 0  # times a chain's step was tried again before it answered, within one round


def _said(review: ChainReview) -> str:
    """What one round's review said, or why there was none."""
    if review.verdict is None:
        return shown_code(review.skipped)
    return WITH_POINTS if review.verdict is ReviewVerdict.READY and review.points else review.verdict.value


def _unjudged(newest: JobTask) -> str:
    """Why no review was kept for the step the Board would read."""
    if newest.in_chain:
        return CHAIN_STOPPED if newest.step + 1 < max(newest.chain_steps, MIN_CHAIN_STEPS) else NO_REVIEW
    return PERSONS_OWN if newest.by_person else NO_REVIEW


def _judged(newest: JobTask, reviews: Sequence[ChainReview]) -> tuple[Result, str]:
    """What the Board made of a finished answer (``reviews``: the newest round first)."""
    review = reviews[0] if reviews and reviews[0].round >= newest.round else None
    if review is None:
        return Result.NOT_JUDGED, NO_REVIEW if newest.round > 1 else _unjudged(newest)
    said = _said(review)
    if review.decision is ResultDecision.FIXED:
        return Result.BOARD_WROTE, Result.BOARD_WROTE.value
    if review.verdict is None:
        return Result.NOT_JUDGED, said
    if said != ReviewVerdict.READY.value:
        return Result.TO_PERSON, said
    if review.decision is ResultDecision.SET_ASIDE:
        return Result.TO_PERSON, SET_ASIDE
    return Result.FIRST_TRY if review.round == 1 else Result.AFTER_FIX, said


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
        result, code = _judged(newest, reviews) if judged_step else (Result.NOT_JUDGED, EARLIER_STEP)
    if newest.round > 1 and result not in TESTED and result is not Result.GOING:
        result = Result.TO_PERSON  # the Board judged it not ready before, and never said ready since
    return Job(
        agent_id=newest.agent_id,
        by_person=newest.by_person,
        result=result,
        finished=None if not ended else not failed,
        code=code,
        tools=frozenset(shown_tool(name) for task in tasks for name in task.tools),
        retries=len(tasks) - len({task.round for task in tasks}),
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
    said = tuple((r.round, _said(r)) for r in reversed(reviews))
    cost = sum(r.cost_micro + (fixes[r.review_id].cost_micro if r.review_id in fixes else 0) for r in reviews)
    return replace(job, verdicts=said, board_cost_micro=cost)
