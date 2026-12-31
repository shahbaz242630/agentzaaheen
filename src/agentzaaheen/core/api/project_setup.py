"""Setting a project up with one approval, on the Agents tab (migration 0078).

Every route sits behind the workspace door (``/api/workspaces/{slug}/...``):

- ``GET .../setup``: what was approved before (its brief and documents), if
  anything, whether the person asking may approve one (and switch the Board
  on), whether a Claude key is saved for the Board, and the tenant's time zone.
  Someone who may approve also gets start times that are free on this install,
  the latest start this project has already, and the roles whose main tool has
  nothing connected behind it here. The times already taken (times and days
  only: never whose, what or how many) go only to someone who may see every
  project they come from: the walls between projects come first.
- ``PUT .../setup`` approves exactly the setup sent: the brief, the documents,
  the agents and when each starts, the monthly cap, and the Board on or not.
  Without a signed answer it says ``setup.needs_passkey``; the page asks
  ``POST .../setup/options`` for options to sign, then sends the same again
  with the answer.

The brief and the tasks are people's words (first drafted by the scout): shown
back as plain text to people with a role in the workspace, never logged.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from agentzaaheen.core.api.agent_chains import StepUpOptions
from agentzaaheen.core.api.agent_schedules import AgentScheduleIn
from agentzaaheen.core.api.email_reads import EMAIL_TOOLS
from agentzaaheen.core.api.findings_reads import FINDINGS_READ
from agentzaaheen.core.api.folder_passages import FOLDER_SEARCH
from agentzaaheen.core.api.principal import acting, current
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Role
from agentzaaheen.core.policy.project_setup import (
    MAX_AGENTS,
    MAX_BRIEF,
    MAX_THING,
    MAX_THINGS,
    SetupControl,
    SetupVerdict,
    WantedAgent,
    WantedSetup,
)
from agentzaaheen.core.scheduler.chain_schedule import day_names, time_text
from agentzaaheen.core.scheduler.start_times import Start, free_times, merged
from agentzaaheen.core.sdk import MAX_DOCUMENTS
from agentzaaheen.core.sdk.revenue import REVENUE_READ
from agentzaaheen.core.store import StoreError, WorkspaceRow

Thing = Annotated[str, Field(max_length=MAX_THING)]
Need = Literal["mailbox", "payments"]  # what a role cannot do its job without
_ANYWHERE = frozenset({FINDINGS_READ, FOLDER_SEARCH})  # help with a job, but are never the job itself


def need_of(tools: frozenset[str]) -> Need | None:
    """The one kind of service this role's own tools read, or ``None`` when it can work without."""
    own = tools - _ANYWHERE
    if own and own <= set(EMAIL_TOOLS):
        return "mailbox"
    return "payments" if own == {REVENUE_READ} else None


@dataclass(frozen=True)
class Around:
    """What a project's setup has to fit in with."""

    # Everything planned to start by itself in any project of the install, by project (only those with some).
    starts: Mapping[UUID, Sequence[Start]] = field(default_factory=dict)
    unserved: Mapping[str, Need] = field(default_factory=dict)  # role id: what is not connected here


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SetupAgentIn(_View):
    """One agent to have working; ``schedule`` none: it works only when asked."""

    role_id: str = Field(min_length=1, max_length=64)
    schedule: AgentScheduleIn | None = None


class SetupIn(_View):
    """A whole setup, as the person saw it."""

    brief: str = Field(min_length=1, max_length=MAX_BRIEF)
    documents: tuple[str, ...] = Field(max_length=MAX_DOCUMENTS)
    agents: tuple[SetupAgentIn, ...] = Field(max_length=MAX_AGENTS)  # none: those it has stay as they are
    cap_minor: int = Field(ge=1)
    board: bool
    # What may not work, one thing each: agents read these marked untrusted, whoever edited them.
    planned: tuple[Thing, ...] = Field(default=(), max_length=MAX_THINGS)
    unclear: tuple[Thing, ...] = Field(default=(), max_length=MAX_THINGS)

    def wanted(self) -> WantedSetup:
        """The same, for the rules."""
        agents = tuple(
            WantedAgent(a.role_id, None if a.schedule is None else a.schedule.wanted()) for a in self.agents
        )
        return WantedSetup(
            self.brief, self.documents, agents, self.cap_minor, self.board, self.planned, self.unclear
        )


class SetupOptionsIn(_View):
    """The setup to sign."""

    setup: SetupIn


class SignedSetupIn(SetupOptionsIn):
    """The setup to approve, with Windows Hello's signed answer for exactly that."""

    credential: dict[str, Any] | None = None


class ApprovedSetupOut(_View):
    """What was approved for the project, and when."""

    brief: str
    documents: tuple[str, ...]
    planned: tuple[str, ...] = ()
    unclear: tuple[str, ...] = ()
    set_at: AwareDatetime


class TakenOut(_View):
    """A time something already starts at, in a project the person may see."""

    time: str
    days: tuple[str, ...]


class UnservedOut(_View):
    """A role that has nothing to work on here yet, and what to connect for it."""

    role_id: str
    needs: Need


class SetupOut(_View):
    """The project's setup. ``connected``: one can be kept here (a database)."""

    connected: bool
    approved: ApprovedSetupOut | None = None
    may_approve: bool = False
    may_board: bool = False  # the owner's alone
    claude_key: bool = False
    zone: str | None = None
    taken: tuple[TakenOut, ...] = ()
    latest_here: str | None = None  # this project's own latest start: who reads the others' work goes after
    free: tuple[str, ...] = ()  # times to suggest, the first ones first; enough for every agent
    unserved: tuple[UnservedOut, ...] = ()


class ProjectSetupApi(Protocol):
    """What the routes need (``DashboardSetup`` in real use)."""

    async def view(self, workspace: WorkspaceRow) -> SetupOut:
        """The workspace's setup, and what the person asking may do."""
        ...

    async def options(self, workspace: WorkspaceRow, setup: SetupIn) -> dict[str, Any]:
        """Options for Windows Hello to sign exactly this setup."""
        ...

    async def approve(
        self, workspace: WorkspaceRow, setup: SetupIn, credential: dict[str, Any] | None
    ) -> SetupVerdict:
        """Set the project up as signed."""
        ...


class DashboardSetup:
    """Projects' setups on this install, approved by the person the request acts for (ADR-042)."""

    def __init__(
        self,
        control: Callable[[], Awaitable[SetupControl]],
        zone: Callable[[], Awaitable[ZoneInfo]],
        on_change: Callable[[], None] | None = None,
        around: Callable[[WorkspaceRow], Awaitable[Around]] | None = None,
    ) -> None:
        self._control = control  # opens the database on first use
        self._zone = zone  # the tenant's time zone (the settings'), read fresh each time
        self._on_change = on_change  # the approved documents are read at once, not at the next round
        self._around = around  # what else starts by itself on this install, and what is connected here

    async def view(self, workspace: WorkspaceRow) -> SetupOut:
        """What was approved, and what the person asking may do."""
        control, asking = await self._control(), current()
        role = Role.OWNER if asking is None else asking.role  # nobody known: this computer's owner
        kept = await control.approved(workspace.workspace_id)
        may_approve = control.may(role, board=False)
        # Who cannot plan starts is told nothing about any, and gets the plain suggestions.
        around = Around() if self._around is None or not may_approve else await self._around(workspace)
        taken = merged(start for starts in around.starts.values() for start in starts)
        here = around.starts.get(workspace.workspace_id, ())
        sees_all = asking is None or all(asking.sees(project) for project in around.starts)
        return SetupOut(
            connected=True,
            approved=None
            if kept is None
            else ApprovedSetupOut(
                brief=kept.brief,
                documents=kept.documents,
                planned=kept.planned,
                unclear=kept.unclear,
                set_at=kept.set_at,
            ),
            may_approve=may_approve,
            may_board=control.may(role, board=True),
            claude_key=await control.claude_key(),
            zone=(await self._zone()).key,
            taken=tuple(TakenOut(time=time_text(s.at), days=day_names(s.days)) for s in taken if sees_all),
            latest_here=time_text(max(s.at for s in here)) if here else None,
            free=tuple(time_text(at) for at in free_times(taken, MAX_AGENTS)),
            unserved=tuple(UnservedOut(role_id=r, needs=n) for r, n in sorted(around.unserved.items())),
        )

    async def options(self, workspace: WorkspaceRow, setup: SetupIn) -> dict[str, Any]:
        """Options to sign exactly this setup."""
        return await (await self._control()).options(workspace.workspace_id, setup.wanted())

    async def approve(
        self, workspace: WorkspaceRow, setup: SetupIn, credential: dict[str, Any] | None
    ) -> SetupVerdict:
        """Set the project up, once signed (its schedules in the tenant's time zone)."""
        verdict = await (await self._control()).approve(
            workspace.workspace_id, setup.wanted(), credential, principal=acting(), zone=await self._zone()
        )
        if verdict in {SetupVerdict.DONE, SetupVerdict.PART_DONE} and self._on_change is not None:
            self._on_change()
        return verdict


def setup_routes(app: FastAPI, setups: ProjectSetupApi | None, refuse_foreign: Callable[..., Any]) -> None:
    """The setup's routes, every one behind the workspace door."""

    def ready() -> ProjectSetupApi:
        if setups is None:
            raise HTTPException(status_code=503, detail="setup.not_connected")
        return setups

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="setup.store_unavailable") from None
        except PasskeyError as exc:
            raise HTTPException(status_code=409, detail=exc.code) from None

    @app.get("/api/workspaces/{slug}/setup")
    async def get_setup(workspace: InWorkspace) -> SetupOut:
        return SetupOut(connected=False) if setups is None else await stored(setups.view(workspace))

    @app.post("/api/workspaces/{slug}/setup/options", dependencies=[Depends(refuse_foreign)])
    async def setup_options(workspace: InWorkspace, asked: SetupOptionsIn) -> StepUpOptions:
        return StepUpOptions(options=await stored(ready().options(workspace, asked.setup)))

    @app.put("/api/workspaces/{slug}/setup", dependencies=[Depends(refuse_foreign)])
    async def approve_setup(workspace: InWorkspace, signed: SignedSetupIn) -> SetupOut:
        verdict = await stored(ready().approve(workspace, signed.setup, signed.credential))
        if verdict is not SetupVerdict.DONE:
            raise HTTPException(status_code=409, detail=verdict.value)
        return await stored(ready().view(workspace))
