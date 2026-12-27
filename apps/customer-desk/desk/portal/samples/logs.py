"""The samples' log lines in plain English: what happened, why, and what comes next.

Written from the same story as every other page, with the platform's own event names, so a line, the task
it is about and the Board's decision always agree.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from desk.portal.samples.daily import line
from desk.portal.samples.story import NOTHING_NEW, Clockwork, Result, Story, Task

type Json = dict[str, Any]

RANK = {"info": 0, "warning": 1, "error": 2}


def written(  # noqa: PLR0913  # one field each
    at: datetime, event: str, component: str, what: str, why: str, *, then: str | None = None,
    level: str = "info", trace: str | None = None, fields: Json | None = None,
) -> Json:  # fmt: skip
    """One line (``LogLine``)."""
    return {
        "timestamp": at.isoformat(), "level": level, "event": event, "component": component, "what": what,
        "why": why, "next": then, "trace_id": trace, "fields": fields or {},
    }  # fmt: skip


def _trace(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def _task(story: Story, task: Task) -> Iterator[Json]:
    agent, slug, trace = story.agent[task.role], story.about.id, _trace(task.id)
    name, about = f"The {agent.title} agent of {story.about.name}", {"project": slug, "agent": agent.title}
    yield written(
        task.started, "agent_run_started", "agent runner", f"{name} started: {task.words}",
        "Its time had come or it was asked, it is switched on, and it is inside its monthly limit.",
        trace=trace, fields=about,
    )  # fmt: skip
    taught = [
        one for one in story.about.lessons
        if one.role == task.role and (known := story.lesson(one))[0] == "active" and known[2] is not None
        and known[2] <= task.started
    ]  # fmt: skip
    if taught:
        yield written(
            task.started + timedelta(seconds=2), "lessons_given", "lessons",
            f"{name} read {len(taught)} lesson{'s' if len(taught) > 1 else ''} before it began.",
            "Lessons the owner accepted go in as advice. They never change what an agent may do.",
            trace=trace, fields={**about, "lessons": len(taught)},
        )  # fmt: skip
    if task.failed:
        yield written(
            task.finished, "agent_run_ended", "agent runner", f"{name} could not finish its task.",
            "The task was too big for one run, so it was stopped at its time limit.",
            then="Give it the task again, in smaller parts.", level="warning", trace=trace, fields=about,
        )  # fmt: skip
        return
    minutes = int((task.finished - task.started).total_seconds() // 60)
    what = "found nothing new" if task.code == NOTHING_NEW else f"handed in “{task.answers[0].title}”"
    yield written(
        task.finished, "agent_run_ended", "agent runner", f"{name} {what}.",
        "Code checked the answer first: the right shape, and every source it names was really read.",
        trace=trace, fields={**about, "minutes": minutes, "cost_usd": f"{agent.cost / 1000:.3f}"},
    )  # fmt: skip


def _decided(story: Story, result: Result) -> Iterator[Json]:
    slug, name, trace = story.about.id, story.about.name, _trace(result.run)
    about = {"project": slug, "result": result.name}
    for n, one in enumerate(reversed(result.earlier), 1):
        yield written(
            one.decided_at, "board_sent_back", "Board",
            f"The Board sent “{result.name}” of {name} back for fixes, {n} of 2.",
            " ".join(one.review.points),
            then="The agent does it again with these points. After two tries a person decides.",
            trace=trace, fields=about,
        )  # fmt: skip
    if result.decision == "board" and result.decided_at is not None:
        yield written(
            result.decided_at, "board_accepted", "Board",
            f"The Board accepted “{result.name}” of {name} itself.",
            "The reviewer said ready with no points, and every check passed.",
            then="Nothing to do.", trace=trace, fields=about,
        )  # fmt: skip
    elif result.decision is None:
        yield written(
            result.at, "chain_reviewed", "Board",
            f"The Board looked at “{result.name}” of {name} and left the decision to the owner.",
            " ".join(result.review.points) or result.review.summary,
            then="Accept it or set it aside on the Proposals tab.", trace=trace, fields=about,
        )  # fmt: skip
    elif result.decided_at is not None:
        did = "accepted" if result.decision == "accepted" else "set aside"
        yield written(
            result.decided_at, "chain_result_decided", "Board", f"The owner {did} “{result.name}” of {name}.",
            "Only a person decides what the Board leaves open. Deciding sends nothing anywhere.",
            trace=trace, fields=about,
        )  # fmt: skip


def _proposals(story: Story) -> Iterator[Json]:
    for one in story.about.proposals:
        state, made, ended = story.proposal(one)
        agent = story.agent[one.role].title
        trace = _trace(story.id("proposal", one.key))
        about = {"project": story.about.id, "agent": agent, "proposal": one.tool}
        yield written(
            made, "tool_call_proposed", "gate", f"The {agent} agent proposed: {one.tool}, on {one.server}.",
            "It would change something outside, so it became a proposal. Nothing was sent.",
            then="Approve or reject it on the Proposals tab.", trace=trace, fields=about,
        )  # fmt: skip
        if one.held:
            yield written(
                made, "agent_findings_leak_checked", "gate", f"A proposal of the {agent} agent is held.",
                "The check found a customer's details in it. A held proposal can never be sent.",
                then="Reject it on the Proposals tab.", level="warning", trace=trace, fields=about,
            )  # fmt: skip
        if ended is None:
            continue
        if state == "failed":
            yield written(
                ended, "proposal_send_failed", "gate", f"An approved proposal ({one.tool}) was not sent.",
                "The other side's daily limit was reached. Nothing left Agent Zaaheen.",
                then="Propose it again on the Proposals tab.", level="warning", trace=trace, fields=about,
            )  # fmt: skip
        else:
            sent = state == "sent"
            did = "sent once, as shown" if sent else "rejected"
            yield written(
                ended, "proposal_sent" if sent else "proposal_decided", "gate",
                f"The proposal “{one.tool}” was {did}.",
                "The owner said yes to exactly this." if sent else "The owner said no. Nothing was sent.",
                trace=trace, fields=about,
            )  # fmt: skip


def _checks(story: Story) -> Iterator[Json]:
    slug, name, pages = story.about.id, story.about.name, story.about.pages
    # One line stands for all rounds: a sample must not look as if it were checked this minute.
    yield written(
        story.opened - timedelta(minutes=40), "uptime_round_done", "uptime",
        f"Checked {pages} pages of {name}: all of them answer.", "The uptime check runs every 5 minutes.",
        fields={"project": slug, "checked": pages},
    )  # fmt: skip
    for page, start, end in story.outages(story.now - timedelta(days=30), story.now):
        minutes = int((end - start).total_seconds() // 60)
        yield written(
            start, "probe_failed", "uptime", f"{page} of {name} stopped answering.",
            "Two checks in a row got no answer, so the owner's phone was told.",
            then="The check goes on every minute until it answers.", level="error", fields={"project": slug},
        )  # fmt: skip
        yield written(
            end, "alert_sent", "uptime", f"{page} of {name} answers again.",
            f"It was away for {minutes} minutes.", fields={"project": slug, "minutes": minutes},
        )  # fmt: skip
    for slip in story.about.slips:
        agent = {} if slip.role is None else {"agent": story.agent[slip.role].title}
        at = story.at(slip.at)
        yield written(
            at, slip.event, slip.component, slip.what, slip.why, then=slip.then, level=slip.level,
            trace=_trace(f"{slug}/{slip.event}/{slip.at}"), fields={"project": slug, **agent},
        )  # fmt: skip


def _lessons(story: Story) -> Iterator[Json]:
    for one in story.about.lessons:
        state, _, at = story.lesson(one)
        if state == "candidate" or at is None:
            continue
        did = {"active": "is on", "off": "is off", "set_aside": "was set aside", "deleted": "was deleted"}[
            state
        ]
        yield written(
            at, "lesson_decided", "lessons",
            f"A lesson for the {story.agent[one.role].title} agent of {story.about.name} {did}.",
            "Only the owner decides what agents learn.", fields={"project": story.about.id},
        )  # fmt: skip


def lines(story: Story) -> list[Json]:
    """Every kept line of one business, in no order."""
    found = [
        *(one for task in story.tasks for one in _task(story, task)),
        *(one for result in story.results for one in _decided(story, result)),
        *_proposals(story), *_checks(story), *_lessons(story),
    ]  # fmt: skip
    for day in story.clock.summary_days(story.now)[:7]:
        told = line(story, day)
        if told is not None:
            found.append(written(
                story.clock.made_at(day), "summary_saved", "summaries",
                f"Saved the daily summary of {story.about.name}.",
                f"{told['line']} It was written by code from the checks and the agents' work.",
                fields={"project": story.about.id},
            ))  # fmt: skip
    return found


def briefings(clock: Clockwork, now: datetime, days: Sequence[date]) -> list[Json]:
    """The lines about the briefings of these days, each for all projects together."""
    return [
        written(
            clock.sent_at(day), "briefing_sent", "summaries",
            "The morning briefing is on Home.",
            "It was time for it. In your own install it also goes to your phone.",
        )
        for day in days if clock.sent_at(day) <= now
    ]  # fmt: skip


def page(found: list[Json], *, level: str, since: datetime, trace: str | None, limit: int) -> Json:
    """The lines asked for, the newest first."""
    kept = [
        one for one in found
        if RANK[one["level"]] >= RANK[level] and datetime.fromisoformat(one["timestamp"]) >= since
        and (trace is None or one["trace_id"] == trace)
    ]  # fmt: skip
    kept.sort(key=lambda one: datetime.fromisoformat(one["timestamp"]), reverse=True)
    return {"kept": True, "lines": kept[:limit], "more": len(kept) > limit, "cut": False}
