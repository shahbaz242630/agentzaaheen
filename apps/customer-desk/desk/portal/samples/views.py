"""A story as the dashboard's own answers: each function is one read of one sample business."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache
from pathlib import PurePosixPath
from typing import Any

from desk.portal.samples.parts import (
    SAMPLE_MODEL,
    Answer,
    Chain,
    Correction,
    Folder,
    Lesson,
    Number,
    Review,
)  # fmt: skip
from desk.portal.samples.shapes import count, entry, metric, money, percent, project
from desk.portal.samples.story import Looked, Result, Story, Task
from desk.words import shortened

type Json = dict[str, Any]

BOARD_MODEL = "Claude Sonnet"
OWNER = "the owner"
BELL_CHARS = 120
MESSAGES_SHOWN = 200
MINUTES_A_MONTH = 30 * 24 * 60
OPEN_FOR = timedelta(hours=24)  # a conversation closes to agents after this
BY_BOARD = "The reviewer said ready with no points, and every check passed: no customer data, no secrets."


def _iso(at: datetime | None) -> str | None:
    return None if at is None else at.isoformat()


def summary(story: Story) -> Json:
    """Its line in the menu and on Home."""
    about = story.about
    return project(about.id, about.name, about.summary, story.health())


@dataclass(frozen=True)
class Waits:
    """What waits for the owner here, each kind once, for every place that says a number."""

    proposals: int
    results: int
    lessons: int
    questions: int  # an agent's, on Messages

    @property
    def total(self) -> int:
        """Everything together."""
        return self.proposals + self.results + self.lessons + self.questions

    def words(self) -> str:
        """The same in words."""
        kinds = ((self.proposals, "proposal"), (self.results, "result"), (self.lessons, "lesson"),
                 (self.questions, "question"))  # fmt: skip
        parts = [plural(n, kind) for n, kind in kinds if n]
        return f"{self.total} in all{': ' + ', '.join(parts) if parts else ''}"


def waits(story: Story) -> Waits:
    """Count it now. A question waits while the agent has the last word in it, as the Messages tab says."""
    last: dict[str, Json] = {}
    for one in board(story):  # the newest first
        last.setdefault(one["thread_id"], one)
    return Waits(
        story.proposals_waiting(), story.undecided(),
        sum(story.lesson(one)[0] == "candidate" for one in story.about.lessons),
        sum(one["author"] == "agent" and one["kind"] == "request" for one in last.values()),
    )  # fmt: skip


# ---- Overview


def value_of(one: Number, amount: int) -> Json:
    """An amount in the number's own kind."""
    return count(amount) if one.kind == "count" else money(amount, one.kind)


def uptime(story: Story, at: datetime) -> list[Json]:
    """The uptime check's numbers, worked out from the outages."""
    month = story.outages(at - timedelta(days=30), at)
    minutes = sum(int((end - start).total_seconds() // 60) for _, start, end in month)
    up = round(10_000 * (MINUTES_A_MONTH - minutes) / MINUTES_A_MONTH)
    detail = f"{minutes} minutes in all, last 30 days" if month else "Last 30 days"
    return [
        metric("Uptime (30 days)", percent(up)),
        metric("Pages checked", count(story.about.pages), "Every 5 minutes"),
        metric("Outages", count(len(month)), detail),
    ]


def _card(told: tuple[str, str, str], checked: datetime, metrics: list[Json], entries: list[Json]) -> Json:
    """One card. ``told``: its id, title and source."""
    key, title, source = told
    return {
        "id": key, "title": title, "source": source, "freshness": "fresh", "last_success_at": _iso(checked),
        "sample": False, "connected": True, "metrics": metrics, "entries": entries,
    }  # fmt: skip


def cards(story: Story) -> list[Json]:
    """Its Overview."""
    now, week = story.now, story.now - timedelta(days=7)
    found = []
    for n, one in enumerate(story.about.cards):
        entries = [
            entry(f.text, f.tone, _iso(story.at(f.since))) for card, f in story.flags(now) if card is one
        ]
        entries += [entry(text, "ok", _iso(story.at(when))) for text, when in one.notes]
        numbers = [metric(x.label, value_of(x, x.now), x.detail) for x in one.numbers]
        found.append(
            _card((one.key, one.title, one.source), now - timedelta(minutes=3 + 2 * n), numbers, entries)
        )
    all_up = entry(f"All {story.about.pages} pages answer.", "ok", _iso(now - timedelta(minutes=2)))
    told = ("uptime", "Uptime", "Uptime checker")
    found.append(_card(told, now - timedelta(minutes=2), uptime(story, now), [all_up]))
    accepted, back = story.board_did(week, now)
    found.append(_card(("board", "The Board's work", "Agent Zaaheen"), now - timedelta(minutes=1), [
        metric("Results it accepted", count(accepted), "Last 7 days, without you"),
        metric("Sent back for a better try", count(back), "Last 7 days"),
        metric("Waiting for you", count(waits(story).total), "In all"),
    ], []))  # fmt: skip
    return found


# ---- Agents


def agents(story: Story) -> Json:
    """The Agents tab: each agent, its switch, cap and spend."""
    on, cap = story.workspace()
    listed = []
    for agent in story.about.agents:
        enabled, most = story.switch(agent)
        listed.append({
            "id": story.agent_id(agent.role), "role_id": agent.role, "title": agent.title, "enabled": enabled,
            "model": agent.model, "cap_minor": most, "spent_minor": story.spent(agent.role),
            "newer_version": False, "tools": [],
        })  # fmt: skip
    return {
        "enabled": on, "cap_minor": cap, "spent_minor": story.spent_in_all(), "agents": listed,
        "switches": True,
    }  # fmt: skip


def _answer(one: Answer) -> Json:
    outside = any(source.startswith("https://") for source in one.sources)
    return {"title": one.title, "body": one.body, "sources": list(one.sources), "untrusted": outside}


def _seen(story: Story, task: Task) -> bool:
    return not task.unseen or task.id in story.marks.seen


def tasks(story: Story, role: str) -> Json:
    """One agent's tasks, the newest first."""
    return {"connected": True, "tasks": [
        {
            "task_id": task.id, "task": task.words, "state": "failed" if task.failed else "finished",
            "asked_at": _iso(task.started), "started_at": _iso(task.started),
            "finished_at": _iso(task.finished),
            "outcome": "failed" if task.failed else "answered", "code": task.code,
            "seen": _seen(story, task), "answers": [_answer(a) for a in task.answers],
        }
        for task in story.tasks if task.role == role
    ]}  # fmt: skip


def answers(story: Story, role: str) -> Json:
    """The same as runs."""
    return {"working": False, "runs": [
        {"run_id": t.id, "started_at": _iso(t.started), "outcome": "failed" if t.failed else "answered",
         "code": t.code, "answers": [_answer(a) for a in t.answers]}
        for t in story.tasks if t.role == role
    ]}  # fmt: skip


def status(story: Story) -> Json:
    """Each agent's newest task, for its card."""
    newest: dict[str, Task] = {}
    for task in story.tasks:
        newest.setdefault(task.role, task)
    return {"agents": [
        {"agent_id": story.agent_id(role), "state": "failed" if task.failed else "finished",
         "finished_at": _iso(task.finished), "seen": _seen(story, task)}
        for role, task in newest.items()
    ]}  # fmt: skip


def notifications(story: Story) -> list[Json]:
    """Its part of the bell."""
    return [
        {
            "workspace": story.about.id, "workspace_name": story.about.name,
            "agent_id": story.agent_id(task.role), "agent_title": story.agent[task.role].title,
            "task_id": task.id,
            "task": shortened(task.answers[0].title if task.answers else task.words, BELL_CHARS),
            "state": "failed" if task.failed else "finished", "finished_at": _iso(task.finished),
        }
        for task in story.unseen()
    ]  # fmt: skip


def schedules(story: Story) -> Json:
    """When agents start by themselves."""
    return {"connected": True, "zone": story.clock.zone.key, "may_change": True, "schedules": [
        {"agent_id": story.agent_id(a.role), "time": a.every.time, "days": list(a.every.days), "task": a.task,
         "on": True}
        for a in story.about.agents if a.every is not None
    ]}  # fmt: skip


# ---- chains, results and the Board


def _review(note: Review, at: datetime, decision: str | None, decided_at: datetime | None) -> Json:
    by_board = decision in {"board", "sent_back"}
    reason = {"board": BY_BOARD, "sent_back": "Sent back to its agent with the points below."}.get(
        decision or ""
    )
    return {
        "verdict": note.verdict, "summary": note.summary, "points": list(note.points), "skipped": None,
        "reason": None, "model": BOARD_MODEL, "cost_usd": "0.0140", "at": _iso(at),
        "decision": "accepted" if decision == "board" else decision,
        "decided_by": None if decision is None else ("the Board" if by_board else OWNER),
        "decided_at": _iso(decided_at), "decided_by_board": by_board, "board_reason": reason,
    }  # fmt: skip


def _result_review(result: Result) -> Json:
    return _review(result.review, result.at, result.decision, result.decided_at)


def _short(answer: Answer) -> list[Json]:
    return [{"title": answer.title, "body": answer.body}]


def results(story: Story) -> Json:
    """The Proposals tab's results, with the tries the Board sent back. What waits comes first."""
    ordered = sorted(story.results, key=lambda r: r.decision is not None)

    def tried(result: Result, n: int, one: Looked) -> Json:
        return {
            "round": len(result.earlier) - n, "answers": _short(one.answer),
            "review": _review(one.review, one.at, "sent_back", one.decided_at),
        }  # fmt: skip

    return {"connected": True, "undecided": story.undecided(), "results": [
        {
            "id": r.id, "kind": "agent" if r.chain is None else "chain", "chain_id": r.chain,
            "agent_id": story.agent_id(r.role) if r.chain is None else None,
            "task": r.task if r.chain is None else None, "own_version": None, "chain_name": r.name,
            "chain_run": r.run, "answers": _short(r.answer), "tainted": False,
            "untrusted": _answer(r.answer)["untrusted"], "review": _result_review(r),
            "round": len(r.earlier) + 1, "earlier": [tried(r, n, one) for n, one in enumerate(r.earlier)],
        }
        for r in ordered
    ]}  # fmt: skip


def chains(story: Story) -> Json:
    """The Agents tab's chains."""
    newest: dict[str | None, Result] = {}
    for result in story.results:
        newest.setdefault(result.chain, result)

    def one(chain: Chain) -> Json:
        chain_id = story.id("chain", chain.key)
        last = newest.get(chain_id)
        return {
            "id": chain_id, "name": chain.name, "task": chain.task,
            "steps": [{"agent_id": story.agent_id(r), "title": story.agent[r].title} for r in chain.steps],
            "state": "on" if story.chain_on(chain) else "paused",
            "last_run": None if last is None else {
                "state": "finished", "step": len(chain.steps), "at": _iso(last.at),
            },
            "schedule": {"time": chain.every.time, "days": list(chain.every.days)},
            "last_review": None if last is None else _result_review(last),
        }  # fmt: skip

    return {
        "connected": True, "chains": [one(chain) for chain in story.about.chains],
        "zone": story.clock.zone.key,
        "may_run": True, "may_pause": True, "may_change": True,
    }  # fmt: skip


def board_week(story: Story) -> Json:
    """The Board's numbers for "Board approvals": ``today``, how often it decided, and the last 7 days."""
    now = story.now
    since = now - timedelta(days=7)
    accepted, _ = story.board_did(since, now)
    people = story.people_did(since, now)
    closed = accepted + people
    return {
        "today": sum(story.board_did(story.clock.at(story.clock.day(now), "00:00"), now)),
        "week": {
            "since": story.clock.day(since).isoformat(), "by_board": accepted, "by_people": people,
            "waiting": story.undecided(), "share_without_person": accepted / closed if closed else None,
            "email_replies_by_people": 0,
        },
    }  # fmt: skip


# ---- proposals and lessons


def proposals(story: Story) -> Json:
    """What agents would do outside, waiting ones first."""
    found = []
    for one in story.about.proposals:
        state, made, ended = story.proposal(one)
        sent = state == "sent"
        outcome = "mcp_call.done" if sent else (one.outcome if state == "failed" else None)
        reached = {"sent": "yes", "failed": "no"}.get(state)
        found.append({
            "id": story.id("proposal", one.key), "run_id": story.id("proposal-run", one.key),
            "tool": one.tool, "server": one.server, "server_tool": one.tool,
            "arguments": dict(one.arguments), "status": state, "held": one.held, "tainted": one.outside,
            "approved_at": _iso(ended) if state in {"sent", "failed"} else None, "finished_at": _iso(ended),
            "outcome": outcome, "created_at": _iso(made), "reached": reached,
            "agent": story.agent_id(one.role),
        })  # fmt: skip
    found.sort(key=lambda p: (p["status"] == "proposed", p["created_at"]), reverse=True)
    return {"proposals": found}


def _lesson(story: Story, one: Lesson) -> Json:
    state, text, decided = story.lesson(one)
    proposed = max((story.at(c.at) for c in one.corrections), default=decided or story.opened)
    decided = decided if state != "candidate" else None
    runs = 0 if decided is None else story.times_run(one.role, decided, story.opened)
    return {
        "id": story.id("lesson", one.key), "kind": one.kind, "text": text, "status": state,
        "trust": "untrusted" if one.kind == "chain.review" else "trusted",
        "evidence": len(one.corrections), "days": len({story.at(c.at).date() for c in one.corrections}),
        "emails": 0, "used": runs, "helped": min(one.helped, runs), "contradicted": min(one.corrected, runs),
        "retire_suggested": one.retire, "category": None, "rule_ids": None, "sender_domain": None,
        "list_id": None, "proposed_at": _iso(proposed), "decided_by": None if decided is None else OWNER,
        "decided_at": _iso(decided), "applies_to": f"role:{one.role}",
        "applies_label": story.agent[one.role].title,
        "runs": runs,
    }  # fmt: skip


def _taught(story: Story, mark: Mapping[str, Any]) -> Json:
    """A lesson the visitor taught. Nobody has worked with it yet, and it says so."""
    return {
        "id": mark["id"], "kind": "person.taught", "text": mark["text"], "status": mark["status"],
        "trust": "trusted", "evidence": 0, "days": 0, "emails": 0, "used": 0, "helped": 0, "contradicted": 0,
        "retire_suggested": False, "category": None, "rule_ids": None, "sender_domain": None, "list_id": None,
        "proposed_at": mark["at"], "decided_by": OWNER, "decided_at": mark["at"],
        "applies_to": f"role:{mark['role']}", "applies_label": story.agent[mark["role"]].title, "runs": 0,
    }  # fmt: skip


def lessons(story: Story) -> Json:
    """What its agents learned, and what they ask to learn."""
    own = [_taught(story, mark) for mark in reversed(story.marks.taught)]
    kept = [_lesson(story, one) for one in story.about.lessons if story.lesson(one)[0] != "deleted"]
    return {
        "may_decide": True, "may_teach": True, "lessons": own + kept,
        "roles": [{"applies_to": f"role:{a.role}", "label": a.title} for a in story.about.agents],
    }  # fmt: skip


def evidence(story: Story, one: Lesson) -> Json:
    """The corrections behind a lesson."""

    def item(fix: Correction) -> Json:
        return {
            "message_id": None, "received_at": None, "sender": None, "subject": None, "marked_at": None,
            "body_gone": False,
            "work": {
                "kind": fix.kind, "at": _iso(story.at(fix.at)),
                "by": "the Board reviewer" if fix.kind == "review" else OWNER, "before": fix.before,
                "after": fix.after, "points": list(fix.points), "verdict": fix.verdict,
            },
        }  # fmt: skip

    return {
        "items": [item(fix) for fix in sorted(one.corrections, key=lambda c: story.at(c.at), reverse=True)]
    }


# ---- Messages


def _message(  # noqa: PLR0913, PLR0917  # one field each
    story: Story, message_id: str, thread: str, at: datetime, role: str | None, body: str, *,
    author: str = "agent", channel: str = "project", asks: bool = False, task: Task | None = None,
) -> Json:  # fmt: skip
    return {
        "id": message_id, "author": author, "role": role, "kind": "request" if asks else "discussion",
        "body": body, "posted_at": _iso(at), "channel": channel, "thread_id": thread,
        "answers": message_id != thread, "thread_closed": False, "customer_side": False,
        "task": None if task is None else {"task_id": task.id, "agent_id": story.agent_id(task.role)},
    }  # fmt: skip


def _notes(story: Story, task: Task) -> list[Json]:
    """The notes every task leaves: it started, how it ended, and where it went next."""
    name, thread = story.agent[task.role].title, story.id("note", task.id)
    first = shortened(task.words, BELL_CHARS)
    if task.failed:
        ended = f"{name} is blocked: it ran out of time. Give the task again, smaller if you can."
    elif task.answers:
        ended = f"{name} finished: {task.answers[0].title}"
    else:
        ended = f"{name} finished: nothing new found."
    if task.handed is not None:
        ended += f" Handed on to {task.handed}."
    notes = [
        _message(story, thread, thread, task.started, task.role, f"{name} started: {first}", task=task),
        _message(story, story.id("note", task.id, 1), thread, task.finished, task.role, ended, task=task),
    ]
    if task.said is not None:
        at = task.finished + timedelta(minutes=3)
        notes.append(
            _message(story, story.id("note", task.id, 2), thread, at, task.role, task.said, task=task)
        )
    return notes


def _talked(story: Story) -> list[Json]:
    """Everything on the board but the minutes."""
    found = [note for task in story.tasks for note in _notes(story, task)]
    for talk in story.about.talks:
        thread = story.id("talk", talk.key)
        start = story.at(talk.at, talk.says[-1].after)
        for n, say in enumerate(talk.says):
            found.append(_message(
                story, thread if n == 0 else story.id("talk", talk.key, n), thread,
                start + timedelta(minutes=say.after), say.role, say.text,
                author="chairman" if say.role is None else "agent", channel=talk.channel, asks=say.asks,
            ))  # fmt: skip
    return found


def week_on_board(story: Story, until: datetime) -> Json:
    """The message board's week in counts, for the weekly meeting."""
    since = until - timedelta(days=7)
    talks: dict[str, list[Json]] = {}
    for one in sorted(_talked(story), key=lambda m: m["posted_at"]):
        if datetime.fromisoformat(one["posted_at"]) <= until:
            talks.setdefault(one["thread_id"], []).append(one)
    recent = [m for talk in talks.values() for m in talk if datetime.fromisoformat(m["posted_at"]) > since]
    heads: dict[str, int] = {}
    for one in recent:
        if one["channel"] == "board" and one["role"] is not None:
            heads[one["role"]] = heads.get(one["role"], 0) + 1
    return {
        "since": _iso(since), "messages": len(recent), "conversations": len({m["thread_id"] for m in recent}),
        "started": sum(1 for m in recent if not m["answers"]),
        "waiting": sum(1 for talk in talks.values() if talk[-1]["kind"] == "request"), "full": 0,
        "customer_side": 0, "chairman": sum(1 for m in recent if m["author"] == "chairman"),
        "heads": [{"role": role, "notes": n} for role, n in sorted(heads.items())], "minutes": True,
    }  # fmt: skip


def plural(n: int, one: str, more: str | None = None) -> str:
    """A count in words: 1 agent, 3 agents."""
    return f"{n} {one if n == 1 else more or one + 's'}"


def _minutes(story: Story) -> Json:
    """The Board Secretary's weekly minutes: counts, written by code."""
    at = story.clock.last_meeting(story.opened)
    week = week_on_board(story, at)
    since = at - timedelta(days=7)
    accepted, _ = story.board_did(since, at)
    lines = [
        f"Weekly meeting minutes for {story.about.name}, week to {at:%a} {at.day} {at:%b} "
        "(the Board Secretary, written by code).",
        f"{plural(week['messages'], 'message')} in {plural(week['conversations'], 'conversation')}, "
        f"{week['started']} new.",
    ]
    if accepted:
        lines.append(f"The Board accepted {plural(accepted, 'result')} without you.")
    lines += [f"It sent back “{name}”: {why}" for name, why in story.sent_back(since, at)]
    if week["waiting"]:
        verb = "waits" if week["waiting"] == 1 else "wait"
        lines.append(f"{plural(week['waiting'], 'request')} still {verb} for an answer.")
    if week["heads"]:
        told = ", ".join(f"{story.agent[h['role']].title} {h['notes']}" for h in week["heads"])
        lines.append(f"Reports to the Board: {told}.")
    thread = story.id("minutes")
    return _message(story, thread, thread, at, None, " ".join(lines), author="secretary", channel="board")


def board(story: Story) -> list[Json]:
    """The message board, the newest first."""
    found = [*_talked(story), _minutes(story)]
    channels: dict[str, str] = {m["thread_id"]: m["channel"] for m in found}
    for mark in story.marks.posts:
        thread = str(mark["thread"] or mark["id"])
        found.append(posted(story, mark, channels.get(thread, str(mark["channel"]))))
    started = {m["thread_id"]: datetime.fromisoformat(m["posted_at"]) for m in found if not m["answers"]}
    reopened = {mark["thread"] for mark in story.marks.posts}
    for one in found:
        old = story.now - started.get(one["thread_id"], story.now) > OPEN_FOR
        one["thread_closed"] = old and one["thread_id"] not in reopened
    found.sort(key=lambda m: datetime.fromisoformat(m["posted_at"]), reverse=True)
    return found[:MESSAGES_SHOWN]


def posted(story: Story, mark: Mapping[str, Any], channel: str) -> Json:
    """What the visitor wrote, as a message."""
    thread = mark["thread"] or mark["id"]
    at = datetime.fromisoformat(mark["at"])
    asks = mark["kind"] == "request"
    return _message(
        story, mark["id"], thread, at, None, mark["body"], author="chairman", channel=channel, asks=asks
    )


# ---- Tech stack, the scout and the setup


def profile(story: Story) -> Json:
    """What it is built with."""
    sizes = sorted(story.about.languages.items(), key=lambda pair: -pair[1])
    total = sum(story.about.languages.values())
    shares = [10_000 * size // total for _, size in sizes]
    shares[0] += 10_000 - sum(shares)
    return {
        "state": "ready", "repo": story.about.repo, "branch": "main",
        "languages": [
            {"name": name, "bytes": size, "share_bp": share}
            for (name, size), share in zip(sizes, shares, strict=True)
        ],
        "providers": [
            {"id": p.key, "name": p.name, "category": p.category, "evidence": list(p.evidence)}
            for p in story.about.providers
        ],
        "changed_at": _iso(story.now - timedelta(hours=19)),
        "checked_at": _iso(story.now - timedelta(minutes=6)), "reason": None,
    }  # fmt: skip


def scout(story: Story) -> Json:
    """The scout's report on this business."""
    one = story.about.scout
    ended = story.at(one.at, 14)
    title = {agent.role: agent.title for agent in story.about.agents}
    return {
        "connected": False, "state": "done", "stage": "finished", "repo": story.about.repo, "branch": "main",
        "started_at": _iso(ended - timedelta(minutes=13)), "finished_at": _iso(ended), "reason": None,
        "attempt": None,
        "report": {
            "summary": one.summary,
            "roles": [
                {"role_id": a.role, "title": title.get(a.role, a.role.replace("-", " ").capitalize()),
                 "recommend": a.yes, "reason": a.reason, "files": list(a.files), "removed_files": 0,
                 "downgraded": False}
                for a in one.advice
            ],
            "not_reviewed": [], "suggested_providers": [], "notes": list(one.notes), "brief": one.brief,
            "documents": list(one.documents),
        },
    }  # fmt: skip


def setup(story: Story) -> Json:
    """The setup the owner approved after the scout's report."""
    one = story.about.scout
    return {
        "connected": True, "may_approve": True, "may_board": True, "claude_key": True,
        "zone": story.clock.zone.key, "taken": [], "free": [], "unserved": [], "latest_here": None,
        "approved": {
            "brief": one.brief, "documents": list(one.documents),
            "set_at": _iso(story.at(one.at, 14) + timedelta(minutes=9)),
        },
    }  # fmt: skip


# ---- Folders


def folder_id(story: Story, one: Folder) -> str:
    """A folder's id."""
    return story.id("folder", one.path)


def folder(story: Story, folder_id_: str) -> Folder | None:
    """The folder with this id."""
    return next((one for one in story.about.folders if folder_id(story, one) == folder_id_), None)


def folders(story: Story) -> Json:
    """The connected folders and what was read of them."""
    added = story.at(story.about.scout.at)

    def one(folder: Folder) -> Json:
        number = folder_id(story, folder)
        return {
            "id": number, "short_id": number[:8], "path": folder.path, "setting": folder.setting,
            "added_at": _iso(added + timedelta(minutes=30)),
            "indexed_at": _iso(story.now - timedelta(minutes=11)), "paused": False,
            "status": {
                "state": "ready", "setting": folder.setting, "indexed": len(folder.files),
                "blocked": len(folder.blocked), "too_big": 0, "binary": 0, "online_only": 0, "unreadable": 0,
                "links_not_followed": 0, "too_deep": 0, "cut": False,
            },
        }  # fmt: skip

    return {"here": True, "folders": [one(folder) for folder in story.about.folders]}


def listing(one: Folder, where: str) -> Json | None:
    """What is directly inside ``where``; ``None`` when there is no such folder."""
    entries: dict[str, Json] = {}
    for path in (*one.files, *one.blocked):
        if where and not path.startswith(f"{where}/"):
            continue
        inside = PurePosixPath(path[len(where) + 1 :] if where else path).parts
        name = inside[0]
        if len(inside) > 1:
            entries[name] = {"name": name, "kind": "folder", "size": None, "refused": None, "why": None}
        elif path in one.blocked:
            why = "Blocked: it looks like a key, password, database or backup."
            entries[name] = {
                "name": name, "kind": "file", "size": None, "refused": "bridge.blocked_name", "why": why,
            }  # fmt: skip
        else:
            size = len(one.files[path].encode())
            entries[name] = {"name": name, "kind": "file", "size": size, "refused": None, "why": None}
    if not entries:
        return None
    ordered = sorted(entries.values(), key=lambda e: (e["kind"] != "folder", e["name"].lower()))
    return {"folder": where, "entries": ordered, "cut": False}


@cache
def _lines(text: str) -> tuple[tuple[str, str], ...]:
    """A sample's lines, each also in small letters. The samples are ours and few, so this is kept."""
    return tuple((line, line.lower()) for line in text.splitlines())


def search(one: Folder, words: Sequence[str]) -> Json:
    """Every line that holds all the words."""
    hits = [
        {"name": path, "line": n, "text": line.strip()}
        for path, text in one.files.items()
        for n, (line, plain) in enumerate(_lines(text), 1)
        if all(word in plain for word in words)
    ]
    return {"hits": hits[:50], "cut": len(hits) > 50}


def left_laptop(story: Story) -> Json:
    """Which lines went to the sample's made-up model, and why."""
    records = [
        {
            "folder_short_id": folder_id(story, one)[:8], "kind": "Lines", "destination": SAMPLE_MODEL,
            "why": "for an agent's task", "approved_by": OWNER, "scan": "passed", "at": _iso(story.at(when)),
        }
        for one in story.about.folders for when in one.passages
    ]  # fmt: skip
    return {"here": True, "records": sorted(records, key=lambda r: str(r["at"]), reverse=True)}
