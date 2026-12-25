"""The live business's agents: who they are, whether each is on, what each may spend, and when each starts.

On and off is the engine's own switch (``team``), so an agent that is off really does not run. The rest is
what the owner chose on the page, kept with the desk.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from desk.config import MICRO
from desk.limits import usage_of
from desk.portal import state
from desk.portal.live.roles import BY_ROLE, WORKERS, Worker
from desk.store import Tx
from desk.words import SHOP_ZONE

ZONE = "Asia/Dubai"
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
AGENTS, SCHEDULES, TOLD = "live:agents", "live:schedules", "live:told"
PROJECT_CAP, AGENT_CAP = 300, 150  # US cents, until the owner says otherwise
MICRO_PER_CENT = MICRO // 100


def made_id(desk_id: str, name: str) -> str:
    """An id for something that has no row of its own. Another desk's never fits here."""
    return str(uuid5(NAMESPACE_URL, f"{desk_id}/{name}"))


def agent_id(desk_id: str, worker: Worker) -> str:
    """The id of one of this desk's agents."""
    return made_id(desk_id, f"agent/{worker.role}")


def worker_of(desk_id: str, wanted: str) -> Worker | None:
    """This desk's agent with this id."""
    return next((worker for worker in WORKERS if agent_id(desk_id, worker) == wanted), None)


def cents(micro: int) -> int:
    """Micro-dollars as whole cents; anything spent at all is at least one."""
    return max(1, round(micro / MICRO_PER_CENT)) if micro > 0 else 0


# ---- switches and caps


def _chosen(tx: Tx, desk_id: str) -> dict[str, Any]:
    kept: dict[str, Any] = state.read(tx, desk_id, AGENTS) or {}
    return kept


def paused(tx: Tx, desk_id: str) -> bool:
    """Whether the owner paused all agents of the project."""
    return bool(_chosen(tx, desk_id).get("paused", False))


def project_cap(tx: Tx, desk_id: str) -> int | None:
    """The project's monthly cap in cents."""
    cap: int | None = _chosen(tx, desk_id).get("cap", PROJECT_CAP)
    return cap


def agent_cap(tx: Tx, desk_id: str, worker: Worker) -> int | None:
    """One agent's monthly cap in cents."""
    cap: int | None = _chosen(tx, desk_id).get(f"cap:{worker.role}", AGENT_CAP)
    return cap


def is_on(tx: Tx, desk_id: str, worker: Worker) -> bool:
    """Whether this agent is switched on."""
    return bool(tx.number("SELECT is_on FROM team WHERE desk_id = ? AND area = ?", desk_id, worker.area))


def set_project(tx: Tx, desk_id: str, *, enabled: bool, cap: int | None) -> None:
    """The project's own switch and cap."""
    state.keep(tx, desk_id, AGENTS, {**_chosen(tx, desk_id), "paused": not enabled, "cap": cap})


def set_agent(tx: Tx, desk_id: str, worker: Worker, *, enabled: bool, cap: int | None) -> None:
    """One agent's switch and cap."""
    tx.run("UPDATE team SET is_on = ? WHERE desk_id = ? AND area = ?", int(enabled), desk_id, worker.area)
    state.keep(tx, desk_id, AGENTS, {**_chosen(tx, desk_id), f"cap:{worker.role}": cap})


def spent(tx: Tx, desk_id: str, worker: Worker | None = None) -> int:
    """What one agent, or everything on the desk, cost so far, in cents."""
    if worker is None:
        return cents(usage_of(tx, desk_id).micro)
    told = int((state.read(tx, desk_id, TOLD) or {}).get(worker.role, 0))
    if worker.job == "inbox":
        return cents(told + tx.number("SELECT SUM(cost_micro) FROM emails WHERE desk_id = ?", desk_id))
    job = "SELECT cost_micro FROM jobs WHERE desk_id = ? AND job = ?"
    return cents(told + tx.number(job, desk_id, worker.job))


def add_told(tx: Tx, desk_id: str, worker: Worker, micro: int) -> None:
    """Count what this agent's answer to a typed task cost; its job counts its own."""
    kept = state.read(tx, desk_id, TOLD) or {}
    state.keep(tx, desk_id, TOLD, {**kept, worker.role: int(kept.get(worker.role, 0)) + micro})


def over_cap(tx: Tx, desk_id: str, worker: Worker | None = None) -> str | None:
    """The page's code when no money may be spent now by the project, or by this agent."""
    caps = [(project_cap(tx, desk_id), spent(tx, desk_id), "run.no_workspace_cap", "run.workspace_cap_used")]
    if worker is not None:
        mine = agent_cap(tx, desk_id, worker), spent(tx, desk_id, worker)
        caps.append((*mine, "run.no_agent_cap", "run.agent_cap_used"))
    for cap, used, none, over in caps:
        if cap is None or used >= cap:
            return none if cap is None else over
    return None


def refusal(tx: Tx, desk_id: str, worker: Worker) -> str | None:
    """Why this agent may not start now, as the page's own code, or ``None``.

    The report costs nothing, so no cap stops it. The website check may ask the AI about a new price list, so
    the owner's caps count for it too.
    """
    if paused(tx, desk_id):
        return "run.workspace_off"
    if not is_on(tx, desk_id, worker):
        return "run.agent_off"
    return None if worker.job == "report" else over_cap(tx, desk_id, worker)


def _model(worker: Worker, model: str) -> str:
    if worker.uses_ai:
        return model
    needs = "a new price list and your own questions" if worker.job == "website" else "your own questions"
    return f"Fixed rules do the job; {needs}: {model}"


def page(tx: Tx, desk_id: str, model: str) -> dict[str, Any]:
    """The project's agents (``WorkspaceAgents``). ``model``: what answers for those that use an AI."""
    return {
        "enabled": not paused(tx, desk_id),
        "cap_minor": project_cap(tx, desk_id),
        "spent_minor": spent(tx, desk_id),
        "agents": [
            {
                "id": agent_id(desk_id, worker), "role_id": worker.role, "title": worker.title,
                "enabled": is_on(tx, desk_id, worker),
                "model": _model(worker, model),
                "cap_minor": agent_cap(tx, desk_id, worker), "spent_minor": spent(tx, desk_id, worker),
                "newer_version": False, "tools": [],
            }
            for worker in WORKERS
        ],
        "switches": True,
    }  # fmt: skip


# ---- schedules


def schedule_of(tx: Tx, desk_id: str, worker: Worker) -> dict[str, Any]:
    """When this agent starts by itself: what the owner chose. Else not: the full round has it."""
    chosen = (state.read(tx, desk_id, SCHEDULES) or {}).get(worker.role)
    return chosen or {"time": worker.starts_at, "days": list(DAYS), "task": worker.task, "on": False}


def set_schedule(tx: Tx, desk_id: str, worker: Worker, schedule: dict[str, Any], now: datetime) -> None:
    """Keep one agent's schedule. It counts from now on, never for a time already gone."""
    kept = state.read(tx, desk_id, SCHEDULES) or {}
    state.keep(
        tx, desk_id, SCHEDULES, {**kept, worker.role: {**schedule, "since": now.isoformat()}}, new=True
    )


def schedules(tx: Tx, desk_id: str) -> dict[str, Any]:
    """Every agent's schedule (``AgentSchedulesOut``)."""
    fields = ("time", "days", "task", "on")
    return {
        "connected": True,
        "schedules": [
            {"agent_id": agent_id(desk_id, worker), **{key: found[key] for key in fields}}
            for worker in WORKERS
            for found in [schedule_of(tx, desk_id, worker)]
        ],
        "zone": ZONE,
        "may_change": True,
    }


def last_due(schedule: dict[str, Any], now: datetime) -> datetime | None:
    """The newest moment this schedule named, at most a day ago."""
    here = now.astimezone(SHOP_ZONE)
    at = time.fromisoformat(schedule["time"])
    for day in (here.date(), here.date() - timedelta(days=1)):
        moment = _at(day, at)
        if DAYS[day.weekday()] in schedule["days"] and moment <= now < moment + timedelta(days=1):
            return moment
    return None


def _at(day: date, at: time) -> datetime:
    return datetime.combine(day, at, tzinfo=SHOP_ZONE)


def known_role(role: str) -> Worker | None:
    """One of the four roles that work here."""
    return BY_ROLE.get(role)
