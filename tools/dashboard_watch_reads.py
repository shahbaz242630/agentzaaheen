"""What Monitoring's tools answer when a model agent asks: its own project's newest health reads.

The tools are ``uptime.read``, ``healthchecks.read``, ``certs.read``, ``domains.read`` and
``targets.read``. The code-only 5-minute Monitoring is handed these reads as data; an asked or scheduled
Monitoring agent calls the tools, and until 30 Dec 2026 nothing answered them (``door.no_runner``).

- **Nothing is fetched.** Each answers from what the app already holds: the watches started with the local
  lists (``LaptopMonitoring.watched``) and the services connected on the Customize page
  (``LivePortfolio.held``), so a project set up either way, or both, is answered the same.
- **Only its own project.** The project is the run's workspace; the tools take no arguments. One account's
  read may hold other projects' checks or names: only the ones listed for this project are shown.
- **Never a false "all fine".** Every read says when it was made; one that is too old is called stale and
  its results are not shown; a project with nothing set up is told so, and that nobody is watching.
- **Not read is not "not set up".** A service connected on the page but not read yet, one whose reading was
  stopped, and connections that could not be looked at are each said as what they are; only a project whose
  connections were checked and hold none is told that nothing is set up.

The answers are internal and, like every connector's, untrusted. Log lines name the tool, the project and how
the read stood.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timedelta
from uuid import UUID

from agentzaaheen.core.api.connector_reads import AtStart, Statuses
from agentzaaheen.core.api.fact_standing import Shared
from agentzaaheen.core.api.facts import time_text
from agentzaaheen.core.api.held import HeldRead
from agentzaaheen.core.api.live import heartbeat_card, unplaced_text
from agentzaaheen.core.metrics import freshness
from agentzaaheen.core.metrics.freshness import STALE_AFTER_QUICK
from agentzaaheen.core.notify import REASON_WORDS
from agentzaaheen.core.policy import RunTools, Target
from agentzaaheen.core.policy.data_sources import PartlyRead, SourceState, linked
from agentzaaheen.core.sdk import (
    CheckStatus,
    ExpiryCheck,
    ExpiryKind,
    HeartbeatReport,
    SiteCheck,
    UptimeReport,
    explain,
    get_logger,
    only_known,
    say,
)
from agentzaaheen.core.store import StoreError, WorkspaceRow
from agentzaaheen.plugins.agents.monitoring import CERTS_FRESH, DOMAINS_FRESH, FRESH, TARGETS_FRESH
from tools.dashboard_monitoring import (
    CERTS_READ,
    DOMAINS_READ,
    HEALTHCHECKS_READ,
    MONITORING_TOOLS,
    TARGETS_READ,
    UPTIME_READ,
    Watched,
)

ToolRunFn = Callable[[Mapping[str, object], Target | None], Awaitable[str]]
# One project's newest health read from a service connected on the Customize page (``None``: not connected).
HeldOf = Callable[[str, str], HeldRead | None]

_WHAT: Mapping[str, str] = {
    UPTIME_READ: "Uptime",
    HEALTHCHECKS_READ: "Scheduled jobs and heartbeats (Healthchecks)",
    CERTS_READ: "Security certificates",
    DOMAINS_READ: "Domain names",
    TARGETS_READ: "Uptime target",
}
_CHECKS: Mapping[CheckStatus, str] = {
    CheckStatus.UP: "up",
    CheckStatus.GRACE: "late, still inside its grace time",
    CheckStatus.DOWN: "DOWN: it stopped checking in",
    CheckStatus.PAUSED: "PAUSED: nobody would be told if it stopped",
    CheckStatus.NEW: "NEVER checked in",
}
_DATES: Mapping[str, str] = {
    "cert.expired": "NOT VALID: the certificate has expired",
    "cert.wrong_name": "NOT VALID: the certificate is for another name",
    "cert.invalid": "NOT VALID: the certificate is not trusted",
}
_UNKNOWN = "Its state is unknown: say so, never that it is fine, and never that it is not set up."
_BY_STATUS: Mapping[str, str] = {  # a connection of this project with no read held
    "live": f"connected, but not read yet, or reading it is switched off. {_UNKNOWN}",
    "failing": f"connected, but it could not be read. {_UNKNOWN}",
    "refused_now_writes": "connected, but reading it was STOPPED: its key can now change things, so the "
    f"owner must give a new read-only key. {_UNKNOWN}",
}
_UNCHECKED = "whether it is connected could not be checked just now: say so, not that it is not set up."
HEALTHCHECKS = "healthchecks"  # its connector's id
NOT_CHECKED = "store.unavailable"  # we could not look at the connections: no outage of the service
_KINDS = {CERTS_READ: (ExpiryKind.CERT, CERTS_FRESH), DOMAINS_READ: (ExpiryKind.DOMAIN, DOMAINS_FRESH)}


def nothing_set_up(tool: str) -> str:
    """What the agent is told when this project has nothing for the tool to read: never "all fine"."""
    return (
        f"{_WHAT[tool]}: nothing is set up for this project, so nothing was checked and nobody is watching. "
        "Say it is not set up; that is not the same as fine."
    )


def _unread(what: str, read_at: datetime | None, why: str = "") -> str:
    when = (
        "no read has worked yet"
        if read_at is None
        else f"STALE: the newest read is from {time_text(read_at)}, too old to say how it stands now"
    )
    said = f"{what}: {when}.{f' {why}' if why else ''} Its state is unknown: say so, never that it is fine."
    return PartlyRead(said, "freshness.never" if read_at is None else "freshness.stale")


def _site(site: SiteCheck) -> str:
    host = site.url.removeprefix("https://").rstrip("/")
    name = f"{site.part} ({host})" if site.part else host
    status = f", http {site.status}" if site.status is not None else ""
    took = f", {site.latency_ms} ms" if site.latency_ms is not None else ""
    stands = "up" if site.up else f"DOWN: {REASON_WORDS.get(site.reason, 'not as expected')}"
    return f"- {name}: {stands}{status}{took}"


def uptime_text(report: UptimeReport) -> str:
    """Every address of a fresh check: up or down, its status and how long it took."""
    head = f"Uptime, checked {time_text(report.fetched_at)}: {report.up} of {len(report.sites)} addresses up."
    return "\n".join((head, *(_site(site) for site in report.sites)))


def _several(count: int) -> str:
    return "check" if count == 1 else "checks"


def heartbeats_text(report: HeartbeatReport, slugs: tuple[str, ...] | None) -> str:
    """Each of this project's checks in a fresh read (``None``: the read holds only its own)."""
    found = {check.slug: check for check in report.checks}
    names = tuple(sorted(found)) if slugs is None else tuple(dict.fromkeys(slugs))
    # Those with no name we can show, or not read: only a read of this project's own can say they are its own.
    unnamed, unread = (report.unnamed, report.unread) if slugs is None else ((), 0)
    if not names and not unnamed and not unread:
        return (
            f"{_WHAT[HEALTHCHECKS_READ]}, read {time_text(report.fetched_at)}: connected, but no check "
            "belongs to this project, so no job of its own is watched. Say so; it is not the same as fine."
        )
    lines = []
    for name in names:
        check = found.get(name)
        if check is None:
            lines.append(f"- {name}: MISSING: Healthchecks did not return it")
            continue
        ping = f", last ping {time_text(check.last_ping)}" if check.last_ping is not None else ""
        lines.append(f"- {name}: {_CHECKS[check.status]}{ping}")
    for status, count in Counter(unnamed).items():
        lines.append(f"- {count} {_several(count)} with a name this app cannot show: {_CHECKS[status]}")
    if unread:
        lines.append(f"- {unread} {_several(unread)} could not be read: state unknown")
    if slugs is None and report.unplaced:
        lines.append(f"- {unplaced_text(report)}.")
    up = sum(1 for name in names if name in found and found[name].status is CheckStatus.UP)
    up += unnamed.count(CheckStatus.UP)
    total = len(names) + len(unnamed) + unread
    head = f"{_WHAT[HEALTHCHECKS_READ]}, read {time_text(report.fetched_at)}: {up} of {total} checks up."
    return "\n".join((head, *lines))


def _date(name: str, check: ExpiryCheck | None, now: datetime) -> str:
    if check is not None and check.reason in _DATES:
        return f"- {name}: {_DATES[check.reason]}"
    if check is None or check.expires_at is None:
        return f"- {name}: could not be read, so its end date is unknown"
    left = check.expires_at - now
    if left <= timedelta(0):
        return f"- {name}: ENDED {check.expires_at:%Y-%m-%d}"
    return f"- {name}: ends {check.expires_at:%Y-%m-%d} ({left.days} days left)"


def _percent(basis_points: int) -> str:
    return f"{basis_points / 100:.2f}%"


def _stand(parts: list[str]) -> SourceState:
    """How a health tool stands, from what each of its reads says."""
    gone = [part.code for part in parts if isinstance(part, PartlyRead)]
    if not parts:
        return SourceState.NOT_SET_UP
    if not gone:
        return SourceState.READY
    if len(gone) < len(parts):
        return SourceState.PARTLY
    return SourceState.UNCHECKED if set(gone) == {NOT_CHECKED} else SourceState.UNREADABLE


class WatchReads:
    """Hands an asked agent's run the health tools for its own workspace's project."""

    def __init__(
        self,
        watched: Callable[[str], Watched] | None,
        held: HeldOf,
        workspace_of: Callable[[UUID], WorkspaceRow | None],
        clock: Callable[[], datetime],
        *,
        statuses: Statuses | None = None,
    ) -> None:
        """``watched``: what the start's lists hold for a project (``None``: no watch on this machine).

        ``statuses`` says how a workspace's connections stand (none: this copy keeps no connections).
        """
        self._statuses = statuses
        self._watched = watched
        self._held = held
        self._workspace_of = workspace_of
        self._clock = clock
        self._log = get_logger("agentzaaheen.watch_reads")

    async def tools_for(self, workspace_id: UUID) -> RunTools:
        """How each health tool runs for this workspace (the runner keeps the specs and the permission)."""
        workspace = self._workspace_of(workspace_id)
        if workspace is None:
            return RunTools()
        stands = {name: _stand(await self._parts(name, workspace)) for name in MONITORING_TOOLS}
        return RunTools(
            runs={name: self._run(name, workspace) for name in MONITORING_TOOLS},
            stands=stands,
            linked={"Healthchecks": linked(await self._checks_stand(workspace, stands))},
        )  # the others are no outside service

    async def _checks_stand(self, workspace: WorkspaceRow, stands: Mapping[str, SourceState]) -> SourceState:
        """How Healthchecks stands here; a shared account with nothing of the project in it does not count."""
        shared = self.shared(workspace).get(HEALTHCHECKS)
        if shared is None or shared.has:
            return stands[HEALTHCHECKS_READ]
        return _stand(await self._connected(HEALTHCHECKS_READ, workspace, HEALTHCHECKS, self._clock()))

    def shared(self, workspace: WorkspaceRow) -> dict[str, Shared]:
        """What the Healthchecks account on the start's list holds of this workspace's project."""
        lists = None if self._watched is None else self._watched(workspace.slug)
        if lists is None or not (lists.slugs or lists.shares_checks):
            return {}
        if not lists.slugs:
            return {HEALTHCHECKS: Shared(has=False)}
        report, now = lists.heartbeats, self._clock()
        if report is None:
            return {HEALTHCHECKS: Shared(has=True)}
        mine = tuple(check for check in report.checks if check.slug in lists.slugs)
        if not mine and not report.unread and now - report.fetched_at <= FRESH:
            return {HEALTHCHECKS: Shared(has=False)}
        gone = len(set(lists.slugs)) - len({check.slug for check in mine})
        own = HeartbeatReport(checks=mine, unread=gone, fetched_at=report.fetched_at)
        card = heartbeat_card(own, schedule=FRESH / STALE_AFTER_QUICK, now=now)  # old when the tool says so
        return {HEALTHCHECKS: Shared(has=True, card=card)}

    def _run(self, tool: str, workspace: WorkspaceRow) -> ToolRunFn:
        async def run(args: Mapping[str, object], _target: Target | None) -> str:
            only_known(args, (), f"{tool} takes no arguments, only {{}}. It always reads this project.")
            return await self.answer(tool, workspace)

        return run

    async def answer(self, tool: str, workspace: WorkspaceRow) -> str:
        """The tool's answer for ``workspace``'s project, from the reads held now."""
        project, now = workspace.slug, self._clock()
        parts = await self._parts(tool, workspace)
        if not parts:
            say(self._log, "watch_tool_not_set_up", tool=tool, project=project)
            parts = [nothing_set_up(tool)]
        else:
            say(self._log, "watch_tool_read", tool=tool, project=project)
        said = "\n".join((f"Project: {workspace.name} (now {time_text(now)})", *parts))
        gone = next((part.code for part in parts if isinstance(part, PartlyRead)), None)
        return said if gone is None else PartlyRead(said, gone)

    async def _parts(self, tool: str, workspace: WorkspaceRow) -> list[str]:
        """What each of the tool's reads says of this project; none when nothing is set up for it."""
        project = workspace.slug
        lists = None if self._watched is None else self._watched(project)
        now = self._clock()
        if tool == UPTIME_READ:
            return [*self._listed_uptime(lists, now), *await self._connected(tool, workspace, "uptime", now)]
        if tool == HEALTHCHECKS_READ:
            page = await self._connected(tool, workspace, HEALTHCHECKS, now)
            return [*self._listed_checks(lists, now), *page]
        return self._target(lists, now) if tool == TARGETS_READ else self._dates(tool, lists, now)

    async def _connected(
        self, tool: str, workspace: WorkspaceRow, connector: str, now: datetime
    ) -> list[str]:
        """The answer from the service connected on the Customize page, if this project has one."""
        held = self._held(workspace.slug, connector)
        if held is None:
            return await self._not_held(tool, workspace, connector)
        why = explain(held.code, vendor=_WHAT[tool]).what if held.failures else ""
        read = held.read
        if read is None or not freshness(read.fetched_at, held.schedule, now).usable:
            return [_unread(_WHAT[tool], None if read is None else read.fetched_at, why)]
        if isinstance(read, UptimeReport):
            return [uptime_text(read)]
        return [heartbeats_text(read, None)] if isinstance(read, HeartbeatReport) else []

    async def _not_held(self, tool: str, workspace: WorkspaceRow, connector: str) -> list[str]:
        """Why there is no read of ``connector``: nothing at all when this project has not connected it."""
        if self._statuses is None:
            return []
        try:
            status = (await self._statuses(workspace)).get(connector, "")
        except StoreError as exc:
            say(self._log, "watch_tool_not_checked", tool=tool, project=workspace.slug, code=exc.code.value)
            return [PartlyRead(f"{_WHAT[tool]}: {_UNCHECKED}", NOT_CHECKED)]
        if status not in _BY_STATUS:
            return []
        return [PartlyRead(f"{_WHAT[tool]}: {_BY_STATUS[status]}", "source.unavailable")]

    @staticmethod
    def _listed_uptime(lists: Watched | None, now: datetime) -> list[str]:
        if lists is None or not lists.listed:
            return []
        report = lists.uptime
        if report is None or now - report.fetched_at > FRESH:
            return [_unread(_WHAT[UPTIME_READ], None if report is None else report.fetched_at)]
        return [uptime_text(report)]

    @staticmethod
    def _listed_checks(lists: Watched | None, now: datetime) -> list[str]:
        if lists is None or not lists.slugs:
            return []
        report = lists.heartbeats
        if report is None or now - report.fetched_at > FRESH:
            return [_unread(_WHAT[HEALTHCHECKS_READ], None if report is None else report.fetched_at)]
        return [heartbeats_text(report, lists.slugs)]

    @staticmethod
    def _dates(tool: str, lists: Watched | None, now: datetime) -> list[str]:
        kind, fresh = _KINDS[tool]
        dated = None if lists is None else lists.dates.get(kind)
        if dated is None or not dated.names:
            return []
        report = dated.report
        if report is None or now - report.fetched_at > fresh:
            return [_unread(_WHAT[tool], None if report is None else report.fetched_at)]
        found = {check.name: check for check in report.checks}
        head = f"{_WHAT[tool]}, read {time_text(report.fetched_at)}:"
        return ["\n".join((head, *(_date(name, found.get(name), now) for name in dated.names)))]

    @staticmethod
    def _target(lists: Watched | None, now: datetime) -> list[str]:
        if lists is None or lists.target is None or not lists.target.listed:
            return []
        standing = lists.target.standing
        what = _WHAT[TARGETS_READ]
        if standing is None or now - standing.read_at > TARGETS_FRESH:
            return [_unread(what, None if standing is None else standing.read_at)]
        if standing.up_bp is None:
            return [_unread(what, None, "No checks were counted in its window.")]
        left = standing.budget_left_bp
        budget = (
            "how much error budget is left is unknown"
            if left is None
            else "the error budget is SPENT"
            if left <= 0
            else f"{_percent(left)} of the error budget is left"
        )
        met = "MISSED" if standing.up_bp < standing.target_bp else "met"
        burning = " The last 3 days spent it too fast." if standing.burning else ""
        return [
            f"{what}, counted {time_text(standing.read_at)}: up in {_percent(standing.up_bp)} of "
            f"{standing.checks:,} outside checks; the target of {_percent(standing.target_bp)} is {met}; "
            f"{budget}.{burning}"
        ]


def shared_reads(
    at_start: AtStart, watch: WatchReads
) -> Callable[[WorkspaceRow], Awaitable[dict[str, Shared]]]:
    """What a project is read with by no connection of its own, for its fact sheet, by connector.

    ``at_start``: the connectors read with a key or a list given at the start; their cards are on the page.
    """

    async def of(workspace: WorkspaceRow) -> dict[str, Shared]:
        started = {connector: Shared(has=True) for connector in await at_start(workspace)}
        return started | watch.shared(workspace)

    return of
