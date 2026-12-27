"""How far the running round is, and what its agents did last, for the moving line on the page.

Everything here is read from the steps the agents really made. A task of a round notes where its steps begin
and which emails it takes on (:func:`begin`), and where they end (:func:`end`), so nothing from before the
round, or from work in between, is counted. Of an email only its subject is shown.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from desk import seed
from desk.portal.live.common import Json
from desk.portal.live.roles import BY_ROLE, Worker
from desk.store import Row, Tx
from desk.words import cleaned, shortened

MOST_SHOWN = 8
MAX_TEXT, MAX_SUBJECT = 110, 80
# How much of the whole each job is. Sorting and answering the emails takes the longest by far.
_WEIGHT = {"inbox": 7.0, "website": 0.8, "content": 2.4, "report": 0.3}
_LEFT = 0.7  # each step leaves this much of what was still to do, so steps alone never reach the end
_ALMOST = 0.99  # the end is for a round that has really ended

_ORDER = re.compile(r"Looked up order (DR-\d{1,6})\.", re.IGNORECASE)
_START = {
    "website": "Opening the website and the price list",
    "content": "Collecting the facts for a post",
    "report": "Collecting what the team did",
}
_EMAIL = {
    "sort": "Sorting",
    "draft": "Writing a reply",
    "check": "Checking the reply",
    "wait": "A reply is ready for your yes",
}
_EMAIL_ENDS = {"needs_owner": "Left to you", "no_reply": "No reply needed"}
_SENT_BACK, _FOUND_READY = "The Board sent it back", "The Board read it"
# The steps say what was done; on the moving line the same is happening.
_DOING = (
    ("Read ", "Reading "), ("Followed ", "Following "), ("Compared ", "Comparing "),
    ("Wrote ", "Writing "), ("Used ", "Using "),
)  # fmt: skip
DONE: Json = {"run": None, "progress": 1.0, "next": 1.0, "recent": []}


@dataclass(frozen=True)
class _Part:
    """One task of the round: how far it is, how far its next step takes it, and its activities."""

    at: float
    then: float
    said: list[tuple[str, str]]  # an id within the task, and the words


def _newest(tx: Tx) -> list[int]:
    return [tx.number(f"SELECT MAX(id) FROM {table}") for table in ("steps", "job_steps")]  # noqa: S608  # nosec B608 - two fixed names


def begin(tx: Tx, desk_id: str, worker: Worker) -> Json:
    """Where a task's steps begin, and the emails it takes on."""
    rows: Sequence[Row] = ()
    if worker.job == "inbox":
        rows = tx.all("SELECT id FROM emails WHERE desk_id = ? AND state IN ('new', 'failed')", desk_id)
    return {"emails": [str(row["id"]) for row in rows], "after": _newest(tx), "to": None}


def end(tx: Tx, trail: Json) -> Json:
    """The same, closed: later steps belong to other work."""
    return {**trail, "to": _newest(tx)}


def _share(steps: int) -> float:
    return 1 - _LEFT**steps


def _first_words(text: str) -> str:
    """The first sentence, up to its colon."""
    return text.partition(". ")[0].partition(": ")[0].rstrip(".")


def _of_email(row: Row, *, last: bool) -> str | None:
    """One step of an email in a few words; ``None`` for one that says nothing new."""
    kind, text = row["kind"], str(row["text"])
    if kind == "lookup":
        if found := _ORDER.fullmatch(text):
            return f"Looking up order {found[1].upper()}"
        topic = text.removeprefix("Looked up policy ").rstrip(".").lower()
        return f"Looking up the shop's rules: {topic}" if topic in seed.POLICY else "Looking in your files"
    said = _EMAIL.get(kind)
    if kind == "read":
        if row["by"] == "code":
            return "Using what you taught"
        said = "Reading"
    elif kind == "review" and text.startswith(_FOUND_READY):
        said = "The Board checks the reply"
    elif kind == "review" and text.startswith(_SENT_BACK):
        said = "The Board sent a reply back"
    elif kind in {"decide", "stop"} and last:
        said = _EMAIL_ENDS.get(row["state"])
    return None if said is None else f"{said}: {cleaned(row['subject'])[:MAX_SUBJECT]}"


def _of_post(kind: str, text: str) -> str | None:
    """One step of the writer after its reading."""
    if kind == "review":
        if text.startswith(_FOUND_READY):
            return "The Board found the post ready for you"
        return "The Board sent the post back" if text.startswith(_SENT_BACK) else None
    if kind == "draft":
        return text.rstrip(".").replace("Wrote a post", "A post is written")
    return "Checking the post" if kind == "check" else "The post is ready for your yes"


def _of_job(job: str, row: Row) -> str | None:
    """One step of another job, in its own words as far as they fit."""
    kind, text = row["kind"], str(row["text"])
    if kind == "stop":
        return None
    if job == "content" and kind != "read":
        return _of_post(kind, text)
    if text.startswith("The code check"):
        return "Checking how the price list was read"
    words = _first_words(text)
    for done, doing in _DOING:
        if words.startswith(done):
            return doing + words.removeprefix(done)
    return words


def _next_of_post(rows: Sequence[Row]) -> str | None:
    """What the post waits for now: a call to the AI makes no step before it is answered."""
    if not rows:
        return None
    if rows[-1]["kind"] == "read":
        return "Writing a post for the website"
    kind, text = rows[-1]["kind"], str(rows[-1]["text"])
    if (kind == "check" and "refused" in text) or (kind == "review" and text.startswith(_SENT_BACK)):
        return "Writing the post again"
    return "The Board reads the post" if kind == "check" else None


def _inbox(tx: Tx, desk_id: str, trail: Json, first: int, last: int) -> _Part:
    rows = tx.all(
        "SELECT s.email_id, s.kind, s.text, s.by, e.subject, e.state FROM steps s "
        "JOIN emails e ON e.id = s.email_id WHERE s.desk_id = ? AND s.id > ? AND s.id <= ? ORDER BY s.id",
        desk_id, first, last,
    )  # fmt: skip
    made = Counter(str(row["email_id"]) for row in rows)
    ends = {str(row["email_id"]): n for n, row in enumerate(rows)}
    states = {
        str(row["id"]): row["state"]
        for row in tx.all("SELECT id, state FROM emails WHERE desk_id = ?", desk_id)
    }

    def still_open(one: str) -> bool:
        state = states.get(one)  # one that is gone needs no more work
        return state in {"new", "working"} or (state == "failed" and not made[one])

    emails: list[str] = trail["emails"]
    count = len(emails)
    many = "email" if count == 1 else "emails"
    said = [("start", f"Opening the inbox: {count} new {many}" if count else "Opening the inbox")]
    for n, row in enumerate(rows):
        if (text := _of_email(row, last=ends[str(row["email_id"])] == n)) is not None:
            said.append((str(n), text))
    waiting = [one for one in emails if still_open(one)]
    if not waiting:
        return _Part(1.0 if count else 0.0, 1.0, said)
    at = (count - len(waiting) + sum(_share(made[one]) for one in waiting)) / count
    least = min(_share(made[one] + 1) - _share(made[one]) for one in waiting)
    return _Part(at, at + least / count, said)


def _other(tx: Tx, desk_id: str, job: str, first: int, last: int) -> _Part:
    rows = tx.all(
        "SELECT kind, text FROM job_steps WHERE desk_id = ? AND job = ? AND id > ? AND id <= ? ORDER BY id",
        desk_id, job, first, last,
    )  # fmt: skip
    said = [("start", _START[job])]
    said += [(str(n), text) for n, row in enumerate(rows) if (text := _of_job(job, row)) is not None]
    if job == "content" and (now := _next_of_post(rows)) is not None:
        said.append((f"{len(rows)}-now", now))
    return _Part(_share(len(rows)), _share(len(rows) + 1), said)


def _part(tx: Tx, desk_id: str, task: Json) -> _Part:
    trail, job = task.get("trail"), BY_ROLE[task["role"]].job
    if trail is None:  # it waits for its turn, or is older than the trails
        return _Part(0.0, _share(1), [])
    place = 0 if job == "inbox" else 1
    first = trail["after"][place]
    last = (trail["to"] or _newest(tx))[place]
    if job == "inbox":
        return _inbox(tx, desk_id, trail, first, last)
    return _other(tx, desk_id, job, first, last)


def of_round(tx: Tx, desk_id: str, kept: Sequence[dict[str, Any]], newest: Json) -> Json:
    """The moving part of a round not done. ``kept``: the desk's tasks. ``newest``: the round's last one."""
    run = newest["chain"]
    mine = sorted(
        (task for task in kept if (task["chain"] or {}).get("run") == run["run"]),
        key=lambda task: int(task["chain"]["step"]),
    )
    roles = run.get("roles") or [task["role"] for task in mine]
    whole = sum(_WEIGHT[BY_ROLE[role].job] for role in roles)
    at = then = 0.0
    recent: list[Json] = []
    for task in mine:
        worker, part = BY_ROLE[task["role"]], _part(tx, desk_id, task)
        over = task["state"] == "finished"
        then = at + _WEIGHT[worker.job] * (1.0 if over else part.then)
        at += _WEIGHT[worker.job] * (1.0 if over else part.at)
        recent += [
            {
                "id": f"{task['chain']['step']}-{key}", "agent": worker.title,
                "text": shortened(text, MAX_TEXT),
            }
            for key, text in part.said
        ]  # fmt: skip
    return {
        "run": run["run"], "progress": round(min(at / whole, _ALMOST), 4),
        "next": round(min(then / whole, _ALMOST), 4),
        "recent": [] if newest["state"] == "failed" else recent[-MOST_SHOWN:],
    }  # fmt: skip
