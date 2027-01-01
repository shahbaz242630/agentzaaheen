"""An agent's scheduled result goes to the Board, back to the agent, or is finished by the Board (0079).

The owner's loop (23 Dec 2026, ADR-051): an agent wakes on its schedule, does its job, and the result goes to
the Board for review. :class:`AgentResults` is the code (never a model) that moves it along, for every
workspace and every kind of agent, after the task worker says a task ended:

- **Good**: the Board accepts it, a note says well done, and the agent sleeps until its next day.
- **Needs changes**: the Board sends it back and the same agent does the same task again, reading its last
  result and the reviewer's points as untrusted notes, twice at most. The database allows one task per round.
- **Still not good after both**: the Board writes the final version itself, once
  (:mod:`~agentzaaheen.core.runner.board_fix`), and code checks it.
- **Anything else** waits for a person on the Proposals tab, with why: the Board is off, over its day's limit
  or changed its model; customer data; spending, code, a client's message or something severe; a version or a
  fix that failed. Outside text (web pages, tools) stops nothing here, but the result stays marked untrusted.

Only tasks the agent's own schedule gave are reviewed (and their fixes); one a person gave is that person's
to read. A run that found nothing, or a task declined as not its job, has no result to review.

**A stop in the middle** never repeats a paid call: a review is asked once per round, the Board's version is
claimed before it is asked for, and :meth:`AgentResults.recover` (at start) gives what was cut off to a
person instead of asking again.

A result that is final is read in one place, where publishing will hook in: ``ChainResult.final``
(:mod:`agentzaaheen.core.policy.chain_results`). Nothing is published here.
Logs carry codes, counts and ids only.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol
from uuid import UUID, uuid4

from agentzaaheen.core.policy import AuditDraft, AuditOutcome
from agentzaaheen.core.runner.board_decide import FixStep, changes_needed
from agentzaaheen.core.runner.board_rounds import to_fix
from agentzaaheen.core.runner.chain_review import (
    VERDICT_WORDS,
    WHY_ON_PAGE,
    AgentReviewed,
    AgentWorkDone,
    agent_schedule_actor,
    given_inside,
)
from agentzaaheen.core.runner.chains import FIX_STOPPED, ChainData, StepAsker, StepEnd, handed_from
from agentzaaheen.core.runner.tool_loop import MAX_TASK_CHARS, Handed, SentBack
from agentzaaheen.core.runner.work_posts import WorkNote, WorkStep
from agentzaaheen.core.sdk import explain, get_logger, say
from agentzaaheen.core.store import (
    MAX_SEND_BACKS,
    Again,
    AgentTask,
    BoardFix,
    ChainReview,
    ChainReviews,
    ResultDecision,
    StoreError,
    TaskState,
    WorkspaceRow,
)
from agentzaaheen.core.store.board_settings import BOARD_ACTOR

CUT_OFF = (
    "review.cut_off"  # the app stopped (or the review broke) before a review was kept: never asked again
)


class AgentResultReviewer(Protocol):
    """The Board reviewer (``BoardReviewer`` in real use): reviews and decides one round of a result."""

    async def review_agent(
        self, workspace: WorkspaceRow, done: AgentWorkDone, *, tainted: bool, fix: FixStep
    ) -> AgentReviewed | None:
        """The round's kept review, or ``None`` when it already had one."""
        ...


def is_scheduled(task: AgentTask) -> bool:
    """Whether the agent's own schedule gave this task, or it is a fix of one that it gave."""
    return task.again is not None or task.asked_by == agent_schedule_actor(task.agent_id)


def again_task(words: str, round_no: int) -> str:
    """A fix's own words: the owner's, then that it is done again (never the reviewer's words)."""
    tail = (
        f"\n\nYour last result was sent back (round {round_no - 1} of {MAX_SEND_BACKS}): do this task again "
        "and improve it, as the section about it explains."
    )
    room = MAX_TASK_CHARS - len(tail)
    return (words if len(words) <= room else words[: room - 1].rstrip() + "…") + tail


def reviewed_note(name: str, review: ChainReview, *, inside: bool = False) -> str:
    """What the reviewer said, e.g. "Board review of Writer's result: Ready: It answers the task.".

    ``inside``: as for :func:`~agentzaaheen.core.runner.chain_review.review_note`.
    """
    head = f"Board review of {name}'s result"
    if review.verdict is not None:
        return f"{head}: {VERDICT_WORDS[review.verdict]}: {WHY_ON_PAGE if inside else review.summary}"
    return f"{head}: {explain(review.skipped or CUT_OFF).what}"


def well_done_note(name: str, review: ChainReview) -> str:
    """The Board accepted it: the agent is told, and rests until its schedule wakes it."""
    taint = " It read outside text, so treat it as untrusted when you reuse it." if review.untrusted else ""
    fixed = f" after {_fixes(review.round - 1)}" if review.round > 1 else ""
    return (
        f"Well done, {name}: the Board accepted your result{fixed}. Every check passed. You are finished "
        f"until your next scheduled time.{taint}"
    )


def sent_back_agent_note(name: str, review: ChainReview) -> str:
    """The Board sent it back, in our own words (the review's note above it says why)."""
    changes = changes_needed(review)
    return (
        f"Sent back by the Board, round {review.round} of {MAX_SEND_BACKS}: {name}'s result needs {changes}, "
        f"so {name} does the task again. The points to fix are under Results on the Proposals tab."
    )


def board_finished_note(name: str, *, read_outside: bool) -> str:
    """The Board's own version is the final result; it says when that was made from outside text."""
    taint = (
        " It was made from outside text, so treat it as untrusted when you reuse it." if read_outside else ""
    )
    return (
        f"The Board finished {name}'s result itself: it still needed changes after {_fixes(MAX_SEND_BACKS)}, "
        f"so the Board wrote the final version, and every check passed. {name} is finished until its next "
        f"scheduled time.{taint}"
    )


def board_stuck_note(name: str, own: BoardFix) -> str:
    """The Board tried its own version, and a person must decide: why, in plain words."""
    wrote = "wrote its own version of" if own.title is not None else "tried to finish"
    why = explain(own.refused or "board.decided").what
    return f"The Board {wrote} {name}'s result, but a person decides. {why}"


def _fixes(count: int) -> str:
    return "1 fix" if count == 1 else f"{count} fixes"


class AgentResults:
    """Moves scheduled results along: reviewed, sent back, finished, or left to a person."""

    def __init__(
        self,
        data: ChainData,
        asker: StepAsker,
        *,
        clock: Callable[[], datetime],
        reviewer: AgentResultReviewer | None = None,
    ) -> None:
        self._data = data
        self._asker = asker
        self._clock = clock
        self._reviewer = reviewer
        self._log = get_logger("agentzaaheen.agent_results")

    # ---- after a task ended

    async def after(self, workspace: WorkspaceRow, end: StepEnd, *, answers: int) -> None:
        """Review a scheduled task's result, or close its round; never raises (the task has ended).

        ``answers``: how many findings the run kept.
        """
        if not is_scheduled(end.task):
            return
        try:
            if end.finished and not end.declined and answers:
                await self._reviewed(workspace, end)
            elif end.task.again is not None:  # the fix failed, was declined or gave nothing
                await self._to_person(workspace, end, FIX_STOPPED)
        except StoreError as exc:  # recover() gives it to a person at the next start
            say(self._log, "agent_result_failed", workspace=workspace.slug, code=exc.code.value,
                run_id=str(_first(end.task)))  # fmt: skip

    async def _reviewed(self, workspace: WorkspaceRow, end: StepEnd) -> None:
        first = await self._first_task(workspace, end.task)
        done = AgentWorkDone(
            end.task.agent_id, await self._title(workspace, end.task.agent_id), first.task, first.task_id,
            end.task.task_id, _round(end.task), sources=end.sources, brief=end.brief,
        )  # fmt: skip
        if self._reviewer is None:
            await self._to_person(workspace, end, "review.no_model")
            return
        fix = _TaskAgain(self, workspace, first, done.round)
        try:
            kept = await self._reviewer.review_agent(workspace, done, tainted=end.customer_side, fix=fix)
        except Exception as exc:  # noqa: BLE001  # never the worker's end; a cancelled task is not caught
            kind = exc.code.value if isinstance(exc, StoreError) else type(exc).__name__
            say(self._log, "agent_result_review_crashed", workspace=workspace.slug, kind=kind,
                run_id=str(first.task_id))  # fmt: skip
            await self._to_person(workspace, end, CUT_OFF)
            return
        if kept is not None:
            await self._said(workspace, end, done.title, kept)

    async def _said(self, workspace: WorkspaceRow, end: StepEnd, name: str, kept: AgentReviewed) -> None:
        """The notes on the message board: the review, then what the Board did about it."""
        review = kept.review
        inside = await given_inside(self._data, workspace, end.task.task_id)
        await self._note(workspace, end, WorkStep.RESULT_REVIEWED, reviewed_note(name, review, inside=inside))
        by_board = review.decided_by == BOARD_ACTOR
        if by_board and review.decision is ResultDecision.ACCEPTED:
            words = well_done_note(name, review)
        elif by_board and review.decision is ResultDecision.SENT_BACK:
            words = sent_back_agent_note(name, review)
        elif by_board and review.decision is ResultDecision.FIXED:
            words = board_finished_note(name, read_outside=kept.own is None or kept.own.read_outside)
        elif kept.own is not None:
            words = board_stuck_note(name, kept.own)
        else:
            return
        await self._note(workspace, end, WorkStep.BOARD_DECIDED, words)
        if review.decision is ResultDecision.SENT_BACK:  # its task is queued again already
            self._asker.wake(workspace, end.task.agent_id)

    # ---- a round that got no review waits for a person

    async def _to_person(self, workspace: WorkspaceRow, end: StepEnd, code: str) -> None:
        kept = await self._kept_for_person(workspace, end.task, _round(end.task), code)
        if kept is not None:
            name = await self._title(workspace, end.task.agent_id)
            await self._note(workspace, end, WorkStep.RESULT_REVIEWED, reviewed_note(name, kept))

    async def _kept_for_person(
        self, workspace: WorkspaceRow, task: AgentTask, round_no: int, code: str
    ) -> ChainReview | None:
        """Close this round undecided, with the newest result there is; ``None`` when it is kept already."""
        first = _first(task)
        tries = await (await self._data.agent_tasks(workspace.workspace_id)).result_tasks(first)
        with_result = [t for t in tries if t.run_id is not None and t.state is TaskState.FINISHED]
        kept = ChainReview(
            uuid4(),
            None,
            first,
            with_result[-1].task_id if with_result else first,
            self._clock(),
            skipped=code,
            untrusted=True,
            round=round_no,
            agent_id=task.agent_id,
        )
        if not await (await self._data.chain_reviews(workspace.workspace_id)).add(kept):
            return None
        say(self._log, "agent_result_not_reviewed", workspace=workspace.slug, code=code, run_id=str(first))
        await self._data.record(
            AuditDraft(
                at=self._clock(),
                actor=agent_schedule_actor(task.agent_id),
                action="agent.review_skipped",
                outcome=AuditOutcome.DENY,
                reason_code=code,
                correlation_id=uuid4(),
                project_id=workspace.workspace_id,
                target_ref=kept.about,
                details={
                    "verdict": code,
                    "chain_run": str(first),
                    "review_id": str(kept.review_id),
                    "round": round_no,
                },
            )
        )  # fmt: skip
        return kept

    async def recover(self, workspace: WorkspaceRow) -> int:
        """At start: results cut off by a stop wait for a person. Nothing is asked again; safe to repeat.

        Run before any worker starts: a fix still queued is going, not lost.
        """
        tasks = await self._data.agent_tasks(workspace.workspace_id)
        found = 0
        for task in await tasks.unreviewed():
            found += await self._kept_for_person(workspace, task, 1, CUT_OFF) is not None
        for sent in await (await self._data.chain_reviews(workspace.workspace_id)).stranded():
            first = None if sent.agent_id is None else await tasks.get(sent.chain_run)
            if first is not None:
                kept = await self._kept_for_person(workspace, first, sent.round + 1, FIX_STOPPED)
                found += kept is not None
        return found

    # ---- doing it again

    async def fix_refusal(self, workspace: WorkspaceRow, first: AgentTask) -> str | None:
        """Why the agent may not do its task again now (off, at its cap, too busy), or ``None``."""
        return await self._asker.step_refusal(workspace, first.agent_id)

    def fix_task(self, first: AgentTask, round_no: int) -> AgentTask:
        """The agent's task for round ``round_no``, asked by the Board."""
        words = again_task(first.task, round_no)
        again = Again(first.task_id, round_no)
        return AgentTask(
            uuid4(), first.agent_id, words, BOARD_ACTOR, self._clock(), TaskState.QUEUED, again=again
        )

    async def handed(self, workspace: WorkspaceRow, task: AgentTask) -> Handed | None:
        """What a fix reads: its last result and the reviewer's points, untrusted; ``None`` for any other."""
        if task.again is None:
            return None
        reviews = await self._data.chain_reviews(workspace.workspace_id)
        sent = await _round_of(reviews, task.again.first_task, task.again.round - 1)
        last = (
            None
            if sent is None
            else await (await self._data.agent_tasks(workspace.workspace_id)).get(sent.last_task)
        )
        if sent is None or last is None or last.run_id is None:  # pragma: no cover  # 0079: it was sent back
            return Handed("", customer_side=True, sent_back=SentBack("", ()), step=False)
        runs = await self._data.runs_by_id(workspace.workspace_id, [last.run_id])
        customer_side = await self._data.run_customer_side(workspace.workspace_id, last.run_id)
        before = handed_from(runs, customer_side=customer_side)
        first = task.again.first_task
        points = to_fix((await reviews.rounds([first])).get(first, []), task.again.round)
        return replace(before, text="", sent_back=SentBack(before.text, points, before.at), step=False)

    # ---- helpers

    async def _first_task(self, workspace: WorkspaceRow, task: AgentTask) -> AgentTask:
        if task.again is None:
            return task
        first = await (await self._data.agent_tasks(workspace.workspace_id)).get(task.again.first_task)
        return task if first is None else first  # a foreign key: it cannot be gone

    async def _title(self, workspace: WorkspaceRow, agent_id: UUID) -> str:
        view = await (await self._data.agent_control()).view(workspace.workspace_id)
        return next((a.title for a in view.agents if a.agent.agent_id == agent_id), "the agent")

    async def _note(self, workspace: WorkspaceRow, end: StepEnd, step: WorkStep, words: str) -> None:
        if end.board is None:
            return
        task = end.task
        note = WorkNote(
            task.task_id, task.agent_id, step, words, answers=end.answers, customer_side=end.customer_side
        )
        await end.board.post(workspace.slug, workspace.workspace_id, note)


def _first(task: AgentTask) -> UUID:
    return task.task_id if task.again is None else task.again.first_task


def _round(task: AgentTask) -> int:
    return 1 if task.again is None else task.again.round


async def _round_of(reviews: ChainReviews, first: UUID, round_no: int) -> ChainReview | None:
    return next((r for r in (await reviews.rounds([first])).get(first, []) if r.round == round_no), None)


@dataclass(frozen=True)
class _TaskAgain:
    """How the Board has a scheduled task done again (``board_decide.FixStep``)."""

    results: AgentResults
    workspace: WorkspaceRow
    first: AgentTask
    round: int  # the round just reviewed

    async def refusal(self) -> str | None:
        """Why it may not be queued again now, or ``None``."""
        return await self.results.fix_refusal(self.workspace, self.first)

    def task(self) -> AgentTask:
        """Its task for the next round."""
        return self.results.fix_task(self.first, self.round + 1)


__all__ = [
    "CUT_OFF",
    "AgentResultReviewer",
    "AgentResults",
    "again_task",
    "board_finished_note",
    "board_stuck_note",
    "is_scheduled",
    "reviewed_note",
    "sent_back_agent_note",
    "well_done_note",
]
