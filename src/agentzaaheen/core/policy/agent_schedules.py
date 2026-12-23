"""Who may set when a single agent starts by itself, and what it then does (migration 0077).

The rule is the one for a chain's schedule (:mod:`agentzaaheen.core.policy.chains`),
held by the same table row (``SET_CHAIN``): setting a schedule, changing it,
switching it on **or off** is an admin's or the owner's, signed with their own
passkey for exactly that change. The purpose names the agent and a fingerprint
of the exact time, days, on/off and task, so a signature fits nothing else.
The brake is the agent's own switch: switching the agent off needs no passkey,
and then its scheduled task does not start.

A schedule widens nothing the agent may do: when due, it only gives the agent
an ordinary task, through the same switches, caps, door, gate and audit.

The rules, in order (the first that fails is the answer, written down): the
time, days and task are well formed, the agent is one of this workspace, the
person may do it, and Windows Hello signed exactly this, just now. Every
decision is audited and logged with its verdict, never the task's words.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.chains import ChainSchedule, may_set_chain
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.scheduler.chain_schedule import passed_today
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import AgentRows, AgentSchedule, AgentSchedules, Database

MAX_TASK = 2_000  # as a task given by hand


class ScheduleVerdict(StrEnum):
    """How setting an agent's schedule ended. Safe to log, audit and show."""

    DONE = "agent_schedule.done"
    NOT_ALLOWED = "agent_schedule.not_allowed"
    NEEDS_PASSKEY = "agent_schedule.needs_passkey"  # sign exactly this with Windows Hello, then send it again
    PASSKEY_FAILED = "agent_schedule.passkey_failed"
    BAD_TIME = "agent_schedule.bad_time"  # a time of day (whole minutes) and 1 to 7 weekdays
    BAD_TASK = "agent_schedule.bad_task"  # 1 to 2000 characters
    UNKNOWN_AGENT = "agent_schedule.unknown_agent"


@dataclass(frozen=True)
class WantedSchedule:
    """An agent's schedule as a person sent it: when, its standing task, and whether it is on."""

    when: ChainSchedule
    task: str
    on: bool

    def cleaned(self) -> WantedSchedule:
        """The same, with the space around the task taken off."""
        return WantedSchedule(self.when, self.task.strip(), self.on)


def agent_schedule_purpose(agent_id: UUID, wanted: WantedSchedule) -> str:
    """The challenge's purpose: this agent's schedule set to exactly this."""
    exact = "\x1f".join([wanted.when.exact(), "on" if wanted.on else "off", wanted.cleaned().task])
    return f"step:agent-schedule:{agent_id}:{hashlib.sha256(exact.encode('utf-8')).hexdigest()}"


class AgentScheduleControl:
    """One tenant's agents' schedules: list and set them."""

    def __init__(
        self, db: Database, tenant_id: UUID, *, passkeys: StepUp | None, clock: Callable[[], datetime]
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._passkeys = passkeys
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.agents")

    def _schedules(self, workspace_id: UUID) -> AgentSchedules:
        return AgentSchedules(self._db.scoped(self._tenant, workspace_id))

    async def listed(self, workspace_id: UUID) -> list[AgentSchedule]:
        """The schedules of the workspace's agents, on or off."""
        return await self._schedules(workspace_id).listed()

    async def options(self, agent_id: UUID, wanted: WantedSchedule) -> dict[str, object]:
        """Options for Windows Hello to sign exactly this schedule ({} without passkeys)."""
        if self._passkeys is None:
            return {}
        return await self._passkeys.step_up_options(agent_schedule_purpose(agent_id, wanted))

    async def save(  # noqa: PLR0913  # which agent, its schedule, the signature, who, and the zone
        self,
        workspace_id: UUID,
        agent_id: UUID,
        wanted: WantedSchedule,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        zone: ZoneInfo,
        signed_at: datetime | None = None,
    ) -> ScheduleVerdict:
        """Set the agent's schedule, once signed.

        ``zone`` is the tenant's time zone: a schedule saved after its time today first runs on its next day.
        ``signed_at``: when the person signed a change that names exactly this schedule (a project's setup).
        """
        wanted = wanted.cleaned()
        outcome = (
            malformed(wanted)
            or await self._missing(workspace_id, agent_id)
            or await self._signed(agent_schedule_purpose(agent_id, wanted), credential, principal, signed_at)
        )
        if isinstance(outcome, datetime):
            now = self._clock()
            schedule = AgentSchedule(
                agent_id, wanted.task, wanted.when.at, wanted.when.days, wanted.on, principal.actor, now,
                outcome, last_scheduled_on=passed_today(now, zone, at=wanted.when.at),
            )  # fmt: skip
            await self._schedules(workspace_id).put(schedule)
            verdict = ScheduleVerdict.DONE
        else:
            verdict = outcome
        await self._audit(verdict, workspace_id, agent_id, wanted, principal)
        return verdict

    async def _missing(self, workspace_id: UUID, agent_id: UUID) -> ScheduleVerdict | None:
        found = await AgentRows(self._db.scoped(self._tenant, workspace_id)).get(agent_id)
        return ScheduleVerdict.UNKNOWN_AGENT if found is None else None

    async def _signed(
        self,
        purpose: str,
        credential: dict[str, object] | None,
        principal: Principal,
        signed_at: datetime | None,
    ) -> ScheduleVerdict | datetime:
        """When the person signed exactly ``purpose`` with their own passkey, or why not."""
        # Would a fresh signature let this person do it from the dashboard? If not, nothing is signed.
        if self._passkeys is None or not may_set_chain(principal, self._clock()):
            return ScheduleVerdict.NOT_ALLOWED
        if signed_at is not None:
            may = may_set_chain(principal, self._clock(), signed_at)
            return signed_at if may else ScheduleVerdict.NOT_ALLOWED
        if credential is None:
            return ScheduleVerdict.NEEDS_PASSKEY
        signed = await self._passkeys.step_up(purpose, credential, by=principal)
        if signed is None:
            return ScheduleVerdict.PASSKEY_FAILED
        if not may_set_chain(principal, signed):  # pragma: no cover  # judged again when signed: same role
            return ScheduleVerdict.NOT_ALLOWED
        return signed

    async def _audit(
        self,
        verdict: ScheduleVerdict,
        workspace_id: UUID,
        agent_id: UUID,
        wanted: WantedSchedule,
        principal: Principal,
    ) -> None:
        say(self._log, "agent_schedule_decided", workspace=str(workspace_id), verdict=verdict.value)
        await self._ledger.record(
            AuditDraft(
                at=self._clock(),
                actor=principal.actor,
                action="agent.schedule_set",
                outcome=AuditOutcome.ALLOW if verdict is ScheduleVerdict.DONE else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                project_id=workspace_id,
                target_ref=f"agent:{agent_id}",
                # The weekday mask, on or off, and the task's length (its words and time are in its row).
                details={
                    "verdict": verdict.value,
                    "days": wanted.when.days,
                    "on": wanted.on,
                    "chars": len(wanted.task),
                },
            )
        )


def malformed(wanted: WantedSchedule) -> ScheduleVerdict | None:
    """What is not usable in a schedule (its task already cleaned), or ``None``."""
    if not wanted.when.well_formed():
        return ScheduleVerdict.BAD_TIME
    if not 1 <= len(wanted.task) <= MAX_TASK:
        return ScheduleVerdict.BAD_TASK
    return None


__all__ = [
    "MAX_TASK",
    "AgentScheduleControl",
    "ScheduleVerdict",
    "WantedSchedule",
    "agent_schedule_purpose",
    "malformed",
]
