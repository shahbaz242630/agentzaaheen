"""The runner: the one way an agent run starts, and the checks at its start and end (ADR-036, F11 slice 1).

:meth:`Runner.run` takes a job (a workspace and one of its agents, from the
job's own saved record, never from anything the run asks for) and the agent's
code. In order; the first failure wins:

**Before** (checkpoint 1):

1. Runs of this workspace that died halfway are closed as ``run.interrupted``.
2. Kill switches: stop everything, the workspace frozen, the agent paused.
3. The job's door (``AgentControl.may_run``): the agent and its workspace
   switched on, both caps set and not used up this month.
4. The agent's **frozen** role pack (the copy stored when the role was given).
5. The code is for that role; its tools are at most 6, every one known, none
   above the role's permission.
6. The agent's bookmarks (where it got to last time) are read.
7. The start is written down (``run_starts``) before the agent does anything.

A job that was not meant to run (switched off, paused, stopped) is **not
started**: a log line and an audit entry, no run row. Any other refusal is a
run that **did not run** (``denied``): it gets a run row, so the morning
briefing names it.

**During:** the agent gets a :class:`~agentzaaheen.core.runner.agent.RunTicket`
and must finish inside its time budget. Every tool it calls goes through the
ticket's :class:`~agentzaaheen.core.runner.door.ToolDoor` and the gate (checkpoint 2).

A workspace agent's run is also given today's date and its own newest
findings in its project (:mod:`~agentzaaheen.core.runner.recent_work`), as it
is given its lessons; a read that fails leaves them out, never the run.

**After** (checkpoint 5): the run's end and its findings are saved together;
its cost is added up from the Claude calls made for it (rounded up to the
cent), so its caps count it; the tokens a local model's server said it used
are added to them, with that model's name (its cost stays 0); one
plain-English line and one audit entry.
A finding that only repeats one the agent saved lately is not saved again when
nobody waits for the answer (``only_new``: its own schedule woke it). The run
then ends as ``nothing_found`` with ``run.nothing_new`` if nothing else is left
(:mod:`~agentzaaheen.core.runner.repeats`).
The agent's bookmarks move in that same save, after its findings, and only
when the run ended well with every finding kept (slice 4): a run that failed,
or had a finding held back, leaves them where they were, so the next run
sees the same thing again.
A run that never reaches its end is closed later as interrupted (step 1, and
the daily summary), with the cost of the calls it made.

Before the end is saved (checkpoint 4, :mod:`~agentzaaheen.core.runner.leak`):
a finding holding a secret is held back (named in the log, the audit chain and
the run row as ``run.leak_held_back``); one holding customer details it did not
declare is moved up to customer data. A run whose every finding was held back
did not deliver: ``could_not_run``.

Checkpoint 2 (every tool call) is ``policy.gate``; checkpoint 3 (answer shape) is
:mod:`~agentzaaheen.core.runner.shape`.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID, uuid4, uuid5

from pydantic import ValidationError

from agentzaaheen.core.llm_gateway import ChatModel, KnownNames, NameSource
from agentzaaheen.core.policy import (
    MAX_TOOLS_PER_AGENT,
    SKIPPED_REASONS,
    AgentControl,
    AgentMcpTools,
    AgentPolicy,
    AuditDraft,
    AuditOutcome,
    KillSwitches,
    Ledger,
    ProjectPolicy,
    RunRefusal,
    RunState,
    RunTools,
    load_kill_switches,
)
from agentzaaheen.core.policy.agent_mcp_tools import TARGET_KIND as MCP_TARGET_KIND
from agentzaaheen.core.policy.board import FIRST_HAND_ROLES, SYSTEM_SEAT, BoardSeat, seat_for
from agentzaaheen.core.policy.data_sources import SourceFacts, SourceState, absent
from agentzaaheen.core.policy.email_drafts import EMAIL_THREAD
from agentzaaheen.core.policy.lesson_advice import LessonLine, chosen, held_out, lines_of
from agentzaaheen.core.policy.tool_grants import GRANTED_ONLY
from agentzaaheen.core.registry.roles import needs_of, tools_of
from agentzaaheen.core.runner.agent import AgentResult, AgentWork, MessageDraft, RunTicket, SystemWork, _mint
from agentzaaheen.core.runner.door import DoorChecks, ToolDoor, ToolRun
from agentzaaheen.core.runner.leak import check_findings, check_messages
from agentzaaheen.core.runner.recent_work import PAST_RUNS, PastFinding, past_findings
from agentzaaheen.core.runner.repeats import only_new
from agentzaaheen.core.runner.shape import AgentFailedError, CheckedModel, NeedsALookError
from agentzaaheen.core.runner.today_facts import Collected, FactsGiven
from agentzaaheen.core.runner.work_posts import WorkBoard
from agentzaaheen.core.sdk import (
    Action,
    DataClass,
    Finding,
    ModelInfo,
    RunOutcome,
    RunRecord,
    ToolLevel,
    ToolSpec,
    Trust,
    combine_trust,
    get_logger,
    max_data_class,
    say,
)
from agentzaaheen.core.sdk.fact_view import role_view
from agentzaaheen.core.store import (
    AgentRows,
    AgentRun,
    AgentTasks,
    Board,
    BoardChannel,
    BoardMessage,
    Bookmarks,
    Database,
    Records,
    RoleVersionRows,
    RunStart,
    RunStarts,
    Scoped,
    StoreError,
)
from agentzaaheen.core.store.lesson_work import LessonWork
from agentzaaheen.core.store.work_groups import ROLE_PREFIX

# Not the agent's own: a workspace's tools for one run, e.g. its Our server folders (F18 slice 3b).
WorkspaceTools = Callable[[UUID], Awaitable[RunTools]]
# The built-in tools a person gave one agent of one workspace (ADR-045 E4: email.draft).
Grants = Callable[[UUID, UUID], Awaitable[frozenset[str]]]
_FINGERPRINT = re.compile(r"^[0-9a-f]{64}$")
_CODE = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)*$")
_SYSTEM = UUID("6f1c7c9e-2b1d-5e57-9a54-7a7a3b0e5c11")  # the namespace of built-in jobs' fixed ids
BOARD_READ = 10  # the newest messages of its channels a run reads (F14)
CLOSE_GRACE = timedelta(seconds=60)  # after the time budget: time to save the end before "interrupted"
_ACTOR = "system:runner"


class RunCode(StrEnum):
    """Why a run ended the way it did. Safe to log, store and show."""

    STOP_ALL = "run.stop_all"
    WORKSPACE_FROZEN = "run.workspace_frozen"
    AGENT_PAUSED = "run.agent_paused"
    NO_FROZEN_PACK = "run.no_frozen_pack"
    WRONG_ROLE = "run.wrong_role"
    TOO_MANY_TOOLS = "run.too_many_tools"
    UNKNOWN_TOOL = "run.unknown_tool"
    TOOL_NOT_IN_ROLE = "run.tool_not_in_role"  # its frozen job card does not name it (F15)
    TOOL_NOT_GRANTED = "run.tool_not_granted"  # a tool that needs a person's yes it was not given (E4)
    TOOL_ABOVE_PERMISSION = "run.tool_above_permission"
    START_NOT_WRITTEN = "run.start_not_written"
    TIME_BUDGET = "run.time_budget"
    CRASHED = "run.crashed"
    BAD_RESULT = "run.bad_result"
    END_NOT_WRITTEN = "run.end_not_written"
    LEAK_HELD_BACK = "run.leak_held_back"  # a finding held a secret: not saved (checkpoint 4)
    MESSAGE_HELD_BACK = "run.message_held_back"  # a board post held something private: not kept (F14)
    MESSAGE_REFUSED = "run.message_refused"  # a board post outside the role's seat or a closed thread (F14)
    NOTHING_NEW = "run.nothing_new"  # all it found, it had saved lately: not saved again
    BOOKMARKS_UNREADABLE = "run.bookmarks_unreadable"  # where the agent got to could not be read


_ENDED_WELL = frozenset({RunOutcome.OK, RunOutcome.NOTHING_FOUND})

# Not meant to run: said and audited (the daily summary counts them in one line), never a run row.
_NOT_STARTED = SKIPPED_REASONS


@dataclass(frozen=True)
class RunReport:
    """How one job went. ``run_id`` is set when a run row exists for it."""

    outcome: RunOutcome | None  # None: not started (it was not meant to run)
    code: str | None
    run_id: UUID | None = None
    findings: int = 0
    detail: str | None = None  # needs a look: the last refused answer's code
    held_back: int = 0  # findings not saved because they held a secret (checkpoint 4)
    bookmarks: int = 0  # bookmarks moved with the run's end
    messages: int = 0  # message-board posts kept (F14)
    messages_held_back: int = 0  # posts not kept: the leak check found something (checkpoint 4)
    messages_refused: int = 0  # posts not kept: not its channel, not shown to it, or a closed thread
    # What it wrote may hold customer words: it was shown a customer-side message, read private data, or
    # its role works with customers' words. Its "finished" note on the board is customer side then (ADR-049).
    customer_side: bool = False
    # The agent declined the task as outside its job card, and its finding saying so was kept.
    declined: bool = False
    closed: tuple[str, ...] = ()  # its tools that were closed for the whole run by the facts it was given

    @property
    def started(self) -> bool:
        """True when the job counted as a run (it ran, or it did not run and is named)."""
        return self.outcome is not None


class Runner:
    """Starts every agent run of one tenant, through the checkpoints, and closes it."""

    def __init__(  # noqa: PLR0913  # the database, whose, the job's door, the tools, the clock, the model, names
        self,
        db: Database,
        tenant_id: UUID,
        agents: AgentControl,
        tools: Mapping[str, ToolSpec],
        clock: Callable[[], datetime],
        *,
        model: ChatModel | None = None,
        names: NameSource | None = None,
        tool_runs: Mapping[str, ToolRun] | None = None,
        door_checks: DoorChecks | None = None,
        mcp_tools: AgentMcpTools | None = None,
        workspace_tools: WorkspaceTools | None = None,
        grants: Grants | None = None,
    ) -> None:
        self._grants = grants  # which tools that need a person's yes each agent was given (none: no one)
        self._db = db
        self._model = model  # agents never get it: only a CheckedModel that answers in their shape
        self._names = names  # our customers' names, for the leak check (none: names are not checked)
        self._tenant = tenant_id
        self._agents = agents
        self._tools = dict(tools)
        self._tool_runs = dict(tool_runs or {})  # how each read tool runs, when asked through a door
        self._door_checks = door_checks or DoorChecks()
        self._mcp_tools = mcp_tools  # the custom MCP tools the Chairman gave each agent (F20 3b-1b)
        self._workspace_tools = workspace_tools  # a workspace's own tools, e.g. its folders (F18 3b)
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.runner")

    def work_board(self) -> WorkBoard:
        """The notes of tasks given to this tenant's agents (ADR-049): the same leak check and turn limit."""
        return WorkBoard(self._db, self._tenant, self._clock, names=self._known_names, ledger=self._ledger)

    async def run(  # noqa: PLR0911  # each check can end the run
        self, workspace_id: UUID, agent_id: UUID, work: AgentWork, *, run_id: UUID | None = None
    ) -> RunReport:
        """Run ``work`` as agent ``agent_id`` of ``workspace_id``, if every check says yes.

        ``run_id`` lets a task given to the agent share its id with the run that works it (ADR-049: the
        task's notes on the board name that run, so the page can open the task from them).
        """
        await self._agents.close_interrupted(workspace_id)
        now = self._clock()
        scope = self._db.scoped(self._tenant, workspace_id)
        stopped = _stopped(await load_kill_switches(self._db, self._tenant), workspace_id, agent_id)
        if stopped is not None:
            return await self._not_started(workspace_id, agent_id, stopped, now)
        permit = await self._agents.may_run(workspace_id, agent_id)
        if permit.refusal is not None and permit.refusal in _NOT_STARTED:
            return await self._not_started(workspace_id, agent_id, permit.refusal, now)
        agent = permit.agent or await AgentRows(scope).get(agent_id)
        if agent is None:  # pragma: no cover  # may_run said the agent exists a moment ago
            return await self._not_started(workspace_id, agent_id, RunRefusal.NO_AGENT, now)
        who = _Who(agent_id, agent.role_id, agent.version)
        run_id = run_id or uuid4()
        if permit.refusal is not None:
            return await self._denied(scope, who, permit.refusal, now, run_id=run_id)
        pack = await RoleVersionRows(self._db.scoped(self._tenant)).get(agent.role_id, agent.version)
        if pack is None:
            return await self._denied(scope, who, RunCode.NO_FROZEN_PACK, now, run_id=run_id)
        named = tools_of(pack.files.get("ROLE.md", ""))
        # A tool that needs a person's yes (email.draft) is only eligible from the card until it was given.
        ungranted = GRANTED_ONLY - await self._granted(workspace_id, agent_id)
        work = self._with_role_tools(work, named - ungranted, pack.permission)
        if work.tools & ungranted:
            return await self._denied(scope, who, RunCode.TOOL_NOT_GRANTED, now, run_id=run_id)
        refused = self._check_tools(work, agent.role_id, pack.permission, named=named)
        if refused is not None:
            return await self._denied(scope, who, refused, now, run_id=run_id)
        return await self._start_and_work(
            scope,
            who,
            work,
            pack=pack.files,
            now=now,
            run_id=run_id,
            ceiling=ToolLevel(pack.permission),
            seat=seat_for(agent.role_id, pack.files),
            advised=True,
        )

    async def sources(self, workspace_id: UUID, agent_id: UUID) -> SourceFacts:
        """How the data tools of the agent's **frozen** card stand in its project now; nothing is run.

        Asked before a task is worked: a scheduled one with nothing to work on does not start, and any
        other is told what it can read. An agent without a card has no facts (its run says why).
        """
        agent = await AgentRows(self._db.scoped(self._tenant, workspace_id)).get(agent_id)
        pack = (
            None
            if agent is None
            else await RoleVersionRows(self._db.scoped(self._tenant)).get(agent.role_id, agent.version)
        )
        if pack is None:
            return SourceFacts()
        card = pack.files.get("ROLE.md", "")
        found = await self._workspace_found(workspace_id)
        # A run is handed the workspace's own read tools too (its folders), whatever its card names.
        named = tools_of(card) | {n for n, spec in found.specs.items() if spec.level is ToolLevel.READ}
        states = {
            name: self._stands(name, found)
            for name in sorted(named)
            if (spec := self._tools.get(name)) is None or spec.level is ToolLevel.READ
        }
        custom = await self._has_custom(workspace_id, agent_id)
        return SourceFacts(states, needs_of(card), custom=custom, linked=found.linked, unsure=found.unsure)

    def _stands(self, name: str, found: RunTools) -> SourceState:
        """How the source behind one tool stands: its own word for it, else what can be told from here."""
        said = found.stands.get(name)
        if said is not None:
            return said
        if name in found.runs or name in self._tool_runs:
            return SourceState.READY
        # Known here but nobody runs it, or a source of the workspace failed: never called "not set up".
        return SourceState.UNCHECKED if name in self._tools or found.unsure else absent(name)

    async def _has_custom(self, workspace_id: UUID, agent_id: UUID) -> bool:
        """Whether a person gave the agent a custom server's tool (yes when that cannot be read)."""
        if self._mcp_tools is None:
            return False
        try:
            return any(g.agent_id == agent_id for g in await self._mcp_tools.given(workspace_id))
        except StoreError as exc:
            say(self._log, "agent_tools_unreadable", agent_id=str(agent_id), code=exc.code.value)
            return True

    async def run_system(
        self, workspace_id: UUID, work: SystemWork, *, run_id: UUID | None = None
    ) -> RunReport:
        """Run a built-in job (the scout) for ``workspace_id``: stop switches, tools, start, time, shape, end.

        It has no workspace agent, switch or cap (it is read-only and spends nothing); a stop switch still
        stops it. ``run_id`` lets the job's own record (the scout's run) share the run's id.
        """
        if not _FINGERPRINT.fullmatch(work.version):
            raise ValueError("a built-in job must name the SHA-256 of its instructions")
        await self._agents.close_interrupted(workspace_id)
        now = self._clock()
        scope = self._db.scoped(self._tenant, workspace_id)
        who = _Who(system_agent_id(work.role_id), work.role_id, work.version)
        stopped = _stopped(await load_kill_switches(self._db, self._tenant), workspace_id, who.agent_id)
        if stopped is not None:
            return await self._not_started(workspace_id, who.agent_id, stopped, now, role=work.role_id)
        refused = self._check_tools(work, work.role_id, "read")  # built-in jobs only ever read
        if refused is not None:
            return await self._denied(scope, who, refused, now)
        return await self._start_and_work(
            scope,
            who,
            work,
            pack={},
            now=now,
            run_id=run_id or uuid4(),
            ceiling=ToolLevel.READ,
            seat=SYSTEM_SEAT,
        )

    async def _start_and_work(  # noqa: PLR0913  # where, who, its instructions, the code, when, which run
        self,
        scope: Scoped,
        who: _Who,
        work: AgentWork,
        *,
        pack: Mapping[str, str],
        now: datetime,
        run_id: UUID,
        ceiling: ToolLevel,
        seat: BoardSeat,
        advised: bool = False,
    ) -> RunReport:
        workspace_id = scope.require_workspace()
        try:
            bookmarks = await Bookmarks(scope).of(who.agent_id)
        except StoreError:
            return await self._denied(scope, who, RunCode.BOOKMARKS_UNREADABLE, now, run_id=run_id)
        board = await self._board(scope, who, seat, now)
        deadline = now + timedelta(seconds=work.budget.seconds) + CLOSE_GRACE
        start = RunStart(run_id, who.agent_id, who.role_id, who.version, now, deadline)
        try:
            opened = await RunStarts(scope).open(start)
        except StoreError as exc:
            say(
                self._log,
                "agent_run_not_started",
                agent_id=str(who.agent_id),
                reason=RunCode.START_NOT_WRITTEN.value,
                code=exc.code.value,
            )
            await self._audit(
                "run.start",
                AuditOutcome.DENY,
                RunCode.START_NOT_WRITTEN,
                workspace_id=workspace_id,
                agent_id=who.agent_id,
                now=now,
            )
            return RunReport(None, RunCode.START_NOT_WRITTEN)
        if not opened:  # a run id given twice (a built-in job's own record): never run it again
            return RunReport(None, RunCode.START_NOT_WRITTEN)
        say(
            self._log,
            "agent_run_started",
            role=who.role_id,
            agent_id=str(who.agent_id),
            run_id=str(run_id),
            seconds=work.budget.seconds,
        )
        await self._audit(
            "run.start",
            AuditOutcome.ALLOW,
            None,
            workspace_id=workspace_id,
            agent_id=who.agent_id,
            now=now,
            run_id=run_id,
        )
        checked = (
            CheckedModel(self._model, role=who.role_id, run_id=str(run_id))
            if self._model is not None
            else None
        )
        door, facts = await self._door(who, work, card=pack.get("ROLE.md", ""), workspace_id=workspace_id,
                                       run_id=run_id, now=now, ceiling=ceiling)  # fmt: skip
        # Said for a model agent only: a code agent never asks the door, it is given its data.
        if door.cannot_run and callable(getattr(work, "with_tools", None)):
            say(self._log, "agent_tools_cannot_run", role=who.role_id, run_id=str(run_id),
                tools=", ".join(door.cannot_run))  # fmt: skip
        lessons = await self._lessons(scope, who, run_id, now) if advised else ()
        before = await self._before(scope, who) if advised else ()
        past = self._past(scope, who, before)
        ticket = _mint(
            run_id=run_id,
            workspace_id=workspace_id,
            agent_id=who.agent_id,
            role_id=who.role_id,
            version=who.version,
            pack=pack,
            tools=work.tools,
            budget=work.budget,
            started_at=now,
            model=checked,
            bookmarks=bookmarks,
            door=door,
            board=board,
            seat=seat,
            lessons=lessons,
            past=past,
            facts=facts,
        )
        worked = await _work(work, ticket)
        steps = checked.attempts if checked is not None else 0
        # A run that read data that must never reach a cloud model (a folder's passages) posts nothing to
        # ``board`` (its readers run on Claude) and its other posts are customer side (F18 slice 3b).
        private = door.state.data_class is DataClass.CUSTOMER_PII
        # A chain step handed words that may hold customer text (ADR-049 slice b): its posts are too.
        handed = getattr(work, "customer_side_input", False) is True
        seen = _Seen(seat, board, private=private, handed=handed)
        said = before if getattr(work, "only_new", False) is True else ()
        return await self._end(scope, start, worked, steps, door, seen=seen, local=checked, before=said)

    async def _door(  # noqa: PLR0913  # who, what, where, which run, when, how high
        self,
        who: _Who,
        work: AgentWork,
        *,
        card: str,
        workspace_id: UUID,
        run_id: UUID,
        now: datetime,
        ceiling: ToolLevel,
    ) -> tuple[ToolDoor, FactsGiven | None]:
        """The run's one door to its tools, as the gate sees it: this agent, its tools, its permission.

        Its tools are its own (the code's), the workspace's (its Our server folders, F18 3b) and the
        custom MCP tools the Chairman gave it, as many as fit. With it, the facts the run is given: internal
        ones close every tool that carries words out, as an answer of ``github.read`` does, from the start.
        """
        agent = str(who.agent_id)  # the id a pause switch names
        found = await self._workspace_found(workspace_id)
        ours = self._ours(found, room=MAX_TOOLS_PER_AGENT - len(work.tools))
        given = await self._given(
            who, work, workspace_id=workspace_id, run_id=run_id, ceiling=ceiling, taken=len(ours.specs)
        )
        gives_out = any(spec.outbound for spec in given.specs.values())
        given = RunTools({**ours.specs, **given.specs}, {**ours.runs, **given.runs}, given.targets)
        facts = await self._facts(
            who, work, card, gives_out=gives_out, workspace_id=workspace_id, run_id=run_id, now=now
        )
        inside = facts is not None and facts.inside
        untrusted = inside or getattr(work, "untrusted_input", False) is True
        door = ToolDoor(
            self._db,
            self._tenant,
            state=RunState(
                run_id=run_id,
                agent=agent,
                project_id=workspace_id,
                started_at=now,
                # A step done again from a reviewer's notes starts untrusted, before any tool (ADR-051).
                trust=Trust.UNTRUSTED if untrusted else Trust.TRUSTED,
                data_class=DataClass.INTERNAL if inside else DataClass.PUBLIC,
            ),
            agent=AgentPolicy(
                agent=agent, tools=work.tools | frozenset(given.specs), ceiling=ceiling, budget=work.budget
            ),
            project=ProjectPolicy(project_id=workspace_id, ceiling=ceiling),
            specs={**given.specs, **self._tools},
            runs={**given.runs, **self._tool_runs, **self._own_runs(found, work.tools)},
            checks=self._door_checks.with_workspace(found.args, found.owners).with_owner(
                MCP_TARGET_KIND, given.owns
            ),
            names=await self._known_names(),
            clock=self._clock,
            # How the workspace builds the proposals of our own draft tools this run holds (email.draft).
            drafters={n: d for n, d in found.drafters.items() if n in work.tools and n in self._tools},
        )
        return door, facts

    async def _facts(  # noqa: PLR0913  # who, what, by which card, and for which run
        self,
        who: _Who,
        work: AgentWork,
        card: str,
        *,
        gives_out: bool,  # a person gave it a tool that carries words out
        workspace_id: UUID,
        run_id: UUID,
        now: datetime,
    ) -> FactsGiven | None:
        """Its role's part of the fact sheet, once the task (whose id the run shares) keeps which sheet it is.

        A sheet that is not kept is not given: the Board could not check against it. ``None``: a job that
        was not asked about sheets at all (a built-in one). Work sent back holds its last result and the
        Board's points: once a run of it had internal facts, this one is closed too, whatever it is given.
        """
        collected = getattr(work, "facts", None)
        if not isinstance(collected, Collected):
            return None
        tasks = AgentTasks(self._db.scoped(self._tenant, workspace_id))
        carried = False
        if getattr(work, "untrusted_input", False) is True:
            try:
                carried = await tasks.inside(run_id)
            except StoreError as exc:  # not known is closed
                carried = True
                say(self._log, "facts_past_unread", role=who.role_id, run_id=str(run_id), code=exc.code.value)
        sheet, code = collected.sheet, "sheet.none"
        if sheet is not None:
            view = role_view(
                sheet, who.role_id, tools=tools_of(card), card=card, now=now, gives_out=gives_out
            )
            given = FactsGiven.of(sheet, view, now=now, carried=carried)
            parts = [section.value for section in view.sections] if given.told else []
            try:
                kept = await tasks.give_sheet(run_id, sheet.id, public=not given.inside, parts=parts)
            except StoreError as exc:
                kept, code = False, exc.code.value
            if kept:
                say(self._log, "facts_given", role=who.role_id, run_id=str(run_id), chars=len(view.text),
                    count=view.left_out, outcome="internal" if given.inside else "public")  # fmt: skip
                return given
        say(self._log, "facts_not_given", role=who.role_id, run_id=str(run_id), code=code)
        return FactsGiven(None, carried=carried)

    async def _granted(self, workspace_id: UUID, agent_id: UUID) -> frozenset[str]:
        """The tools that need a person's yes this agent was given; none if they cannot be read."""
        if self._grants is None:
            return frozenset()
        try:
            return await self._grants(workspace_id, agent_id)
        except Exception as exc:  # noqa: BLE001  # not known to be given is not given (fail closed)
            say(self._log, "agent_tools_unreadable", agent_id=str(agent_id),
                code=f"runner.grants.{type(exc).__name__.lower()}"[:60])  # fmt: skip
            return frozenset()

    async def _workspace_found(self, workspace_id: UUID) -> RunTools:
        """What the workspace offers this run (nothing if it has no tools or they fail)."""
        if self._workspace_tools is None:
            return RunTools()
        try:
            return await self._workspace_tools(workspace_id)
        except Exception as exc:  # noqa: BLE001  # a workspace tool that fails is left out, never the run
            say(self._log, "workspace_tools_unreadable", workspace=str(workspace_id),
                code=f"runner.workspace_tools.{type(exc).__name__.lower()}"[:60])  # fmt: skip
            return RunTools(unsure=True)

    def _ours(self, found: RunTools, *, room: int) -> RunTools:
        """The workspace's own extra read tools for this run (e.g. ``folder.search``), as many as fit."""
        if room < 1:
            return RunTools()
        reads = sorted(n for n, spec in found.specs.items() if spec.level is ToolLevel.READ)
        names = [n for n in reads if n not in self._tools][:room]  # never one of our own names
        runs = {n: found.runs[n] for n in names if n in found.runs}
        return RunTools({n: found.specs[n] for n in names}, runs)

    def _own_runs(self, found: RunTools, held: frozenset[str]) -> dict[str, ToolRun]:
        """How the workspace runs some of **our** read tools for its own project (F15 slice 4).

        Only the run comes from the workspace (e.g. ``github.read`` reading that project's numbers): the
        spec, and whether the agent may use the tool at all, stay ours (its frozen card). A tool we
        already run for every workspace keeps our run.
        """
        return {
            name: run
            for name, run in found.runs.items()
            if name in held
            and name not in self._tool_runs
            and (spec := self._tools.get(name)) is not None
            and spec.level is ToolLevel.READ
        }

    async def _given(  # noqa: PLR0913  # who, what, where, which run, how high, what is taken
        self,
        who: _Who,
        work: AgentWork,
        *,
        workspace_id: UUID,
        run_id: UUID,
        ceiling: ToolLevel,
        taken: int = 0,
    ) -> RunTools:
        """The custom tools given to this agent that this run may use; none if they cannot be read."""
        if self._mcp_tools is None:
            return RunTools()
        try:
            given = await self._mcp_tools.for_run(
                workspace_id,
                who.agent_id,
                run_id,
                ceiling=ceiling,
                room=MAX_TOOLS_PER_AGENT - len(work.tools) - taken,
            )
        except StoreError as exc:
            say(self._log, "agent_tools_unreadable", agent_id=str(who.agent_id), code=exc.code.value)
            return RunTools()
        # A given tool never takes the name of one of our own.
        specs = {name: spec for name, spec in given.specs.items() if name not in self._tools}
        runs = {name: run for name, run in given.runs.items() if name in specs}
        return RunTools(specs, runs, frozenset(n for n in given.targets if n in specs))

    def _with_role_tools(self, work: AgentWork, named: frozenset[str], permission: str) -> AgentWork:
        """A model agent's work with the tools its frozen card names that exist here and fit its permission.

        Code agents name their own tools; a model agent (one that takes them, ``with_tools``) gets them
        from its card, so it can never be handed more (F15).
        """
        takes = getattr(work, "with_tools", None)
        if not callable(takes):
            return work
        ceiling = ToolLevel(permission)
        usable = sorted(
            name
            for name in named
            if (spec := self._tools.get(name)) is not None
            and spec.level is not ToolLevel.FORBIDDEN
            and spec.level.rank <= ceiling.rank
        )
        given: AgentWork = takes(frozenset(usable[:MAX_TOOLS_PER_AGENT]))
        return given

    def _check_tools(
        self, work: AgentWork, role_id: str, permission: str, *, named: frozenset[str] | None = None
    ) -> RunCode | None:
        """Why the work's own tools may not run, or ``None``. ``named``: its frozen card's Tools row."""
        if work.role_id != role_id:
            return RunCode.WRONG_ROLE
        if named is not None and not work.tools <= named:
            return RunCode.TOOL_NOT_IN_ROLE
        ceiling = ToolLevel(permission)
        try:
            AgentPolicy(agent=role_id, tools=work.tools, ceiling=ceiling, budget=work.budget)
        except ValidationError:
            return RunCode.TOO_MANY_TOOLS
        for name in sorted(work.tools):
            spec = self._tools.get(name)
            if spec is None or spec.name != name:
                return RunCode.UNKNOWN_TOOL
            if spec.level is ToolLevel.FORBIDDEN or spec.level.rank > ceiling.rank:
                return RunCode.TOOL_ABOVE_PERMISSION
        return None

    async def _end(  # noqa: PLR0913  # where, which run, how it went, its steps, its door, its board, its model
        self,
        scope: Scoped,
        start: RunStart,
        worked: _Worked,
        steps: int,
        door: ToolDoor,
        *,
        seen: _Seen,
        local: CheckedModel | None = None,
        before: Sequence[AgentRun] = (),
    ) -> RunReport:
        """``before``: the agent's earlier runs whose findings are not saved again (none: all are saved)."""
        outcome, code, result = worked.outcome, worked.code, worked.result
        workspace = scope.require_workspace()
        names = await self._known_names()
        checked = check_findings(result.findings if result is not None else (), names)
        posts, posts_held = check_messages(result.messages if result is not None else (), names)
        if checked.held_back or checked.retagged:
            await self._said_leaks(start, workspace, checked.held_back, checked.retagged)
        if checked.held_back:
            code = code or RunCode.LEAK_HELD_BACK
            if not checked.kept and not (result is not None and result.delivered):
                outcome = RunOutcome.COULD_NOT_RUN  # nothing it found could be kept: it did not deliver
        now = self._clock()
        kept_drafts = list(checked.kept)
        if before and result is not None and not result.declined:
            kept_drafts = only_new(checked.kept, start.started_at, before)
        repeated = len(checked.kept) - len(kept_drafts)
        if repeated:
            say(self._log, "agent_findings_repeated", role=start.role_id, run_id=str(start.run_id),
                count=repeated)  # fmt: skip
            if not kept_drafts and result is not None and not result.delivered:
                outcome, code = RunOutcome.NOTHING_FOUND, code or RunCode.NOTHING_NEW
        findings = [
            Finding(tenant_id=self._tenant, project_id=workspace, run_id=start.run_id, **d.model_dump())
            for d in kept_drafts
        ]
        messages: list[BoardMessage] = []
        refused: list[str] = []
        for post in posts:
            placed = _place(post, seen)
            if isinstance(placed, str):
                refused.append(placed)
                continue
            channel, thread, customer_side = placed
            message_id = uuid4()
            messages.append(
                BoardMessage(
                    id=message_id,
                    tenant_id=self._tenant,
                    project_id=workspace,
                    author=f"agent:{start.agent_id}",
                    role=start.role_id,
                    run_id=start.run_id,
                    kind=post.kind,
                    body=post.body,
                    posted_at=now,
                    channel=channel,
                    thread_id=thread or message_id,
                    customer_side=customer_side,
                )
            )
        # Bookmarks move only past what was saved: nothing held back. (Only a run that ended well has a
        # result; one that failed, timed out or needs a look has none, so its bookmarks stay too.)
        moves = dict(result.bookmarks) if result is not None and not checked.held_back else {}
        # What its tools brought in counts too: a run that read untrusted or private data says so.
        trust, data_class = door.state.trust, door.state.data_class
        for finding in findings:
            trust = combine_trust(trust, finding.trust)
            data_class = max_data_class(data_class, finding.data_class)
        try:
            calls = await RunStarts(scope).calls(start.run_id)
            record = RunRecord(
                id=start.run_id,
                tenant_id=self._tenant,
                project_id=workspace,
                agent=str(start.agent_id),
                agent_version=start.version,
                prompt_hash=start.version,
                data_class_max=data_class,
                trust=trust,
                model=_local_model(local),
                steps=steps,
                # Claude's calls from the gate's rows; a local model's from what its server said (cost 0).
                tokens_in=calls.tokens_in + (local.tokens_in if local is not None else 0),
                tokens_out=calls.tokens_out + (local.tokens_out if local is not None else 0),
                cost_minor_units=calls.cost_minor,
                started_at=start.started_at,
                duration_ms=max(0, int((now - start.started_at).total_seconds() * 1000)),
                outcome=outcome,
                error_code=code,
            )
            closed = await Records(scope).end_run(
                record, findings, moves, moved_at=now, proposals=door.proposals, messages=messages
            )
        except StoreError as exc:
            # The start stays without an end: it is closed as interrupted after its deadline.
            say(
                self._log,
                "agent_run_end_not_saved",
                role=start.role_id,
                run_id=str(start.run_id),
                code=exc.code.value,
            )
            await self._audit(
                "run.end",
                AuditOutcome.DENY,
                RunCode.END_NOT_WRITTEN,
                workspace_id=workspace,
                agent_id=start.agent_id,
                now=now,
                run_id=start.run_id,
            )
            return RunReport(
                RunOutcome.COULD_NOT_RUN,
                RunCode.END_NOT_WRITTEN,
                start.run_id,
                detail=worked.detail,
                held_back=checked.held_back,
            )
        say(
            self._log,
            "agent_run_ended",
            role=start.role_id,
            run_id=str(start.run_id),
            outcome=outcome.value,
            reason=code or "none",
            findings=len(findings),
            cost_minor=calls.cost_minor,
            bookmarks=len(moves),
        )
        ok = outcome in _ENDED_WELL
        await self._audit(
            "run.end",
            AuditOutcome.ALLOW if ok else AuditOutcome.DENY,
            code,
            workspace_id=workspace,
            agent_id=start.agent_id,
            now=now,
            run_id=start.run_id,
            extra={"outcome": outcome.value},
        )
        await self._said_drafts(start, workspace, door.proposals)
        kept = [m for m in messages if m.id not in closed]
        refused += [_THREAD_CLOSED] * (len(messages) - len(kept))
        await self._said_posts(start, workspace, kept, posts_held)
        await self._said_refused(start, workspace, refused)
        return RunReport(
            outcome,
            code,
            start.run_id,
            len(findings),
            worked.detail,
            checked.held_back,
            len(moves),
            len(kept),
            posts_held,
            len(refused),
            customer_side=_tainted(seen) or data_class is DataClass.CUSTOMER_PII,
            declined=outcome is RunOutcome.OK and result is not None and result.declined,
            closed=door.closed,
        )

    async def _lessons(self, scope: Scoped, who: _Who, run_id: UUID, now: datetime) -> tuple[LessonLine, ...]:
        """The active lessons for the run's role (ADR-050 slice 2), each recorded as given to it, audited.

        About 1 run in 10 is held out and gets none. They are advice, not a must: if they cannot be read or
        recorded, the run goes on without them (a line says so).
        """
        workspace = str(scope.require_workspace())
        if held_out(run_id):
            say(self._log, "lessons_held_out", project_id=workspace, role=who.role_id, run_id=str(run_id))
            return ()
        try:
            work = LessonWork(scope)
            given = chosen(await work.active_for(f"{ROLE_PREFIX}{who.role_id}"))
            if given:
                audits = [self._ledger.chained(_given(lesson.id, run_id, scope, now)) for lesson in given]
                await work.give(run_id, [lesson.id for lesson in given], at=now, audits=audits)
        except StoreError as exc:
            say(self._log, "lessons_not_given", project_id=workspace, role=who.role_id, code=exc.code.value)
            return ()
        if given:
            say(
                self._log, "lessons_given", project_id=workspace, role=who.role_id, run_id=str(run_id),
                count=len(given),
            )  # fmt: skip
        return lines_of(given)

    async def _before(self, scope: Scoped, who: _Who) -> tuple[AgentRun, ...]:
        """The agent's own newest runs in its project, with their findings; none if they cannot be read.

        Context, not a must (agent quality, 21 Dec): a read that fails leaves them out and says so.
        """
        workspace = str(scope.require_workspace())
        try:
            return tuple(await Records(scope).agent_runs(str(who.agent_id), limit=PAST_RUNS))
        except StoreError as exc:
            say(self._log, "past_findings_unreadable", project_id=workspace, role=who.role_id,
                code=exc.code.value)  # fmt: skip
            return ()

    def _past(self, scope: Scoped, who: _Who, before: Sequence[AgentRun]) -> tuple[PastFinding, ...]:
        """Its newest findings, as its prompt shows them."""
        past = past_findings(before)
        if past:
            workspace = str(scope.require_workspace())
            say(self._log, "past_findings_given", project_id=workspace, role=who.role_id, count=len(past))
        return past

    async def _board(
        self, scope: Scoped, who: _Who, seat: BoardSeat, now: datetime
    ) -> tuple[BoardMessage, ...]:
        """Its channels' newest messages for the run to read; none (and a line) if they can't be read."""
        try:
            return tuple(
                await Board(scope).readable(
                    seat.channels,
                    customer_side=seat.reads_customer_side,
                    told_by=None if seat.reads_retold else FIRST_HAND_ROLES,
                    now=now,
                    limit=BOARD_READ,
                )
            )
        except StoreError as exc:  # the board is context, not a must: the run goes on without it
            say(self._log, "board_unreadable", role=who.role_id, code=exc.code.value)
            return ()

    async def _said_posts(
        self, start: RunStart, workspace: UUID, kept: Sequence[BoardMessage], held_back: int
    ) -> None:
        """A line and an audit entry per message kept, and one for those held back (never the text)."""
        for message in kept:
            say(
                self._log,
                "board_message_posted",
                role=start.role_id,
                run_id=str(start.run_id),
                kind=message.kind.value,
                channel=message.channel.value,
            )
            await self._audit(
                "board.message_posted",
                AuditOutcome.ALLOW,
                None,
                workspace_id=workspace,
                agent_id=start.agent_id,
                now=message.posted_at,
                run_id=start.run_id,
                extra={
                    "message_id": str(message.id),
                    "kind": message.kind.value,
                    "channel": message.channel.value,
                    "thread_id": str(message.thread),
                },
            )
        if held_back:
            say(
                self._log,
                "board_message_held_back",
                role=start.role_id,
                run_id=str(start.run_id),
                held_back=held_back,
            )
            await self._audit(
                "board.message_held_back",
                AuditOutcome.DENY,
                RunCode.MESSAGE_HELD_BACK,
                workspace_id=workspace,
                agent_id=start.agent_id,
                now=self._clock(),
                run_id=start.run_id,
                extra={"held_back": str(held_back)},
            )

    async def _said_drafts(self, start: RunStart, workspace: UUID, proposals: Sequence[Action]) -> None:
        """A line and an audit entry per email draft kept with the run (references only, never words)."""
        for action in proposals:
            if action.target_kind != EMAIL_THREAD:
                continue
            outcome = "ready" if action.leak_check_passed else "held"
            say(self._log, "email_draft_proposed", role=start.role_id, run_id=str(start.run_id),
                outcome=outcome)  # fmt: skip
            await self._audit(
                "email.draft_proposed",
                AuditOutcome.ALLOW if action.leak_check_passed else AuditOutcome.DENY,
                "email.draft_ready" if action.leak_check_passed else "email.draft_held",
                workspace_id=workspace,
                agent_id=start.agent_id,
                now=self._clock(),
                run_id=start.run_id,
                extra={
                    "action_id": str(action.id),
                    "email": f"email:{action.target_ref}",
                    "tainted": str(action.tainted).lower(),
                },
            )

    async def _said_refused(self, start: RunStart, workspace: UUID, refused: Sequence[str]) -> None:
        """A line and an audit entry per message not kept for where it was going (never the text)."""
        for reason in refused:
            say(
                self._log,
                "board_message_refused",
                role=start.role_id,
                run_id=str(start.run_id),
                reason=reason,
            )
            await self._audit(
                "board.message_refused",
                AuditOutcome.DENY,
                RunCode.MESSAGE_REFUSED,
                workspace_id=workspace,
                agent_id=start.agent_id,
                now=self._clock(),
                run_id=start.run_id,
                extra={"why": reason},
            )

    async def _known_names(self) -> KnownNames | None:
        """Our customers' names for the leak check, or ``None`` (no list, or it could not be read)."""
        if self._names is None:
            return None
        try:
            return await self._names.known_names()
        except Exception:  # noqa: BLE001  # whatever failed, the other nets still run
            say(self._log, "leak_names_unreadable")
            return None

    async def _said_leaks(self, start: RunStart, workspace: UUID, held_back: int, retagged: int) -> None:
        """One line and one audit entry for what the leak check changed (kinds and counts, never the text)."""
        say(
            self._log,
            "agent_findings_leak_checked",
            role=start.role_id,
            run_id=str(start.run_id),
            held_back=held_back,
            retagged=retagged,
        )
        await self._audit(
            "run.leak_check",
            AuditOutcome.DENY if held_back else AuditOutcome.ALLOW,
            RunCode.LEAK_HELD_BACK if held_back else None,
            workspace_id=workspace,
            agent_id=start.agent_id,
            now=self._clock(),
            run_id=start.run_id,
            extra={"held_back": str(held_back), "retagged": str(retagged)},
        )

    async def _not_started(  # where, who, why, when, and the role when already known
        self, workspace_id: UUID, agent_id: UUID, code: str, now: datetime, *, role: str | None = None
    ) -> RunReport:
        say(self._log, "agent_run_not_started", agent_id=str(agent_id), reason=code, code=code)
        named: dict[str, str] = {"role": role} if role is not None else {}
        if role is None:
            try:  # the role names the skip in the daily summary; without one it is still counted
                agent = await AgentRows(self._db.scoped(self._tenant, workspace_id)).get(agent_id)
                if agent is not None:
                    named["role"] = agent.role_id
            except StoreError:
                pass
        await self._audit(
            "run.start",
            AuditOutcome.DENY,
            code,
            workspace_id=workspace_id,
            agent_id=agent_id,
            now=now,
            extra=named,
        )
        return RunReport(None, code)

    async def _denied(  # where, who, why, when, and which run
        self, scope: Scoped, who: _Who, code: str, now: datetime, *, run_id: UUID | None = None
    ) -> RunReport:
        """A run that did not run: its own row (outcome ``denied``), so the briefing names it."""
        workspace = scope.require_workspace()
        record = RunRecord(
            id=run_id or uuid4(),
            tenant_id=self._tenant,
            project_id=workspace,
            agent=str(who.agent_id),
            agent_version=who.version,
            prompt_hash=who.version,
            data_class_max=DataClass.PUBLIC,
            trust=Trust.TRUSTED,
            steps=0,
            tokens_in=0,
            tokens_out=0,
            cost_minor_units=0,
            started_at=now,
            duration_ms=0,
            outcome=RunOutcome.DENIED,
            error_code=code,
        )
        say(
            self._log,
            "agent_run_denied",
            role=who.role_id,
            agent_id=str(who.agent_id),
            reason=code,
            code=code,
        )
        try:
            await Records(scope).end_run(record, ())
        except StoreError as exc:
            say(
                self._log,
                "agent_run_end_not_saved",
                role=who.role_id,
                run_id=str(record.id),
                code=exc.code.value,
            )
        await self._audit(
            "run.start",
            AuditOutcome.DENY,
            code,
            workspace_id=workspace,
            agent_id=who.agent_id,
            now=now,
            run_id=record.id,
        )
        return RunReport(RunOutcome.DENIED, code, record.id)

    async def _audit(  # noqa: PLR0913  # each is a separate audit field
        self,
        action: str,
        outcome: AuditOutcome,
        code: str | None,
        *,
        workspace_id: UUID,
        agent_id: UUID,
        now: datetime,
        run_id: UUID | None = None,
        extra: dict[str, str] | None = None,
    ) -> None:
        details: dict[str, str | int | bool | None] = {"agent_id": str(agent_id), **(extra or {})}
        if run_id is not None:
            details["run_id"] = str(run_id)
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=_ACTOR,
                action=action,
                outcome=outcome,
                reason_code=code or "run.ok",
                correlation_id=run_id or uuid4(),
                project_id=workspace_id,
                target_ref=f"agent:{agent_id}",
                details=details,
            )
        )


@dataclass(frozen=True)
class _Who:
    """Who a run is for: the agent (or a built-in job's fixed id), its role, and what it runs."""

    agent_id: UUID
    role_id: str
    version: str


@dataclass(frozen=True)
class _Worked:
    """How the agent's part went. ``detail``: the last refused answer's code when it needs a look."""

    outcome: RunOutcome
    code: str | None
    result: AgentResult | None = None
    detail: str | None = None


@dataclass(frozen=True)
class _Seen:
    """Where the run may post on the board, and the messages it was shown."""

    seat: BoardSeat
    board: tuple[BoardMessage, ...]
    private: bool = False  # it read data that must never reach a cloud model (a folder's passages)
    handed: bool = False  # a chain's previous step handed it words that may hold customer text


_NOT_YOUR_CHANNEL = "board.not_your_channel"
_NOT_SHOWN = "board.not_shown"
_THREAD_CLOSED = "board.thread_closed"
_CUSTOMER_SIDE_IN_BOARD = "board.customer_side_in_board"


def _place(post: MessageDraft, seen: _Seen) -> tuple[BoardChannel, UUID | None, bool] | str:
    """Where a post goes (channel, thread to answer, customer side), or why it is not kept.

    An answer must answer a message the run was shown, in a thread still open when it was read; the
    database checks the turn limit again as it keeps it. A new thread goes only to the seat's channels.
    A run that was shown any customer-side message may have its words in what it writes: everything
    it posts is customer side then, and never goes to ``board`` (whose readers run on Claude). So is
    everything a run posts after reading a laptop folder's passages (F18 slice 3b).
    """
    tainted = _tainted(seen)
    channel, thread = post.channel, None
    if post.reply_to is not None:
        shown = next((m for m in seen.board if m.id == post.reply_to), None)
        if shown is None:
            return _NOT_SHOWN
        if shown.thread_closed:
            return _THREAD_CLOSED
        channel, thread = shown.channel, shown.thread
    if not seen.seat.may_post(channel):
        return _NOT_YOUR_CHANNEL
    if tainted and channel is BoardChannel.BOARD:
        return _CUSTOMER_SIDE_IN_BOARD
    return channel, thread, tainted


def _tainted(seen: _Seen) -> bool:
    """Whether what the run writes may hold customer words (what it read, or its role's own work)."""
    return (
        seen.private
        or seen.handed
        or seen.seat.posts_customer_side
        or any(m.customer_side for m in seen.board)
    )


def _given(lesson_id: UUID, run_id: UUID, scope: Scoped, now: datetime) -> AuditDraft:
    """The audit entry of one lesson given to one run (ids only)."""
    return AuditDraft(
        at=now,
        actor=_ACTOR,
        action="lesson.given",
        outcome=AuditOutcome.INFO,
        reason_code="lesson.given",
        correlation_id=run_id,
        project_id=scope.require_workspace(),
        target_ref=f"lesson:{lesson_id}",
        details={"run_id": str(run_id)},
    )


def _local_model(model: CheckedModel | None) -> ModelInfo | None:
    """The model a local server said answered the run (tier 1, ``local``), or ``None`` when none said."""
    if model is None or model.model_name is None:
        return None
    return ModelInfo(tier=1, model_id=model.model_name, provider="local")


def system_agent_id(role_id: str) -> UUID:
    """The fixed id a built-in job's runs are saved under (the same on every machine)."""
    return uuid5(_SYSTEM, role_id)


async def _work(work: AgentWork, ticket: RunTicket) -> _Worked:
    """Run the agent inside its time budget. Whatever goes wrong becomes an outcome, never a crash."""
    log = get_logger("agentzaaheen.runner")
    try:
        async with asyncio.timeout(work.budget.seconds):
            result = await work.run(ticket)
    except TimeoutError:
        return _Worked(RunOutcome.BUDGET_EXCEEDED, RunCode.TIME_BUDGET)
    except NeedsALookError as exc:
        return _Worked(RunOutcome.COULD_NOT_RUN, exc.code, detail=exc.last)
    except AgentFailedError as exc:  # a known reason, said by the agent (a source down, a store refused)
        code = exc.code if _CODE.fullmatch(exc.code) and len(exc.code) <= 64 else RunCode.CRASHED.value
        return _Worked(RunOutcome.COULD_NOT_RUN, code)
    except Exception as exc:  # noqa: BLE001  # an agent's bug ends its run, never the runner
        say(log, "agent_run_crashed", role=work.role_id, kind=type(exc).__name__)
        return _Worked(RunOutcome.COULD_NOT_RUN, RunCode.CRASHED)
    if not isinstance(result, AgentResult):
        return _Worked(RunOutcome.COULD_NOT_RUN, RunCode.BAD_RESULT)
    done = RunOutcome.OK if result.findings or result.delivered else RunOutcome.NOTHING_FOUND
    return _Worked(done, None, result)


def _stopped(switches: KillSwitches, workspace_id: UUID, agent_id: UUID) -> RunCode | None:
    if switches.stop_all:
        return RunCode.STOP_ALL
    if workspace_id in switches.frozen_projects:
        return RunCode.WORKSPACE_FROZEN
    if str(agent_id) in switches.paused_agents:
        return RunCode.AGENT_PAUSED
    return None
