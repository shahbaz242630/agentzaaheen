"""The journey from sign-in to the workspace, stored per desk: source, scout, team, connections.

A fresh desk has the sample set-up, so it works at once. Starting the journey takes it away:
nothing runs until the owner approved a team, the first yes, and finished. What they chose is
then what the agent may do: a job whose area or connection is off does not run.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from desk import files
from desk.abilities import AREA_OF_JOB, CONNECTIONS, LATER_AREAS, WORKING_AREAS, WORKING_CONNECTIONS
from desk.config import MICRO, Settings
from desk.limits import usage_of
from desk.store import Row, Tx, stamp

PRICE_LIST = "price_list"  # on exactly when a file with prices is on the desk
_NEEDS = {"inbox": "mailbox", "website": "website"}  # job -> the connection it works on
NOTHING_FOUND = "Nothing in what you brought points to this."
BOARD: dict[str, list[str]] = {
    "leads": [
        "The Board gives each area its work and checks the result before you see it.",
        "Fixed rules check every number, price, date and promise in a draft.",
        "Severe emails go to you at once, without a draft.",
    ],
    "owner": [
        "You have the last word on everything that leaves the business.",
        "You choose the team and the connections, and can switch each one off.",
        "You accept what the agent may learn.",
    ],
    "never": [
        "No email is sent without your yes to its exact text.",
        "No order and no page of the website changes without your yes.",
        "No draft may promise a refund, a discount or a payment.",
    ],
}


class SetupError(Exception):
    """The step was refused. ``code`` says why; ``status`` is the web's number for it."""

    def __init__(self, code: str, status: int = 409) -> None:
        super().__init__(code)
        self.code, self.status = code, status


def fill(tx: Tx, desk_id: str) -> None:
    """The sample set-up of a fresh desk: everything that works here is on."""
    tx.run("INSERT INTO setup (desk_id) VALUES (?)", desk_id)
    for area in WORKING_AREAS:
        tx.run("INSERT INTO team (desk_id, area, is_on) VALUES (?, ?, 1)", desk_id, area)
    for name in WORKING_CONNECTIONS:
        tx.run("INSERT INTO connections (desk_id, id, is_on) VALUES (?, ?, 1)", desk_id, name)


def _row(tx: Tx, desk_id: str) -> Row:
    row = tx.one("SELECT * FROM setup WHERE desk_id = ?", desk_id)
    if row is None:
        raise LookupError(desk_id)
    return row


def _set_all(tx: Tx, desk_id: str, is_on: int) -> None:
    clean = "SET is_on = ?, reason = NULL, quote = NULL, file = NULL WHERE desk_id = ?"
    tx.run(f"UPDATE team {clean}", is_on, desk_id)
    tx.run(f"UPDATE connections {clean}", is_on, desk_id)


def start(tx: Tx, desk_id: str, source: str, now: datetime) -> None:
    """Begin the journey with this source: no team and no connection until they are chosen."""
    if source == "files" and not files.all_of(tx, desk_id):
        raise SetupError("setup.no_files")
    _set_all(tx, desk_id, 0)
    tx.run(
        "UPDATE setup SET stage = 'scout', source = ?, result = NULL, approved_at = NULL WHERE desk_id = ?",
        source,
        desk_id,
    )
    names = {"sample": "the sample business", "files": "your files"}
    brought = names.get(source, "a public repository")
    tx.history(desk_id, now, "you", f"You brought {brought}.")


def again(tx: Tx, desk_id: str) -> None:
    """The scout may look again once a journey was started."""
    row = _row(tx, desk_id)
    if row["source"] is None:
        raise SetupError("setup.not_scouted")
    start_again = row["source"] == "files" and not files.all_of(tx, desk_id)
    if start_again:
        raise SetupError("setup.no_files")


def scouted(
    tx: Tx, desk_id: str, result: dict[str, Any], areas: list[dict[str, str]], links: list[dict[str, str]]
) -> None:
    """Keep what the scout found: it proposes the team and the connections; the owner decides on both.

    Areas that do not work here yet come inside ``result`` as ``suggested``: they are never in the team.
    """
    _set_all(tx, desk_id, 0)
    tx.run("UPDATE team SET reason = ? WHERE desk_id = ?", NOTHING_FOUND, desk_id)
    for one in areas:
        tx.run(
            "UPDATE team SET is_on = 1, reason = ?, quote = ?, file = ? WHERE desk_id = ? AND area = ?",
            one["text"], one["quote"] or None, one["file"], desk_id, one["id"],
        )  # fmt: skip
    for one in links:
        tx.run(
            "UPDATE connections SET reason = ?, quote = ?, file = ? WHERE desk_id = ? AND id = ?",
            one["text"], one["quote"] or None, one["file"], desk_id, one["id"],
        )  # fmt: skip
    tx.run(
        "UPDATE setup SET stage = 'team', result = ?, approved_at = NULL WHERE desk_id = ?",
        json.dumps(result),
        desk_id,
    )


def approve_team(tx: Tx, desk_id: str, areas: list[str], now: datetime) -> None:
    """The first yes: exactly these areas are the team."""
    if not areas or set(areas) - set(WORKING_AREAS):
        raise SetupError("request.invalid", 422)
    if _row(tx, desk_id)["stage"] in {"welcome", "scout"}:
        raise SetupError("setup.not_scouted")
    for area in WORKING_AREAS:
        tx.run("UPDATE team SET is_on = ? WHERE desk_id = ? AND area = ?", int(area in areas), desk_id, area)
    tx.run(
        "UPDATE setup SET approved_at = ?, stage = CASE stage WHEN 'team' THEN 'connections' ELSE stage END "
        "WHERE desk_id = ?",
        stamp(now),
        desk_id,
    )
    chosen = ", ".join(area for area in WORKING_AREAS if area in areas)
    tx.history(desk_id, now, "you", f"You approved your team: {chosen}.")


def connect(tx: Tx, desk_id: str, name: str, now: datetime, *, is_on: bool) -> None:
    """Switch one sample connection."""
    if name not in {item.id for item in CONNECTIONS}:
        raise SetupError("connection.unknown", 404)
    if name not in WORKING_CONNECTIONS:
        raise SetupError("connection.not_here")
    if name == PRICE_LIST:
        _price_list(tx, desk_id, now, is_on=is_on)
    else:
        tx.run("UPDATE connections SET is_on = ? WHERE desk_id = ? AND id = ?", int(is_on), desk_id, name)
    said = "on" if is_on else "off"
    tx.history(desk_id, now, "you", f"You switched the connection {name.replace('_', ' ')} {said}.")


def _price_list(tx: Tx, desk_id: str, now: datetime, *, is_on: bool) -> None:
    priced = [row for row in files.all_of(tx, desk_id) if row["prices"]]
    if is_on:
        if not priced:
            files.add_sample(tx, desk_id, now)
        return
    if any(row["source"] != "sample" for row in priced):
        raise SetupError("connection.own_file")
    for row in priced:
        files.remove(tx, desk_id, row["id"], now)


def finish(tx: Tx, desk_id: str, now: datetime) -> None:
    """On to the workspace, once there is an approved team."""
    if _row(tx, desk_id)["approved_at"] is None:
        raise SetupError("setup.no_team")
    tx.run("UPDATE setup SET stage = 'workspace' WHERE desk_id = ?", desk_id)
    tx.history(desk_id, now, "you", "You finished the set-up.")


def skip(tx: Tx, desk_id: str, now: datetime) -> None:
    """Straight to the workspace with the sample set-up."""
    _set_all(tx, desk_id, 1)
    tx.run("UPDATE setup SET stage = 'workspace', approved_at = NULL WHERE desk_id = ?", desk_id)
    tx.history(desk_id, now, "you", "You skipped to the workspace, with the sample set-up.")


def is_on(tx: Tx, desk_id: str, connection: str) -> bool:
    """Whether a switchable connection is on."""
    return bool(tx.number("SELECT is_on FROM connections WHERE desk_id = ? AND id = ?", desk_id, connection))


def refusal(tx: Tx, desk_id: str, job: str) -> str | None:
    """Why this job may not run with the owner's choices, or ``None``."""
    area = AREA_OF_JOB.get(job)
    if area and not tx.number("SELECT is_on FROM team WHERE desk_id = ? AND area = ?", desk_id, area):
        return "area.off"
    needed = _NEEDS.get(job)
    if needed and not is_on(tx, desk_id, needed):
        return "connection.off"
    return None


def unfinished(tx: Tx, desk_id: str) -> bool:
    """Whether the visitor is in the middle of the journey."""
    return _row(tx, desk_id)["stage"] not in {"welcome", "workspace"}


def shown(tx: Tx, desk_id: str, settings: Settings, scout: dict[str, Any]) -> dict[str, Any]:
    """The journey as the page reads it."""
    row, used = _row(tx, desk_id), usage_of(tx, desk_id)
    team = {r["area"]: r for r in tx.all("SELECT * FROM team WHERE desk_id = ?", desk_id)}
    links = {r["id"]: r for r in tx.all("SELECT * FROM connections WHERE desk_id = ?", desk_id)}
    result = None if row["result"] is None else json.loads(row["result"])
    suggested = [] if result is None else result.pop("suggested", [])
    has_prices = any(file["prices"] for file in files.all_of(tx, desk_id))
    why = ("reason", "quote", "file")
    return {
        "stage": row["stage"],
        "source": row["source"],
        "scout": {**scout, "result": result},
        "team": [
            {"area": area, "on": bool(team[area]["is_on"]), **{key: team[area][key] for key in why}}
            for area in WORKING_AREAS
        ],
        "suggested": [
            {
                "area": one["id"],
                "label": LATER_AREAS[one["id"]],
                "reason": one["text"],
                "quote": one["quote"],
                "file": one["file"],
            }
            for one in suggested
        ],
        "team_approved_at": row["approved_at"],
        "connections": [
            {
                "id": name,
                "on": has_prices if name == PRICE_LIST else bool(links[name]["is_on"]),
                **{key: links[name][key] for key in why},
            }
            for name in WORKING_CONNECTIONS
        ],
        "board": {
            **BOARD,
            "limits": {
                "desk_usd": settings.desk_usd,
                "desk_usd_left": max(0.0, round(settings.desk_usd - used.micro / MICRO, 6)),
                "calls_left": max(0, settings.desk_calls - used.calls),
            },
        },
    }
