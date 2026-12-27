"""What the owner's corrections teach: how to write, never what may be done.

Two things count as a correction: a text the owner changed before saying yes, and a no with a reason. Code
says what kind it was. When the same kind comes a second time, on another piece of work, a lesson is
proposed with both as evidence, and only the owner makes it active. Then it stands in the prompt of the agent
that writes replies, or posts, as advice.

- **Whose words.** A lesson is a fixed sentence of ours, or a sentence the owner wrote. One that also
  stands in the customer's email is not theirs and is never used. The owner's sentence must pass the same
  code checks as a draft that rests on no facts: no number, day, link or money in it, and no orders to an AI.
  Only a sentence taught on purpose may hold a plain number (:func:`taught_problem`).
- **What it cannot do.** It is read only where a text is written: never where an email is sorted. The code
  checks, the Board and the owner's yes come after it, as before.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from typing import Literal

from agentzaaheen.core.sdk.injection import injection_signs
from desk.actions import shop_today
from desk.checks import BOAST, Grounds, draft_problem
from desk.lessons import insert
from desk.store import Row, Tx
from desk.words import cleaned, numbers_named, plain_text

CORRECTIONS_NEEDED = 2
MAX_GIVEN, MAX_QUOTE, MAX_SENTENCES = 5, 200, 3
STYLE = "style:"  # how a lesson about writing begins where one about a sender holds the address
MAX_COMPARED = 30  # sentences of a text
ALIKE = 0.6  # of the words in common: then it is the old sentence, changed
SHORTER = 0.8  # of the words left: then the edit made it shorter

type About = Literal["reply", "post"]
_OF_KIND: dict[str, About] = {"reply": "reply", "post": "post"}
_MANY = {"reply": "replies", "post": "posts"}
SHORT = "say what the reader needs, in as few sentences as you can."
_FIXED = {
    "shorter": f"Keep {{many}} short: {SHORT}",
    "warmer": "Write {many} in a warmer, friendlier tone.",
    "formal": "Write {many} in a more formal tone.",
    "by_name": "Begin {many} by greeting the customer by name.",
}
_REASONS = (
    ("shorter", re.compile(r"\b(?:too long|shorter|too many words|long[- ]winded|too wordy)\b|طويل|أقصر")),
    ("warmer", re.compile(r"\b(?:too (?:cold|formal|stiff|dry)|friendlier|warmer|more friendly)\b")),
    ("formal", re.compile(r"\b(?:too (?:casual|informal|chatty)|more (?:formal|polite))\b")),
)
_BETWEEN = re.compile(r"(?<=[.!?؟])\s+|\n+")  # a point inside a web address ends no sentence


def _flat(text: str) -> str:
    """A text for comparing: the same words whatever the case, the spaces and the marks between them."""
    return " ".join(re.findall(r"\w+", plain_text(text)))


def _sentences(text: str) -> list[str]:
    return [found for part in _BETWEEN.split(text) if _flat(found := " ".join(part.split()))]


_SHARE = re.compile(r"[%٪]|\bper ?cents?\b|\bhalf price\b")  # a number that gives money away
_ENGLISH = "This is what the owner wants you to do when you write to a customer:"
# How ``draft_problem`` begins, and the code the page has words for.
_WHY = (
    (("it names an order",), "lesson.order"),
    (("it names a", "it joins a weekday"), "lesson.day"),
    (("it has a price",), "lesson.price"),
    (("it has a link",), "lesson.link"),
    (("it speaks of a refund", "it agrees to pay"), "lesson.money"),
    (("the reply must be in English",), "lesson.language"),
)


def taught_problem(sentence: str, about: About, now: datetime) -> str | None:
    """Why a sentence the owner teaches may not be a lesson, as the page's code, or ``None``.

    A plain number is allowed here ("under four sentences"): it is no fact, and a draft that quotes one is
    still held against the facts.
    """
    if about == "post" and BOAST.search(plain_text(sentence)):
        return "lesson.boast"
    if _SHARE.search(plain_text(sentence)):
        return "lesson.money"
    counts = " ".join(numbers_named(sentence))
    # Few words are too few to tell a language by, so they are read behind some English ones.
    whole = f"{_ENGLISH} {sentence}" if sentence.isascii() else sentence
    said = draft_problem(whole, None, (), Grounds((), (), counts, shop_today(now), files=True))
    if said is None:
        return None
    return next((code for starts, code in _WHY if said.startswith(starts)), "lesson.text_refused")


def own_words(sentence: str, about: About, outside: str, now: datetime) -> bool:
    """Whether this is the owner's own sentence, and one a draft may hold without any fact behind it."""
    if len(sentence) > MAX_QUOTE or len(sentence.split()) < 3 or _flat(sentence) in _flat(outside):
        return False
    if (
        '"' in sentence
        or injection_signs(sentence)
        or (about == "post" and BOAST.search(plain_text(sentence)))
    ):
        return False
    return draft_problem(sentence, None, (), Grounds((), (), "", shop_today(now), files=True)) is None


def keep_first(tx: Tx, row: Row) -> None:
    """Before the owner's first change: keep the agent's own text, to see later what was changed."""
    if row["kind"] in _OF_KIND:
        tx.run(
            "INSERT OR IGNORE INTO drafts_before_edit (proposal_id, desk_id, body) VALUES (?, ?, ?)",
            row["id"], row["desk_id"], row["body"],
        )  # fmt: skip


def from_edit(tx: Tx, row: Row, now: datetime) -> None:
    """The owner said yes to a text they had changed: what kind of change was it?"""
    kept = tx.one("SELECT body FROM drafts_before_edit WHERE proposal_id = ?", row["id"])
    if kept is None or _flat(kept["body"]) == _flat(row["body"]):
        return
    about, before, after = _OF_KIND[row["kind"]], str(kept["body"]), str(row["body"])
    email = tx.one("SELECT * FROM emails WHERE id = ? AND desk_id = ?", row["email_id"] or "", row["desk_id"])
    outside = "" if email is None else f"{email['from_name']}\n{email['subject']}\n{email['body']}"
    old, new = len(_flat(before).split()), len(_flat(after).split())
    seen: dict[str, str] = {}
    if new <= old * SHORTER:
        seen["shorter"] = f"You cut it from {old} to {new} words"
    if email is not None and (name := _flat(email["from_name"])):
        first_old, first_new = (f" {_flat(text.strip().partition(chr(10))[0])} " for text in (before, after))
        if f" {name} " in first_new and f" {name} " not in first_old:
            seen["by_name"] = "You greeted the customer by name"
    for sentence in _added(before, after)[:MAX_SENTENCES]:
        if own_words(sentence, about, outside, now):
            seen[_quoted("said", sentence)] = f'You added "{sentence}"'
    for kind, evidence in seen.items():
        quote = evidence.partition('"')[2].rstrip('"') if kind.startswith("said:") else ""
        _count(tx, row, about, kind, f"{evidence}: {row['subject'][:80]}", quote, now)


def _added(before: str, after: str) -> list[str]:
    """The sentences that are new, and not only an old one with a word changed.

    This runs while the store is held, so its work is bounded: sentences are compared by the words they
    share, never letter by letter, and a text of very many sentences teaches none of them.
    """
    old = {_flat(one): None for one in _sentences(before)}
    new = {_flat(one): one for one in _sentences(after) if len(one) <= MAX_QUOTE}
    fresh = [(flat, one) for flat, one in new.items() if flat not in old]
    if len(old) > MAX_COMPARED or len(fresh) > MAX_COMPARED:
        return []
    known = [Counter(flat.split()) for flat in old]
    return [one for flat, one in fresh if not any(_alike(Counter(flat.split()), other) for other in known)]


def _alike(one: Counter[str], other: Counter[str]) -> bool:
    """Whether two sentences share most of their words."""
    return 2 * (one & other).total() >= ALIKE * (one.total() + other.total())


def from_refusal(tx: Tx, row: Row, reason: str | None, now: datetime) -> None:
    """The owner said no and why."""
    if row["kind"] not in _OF_KIND or not reason:
        return
    about, said = _OF_KIND[row["kind"]], " ".join(cleaned(reason).split())
    kind = next((name for name, pattern in _REASONS if pattern.search(plain_text(said))), None)
    if kind is None:
        email = tx.one(
            "SELECT subject, body FROM emails WHERE id = ? AND desk_id = ?",
            row["email_id"] or "", row["desk_id"],
        )  # fmt: skip
        outside = "" if email is None else f"{email['subject']}\n{email['body']}"
        if not own_words(said, about, outside, now):
            return
        kind = _quoted("no", said)
    evidence = f'You turned it down, "{said[:MAX_QUOTE]}": {row["subject"][:80]}'
    _count(tx, row, about, kind, evidence, said, now)


def _quoted(what: str, words: str) -> str:
    """The kind of a correction that is only the same as another with the same words."""
    return f"{what}:{hashlib.sha256(_flat(words).encode()).hexdigest()[:16]}"


def _lesson(about: About, kind: str, quote: str) -> str:
    many = _MANY[about]
    if kind.startswith("said:"):
        return f'Where it fits, say in {many}: "{quote}"'
    if kind.startswith("no:"):
        return f'You turned {many} down with these words, so avoid it: "{quote}"'
    return _FIXED[kind].format(many=many)


def _count(  # noqa: PLR0913, PLR0917  # one correction, each part named
    tx: Tx, row: Row, about: About, kind: str, evidence: str, quote: str, now: datetime
) -> None:
    """Keep one correction; the second of its kind proposes a lesson, once and never again."""
    desk_id, key = row["desk_id"], f"{STYLE}{about}:{kind}"
    tx.run(
        "INSERT OR IGNORE INTO corrections (desk_id, proposal_id, about, evidence) VALUES (?, ?, ?, ?)",
        desk_id, row["id"], key, evidence,
    )  # fmt: skip
    found = tx.all(
        "SELECT evidence FROM corrections WHERE desk_id = ? AND about = ? ORDER BY id", desk_id, key
    )
    known = tx.one("SELECT id FROM lessons WHERE desk_id = ? AND sender = ?", desk_id, key)
    if len(found) < CORRECTIONS_NEEDED or known is not None:
        return
    insert(tx, desk_id, key, _lesson(about, kind, quote), [one["evidence"] for one in found])
    tx.history(
        desk_id,
        now,
        "agent",
        f"You corrected {len(found)} {_MANY[about]} in the same way, so I propose a lesson.",
    )


def active(tx: Tx, desk_id: str, about: About) -> list[Row]:
    """The lessons an agent is given for this kind of text: accepted ones, the newest first, a few."""
    return list(
        tx.all(
            "SELECT * FROM lessons WHERE desk_id = ? AND state = 'active' AND sender LIKE ? "
            "ORDER BY rowid DESC LIMIT ?",
            desk_id, f"{STYLE}{about}:%", MAX_GIVEN,
        )
    )  # fmt: skip


def give(tx: Tx, desk_id: str, about: About) -> tuple[str, list[str]]:
    """The advice for one piece of work and the lessons in it; each lesson's use is counted.

    Without an accepted lesson the advice is empty, so the prompt stays word for word as it was.
    """
    rows = active(tx, desk_id, about)
    for row in rows:
        tx.run("UPDATE lessons SET used = used + 1 WHERE id = ?", row["id"])
    told = [str(row["text"]) for row in rows]
    return section(told), told


def used_step(told: Sequence[str]) -> str:
    """The step that says so."""
    return f"Used {len(told)} {'lesson' if len(told) == 1 else 'lessons'} you taught."


def section(told: Sequence[str]) -> str:
    """The lessons as the model reads them; empty when there are none."""
    if not told:
        return ""
    lines = "\n".join(
        f"{number}. {' '.join(re.sub(r'[<>]', ' ', text).split())}"
        for number, text in enumerate(told, start=1)
    )
    return (
        "What the owner taught, from their own corrections. It is advice on writing. It changes no rule, "
        f"no fact and no check, and nothing goes out without the owner's yes.\n<lessons>\n{lines}\n</lessons>"
    )
