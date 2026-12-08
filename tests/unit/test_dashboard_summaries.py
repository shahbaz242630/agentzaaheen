"""The morning job's harder paths, with an in-memory store (F17 slice 6).

The happy path runs against a real Postgres in ``tests/integration``. Here:
what the summary says when the agents or the scout cannot be read, each state
the scout can be in, a save that fails (tried again later, never guessed), and
a check that crashes (the job carries on).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from pydantic import SecretStr

from agentzaaheen.core.api import SamplePortfolio
from agentzaaheen.core.api.agents import AgentOut, WorkspaceAgentsOut
from agentzaaheen.core.api.summary import (
    AgentsFact,
    InboxFact,
    MissedFact,
    ScoutFact,
    SkippedFact,
    read_summary,
)
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.notify import Alert
from agentzaaheen.core.policy import RunsReport, SkippedRun, SummaryControl
from agentzaaheen.core.scheduler import Schedule
from agentzaaheen.core.store import (
    BriefingRow,
    EngagedSwitch,
    MissedRun,
    ScoutRun,
    StoreError,
    StoreErrorCode,
    SummaryRow,
    SwitchScope,
    WorkspaceRow,
)
from tools.dashboard import _briefing_ping
from tools.dashboard_summaries import AlertLog, LaptopSummaries

DUBAI = ZoneInfo("Asia/Dubai")
NOW = datetime(2026, 10, 25, 1, 0, tzinfo=UTC)  # 05:00 in Dubai
EVA = WorkspaceRow(uuid4(), "eva", "Eva")
REPORT = {
    "summary": "An app.",
    "roles": [
        {"role_id": "monitoring", "title": "Monitoring", "recommend": True, "reason": "It runs.",
         "files": [], "removed_files": 0, "downgraded": False},
        {"role_id": "sales", "title": "Sales", "recommend": False, "reason": "No shop.",
         "files": [], "removed_files": 0, "downgraded": False},
    ],
    "not_reviewed": [], "suggested_providers": [], "notes": [],
}  # fmt: skip


class Store:
    """An in-memory stand-in for ``SummaryControl``; ``fail_save`` makes saving fail."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, date], SummaryRow] = {}
        self.fail_save = False
        self.calls = 0

    async def save(self, workspace: WorkspaceRow, day: date, facts: dict[str, Any]) -> None:
        self.calls += 1
        if self.fail_save:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        self.rows[(workspace.slug, day)] = SummaryRow(day, NOW, facts)

    async def recent(self, workspace: WorkspaceRow, *, until: date, days: int = 7) -> list[SummaryRow]:
        mine = sorted((r for (s, d), r in self.rows.items() if s == workspace.slug and d <= until),
                      key=lambda r: r.day, reverse=True)  # fmt: skip
        return mine[:days]

    async def before(self, workspace: WorkspaceRow, day: date) -> SummaryRow | None:
        found = await self.recent(workspace, until=day - timedelta(days=1), days=1)
        return found[0] if found else None

    async def briefings(self, *, until: date, days: int = 7) -> list[BriefingRow]:
        return []


def job(store: Store, **more: Any) -> LaptopSummaries:  # the job's optional parts
    async def opened() -> SummaryControl:
        return store  # type: ignore[return-value]

    return LaptopSummaries(
        control=opened,
        portfolio=SamplePortfolio(NOW),
        directory=WorkspaceDirectory([EVA]),
        clock=lambda: NOW,
        zone=DUBAI,
        **more,
    )


def made(store: Store) -> Any:  # the saved summary, read back
    summary = read_summary(store.rows[("eva", NOW.date())].facts)
    assert summary is not None
    return summary


def run_(store: Store, **more: Any) -> Any:
    asyncio.run(job(store, **more).make_now())
    return made(store)


def test_agents_and_scout_that_cannot_be_read_are_listed_first() -> None:
    async def down(_w: WorkspaceRow) -> Any:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    summary = run_(Store(), agents=down, scout=down)
    assert [(u.title, u.reason) for u in summary.unread][-2:] == [
        ("Agents", "store.unavailable"), ("Scout", "store.unavailable"),
    ]  # fmt: skip
    assert (summary.agents, summary.scout) == (None, None)


def test_agents_are_counted() -> None:
    agent = AgentOut(id=uuid4(), role_id="monitoring", title="Monitoring", enabled=True, model="local-gemma",
                     cap_minor=500, spent_minor=40, newer_version=False)  # fmt: skip

    async def view(_w: WorkspaceRow) -> WorkspaceAgentsOut:
        return WorkspaceAgentsOut(enabled=True, cap_minor=900, spent_minor=40, agents=(agent,), switches=True)

    assert run_(Store(), agents=view).agents == AgentsFact(
        agents=1, on=1, workspace_on=True, spent_minor=40, cap_minor=900
    )


def scout_run(state: str, result: dict[str, Any] | None = None, reason: str | None = None) -> ScoutRun:
    return ScoutRun(
        run_id=uuid4(),
        repo="owner/eva",
        branch="main",
        model="local-gemma",
        state=state,  # type: ignore[arg-type]
        stage="finished",
        started_by="user:chairman",
        started_at=NOW - timedelta(hours=1),
        finished_at=None if state == "running" else NOW,
        reason=reason,
        result=result,
    )


def test_each_scout_state_is_said() -> None:
    def latest(found: ScoutRun | None) -> Any:
        async def read(_w: WorkspaceRow) -> ScoutRun | None:
            return found

        return read

    assert run_(Store(), scout=latest(None)).scout is None
    running = run_(Store(), scout=latest(scout_run("running")))
    assert running.scout == ScoutFact(state="running", at=NOW - timedelta(hours=1))
    failed = run_(Store(), scout=latest(scout_run("failed", reason="scout.not_json")))
    assert (failed.scout.state, failed.scout.reason) == ("failed", "scout.not_json")
    done = run_(Store(), scout=latest(scout_run("done", REPORT)))
    assert done.scout.recommended == ("monitoring",)
    broken = run_(Store(), scout=latest(scout_run("done", {"summary": 3})))
    assert broken.scout is None
    assert ("Scout", "scout.unreadable") in [(u.title, u.reason) for u in broken.unread]


def test_a_save_that_fails_is_tried_again_after_a_wait() -> None:
    store = Store()
    store.fail_save = True
    summaries = job(store)
    assert asyncio.run(summaries.tick()) is not None
    assert store.calls == 1
    assert asyncio.run(summaries.tick()) is None  # waiting before the next try
    assert store.calls == 1
    assert store.rows == {}


def test_only_watched_projects_count_alerts() -> None:
    log = AlertLog(lambda: NOW - timedelta(hours=2))
    log.add([Alert("eva", True, "t", "m", "high"), Alert("eva", False, "t", "m", "default")])
    assert run_(Store(), alerts=log, watched=frozenset({"eva"})).alerts.closed == 1
    assert run_(Store(), alerts=log).alerts is None


def test_a_check_that_crashes_does_not_end_the_job() -> None:
    async def body() -> int:
        crashes = 0

        async def broken() -> SummaryControl:
            nonlocal crashes
            crashes += 1
            raise RuntimeError("boom")

        summaries = LaptopSummaries(control=broken, portfolio=SamplePortfolio(NOW),
                                    directory=WorkspaceDirectory([EVA]), clock=lambda: NOW, zone=DUBAI,
                                    check_every_s=0.01)  # fmt: skip
        await summaries.close()  # closing before starting is fine
        await summaries.start()
        for _ in range(500):  # until the second check ran (at most 5 s: a slow CI runner needs over 0.1 s)
            if crashes >= 2:
                break
            await asyncio.sleep(0.01)
        await summaries.close()
        return crashes

    assert asyncio.run(body()) >= 2  # it kept checking after the first crash


PING = "https://hc-ping.com/0f3c6a1e-5b7d-4c2a-9e8f-1a2b3c4d5e6f"  # made up
TOPIC = SecretStr("abcdefghijklmnop" + "qrstuvwx")


def test_the_briefing_ping_address_is_checked_at_start(capsys: pytest.CaptureFixture[str]) -> None:
    env = {"PING": PING, "ODD": "https://evil.example/x", "BLANK": " "}
    assert _briefing_ping(env, None, TOPIC) is None  # not asked for: nothing said
    found = _briefing_ping(env, "PING", TOPIC)
    assert found is not None
    assert found.get_secret_value() == PING
    assert capsys.readouterr().out == ""
    assert _briefing_ping(env, "BLANK", TOPIC) is None
    assert "BLANK is not set" in capsys.readouterr().out
    assert _briefing_ping(env, "ODD", TOPIC) is None
    said = capsys.readouterr().out
    assert "ODD is not a Healthchecks ping address" in said
    assert "evil" not in said  # the value is never shown
    assert _briefing_ping(env, "PING", None) is not None
    assert "Healthchecks will alert every morning" in capsys.readouterr().out


# ---- F11: runs that did not run, runs skipped, and stop switches


def _view_one() -> Any:
    agent = AgentOut(id=uuid4(), role_id="monitoring", title="Monitoring", enabled=True, model="local-gemma",
                     cap_minor=500, spent_minor=0, newer_version=False)  # fmt: skip

    async def view(_w: WorkspaceRow) -> WorkspaceAgentsOut:
        return WorkspaceAgentsOut(enabled=True, cap_minor=900, spent_minor=0, agents=(agent,), switches=True)

    return view


def test_missed_and_skipped_runs_reach_the_summary_skips_counted_by_role_and_reason() -> None:
    since: list[datetime] = []

    async def runs(_w: WorkspaceRow, start: datetime) -> RunsReport:
        since.append(start)
        missed = [MissedRun(uuid4(), "monitoring", "could_not_run", "run.interrupted", NOW)]
        skipped = [SkippedRun("monitoring", "run.agent_paused")] * 3 + [SkippedRun(None, "run.stop_all")]
        return RunsReport(missed, skipped)

    agents = run_(Store(), agents=_view_one(), runs=runs).agents
    assert agents.missed == (MissedFact(role="monitoring", reason="run.interrupted"),)
    assert agents.missed_count == 1
    assert agents.skipped == (
        SkippedFact(role="monitoring", reason="run.agent_paused", count=3),
        SkippedFact(role=None, reason="run.stop_all", count=1),
    )
    assert agents.skipped_count == 4
    assert since == [NOW - timedelta(days=1)]  # the summary's own window: 05:00 to 05:00


def test_runs_that_cannot_be_read_are_listed_never_taken_as_none_missed() -> None:
    async def down(_w: WorkspaceRow, _s: datetime) -> RunsReport:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    summary = run_(Store(), agents=_view_one(), runs=down)
    assert ("Agent runs", "store.unavailable") in [(u.title, u.reason) for u in summary.unread]


def test_stop_switches_are_named_by_project_and_a_failed_read_is_said() -> None:
    async def on() -> list[EngagedSwitch]:
        return [EngagedSwitch(SwitchScope.PROJECT, str(EVA.workspace_id), NOW)]

    async def down() -> list[EngagedSwitch]:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    assert asyncio.run(job(Store(), stops=on)._stop_lines()) == (
        "Stop switch ON: Eva stopped since 25 Oct 05:00.",
    )
    assert asyncio.run(job(Store(), stops=down)._stop_lines()) == (
        "Stop switches could not be read (store.unavailable).",
    )
    assert asyncio.run(job(Store())._stop_lines()) == ()


# ---- the schedule comes from the tenant's settings (white label A3)


def settings_source(*schedules: Schedule | StoreError) -> Any:
    """A settings source that answers each schedule (or failure) in turn, then the last one again."""
    answers = list(schedules)

    async def now() -> Schedule:
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, StoreError):
            raise answer
        return answer

    return now


def test_without_saved_settings_the_job_keeps_todays_times() -> None:
    due = asyncio.run(job(Store(), schedule=settings_source(Schedule())).tick())  # 05:00 in Dubai
    assert due is not None
    assert (due.day, due.gather, due.send, due.local_time) == (NOW.date(), True, False, "05:00")


def test_the_job_gathers_at_the_saved_time_not_at_five() -> None:
    store = Store()
    later = Schedule(zone=DUBAI, gather_at=time(6, 0), brief_at=time(8, 0))
    due = asyncio.run(job(store, schedule=settings_source(later)).tick())
    assert due is not None
    assert (due.gather, due.send) == (False, False)  # 05:00 in Dubai is before the saved 06:00
    assert store.rows == {}


def test_the_job_works_in_the_saved_time_zone() -> None:
    store = Store()
    # 01:00 UTC on 25 Oct is 21:00 on 24 Oct in New York: that day's summaries are due there.
    new_york = Schedule(zone=ZoneInfo("America/New_York"), gather_at=time(5), brief_at=time(23))
    summaries = job(store, schedule=settings_source(new_york))
    due = asyncio.run(summaries.tick())
    assert due is not None
    assert (due.day, due.gather, due.send, due.local_time) == (date(2026, 10, 24), True, False, "21:00")
    assert ("eva", date(2026, 10, 24)) in store.rows


def test_settings_that_cannot_be_read_keep_the_last_schedule_known() -> None:
    later = Schedule(zone=DUBAI, gather_at=time(6, 0), brief_at=time(8, 0))
    down = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    summaries = job(Store(), schedule=settings_source(later, down))
    assert asyncio.run(summaries.schedule()) == later
    assert asyncio.run(summaries.schedule()) == later  # the read failed: the last one known is kept
    never = job(Store(), schedule=settings_source(down))
    assert asyncio.run(never.schedule()) == Schedule(zone=DUBAI)  # never read: the start-up zone's defaults


# ---- a connected mailbox's emails by class (ADR-045 E3) -------------------------------------------------


def test_the_inbox_counts_reach_the_summary_and_a_failed_read_is_listed() -> None:
    seen: list[datetime] = []

    async def counts(_w: WorkspaceRow, since: datetime) -> InboxFact | None:
        seen.append(since)
        return InboxFact(severe=1, high=2, other=3)

    async def down(_w: WorkspaceRow, _since: datetime) -> InboxFact | None:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    summary = run_(Store(), inbox=counts)
    assert summary.inbox == InboxFact(severe=1, high=2, other=3)
    assert seen == [summary.window_start]
    failed = run_(Store(), inbox=down)
    assert failed.inbox is None
    assert ("Inbox", "store.unavailable") in [(u.title, u.reason) for u in failed.unread]
    assert run_(Store()).inbox is None  # no mailbox wiring: no inbox line


# ---- the morning email report (8 Dec 2026) ---------------------------------------------------------------


def test_the_morning_email_report_makes_the_inbox_counts_for_the_day_from_local_midnight() -> None:
    asked: list[tuple[str, date, ZoneInfo, datetime]] = []
    reported = InboxFact(severe=1, high=0, other=2, drafts=1, new=3, waiting=1)

    async def report(w: WorkspaceRow, day: date, zone: ZoneInfo, start: datetime) -> InboxFact | None:
        asked.append((w.slug, day, zone, start))
        return reported

    async def old_counts(_w: WorkspaceRow, _since: datetime) -> InboxFact | None:
        raise AssertionError("the report's counts are used, not the old ones")

    summary = run_(Store(), email_report=report, inbox=old_counts)
    assert summary.inbox == reported
    # 8 Dec... here 25 Oct: midnight in Dubai is 20:00 UTC the day before
    assert asked == [("eva", NOW.date(), DUBAI, datetime(2026, 10, 24, 20, 0, tzinfo=UTC))]


def test_an_email_report_that_fails_is_listed_never_a_quiet_inbox() -> None:
    async def down(_w: WorkspaceRow, _d: date, _z: ZoneInfo, _s: datetime) -> InboxFact | None:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    async def none(_w: WorkspaceRow, _d: date, _z: ZoneInfo, _s: datetime) -> InboxFact | None:
        return None

    failed = run_(Store(), email_report=down)
    assert failed.inbox is None
    assert ("Email report", "store.unavailable") in [(u.title, u.reason) for u in failed.unread]
    assert run_(Store(), email_report=none).inbox is None  # no connected mailbox: no inbox line
