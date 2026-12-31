"""An agent's notes about its tasks on the message board (ADR-049 slice a).

Every task given to an agent (``agent_tasks``) leaves short notes in its
project's ``project`` channel, written by code, never by a model:

- when it starts: "<agent> started: <the task, cut short>";
- when it ends with an answer: "<agent> finished: <its first answer's title>";
- when it does not: "<agent> is blocked: <why, in plain words>" (the error
  catalogue, :func:`~agentzaaheen.core.sdk.explain`).

The notes go out under the agent's own name (``agent:<id>``, its role) and
name the run that works the task, which shares the task's id, so the page can
open the task from them. Each passes the **same leak check** as every agent
post (anything private: held back, never kept), and the finished or blocked
note answers the started one, so the database's **turn limit** (10 messages or
24 hours) holds it like any agent's answer. A note is customer side when the
agent's role works with customers' words (ADR-038 slice 2a), or, for the
finished note, when its run may have read customer words.

A note that is not kept (held back, a closed conversation, the database not
answering) is logged and audited; the task itself carries on and ends as it
would have. **A note is information only**: nothing reads it to start work
(chains, ADR-049 slice b, will move work by the owner's own setting, never by
what a note says): :mod:`~agentzaaheen.core.runner.chains` posts a chain's
hand-over, stop and finish here too, the same way.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4, uuid5

from agentzaaheen.core.llm_gateway import KnownNames
from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger
from agentzaaheen.core.policy.board import seat_for
from agentzaaheen.core.runner.agent import MessageDraft
from agentzaaheen.core.runner.leak import check_messages
from agentzaaheen.core.runner.shape import NEEDS_A_LOOK, last_refusal, refusal_words
from agentzaaheen.core.sdk import KNOWN_CODES, explain, get_logger, say
from agentzaaheen.core.store import (
    AgentRows,
    Board,
    BoardChannel,
    BoardKind,
    BoardMessage,
    Database,
    RoleVersionRows,
    StoreError,
)

MAX_TASK_SHOWN = 120  # characters of the task's first line in its "started" note
TASK_ERROR = "task.error"  # how a task ended when nothing else names it
_ACTOR = "system:runner"
_NO_AGENT = "run.no_agent"


class WorkStep(StrEnum):
    """Which note about a task this is."""

    STARTED = "started"
    FINISHED = "finished"
    BLOCKED = "blocked"
    # A chain's notes (ADR-049 slice b), under the agent whose task just ended: our own words only.
    HANDED = "handed"
    RETRIED = "retried"  # a step whose answers kept failing the checks gets one more try
    CHAIN_STOPPED = "chain_stopped"
    CHAIN_FINISHED = "chain_finished"
    CHAIN_SKIPPED = "chain_skipped"  # a scheduled start was refused (slice c): under the chain's first agent
    AGENT_SKIPPED = "agent_skipped"  # an agent's own scheduled task was refused (0077)
    NOT_CONNECTED = "not_connected"  # its scheduled task had nothing to work on: what to connect
    CHAIN_REVIEWED = "chain_reviewed"  # the Board reviewer's note on the run's result (slice d), or why none
    RESULT_REVIEWED = "result_reviewed"  # the same for a single agent's scheduled result (0079)
    BOARD_DECIDED = "board_decided"  # the Board accepted the run's result itself, or sent it back (ADR-051)


class NoteVerdict(StrEnum):
    """What became of a note. Safe to log and show."""

    POSTED = "board.posted"
    HELD_BACK = "board.held_back"  # the leak check found something private
    THREAD_CLOSED = "board.thread_closed"  # the started note's conversation is closed (the turn limit)
    NOT_SAVED = "board.not_saved"  # the agent is gone, or the database did not take it


@dataclass(frozen=True)
class WorkNote:
    """One note about one task. ``answers``: the task's started note, which later notes answer."""

    task_id: UUID  # the run that works the task has the same id
    agent_id: UUID
    step: WorkStep
    body: str
    answers: UUID | None = None
    customer_side: bool = False  # what it says may hold customer words (beyond its role's own rule)
    once: bool = False  # its id is its task's and step's, so posting it again changes nothing


@dataclass(frozen=True)
class NotePosted:
    """What became of a note, and its id when it was kept."""

    verdict: NoteVerdict
    message_id: UUID | None = None


def started_text(name: str, task: str) -> str:
    """'Research started: Find open-source status pages': the task's first line, cut short."""
    first = next((line.strip() for line in task.splitlines() if line.strip()), "a task")
    if len(first) > MAX_TASK_SHOWN:
        first = first[: MAX_TASK_SHOWN - 1].rstrip() + "…"
    return f"{name} started: {first}"


def finished_text(name: str, title: str | None, count: int) -> str:
    """'Research finished: Status pages (and 2 more)': its first answer's title, or that it found nothing."""
    if count <= 0:
        return f"{name} finished: nothing new found."
    if title is None:
        return f"{name} finished: {count} answer{'s' if count != 1 else ''}."
    more = f" (and {count - 1} more)" if count > 1 else ""
    return f"{name} finished: {title}{more}"


def blocked_text(name: str, code: str | None) -> str:
    """'Research is blocked: It did not run: this agent is paused. Resume the agent ...': plain words."""
    code = code or TASK_ERROR
    last = last_refusal(code)
    if last is not None:  # "run.needs_a_look.loop.bad_marker": the generic words, then the last refusal's
        said = explain(NEEDS_A_LOOK)
        why = f"Its last answer was refused: {refusal_words(last)}."
        return f"{name} is blocked: {said.what} {why} {said.fix}"
    said = explain(code)
    named = "" if code in KNOWN_CODES else f" (code {code})"
    return f"{name} is blocked: {said.what} {said.fix}{named}"


def skipped_text(name: str, code: str) -> str:
    """'Research did not start its scheduled task: It did not run: this agent is switched off. ...'."""
    said = explain(code)
    return f"{name} did not start its scheduled task: {said.what} {said.fix}"


def not_connected_text(name: str, to_connect: str) -> str:
    """'Revenue did not start its scheduled task: No payment service is connected ...': said once."""
    return (
        f"{name} did not start its scheduled task: {to_connect} I look again at every scheduled time and "
        "start by myself once it is there; I will not repeat this note until something changes."
    )


# What each verdict says: its log event, its audit action and reason code (those of every agent post).
_SAID: dict[NoteVerdict, tuple[str, str, str]] = {
    NoteVerdict.POSTED: ("agent_work_noted", "board.message_posted", "run.ok"),
    NoteVerdict.HELD_BACK: ("agent_work_note_held_back", "board.message_held_back", "run.message_held_back"),
    NoteVerdict.THREAD_CLOSED: ("agent_work_note_refused", "board.message_refused", "run.message_refused"),
}


class WorkBoard:
    """Posts the notes of tasks given to one tenant's agents (``Runner.work_board`` makes it)."""

    def __init__(
        self,
        db: Database,
        tenant_id: UUID,
        clock: Callable[[], datetime],
        *,
        names: Callable[[], Awaitable[KnownNames | None]],
        ledger: Ledger,
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._clock = clock
        self._names = names  # our customers' names for the leak check (the runner's own source)
        self._ledger = ledger
        self._log = get_logger("agentzaaheen.runner")

    async def post(self, workspace: str, workspace_id: UUID, note: WorkNote) -> NotePosted:
        """Check and keep ``note`` in the project channel; never raises for the board's sake."""
        scope = self._db.scoped(self._tenant, workspace_id)
        role = "unknown"
        try:
            agent = await AgentRows(scope).get(note.agent_id)
            if agent is None:
                self._not_saved(workspace, role, note, _NO_AGENT)
                return NotePosted(NoteVerdict.NOT_SAVED)
            role = agent.role_id
            pack = await RoleVersionRows(self._db.scoped(self._tenant)).get(agent.role_id, agent.version)
            # Without its frozen card the role's own rule is not known: kept from cloud-model heads.
            with_customers = pack is None or seat_for(agent.role_id, pack.files).posts_customer_side
            _, held_back = check_messages([MessageDraft(body=note.body)], await self._names())
            if held_back:
                await self._said(
                    workspace_id, workspace, note, role=role, verdict=NoteVerdict.HELD_BACK, message=None
                )
                return NotePosted(NoteVerdict.HELD_BACK)
            message_id = uuid5(note.task_id, note.step.value) if note.once else uuid4()
            message = BoardMessage(
                id=message_id,
                tenant_id=self._tenant,
                project_id=workspace_id,
                author=f"agent:{note.agent_id}",
                role=role,
                run_id=note.task_id,
                kind=BoardKind.DISCUSSION,
                body=note.body,
                posted_at=self._clock(),
                channel=BoardChannel.PROJECT,
                thread_id=note.answers or message_id,
                customer_side=note.customer_side or with_customers,
            )
            if not await Board(scope).add_work_note(message):
                await self._said(
                    workspace_id,
                    workspace,
                    note,
                    role=role,
                    verdict=NoteVerdict.THREAD_CLOSED,
                    message=message,
                )
                return NotePosted(NoteVerdict.THREAD_CLOSED)
            await self._said(
                workspace_id, workspace, note, role=role, verdict=NoteVerdict.POSTED, message=message
            )
        except StoreError as exc:
            self._not_saved(workspace, role, note, exc.code.value)
            return NotePosted(NoteVerdict.NOT_SAVED)
        return NotePosted(NoteVerdict.POSTED, message_id)

    def _not_saved(self, workspace: str, role: str, note: WorkNote, code: str) -> None:
        say(
            self._log,
            "agent_work_note_not_saved",
            workspace=workspace,
            role=role,
            stage=note.step.value,
            run_id=str(note.task_id),
            code=code,
        )

    async def _said(  # noqa: PLR0913  # where, who, which note, what became of it, the message kept
        self,
        workspace_id: UUID,
        workspace: str,
        note: WorkNote,
        *,
        role: str,
        verdict: NoteVerdict,
        message: BoardMessage | None,
    ) -> None:
        """One line and one audit entry, as for every agent post (never the note's words)."""
        _, action, code = _SAID[verdict]
        fields = {
            "workspace": workspace,
            "role": role,
            "stage": note.step.value,
            "run_id": str(note.task_id),
            "channel": BoardChannel.PROJECT.value,
        }
        if verdict is NoteVerdict.POSTED:  # each event by its literal name (tests/unit/test_log_events.py)
            say(self._log, "agent_work_noted", **fields)
        elif verdict is NoteVerdict.HELD_BACK:
            say(self._log, "agent_work_note_held_back", **fields)
        else:
            say(self._log, "agent_work_note_refused", **fields)
        details: dict[str, str | int | bool | None] = {
            "agent_id": str(note.agent_id),
            "run_id": str(note.task_id),
            "task_id": str(note.task_id),
            "stage": note.step.value,
            "channel": BoardChannel.PROJECT.value,
        }
        if verdict is NoteVerdict.THREAD_CLOSED:
            details["why"] = verdict.value
        if message is not None:
            details |= {"message_id": str(message.id), "thread_id": str(message.thread)}
        await self._ledger.record(
            AuditDraft(
                at=self._clock(),
                actor=_ACTOR,
                action=action,
                outcome=AuditOutcome.ALLOW if verdict is NoteVerdict.POSTED else AuditOutcome.DENY,
                reason_code=code,
                correlation_id=note.task_id,
                project_id=workspace_id,
                target_ref=f"agent:{note.agent_id}",
                details=details,
            )
        )
