"""Desert Rose's lines on the Logs page, in plain English: what happened, why, and what comes next.

Written from what the desk really holds, so a line, the task it is about and the Board's note always agree.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from desk.portal.live import notes
from desk.portal.live.answers import plain
from desk.portal.live.crew import tasks
from desk.portal.live.roles import BY_AREA, BY_ROLE
from desk.portal.samples import LIVE
from desk.portal.samples.logs import written
from desk.store import Tx
from desk.words import shortened

type Json = dict[str, Any]
MOST_STEPS = 100
_BY = {
    "you": "You asked for it",
    "chat": "You asked for it in the chat",
    "schedule": "Its time had come",
    "chain": "It was its turn in the chain",
}


def _trace(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _task(task: Json) -> Iterator[Json]:
    title, trace = BY_ROLE[task["role"]].title, _trace(task["id"])
    about = {"project": LIVE, "agent": title}
    if task["started_at"] is None:
        return
    yield written(
        _at(task["started_at"]), "agent_run_started", "agent runner",
        f"{title} started: {shortened(plain(task['text']), 160)}",
        f"{_BY[task['by']]}. The agent is switched on and inside its monthly cap.",
        trace=trace, fields=about,
    )  # fmt: skip
    if task["finished_at"] is None:
        return
    if task["state"] == "failed":
        why = (
            plain(task["answers"][0]["body"])[:300]
            if task["answers"]
            else "The demo was restarted meanwhile."
        )
        yield written(
            _at(task["finished_at"]), "agent_run_ended", "agent runner", f"{title} could not finish.", why,
            then="Give it the task again when you still need it.", level="warning", trace=trace, fields=about,
        )  # fmt: skip
        return
    yield written(
        _at(task["finished_at"]), "agent_run_ended", "agent runner",
        f"{title} finished: {plain(task['answers'][0]['title']) if task['answers'] else 'done'}.",
        "The work is done. Whatever would leave the business waits for your yes.",
        then="Look at the Proposals tab.", trace=trace, fields=about,
    )  # fmt: skip


def _reviews(tx: Tx, desk_id: str) -> Iterator[Json]:
    for tries in notes.works(tx, desk_id):
        title = BY_AREA[tries[0]["maker"]].title
        for one in tries:
            work = "a reply" if one["email_id"] else f"the post “{plain(one['title'])[:80]}”"
            what, about = f"{work} of {title}", {"project": LIVE, "agent": title}
            trace = _trace(one["work"])
            if one["verdict"] == "needs_changes":
                yield written(
                    _at(one["at"]), "board_sent_back", "Board",
                    f"The Board sent {what} back, try {one['try']}.",
                    " ".join(one["points"]), then="The agent tries again, twice at most. "
                    + ("Then you decide." if one["email_id"] else "Without a good one there is no post."),
                    trace=trace, fields=about,
                )  # fmt: skip
            elif one["verdict"] == "ready":
                yield written(
                    _at(one["at"]), "board_read", "Board", f"The Board read {what}: ready for you.",
                    "It found nothing to change. It approves nothing: only your yes sends or publishes.",
                    trace=trace, fields=about,
                )  # fmt: skip
            else:
                yield written(
                    _at(one["at"]), "board_left_out", "Board", f"The Board did not read {what}.",
                    "There was no usable answer or no room under the limit. The code check passed it.",
                    then="Read it with extra care before you say yes.", level="warning", trace=trace,
                    fields=about,
                )  # fmt: skip


def _steps(tx: Tx, desk_id: str) -> Iterator[Json]:
    """The owner's own steps, and what carried them out."""
    rows = tx.all(
        "SELECT at, by, text FROM history WHERE desk_id = ? AND (by = 'you' OR text LIKE '%: done.' "
        "OR text LIKE '%(simulated).' OR text LIKE '%on your made-up website.') ORDER BY id DESC LIMIT ?",
        desk_id, MOST_STEPS,
    )  # fmt: skip
    subjects = [
        f"{row['subject'][:80]}: " for row in tx.all("SELECT subject FROM emails WHERE desk_id = ?", desk_id)
    ]
    for row in rows:
        mine, text = row["by"] == "you", str(row["text"])
        for subject in subjects:  # a log holds nobody's words
            text = f"An email: {text.removeprefix(subject)}" if text.startswith(subject) else text
        why = "Only you can do this, and it counts from now on." if mine else "You said yes to exactly this."
        event, part = ("owner_step", "you") if mine else ("approved_step_done", "gate")
        yield written(_at(row["at"]), event, part, plain(text)[:300], why, fields={"project": LIVE})


def lines(tx: Tx, desk_id: str) -> list[Json]:
    """Every line of the desk (``LogLine``), in no order."""
    known = [task for task in tasks(tx, desk_id) if task["role"] in BY_ROLE]
    return [
        *(line for task in known for line in _task(task)), *_reviews(tx, desk_id), *_steps(tx, desk_id),
    ]  # fmt: skip
