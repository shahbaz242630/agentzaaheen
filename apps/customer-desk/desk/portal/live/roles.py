"""The role library as the page lists it, and the four roles that really work in this demo.

The library is the platform's own starter role packs (``plugins/roles``), with one more: the demo's website
check is a job of its own, so it has a role of its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from agentzaaheen import plugins
from agentzaaheen.core.registry.roles import load_roles
from desk.shift import RunJob


@dataclass(frozen=True)
class Worker:
    """One agent of the live business: its role, and the engine's job and area behind it."""

    role: str
    title: str
    job: RunJob
    area: str
    starts_at: str  # its usual time, HH:MM in the shop's zone
    task: str  # its standing task
    uses_ai: bool


WORKERS: tuple[Worker, ...] = (
    Worker(
        "support-triage", "Customer Support", "inbox", "customers", "07:00",
        "Read every new email, sort it, look up the facts and prepare the replies for my yes.", uses_ai=True,
    ),
    Worker(
        "website-monitor", "Website Monitor", "website", "website", "07:10",
        "Read every page of the website, follow its links and compare its prices with the price list.",
        uses_ai=False,
    ),
    Worker(
        "content-writer", "Content Writer", "content", "marketing", "07:20",
        "Write one short post for the news page, only from the facts of the business.", uses_ai=True,
    ),
    Worker(
        "head-of-operations", "Head of Operations", "report", "analytics", "07:30",
        "Put the team's work together in one report: what was done, what waits for me, what was found.",
        uses_ai=False,
    ),
)  # fmt: skip
BY_ROLE = {worker.role: worker for worker in WORKERS}
BY_JOB = {worker.job: worker for worker in WORKERS}
BY_AREA = {worker.area: worker for worker in WORKERS}


_WEBSITE = {
    "id": "website-monitor", "title": "Website Monitor", "permission": "draft", "starts": "daily",
    "mission": "Read every page of the website, follow its links and compare its prices with the price list, "
    "and propose each fix for a person's yes.",
    "tools": ["website.read", "folder.search"],
}  # fmt: skip


@cache
def roles() -> list[dict[str, Any]]:
    """The library (``RoleChoice``): the platform's own starter roles, then the demo's website check."""
    folder = Path(plugins.__file__).parent / "roles"
    return [
        *(
            {
                "id": pack.id, "title": pack.title, "mission": pack.mission[:200],
                "permission": pack.permission, "tools": sorted(pack.tools), "starts": pack.starts,
            }
            for pack in load_roles(folder).offered
        ),
        _WEBSITE,
    ]  # fmt: skip


def mission_of(worker: Worker) -> str:
    """What this agent is for, from its role."""
    return next((str(role["mission"]) for role in roles() if role["id"] == worker.role), worker.task)
