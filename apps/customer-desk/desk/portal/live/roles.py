"""The role library as the page lists it, and the four roles that really work in this demo.

The library is the one every business here shares (``samples.roles``, from ``plugins/roles``), with one
more: the demo's website check is a job of its own, so it has a role of its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from desk.portal.samples.roles import ROLES as SAMPLE_ROLES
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
    uses_ai: bool  # its job cannot be done without one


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


ROLES: tuple[dict[str, Any], ...] = (*SAMPLE_ROLES, _WEBSITE)


def mission_of(worker: Worker) -> str:
    """What this agent is for, from its role."""
    return next((str(role["mission"]) for role in ROLES if role["id"] == worker.role), worker.task)
