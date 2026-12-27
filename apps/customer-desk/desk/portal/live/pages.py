"""The live business's other pages: Overview, Daily summary, Messages, Tech stack, and its part of Home.

Everything is worked out from what the desk holds now; nothing here writes work of its own.
"""

from __future__ import annotations

import hashlib
import json
import textwrap
from datetime import date, datetime, timedelta
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from pydantic import Field

from desk.limits import usage_of
from desk.portal import state
from desk.portal.live import connected, journal, mail, notes, team
from desk.portal.live.agents import notifications
from desk.portal.live.answers import many, plain
from desk.portal.live.common import HERE, Body, Id, Json
from desk.portal.live.crew import settle, tasks
from desk.portal.live.roles import BY_ROLE, WORKERS
from desk.portal.live.team import made_id
from desk.portal.live.waits import waits
from desk.portal.samples import LIVE
from desk.portal.samples.shapes import card, count, entry, metric, money
from desk.portal.samples.shapes import project as _project
from desk.report import LEFT
from desk.store import Tx, stamp
from desk.words import SHOP_ZONE, cleaned
from desk.world import Mine, W

NAME = "Desert Rose Trading"
POSTS = "live:posts"
WEBSITE_CARD = "own-website"  # the page puts a link to the made-up website on it (ui/src/ShopLink.tsx)
MOST_POSTS, MAX_POST = 15, 1_000
MOST_CHANGES = 40


# ---- the menu's line and the Overview


def _numbers(tx: Tx, desk_id: str) -> dict[str, int]:
    how = "SELECT COUNT(*) FROM {} WHERE desk_id = ? AND {}"

    def number(table: str, which: str) -> int:
        return tx.number(how.format(table, which), desk_id)

    return {
        "emails": number("emails", "1"), "new": number("emails", "state = 'new'"),
        "drafts": number("proposals", "kind = 'reply' AND state = 'open'"),
        "fixes": number("proposals", "kind = 'site_change' AND state = 'open'"),
        "posts": number("proposals", "kind = 'post' AND state = 'open'"),
        "lessons": number("lessons", "state = 'proposed'"), "sent": number("outbox", "1"),
        "pages": number("site_pages", "status IS NOT NULL"),
        "found": number("findings", "state IN ('waiting', 'owner')"),
        "left": number("findings", "state = 'turned_down'"),
        "fixed": number("findings", "state = 'fixed'"), "published": number("site_posts", "1"),
    }  # fmt: skip


def project(tx: Tx, desk_id: str, now: datetime) -> Json:
    """Its line in the menu."""
    del now
    n = _numbers(tx, desk_id)
    look = waits(tx, desk_id).total or n["found"] or n["left"]  # a fault the owner left is still a fault
    return _project(LIVE, NAME, "Homeware trader, 5 people", "warn" if look else "ok")


def _last(tx: Tx, desk_id: str, job: str) -> datetime | None:
    row = tx.one("SELECT last_run_at FROM jobs WHERE desk_id = ? AND job = ?", desk_id, job)
    return None if row is None or row["last_run_at"] is None else datetime.fromisoformat(row["last_run_at"])


def cards(tx: Tx, desk_id: str, now: datetime) -> list[Json]:
    """Its Overview: the agents' real work first, then the samples the set-up connected."""
    return [*_work_cards(tx, desk_id, now), *connected.cards(tx, desk_id, now)]


def _faults(tx: Tx, desk_id: str) -> list[Json]:
    """What is wrong on the website now, with what the owner left as it is."""
    rows = tx.all(
        "SELECT text, state FROM findings WHERE desk_id = ? AND state != 'fixed' "
        "ORDER BY state = 'turned_down', rowid LIMIT 4",
        desk_id,
    )
    return [
        entry(f"{row['text']} {LEFT}" if row["state"] == "turned_down" else row["text"], "warn")
        for row in rows
    ]


def _work_cards(tx: Tx, desk_id: str, now: datetime) -> list[Json]:
    n, wait = _numbers(tx, desk_id), waits(tx, desk_id)

    def minutes(job: str) -> float:
        at = _last(tx, desk_id, job)
        return 2 if at is None else max(0.0, (now - at) / timedelta(minutes=1))

    inbox = []
    if wait.severe:
        inbox.append(entry(f"{many(wait.severe, 'severe email', 'severe emails')} left to you.", "alert"))
    if n["new"]:
        inbox.append(entry(f"{many(n['new'], 'email', 'emails')} not sorted yet.", "warn"))
    if n["drafts"]:
        inbox.append(entry(f"{many(n['drafts'], 'reply waits', 'replies wait')} for your yes.", "info"))
    website = _faults(tx, desk_id)
    if not website:
        never = _last(tx, desk_id, "website") is None
        website = [
            entry(
                "Not checked yet." if never else "Every page and link is in order.", "info" if never else "ok"
            )
        ]
    news = [entry("A post waits for your yes.", "info")] if n["posts"] else []
    used = usage_of(tx, desk_id)
    on = sum(team.is_on(tx, desk_id, worker) for worker in WORKERS)
    done = sum(task["state"] == "finished" and task["role"] in BY_ROLE for task in tasks(tx, desk_id))
    back = tx.number(
        "SELECT COUNT(*) FROM board_reviews WHERE desk_id = ? AND verdict = 'needs_changes'", desk_id
    )
    ready = metric("Agents ready", count(on), f"of {len(WORKERS)}")
    team_card = card(now, "agents", "Agents", "Agent Zaaheen", [
        *([metric("Jobs done", count(done)), ready] if done else [ready, metric("Jobs done", count(0))]),
        metric("Waiting for your yes", count(wait.on_proposals)),
        metric("Sent back by the Board", count(back)),
        metric("Spent", money(team.cents(used.micro), "USD"), many(used.calls, "AI call", "AI calls")),
    ], minutes=1)  # fmt: skip
    return [  # the first number of the first card is the business's headline on Home
        team_card,
        card(now, WEBSITE_CARD, "Website", "Website check", [
            metric("Pages read", count(n["pages"])), metric("To put right", count(n["found"])),
            metric("Put right", count(n["fixed"])),
            *([metric("Left as it is", count(n["left"]))] if n["left"] else []),
        ], *website, minutes=minutes("website")),
        card(now, "content", "Content", "Content Writer", [
            metric("Posts published", count(n["published"])),
            metric("Waiting for your yes", count(n["posts"])),
        ], *news, minutes=minutes("content")),
        card(now, "inbox", "Customers", connected.names(tx, desk_id).get("communication", "Mailbox"), [
            metric("Emails", count(n["emails"])), metric("Left to you", count(wait.emails)),
            metric("Replies sent", count(n["sent"])),
        ], *inbox, minutes=2),
    ]  # fmt: skip


# ---- the daily summary and the changes of a day


def _today(now: datetime) -> date:
    return now.astimezone(SHOP_ZONE).date()


def _came_on(tx: Tx, desk_id: str, day: date) -> int:
    """How many emails came on a day."""
    rows = tx.all("SELECT received_at FROM emails WHERE desk_id = ?", desk_id)
    return sum(_today(datetime.fromisoformat(row["received_at"])) == day for row in rows)


def _report(tx: Tx, desk_id: str) -> Json | None:
    row = tx.one("SELECT data FROM reports WHERE desk_id = ?", desk_id)
    return None if row is None else dict(json.loads(row["data"]))


def summary(tx: Tx, desk_id: str, now: datetime) -> Json | None:
    """The day's summary (``SummaryDay``), once Head of Operations wrote its report."""
    data = _report(tx, desk_id)
    if data is None:
        return None
    made = datetime.fromisoformat(data["at"])
    wait, n, facts = waits(tx, desk_id), _numbers(tx, desk_id), _work_cards(tx, desk_id, now)
    levels = {
        level: tx.number("SELECT COUNT(*) FROM emails WHERE desk_id = ? AND level = ?", desk_id, level)
        for level in ("L3", "L4")
    }
    read = tx.number("SELECT COUNT(*) FROM emails WHERE desk_id = ? AND level IS NOT NULL", desk_id)
    left = many(wait.total, "thing waits", "things wait")
    line = f"Read {many(read, 'email', 'emails')}; {left} for you."
    day = _today(made).isoformat()
    health = project(tx, desk_id, now)["health"]
    return {
        "day": day, "made_at": data["at"], "line": line,
        "summary": {
            "version": 1, "workspace": LIVE, "name": NAME, "day": day, "made_at": data["at"],
            "window_start": stamp(made - timedelta(days=1)), "health": health, "unread": [],
            "sources": [
                {
                    "card": one["id"], "title": one["title"], "metrics": one["metrics"],
                    "flagged": [line for line in one["entries"] if line["tone"] in {"warn", "alert"}],
                }
                for one in facts
            ],
            "sample_left_out": [one["title"] for one in connected.cards(tx, desk_id, now)],
            "changes": [], "compared_with": None, "alerts": None,
            "agents": {
                "agents": len(WORKERS), "on": sum(team.is_on(tx, desk_id, worker) for worker in WORKERS),
                "workspace_on": not team.paused(tx, desk_id), "spent_minor": team.spent(tx, desk_id),
                "cap_minor": team.project_cap(tx, desk_id), "missed": [], "missed_count": 0, "skipped": [],
                "skipped_count": 0,
            },
            "scout": None, "board": None,
            "inbox": {
                "severe": levels["L4"], "high": levels["L3"], "other": read - levels["L3"] - levels["L4"],
                "drafts": n["drafts"], "new": _came_on(tx, desk_id, _today(made)),
                "waiting": wait.emails, "reconnect": 0,
                "held": False,
            },
        },
    }  # fmt: skip


def changes(tx: Tx, desk_id: str, day: date) -> list[Json]:
    """What changed on a day (``TimelineChange``), the newest first: the owner's steps and the agents'."""
    rows = tx.all(
        "SELECT at, by, text FROM history WHERE desk_id = ? AND by IN ('you', 'agent') ORDER BY id DESC",
        desk_id,
    )
    found = [row for row in rows if _today(datetime.fromisoformat(row["at"])) == day][:MOST_CHANGES]
    return [
        {
            "at": row["at"],
            "kind": f"desk.{row['by']}",
            "from_state": None,
            "to_state": "ok",
            "line": row["text"][:300],
        }
        for row in found
    ]


def home_items(tx: Tx, desk_id: str, now: datetime) -> Json:
    """What Home and the bell need of this business, each part in the dashboard's own shape.

    ``waiting``/``severe``: emails for a person (``EmailsWaiting``); ``proposals``, ``results`` and
    ``lessons``: how many wait for a yes; ``notifications``: ``Notification`` lines, newest first;
    ``spent_minor``: US cents; ``summary``: a ``SummaryLine`` or ``None``; ``activity``: today's
    ``TimelineChange`` lines; ``logs``: ``LogLine`` lines.
    """
    numbers, day = _numbers(tx, desk_id), summary(tx, desk_id, now)
    line = None
    if day is not None:
        line = {key: day[key] for key in ("day", "made_at", "line")} | {"health": day["summary"]["health"]}
    return {
        **mail.waiting(tx, desk_id),
        "proposals": numbers["drafts"] + numbers["fixes"] + numbers["posts"], "lessons": numbers["lessons"],
        "notifications": notifications(tx, desk_id, LIVE, NAME), "spent_minor": team.spent(tx, desk_id),
        "summary": line, "activity": changes(tx, desk_id, _today(now)),
        "logs": journal.lines(tx, desk_id),
    }  # fmt: skip


def _yours(tx: Tx, desk_id: str) -> str:
    """A mark that moves with the owner's steps: the history, and what is kept of the samples."""
    last = tx.number("SELECT MAX(id) FROM history WHERE desk_id = ? AND by = 'you'", desk_id)
    kept = tx.all(
        "SELECT name, data FROM portal WHERE desk_id = ? AND substr(name, 1, 5) != 'live:' "
        "AND name NOT IN ('asked', 'chat:asks') ORDER BY name",
        desk_id,
    )
    text = json.dumps([last, [list(row) for row in kept]])
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _day_routes(app: FastAPI) -> None:
    @app.get(f"{HERE}/summaries")
    async def summaries(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            made = summary(tx, mine, world.clock())
        return {"connected": True, "days": [made] if made else []}

    @app.get(f"{HERE}/summaries/days")
    async def days(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            made = summary(tx, mine, world.clock())
        today = _today(world.clock()).isoformat()
        return {"connected": True, "today": today, "days": [made["day"]] if made else []}

    @app.get(HERE + "/summaries/day/{day}")
    async def on(day: date, mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            made = summary(tx, mine, world.clock())
        wanted = day.isoformat()
        return {"connected": True, "day": wanted, "summary": made if made and made["day"] == wanted else None}

    @app.get(f"{HERE}/activity")
    async def activity(mine: Mine, world: W, day: date | None = None) -> Json:
        wanted = day or _today(world.clock())
        with world.store.tx() as tx:
            return {"connected": True, "day": wanted.isoformat(), "changes": changes(tx, mine, wanted)}

    @app.get(f"{HERE}/profile")
    async def profile(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            return connected.profile(tx, mine, world.clock())

    @app.post(f"{HERE}/archive")
    @app.post(f"{HERE}/archive/options")
    async def remove(mine: Mine) -> None:
        del mine
        raise HTTPException(409, "demo.not_here")  # the page has words for it (ui/src/demoWords.ts)

    @app.get(f"{HERE}/pulse")
    async def pulse(mine: Mine, world: W) -> dict[str, str]:
        """Two marks: one moves when an agent got further, the other with each step of the owner."""
        with world.store.tx() as tx:
            settle(tx, mine, world)
            sorted_ = tx.number("SELECT COUNT(*) FROM emails WHERE desk_id = ? AND level IS NOT NULL", mine)
            made = tx.number("SELECT COALESCE(MAX(rowid), 0) FROM proposals WHERE desk_id = ? "
                "AND kind != 'reply'", mine)  # fmt: skip
            ended = [task["id"] for task in tasks(tx, mine) if task["finished_at"] is not None]
            last = tx.one("SELECT ended_at FROM last_run WHERE desk_id = ?", mine)
            yours = _yours(tx, mine)
        marks = [sorted_ // 3, made, len(ended), ended[0] if ended else "", last["ended_at"] if last else ""]
        return {"mark": "|".join(str(one) for one in marks), "yours": yours}


# ---- the message board


class Post(Body):
    """The owner's own message."""

    channel: str = Field(pattern=r"^(project|help|board|team-[a-z]{1,20})$")
    kind: str = Field(pattern=r"^(request|discussion)$")
    body: str = Field(max_length=4_000)
    reply_to: Id | None


def _said(desk_id: str, task: Json, word: str, *, answers: bool) -> Json:
    worker, thread = BY_ROLE[task["role"]], made_id(desk_id, f"note/{task['id']}")
    ended = task["finished_at"] if answers else None
    title = task["answers"][0]["title"] if task["answers"] else ""
    text = f"{word}: {textwrap.shorten(plain(task['text']), 300, placeholder=' …')}"
    if answers and title:
        text = f"{word}: {plain(title)}."
    return {
        "id": made_id(desk_id, f"note/{task['id']}/{word}") if answers else thread, "author": "agent",
        "role": worker.role, "kind": "discussion", "body": text,
        "posted_at": ended or task["started_at"] or task["asked_at"], "channel": "project",
        "thread_id": thread, "answers": answers, "thread_closed": False,
        "customer_side": worker.job == "inbox",
        "task": {"task_id": task["id"], "agent_id": team.agent_id(desk_id, worker)},
    }  # fmt: skip


def messages(tx: Tx, desk_id: str) -> list[Json]:
    """The board (``BoardMessage``), newest first within each conversation."""
    found: list[Json] = list(state.read(tx, desk_id, POSTS) or [])
    for task in tasks(tx, desk_id):
        if task["role"] not in BY_ROLE or task["started_at"] is None:
            continue
        found.append(_said(desk_id, task, "Started", answers=False))
        if task["finished_at"] is not None:
            word = "Finished" if task["state"] == "finished" else "Blocked"
            found.append(_said(desk_id, task, word, answers=True))
    found += notes.messages(tx, desk_id)
    order = {one["id"]: place for place, one in enumerate(found)}
    found.sort(key=lambda one: (one["posted_at"], order[one["id"]]), reverse=True)
    # The page keeps this order: what the owner wrote, what the Board sent back, the rest.
    owners = {one["thread_id"] for one in found if one["author"] == "chairman"}
    boards = {one["thread_id"] for one in found if one["role"] == "board-reviewer"}
    return sorted(
        found, key=lambda one: 0 if one["thread_id"] in owners else 1 + (one["thread_id"] not in boards)
    )


def _board_routes(app: FastAPI) -> None:
    @app.get(f"{HERE}/board")
    async def board(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            settle(tx, mine, world)
            return {"messages": messages(tx, mine)}

    @app.post(f"{HERE}/board")
    async def write(body: Post, mine: Mine, world: W) -> Json:
        text = cleaned(body.body).strip()
        if not 1 <= len(text) <= MAX_POST:
            raise HTTPException(422, "request.invalid")
        with world.store.tx() as tx:
            made, thread, channel = str(uuid4()), None, body.channel
            if body.reply_to is not None:
                known = next(
                    (m for m in messages(tx, mine) if body.reply_to in {m["id"], m["thread_id"]}), None
                )
                if known is None:
                    raise HTTPException(404, "board.no_such_message")
                thread, channel = known["thread_id"], known["channel"]
            message = {
                "id": made, "author": "chairman", "role": None, "kind": body.kind, "body": text,
                "posted_at": stamp(world.clock()), "channel": channel, "thread_id": thread or made,
                "answers": thread is not None, "thread_closed": False, "customer_side": False,
            }  # fmt: skip
            kept = [*(state.read(tx, mine, POSTS) or []), message][-MOST_POSTS:]
            while state.size(kept) > state.MAX_NEW:  # long words in another script take more room
                kept = kept[1:]
            state.keep(tx, mine, POSTS, kept)
            tx.touch(mine)
        return {"message": message}


def register(app: FastAPI) -> None:
    """The routes of these pages."""
    _day_routes(app)
    _board_routes(app)
