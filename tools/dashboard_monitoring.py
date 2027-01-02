"""The Monitoring agent on this machine: every 5 minutes, through the runner (F11 slices 4-5).

Each round, every workspace's Monitoring agents that are switched on are run
through :meth:`~agentzaaheen.core.runner.Runner.run`, which checks the stop
switches, the agent's switch and caps, its frozen role pack and its tools
before anything runs. The agent reads the uptime watch's newest check
(``uptime.read``) and the newest Healthchecks read (``healthchecks.read``,
slice 5a): it never reaches the network itself. It compares each with its
bookmark and writes a finding only when something changed; the runner saves
the findings and moves the bookmarks together. Slice 5b adds the certificate
dates (``certs.read``) and domain dates (``domains.read``); F07 step 5b adds
each project's standing against its uptime target (``targets.read``), worked
out by code from the external checker's counts (``tools.slo_tool``). Each project's
hosted backend (paused, unhealthy, not read) is compared the same way (30 Dec
2026, ``tools.dashboard_backends``): the read its card shows, handed over as
data. A machine with no uptime list still runs its rounds for the rest, and
then wakes only the agents of projects with something to compare.

Healthchecks is read by code, once per round (one GET for every project), and
only when the round has an agent to wake. Without a Healthchecks list on this
machine, the agents leave Healthchecks out (the start-up line says so).
Certificates are read at most every 6 hours and domains once a day, in the same
way (``tools.dashboard_expiry``).

An agent that is switched off is not woken (the runner would only count it
as skipped 288 times a day). A stop switch still stops a woken agent, and the
briefing names the switch. The round runs inside the web server's event loop,
like the morning job, so it shares the database pool.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.policy import Budget
from agentzaaheen.core.runner import AgentResult, FindingDraft, Runner, RunTicket
from agentzaaheen.core.sdk import (
    DataClass,
    ExpiryKind,
    ExpiryReport,
    HeartbeatReport,
    TargetStanding,
    ToolLevel,
    ToolSpec,
    Trust,
    UptimeReport,
    get_logger,
    say,
)
from agentzaaheen.core.sdk.backend_watch import BackendLook, BackendVendor
from agentzaaheen.core.store import AgentRow, StoreError, WorkspaceRow
from agentzaaheen.plugins.agents.monitoring import (
    BOOKMARK,
    CERTS_BOOKMARK,
    CERTS_FRESH,
    DOMAINS_BOOKMARK,
    DOMAINS_FRESH,
    HEARTBEATS_BOOKMARK,
    TARGETS_BOOKMARK,
    Note,
    bookmark_of,
    watch,
    watch_backend,
    watch_expiry,
    watch_heartbeats,
    watch_targets,
)
from agentzaaheen.plugins.agents.monitoring import (
    Watched as Noted,
)

ROLE = "monitoring"
EVERY = timedelta(minutes=5)  # the role pack: "wakes every 5 minutes"
UPTIME_READ = "uptime.read"
HEALTHCHECKS_READ = "healthchecks.read"
CERTS_READ = "certs.read"
DOMAINS_READ = "domains.read"
TARGETS_READ = "targets.read"
NO_ARGS = "Args: {} (always this project's own newest read, with its time)."
MONITORING_TOOLS: Mapping[str, ToolSpec] = {
    UPTIME_READ: ToolSpec(
        name=UPTIME_READ,
        level=ToolLevel.READ,
        output_data_class=DataClass.INTERNAL,
        description="This project's public addresses: which are up or down now, with status codes and "
        f"timings. {NO_ARGS}",
    ),
    HEALTHCHECKS_READ: ToolSpec(
        name=HEALTHCHECKS_READ,
        level=ToolLevel.READ,
        output_data_class=DataClass.INTERNAL,
        description="This project's scheduled jobs and heartbeats (Healthchecks): each check's status and "
        f"last ping. {NO_ARGS}",
    ),
    CERTS_READ: ToolSpec(
        name=CERTS_READ,
        level=ToolLevel.READ,
        output_data_class=DataClass.INTERNAL,
        description="This project's security certificates: each site's end date and whether it is valid. "
        f"{NO_ARGS}",
    ),
    DOMAINS_READ: ToolSpec(
        name=DOMAINS_READ,
        level=ToolLevel.READ,
        output_data_class=DataClass.INTERNAL,
        description=f"This project's domain names: each one's end date in the public registry. {NO_ARGS}",
    ),
    TARGETS_READ: ToolSpec(
        name=TARGETS_READ,
        level=ToolLevel.READ,
        output_data_class=DataClass.INTERNAL,
        description="This project's uptime target: how much it was up, and how much error budget is left. "
        f"{NO_ARGS}",
    ),
}
# Each kind of end date: its bookmark and how old a read may be before it is "not read".
_DATES = {
    ExpiryKind.CERT: (CERTS_BOOKMARK, CERTS_FRESH),
    ExpiryKind.DOMAIN: (DOMAINS_BOOKMARK, DOMAINS_FRESH),
}
# Code only: one step, no model tokens (the gate needs at least 1), and a minute is plenty.
MONITORING_BUDGET = Budget(steps=1, tokens=1, seconds=60)

Clock = Callable[[], datetime]
# One project's own hosted backends and the newest read of each (``LaptopBackends.looks``).
Backends = Callable[[str], Sequence[tuple[BackendVendor, BackendLook]]]


@dataclass(frozen=True)
class Dated:
    """One kind of end date for one project: the newest read and the project's names in it."""

    kind: ExpiryKind
    report: ExpiryReport | None
    names: tuple[str, ...]


@dataclass(frozen=True)
class Targeted:
    """One project's uptime target: whether it has one, and how it stands (``None``: not read)."""

    listed: bool
    standing: TargetStanding | None


class MonitoringWork:
    """One Monitoring run for one project: its newest reads, each against its bookmark."""

    role_id = ROLE
    tools = frozenset({UPTIME_READ, HEALTHCHECKS_READ, CERTS_READ, DOMAINS_READ, TARGETS_READ})
    budget = MONITORING_BUDGET

    def __init__(  # noqa: PLR0913  # the project, both reads, what is listed for it, and the clock
        self,
        project: str,
        name: str,
        report: UptimeReport | None,
        *,
        listed: bool,
        clock: Clock,
        heartbeats: HeartbeatReport | None = None,
        slugs: tuple[str, ...] | None = None,
        dates: Sequence[Dated] = (),
        target: Targeted | None = None,
        backends: Sequence[tuple[BackendVendor, BackendLook]] = (),
        uptime: bool = True,
    ) -> None:
        """``slugs``: the project's Healthchecks checks (``None``: no Healthchecks list here).

        ``target``: its uptime-target standing (``None``: no SLO numbers on this machine). ``backends``:
        its hosted backends' newest reads. ``uptime``: whether this machine has an uptime list at all.
        """
        self._project = project
        self._name = name
        self._report = report
        self._listed = listed
        self._clock = clock
        self._heartbeats = heartbeats
        self._slugs = slugs
        self._dates = tuple(dates)
        self._target = target
        self._backends = tuple(backends)
        self._uptime = uptime

    async def run(self, ticket: RunTicket) -> AgentResult:
        """Write a finding only where the project's state changed since its bookmark."""
        now = self._clock()
        watched: dict[str, Noted] = {}
        if self._uptime:
            watched[BOOKMARK] = watch(
                self._project,
                self._name,
                self._report,
                listed=self._listed,
                now=now,
                seen=ticket.bookmarks.get(BOOKMARK),
            )
        if self._slugs is not None:
            watched[HEARTBEATS_BOOKMARK] = watch_heartbeats(
                self._project,
                self._name,
                self._heartbeats,
                slugs=self._slugs,
                now=now,
                seen=ticket.bookmarks.get(HEARTBEATS_BOOKMARK),
            )
        for dated in self._dates:
            bookmark, fresh = _DATES[dated.kind]
            watched[bookmark] = watch_expiry(
                self._project,
                self._name,
                dated.report,
                kind=dated.kind,
                names=dated.names,
                now=now,
                seen=ticket.bookmarks.get(bookmark),
                fresh=fresh,
            )
        if self._target is not None:
            watched[TARGETS_BOOKMARK] = watch_targets(
                self._project,
                self._name,
                self._target.standing,
                listed=self._target.listed,
                now=now,
                seen=ticket.bookmarks.get(TARGETS_BOOKMARK),
            )
        for vendor, look in self._backends:
            bookmark = bookmark_of(vendor)
            watched[bookmark] = watch_backend(
                self._project,
                self._name,
                vendor,
                look,
                uptime=self._report,
                now=now,
                seen=ticket.bookmarks.get(bookmark),
            )
        notes = [each.note for each in watched.values() if each.note is not None]
        return AgentResult(
            findings=tuple(_finding(note) for note in notes),
            bookmarks={name: each.state for name, each in watched.items()},
        )


def _finding(note: Note) -> FindingDraft:
    return FindingDraft(
        kind=note.kind,
        severity=note.severity,
        title=note.title,
        body=note.body,
        evidence=note.evidence,
        trust=Trust.UNTRUSTED,  # what outside servers answered
        data_class=DataClass.INTERNAL,
    )


class HeartbeatReader(Protocol):
    """Reads Healthchecks once per round (``tools.dashboard_healthchecks.HealthchecksReader``)."""

    latest: HeartbeatReport | None

    async def refresh(self) -> None:
        """Read once; a failure keeps the last read."""
        ...


class DatesReader(Protocol):
    """Reads one kind of end date (``tools.dashboard_expiry.ExpiryReader``)."""

    kind: ExpiryKind
    latest: ExpiryReport | None

    async def refresh(self) -> None:
        """Read if due; a failure keeps the last read."""
        ...


class TargetsReader(Protocol):
    """Each project's uptime-target standing (``tools.slo_tool.TargetStandings``)."""

    listed: frozenset[str]

    async def refresh(self) -> None:
        """Read the checker's counts if due; a failure keeps the last read."""
        ...

    def standing(self, project: str) -> TargetStanding | None:
        """How ``project`` stands now (``None``: not read yet)."""
        ...


@dataclass(frozen=True)
class DatesWatch:
    """One kind of end date to watch: its reader and each project's names."""

    reader: DatesReader
    names: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True)
class Watched:
    """What the watches hold for one project now: what is listed for it, and the newest read of each."""

    listed: bool  # it has addresses on the uptime list
    uptime: UptimeReport | None
    slugs: tuple[str, ...]  # its Healthchecks checks on the list
    heartbeats: HeartbeatReport | None  # the whole account's read: only ``slugs`` are this project's
    dates: Mapping[ExpiryKind, Dated]
    target: Targeted | None
    shares_checks: bool = False  # this install reads one Healthchecks account for its projects


class LaptopMonitoring:
    """Wakes every workspace's Monitoring agents each ``every_s`` seconds, inside the server's event loop."""

    def __init__(  # noqa: PLR0913  # the runner, the agents, the workspaces, the reads, the clock, how often
        self,
        *,
        runner: Callable[[], Awaitable[Runner]],
        agents: Callable[[WorkspaceRow, str], Awaitable[Sequence[AgentRow]]],
        directory: WorkspaceDirectory,
        latest: Callable[[], Mapping[str, UptimeReport]],
        listed: frozenset[str],
        clock: Clock,
        heartbeats: HeartbeatReader | None = None,
        checks: Mapping[str, tuple[str, ...]] | None = None,
        dates: Sequence[DatesWatch] = (),
        targets: TargetsReader | None = None,
        backends: Backends | None = None,
        uptime: bool = True,
        every_s: float = EVERY.total_seconds(),
    ) -> None:
        self._runner = runner
        self._agents = agents
        self._directory = directory
        self._latest = latest
        self._listed = listed
        self._clock = clock
        self._heartbeats = heartbeats
        self._checks = dict(checks or {})
        self._dates = tuple(dates)
        self._targets = targets
        self._backends = backends
        self._uptime = uptime
        self._every_s = every_s
        self._task: asyncio.Task[None] | None = None
        self._log = get_logger("agentzaaheen.monitoring")

    async def round(self) -> int:
        """Run every switched-on Monitoring agent once; how many runs were started."""
        runner = await self._runner()
        woken: list[tuple[WorkspaceRow, AgentRow]] = []
        for workspace in self._directory.all():
            if not self._anything_for(workspace.slug):
                continue
            try:
                agents = await self._agents(workspace, ROLE)
            except StoreError as exc:
                say(self._log, "monitoring_agents_unreadable", project=workspace.slug, code=exc.code.value)
                continue
            woken.extend((workspace, agent) for agent in agents)
        if not woken:
            return 0
        heartbeats: HeartbeatReport | None = None
        if self._heartbeats is not None:
            await self._heartbeats.refresh()  # once per round, for every project
            heartbeats = self._heartbeats.latest
        for watched in self._dates:
            await watched.reader.refresh()  # only when due: 6 hours for certificates, a day for domains
        if self._targets is not None:
            await self._targets.refresh()  # only when due: once an hour
        reports = dict(self._latest())  # swapped whole by the uptime watch: one consistent view
        started = 0
        for workspace, agent in woken:
            work = MonitoringWork(
                workspace.slug,
                workspace.name,
                reports.get(workspace.slug),
                listed=workspace.slug in self._listed,
                clock=self._clock,
                heartbeats=heartbeats,
                slugs=self._checks.get(workspace.slug, ()) if self._checks else None,
                dates=[
                    Dated(d.reader.kind, d.reader.latest, d.names.get(workspace.slug, ()))
                    for d in self._dates
                ],
                target=self._target_of(workspace.slug),
                backends=() if self._backends is None else self._backends(workspace.slug),
                uptime=self._uptime,
            )
            report = await runner.run(workspace.workspace_id, agent.agent_id, work)
            started += int(report.started)
        return started

    def _anything_for(self, project: str) -> bool:
        """Whether a round has anything to compare for ``project`` (with an uptime list: always)."""
        return (
            self._uptime
            or bool(self._checks)
            or any(project in d.names for d in self._dates)
            or (self._targets is not None and project in self._targets.listed)
            or (self._backends is not None and bool(self._backends(project)))
        )

    def watched(self, project: str) -> Watched:
        """What is held for ``project`` now, for its agents' tools: nothing is read for this."""
        return Watched(
            listed=project in self._listed,
            uptime=self._latest().get(project),
            slugs=self._checks.get(project, ()),
            heartbeats=None if self._heartbeats is None else self._heartbeats.latest,
            dates={
                d.reader.kind: Dated(d.reader.kind, d.reader.latest, d.names.get(project, ()))
                for d in self._dates
            },
            target=self._target_of(project),
            shares_checks=self._heartbeats is not None,
        )

    def _target_of(self, project: str) -> Targeted | None:
        if self._targets is None:
            return None
        listed = project in self._targets.listed
        return Targeted(listed, self._targets.standing(project) if listed else None)

    async def start(self) -> None:
        """Start the rounds (inside the web server's event loop)."""
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop the rounds."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self._every_s)
            try:
                await self.round()
            except Exception as exc:  # noqa: BLE001  # a failed round must never end the rounds
                say(self._log, "monitoring_round_failed", kind=type(exc).__name__)
