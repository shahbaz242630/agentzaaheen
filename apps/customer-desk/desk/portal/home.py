"""Home and Logs: every project together, as the owner sees them."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from desk.portal.data import empty
from desk.world import Mine

READS = (
    "notifications", "summaries", "summaries/days", "briefings", "briefings/days", "activity", "logs",
    "archived", "standby", "github/repos",
)  # fmt: skip


def register(app: FastAPI) -> None:
    """The routes of Home and Logs."""

    def still_empty(name: str) -> None:
        @app.get(f"/api/{name}", name=name)
        async def read(mine: Mine) -> Any:  # noqa: ANN401  # JSON
            del mine
            return empty(name)

    for name in READS:
        still_empty(name)
