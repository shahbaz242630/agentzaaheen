"""A project's own pages: Overview, Proposals, Daily summary, Tech stack, Agents, Messages, Folders."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException

from desk.portal import live
from desk.portal.data import empty
from desk.portal.samples import LIVE, SAMPLES
from desk.world import Mine, W

READS = (
    "agents", "agent-status", "proposals", "board", "board/email-reports", "chains", "chain-results",
    "agent-schedules", "scout", "setup", "profile", "folders", "emails-waiting", "email-drafts",
    "email-draft-grants", "summaries", "summaries/days", "activity", "left-laptop",
)  # fmt: skip


def known(slug: str) -> str:
    """The business, or 404."""
    if slug != LIVE and slug not in SAMPLES:
        raise HTTPException(404, "workspace.unknown")
    return slug


def register(app: FastAPI) -> None:
    """Every project's routes."""

    @app.get("/api/workspaces")
    async def every(mine: Mine, world: W) -> list[dict[str, Any]]:
        now = world.clock()
        with world.store.tx() as tx:
            first = live.project(tx, mine, now)
        return [first, *(sample.project(now) for sample in SAMPLES.values())]

    @app.get("/api/workspaces/{slug}")
    async def one(slug: str, mine: Mine, world: W) -> dict[str, Any]:
        now = world.clock()
        if known(slug) == LIVE:
            with world.store.tx() as tx:
                return {"project": live.project(tx, mine, now), "cards": live.cards(tx, mine, now)}
        return {"project": SAMPLES[slug].project(now), "cards": SAMPLES[slug].cards(now)}

    def still_empty(name: str) -> None:
        @app.get(f"/api/workspaces/{{slug}}/{name}", name=name)
        async def read(slug: str, mine: Mine) -> Any:  # noqa: ANN401  # JSON
            del mine
            known(slug)
            return empty(f"W/{name}")

    for name in READS:
        still_empty(name)
