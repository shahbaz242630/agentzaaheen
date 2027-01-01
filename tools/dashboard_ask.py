"""Give an agent a task (F20 slice 3b-2b; background tasks, Agents tab revamp 12 Dec 2026).

The Chairman names the agent and writes the task on the dashboard. The task is
kept (``agent_tasks``, migration 0058) as queued, and the page is free at once:
he can close it, open another agent and give that one a task too. A worker per
agent takes its queued tasks one at a time, oldest first, and works each as one
run through the runner like every other (switches, caps, the door, the gate,
the audit), on the local model, with the agent's own frozen role pack and only
the tools it was given. What it finds is the run's findings; what it would do
is a proposal for the Chairman on the Proposals tab (the golden rule: agents
only read on their own).

When a task ends it waits as a notification (the bell in the top bar) until he
has seen it, and, when a phone alert path is set up, his phone is told
"<agent> finished a task in <project>" (never the task's own words, SECURITY
AU-2). A dashboard that stops while a task runs marks it failed
(``task.interrupted``) at its next start, and picks up the tasks still queued.

The agent first reads the brief of the workspace it was asked in, and only
that one: the one a person approved in its setup (migration 0078), else its
file's (``tools.dashboard_briefs``, ``--briefs``): what the project is, in our
own words. Without one it works as before.

Each task also leaves notes on its project's message board (ADR-049 slice a,
:mod:`agentzaaheen.core.runner.work_posts`): "started" when its worker takes it,
then "finished" with its first answer's title, or "blocked" with why in plain
words (a task interrupted by a stop too, at the next start). The run that works
a task shares the task's id, so the notes name it. A note that is not kept never
changes how the task ends.

A task may be one step of a run of an agent chain (ADR-049 slice b,
:mod:`agentzaaheen.core.runner.chains`). Such a step first reads the previous
step's result (untrusted, never orders), and when it ends the chain hands the
work on to the next agent, or stops, or finishes, by the owner's own setting. A
finished run's result gets the Board reviewer's note (slice d), on the board and
the Proposals tab's "Chain results".

An agent may also have its own schedule (migration 0077): when it is due,
:meth:`LaptopAsk.start_scheduled` keeps its standing task here like any other,
asked by ``system:agent-schedule-<agent id>``. When that task ends its result goes
to the Board (migration 0079, :mod:`agentzaaheen.core.runner.agent_results`): well
done, sent back to the agent (twice at most), or finished by the Board itself;
anything else waits for a person.

Every project's agents share one local model, so tasks nobody waits for take turns
across projects (:mod:`tools.dashboard_turns`). A task a person gave needs no turn
(nor does a later step of a chain run a person started), and an agent works it before
any scheduled one still in its queue.

Before a task is worked, code looks at how the sources of the agent's data tools stand in
its project (:mod:`agentzaaheen.core.policy.data_sources`; no model, nothing new fetched).
The run is told, and so is the Board's reviewer. A task its **own schedule** gave, whose job
card names what it needs ("Needs one of") and none of that is set up, is not worked at all:
it ends finished (:data:`~agentzaaheen.core.store.TASK_NOT_CONNECTED`) and says once what to
connect. While that stays so the next scheduled days start nothing and say nothing; the
first day something is connected, or something else is missing, it goes on by itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api.agent_ask import Asked, TaskView, Unseen
from agentzaaheen.core.llm_gateway import ChatModel
from agentzaaheen.core.net import PushClient
from agentzaaheen.core.policy import AgentControl, AuditDraft, AuditOutcome
from agentzaaheen.core.policy.data_sources import NOT_CONNECTED, SourceFacts
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.runner import (
    TASK_ERROR,
    Runner,
    WorkBoard,
    WorkNote,
    WorkspaceTools,
    WorkStep,
    blocked_text,
    finished_text,
    not_connected_text,
    skipped_text,
    started_text,
)
from agentzaaheen.core.runner.agent_results import AgentResultReviewer, AgentResults
from agentzaaheen.core.runner.brief import ProjectBrief, brief_parts, services_listed
from agentzaaheen.core.runner.chain_review import agent_schedule_actor, nobody_waits
from agentzaaheen.core.runner.chains import ChainData, ChainRuns, ResultReviewer, StepEnd
from agentzaaheen.core.runner.shape import needs_a_look_code
from agentzaaheen.core.runner.today_facts import Collected
from agentzaaheen.core.runner.tool_loop import MAX_TASK_CHARS, ToolLoopWork
from agentzaaheen.core.sdk import ModelLevel, RunOutcome, SourceError, get_logger, say
from agentzaaheen.core.sdk.fact_sheet import FactSheet
from agentzaaheen.core.store import (
    TASK_DECLINED,
    TASK_INTERRUPTED,
    TASK_NOT_CONNECTED,
    AgentRun,
    AgentSchedule,
    AgentTask,
    AgentTasks,
    StoreError,
    TaskState,
    Waiting,
    WorkspaceRow,
)
from tools.dashboard_turns import Turns

MAX_WAITING = 5  # tasks queued or running per agent: more waits for one of them to end
_CHAIN_STEP = "a chain's step"  # a step's words are ours and never empty: what the ask's checks are given
_ADDRESS = re.compile(r"https://\w")  # a page the task or the brief gives
# After a start the first sheet waits some minutes for the connected services. Longer than this, no task waits
# for it, and one a person waits for much shorter.
FACTS_WAIT_S, FACTS_WAIT_PERSON_S = 420.0, 45.0
UNSAID = "unsaid"  # behind the code of a task whose note on what to connect was not kept
ANSWERED = frozenset({RunOutcome.OK, RunOutcome.NOTHING_FOUND})
Phone = Callable[[str, str], Awaitable[None]]  # (title, message): one phone alert, never raises
ProductName = Callable[[], Awaitable[str]]  # the tenant's own product name (Customize), read per task


class AskVerdict(StrEnum):
    """How an ask ended. Safe to log and show."""

    STARTED = "ask.started"  # kept as queued; the agent's worker takes it
    NO_MODEL = "ask.no_model"  # no model reachable, or the role is not allowed one that can do this
    UNKNOWN_ROLE = "ask.unknown_role"
    BUSY = "ask.busy"  # this agent already has MAX_WAITING tasks waiting
    EMPTY = "ask.empty"


class Sheets(Protocol):
    """Where a project's fact sheet is handed out (``LaptopFactSheets`` in real use)."""

    async def for_run(self, workspace: WorkspaceRow, *, asked: bool = False) -> FactSheet | None:
        """The sheet an agent works from now. ``asked``: a person gave the task."""
        ...

    async def on(self, workspace: WorkspaceRow, sheet_id: UUID) -> FactSheet | None:
        """Exactly the sheet an agent was given before."""
        ...


class AgentSwitchboard(Protocol):
    """What asking needs from the laptop switches (``LaptopSwitches``)."""

    async def agent_control(self) -> AgentControl:
        """The agents' rules (opens the database on first use)."""
        ...

    async def agent_runs(self, workspace_id: UUID, agent_id: UUID) -> list[AgentRun]:
        """The agent's newest runs with their findings."""
        ...

    async def runs_by_id(self, workspace_id: UUID, run_ids: Sequence[UUID]) -> list[AgentRun]:
        """These runs of the workspace, with their findings."""
        ...

    async def agent_tasks(self, workspace_id: UUID) -> AgentTasks:
        """The workspace's tasks (behind its wall)."""
        ...

    async def record(self, draft: AuditDraft) -> None:
        """Append one decision to the audit log."""
        ...

    async def runner(
        self, model: ChatModel | None, *, workspace_tools: WorkspaceTools | None = None
    ) -> Runner:
        """The runner, with ``model`` (and a workspace's own tools, e.g. its folders)."""
        ...


class LaptopAsk:
    """Keeps the tasks given to agents and works them in the background, one per agent at a time."""

    def __init__(  # noqa: PLR0913  # the database, the model, the roles, and what each run and end is given
        self,
        switches: AgentSwitchboard,
        model: ChatModel | None,
        library: RoleLibrary,
        *,
        clock: Callable[[], datetime],
        workspace_tools: WorkspaceTools | None = None,
        briefs: Callable[[str], str] | None = None,
        approved_brief: Callable[[WorkspaceRow], Awaitable[ProjectBrief | None]] | None = None,
        workspaces: Callable[[], Sequence[WorkspaceRow]] | None = None,
        phone: Phone | None = None,
        chains: ChainData | None = None,
        reviewer: ResultReviewer | None = None,
        product: ProductName | None = None,
        agent_reviewer: AgentResultReviewer | None = None,
        turns: Turns | None = None,
        sheets: Sheets | None = None,
    ) -> None:
        self._sheets = sheets  # each project's fact sheet (1 Jan 2027); none: agents hear nothing of sheets
        self._turns = turns or Turns()  # for tasks nobody waits for, across all projects
        self._product = product  # what the agent is told it is part of (white label); none: "this team"
        self._workspace_tools = workspace_tools  # a workspace's Our server folders (F18 slice 3b)
        self._briefs = briefs  # a workspace's brief by its slug ("" for none): ProjectBriefs in real use
        self._approved_brief = approved_brief  # the one approved in its setup (0078), before any file
        self._switches = switches
        self._model = model
        self._library = library
        self._clock = clock
        self._workspaces = workspaces  # the active workspaces, for picking up tasks at start
        self._phone = phone
        self._running: dict[UUID, asyncio.Task[None]] = {}  # each agent's worker while it has tasks
        self._again: set[UUID] = set()  # agents given a task while their worker was already going
        self._log = get_logger("agentzaaheen.ask")
        # Agent chains (ADR-049 slice b): Run now, and the hand-over after each step's task ends.
        # The Board reviewer's note on a finished chain run's result (ADR-049 slice d), when there is one.
        self.chains = None if chains is None else ChainRuns(chains, self, clock=clock, reviewer=reviewer)
        # A single agent's scheduled result, over the same data: the Board's review, its fixes (0079).
        self.results = (
            None if chains is None else AgentResults(chains, self, clock=clock, reviewer=agent_reviewer)
        )

    # ---- giving a task

    async def ask(self, workspace: WorkspaceRow, agent_id: UUID, task: str, *, actor: str) -> Asked:
        """Keep ``task`` for the agent and start its worker; the verdict, or the run's refusal (``run.*``)."""
        task = task.strip()[:MAX_TASK_CHARS]
        refused, role_id = await self._refusal(workspace, agent_id, task)
        now = self._clock()
        if refused is not None or role_id is None:
            verdict = refused or AskVerdict.UNKNOWN_ROLE.value
            await self._audit(workspace, agent_id, actor, now, verdict)
            return Asked(verdict)
        kept = AgentTask(uuid4(), agent_id, task, actor, now, TaskState.QUEUED)
        await (await self._switches.agent_tasks(workspace.workspace_id)).add(kept)
        await self._audit(workspace, agent_id, actor, now, AskVerdict.STARTED.value, chars=len(task))
        say(self._log, "agent_asked", workspace=workspace.slug, role=role_id, chars=len(task))
        self.wake(workspace, agent_id, person=not actor.startswith("system:"))
        return Asked(AskVerdict.STARTED.value, kept.task_id)

    async def start_scheduled(
        self, workspace: WorkspaceRow, schedule: AgentSchedule, board: WorkBoard | None
    ) -> Asked:
        """Give the agent its standing task; a refusal is audited, logged and noted on the board."""
        agent_id, actor = schedule.agent_id, agent_schedule_actor(schedule.agent_id)
        waiting = await self._still_not_connected(workspace, schedule)
        if waiting is not None:  # said already, and nothing changed since: no task, no note
            await self._audit_not_connected(workspace, agent_id, waiting)
            role_id = await self._role_of(workspace, agent_id)
            say(self._log, "agent_still_not_connected", workspace=workspace.slug, role=role_id,
                code=NOT_CONNECTED)  # fmt: skip
            return Asked(NOT_CONNECTED)
        asked = await self.ask(workspace, agent_id, schedule.task, actor=actor)
        role_id = await self._role_of(workspace, agent_id)
        if asked.verdict == AskVerdict.STARTED:
            say(self._log, "agent_schedule_started", workspace=workspace.slug, role=role_id)
            return asked
        await self._switches.record(
            AuditDraft(
                at=self._clock(),
                actor=actor,
                action="agent.schedule_skipped",
                outcome=AuditOutcome.DENY,
                reason_code=asked.verdict,
                correlation_id=uuid4(),
                project_id=workspace.workspace_id,
                target_ref=f"agent:{agent_id}",
                details={"verdict": asked.verdict},
            )
        )
        say(self._log, "agent_schedule_skipped", workspace=workspace.slug, role=role_id, code=asked.verdict)
        if board is not None:
            # No task was queued: the note stands alone, under the agent, named by a new id.
            words = skipped_text(self._title(role_id), asked.verdict)
            note = WorkNote(uuid4(), agent_id, WorkStep.AGENT_SKIPPED, words)
            await board.post(workspace.slug, workspace.workspace_id, note)
        return asked

    async def _still_not_connected(
        self, workspace: WorkspaceRow, schedule: AgentSchedule
    ) -> SourceFacts | None:
        """What the agent's job still lacks, when its last scheduled task already ended by saying so."""
        if self._model is None:  # the ask says that first
            return None
        agent_id = schedule.agent_id
        last = await (await self._switches.agent_tasks(workspace.workspace_id)).last_scheduled(agent_id)
        if last is None or last.outcome != TASK_NOT_CONNECTED:
            return None
        runner = await self._switches.runner(self._model, workspace_tools=self._workspace_tools)
        try:
            words = brief_parts(await self._brief(workspace))[0]
        except StoreError:  # the task itself says so
            return None
        facts = await self._sources(workspace, runner, agent_id, task=schedule.task, brief=words)
        return facts if facts is not None and facts.nothing and facts.code == last.code else None

    async def _audit_not_connected(self, workspace: WorkspaceRow, agent_id: UUID, facts: SourceFacts) -> None:
        await self._switches.record(
            AuditDraft(
                at=self._clock(),
                actor=agent_schedule_actor(agent_id),
                action="agent.schedule_skipped",
                outcome=AuditOutcome.DENY,
                reason_code=NOT_CONNECTED,
                correlation_id=uuid4(),
                project_id=workspace.workspace_id,
                target_ref=f"agent:{agent_id}",
                details={"verdict": facts.code},
            )
        )

    async def step_refusal(self, workspace: WorkspaceRow, agent_id: UUID) -> str | None:
        """Why a chain's step for this agent would be refused now (as an ask would be), or ``None``."""
        refused, role_id = await self._refusal(workspace, agent_id, _CHAIN_STEP)
        return refused or (AskVerdict.UNKNOWN_ROLE.value if role_id is None else None)

    async def _refusal(  # noqa: PLR0911  # one return per rule, read top to bottom
        self, workspace: WorkspaceRow, agent_id: UUID, task: str
    ) -> tuple[str | None, str | None]:
        """(why not, or None; the agent's role when it may)."""
        if not task:
            return AskVerdict.EMPTY.value, None
        if self._model is None:
            return AskVerdict.NO_MODEL.value, None
        permit = await (await self._switches.agent_control()).may_run(workspace.workspace_id, agent_id)
        if permit.refusal is not None:
            return permit.refusal.value, None
        role = None if permit.agent is None else self._library.get(permit.agent.role_id)
        if role is None:
            return AskVerdict.UNKNOWN_ROLE.value, None
        if role.level < ModelLevel.LOCAL:
            return AskVerdict.NO_MODEL.value, None
        tasks = await self._switches.agent_tasks(workspace.workspace_id)
        if await tasks.waiting(agent_id) >= MAX_WAITING:
            return AskVerdict.BUSY.value, None
        return None, role.id

    async def _audit(  # noqa: PLR0913  # each is a separate audit field
        self,
        workspace: WorkspaceRow,
        agent_id: UUID,
        actor: str,
        now: datetime,
        verdict: str,
        *,
        chars: int = 0,
    ) -> None:
        kept = verdict == AskVerdict.STARTED.value
        await self._switches.record(
            AuditDraft(
                at=now,
                actor=actor,
                action="agents.task_given",
                outcome=AuditOutcome.ALLOW if kept else AuditOutcome.DENY,
                reason_code=verdict,
                correlation_id=uuid4(),
                project_id=workspace.workspace_id,
                target_ref=f"agent:{agent_id}",
                details={"verdict": verdict, "chars": chars},  # the task's length, never its words
            )
        )

    # ---- working tasks

    def wake(self, workspace: WorkspaceRow, agent_id: UUID, *, person: bool = False) -> None:
        """Start the agent's worker unless it is already working through its tasks.

        Its place in line for a turn is from now, unless a ``person`` gave the task: that needs none.
        """
        busy = agent_id in self._running
        if not person:
            self._turns.expect(agent_id, workspace.workspace_id, settled=busy)
        if busy:
            # Its worker may be finding the queue empty right now: it looks once more before it stops.
            self._again.add(agent_id)
            self._turns.call(agent_id)  # it may be waiting for its turn, and this may need none
        else:
            self._running[agent_id] = asyncio.create_task(self._work_through(workspace, agent_id))

    async def _work_through(self, workspace: WorkspaceRow, agent_id: UUID) -> None:
        try:
            tasks = await self._switches.agent_tasks(workspace.workspace_id)
            while True:
                self._again.discard(agent_id)
                queued = await tasks.queued(agent_id)  # in the order the store hands them out
                if not queued:
                    if agent_id in self._again:
                        continue  # one was kept while the queue was read
                    break
                if queued[0] is Waiting.PERSON:
                    if all(why is Waiting.PERSON for why in queued) and agent_id not in self._again:
                        self._turns.leave(agent_id)
                    else:
                        self._turns.expect(agent_id, workspace.workspace_id)
                        self._turns.away(agent_id)
                    # Only a person's: one that started by itself and was kept just now needs a turn.
                    await self._next(workspace, tasks, agent_id, persons=True)
                else:
                    reader = queued[0] is Waiting.SCHEDULE and await self._reads_others(workspace, agent_id)
                    if not await self._turns.take(
                        agent_id,
                        workspace.workspace_id,
                        front=queued[0] is Waiting.SENT_BACK,
                        reader=reader,
                        on_wait=lambda: say(self._log, "agent_waits_its_turn", workspace=workspace.slug),
                    ):
                        continue  # a task was kept meanwhile, maybe a person's
                    try:
                        worked = await self._next(workspace, tasks, agent_id)
                        # What the Board sent back is the same piece of work: it is done in the same turn,
                        # unless a person asked something meanwhile. That goes first, and holds up nobody.
                        while worked and (await tasks.queued(agent_id))[:1] == [Waiting.SENT_BACK]:
                            worked = await self._next(workspace, tasks, agent_id)
                    finally:
                        self._turns.give_back(agent_id)
        except StoreError as exc:
            say(self._log, "agent_ask_failed", workspace=workspace.slug, role="asked", code=exc.code.value)
        finally:
            self._turns.leave(agent_id)
            self._running.pop(agent_id, None)

    async def _reads_others(self, workspace: WorkspaceRow, agent_id: UUID) -> bool:
        """Whether its job card says it works after the team, from what the others found."""
        role = self._library.get(await self._role_of(workspace, agent_id))
        return role is not None and role.starts == "last"

    async def _next(
        self, workspace: WorkspaceRow, tasks: AgentTasks, agent_id: UUID, *, persons: bool = False
    ) -> bool:
        """Take the agent's next task (``persons``: only one a person waits for) and work it, if one waits."""
        task = await tasks.claim(agent_id, self._clock(), persons=persons)
        if task is None:
            return False
        await self._work(workspace, tasks, task)
        return True

    async def _brief(self, workspace: WorkspaceRow) -> str | ProjectBrief:
        """The brief of the workspace asked in, never another's: the approved one, else its file's."""
        approved = None if self._approved_brief is None else await self._approved_brief(workspace)
        if approved is not None:
            return approved
        return "" if self._briefs is None else self._briefs(workspace.slug)

    async def _sources(
        self, workspace: WorkspaceRow, runner: Runner, agent_id: UUID, *, task: str, brief: str
    ) -> SourceFacts | None:
        """How the agent's data tools stand here; ``None`` when that could not be worked out.

        ``task`` and ``brief`` (its own words) may hold an address to open; the brief may also list services
        the product uses, which is told apart from what is connected here.

        Then the task is worked as if nothing was known: this look never stops one.
        """
        try:
            facts = await runner.sources(workspace.workspace_id, agent_id)
            address = _ADDRESS.search(f"{task}\n{brief}") is not None
            return replace(facts, address=address, listed=services_listed(brief, facts.linked))
        except Exception as exc:  # noqa: BLE001  # whatever failed, "not known" is never "not connected"
            code = exc.code.value if isinstance(exc, StoreError) else f"ask.sources.{type(exc).__name__}"
            say(self._log, "agent_sources_unread", workspace=workspace.slug, code=code.lower()[:60])
            return None

    async def _facts(self, workspace: WorkspaceRow, tasks: AgentTasks, task: AgentTask) -> Collected | None:
        """The fact sheet the task is worked with; ``Collected(None)``: there is none, and it is told so.

        The same piece of work (a chain's run, a result sent back) keeps its first sheet. Whatever fails here,
        or takes longer than :data:`FACTS_WAIT_S`, the task is worked without.
        """
        if self._sheets is None:
            return None
        try:
            person, before = await tasks.work_sheet(task.task_id)
            async with asyncio.timeout(FACTS_WAIT_PERSON_S if person else FACTS_WAIT_S):
                if before is not None:
                    return Collected(await self._sheets.on(workspace, before))
                return Collected(await self._sheets.for_run(workspace, asked=person))
        except Exception as exc:  # noqa: BLE001  # facts help a task: they never stop one
            say(self._log, "fact_sheet_late", workspace=workspace.slug, kind=type(exc).__name__)
            return Collected(None)

    async def _not_connected(  # noqa: PLR0913  # the task, whose, what it lacks, and where it is said
        self,
        workspace: WorkspaceRow,
        tasks: AgentTasks,
        task: AgentTask,
        *,
        role_id: str,
        facts: SourceFacts,
        board: WorkBoard,
    ) -> None:
        """End a scheduled task that has nothing to work on: finished, no run, and what to connect.

        The note comes first: a task that ends with ``facts.code`` keeps the next days quiet, so it ends so
        only once the note is on the board. One that was not kept ends with :data:`UNSAID` behind its code,
        and the next scheduled day tries the note again: that alone, with no second alert and no bell.
        """
        before = await tasks.last_scheduled(task.agent_id, but=task.task_id)
        told = before is not None and before.code in {facts.code, f"{facts.code}.{UNSAID}"}
        words = not_connected_text(self._title(role_id), facts.to_connect)
        note = WorkNote(task.task_id, task.agent_id, WorkStep.NOT_CONNECTED, words, once=True)
        noted = (await board.post(workspace.slug, workspace.workspace_id, note)).message_id is not None
        code = facts.code if noted else f"{facts.code}.{UNSAID}"
        for last_try in (False, True):  # the note is out: a passing fault must not have it said twice
            try:
                await tasks.end(
                    task.task_id, TaskState.FINISHED, self._clock(), outcome=TASK_NOT_CONNECTED, code=code
                )
                break
            except StoreError:
                if last_try:
                    raise
        say(self._log, "agent_not_connected", workspace=workspace.slug, role=role_id, code=NOT_CONNECTED)
        if told:
            await tasks.mark_seen(self._clock(), [task.task_id])
        elif self._phone is not None:
            await self._phone(
                f"{self._title(role_id)} needs something connected",
                f"In {workspace.name}. Open Agent Zaaheen to read it.",
            )
        try:
            await self._audit_not_connected(workspace, task.agent_id, facts)
        except StoreError as exc:  # the task has ended, and well: it never ends a second time as failed
            say(self._log, "agent_ask_failed", workspace=workspace.slug, role=role_id, code=exc.code.value)

    async def _work(self, workspace: WorkspaceRow, tasks: AgentTasks, task: AgentTask) -> None:
        """Work one task as one run (its notes on the board around it), and keep how it ended."""
        role_id = await self._role_of(workspace, task.agent_id)
        name = self._title(role_id)
        board: WorkBoard | None = None
        opened: UUID | None = None  # the "started" note, which the last note answers
        facts: SourceFacts | None = None  # what it can read here: told to the run and to the reviewer
        try:
            runner = await self._switches.runner(self._model, workspace_tools=self._workspace_tools)
            board = runner.work_board()
            brief = await self._brief(workspace)
            words = brief_parts(brief)[0]  # the lists' words are never ours to follow
            facts = await self._sources(workspace, runner, task.agent_id, task=task.task, brief=words)
            if facts is not None and facts.nothing and nobody_waits(task):
                await self._not_connected(workspace, tasks, task, role_id=role_id, facts=facts, board=board)
                return
            # A chain's step reads the previous step's result: untrusted words, never orders (ADR-049).
            handed = None if self.chains is None else await self.chains.handed(workspace, task)
            if self.results is not None and task.again is not None:  # done again: the points to fix
                handed = await self.results.handed(workspace, task)
            collected = await self._facts(workspace, tasks, task)
            product = await self._product_name(workspace)
            work = ToolLoopWork(
                role_id,
                task.task,
                brief=brief,
                handed=handed,
                product=product,
                only_new=nobody_waits(task),
                project=workspace.name,
                sources=facts,
                facts=collected,
            )
            opened = await self._note(
                workspace, board, task, WorkStep.STARTED, started_text(name, task.task), answers=None
            )
            report = await runner.run(workspace.workspace_id, task.agent_id, work, run_id=task.task_id)
        except StoreError as exc:
            await self._failed(workspace, tasks, task, role_id, exc.code.value, board=board, opened=opened)
            return
        except Exception:  # noqa: BLE001  # whatever broke, the task ends as failed, never stuck as running
            await self._failed(workspace, tasks, task, role_id, TASK_ERROR, board=board, opened=opened)
            return
        finished = report.outcome in ANSWERED
        # A run that needs a look keeps why on its task too: "run.needs_a_look.loop.bad_marker".
        code = needs_a_look_code(report.code, report.detail)
        # Declined (outside its job card) is a finished task, not a failure: its answer says who should do it.
        outcome = None if report.outcome is None else report.outcome.value
        if finished and report.declined:
            outcome = TASK_DECLINED
        await tasks.end(
            task.task_id,
            TaskState.FINISHED if finished else TaskState.FAILED,
            self._clock(),
            run_id=report.run_id,
            outcome=outcome,
            code=code,
        )
        say(
            self._log,
            "agent_ask_ended",
            workspace=workspace.slug,
            role=role_id,
            outcome=outcome,
            code=code,
            findings=report.findings,
        )
        if finished:
            title = await self._first_title(workspace, report.run_id) if report.findings else None
            words = finished_text(name, title, report.findings)
            step = WorkStep.FINISHED
        else:
            words, step = blocked_text(name, code or TASK_ERROR), WorkStep.BLOCKED
        tainted = finished and report.customer_side  # its answer's title may hold customer words
        await self._note(workspace, board, task, step, words, answers=opened, customer_side=tainted)
        declined = finished and report.declined
        ended = StepEnd(
            task,
            finished,
            board,
            opened,
            tainted,
            code=None if finished else code,
            declined=declined,
            sources=None if facts is None else facts.without(report.closed),
            brief=brief,
        )
        await self._chain_after(ended, workspace, answers=report.findings)
        await self._tell(workspace, task, role_id, finished=finished)

    async def _failed(  # noqa: PLR0913  # the task, how it ended, and its notes so far
        self,
        workspace: WorkspaceRow,
        tasks: AgentTasks,
        task: AgentTask,
        role_id: str,
        code: str,
        *,
        board: WorkBoard | None,
        opened: UUID | None,
    ) -> None:
        say(self._log, "agent_ask_failed", workspace=workspace.slug, role=role_id, code=code)
        await tasks.end(task.task_id, TaskState.FAILED, self._clock(), code=code)
        if board is not None:  # without the runner there is no board to write to (the log says why)
            words = blocked_text(self._title(role_id), code)
            await self._note(workspace, board, task, WorkStep.BLOCKED, words, answers=opened)
        await self._chain_after(StepEnd(task, False, board, opened, code=code), workspace)
        await self._tell(workspace, task, role_id, finished=False)

    async def _product_name(self, workspace: WorkspaceRow) -> str:
        """The tenant's own product name for the agent's prompt; "" (plain words) when it cannot be read."""
        if self._product is None:
            return ""
        try:
            return await self._product()
        except StoreError as exc:
            say(self._log, "agent_product_name_unread", workspace=workspace.slug, code=exc.code.value)
            return ""

    async def _chain_after(self, end: StepEnd, workspace: WorkspaceRow, *, answers: int = 0) -> None:
        """A chain's step ended: hand the work on, stop or finish; a scheduled task's result: to the Board.

        Never raises; nothing for a task a person gave.
        """
        if self.results is not None:
            await self.results.after(workspace, end, answers=answers)
        if self.chains is not None and end.task.chain is not None:
            await self.chains.after(workspace, end)

    async def _note(  # noqa: PLR0913  # where, which task, which note, its words, what it answers
        self,
        workspace: WorkspaceRow,
        board: WorkBoard,
        task: AgentTask,
        step: WorkStep,
        words: str,
        *,
        answers: UUID | None,
        customer_side: bool = False,
    ) -> UUID | None:
        """Post one note about ``task`` (checked, logged and audited by the runner); its id when kept."""
        note = WorkNote(
            task.task_id, task.agent_id, step, words, answers=answers, customer_side=customer_side
        )
        return (await board.post(workspace.slug, workspace.workspace_id, note)).message_id

    async def _first_title(self, workspace: WorkspaceRow, run_id: UUID | None) -> str | None:
        """The title of the run's first answer, for its "finished" note; ``None`` if it cannot be read."""
        if run_id is None:  # pragma: no cover  # a run that answered always has its row
            return None
        try:
            runs = await self._switches.runs_by_id(workspace.workspace_id, [run_id])
        except StoreError:
            return None
        found = [f for r in runs for f in r.findings]
        return found[0].title if found else None

    async def _role_of(self, workspace: WorkspaceRow, agent_id: UUID) -> str:
        view = await (await self._switches.agent_control()).view(workspace.workspace_id)
        return next((a.agent.role_id for a in view.agents if a.agent.agent_id == agent_id), "unknown")

    def _title(self, role_id: str) -> str:
        pack = self._library.get(role_id)
        return pack.title if pack is not None else "An agent"

    async def _tell(self, workspace: WorkspaceRow, task: AgentTask, role_id: str, *, finished: bool) -> None:
        """The phone alert, if one is set up: our own words only, never the task's."""
        del task  # its words never leave in an alert (SECURITY AU-2)
        if self._phone is None:
            return
        done = "finished a task" if finished else "could not finish a task"
        await self._phone(
            f"{self._title(role_id)} {done}",
            f"In {workspace.name}. Open Agent Zaaheen to read it.",
        )

    # ---- start and stop

    async def start(self) -> None:
        """At start: tasks left running are failed (interrupted); queued ones are picked up."""
        waiting: list[tuple[datetime, WorkspaceRow, UUID]] = []
        for workspace in self._workspaces() if self._workspaces is not None else ():
            try:
                tasks = await self._switches.agent_tasks(workspace.workspace_id)
                stopped = await tasks.interrupt(self._clock())
                queued = await tasks.queued_agents()
                await self._interrupted(workspace, stopped)
                if self.chains is not None:  # a result the Board sent back, lost when the app stopped
                    await self.chains.recover(workspace)
                if self.results is not None:
                    await self.results.recover(workspace)
            except StoreError as exc:
                say(
                    self._log, "agent_ask_failed", workspace=workspace.slug, role="asked", code=exc.code.value
                )
                continue
            if stopped or queued:
                say(
                    self._log,
                    "agent_tasks_resumed",
                    workspace=workspace.slug,
                    count=len(stopped),
                    waiting=len(queued),
                )
            waiting += [(since, workspace, agent_id) for agent_id, since in queued.items()]
        # The line for a turn is as it was before the stop: the longest waiting first, across all projects.
        for _, workspace, agent_id in sorted(waiting, key=lambda one: one[0]):
            self.wake(workspace, agent_id)

    async def _interrupted(self, workspace: WorkspaceRow, stopped: Sequence[AgentTask]) -> None:
        """A "blocked" note for each task cut off by a stop (its own conversation: the first is long gone)."""
        if not stopped:
            return
        board = (await self._switches.runner(self._model, workspace_tools=self._workspace_tools)).work_board()
        for task in stopped:
            words = blocked_text(self._title(await self._role_of(workspace, task.agent_id)), TASK_INTERRUPTED)
            await self._note(workspace, board, task, WorkStep.BLOCKED, words, answers=None)
            await self._chain_after(StepEnd(task, False, board), workspace)  # its chain run stops here

    async def close(self) -> None:
        """Stop every worker (a task cut off is marked interrupted at the next start)."""
        for worker in list(self._running.values()):
            worker.cancel()
        for worker in list(self._running.values()):
            with contextlib.suppress(asyncio.CancelledError):
                await worker

    # ---- reading

    async def answers(self, workspace: WorkspaceRow, agent_id: UUID) -> tuple[bool, list[AgentRun]]:
        """(working on a task now, its newest runs with their findings)."""
        runs = await self._switches.agent_runs(workspace.workspace_id, agent_id)
        return agent_id in self._running and not self._turns.waits(agent_id), runs

    async def tasks(self, workspace: WorkspaceRow, agent_id: UUID) -> list[TaskView]:
        """The agent's newest tasks, newest first, each with its run's findings once it has one."""
        tasks = await (await self._switches.agent_tasks(workspace.workspace_id)).of_agent(agent_id)
        ids = [t.run_id for t in tasks if t.run_id is not None]
        runs = {r.run_id: r for r in await self._switches.runs_by_id(workspace.workspace_id, ids)}
        return [TaskView(t, None if t.run_id is None else runs.get(t.run_id)) for t in tasks]

    async def latest(self, workspace: WorkspaceRow) -> dict[UUID, AgentTask]:
        """Each agent's newest task (the grid's idle / working / finished)."""
        return await (await self._switches.agent_tasks(workspace.workspace_id)).latest()

    async def unseen(self, workspaces: Sequence[WorkspaceRow]) -> list[Unseen]:
        """Every ended task not seen yet in ``workspaces``, newest first (the bell)."""
        found: list[Unseen] = []
        for workspace in workspaces:
            ended = await (await self._switches.agent_tasks(workspace.workspace_id)).unseen()
            if not ended:
                continue
            view = await (await self._switches.agent_control()).view(workspace.workspace_id)
            titles = {a.agent.agent_id: a.title for a in view.agents}
            found += [Unseen(workspace, titles.get(t.agent_id, "An agent"), t) for t in ended]
        return sorted(found, key=lambda u: u.task.finished_at or u.task.asked_at, reverse=True)

    async def seen(self, workspace: WorkspaceRow, task_ids: list[UUID] | None) -> int:
        """Mark ended tasks seen (``task_ids``, or all of the workspace's); how many."""
        return await (await self._switches.agent_tasks(workspace.workspace_id)).mark_seen(
            self._clock(), task_ids
        )

    async def wait(self) -> None:
        """Wait for every worker started so far (tests, and a calm shutdown)."""
        while self._running:
            await asyncio.gather(*self._running.values(), return_exceptions=True)


def ntfy_phone(
    topic: SecretStr,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    may_send: Callable[[], bool] | None = None,
) -> Phone:
    """One phone alert through the uptime alerts' ntfy topic (ADR-031); a failure is logged, never raised."""
    log = get_logger("agentzaaheen.ask")

    async def send(title: str, message: str) -> None:
        if may_send is not None and not may_send():
            say(log, "standby_send_held", kind="phone alert")
            return
        try:
            async with PushClient(topic, transport=transport) as pusher:
                await pusher.send(title, message)
        except SourceError as exc:  # NetError too: a refused topic or text, or a failed send
            say(log, "agent_task_alert_not_sent", code=exc.reason_code)

    return send
