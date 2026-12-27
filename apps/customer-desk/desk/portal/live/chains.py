"""Chains: agents that work one after the other, and the results they and the agents' own times leave.

A result waits for the owner's decision on the Proposals tab. Deciding sends nothing: what a chain's agents
wrote for the world outside are proposals of their own, each with its own yes.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import uuid4

from desk.portal import state
from desk.portal.live import team
from desk.portal.live.roles import BY_ROLE, WORKERS
from desk.store import Tx, stamp

CHAINS, RESULTS = "live:chains", "live:result:"
FULL = "chain/full"  # what the full round's id is made from
MOST_CHAINS, MOST_RESULTS = 6, 15
FULL_ROUND = "The full round"
NOT_REVIEWED = (
    "The Board does not read this one: fixed rules put it together from the records. What the agents wrote "
    "has its own note."
)

DRAFTS_REVIEWED = (
    "The Board reads each draft by itself, not this summary of them. What it said is on the Messages tab."
)

type Chain = dict[str, Any]


def all_of(tx: Tx, desk_id: str) -> list[Chain]:
    """This desk's chains; a fresh desk has one with every agent in it."""
    kept: list[Chain] | None = state.read(tx, desk_id, CHAINS)
    if kept is not None:
        return kept
    return [{
        "id": team.made_id(desk_id, FULL), "name": FULL_ROUND,
        "task": "Look after the business: sort the inbox, check the website, write a post, then report.",
        "roles": [worker.role for worker in WORKERS], "state": "on", "last_run": None,
        "schedule": {"time": "07:00", "days": list(team.DAYS)},
    }]  # fmt: skip


def one(tx: Tx, desk_id: str, chain_id: str) -> Chain | None:
    """One chain of this desk."""
    return next((chain for chain in all_of(tx, desk_id) if chain["id"] == chain_id), None)


def roles_now(tx: Tx, desk_id: str, chain: Chain) -> list[str]:
    """Who works when this chain starts now.

    The full round is the owner's team, so it goes with the agents that are on. A chain the owner made names
    its agents itself: all of them, or it does not start.
    """
    if chain["id"] != team.made_id(desk_id, FULL):
        return list(chain["roles"])
    return [role for role in chain["roles"] if team.is_on(tx, desk_id, BY_ROLE[role])] or list(chain["roles"])


def keep(tx: Tx, desk_id: str, chain: Chain, *, new: bool = False) -> None:
    """Keep a chain. ``new``: with words the owner has just written."""
    kept = all_of(tx, desk_id)
    known = any(old["id"] == chain["id"] for old in kept)
    changed = [chain if old["id"] == chain["id"] else old for old in kept] if known else [*kept, chain]
    state.keep(tx, desk_id, CHAINS, changed, new=new)
    tx.touch(desk_id)


def remove(tx: Tx, desk_id: str, chain_id: str) -> None:
    """Take a chain away. Its results stay."""
    state.keep(tx, desk_id, CHAINS, [chain for chain in all_of(tx, desk_id) if chain["id"] != chain_id])
    tx.touch(desk_id)


def ran(  # noqa: PLR0913, PLR0917  # one field each
    tx: Tx, desk_id: str, chain_id: str, said: str, step: int, now: datetime, went: list[str] | None = None
) -> None:
    """Note how far a chain's newest run is. ``went``: at its start, the roles that set out."""
    if (chain := one(tx, desk_id, chain_id)) is not None:
        if went is not None:
            chain = {**chain, "went": went}
        keep(tx, desk_id, {**chain, "last_run": {"state": said, "step": step, "at": stamp(now)}})


def page(tx: Tx, desk_id: str) -> dict[str, Any]:
    """The chains as the page reads them (``ChainsOut``)."""
    newest: dict[str, dict[str, Any]] = {}
    for result in reversed(results(tx, desk_id)):
        if result["chain_id"] is not None:
            newest[result["chain_id"]] = review(result)
    return {
        "connected": True,
        "chains": [
            {
                **{key: chain[key] for key in ("id", "name", "task", "state", "last_run")},
                "steps": [
                    {"agent_id": team.agent_id(desk_id, BY_ROLE[role]), "title": BY_ROLE[role].title}
                    for role in roles_now(tx, desk_id, chain)
                ],
                "schedule": None
                if chain["schedule"] is None
                else {key: chain["schedule"][key] for key in ("time", "days")},
                "last_review": newest.get(chain["id"]),
            }
            for chain in all_of(tx, desk_id)
        ],
        "zone": team.ZONE, "may_run": True, "may_pause": True, "may_change": True,
    }  # fmt: skip


# ---- results


def results(tx: Tx, desk_id: str) -> list[dict[str, Any]]:
    """The results kept, the newest first."""
    names = tx.all(
        "SELECT name FROM portal WHERE desk_id = ? AND substr(name, 1, ?) = ?", desk_id, len(RESULTS), RESULTS
    )
    found = [state.read(tx, desk_id, row["name"]) for row in names]
    return sorted(found, key=lambda result: (result["at"], result["n"]), reverse=True)


def keep_result(tx: Tx, desk_id: str, task: dict[str, Any], chain: Chain | None, now: datetime) -> None:
    """Keep what a finished chain, or an agent at its own time, made. ``task``: the last one."""
    worker, kept = BY_ROLE[task["role"]], results(tx, desk_id)
    for old in kept[MOST_RESULTS - 1 :]:
        tx.run("DELETE FROM portal WHERE desk_id = ? AND name = ?", desk_id, RESULTS + old["id"])
    result = {
        "id": str(uuid4()), "n": 1 + max((old["n"] for old in kept), default=0),
        "kind": "agent" if chain is None else "chain", "chain_id": None if chain is None else chain["id"],
        "agent_id": team.agent_id(desk_id, worker) if chain is None else None,
        "task": task["text"] if chain is None else chain["task"],
        "chain_name": worker.title if chain is None else chain["name"],
        "chain_run": task["id"] if chain is None else task["chain"]["run"], "drafts": worker.uses_ai,
        "answers": [{"title": one["title"], "body": one["body"]} for one in task["answers"]],
        "at": stamp(now), "decision": None, "decided_at": None,
    }  # fmt: skip
    state.keep(tx, desk_id, RESULTS + result["id"], result)
    tx.touch(desk_id)


def review(result: dict[str, Any]) -> dict[str, Any]:
    """The Board's note on a result (``ReviewOut``): the Board reads drafts, not reports, and this says so."""
    return {
        "verdict": None, "summary": None, "points": [], "skipped": "review.none",
        "reason": DRAFTS_REVIEWED if result.get("drafts") else NOT_REVIEWED,
        "model": None, "cost_usd": "0", "at": result["at"], "decision": result["decision"],
        "decided_by": None if result["decision"] is None else "You", "decided_at": result["decided_at"],
    }  # fmt: skip


def undecided(tx: Tx, desk_id: str) -> int:
    """How many results wait for the owner's decision."""
    return sum(result["decision"] is None for result in results(tx, desk_id))


def results_page(tx: Tx, desk_id: str) -> dict[str, Any]:
    """The results as the page reads them (``ChainResults``).

    A reply or a post is not one of them: it is a proposal, listed once, and what the Board said to it is on
    the Messages tab.
    """
    kept = results(tx, desk_id)
    fields = ("id", "kind", "chain_id", "agent_id", "task", "chain_name", "chain_run", "answers")
    return {
        "connected": True,
        "undecided": undecided(tx, desk_id),
        "results": [
            {**{key: result[key] for key in fields}, "tainted": False, "review": review(result)}
            for result in kept
        ],
    }


def decide(tx: Tx, desk_id: str, result_id: str, decision: str, now: datetime) -> str | None:
    """The owner's decision, once. The code of a refusal, or ``None``."""
    result = next((one for one in results(tx, desk_id) if one["id"] == result_id), None)
    if result is None:
        return "chain_result.unknown"
    if result["decision"] is not None:
        return "chain_result.decided"
    state.keep(tx, desk_id, RESULTS + result_id, {**result, "decision": decision, "decided_at": stamp(now)})
    said = "accepted" if decision == "accepted" else "set aside"
    tx.history(desk_id, now, "you", f"You {said} the result of {result['chain_name']}.")
    return None
