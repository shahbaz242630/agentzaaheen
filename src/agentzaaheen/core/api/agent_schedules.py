"""When a single agent starts by itself, on the Agents tab (migration 0077).

Every route sits behind the workspace door (``/api/workspaces/{slug}/...``):

- ``GET .../agent-schedules``: each scheduled agent's standing task, local
  time, weekdays and whether it is on, the tenant's time zone they run in, and
  whether the person asking may change them (from the access table).
- ``PUT .../agents/{id}/schedule`` sets it (``{"schedule": {"time": "20:00",
  "days": ["monday", ...], "task": "...", "on": true}}``), signed like a
  chain's schedule: an admin's or the owner's, with their own passkey for
  exactly that. Turning it off is the same call with ``"on": false``. Without a
  signed answer it says ``agent_schedule.needs_passkey``; the page asks
  ``POST .../agents/{id}/schedule/options`` for options to sign, then sends
  the same again with the answer.

The task is the owner's own words: shown back to people with a role in the
workspace (as plain text), never logged.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.agent_chains import ScheduleIn, ScheduleOut, StepUpOptions
from agentzaaheen.core.api.principal import acting, current
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Operation, Principal, Role, may_on_dashboard
from agentzaaheen.core.policy.agent_schedules import (
    MAX_TASK,
    AgentScheduleControl,
    ScheduleVerdict,
    WantedSchedule,
)
from agentzaaheen.core.scheduler.chain_schedule import day_names, time_text
from agentzaaheen.core.store import AgentSchedule, StoreError, WorkspaceRow


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AgentScheduleIn(ScheduleIn):
    """A chain's local time and weekdays, and the agent's standing task, on or off."""

    task: str = Field(min_length=1, max_length=MAX_TASK)
    on: bool = True

    def wanted(self) -> WantedSchedule:
        """The same, for the rules."""
        return WantedSchedule(self.schedule(), self.task, self.on)


class AgentScheduleSetIn(_View):
    """A schedule to set, with Windows Hello's signed answer for exactly that."""

    schedule: AgentScheduleIn
    credential: dict[str, Any] | None = None


class AgentScheduleOptionsIn(_View):
    """The schedule to sign."""

    schedule: AgentScheduleIn


class AgentScheduleOut(ScheduleOut):
    """One agent's schedule."""

    agent_id: UUID
    task: str
    on: bool


class AgentSchedulesOut(_View):
    """A workspace's agents' schedules. ``connected``: they are kept here (a database).

    ``zone``: the tenant's time zone they run in (e.g. "Asia/Dubai"); none without a database.
    """

    connected: bool
    schedules: tuple[AgentScheduleOut, ...] = ()
    zone: str | None = None
    may_change: bool = False


class AgentSchedulesApi(Protocol):
    """What the routes need (``DashboardAgentSchedules`` in real use)."""

    async def view(self, workspace: WorkspaceRow) -> AgentSchedulesOut:
        """The workspace's agents' schedules."""
        ...

    async def options(self, agent_id: UUID, schedule: AgentScheduleIn) -> dict[str, Any]:
        """Options for Windows Hello to sign exactly this schedule."""
        ...

    async def save(
        self,
        workspace: WorkspaceRow,
        agent_id: UUID,
        schedule: AgentScheduleIn,
        credential: dict[str, Any] | None,
    ) -> ScheduleVerdict:
        """Set the agent's schedule."""
        ...


def schedule_out(kept: AgentSchedule) -> AgentScheduleOut:
    """A schedule as the page shows it."""
    days: tuple[Any, ...] = day_names(kept.schedule_days)  # the names of Weekday, Monday first
    return AgentScheduleOut(
        agent_id=kept.agent_id,
        task=kept.task,
        time=time_text(kept.schedule_time),
        days=days,
        on=kept.enabled,
    )


def permitted(listed: AgentSchedulesOut, asking: Principal | None) -> AgentSchedulesOut:
    """The list with whether the person asking may change it (nobody known: this computer's owner)."""
    role = Role.OWNER if asking is None else asking.role
    may = may_on_dashboard(role, Operation.SET_CHAIN, datetime.now(UTC))
    return listed.model_copy(update={"may_change": may})


class DashboardAgentSchedules:
    """The agents' schedules on this install, changed by the person the request acts for (ADR-042)."""

    def __init__(
        self,
        control: Callable[[], Awaitable[AgentScheduleControl]],
        zone: Callable[[], Awaitable[ZoneInfo]],
    ) -> None:
        self._control = control  # opens the database on first use
        self._zone = zone  # the tenant's time zone (the settings'), read fresh each time

    async def view(self, workspace: WorkspaceRow) -> AgentSchedulesOut:
        """The workspace's agents' schedules, on or off."""
        kept = await (await self._control()).listed(workspace.workspace_id)
        return AgentSchedulesOut(
            connected=True, schedules=tuple(schedule_out(s) for s in kept), zone=(await self._zone()).key
        )

    async def options(self, agent_id: UUID, schedule: AgentScheduleIn) -> dict[str, Any]:
        """Options to sign exactly this schedule."""
        return await (await self._control()).options(agent_id, schedule.wanted())

    async def save(
        self,
        workspace: WorkspaceRow,
        agent_id: UUID,
        schedule: AgentScheduleIn,
        credential: dict[str, Any] | None,
    ) -> ScheduleVerdict:
        """Set the agent's schedule, once signed (in the tenant's time zone)."""
        return await (await self._control()).save(
            workspace.workspace_id,
            agent_id,
            schedule.wanted(),
            credential,
            principal=acting(),
            zone=await self._zone(),
        )


def agent_schedule_routes(
    app: FastAPI, schedules: AgentSchedulesApi | None, refuse_foreign: Callable[..., Any]
) -> None:
    """The agents' schedule routes, every one behind the workspace door."""

    def ready() -> AgentSchedulesApi:
        if schedules is None:
            raise HTTPException(status_code=503, detail="agent_schedule.not_connected")
        return schedules

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="agent_schedule.store_unavailable") from None
        except PasskeyError as exc:
            raise HTTPException(status_code=409, detail=exc.code) from None

    @app.get("/api/workspaces/{slug}/agent-schedules")
    async def list_schedules(workspace: InWorkspace) -> AgentSchedulesOut:
        if schedules is None:
            return AgentSchedulesOut(connected=False)
        return permitted(await stored(schedules.view(workspace)), current())

    @app.post(
        "/api/workspaces/{slug}/agents/{agent_id}/schedule/options", dependencies=[Depends(refuse_foreign)]
    )
    async def schedule_options(
        workspace: InWorkspace, agent_id: UUID, asked: AgentScheduleOptionsIn
    ) -> StepUpOptions:
        del workspace  # only its door matters here: the agent is checked when the schedule is saved
        return StepUpOptions(options=await stored(ready().options(agent_id, asked.schedule)))

    @app.put("/api/workspaces/{slug}/agents/{agent_id}/schedule", dependencies=[Depends(refuse_foreign)])
    async def set_schedule(
        workspace: InWorkspace, agent_id: UUID, wanted: AgentScheduleSetIn
    ) -> AgentSchedulesOut:
        verdict = await stored(ready().save(workspace, agent_id, wanted.schedule, wanted.credential))
        if verdict is not ScheduleVerdict.DONE:
            raise HTTPException(status_code=409, detail=verdict.value)
        return permitted(await stored(ready().view(workspace)), current())
