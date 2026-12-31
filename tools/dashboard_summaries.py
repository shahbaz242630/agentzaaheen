"""Daily summaries and the morning briefing on this laptop (F17 slice 6, ADR-039).

Split from ``tools.dashboard``. While the dashboard runs, :class:`LaptopSummaries`
checks once a minute what is due in the owner's time zone
(``core.scheduler.plan``). The zone, both times and the meeting day are the
tenant's own settings, read fresh at each check (``schedule``, white label A3);
the times below are their defaults:

1. **05:00, gather:** each active workspace's summary is written by code from
   what the dashboard holds (its cards, the phone alerts counted by
   :class:`AlertLog`, its agents and the scout's newest advice) and saved;
   an archived workspace is left out. On **Mondays** (``board=True``) each
   summary also carries the message board's week in counts, and the Board
   Secretary writes the week's minutes into the workspace's ``board`` channel
   once (F14 slice 3, ADR-038). Each workspace with a connected mailbox also
   gets its morning email report on its own board, once a day
   (``core.api.email_morning``); its counts become the summary's inbox, and the
   briefing's one email line (counts and workspace names only).
2. **07:00, brief:** one Board message is built from today's summaries, with
   what the Board decided by itself since the last briefing in each project
   where it is switched on (ADR-051), saved, then sent to the Chairman's phone
   through ntfy. If it cannot be sent, why is saved and it is tried again
   every 15 minutes that day. Once it is sent, the briefing's
   Healthchecks check is pinged (``--briefing-ping-env``), so a briefing
   that never arrives (the laptop was off) alerts the phone too.

A dashboard started later the same day catches up once, and says it is late.
Nothing here asks a model, switches anything on or spends.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from pydantic import SecretStr, ValidationError

from agentzaaheen.core.api import Portfolio
from agentzaaheen.core.api.agents import WorkspaceAgentsOut
from agentzaaheen.core.api.board_digest import BoardDigest, digest_text
from agentzaaheen.core.api.summary import (
    MAX_MISSED,
    AgentsFact,
    AlertsFact,
    BoardWeekFact,
    DailySummary,
    HeadNote,
    InboxFact,
    MissedFact,
    ScoutFact,
    SkippedFact,
    StopFact,
    Unread,
    briefing,
    minutes_text,
    read_summary,
    short_briefing,
    stop_lines,
    summarise,
)
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.llm_gateway.scout import ScoutReport
from agentzaaheen.core.net import HeartbeatClient, NetError, NetErrorCode, PushClient
from agentzaaheen.core.notify import SITE, Alert
from agentzaaheen.core.policy import RunsReport, SkippedRun, SummaryControl
from agentzaaheen.core.policy.board import BOARD_SEATS
from agentzaaheen.core.scheduler import (
    Plan,
    Schedule,
    day_start,
    is_meeting_day,
    local_day,
    meeting_start,
    plan,
    week_start,
    window_start,
)
from agentzaaheen.core.scheduler.briefing import Briefed
from agentzaaheen.core.sdk import SourceError, get_logger, say
from agentzaaheen.core.store import (
    BoardWeek,
    BriefingRow,
    EngagedSwitch,
    ScoutRun,
    StoreError,
    SummaryRow,
    SwitchScope,
    WorkspaceRow,
)
from tools.key_dates import KeyDate, key_lines

CHECK_EVERY_S = 60.0
RETRY_AFTER = timedelta(minutes=15)
KEEP_ALERTS = timedelta(days=3)
MAX_WAITING = 1000  # alerts not yet in the timeline: a database down for days cannot fill the memory
NO_TOPIC = "briefing.no_topic"
UNMAKEABLE = "summary.not_valid"  # a fact broke the summary's own limits (a bug: nothing is guessed)

Clock = Callable[[], datetime]
Agents = Callable[[WorkspaceRow], Awaitable[WorkspaceAgentsOut]]
Runs = Callable[
    [WorkspaceRow, datetime], Awaitable[RunsReport]
]  # runs that did not run or were skipped (F11)
Stops = Callable[[], Awaitable[Sequence[EngagedSwitch]]]  # the stop switches that are on (F11)
Scout = Callable[[WorkspaceRow], Awaitable[ScoutRun | None]]
# The Board's Claude lines for a briefing made at a given time (F10 slice 3a).
ClaudeLines = Callable[[datetime], Awaitable[tuple[str, ...]]]
# The tenant's schedule now: zone, times and meeting day from its settings (white label A3).
ScheduleSource = Callable[[], Awaitable[Schedule]]
# A workspace's emails by class since a time (ADR-045 E3): counts only; None when none was classified.
Inbox = Callable[[WorkspaceRow, datetime], Awaitable[InboxFact | None]]
# The morning email report for a workspace on a day (its zone, and the local midnight starting it): written
# on its board once a day, and returned in counts; None when the workspace has no connected mailbox.
EmailMorning = Callable[[WorkspaceRow, date, ZoneInfo, datetime], Awaitable[InboxFact | None]]

# What the Board did by itself in a workspace since a time (ADR-051); None: off there, or nothing happened.
BoardDigests = Callable[[WorkspaceRow, datetime], Awaitable[BoardDigest | None]]


class AlertLog:
    """The phone alerts the uptime watcher sent, by project, kept in memory since the dashboard started.

    The watcher runs in its own thread, so adding and counting take a lock. Each alert also waits
    here, with its time, until the timeline job takes it (:meth:`take_new`, V1 review item 5).
    """

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self.started_at = clock()
        self._lock = threading.Lock()
        self._seen: list[tuple[datetime, str, bool]] = []
        self._waiting: list[tuple[datetime, Alert]] = []

    def add(self, alerts: Sequence[Alert]) -> None:
        """Remember these alerts at the time now; only a site's count as down or back up."""
        now = self._clock()
        with self._lock:
            self._seen = [seen for seen in self._seen if seen[0] >= now - KEEP_ALERTS]
            self._seen += [(now, a.project_id, a.down) for a in alerts if a.kind == SITE]
            self._waiting = [*self._waiting, *((now, alert) for alert in alerts)][-MAX_WAITING:]

    def take_new(self) -> list[tuple[datetime, Alert]]:
        """The alerts added since the last take, oldest first, each with when it was sent."""
        with self._lock:
            taken, self._waiting = self._waiting, []
        return taken

    def put_back(self, alerts: Sequence[tuple[datetime, Alert]]) -> None:
        """Alerts that could not be recorded yet, to be taken again first next time."""
        with self._lock:
            self._waiting = [*alerts, *self._waiting][-MAX_WAITING:]

    def count(self, project: str, since: datetime) -> AlertsFact:
        """How many went down and came back up for ``project`` since ``since`` (or since counting began)."""
        with self._lock:
            mine = [down for at, seen, down in self._seen if seen == project and at >= since]
        return AlertsFact(
            opened=sum(mine), closed=len(mine) - sum(mine), counted_since=max(since, self.started_at)
        )


class LaptopSummaries:
    """Makes, keeps and sends the summaries and briefings; the dashboard's summary routes read through it."""

    def __init__(  # noqa: PLR0913  # the store, the facts' sources, the phone, the clock and the zone
        self,
        *,
        control: Callable[[], Awaitable[SummaryControl]],
        portfolio: Portfolio,
        directory: WorkspaceDirectory,
        clock: Clock,
        zone: ZoneInfo,
        schedule: ScheduleSource | None = None,
        agents: Agents | None = None,
        runs: Runs | None = None,
        stops: Stops | None = None,
        scout: Scout | None = None,
        claude: ClaudeLines | None = None,
        key_dates: Sequence[KeyDate] = (),
        alerts: AlertLog | None = None,
        watched: frozenset[str] = frozenset(),
        topic: SecretStr | None = None,
        ping: SecretStr | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        check_every_s: float = CHECK_EVERY_S,
        board: bool = False,
        inbox: Inbox | None = None,
        email_report: EmailMorning | None = None,
        board_digest: BoardDigests | None = None,
        backends: Callable[[datetime], Sequence[str]] | None = None,
        switched_off: Callable[[], Awaitable[Sequence[str]]] | None = None,
    ) -> None:
        self._control = control
        self._portfolio = portfolio
        self._directory = directory
        self._clock = clock
        self._schedule_source = schedule
        # Without a source, or until it is first read, the defaults in ``zone`` (the start-up zone).
        self._schedule = Schedule(zone=zone)
        self._agents = agents
        self._runs = runs
        self._stops = stops
        self._scout = scout
        self._claude = claude
        self._key_dates = tuple(key_dates)
        self._alerts = alerts
        self._watched = watched
        self._topic = topic
        self._ping = ping
        self._transport = transport
        self._check_every_s = check_every_s
        self._board = board
        self._inbox = inbox
        self._email_report = email_report  # when given, it makes the inbox counts (and the report)
        self._board_digest = board_digest
        self._switched_off = switched_off  # the lines of the connectors in use an update switched off
        self._backends = backends  # the lines of the hosted backends that changed since a time
        self._gathered: date | None = None
        self._next_try: datetime | None = None
        self._task: asyncio.Task[None] | None = None
        self._log = get_logger("agentzaaheen.summaries")

    # ---- what the routes read

    async def schedule(self) -> Schedule:
        """The schedule now, read from the settings; if they cannot be read, the last one known."""
        if self._schedule_source is not None:
            try:
                self._schedule = await self._schedule_source()
            except StoreError as exc:
                say(self._log, "tenant_settings_unread", code=exc.code.value)
        return self._schedule

    async def today(self) -> date:
        """The owner's date now, in the time zone of the settings."""
        return local_day(self._clock(), (await self.schedule()).zone)

    async def newest(self) -> Mapping[str, SummaryRow]:
        """Each active workspace's newest summary, by its address (a workspace with none is left out)."""
        control, today = await self._control(), await self.today()
        found: dict[str, SummaryRow] = {}
        for workspace in self._directory.all():
            rows = await control.recent(workspace, until=today, days=1)
            if rows:
                found[workspace.slug] = rows[0]
        return found

    async def recent(self, workspace: WorkspaceRow) -> Sequence[SummaryRow]:
        """One workspace's last 7 days, newest first."""
        return await (await self._control()).recent(workspace, until=await self.today(), days=7)

    async def briefings(self) -> Sequence[BriefingRow]:
        """The Board's last 7 briefings, newest first."""
        return await (await self._control()).briefings(until=await self.today(), days=7)

    async def days(self, workspace: WorkspaceRow) -> Sequence[date]:
        """Every day the workspace has a summary for, newest first (for the date picker)."""
        return await (await self._control()).days(workspace)

    async def on_day(self, workspace: WorkspaceRow, day: date) -> SummaryRow | None:
        """The workspace's summary made for ``day``, or ``None`` if none was made that day."""
        return await (await self._control()).on(workspace, day)

    async def board_days(self) -> Sequence[date]:
        """Every day any active workspace has a summary for, newest first."""
        control = await self._control()
        found: set[date] = set()
        for workspace in self._directory.all():
            found.update(await control.days(workspace))
        return sorted(found, reverse=True)

    async def board_on(self, day: date) -> Mapping[str, SummaryRow]:
        """Each active workspace's summary for ``day``, by its address (one with none is left out)."""
        control = await self._control()
        found: dict[str, SummaryRow] = {}
        for workspace in self._directory.all():
            row = await control.on(workspace, day)
            if row is not None:
                found[workspace.slug] = row
        return found

    async def briefing_days(self) -> Sequence[date]:
        """Every day the Board has a briefing for, newest first."""
        return await (await self._control()).briefing_days()

    async def briefing_on(self, day: date) -> BriefingRow | None:
        """The Board's briefing for ``day``, or ``None`` if none was made that day."""
        return await (await self._control()).briefing_on(day)

    async def make_now(self) -> tuple[int, int]:
        """Make today's summaries again for every active workspace (nothing is sent)."""
        now, schedule = self._clock(), await self.schedule()
        day = local_day(now, schedule.zone)
        return await self._make(day, window_start(day, schedule.zone, schedule.gather_at), only_missing=False)

    # ---- the morning job

    async def start(self) -> None:
        """Start checking once a minute (inside the web server's event loop)."""
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop checking (the dashboard is stopping)."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception as exc:  # noqa: BLE001  # a failed check must never end the job
                say(self._log, "briefing_job_failed", kind=type(exc).__name__)
            await asyncio.sleep(self._check_every_s)

    async def tick(self) -> Plan | None:
        """One check: gather today's summaries and send today's briefing, if due (``None``: waiting)."""
        now, schedule = self._clock(), await self.schedule()
        day = local_day(now, schedule.zone)
        if self._next_try is not None and now < self._next_try:
            return None  # a try failed: wait before the next
        self._next_try = None
        control = await self._control()
        briefed = await self._briefed(control, day)
        due = plan(
            now,
            schedule.zone,
            gathered=self._gathered == day,
            briefed=briefed,
            gather_at=schedule.gather_at,
            brief_at=schedule.brief_at,
        )
        if due.gather:
            _made, failed = await self._make(day, due.window_start, only_missing=True)
            if failed:
                self._next_try = now + RETRY_AFTER
                return due
            self._gathered = day
        if due.send:
            await self._send(control, due, briefed)
        return due

    async def _briefed(self, control: SummaryControl, day: date) -> Briefed:
        rows = await control.briefings(until=day, days=1)
        return rows[0].state if rows and rows[0].day == day else "none"

    async def _make(self, day: date, start: datetime, *, only_missing: bool) -> tuple[int, int]:
        control = await self._control()
        made = failed = 0
        for workspace in self._directory.all():
            try:
                if only_missing and await _has_day(control, workspace, day):
                    continue
                previous = await control.before(workspace, day)
                summary = await self._summary(workspace, day, start, previous)
                await control.save(workspace, day, summary.model_dump(mode="json"))
            except (StoreError, ValidationError) as exc:
                code = exc.code.value if isinstance(exc, StoreError) else UNMAKEABLE
                say(self._log, "summary_failed", workspace=workspace.slug, code=code)
                failed += 1
                continue
            made += 1
        say(self._log, "summaries_made", entries=made, failing=failed)
        return made, failed

    async def _summary(
        self, workspace: WorkspaceRow, day: date, start: datetime, previous: SummaryRow | None
    ) -> DailySummary:
        not_read: list[Unread] = []
        agents = await self._agents_fact(workspace, start, not_read)
        scout = await self._scout_fact(workspace, not_read)
        board = await self._board_fact(workspace, day, not_read)
        inbox = await self._inbox_fact(workspace, day, start, not_read)
        alerts = (
            self._alerts.count(workspace.slug, start)
            if self._alerts is not None and workspace.slug in self._watched
            else None
        )
        return summarise(
            workspace.slug,
            workspace.name,
            self._portfolio.project(workspace.slug),
            day=day,
            made_at=self._clock(),
            window_start=start,
            alerts=alerts,
            agents=agents,
            scout=scout,
            board=board,
            not_read=not_read,
            previous=read_summary(previous.facts) if previous is not None else None,
            inbox=inbox,
        )

    async def _inbox_fact(
        self, workspace: WorkspaceRow, day: date, start: datetime, not_read: list[Unread]
    ) -> InboxFact | None:
        """The workspace's emails in counts; never "none" when they could not be read.

        With the morning email report, its counts (since the last report) after it is written once
        today; else the emails by class since the window began.
        """
        if self._email_report is not None:
            zone = self._schedule.zone  # read at the start of this check
            try:
                return await self._email_report(workspace, day, zone, day_start(day, zone))
            except (StoreError, ValidationError) as exc:
                code = exc.code.value if isinstance(exc, StoreError) else UNMAKEABLE
                say(self._log, "email_report_failed", workspace=workspace.slug, code=code)
                not_read.append(Unread(title="Email report", reason=code))
                return None
        if self._inbox is None:
            return None
        try:
            return await self._inbox(workspace, start)
        except StoreError as exc:
            not_read.append(Unread(title="Inbox", reason=exc.code.value))
            return None

    async def _agents_fact(
        self, workspace: WorkspaceRow, start: datetime, not_read: list[Unread]
    ) -> AgentsFact | None:
        if self._agents is None:
            return None
        try:
            seen = await self._agents(workspace)
        except StoreError as exc:
            not_read.append(Unread(title="Agents", reason=exc.code.value))
            return None
        report = RunsReport([], [])
        if self._runs is not None:
            try:
                report = await self._runs(workspace, start)
            except StoreError as exc:  # never "none missed" when it could not be read
                not_read.append(Unread(title="Agent runs", reason=exc.code.value))
        missed, skipped = report.missed, _grouped(report.skipped)
        return AgentsFact(
            agents=len(seen.agents),
            on=sum(1 for agent in seen.agents if agent.enabled),
            workspace_on=seen.enabled,
            spent_minor=seen.spent_minor,
            cap_minor=seen.cap_minor,
            missed=tuple(
                MissedFact(role=m.role_id, reason=m.error_code or m.outcome) for m in missed[:MAX_MISSED]
            ),
            missed_count=len(missed),
            skipped=skipped[:MAX_MISSED],
            skipped_count=len(report.skipped),
        )

    async def _board_fact(
        self, workspace: WorkspaceRow, day: date, not_read: list[Unread]
    ) -> BoardWeekFact | None:
        """Mondays: the board's week in counts, and the Board Secretary's minutes written once."""
        schedule = self._schedule  # read at the start of this check
        if not self._board or not is_meeting_day(day, schedule.meeting_day):
            return None
        control = await self._control()
        since = week_start(day, schedule.zone, schedule.gather_at)
        try:
            fact = board_week_fact(await control.board_week(workspace, since, self._clock()), since)
            await control.write_minutes(
                workspace, minutes_text(workspace.name, fact, day), since=meeting_start(day, schedule.zone)
            )
        except StoreError as exc:  # never "a quiet week" when it could not be read
            say(self._log, "board_minutes_failed", workspace=workspace.slug, code=exc.code.value)
            not_read.append(Unread(title="Message board", reason=exc.code.value))
            return None
        return fact.model_copy(update={"minutes": True})

    async def _scout_fact(self, workspace: WorkspaceRow, not_read: list[Unread]) -> ScoutFact | None:
        if self._scout is None:
            return None
        try:
            run = await self._scout(workspace)
        except StoreError as exc:
            not_read.append(Unread(title="Scout", reason=exc.code.value))
            return None
        if run is None:
            return None
        if run.state != "done":
            return ScoutFact(state=run.state, at=run.finished_at or run.started_at, reason=run.reason)
        try:
            report = ScoutReport.model_validate(run.result)
        except ValidationError:
            not_read.append(Unread(title="Scout", reason="scout.unreadable"))
            return None
        recommended = tuple(advice.role_id for advice in report.roles if advice.recommend)
        return ScoutFact(state="done", at=run.finished_at or run.started_at, recommended=recommended[:40])

    async def _switched_off_lines(self) -> tuple[str, ...]:
        """Every connector in use that an update switched off; if they cannot be read, that is said."""
        if self._switched_off is None:
            return ()
        try:
            return tuple(await self._switched_off())
        except StoreError as exc:
            return (f"Whether an update switched a connector off could not be read ({exc.code.value}).",)

    async def _stop_lines(self) -> tuple[str, ...]:
        """Every stop switch that is on, by name; if they cannot be read, the briefing says so."""
        if self._stops is None:
            return ()
        try:
            engaged = await self._stops()
        except StoreError as exc:
            return (f"Stop switches could not be read ({exc.code.value}).",)
        names = {str(w.workspace_id): w.name for w in self._directory.all()}
        facts = [
            StopFact(
                scope=s.scope.value,
                name=names.get(s.ref) if s.scope is SwitchScope.PROJECT else None,
                since=s.since,
            )
            for s in engaged
        ]
        return stop_lines(facts, self._schedule.zone)

    @staticmethod
    async def _last_briefed(control: SummaryControl, due: Plan) -> datetime:
        """When the last briefing that reached the owner was made: one that never arrived is covered again.

        Reached: sent, or kept on the dashboard for want of a phone topic.
        """
        rows = await control.briefings(until=due.day - timedelta(days=1), days=7)
        reached = [r.made_at for r in rows if r.state == "sent" or r.reason == NO_TOPIC]
        return reached[0] if reached else rows[-1].made_at if rows else due.window_start

    async def _board_lines(self, control: SummaryControl, due: Plan) -> dict[str, str]:
        """What the Board decided since the last briefing, in words, by project address.

        Left out: the Board is off there, or did nothing.
        """
        if self._board_digest is None:
            return {}
        since = await self._last_briefed(control, due)
        said: dict[str, str] = {}
        for workspace in self._directory.all():
            try:
                digest = await self._board_digest(workspace, since)
            except StoreError as exc:  # never "nothing happened" when it could not be read
                said[workspace.slug] = f"could not be read ({exc.code.value})."
                continue
            if digest is not None:
                said[workspace.slug] = digest_text(digest, last="briefing")
        return said

    async def _claude_lines(self) -> tuple[str, ...]:
        """The Board's Claude lines; if they cannot be read, the briefing says so (never left out)."""
        if self._claude is None:
            return ()
        try:
            return await self._claude(self._clock())
        except StoreError as exc:
            return (f"Claude runs could not be read ({exc.code.value}); see the dashboard.",)

    async def _send(self, control: SummaryControl, due: Plan, briefed: Briefed) -> None:
        if briefed == "none":
            summaries = []
            for workspace in self._directory.all():
                rows = await control.recent(workspace, until=due.day, days=1)
                found = read_summary(rows[0].facts) if rows and rows[0].day == due.day else None
                if found is not None:
                    summaries.append(found)
            title, lines = briefing(
                summaries,
                day=due.day,
                local_time=due.local_time,
                late=due.late,
                keys=key_lines(self._key_dates, due.day),
                claude=await self._claude_lines(),
                stops=(*await self._stop_lines(), *await self._switched_off_lines()),
                board=await self._board_lines(control, due),
                backends=()
                if self._backends is None
                else self._backends(await self._last_briefed(control, due)),
            )
            await control.open_briefing(due.day, title=title, message="\n".join(lines))
        saved = (await control.briefings(until=due.day, days=1))[0]
        if self._topic is None:
            if saved.reason != NO_TOPIC:
                await control.briefing_not_sent(due.day, NO_TOPIC)
            self._next_try = _next_day(self._clock(), self._schedule.zone)  # nothing can send it today
            return
        try:
            async with PushClient(self._topic, transport=self._transport) as pusher:
                try:
                    await pusher.send_lines(saved.title, saved.message.split("\n"))
                except NetError as exc:
                    if exc.net_code is not NetErrorCode.BLOCKED:
                        raise
                    # Refused before it left, for something in it: trying it again all day would never help.
                    say(self._log, "briefing_refused", code=exc.reason_code)
                    await pusher.send_lines("Agent Zaaheen briefing", short_briefing(saved.title))
        except SourceError as exc:
            await control.briefing_not_sent(due.day, exc.reason_code)
            self._next_try = self._clock() + RETRY_AFTER
            return
        await control.briefing_sent(due.day)
        await self._heartbeat()

    async def _heartbeat(self) -> None:
        """Tell Healthchecks today's briefing went out; a failure is logged once and left to its alert."""
        if self._ping is None:
            return
        try:
            async with HeartbeatClient(self._ping, transport=self._transport) as beat:
                await beat.ping("briefing")
        except SourceError:
            return  # the client said why; never retried: a missing ping makes Healthchecks alert the phone


def board_week_fact(week: BoardWeek, since: datetime) -> BoardWeekFact:
    """The board's week as a summary fact: heads' and the Project Lead's reports named, others counted."""
    heads = tuple(
        HeadNote(role=role, notes=n)
        for role, n in sorted(week.board_notes.items())
        if role in BOARD_SEATS and n
    )
    return BoardWeekFact(
        since=since,
        messages=week.messages,
        conversations=week.conversations,
        started=week.started,
        waiting=week.waiting,
        full=week.full,
        customer_side=week.customer_side,
        chairman=week.chairman,
        heads=heads,
    )


def _grouped(skipped: Sequence[SkippedRun]) -> tuple[SkippedFact, ...]:
    """Skipped runs counted by role and reason, in the order each first happened."""
    counts: dict[tuple[str | None, str], int] = {}
    for run in skipped:
        counts[run.role_id, run.reason] = counts.get((run.role_id, run.reason), 0) + 1
    return tuple(SkippedFact(role=role, reason=reason, count=n) for (role, reason), n in counts.items())


async def _has_day(control: SummaryControl, workspace: WorkspaceRow, day: date) -> bool:
    rows = await control.recent(workspace, until=day, days=1)
    return bool(rows) and rows[0].day == day


def _next_day(now: datetime, zone: ZoneInfo) -> datetime:
    """Midnight starting the Chairman's next day."""
    local = now.astimezone(zone)
    return datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), tzinfo=zone)
