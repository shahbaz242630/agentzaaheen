"""Agent chains on the Agents tab (ADR-049 slice b, F22).

Every route sits behind the workspace door (``/api/workspaces/{slug}/...``):

- ``GET .../chains``: each chain's name, task, its agents in order (with their
  titles), its state, and how its last run went (running / finished /
  stopped, at which step, when).
- ``POST .../chains`` makes one; ``PATCH .../chains/{id}`` changes its name,
  task or steps; ``POST .../chains/{id}/resume`` switches a paused one on
  again; ``POST .../chains/{id}/remove`` removes it for good. Each is an
  admin's or the owner's, signed with their own passkey for exactly that
  change: without a signed answer the route answers ``chain.needs_passkey``;
  the page asks ``POST .../chains/options`` for options to sign it, then
  sends the same change again with the answer.
- ``POST .../chains/{id}/pause`` is the brake: at once, no passkey.
- ``POST .../chains/{id}/run`` (Run now, 202 ``chain.started``): the first
  agent's task is queued. Like giving a task it widens nothing (each step
  meets the switches, caps, door and gate), so it needs no passkey; a viewer,
  who only reads, may not. A refusal is a plain code (409): ``chain.busy``,
  ``chain.paused``, the first agent's own (``run.agent_off``, ``ask.busy``...).
- ``PUT .../chains/{id}/schedule`` (ADR-049 slice c) sets when the chain
  starts on its own (``{"schedule": {"time": "06:00", "days": ["monday", ...]}}``)
  or clears it (``{"schedule": null}``), signed like an edit
  (``SET_CHAIN`` + passkey, ``change: "schedule"`` for its options). The list
  shows each chain's schedule and the tenant's time zone it runs in.
- Each chain in the list also carries its last run's Board review (ADR-049
  slice d): the reviewer's verdict and summary, or why it was not reviewed,
  and the decision once made (the Proposals tab lists them all).
- The list says what the person asking may do (``may_run``, ``may_pause``,
  ``may_change``), from the access table, so the page shows only the buttons
  their role can use (a viewer sees none).
- A run between two steps (the step finished, the next not queued yet) reads
  as running, not stopped: see :data:`HAND_OVER_GRACE`.

A chain's name and task are the owner's own words: shown back to people with a
role in its workspace (as plain text), never logged.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.chain_results import ReviewOut, review_out
from agentzaaheen.core.api.principal import acting, current
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import (
    AgentControl,
    Channel,
    Operation,
    Principal,
    Role,
    authorize,
    may_on_dashboard,
)
from agentzaaheen.core.policy.chain_results import ChainResults
from agentzaaheen.core.policy.chains import ChainChange, ChainControl, ChainSchedule, ChainVerdict, ChainWords
from agentzaaheen.core.runner.chains import ChainCode, RunStarted, retried_on
from agentzaaheen.core.scheduler.chain_schedule import day_names, days_mask, parse_time, time_text
from agentzaaheen.core.store import (
    TASK_DECLINED,
    AgentChain,
    AgentTask,
    ChainState,
    StoreError,
    TaskState,
    WorkspaceRow,
)
from agentzaaheen.core.store.agent_chains import MAX_NAME, MAX_STEPS, MAX_TASK, MIN_STEPS


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ChainIn(_View):
    """A chain's words and its agents in order, as the owner wrote them."""

    name: str = Field(min_length=1, max_length=MAX_NAME)
    task: str = Field(min_length=1, max_length=MAX_TASK)
    steps: tuple[UUID, ...] = Field(min_length=MIN_STEPS, max_length=MAX_STEPS)

    def words(self) -> ChainWords:
        """The same, for the rules."""
        return ChainWords(self.name, self.task, self.steps)


class SignedChainIn(ChainIn):
    """The same, with Windows Hello's signed answer for exactly this change."""

    credential: dict[str, Any] | None = None


class SignedIn(_View):
    """Windows Hello's signed answer for a resume or a remove (none: the route says it needs one)."""

    credential: dict[str, Any] | None = None


type Weekday = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


class ScheduleIn(_View):
    """When a chain starts on its own: a local time "HH:MM" (the tenant's zone) and 1 to 7 weekdays."""

    time: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    days: tuple[Weekday, ...] = Field(min_length=1, max_length=7)

    def schedule(self) -> ChainSchedule:
        """The same, for the rules (the days as a mask)."""
        return ChainSchedule(parse_time(self.time), days_mask(self.days))


class ScheduleSetIn(_View):
    """A schedule to set (``null``: clear it), with Windows Hello's signed answer for exactly that."""

    schedule: ScheduleIn | None
    credential: dict[str, Any] | None = None


class ChainOptionsIn(_View):
    """Which change to sign: a new chain or an edit (with its exact words), a resume, a remove, a schedule."""

    change: Literal["create", "edit", "resume", "remove", "schedule"]
    chain_id: UUID | None = None  # every change but "create"
    chain: ChainIn | None = None  # "create" and "edit"
    schedule: ScheduleIn | None = None  # "schedule": the one to set (none: clear it)


class StepOut(_View):
    """One step: its agent and that agent's title."""

    agent_id: UUID
    title: str


class LastRunOut(_View):
    """How a chain's last run went, as far as it got."""

    state: Literal["running", "finished", "stopped"]
    step: int = Field(ge=1, le=MAX_STEPS)  # the step it is at, or ended at (1 = the first)
    at: datetime


class ScheduleOut(_View):
    """A chain's schedule: its local time and weekdays, Monday first."""

    time: str
    days: tuple[Weekday, ...]


class ChainOut(_View):
    """One chain, as its row on the Agents tab shows it."""

    id: UUID
    name: str
    task: str
    steps: tuple[StepOut, ...]
    state: Literal["on", "paused"]
    last_run: LastRunOut | None
    schedule: ScheduleOut | None = None  # none: it starts only by Run now
    last_review: ReviewOut | None = None  # its last finished run's Board review (slice d); none yet


class ChainsOut(_View):
    """A workspace's chains, oldest first. ``connected``: chains are kept here (a database).

    ``zone``: the tenant's time zone the schedules run in (e.g. "Asia/Dubai"); none without a database.
    """

    connected: bool
    chains: tuple[ChainOut, ...]
    zone: str | None = None
    # What the person asking may do here (their role, from the access table): Run now (GIVE_TASK), Pause
    # (PAUSE_AGENT), and every signed change, New chain, Edit, Resume, Remove and the schedule (SET_CHAIN).
    may_run: bool = False
    may_pause: bool = False
    may_change: bool = False


class RunOut(_View):
    """Run now started the chain: its first step's task waits in its agent's queue."""

    verdict: str
    task_id: UUID | None = None


class StepUpOptions(_View):
    """WebAuthn options for signing one exact change."""

    options: dict[str, Any]


class AgentChainsApi(Protocol):
    """What the routes need (``DashboardChains`` in real use)."""

    async def view(self, workspace: WorkspaceRow) -> ChainsOut:
        """The workspace's chains."""
        ...

    async def options(self, workspace: WorkspaceRow, asked: ChainOptionsIn) -> dict[str, Any]:
        """Options for Windows Hello to sign exactly this change."""
        ...

    async def create(
        self, workspace: WorkspaceRow, chain: ChainIn, credential: dict[str, Any] | None
    ) -> ChainVerdict:
        """Make a chain."""
        ...

    async def edit(
        self, workspace: WorkspaceRow, chain_id: UUID, chain: ChainIn, credential: dict[str, Any] | None
    ) -> ChainVerdict:
        """Change a chain's words or steps."""
        ...

    async def pause(self, workspace: WorkspaceRow, chain_id: UUID) -> ChainVerdict:
        """Pause a chain (the brake)."""
        ...

    async def resume(
        self, workspace: WorkspaceRow, chain_id: UUID, credential: dict[str, Any] | None
    ) -> ChainVerdict:
        """Switch a paused chain on again."""
        ...

    async def remove(
        self, workspace: WorkspaceRow, chain_id: UUID, credential: dict[str, Any] | None
    ) -> ChainVerdict:
        """Remove a chain for good."""
        ...

    async def run(self, workspace: WorkspaceRow, chain_id: UUID, *, actor: str) -> RunStarted:
        """Start a run of the chain (Run now)."""
        ...

    async def set_schedule(
        self,
        workspace: WorkspaceRow,
        chain_id: UUID,
        schedule: ScheduleIn | None,
        credential: dict[str, Any] | None,
    ) -> ChainVerdict:
        """Set or clear when a chain starts on its own."""
        ...


class ChainStarter(Protocol):
    """Starts a run of a chain (``ChainRuns`` in real use; slice c's schedule calls the same)."""

    async def start_run(self, workspace: WorkspaceRow, chain_id: UUID, *, actor: str) -> RunStarted:
        """Queue the first step as ``actor``; ``chain.started`` or why not."""
        ...


# A hand-over is not instant: after a step's task is ended, the task worker writes the step's note and only
# then queues the next step (or the same step once more, when its answers kept failing the checks). For
# that moment the newest step looks ended with nothing after it, which used to read as "stopped". A run
# that ended that way this recently, on a chain still on, still reads as running; past it, nothing came
# next, so it stopped.
HAND_OVER_GRACE = timedelta(seconds=60)


def _answered(task: AgentTask) -> bool:
    """Whether a step's task finished with an answer the chain goes on from (a declined one stops it)."""
    return task.state is TaskState.FINISHED and task.outcome != TASK_DECLINED


def _between_steps(chain: AgentChain, newest: AgentTask, step: int, now: datetime) -> bool:
    """Whether the run is (most likely) being handed on: its step just ended in a way that goes on."""
    if chain.state is not ChainState.ON or newest.finished_at is None:
        return False
    goes_on = (_answered(newest) and step + 1 < len(chain.steps)) or (
        newest.state is TaskState.FAILED and retried_on(newest.code)
    )
    return goes_on and now - newest.finished_at <= HAND_OVER_GRACE


def last_run(chain: AgentChain, newest: AgentTask | None, now: datetime | None = None) -> LastRunOut | None:
    """How the chain's last run went, from its newest step task (``now``: when it is read)."""
    if newest is None or newest.chain is None:
        return None
    step = newest.chain.step
    if newest.state in {TaskState.QUEUED, TaskState.RUNNING} or _between_steps(
        chain, newest, step, now or datetime.now(UTC)
    ):
        state: Literal["running", "finished", "stopped"] = "running"
    elif _answered(newest) and step + 1 >= len(chain.steps):
        state = "finished"
    else:
        state = "stopped"
    at = newest.finished_at or newest.started_at or newest.asked_at
    return LastRunOut(state=state, step=min(step + 1, MAX_STEPS), at=at)


def permitted(chains: ChainsOut, asking: Principal | None) -> ChainsOut:
    """The list with what the person asking may do on it (a passkey signed now where a change needs one).

    Nobody known (sign-in off, where a read does not look the person up): this computer's owner, as the
    Add a project page does; every change still checks the person itself.
    """
    role = Role.OWNER if asking is None else asking.role
    now = datetime.now(UTC)
    return chains.model_copy(
        update={
            "may_run": may_on_dashboard(role, Operation.GIVE_TASK, now),
            "may_pause": may_on_dashboard(role, Operation.PAUSE_AGENT, now),
            "may_change": may_on_dashboard(role, Operation.SET_CHAIN, now),
        }
    )


def schedule_out(chain: AgentChain) -> ScheduleOut | None:
    """A chain's schedule as the page shows it, or ``None`` when it has none."""
    if chain.schedule_time is None or chain.schedule_days is None:
        return None
    days: tuple[Any, ...] = day_names(chain.schedule_days)  # the names of Weekday, Monday first
    return ScheduleOut(time=time_text(chain.schedule_time), days=days)


class DashboardChains:
    """The Agents tab's chains on this laptop, changed by the person the request acts for (ADR-042)."""

    def __init__(
        self,
        control: Callable[[], Awaitable[ChainControl]],
        agents: Callable[[], Awaitable[AgentControl]],
        runs: ChainStarter | None,
        zone: Callable[[], Awaitable[ZoneInfo]],
        results: Callable[[], Awaitable[ChainResults]] | None = None,
    ) -> None:
        self._control = control  # opens the database on first use
        self._agents = agents
        self._runs = runs
        self._zone = zone  # the tenant's time zone (the settings'), read fresh each time
        self._results = results  # the Board reviews of finished runs (slice d)

    async def view(self, workspace: WorkspaceRow) -> ChainsOut:
        """The workspace's chains, each with its agents' titles and its last run."""
        control = await self._control()
        chains = await control.listed(workspace.workspace_id)
        newest = await control.last_steps(workspace.workspace_id)
        seen = await (await self._agents()).view(workspace.workspace_id)
        titles = {a.agent.agent_id: a.title for a in seen.agents}
        reviews = (
            {}
            if self._results is None
            else await (await self._results()).latest_by_chain(workspace.workspace_id)
        )
        return ChainsOut(
            connected=True,
            chains=tuple(
                ChainOut(
                    id=c.chain_id,
                    name=c.name,
                    task=c.task,
                    steps=tuple(StepOut(agent_id=s, title=titles.get(s, "An agent")) for s in c.steps),
                    state="on" if c.state.value == "on" else "paused",
                    last_run=last_run(c, newest.get(c.chain_id)),
                    schedule=schedule_out(c),
                    last_review=None if c.chain_id not in reviews else review_out(reviews[c.chain_id]),
                )
                for c in chains
            ),
            zone=(await self._zone()).key,
        )

    async def options(self, workspace: WorkspaceRow, asked: ChainOptionsIn) -> dict[str, Any]:
        """Options to sign exactly this change (a new chain is named by its workspace)."""
        change = ChainChange(asked.change)
        if change is ChainChange.SCHEDULE:
            if asked.chain_id is None or asked.chain is not None:
                raise HTTPException(status_code=422, detail="chain.bad_change")
            wanted = None if asked.schedule is None else asked.schedule.schedule()
            return await (await self._control()).schedule_options(asked.chain_id, wanted)
        if asked.schedule is not None:
            raise HTTPException(status_code=422, detail="chain.bad_change")
        target = workspace.workspace_id if change is ChainChange.CREATE else asked.chain_id
        words = None if asked.chain is None else asked.chain.words()
        if target is None or (words is None) == (change in {ChainChange.CREATE, ChainChange.EDIT}):
            raise HTTPException(status_code=422, detail="chain.bad_change")
        return await (await self._control()).options(change, target, words)

    async def create(
        self, workspace: WorkspaceRow, chain: ChainIn, credential: dict[str, Any] | None
    ) -> ChainVerdict:
        """Make a chain, once signed."""
        control = await self._control()
        verdict, _ = await control.create(
            workspace.workspace_id, chain.words(), credential, principal=acting()
        )
        return verdict

    async def edit(
        self, workspace: WorkspaceRow, chain_id: UUID, chain: ChainIn, credential: dict[str, Any] | None
    ) -> ChainVerdict:
        """Change a chain, once signed."""
        control = await self._control()
        return await control.edit(
            workspace.workspace_id, chain_id, chain.words(), credential, principal=acting()
        )

    async def pause(self, workspace: WorkspaceRow, chain_id: UUID) -> ChainVerdict:
        """Pause a chain at once."""
        return await (await self._control()).pause(workspace.workspace_id, chain_id, principal=acting())

    async def resume(
        self, workspace: WorkspaceRow, chain_id: UUID, credential: dict[str, Any] | None
    ) -> ChainVerdict:
        """Switch a paused chain on again, once signed."""
        control = await self._control()
        return await control.resume(workspace.workspace_id, chain_id, credential, principal=acting())

    async def remove(
        self, workspace: WorkspaceRow, chain_id: UUID, credential: dict[str, Any] | None
    ) -> ChainVerdict:
        """Remove a chain for good, once signed."""
        control = await self._control()
        return await control.remove(workspace.workspace_id, chain_id, credential, principal=acting())

    async def set_schedule(
        self,
        workspace: WorkspaceRow,
        chain_id: UUID,
        schedule: ScheduleIn | None,
        credential: dict[str, Any] | None,
    ) -> ChainVerdict:
        """Set or clear a chain's schedule, once signed (in the tenant's time zone)."""
        control = await self._control()
        return await control.set_schedule(
            workspace.workspace_id,
            chain_id,
            None if schedule is None else schedule.schedule(),
            credential,
            principal=acting(),
            zone=await self._zone(),
        )

    async def run(self, workspace: WorkspaceRow, chain_id: UUID, *, actor: str) -> RunStarted:
        """Start a run (no model to work it without the task worker: ``ask.no_model``)."""
        if self._runs is None:
            return RunStarted("ask.no_model")
        return await self._runs.start_run(workspace, chain_id, actor=actor)


def chain_routes(app: FastAPI, chains: AgentChainsApi | None, refuse_foreign: Callable[..., Any]) -> None:
    """The Agents tab's chain routes, every one behind the workspace door."""

    def ready() -> AgentChainsApi:
        if chains is None:
            raise HTTPException(status_code=503, detail="chain.not_connected")
        return chains

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="chain.store_unavailable") from None
        except PasskeyError as exc:
            raise HTTPException(status_code=409, detail=exc.code) from None

    async def changed(workspace: WorkspaceRow, call: Awaitable[ChainVerdict]) -> ChainsOut:
        verdict = await stored(call)
        if verdict is not ChainVerdict.DONE:
            raise HTTPException(status_code=409, detail=verdict.value)
        return permitted(await stored(ready().view(workspace)), current())

    @app.get("/api/workspaces/{slug}/chains")
    async def list_chains(workspace: InWorkspace) -> ChainsOut:
        if chains is None:
            return ChainsOut(connected=False, chains=())
        return permitted(await stored(chains.view(workspace)), current())

    @app.post("/api/workspaces/{slug}/chains/options", dependencies=[Depends(refuse_foreign)])
    async def chain_options(workspace: InWorkspace, asked: ChainOptionsIn) -> StepUpOptions:
        return StepUpOptions(options=await stored(ready().options(workspace, asked)))

    @app.post("/api/workspaces/{slug}/chains", dependencies=[Depends(refuse_foreign)])
    async def create_chain(workspace: InWorkspace, chain: SignedChainIn) -> ChainsOut:
        wanted = ChainIn(name=chain.name, task=chain.task, steps=chain.steps)
        return await changed(workspace, ready().create(workspace, wanted, chain.credential))

    @app.patch("/api/workspaces/{slug}/chains/{chain_id}", dependencies=[Depends(refuse_foreign)])
    async def edit_chain(workspace: InWorkspace, chain_id: UUID, chain: SignedChainIn) -> ChainsOut:
        wanted = ChainIn(name=chain.name, task=chain.task, steps=chain.steps)
        return await changed(workspace, ready().edit(workspace, chain_id, wanted, chain.credential))

    @app.post("/api/workspaces/{slug}/chains/{chain_id}/pause", dependencies=[Depends(refuse_foreign)])
    async def pause_chain(workspace: InWorkspace, chain_id: UUID) -> ChainsOut:
        return await changed(workspace, ready().pause(workspace, chain_id))

    @app.post("/api/workspaces/{slug}/chains/{chain_id}/resume", dependencies=[Depends(refuse_foreign)])
    async def resume_chain(workspace: InWorkspace, chain_id: UUID, signed: SignedIn) -> ChainsOut:
        return await changed(workspace, ready().resume(workspace, chain_id, signed.credential))

    @app.post("/api/workspaces/{slug}/chains/{chain_id}/remove", dependencies=[Depends(refuse_foreign)])
    async def remove_chain(workspace: InWorkspace, chain_id: UUID, signed: SignedIn) -> ChainsOut:
        return await changed(workspace, ready().remove(workspace, chain_id, signed.credential))

    @app.put("/api/workspaces/{slug}/chains/{chain_id}/schedule", dependencies=[Depends(refuse_foreign)])
    async def schedule_chain(workspace: InWorkspace, chain_id: UUID, wanted: ScheduleSetIn) -> ChainsOut:
        return await changed(
            workspace, ready().set_schedule(workspace, chain_id, wanted.schedule, wanted.credential)
        )

    @app.post(
        "/api/workspaces/{slug}/chains/{chain_id}/run",
        status_code=202,
        dependencies=[Depends(refuse_foreign)],
    )
    async def run_chain(workspace: InWorkspace, chain_id: UUID) -> RunOut:
        live = ready()
        principal = acting()
        if not authorize(
            principal.role, Operation.GIVE_TASK, Channel.DASHBOARD, step_up_at=None, now=datetime.now(UTC)
        ).allowed:  # a viewer only reads: a run spends from the agents' caps
            raise HTTPException(status_code=403, detail="chain.not_allowed")
        started = await stored(live.run(workspace, chain_id, actor=principal.actor))
        if started.code != ChainCode.STARTED:
            raise HTTPException(status_code=409, detail=started.code)
        return RunOut(verdict=started.code, task_id=started.task_id)
