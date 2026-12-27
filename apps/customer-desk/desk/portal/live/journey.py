"""The set-up as its page reads it: the step, the scout, the team, the pillars, and the first round.

The steps themselves are ``desk.setup`` and its routes in ``desk.api``. This only shows them, so a page
that is loaded again comes back to the right step.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from fastapi import FastAPI, HTTPException

from desk import setup
from desk.abilities import AREAS, LATER_AREAS, PILLARS, WORKING_AREAS, Pillar
from desk.portal.live import chains, progress, team
from desk.portal.live.common import Json
from desk.portal.live.crew import settle, tasks
from desk.portal.live.roles import BY_AREA, BY_ROLE, WORKERS
from desk.portal.live.waits import waits
from desk.portal.samples import SAMPLES, shown_on
from desk.portal.samples.parts import Business
from desk.scout import sample_documents
from desk.store import Row, Tx
from desk.world import Mine, W, World

_AREA = {area.id: area for area in AREAS}
_ENDED = {"running": "working", "finished": "done", "stopped": "failed"}  # a chain's words, and the page's


def _scout(tx: Tx, desk_id: str, world: World, row: Row, found: Json | None) -> Json:
    """Where the look is. ``error`` is a code the Agents tab has words for too."""
    job = tx.one("SELECT state FROM jobs WHERE desk_id = ? AND job = 'scout'", desk_id)
    state = "idle" if job is None or job["state"] == "new" else str(job["state"])
    if world.runner.running(desk_id) and row["stage"] != "workspace":  # nothing else runs before it
        state = "working"
    elif row["stage"] == "scout" and state != "failed":  # a restart ended it
        return {"state": "failed", "error": "scout.interrupted", "about": None, "dropped": 0}
    error = None
    if state == "failed":
        stop = tx.one(
            "SELECT detail FROM job_steps WHERE desk_id = ? AND job = 'scout' AND kind = 'stop' "
            "ORDER BY id DESC LIMIT 1",
            desk_id,
        )  # fmt: skip
        money = stop is not None and str(stop["detail"] or "").startswith("limit.")
        error = "scout.limit" if money else "scout.bad_answer"
    business = None if found is None else found["business"]
    return {
        "state": state, "error": error, "about": None if business is None else business["text"],
        "dropped": 0 if found is None else found["dropped"],
    }  # fmt: skip


def _team(tx: Tx, desk_id: str, row: Row) -> list[Json]:
    kept = {one["area"]: one for one in tx.all("SELECT * FROM team WHERE desk_id = ?", desk_id)}
    return [
        {
            "area": area, "agent": BY_AREA[area].title, "what": _AREA[area].what,
            "on": row["stage"] != "welcome" and bool(kept[area]["is_on"]),
            **{key: kept[area][key] for key in ("reason", "quote", "file")},
        }
        for area in WORKING_AREAS
    ]  # fmt: skip


def _suggested(found: Json | None) -> list[Json]:
    return [
        {
            "area": one["id"], "name": _AREA[one["id"]].name, "label": LATER_AREAS[one["id"]],
            "reason": one["text"], "quote": one["quote"] or None, "file": one["file"],
        }
        for one in (found or {}).get("suggested", [])
    ]  # fmt: skip


def _pillar(pillar: Pillar, chosen: dict[str, str]) -> Json:
    return {
        "id": pillar.id, "name": pillar.name, "what": pillar.what,
        "works_here": pillar.turns_on is not None, "connected": chosen.get(pillar.id),
        "options": [
            {"id": one.id, "name": one.name, "what": one.what, "guide": list(one.guide), "soon": one.soon}
            for one in pillar.options
        ],
    }  # fmt: skip


def _sample(about: Business, shown: tuple[str, ...]) -> Json:
    """A business the owner may add to look at."""
    return {
        "id": about.id, "name": about.name, "kind": about.summary,
        "team": [agent.title for agent in about.agents if agent.on], "added": about.id in shown,
    }  # fmt: skip


def _why(task: Json | None) -> str | None:
    """Why the newest round stopped, in the words its agent's own page has."""
    if task is None or task["state"] != "failed":
        return None
    if task["code"] == "task.interrupted":
        return "The demo was started again in the middle of it."
    return str(task["answers"][0]["body"]) if task["answers"] else None


def first_round(tx: Tx, desk_id: str) -> Json:
    """The newest full round, in the numbers the project's own pages show."""
    chain_id = team.made_id(desk_id, chains.FULL)
    chain = chains.one(tx, desk_id, chain_id)
    ran = None if chain is None else chain["last_run"]
    steps = len(WORKERS) if chain is None else len(chains.roles_now(tx, desk_id, chain))
    shown: Json = {
        "state": "never", "step": 0, "steps": steps,
        "agent": None, "chain_id": None if chain is None else chain_id, "reason": None,
        "areas": [],  # who set out in it: an agent added since did not work in it
        "run": None, "progress": 0.0, "next": 0.0, "recent": [],
        **dict.fromkeys(
            ("emails_read", "replies_waiting", "left_to_you", "website_faults", "faults_left",
             "posts_waiting"),
            0,
        ),
    }  # fmt: skip
    if chain is None or ran is None:
        return shown
    kept = tasks(tx, desk_id)
    newest = next((one for one in kept if (one["chain"] or {}).get("id") == chain_id), None)
    at_work = None
    # Kept with the chain, for its tasks are forgotten in time.
    went = chain.get("went") or (None if newest is None else newest["chain"].get("roles") or chain["roles"])
    if went is not None:
        shown["steps"], shown["areas"] = len(went), [BY_ROLE[role].area for role in went]
    if newest is not None:
        at_work = BY_ROLE[newest["role"]].title if ran["state"] == "running" else None
        shown |= progress.of_round(tx, desk_id, kept, newest)
    if ran["state"] == "finished":
        shown |= progress.DONE
    wait = waits(tx, desk_id)
    return {
        **shown, "state": _ENDED[ran["state"]], "step": ran["step"], "agent": at_work,
        "reason": _why(newest) if ran["state"] == "stopped" else None,
        "emails_read": tx.number(
            "SELECT COUNT(*) FROM emails WHERE desk_id = ? AND level IS NOT NULL", desk_id
        ),
        "website_faults": tx.number("SELECT COUNT(*) FROM findings WHERE desk_id = ?", desk_id),
        "faults_left": tx.number(
            "SELECT COUNT(*) FROM findings WHERE desk_id = ? AND state != 'fixed'", desk_id
        ),
        "replies_waiting": wait.replies, "left_to_you": wait.emails, "posts_waiting": wait.posts,
    }  # fmt: skip


def view(tx: Tx, desk_id: str, world: World) -> dict[str, Any]:
    """Everything the set-up's page and the strip above the app show."""
    row = tx.one("SELECT * FROM setup WHERE desk_id = ?", desk_id)
    if row is None:
        raise LookupError(desk_id)
    found: Json | None = None if row["result"] is None else json.loads(row["result"])
    chosen, shown = setup.pillars_of(tx, desk_id), shown_on(tx, desk_id)
    offered = SAMPLES.values() if row["stage"] == "workspace" else ()  # the window on Home names them
    return {
        "stage": row["stage"],
        "brought": None if row["what"] is None else {"what": row["what"], "how": row["how"]},
        "documents": [name for name, _ in sample_documents(tx, desk_id)],
        "scout": _scout(tx, desk_id, world, row, found),
        "team": _team(tx, desk_id, row),
        "suggested": _suggested(found),
        "pillars": [_pillar(pillar, chosen) for pillar in PILLARS],
        "others": set(SAMPLES) <= set(shown),
        "samples": [_sample(one.about, shown) for one in offered],
        "round": first_round(tx, desk_id),
    }


def register(app: FastAPI) -> None:
    """The one read, and the sample businesses the owner adds; the other steps are in ``desk.api``."""

    @app.get("/api/setup")
    async def read(mine: Mine, world: W) -> dict[str, Any]:
        with world.store.tx() as tx:
            settle(tx, mine, world)
            return view(tx, mine, world)

    def add(world: World, mine: str, slugs: Iterable[str]) -> None:
        with world.store.tx() as tx:
            setup.add_samples(tx, mine, {slug: SAMPLES[slug].about.name for slug in slugs}, world.clock())

    @app.post("/api/setup/others", status_code=204)
    async def others(mine: Mine, world: W) -> None:
        """All that are not there yet."""
        add(world, mine, SAMPLES)

    @app.post("/api/setup/others/{business}", status_code=204)
    async def one(business: str, mine: Mine, world: W) -> None:
        if business not in SAMPLES:
            raise HTTPException(404, "workspace.unknown")
        add(world, mine, (business,))
