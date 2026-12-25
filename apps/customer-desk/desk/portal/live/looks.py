"""The scout's advice, taken out of the engine's own journey.

The engine's scout sets the team it found, because on the first page the next step is to approve it. On the
real dashboard the scout only reads and advises: nothing changes until the owner signs the set-up. So the
choices are remembered before a look (:func:`before`) and put back after it (:func:`after`), and what it
found is kept apart as advice.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from desk import files
from desk.portal import state
from desk.store import Tx, stamp

FOUND, BEFORE = "live:scout-found", "live:scout-before"
_WHY = ("is_on", "reason", "quote", "file")


def found(tx: Tx, desk_id: str) -> dict[str, Any] | None:
    """The newest advice: ``result``, ``areas``, ``suggested`` and ``links``."""
    kept: dict[str, Any] | None = state.read(tx, desk_id, FOUND)
    return kept


def _rows(tx: Tx, desk_id: str, table: str, key: str) -> dict[str, list[Any]]:
    rows = tx.all(f"SELECT * FROM {table} WHERE desk_id = ?", desk_id)  # noqa: S608  # our own table names
    return {row[key]: [row[name] for name in _WHY] for row in rows}


def before(tx: Tx, desk_id: str) -> None:
    """Remember the owner's choices, and take the last result away so that a new one is seen."""
    journey = tx.one("SELECT stage, result, approved_at FROM setup WHERE desk_id = ?", desk_id)
    if journey is None:
        return
    state.keep(tx, desk_id, BEFORE, {
        "journey": list(journey), "team": _rows(tx, desk_id, "team", "area"),
        "connections": _rows(tx, desk_id, "connections", "id"),
    })  # fmt: skip
    tx.run("UPDATE setup SET result = NULL WHERE desk_id = ?", desk_id)


def after(tx: Tx, desk_id: str, now: datetime) -> None:
    """Keep what a look found as advice, and put the owner's choices back. Without a look: nothing."""
    was = state.read(tx, desk_id, BEFORE)
    if was is None:
        return
    row = tx.one("SELECT result FROM setup WHERE desk_id = ?", desk_id)
    if row is not None and row["result"] is not None:
        result = json.loads(row["result"])
        if files.price_lists(tx, desk_id):  # it is in the folder, so it is not missing
            result["missing"] = [one for one in result["missing"] if "price list" not in one.lower()]
        state.keep(tx, desk_id, FOUND, {
            "at": stamp(now), "suggested": result.pop("suggested", []), "result": result,
            "areas": _reasons(tx, desk_id, "team", "area", "is_on = 1"),
            "links": _reasons(tx, desk_id, "connections", "id", "reason IS NOT NULL"),
        })  # fmt: skip
    stage, result, approved_at = was["journey"]
    tx.run(
        "UPDATE setup SET stage = ?, result = ?, approved_at = ? WHERE desk_id = ?",
        stage, result, approved_at, desk_id,
    )  # fmt: skip
    for table, key in (("team", "area"), ("connections", "id")):
        for name, values in was[table].items():
            tx.run(
                f"UPDATE {table} SET is_on = ?, reason = ?, quote = ?, file = ? "  # noqa: S608  # our own names
                f"WHERE desk_id = ? AND {key} = ?",
                *values, desk_id, name,
            )  # fmt: skip
    tx.run("DELETE FROM portal WHERE desk_id = ? AND name = ?", desk_id, BEFORE)


def _reasons(tx: Tx, desk_id: str, table: str, key: str, which: str) -> list[dict[str, Any]]:
    rows = tx.all(f"SELECT * FROM {table} WHERE desk_id = ? AND {which}", desk_id)  # noqa: S608  # our own
    return [
        {"id": row[key], "text": row["reason"], "quote": row["quote"] or "", "file": row["file"]}
        for row in rows
    ]
