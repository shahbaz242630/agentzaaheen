"""Agents per workspace: giving roles, switches, spending caps, and the job's door (ADR-039, F17 slice 3).

Who may do what follows ``access.authorize``: giving a workspace an agent,
switching one off, pausing a workspace and lowering or removing a cap reduce
risk and need nothing more; switching on, resuming and raising (or first
setting) a cap need an admin's own fresh passkey step-up. The database keeps
the same rules underneath (migration 0007). Every decision is audited.

:meth:`AgentControl.may_run` is the job's door: before any run, it opens the
handle for the job's own workspace (from the job's saved record, never from
anything the run asks for) and says yes only if the agent and its workspace
are on, both caps are set, and neither is used up this month. No cap means
no spending.

:meth:`AgentControl.close_interrupted` and :meth:`AgentControl.runs_report` serve
the runner (F11) and the daily summary: runs that never ended are closed as
interrupted; the runs that did not run in a window are listed, and the runs
skipped because they were not meant to run (:data:`SKIPPED_REASONS`: switched
off, paused, stopped) are read back from the audit log to be counted (codes
and our own role ids only).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.registry.roles import RoleLibrary, tools_of
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import (
    AgentChange,
    AgentRow,
    AgentRows,
    AuditRows,
    Database,
    MissedRun,
    NewAgent,
    Permission,
    RoleChange,
    RoleVersion,
    RoleVersionRows,
    RunStarts,
    Scoped,
    StoreError,
    WorkspaceSettings,
)

DEFAULT_MODEL = "local-gemma"  # the only choice until the model map (F10)


class AgentVerdict(StrEnum):
    """What happened to one attempt. Safe to log, audit and show."""

    DONE = "agents.done"
    NOT_ALLOWED = "agents.not_allowed"
    NEEDS_PASSKEY = "agents.needs_passkey"  # a riskier change: sign this exact change with Windows Hello
    PASSKEY_FAILED = "agents.passkey_failed"
    UNKNOWN_ROLE = "agents.unknown_role"
    ALREADY_GIVEN = "agents.already_given"
    UNKNOWN_AGENT = "agents.unknown_agent"
    BAD_CAP = "agents.bad_cap"
    ROLE_CURRENT = "agents.role_current"  # it runs the newest copy of its role already
    ROLE_CHANGED = "agents.role_changed"  # the role is not the one the person was shown: look again


class RunRefusal(StrEnum):
    """Why the job's door said no."""

    NO_AGENT = "run.no_agent"
    AGENT_OFF = "run.agent_off"
    WORKSPACE_OFF = "run.workspace_off"
    NO_WORKSPACE_CAP = "run.no_workspace_cap"
    NO_AGENT_CAP = "run.no_agent_cap"
    WORKSPACE_CAP_USED = "run.workspace_cap_used"
    AGENT_CAP_USED = "run.agent_cap_used"


# Why a job was skipped rather than run: it was not meant to run (Chairman, 26 Oct 2026: counted in one
# line of the daily summary, never named run by run). The runner uses the same set (F11).
SKIPPED_REASONS: frozenset[str] = frozenset(
    {
        "run.stop_all",
        "run.workspace_frozen",
        "run.agent_paused",
        RunRefusal.NO_AGENT.value,
        RunRefusal.AGENT_OFF.value,
        RunRefusal.WORKSPACE_OFF.value,
    }
)


@dataclass(frozen=True)
class SkippedRun:
    """A job skipped because it was not meant to run: its role (when known) and why."""

    role_id: str | None
    reason: str


@dataclass(frozen=True)
class RunsReport:
    """A workspace's runs in a window that need a mention: did not run, or skipped."""

    missed: list[MissedRun]
    skipped: list[SkippedRun]


@dataclass(frozen=True)
class RunPermit:
    """The job's door's answer. ``scope`` is the job's own workspace handle, given only on yes."""

    refusal: RunRefusal | None
    scope: Scoped | None = None
    agent: AgentRow | None = None

    @property
    def allowed(self) -> bool:
        """True when the agent may run now."""
        return self.refusal is None


@dataclass(frozen=True)
class RoleUpdate:
    """A newer copy of an agent's role, and what it changes: shown before a person signs for it."""

    version: str
    adds: tuple[str, ...]  # tools its job card names now and did not before
    drops: tuple[str, ...]
    permission: Permission
    permission_before: Permission


@dataclass(frozen=True)
class AgentView:
    """One agent as the workspace page shows it."""

    agent: AgentRow
    title: str
    spent_minor: int
    newer_version: bool  # the role pack changed since this agent's frozen copy
    update: RoleUpdate | None = None  # what taking that newer copy would change


@dataclass(frozen=True)
class WorkspaceAgents:
    """A workspace's switch, cap, spend this month, and its agents."""

    enabled: bool
    cap_minor: int | None
    spent_minor: int
    agents: tuple[AgentView, ...]


def month_start(now: datetime) -> datetime:
    """The first moment of ``now``'s month, in UTC: caps are monthly."""
    at = now.astimezone(UTC)
    return datetime(at.year, at.month, 1, tzinfo=UTC)


def _riskier_cap(old: int | None, new: int | None) -> bool:
    """A first cap, or a higher one, lets more be spent. No cap means nothing may be spent."""
    return new is not None and (old is None or new > old)


class AgentControl:
    """The rules for a tenant's agents, over the database, the role library and the audit log."""

    def __init__(
        self, db: Database, tenant_id: UUID, library: RoleLibrary, clock: Callable[[], datetime]
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._library = library
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)

    def _rows(self, workspace_id: UUID) -> AgentRows:
        # The workspace was chosen at a door (an API route's address, a job's saved record).
        return AgentRows(self._db.scoped(self._tenant, workspace_id))

    async def doing(self, workspace_id: UUID, role_id: str) -> list[AgentRow]:
        """The workspace's agents of ``role_id`` that are switched on (the ones a schedule wakes)."""
        return [a for a in await self._rows(workspace_id).agents() if a.role_id == role_id and a.enabled]

    async def given(self, workspace_id: UUID) -> frozenset[str]:
        """The roles the workspace already has an agent for (a role is given at most once)."""
        return frozenset(agent.role_id for agent in await self._rows(workspace_id).agents())

    async def agent_of(self, workspace_id: UUID, role_id: str) -> UUID | None:
        """The workspace's agent for ``role_id``, if it has one."""
        found = (a.agent_id for a in await self._rows(workspace_id).agents() if a.role_id == role_id)
        return next(found, None)

    async def view(self, workspace_id: UUID) -> WorkspaceAgents:
        """The workspace's switch, cap and spend this month, and each agent with its own spend."""
        rows, since = self._rows(workspace_id), month_start(self._clock())
        settings = await rows.settings()
        views = []
        for agent in await rows.agents():
            pack = self._library.get(agent.role_id)
            newer = pack is not None and pack.version != agent.version
            views.append(
                AgentView(
                    agent=agent,
                    title=pack.title if pack else agent.role_id,
                    spent_minor=await rows.spent(since, agent.agent_id),
                    newer_version=newer,
                    update=await self._update(agent) if newer else None,
                )
            )
        return WorkspaceAgents(
            enabled=settings.enabled if settings else False,
            cap_minor=settings.cap_minor if settings else None,
            spent_minor=await rows.spent(since),
            agents=tuple(views),
        )

    async def _update(self, agent: AgentRow) -> RoleUpdate | None:
        """What taking the library's copy of its role would change (none for a role no longer offered)."""
        pack = self._library.offer(agent.role_id)
        frozen = await RoleVersionRows(self._db.scoped(self._tenant)).get(agent.role_id, agent.version)
        if pack is None or frozen is None:
            return None
        before = tools_of(frozen.files.get("ROLE.md", ""))
        return RoleUpdate(
            pack.version,
            tuple(sorted(pack.tools - before)),
            tuple(sorted(before - pack.tools)),
            pack.permission,
            frozen.permission,
        )

    async def give(
        self, workspace_id: UUID, role_id: str, *, principal: Principal, channel: Channel
    ) -> AgentVerdict:
        """Give the workspace an agent for ``role_id``: a frozen copy of the pack, switched off, no cap."""
        now = self._clock()
        pack = self._library.offer(role_id)
        if not authorize(principal.role, Operation.ASSIGN_AGENT, channel, step_up_at=None, now=now).allowed:
            verdict = AgentVerdict.NOT_ALLOWED
        elif pack is None:
            verdict = AgentVerdict.UNKNOWN_ROLE
        else:
            await RoleVersionRows(self._db.scoped(self._tenant)).put(
                RoleVersion(pack.id, pack.version, pack.files, pack.permission, now)
            )
            added = await self._rows(workspace_id).add(
                NewAgent(uuid4(), pack.id, pack.version, DEFAULT_MODEL, by=principal.actor, at=now)
            )
            verdict = AgentVerdict.DONE if added else AgentVerdict.ALREADY_GIVEN
        await self._audit("agents.give", verdict, principal, workspace_id, now, target=f"role:{role_id}")
        return verdict

    async def give_on(
        self,
        workspace_id: UUID,
        role_id: str,
        *,
        principal: Principal,
        channel: Channel,
        step_up_at: datetime | None,
    ) -> AgentVerdict:
        """Give the workspace an agent for ``role_id`` and switch it on, all or nothing (ADR-SEC-021).

        The same rules as giving it and then switching it on on the Agents tab, checked together
        first: giving (``ASSIGN_AGENT``) and switching on (``RESUME``, with the passkey signed at
        ``step_up_at``). The agent keeps no cap of its own, as the tab leaves it: it spends nothing
        until one is set. The insert and the switch-on are one transaction.
        """
        now = self._clock()
        pack = self._library.offer(role_id)
        may = all(
            authorize(principal.role, op, channel, step_up_at=step_up_at, now=now).allowed
            for op in (Operation.ASSIGN_AGENT, Operation.RESUME)
        )
        if step_up_at is None:
            verdict = AgentVerdict.NEEDS_PASSKEY
        elif not may:
            verdict = AgentVerdict.NOT_ALLOWED
        elif pack is None:
            verdict = AgentVerdict.UNKNOWN_ROLE
        else:
            await RoleVersionRows(self._db.scoped(self._tenant)).put(
                RoleVersion(pack.id, pack.version, pack.files, pack.permission, now)
            )
            new = NewAgent(uuid4(), pack.id, pack.version, DEFAULT_MODEL, by=principal.actor, at=now)
            on = AgentChange(enabled=True, cap_minor=None, by=principal.actor, at=now, step_up_at=step_up_at)
            added = await self._rows(workspace_id).add_on(new, on)
            verdict = AgentVerdict.DONE if added else AgentVerdict.ALREADY_GIVEN
        await self._audit("agents.give_on", verdict, principal, workspace_id, now, target=f"role:{role_id}")
        return verdict

    async def set_agent(  # noqa: PLR0913  # which agent, its new switch and cap, who, from where, the step-up
        self,
        workspace_id: UUID,
        agent_id: UUID,
        *,
        enabled: bool,
        cap_minor: int | None,
        principal: Principal,
        channel: Channel,
        step_up_at: datetime | None = None,
    ) -> AgentVerdict:
        """Switch an agent on or off and set its cap. Going riskier needs ``step_up_at`` (a passkey)."""
        now, rows = self._clock(), self._rows(workspace_id)
        agent = await rows.get(agent_id)
        if cap_minor is not None and cap_minor < 0:
            verdict = AgentVerdict.BAD_CAP
        elif agent is None:
            verdict = AgentVerdict.UNKNOWN_AGENT
        else:
            riskier = (enabled and not agent.enabled) or _riskier_cap(agent.cap_minor, cap_minor)
            operation = Operation.RESUME if riskier else Operation.PAUSE_AGENT
            step = step_up_at if riskier else None
            # One Windows Hello approval covers one change: a reused one asks again.
            if riskier and (step is None or step == agent.step_up_at):
                verdict = AgentVerdict.NEEDS_PASSKEY
            elif not authorize(principal.role, operation, channel, step_up_at=step, now=now).allowed:
                verdict = AgentVerdict.NOT_ALLOWED
            else:
                change = AgentChange(
                    enabled, cap_minor, principal.actor, now, step if riskier else agent.step_up_at
                )
                changed = await rows.change(agent_id, change)
                verdict = AgentVerdict.DONE if changed else AgentVerdict.UNKNOWN_AGENT
        await self._audit("agents.set", verdict, principal, workspace_id, now, target=f"agent:{agent_id}")
        return verdict

    async def update_role(  # noqa: PLR0913  # which agent, the copy it was shown, who, from where, the step-up
        self,
        workspace_id: UUID,
        agent_id: UUID,
        *,
        version: str,
        principal: Principal,
        channel: Channel,
        step_up_at: datetime | None = None,
    ) -> AgentVerdict:
        """Move an agent to the library's copy of its role: always a passkey, as it may add tools.

        ``version`` is the copy the person was shown; if the library has another one by now, nothing
        changes. Its switch, cap, tasks and lessons stay. A run already started keeps the copy it began with.
        """
        now, rows = self._clock(), self._rows(workspace_id)
        agent = await rows.get(agent_id)
        pack = None if agent is None else self._library.offer(agent.role_id)
        if agent is None:
            verdict = AgentVerdict.UNKNOWN_AGENT
        elif pack is None:
            verdict = AgentVerdict.UNKNOWN_ROLE
        elif pack.version == agent.version:
            verdict = AgentVerdict.ROLE_CURRENT
        elif pack.version != version:
            verdict = AgentVerdict.ROLE_CHANGED
        # One Windows Hello approval covers one change: a reused one asks again.
        elif step_up_at is None or step_up_at == agent.step_up_at:
            verdict = AgentVerdict.NEEDS_PASSKEY
        elif not authorize(principal.role, Operation.RESUME, channel, step_up_at=step_up_at, now=now).allowed:
            verdict = AgentVerdict.NOT_ALLOWED
        else:
            await RoleVersionRows(self._db.scoped(self._tenant)).put(
                RoleVersion(pack.id, pack.version, pack.files, pack.permission, now)
            )
            change = RoleChange(agent.version, pack.version, principal.actor, now, step_up_at)
            moved = await rows.update_role(agent_id, change)
            verdict = AgentVerdict.DONE if moved else AgentVerdict.ROLE_CHANGED
        await self._audit(
            "agents.update_role", verdict, principal, workspace_id, now, target=f"agent:{agent_id}"
        )
        return verdict

    async def set_workspace(  # noqa: PLR0913  # which workspace, its new switch and cap, who, from where, step-up
        self,
        workspace_id: UUID,
        *,
        enabled: bool,
        cap_minor: int | None,
        principal: Principal,
        channel: Channel,
        step_up_at: datetime | None = None,
    ) -> AgentVerdict:
        """Pause or resume a workspace and set its monthly cap. Going riskier needs ``step_up_at``."""
        now, rows = self._clock(), self._rows(workspace_id)
        if cap_minor is not None and cap_minor < 0:
            verdict = AgentVerdict.BAD_CAP
        else:
            before = await rows.settings()
            was_on, old_cap = (before.enabled, before.cap_minor) if before else (False, None)
            riskier = (enabled and not was_on) or _riskier_cap(old_cap, cap_minor)
            operation = Operation.RESUME if riskier else Operation.FREEZE_PROJECT
            kept = before.step_up_at if before else None
            step = step_up_at if riskier else None
            if riskier and (step is None or step == kept):
                verdict = AgentVerdict.NEEDS_PASSKEY
            elif not authorize(principal.role, operation, channel, step_up_at=step, now=now).allowed:
                verdict = AgentVerdict.NOT_ALLOWED
            else:
                settings = WorkspaceSettings(
                    enabled, cap_minor, principal.actor, now, step if riskier else kept
                )
                await rows.put_settings(settings)
                verdict = AgentVerdict.DONE
        await self._audit(
            "agents.workspace", verdict, principal, workspace_id, now, target=f"workspace:{workspace_id}"
        )
        return verdict

    async def may_run(self, workspace_id: UUID, agent_id: UUID) -> RunPermit:
        """The job's door: may this agent of this workspace run now?

        ``workspace_id`` comes from the job's own saved record, never from the run.
        """
        rows, since = self._rows(workspace_id), month_start(self._clock())
        agent, settings = await rows.get(agent_id), await rows.settings()
        refusal: RunRefusal | None = None
        if agent is None:
            refusal = RunRefusal.NO_AGENT
        elif settings is None or not settings.enabled:
            refusal = RunRefusal.WORKSPACE_OFF
        elif not agent.enabled:
            refusal = RunRefusal.AGENT_OFF
        elif settings.cap_minor is None:
            refusal = RunRefusal.NO_WORKSPACE_CAP
        elif agent.cap_minor is None:
            refusal = RunRefusal.NO_AGENT_CAP
        elif await rows.spent(since) >= settings.cap_minor:
            refusal = RunRefusal.WORKSPACE_CAP_USED
        elif await rows.spent(since, agent_id) >= agent.cap_minor:
            refusal = RunRefusal.AGENT_CAP_USED
        if refusal is not None:
            say(
                get_logger("agentzaaheen.agents"),
                "agent_run_refused",
                agent_id=str(agent_id),
                reason=refusal.value,
            )
            return RunPermit(refusal)
        return RunPermit(None, self._db.scoped(self._tenant, workspace_id), agent)

    async def close_interrupted(self, workspace_id: UUID) -> list[UUID]:
        """Close the workspace's runs that never ended (past their deadline) as interrupted, and say so."""
        log = get_logger("agentzaaheen.agents")
        try:
            closed = await RunStarts(self._db.scoped(self._tenant, workspace_id)).close_interrupted(
                self._clock()
            )
        except StoreError as exc:
            say(log, "agent_runs_not_closed", code=exc.code.value)
            return []
        if closed:
            say(
                log,
                "agent_runs_interrupted",
                count=len(closed),
                run_ids=",".join(str(r) for r in closed[:10]),
            )
        return closed

    async def runs_report(self, workspace_id: UUID, since: datetime) -> RunsReport:
        """The runs from ``since`` until now that did not run (dead ones closed first) or were skipped."""
        await self.close_interrupted(workspace_id)
        now = self._clock()
        missed = await RunStarts(self._db.scoped(self._tenant, workspace_id)).missed(since, now)
        skipped = await AuditRows(self._db.scoped(self._tenant)).skipped_runs(
            workspace_id, sorted(SKIPPED_REASONS), since, now
        )
        return RunsReport(missed, [SkippedRun(role, reason) for reason, role in skipped])

    async def _audit(  # noqa: PLR0913  # each is a separate audit field
        self,
        action: str,
        verdict: AgentVerdict,
        principal: Principal,
        workspace_id: UUID,
        now: datetime,
        *,
        target: str,
    ) -> None:
        say(
            get_logger("agentzaaheen.agents"),
            "agents_decided",
            action=action,
            actor=principal.actor,
            verdict=verdict.value,
        )
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=principal.actor,
                action=action,
                outcome=AuditOutcome.ALLOW if verdict is AgentVerdict.DONE else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                project_id=workspace_id,
                target_ref=target,
                details={"verdict": verdict.value},
            )
        )
