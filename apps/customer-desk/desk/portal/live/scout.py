"""The scout on the Agents tab: a real look at the business, its advice, and the approval that sets it up."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import Field

from desk.abilities import LATER_AREAS
from desk.portal import state
from desk.portal.live import looks, team
from desk.portal.live.agents import MAX_CAP, Schedule
from desk.portal.live.common import HERE, Body, Empty, Id, Json, Signed, options, signed
from desk.portal.live.crew import SCOUT, crew_of, settle, tasks
from desk.portal.live.office import documents
from desk.portal.live.roles import BY_AREA, BY_ROLE
from desk.store import Tx, stamp
from desk.words import cleaned
from desk.world import Mine, W, World

SETUP = "live:setup"
MAX_BRIEF = 4_000
AREA_NAMES = {
    "code": "Code", "uptime": "Uptime and maintenance", "social": "Social media and ads",
    "tenders": "Tenders and quotations", "live_pricing": "Live pricing",
    "product_planning": "Product planning",
}  # fmt: skip
LINK_NAMES = {
    "mailbox": "a mailbox",
    "website": "a website",
    "orders": "an order book",
    "price_list": "a price list",
}


class Agent(Body):
    """An agent the setup adds, and when it starts by itself."""

    role_id: Id
    schedule: Schedule | None


class Setup(Body):
    """The whole setup, as the person sees it before the yes."""

    brief: str = Field(max_length=20_000)
    documents: list[str] = Field(max_length=12)
    agents: list[Agent] = Field(max_length=20)
    cap_minor: int = Field(ge=0, le=MAX_CAP)
    board: bool


class SetupBody(Body):
    """The setup alone, for the yes."""

    setup: Setup


class SignedSetup(Signed, SetupBody):
    """The setup with its yes."""


def _line(one: Json) -> str:
    return f'{one["text"]} It says: "{one["quote"]}".' if one["quote"] else str(one["text"])


def _brief(found: Json) -> str:
    """A draft from what stood the check, for the owner to correct."""
    result = found["result"]
    if not result["clear"]:
        return ""
    parts = [f"What the business is: {result['business']['text']}"]
    for name, title in (("runs_on", "What it runs on"), ("needs", "What needs doing")):
        if result[name]:
            parts.append(f"{title}:\n" + "\n".join(f"- {one['text']}" for one in result[name]))
    links = [LINK_NAMES[one["id"]] for one in found["links"] if one["id"] in LINK_NAMES]
    if links:
        parts.append(f"It has {', '.join(links)}.")
    parts.append("Always: nothing is sent, published or changed without the owner's yes.")
    return "\n\n".join(parts)[:2_500]


def report(found: Json) -> Json:
    """The scout's advice as the page reads it (``ScoutReport``)."""
    result = found["result"]
    areas = {one["id"]: one for one in found["areas"]}
    roles = []
    for area, worker in BY_AREA.items():
        why = areas.get(area)
        roles.append({
            "role_id": worker.role, "title": worker.title, "recommend": why is not None,
            "reason": _line(why)[:400] if why else "Nothing in the documents points to this.",
            "files": [why["file"]] if why else [], "removed_files": 0, "downgraded": False,
        })  # fmt: skip
    summary = "The documents do not show yet what the business is."
    if result["clear"]:
        needs = " ".join(one["text"] for one in result["needs"][:3])
        summary = f"{result['business']['text']} {needs}".strip()
    dropped = result["dropped"]
    notes = [
        "Every statement was looked up in its document; "
        + (f"{dropped} did not stand there and had to go." if dropped else "all of them stand there."),
        *(
            f"{AREA_NAMES[one['id']]} would fit too, but does not run in this demo. {one['text']}"
            for one in found["suggested"]
            if one["id"] in LATER_AREAS
        ),
        *([f"It would help to have: {'; '.join(result['missing'])}"] if result["missing"] else []),
    ]
    named = {one["file"] for part in ("runs_on", "needs") for one in result[part]} | {
        one["file"] for one in [*found["areas"], *found["links"]]
    }
    return {
        "summary": summary[:600], "roles": roles, "not_reviewed": [], "suggested_providers": [],
        "notes": notes, "brief": _brief(found), "documents": sorted(named)[:12],
    }  # fmt: skip


def view(tx: Tx, desk_id: str) -> Json:
    """The newest look (``ScoutView``)."""
    task = next((one for one in tasks(tx, desk_id) if one["role"] == SCOUT), None)
    found = looks.found(tx, desk_id)
    shown: Json = {
        "connected": True, "state": "none", "stage": None, "repo": None, "branch": None, "started_at": None,
        "finished_at": None, "reason": None, "report": None, "attempt": None,
    }  # fmt: skip
    if task is None:
        return shown
    shown["started_at"] = task["started_at"] or task["asked_at"]
    if task["state"] in {"queued", "running"}:
        return {**shown, "state": "running", **_progress(tx, desk_id, task)}
    shown["finished_at"] = task["finished_at"]
    if task["state"] == "finished" and found is not None:
        return {**shown, "state": "done", "stage": "finished", "report": report(found)}
    limit = tx.one(
        "SELECT detail FROM job_steps WHERE desk_id = ? AND job = 'scout' AND kind = 'stop' "
        "ORDER BY id DESC LIMIT 1",
        desk_id,
    )  # fmt: skip
    money = limit is not None and str(limit["detail"] or "").startswith("limit.")
    reason = (
        "scout.interrupted"
        if task["code"] == "task.interrupted"
        else "scout.limit"
        if money
        else "scout.bad_answer"
    )
    return {**shown, "state": "failed", "reason": reason}


def _progress(tx: Tx, desk_id: str, task: Json) -> Json:
    """Where a running look is, from its own steps."""
    since = task["started_at"] or task["asked_at"]
    steps = tx.all(
        "SELECT kind, text FROM job_steps WHERE desk_id = ? AND job = 'scout' AND at >= ? ORDER BY id",
        desk_id, since,
    )  # fmt: skip
    kinds = [step["kind"] for step in steps]
    tries = 1 + kinds.count("check")
    return {"stage": "thinking" if "read" in kinds else "reading", "attempt": min(tries, 3)}


def approved(tx: Tx, desk_id: str) -> Json | None:
    """The setup the owner approved: its brief, its documents and when."""
    kept: Json | None = state.read(tx, desk_id, SETUP)
    return kept


def _setup_page(tx: Tx, desk_id: str) -> Json:
    kept = approved(tx, desk_id)
    shown = None if kept is None else {key: kept[key] for key in ("brief", "documents", "set_at")}
    return {
        "connected": True, "approved": shown, "may_approve": True, "may_board": True, "claude_key": True,
        "zone": team.ZONE, "taken": [], "unserved": [], "latest_here": None,
        "free": [f"{20 + n // 3}:{n % 3 * 20:02d}" for n in range(12)],
    }  # fmt: skip


def _checked(tx: Tx, desk_id: str, wanted: Setup) -> Setup:
    """The setup with its words made clean, or the page's code for what is wrong."""
    brief = cleaned(wanted.brief).strip()
    if not 1 <= len(brief) <= MAX_BRIEF:
        raise HTTPException(422, "setup.bad_brief")
    if set(wanted.documents) - set(documents(tx, desk_id)):
        raise HTTPException(422, "setup.bad_documents")
    roles = [agent.role_id for agent in wanted.agents]
    if len(set(roles)) != len(roles) or any(team.known_role(role) is None for role in roles):
        raise HTTPException(422, "setup.bad_agents")
    if wanted.cap_minor == 0:
        raise HTTPException(422, "setup.bad_cap")
    return wanted.model_copy(update={"brief": brief})


def _set_up(tx: Tx, desk_id: str, world: World, wanted: Setup) -> None:
    now = world.clock()
    team.set_project(tx, desk_id, enabled=True, cap=wanted.cap_minor)
    for agent in wanted.agents:
        worker = BY_ROLE[agent.role_id]  # known: the set-up was checked
        team.set_agent(tx, desk_id, worker, enabled=True, cap=team.agent_cap(tx, desk_id, worker))
        chosen: dict[str, Any] = team.schedule_of(tx, desk_id, worker)
        times = {**chosen, "on": False} if agent.schedule is None else agent.schedule.model_dump()
        team.set_schedule(tx, desk_id, worker, times, now)
    state.keep(tx, desk_id, SETUP, {
        "brief": wanted.brief, "documents": wanted.documents, "board": wanted.board, "set_at": stamp(now),
    })  # fmt: skip
    tx.history(desk_id, now, "you", "You approved the project's setup: its brief, its agents and its cap.")


def register(app: FastAPI) -> None:
    """The scout's routes and the setup's."""

    @app.get(f"{HERE}/scout")
    async def look(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            settle(tx, mine, world)
            return view(tx, mine)

    @app.post(f"{HERE}/scout")
    async def ask(body: Empty, mine: Mine, world: W) -> Json:
        del body
        crew_of(world).look(mine)
        with world.store.tx() as tx:
            return view(tx, mine)

    @app.get(f"{HERE}/setup")
    async def setup(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            return _setup_page(tx, mine)

    @app.post(f"{HERE}/setup/options")
    async def setup_yes(body: SetupBody, mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            wanted = _checked(tx, mine, body.setup)
            names = ", ".join(BY_ROLE[agent.role_id].title for agent in wanted.agents)
            says = (
                f"Set this project up with exactly this brief and a monthly cap of "
                f"USD {wanted.cap_minor / 100:.2f}"
                f"{', and switch on ' + names if names else ''}?"
            )
            return options(tx, mine, world.clock(), action="setup", about=wanted.model_dump(), says=says)

    @app.put(f"{HERE}/setup")
    async def approve(body: SignedSetup, mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            wanted = _checked(tx, mine, body.setup)
            signed(tx, mine, world.clock(), action="setup", about=wanted.model_dump(),
                   credential=body.credential, failed="setup.passkey_failed")  # fmt: skip
            _set_up(tx, mine, world, wanted)
            return _setup_page(tx, mine)
