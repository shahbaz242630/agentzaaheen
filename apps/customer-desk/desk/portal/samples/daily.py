"""Daily summaries, the timeline and the morning briefings of the samples, for any of the last days.

Worked out from the story at 05:00 of that day, in the words the platform's own code uses.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any

from desk.portal.samples import views
from desk.portal.samples.shapes import metric
from desk.portal.samples.story import Clockwork, Story

type Json = dict[str, Any]

HEALTH_WORDS = {
    "ok": "All fine", "warn": "Needs a look", "alert": "Needs you now", "unknown": "Health unknown",
}  # fmt: skip
SHOWN = 7  # days in full on a project's own page, and briefings on Home
WINDOW = timedelta(hours=24)


def _changes(story: Story, days: int) -> list[Json]:
    found = []
    for card in story.about.cards:
        for one in card.numbers:
            before, after = story.number(one, days + 1), story.number(one, days)
            if before != after:
                found.append({
                    "title": card.title, "label": one.label, "before": views.value_of(one, before),
                    "after": views.value_of(one, after),
                })  # fmt: skip
    return found


def facts(story: Story, day: date) -> Json:
    """One day's summary (``DailySummary``)."""
    at = story.clock.made_at(day)
    since, days = at - WINDOW, max(0, (story.clock.day(story.now) - day).days)
    flags = story.flags(at)
    sources = [
        {
            "card": card.key, "title": card.title,
            "metrics": [
                metric(n.label, views.value_of(n, story.number(n, days)), n.detail)
                for n in card.numbers
            ],
            "flagged": [
                {"text": f.text, "tone": f.tone, "at": story.at(f.since).isoformat()}
                for c, f in flags if c is card
            ],
        }
        for card in story.about.cards
    ]  # fmt: skip
    sources.append({
        "card": "uptime", "title": "Uptime", "metrics": views.uptime(story, at), "flagged": [],
    })  # fmt: skip
    outages = story.outages(since, at)
    ran = [task for task in story.tasks if since < task.finished <= at]
    missed = [{"role": t.role, "reason": t.code} for t in ran if t.failed]
    advised = [a.role for a in story.about.scout.advice if a.yes]
    scouted = story.at(story.about.scout.at, 14)
    on = sum(1 for agent in story.about.agents if agent.on)
    weekly = views.week_on_board(story, at) if at == story.clock.last_meeting(story.opened) else None
    return {
        "version": 1, "workspace": story.about.id, "name": story.about.name, "day": day.isoformat(),
        "made_at": at.isoformat(), "window_start": since.isoformat(), "health": story.health(at),
        "unread": [], "sources": sources, "sample_left_out": [], "changes": _changes(story, days),
        "compared_with": (day - timedelta(days=1)).isoformat(),
        "alerts": {"opened": len(outages), "closed": len(outages), "counted_since": since.isoformat()},
        "agents": {
            "agents": len(story.about.agents), "on": on, "workspace_on": True,
            "spent_minor": story.spent_in_all(at), "cap_minor": story.about.cap,
            "missed": missed, "missed_count": len(missed), "skipped": [], "skipped_count": 0,
        },
        "scout": None if scouted > at else {
            "state": "done", "at": scouted.isoformat(),
            "recommended": [story.agent[role].title for role in advised if role in story.agent],
            "reason": None,
        },
        "board": weekly, "inbox": None,
    }  # fmt: skip


def line_of(summary: Json) -> str:
    """A summary in one line, as the platform words it."""
    parts = [HEALTH_WORDS[summary["health"]]]
    if flagged := sum(len(source["flagged"]) for source in summary["sources"]):
        parts.append(views.plural(flagged, "thing to look at", "things to look at"))
    alerts, agents, week = summary["alerts"], summary["agents"], summary["board"]
    if alerts["opened"]:
        parts.append(f"{views.plural(alerts['opened'], 'alert')}, {alerts['closed']} back up")
    if summary["changes"]:
        parts.append(views.plural(len(summary["changes"]), "number changed", "numbers changed"))
    parts.append(f"{agents['on']} of {views.plural(agents['agents'], 'agent')} on")
    if agents["missed_count"]:
        named = "; ".join(
            f"{one['role']}: {one['reason'].removeprefix('run.').replace('_', ' ')}"
            for one in agents["missed"][:3]
        )
        parts.append(f"{views.plural(agents['missed_count'], 'agent run')} did not run ({named})")
    if summary["scout"] is not None:
        parts.append(f"scout recommends {views.plural(len(summary['scout']['recommended']), 'role')}")
    if week is not None:
        parts.append(
            f"board this week: {views.plural(week['messages'], 'message')} "
            f"in {views.plural(week['conversations'], 'conversation')}"
        )
    return "; ".join(parts) + "."


def _shown(story: Story, day: date) -> Json:
    summary = facts(story, day)
    return {
        "day": day.isoformat(),
        "made_at": summary["made_at"],
        "line": line_of(summary),
        "summary": summary,
    }


def summaries(story: Story) -> Json:
    """A project's newest summaries."""
    return {
        "connected": True,
        "days": [_shown(story, day) for day in story.clock.summary_days(story.now)[:SHOWN]],
    }


def days(clock: Clockwork, now: datetime) -> Json:
    """The days the date picker offers."""
    found = [day.isoformat() for day in clock.summary_days(now)]
    return {"connected": True, "today": clock.day(now).isoformat(), "days": found}


def summary_on(story: Story, day: date) -> Json:
    """One chosen day."""
    known = day in story.clock.summary_days(story.now)
    return {"connected": True, "day": day.isoformat(), "summary": _shown(story, day) if known else None}


def line(story: Story, day: date) -> Json | None:
    """One project's line on Home for one day (``SummaryLine``)."""
    if day not in story.clock.summary_days(story.now):
        return None
    summary = facts(story, day)
    return {
        "day": day.isoformat(), "made_at": summary["made_at"], "health": summary["health"],
        "line": line_of(summary),
    }  # fmt: skip


def activity(story: Story, day: date) -> list[Json]:
    """What went down, came back or changed colour that day, the oldest first."""
    found = []
    for page, start, end in story.outages(story.now - timedelta(days=40), story.now):
        minutes = int((end - start).total_seconds() // 60)
        found.append((start, "site.down", "up", "down", f"{page} stopped answering."))
        found.append((end, "site.up", "down", "up", f"{page} answers again after {minutes} minutes."))
    for at, before, after, why in story.health_changes():
        words = {"ok": "All good", "warn": "Needs a look", "alert": "Urgent"}
        found.append((at, "health.changed", before, after, f"Health is now {words[after]}. {why}"))
    return [
        {"at": at.isoformat(), "kind": kind, "from_state": before, "to_state": after, "line": told}
        for at, kind, before, after, told in sorted(found) if story.clock.day(at) == day
    ]  # fmt: skip


def briefing(
    lines: Sequence[tuple[str, Json, tuple[int, int]]], day: date, now: datetime, clock: Clockwork
) -> Json:
    """The Board's message of one day. ``lines``: each project's name, its line, what the Board did."""
    order = {"alert": 0, "warn": 1, "unknown": 2, "ok": 3}
    look = sum(1 for _, one, _ in lines if one["health"] in {"warn", "alert"})
    told = [f"{views.plural(len(lines), 'project')}; {look} {'needs' if look == 1 else 'need'} a look."]
    for name, one, (accepted, back) in sorted(lines, key=lambda item: order[item[1]["health"]]):
        told.append(f"{name}: {one['line']}")
        if accepted or back:
            did = [f"{accepted} accepted"] if accepted else []
            did += [f"{back} sent back for a better try"] if back else []
            told.append(f"{name}, Board approvals: {', '.join(did)}.")
    told.append("Details on the dashboard.")
    sent = now >= clock.sent_at(day)
    return {
        "day": day.isoformat(), "made_at": clock.made_at(day).isoformat(),
        "title": f"Agent Zaaheen briefing, {day:%a} {day.day} {day:%b}", "message": "\n".join(told),
        "state": "sent" if sent else "waiting", "sent_at": clock.sent_at(day).isoformat() if sent else None,
        "reason": None,
    }  # fmt: skip
