"""The chat beside every page: the Board's own (every business together) and one for each project.

The engine's chat answers (``desk.chat``): the same facts, checks and limits, and the same two doors, which
start work and prepare a reply. **Nothing here can approve, send, change the website, accept a lesson or
change a limit**: for those the answer names the page where the owner's own click does it. The Board's chat
also knows the sample businesses, and may only tell about them.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterable
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import Field

from desk import api
from desk.chat import Choice, Place, Refused
from desk.chat_facts import Facts, Known
from desk.limits import LimitError
from desk.portal import state
from desk.portal.live import chains, connected, pages, team, waits
from desk.portal.live.common import Body, Credential, Empty, Id, Json
from desk.portal.live.crew import ChatDoors, NoDoors, tasks
from desk.portal.live.roles import WORKERS, mission_of
from desk.portal.samples import LIVE, SAMPLES, daily, shown_on, story_of, views
from desk.portal.samples.shapes import figures
from desk.portal.samples.story import Story
from desk.store import Row, Tx, stamp
from desk.words import SHOP_ZONE, cleaned, day_text, shortened
from desk.world import Mine, W, World

BOARD = "board"
ASKS = "chat:asks"
MOST_ASKS, ASK_MINUTES = 10, 10
MAX_QUESTION = 1_000
MAX_USED, MAX_LABEL, MAX_ANSWER, MOST_TURNS = 8, 120, 4_000, 50
BEAT_SECONDS = 5.0  # a line now and then, so nothing between us closes a quiet connection
REOPEN_SECONDS = 20.0  # a page that is loaded again waits at most so long for the answer under way
LIMIT = "The demo's spending limit is reached, so I cannot answer now. Everything that is done already stays."
CAPPED = (
    f"{pages.NAME} may spend nothing more this month, so I asked no AI. You can set or raise its monthly cap "
    "on its Agents tab."
)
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
    "setup.unfinished": "The set-up is not finished yet. After it I can start the agents.",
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


# ---- what each chat knows


_HEALTH = {"ok": "all good", "warn": "needs a look", "alert": "urgent"}  # as the pages say it


def _look(lines: Iterable[Json]) -> tuple[str, ...]:
    """The businesses a page does not call all good, so that no answer calls them fine."""
    return tuple(line["name"] for line in lines if line["health"] != "ok")


def sample_facts(tx: Tx, desk_id: str, slug: str, now: datetime) -> list[Known]:
    """One sample business as facts: its line, its Overview, its agents, what waits and what they learned."""
    told = story_of(tx, desk_id, slug, now)
    line, team_page = views.summary(told), views.agents(told)
    name = line["name"]
    health = _HEALTH.get(line["health"], "unknown")

    def known(part: str, text: str, where: str) -> Known:
        return Known(f"{slug}{part}", text, where, SAMPLE_KIND)

    found = [
        known(
            "", f"{name} (a sample business: no agent works in it here): {line['summary']}; {health}.", name
        )
    ]
    for one in views.cards(told):
        said = " ".join(entry["text"] for entry in one["entries"])
        text = f"{name}, {one['title']}: {figures(one['metrics'])}. {said}"
        found.append(known(f":{one['id']}", text, f"{name}: {one['title']}"))
    if not any(one["id"] == "revenue" for one in views.cards(told)):
        found.append(
            known(":revenue", f"{name} has no payments connected, so there is no number for it.", name)
        )
    on = [agent["title"] for agent in team_page["agents"] if agent["enabled"]]
    spent = f"USD {team_page['spent_minor'] / 100:,.2f}"
    text = f"{name}, agents on ({len(on)}): {', '.join(on)}. Spent this month: {spent}."
    found.append(known(":agents", text, f"{name}: agents"))
    open_ = [one for one in views.proposals(told)["proposals"] if one["status"] == "proposed"]
    text = f"{name}, waiting for the owner: {views.waits(told).words()}."
    if open_:
        text += f" To approve: {'; '.join(str(one['server_tool'] or one['tool']) for one in open_)}."
    found.append(known(":waiting", text, f"{name}: what waits"))
    lines = " | ".join(one["line"] for one in daily.activity(told, told.clock.day(now))[:8]) or "nothing yet"
    found.append(known(":today", f"{name}, changes today: {lines}", f"{name}: today"))
    found.append(known(":yesterday", f"{name}, yesterday: {_yesterday(told)}", f"{name}: yesterday"))
    return found


def _yesterday(told: Story) -> str:
    """What a sample's agents did the day before, in one line."""
    day = told.clock.day(told.now) - timedelta(days=1)
    done = [task for task in told.tasks if told.clock.day(task.finished) == day]
    if not done:
        return "no agent finished a task."
    titles = "; ".join(  # every task that is counted is named
        f"{told.agent[task.role].title}: {task.answers[0].title if task.answers else 'nothing new'}"
        for task in done
    )
    return f"its agents finished {views.plural(len(done), 'task')}. {titles}."


def _own_facts(tx: Tx, desk_id: str, now: datetime) -> list[Known]:
    """The live business's connected samples with numbers, and what was done there yesterday."""
    found = [
        Known(f"connected:{pillar}", f"{pages.NAME}, {text}", "The Overview", "history")
        for pillar, text in connected.told(tx, desk_id).items()
    ]
    day = now.astimezone(SHOP_ZONE).date() - timedelta(days=1)
    lines = [one["line"] for one in pages.changes(tx, desk_id, day)[:12]]
    opened = tx.one("SELECT created_at FROM desks WHERE id = ?", desk_id)
    text = f"{pages.NAME}, yesterday: {' | '.join(lines) or 'nothing was done.'}"
    if not lines and opened is not None:
        at = datetime.fromisoformat(opened["created_at"]).astimezone(SHOP_ZONE)
        text += f" This demo was opened at {at:%H:%M} on {day_text(at.date())}."
    return [*found, Known("yesterday", text, "Yesterday", "history", outside=bool(lines))]


def _team_facts(tx: Tx, desk_id: str) -> list[Known]:
    """The live business's agents and what they were given lately."""
    lines = []
    for worker in WORKERS:
        times = team.schedule_of(tx, desk_id, worker)
        starts = f"starts by itself at {times['time']}" if times["on"] else "starts when asked, or in a chain"
        on = "on" if team.is_on(tx, desk_id, worker) else "off"
        lines.append(f"{worker.title} ({on}, {starts}): {mission_of(worker)}")
    orders = []
    for chain in chains.all_of(tx, desk_id):
        times = chain["schedule"]
        starts = (
            f"by itself at {times['time']} on {len(times['days'])} days a week" if times else "when asked"
        )
        going = len(chains.roles_now(tx, desk_id, chain))  # without the ones that are off
        orders.append(f"The chain {chain['name']} runs {going} of them in order, {starts}.")
    found = [Known("agents", f"The {len(WORKERS)} agents: {' '.join(lines)}", "The agents", "team")]
    if orders:  # the names were typed
        found.append(Known("chains", " ".join(orders), "The chains", "team", outside=True))
    recent = [task for task in tasks(tx, desk_id) if task["role"] != "scout"][:5]
    if recent:
        titles = {worker.role: worker.title for worker in WORKERS}
        said = " | ".join(
            f"{titles[task['role']]}, {task['state']}: {shortened(task['text'], 120)}" for task in recent
        )
        found.append(Known("tasks", f"Their newest tasks: {said}", "The agents' tasks", "team", outside=True))
    return found


def _businesses(every: list[Json], wait: waits.Waits) -> str:
    """How many businesses there are and how each stands, for the Board's chat."""
    each = "; ".join(f"{one['name']} ({one['summary']}): {_HEALTH[one['health']]}" for one in every)
    many = "1 business" if len(every) == 1 else f"{len(every)} businesses"
    text = (
        f"This is the Board's chat. The owner has {many} here: {each}. A business that needs a look is not "
        f"fine: say that it needs a look. The desk, its emails, orders, website, files and costs belong to "
        f"{pages.NAME}, where the agents work. What waits for the owner there: {wait.total} in all, of which "
        f"{wait.emails} emails left to a person, {wait.severe} of them severe."
    )
    if len(every) == 1:
        return text
    rest = "The other one is a sample" if len(every) == 2 else "The others are samples"
    return f"{text} {rest} to tell about."


def _known_facts(scope: str, clock: Callable[[], datetime]) -> Callable[[Tx, str, str], Facts]:
    def facts(tx: Tx, desk_id: str, question: str) -> Facts:
        now = clock()
        if scope in SAMPLES:
            line = views.summary(story_of(tx, desk_id, scope, now))
            return Facts(tuple(sample_facts(tx, desk_id, scope, now)), _look([line]))
        here = [
            *waits.known(tx, desk_id, question), *_team_facts(tx, desk_id), *_own_facts(tx, desk_id, now),
        ]  # fmt: skip
        own = pages.project(tx, desk_id, now)
        if scope != BOARD:
            return Facts(tuple(here), _look([own]))
        slugs = shown_on(tx, desk_id)
        every = [own, *(views.summary(story_of(tx, desk_id, slug, now)) for slug in slugs)]
        about = Known("businesses", _businesses(every, waits.waits(tx, desk_id)), "All businesses", "report")
        others = [one for slug in slugs for one in sample_facts(tx, desk_id, slug, now)]
        return Facts((about, *here, *others), _look(every))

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
        what = shortened(email["subject"], 120) if email else "that email"
        says = f"Prepare a reply to “{what}”, for your yes."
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
    if scope not in SAMPLES:  # these count in the live business's spend, so its owner's cap holds for them
        with world.store.tx() as tx:
            over = team.over_cap(tx, desk_id)
        if over is not None:
            return "", _plain_answer(wanted if wanted in _choices(world) else "claude", CAPPED)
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
        scope = scope_of(slug)
        if world.chat.busy_in(mine, scope):  # the page asks once, so an answer under way is waited for
            await world.chat.wait(mine, REOPEN_SECONDS)
        return _conversation(world, mine, scope)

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
