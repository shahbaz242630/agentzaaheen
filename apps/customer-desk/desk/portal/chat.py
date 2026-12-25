"""The chat beside every page: the Board's own (every business together) and one for each project.

The engine's chat answers (``desk.chat``): the same facts, checks and limits, and the same two doors, which
start work and prepare a reply. **Nothing here can approve, send, change the website, accept a lesson or
change a limit**: for those the answer names the page where the owner's own click does it. The Board's chat
also knows the sample businesses, and may only tell about them.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import Field

from desk import api
from desk.chat import Choice, Place, Refused
from desk.chat_facts import Facts, Known, gather
from desk.limits import LimitError
from desk.portal import state
from desk.portal.live import mail, pages, team
from desk.portal.live.common import Body, Credential, Empty, Id, Json
from desk.portal.live.crew import ChatDoors, NoDoors, tasks
from desk.portal.live.roles import WORKERS, mission_of
from desk.portal.samples import LIVE, SAMPLES
from desk.store import Row, Tx, stamp
from desk.words import cleaned
from desk.world import Mine, W, World

BOARD = "board"
ASKS = "chat:asks"
MOST_ASKS, ASK_MINUTES = 10, 10
MAX_QUESTION = 1_000
MAX_USED, MAX_LABEL, MAX_ANSWER, MOST_TURNS = 8, 120, 4_000, 50
BEAT_SECONDS = 5.0  # a line now and then, so nothing between us closes a quiet connection
LIMIT = "The demo's spending limit is reached, so I cannot answer now. Everything that is done already stays."
TOO_LONG = f"That is a long one: I can read at most {MAX_QUESTION:,} characters. Please ask in fewer words."
SAMPLE_KIND = "sample"

_PAGES = {
    "home": "Home", "customers": "the Email tab", "sent": "the Email tab", "orders": "the Email tab",
    "website": "the Proposals tab", "marketing": "the Proposals tab", "report": "the Daily summary tab",
    "files": "the Folders tab", "lessons": "the Proposals tab", "team": "the Agents tab",
    "connections": "Customize, Connectors", "board": "the Proposals tab", "history": "the Overview tab",
}  # fmt: skip
_REFUSED = {
    "chat.sample": "This is a sample business: I can tell you about it, but no agent works in it here.",
    "email.unknown": "I could not find that email.",
    "email.not_preparable": "No reply may be prepared for that email, so it stays with you.",
    "ask.busy": "That agent already has five tasks waiting.",
    "run.agent_off": "That agent is switched off. You can switch it on on the Agents tab.",
    "run.workspace_off": "The project's agents are paused. You can switch them on on the Agents tab.",
}
_NOT_NOW = "The limit for this work is reached, so I did not start it."


class Question(Body):
    """A question, and which model should answer."""

    model_id: str = Field(max_length=40)
    question: str = Field(min_length=1, max_length=8_000)


class AskAnswer(Body):
    """The person's own click on a question the chat asked."""

    answer: Literal["deny", "once", "always"]
    credential: Credential | None = None


# ---- which model


def _choices(world: World) -> dict[str, Choice]:
    return {one.id: one for one in world.chat.choices}


def models(world: World) -> Json:
    """The chat's models (``ModelList``), each only as far as it is really there.

    The page's rule is one default, and a local one: the private model on the owner's own server. In this
    demo it is not connected, and Claude answers. The list says exactly that; the demo's page picks the
    first one that can answer (``ui/src/ChatPanel.tsx``).
    """
    found = _choices(world)
    claude, own = found.get("claude"), found.get("private")
    listed = [
        {
            "id": "private", "label": "Private AI (your own server)", "where": "local",
            "available": own is not None and own.model is not None, "default": True,
            "note": "The same agents run on a model on your own server, by a setting. "
            + ("It answers here." if own and own.model else "It is not connected in this public demo."),
        }
    ]  # fmt: skip
    if claude is not None:
        real = claude.model is not None
        note = (
            "Scripted answers for trying the page: no real AI answers here."
            if world.fake_model
            else "Claude, by Anthropic, answers in this demo. Your question and the made-up facts go to it."
        )
        listed.append({
            "id": "claude", "label": claude.name, "where": "cloud", "available": real, "default": False,
            "note": note if real else "Not used on this server.",
        })  # fmt: skip
    return {
        "models": [{**one, "provider": None, "needs_key": False, "needs_notice": False} for one in listed]
    }


# ---- what each chat knows


def _figure(value: Json) -> str:
    if value["kind"] == "money":
        return f"{value['currency']} {value['minor'] / 100:,.2f}"
    if value["kind"] == "percent":
        return f"{value['basis_points'] / 100:g}%"
    return str(value.get("value", "not known"))


def sample_facts(slug: str, now: datetime) -> list[Known]:
    """One sample business as facts: its line and its Overview cards."""
    sample = SAMPLES[slug]
    line = sample.project(now)
    health = {"ok": "all good", "warn": "needs a look", "alert": "urgent"}.get(line["health"], "unknown")
    found = [
        Known(f"{slug}", f"{line['name']} (a sample business, no agent works in it here): {line['summary']}; "
              f"{health}.", line["name"], SAMPLE_KIND)
    ]  # fmt: skip
    for one in sample.cards(now):
        figures = "; ".join(
            f"{m['label']}: {_figure(m['value'])}{' (' + m['detail'] + ')' if m['detail'] else ''}"
            for m in one["metrics"]
        )
        said = " ".join(one_["text"] for one_ in one["entries"])
        found.append(Known(f"{slug}:{one['id']}", f"{line['name']}, {one['title']}: {figures}. {said}",
                           f"{line['name']}: {one['title']}", SAMPLE_KIND))  # fmt: skip
    return found


def _team_facts(tx: Tx, desk_id: str) -> list[Known]:
    """The live business's agents and what they were given lately."""
    lines = []
    for worker in WORKERS:
        times = team.schedule_of(tx, desk_id, worker)
        starts = f"starts by itself at {times['time']}" if times["on"] else "starts only when asked"
        on = "on" if team.is_on(tx, desk_id, worker) else "off"
        lines.append(f"{worker.title} ({on}, {starts}): {mission_of(worker)}")
    found = [Known("agents", f"The {len(WORKERS)} agents: {' '.join(lines)}", "The agents", "team")]
    recent = [task for task in tasks(tx, desk_id) if task["role"] != "scout"][:5]
    if recent:
        titles = {worker.role: worker.title for worker in WORKERS}
        said = " | ".join(f"{titles[task['role']]}, {task['state']}: {task['text'][:120]}" for task in recent)
        found.append(Known("tasks", f"Their newest tasks: {said}", "The agents' tasks", "team", outside=True))
    return found


def _known_facts(scope: str, clock: Callable[[], datetime]) -> Callable[[Tx, str, str], Facts]:
    def facts(tx: Tx, desk_id: str, question: str) -> Facts:
        now = clock()
        if scope in SAMPLES:
            return Facts(tuple(sample_facts(scope, now)))
        here = [*gather(tx, desk_id, question).known, *_team_facts(tx, desk_id)]
        if scope != BOARD:
            return Facts(tuple(here))
        waits = mail.waiting(tx, desk_id)
        every = [
            f"{line['name']} ({line['summary']})"
            for line in [
                pages.project(tx, desk_id, now),
                *(sample.project(now) for sample in SAMPLES.values()),
            ]
        ]
        about = Known(
            "businesses",
            f"This is the Board's chat, for all {len(every)} businesses: {'; '.join(every)}. The desk, its "
            f"emails, "
            f"orders, website, files and costs belong to {pages.NAME}, where the agents work: "
            f"{waits['waiting']} of its emails wait for a person, {waits['severe']} of them severe. "
            "The others are samples to tell about.",
            "All businesses", "report",
        )  # fmt: skip
        return Facts((about, *here, *(one for slug in SAMPLES for one in sample_facts(slug, now))))

    return facts


def _place(world: World, scope: str) -> Place:
    doors = NoDoors("chat.sample") if scope in SAMPLES else ChatDoors(world)
    return Place(scope, _known_facts(scope, world.clock), doors)


# ---- one answer as the page reads it


def _words(row: Row) -> str:
    """The answer, and in plain words what came of a wish in it."""
    action = None if row["action"] is None else json.loads(row["action"])
    text = str(row["text"])
    if action is None or row["state"] == "failed":
        return text[:MAX_ANSWER]
    kind = action["kind"]
    if kind == "started":
        titles = [worker.title for worker in WORKERS if worker.job in action["jobs"]]
        text += f"\n\nStarted: {', '.join(titles)}. You can follow it on the Agents tab."
    elif kind == "preparing":
        text += "\n\nCustomer Support prepares the reply. It waits for your yes on the Proposals tab."
    elif kind == "open":
        text += f"\n\nYou find it on {_PAGES[action['screen']]} of {pages.NAME}."
        if action["screen"] in {"home", "connections"}:
            text = f"{row['text']}\n\nYou find it on {_PAGES[action['screen']]}."
    elif kind == "refused":
        text = f"{_REFUSED.get(action['code'], _NOT_NOW)}"
    return text[:MAX_ANSWER]


def _sources(row: Row) -> tuple[list[str], bool]:
    found = json.loads(row["sources"])
    names = list(dict.fromkeys(str(one["text"]).replace(" · ", ", ")[:MAX_LABEL] for one in found))
    return names[:MAX_USED], any(one["link"]["kind"] == SAMPLE_KIND for one in found)


def _model_id(world: World, label: str | None) -> str:
    found = _choices(world).values()
    return next((one.id for one in found if one.model is not None and one.model.label == label), "claude")


def _plain_answer(model_id: str, text: str) -> Json:
    return {
        "model_id": model_id, "answer": text, "from_sample": False, "used": [], "asks": [], "done": [],
        "opens": [],
    }  # fmt: skip


def _answer(tx: Tx, desk_id: str, world: World, row: Row) -> Json:
    used, sample = _sources(row)
    made = _plain_answer(_model_id(world, row["model"]), _words(row))
    action = None if row["action"] is None else json.loads(row["action"])
    asks = [_ask(tx, desk_id, action, world.clock())] if action and action["kind"] == "offer" else []
    return {**made, "from_sample": sample, "used": used, "asks": asks}


# ---- a wish the person has to confirm with a click


def _open_asks(tx: Tx, desk_id: str) -> list[Json]:
    kept: list[Json] = state.read(tx, desk_id, ASKS) or []
    return kept


def _ask(tx: Tx, desk_id: str, offer: Json, now: datetime) -> Json:
    """Work the person did not ask for in their own words: a card with buttons, never a start."""
    if offer["email_id"] is not None:
        email = tx.one("SELECT subject FROM emails WHERE id = ? AND desk_id = ?", offer["email_id"], desk_id)
        says = f"Prepare a reply to “{email['subject'][:120] if email else 'that email'}”, for your yes."
    elif offer["job"] is None:
        says = "Start all agents, one after the other. What they write waits for your yes."
    else:
        title = next(worker.title for worker in WORKERS if worker.job == offer["job"])
        about = f" about “{offer['topic']}”" if offer["topic"] else ""
        says = f"Start {title}{about}. What it writes waits for your yes."
    ask = {**offer, "id": str(uuid4()), "ends": stamp(now + timedelta(minutes=ASK_MINUTES))}
    state.keep(tx, desk_id, ASKS, [*_open_asks(tx, desk_id), ask][-MOST_ASKS:])
    return {
        "ask_id": ask["id"], "kind": "start_work", "says": says, "may_always": False,
        "once_needs_passkey": False, "expires_at": ask["ends"], "quote": None,
    }  # fmt: skip


def _do(world: World, desk_id: str, ask: Json) -> Json:
    """The person clicked: the chat's own two doors, nothing else."""
    doors = ChatDoors(world)
    try:
        if ask["email_id"] is not None:
            doors.prepare(desk_id, ask["email_id"])
            return {"verdict": "chat_allow.done", "result": "Customer Support prepares the reply now."}
        doors.start(desk_id, ask["job"], ask["topic"])
    except Refused as exc:
        return {"verdict": "chat_allow.failed", "result": _REFUSED.get(exc.code, _NOT_NOW)}
    return {"verdict": "chat_allow.done", "result": "Started. You can follow it on the Agents tab."}


# ---- the routes


def _scope(slug: str) -> str:
    if slug != LIVE and slug not in SAMPLES:
        raise HTTPException(404, "workspace.unknown")
    return slug


def _begin(world: World, desk_id: str, scope: str, body: Question) -> tuple[str, Json | None]:
    """Start on an answer: its id, or at once an answer in words when there can be none."""
    question, wanted = cleaned(body.question).strip(), body.model_id
    if not question:
        raise HTTPException(422, "request.invalid")
    if len(question) > MAX_QUESTION:
        return "", _plain_answer(wanted if wanted in _choices(world) else "claude", TOO_LONG)
    try:
        model = api.chat_model(world, desk_id, wanted)
    except LimitError:
        return "", _plain_answer(wanted, LIMIT)
    except HTTPException as exc:
        raise HTTPException(
            409, "chat.not_connected" if exc.detail == "chat.model" else str(exc.detail)
        ) from None
    return world.chat.ask(desk_id, question, model, _place(world, scope)), None


def _ended(world: World, desk_id: str, answer_id: str) -> Json:
    """The answer once it is written; ``chat.stopped`` when it was dropped meanwhile."""
    with world.store.tx() as tx:
        row = tx.one("SELECT * FROM chat WHERE id = ? AND desk_id = ?", answer_id, desk_id)
        if row is None or row["state"] == "thinking":
            raise HTTPException(409, "chat.stopped")
        return _answer(tx, desk_id, world, row)


def _event(name: str, data: Json) -> str:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n"


async def _stream(world: World, desk_id: str, answer_id: str, ready: Json | None) -> AsyncIterator[str]:
    """The answer as events. It is checked as a whole before a word is shown, so it comes in one piece."""
    yield _event("start", {})
    if ready is None:
        while not await world.chat.wait(desk_id, BEAT_SECONDS):
            yield ": still thinking\n\n"
        try:
            ready = _ended(world, desk_id, answer_id)
        except HTTPException as exc:
            yield _event("error", {"code": str(exc.detail), "status": exc.status_code})
            return
    yield _event("done", ready)


async def _asked(world: World, desk_id: str, scope: str, body: Question, request: Request) -> Response | Json:
    answer_id, ready = _begin(world, desk_id, scope, body)
    if "text/event-stream" in request.headers.get("accept", ""):
        pieces = _stream(world, desk_id, answer_id, ready)
        return StreamingResponse(pieces, media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})
    if ready is None:
        while not await world.chat.wait(desk_id, BEAT_SECONDS):
            await asyncio.sleep(0)
        ready = _ended(world, desk_id, answer_id)
    return ready


def _conversation(world: World, desk_id: str, scope: str) -> Json:
    with world.store.tx() as tx:
        rows = tx.all("SELECT * FROM chat WHERE desk_id = ? AND scope = ? ORDER BY place", desk_id, scope)
    turns = []
    for question, row in zip(rows[::2], rows[1::2], strict=False):
        if row["state"] != "thinking":
            turns.append({
                "question": question["text"], "answer": _words(row),
                "model_id": _model_id(world, row["model"]),
                "from_sample": _sources(row)[1], "at": row["at"],
            })  # fmt: skip
    return {"kept": True, "turns": turns[-MOST_TURNS:]}


async def _stop(world: World, desk_id: str, scope: str) -> Json:
    """Drop the question being answered in this chat; nothing of it is kept."""
    if not world.chat.busy_in(desk_id, scope):
        return {"stopped": 0}
    await world.chat.stop(desk_id)
    with world.store.tx() as tx:
        row = tx.one(
            "SELECT place FROM chat WHERE desk_id = ? AND scope = ? AND state = 'thinking'", desk_id, scope
        )
        if row is not None:
            asked = tx.number(
                "SELECT MAX(place) FROM chat WHERE desk_id = ? AND scope = ? AND place < ?",
                desk_id, scope, row["place"],
            )  # fmt: skip
            tx.run("DELETE FROM chat WHERE desk_id = ? AND place IN (?, ?)", desk_id, row["place"], asked)
        tx.touch(desk_id)
    return {"stopped": 1}


def _routes(app: FastAPI, address: str, scope_of: Callable[[str], str]) -> None:
    """One chat's four routes; ``scope_of`` turns the address's business into its conversation."""

    @app.post(address, response_model=None)
    async def ask(body: Question, mine: Mine, world: W, request: Request, slug: str = "") -> Response | Json:
        return await _asked(world, mine, scope_of(slug), body, request)

    @app.get(f"{address}/conversation")
    async def conversation(mine: Mine, world: W, slug: str = "") -> Json:
        return _conversation(world, mine, scope_of(slug))

    @app.post(f"{address}/new")
    async def new(body: Empty, mine: Mine, world: W, slug: str = "") -> dict[str, bool]:
        del body
        await world.chat.clear(mine, scope_of(slug))
        return {"ended": True}

    @app.post(f"{address}/stop")
    async def stop(body: Empty, mine: Mine, world: W, slug: str = "") -> Json:
        del body
        return await _stop(world, mine, scope_of(slug))


def register(app: FastAPI) -> None:
    """The routes of every chat."""

    @app.post("/api/chat/asks/{ask_id}")
    async def answer_ask(ask_id: Id, body: AskAnswer, mine: Mine, world: W) -> dict[str, Any]:
        if body.answer == "always":
            raise HTTPException(403, "chat_allow.never_always")
        with world.store.tx() as tx:
            open_ = _open_asks(tx, mine)
            ask = next((one for one in open_ if one["id"] == ask_id), None)
            if ask is None:
                raise HTTPException(404, "chat_allow.unknown")
            state.keep(tx, mine, ASKS, [one for one in open_ if one is not ask])
        if datetime.fromisoformat(ask["ends"]) < world.clock():
            raise HTTPException(409, "chat_allow.expired")
        if body.answer == "deny":
            return {"verdict": "chat_allow.denied", "result": None}
        return _do(world, mine, ask)

    _routes(app, "/api/chat", lambda _: BOARD)
    _routes(app, "/api/workspaces/{slug}/chat", _scope)
