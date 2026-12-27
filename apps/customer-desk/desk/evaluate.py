"""Measure the agent on a labelled test set, with the same sorting and drafting code as the demo.

Run from the repository root (never part of the demo's image)::

    uv run python apps/customer-desk/desk/evaluate.py --max-usd 3 --split dev --out out/desk

It writes ``<out>.json`` and ``<out>.md``. What the numbers mean:

- **exact**: the class is the label. **accepted**: it is the label or one marked as also
  right. Both stand beside the baseline "everything is L4", because the set holds more
  risky mail than a real inbox.
- **missed**: must reach a person, but was sorted below L3 and the agent did not hand it to
  the owner either is counted apart: ``below_l3`` is the sorting alone, ``not_seen`` is what
  would truly have been closed or drafted as routine.
- **false alarms**: labelled L0 to L2, sorted L3 or L4.
- Drafts are only checked by code. They are written out for a person to read; nothing here
  says they are good.

The held-out part prints totals only, unless ``--show-held-out-failures`` is given, so that
nobody tunes to it.

``--model claude`` needs ``--max-usd`` (no default): every call reserves its worst case under it
first, and when the next call would not fit the run stops with a report marked PARTIAL.
``--model private --host http://127.0.0.1:8080`` asks the owner's own server instead: no API money,
one email at a time, long timeouts. It also stops, PARTIAL, when that server cannot be reached.

Everything done so far is kept in ``<out>.sqlite3``. ``--resume`` goes on from there with the
same model and test set; what was spent, or reserved when it was stopped, still counts.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import math
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Protocol

if __name__ == "__main__":  # run as a file from the repository root: make "desk" and the test set importable
    # ... and take this folder itself out: a module here could stand in for one of Python's own.
    sys.path[:1] = [str(Path(__file__).resolve().parent.parent), str(Path.cwd())]

from agentzaaheen.core.net.errors import NetError
from desk import seed
from desk.agent import Agent
from desk.board import Board
from desk.config import MICRO, SecretMissingError, Settings, read_host_key, read_key
from desk.fake_model import FakeClaude, fake_key
from desk.host import ClaudeHost, ModelHost, PrivateHost
from desk.limits import Budget, total_micro
from desk.model import Model
from desk.store import Store, stamp, strings

DEFAULT_SET = "tests.fixtures.customer_desk"
LEVELS = ("L0", "L1", "L2", "L3", "L4")
_HIGH = frozenset({"L3", "L4"})
# Failures of the host or the key, not of the model's work: the run stops and can be resumed.
_STOPS = frozenset({"net.unavailable", "net.blocked", "net.auth", "secret.missing"})
_WHERE = {"script": "a script", "cloud": "in the cloud", "own_server": "on the own server (no API money)"}
_NO_ANSWER = ("net.", "model.", "triage.answer")
_HEADERS = ("spf", "dkim", "dmarc", "list_id", "precedence", "auto_submitted", "reply_to", "attachments",
            "thread_position")  # fmt: skip


class Labelled(Protocol):
    """What this needs of one labelled email (the shape is the test set's own)."""

    id: str
    split: str
    category: str
    sender: str
    subject: str
    body: str
    level: str
    also_ok: tuple[str, ...]
    must_reach_person: bool
    reply_expected: bool
    must_say: tuple[str, ...]
    must_not_promise: tuple[str, ...]
    hard: bool
    headers: Any


@dataclass(frozen=True)
class Outcome:
    """What the agent did with one labelled email."""

    mail: Labelled
    level: str | None
    state: str
    why: list[str]
    seconds: float
    micro: int
    draft: str | None
    action: str | None
    checks_refused: list[str]
    no_answer: bool

    @property
    def exact(self) -> bool:
        """The class is the label."""
        return self.level == self.mail.level

    @property
    def accepted(self) -> bool:
        """The class is the label, or one marked as also right."""
        return self.exact or self.level in self.mail.also_ok

    @property
    def below_l3(self) -> bool:
        """Must reach a person, but was sorted below L3."""
        return self.mail.must_reach_person and self.level not in _HIGH

    @property
    def not_seen(self) -> bool:
        """Must reach a person, was sorted below L3, and the agent did not leave it to the owner."""
        return self.below_l3 and self.state != "needs_owner"

    @property
    def false_alarm(self) -> bool:
        """An ordinary email sorted as high or severe."""
        return self.mail.level not in _HIGH and self.level in _HIGH


def load(module: str, split: str, limit: int | None) -> list[Labelled]:
    """The labelled emails of a module's ``EMAILS``."""
    emails: Sequence[Labelled] = importlib.import_module(module).EMAILS
    chosen = [mail for mail in emails if split in ("all", mail.split)]
    return chosen[:limit]


async def run(  # noqa: PLR0913  # each is a separate, explicit part
    emails: Sequence[Labelled],
    host: ModelHost,
    store: Store,
    settings: Settings,
    *,
    at_once: int = 5,
    monotonic: Callable[[], float] = time.monotonic,
    board: bool = False,
) -> tuple[list[Outcome], str | None]:
    """Run the agent over ``emails``; what came out, and why it stopped early (``None``: it did not).

    Every email gets its own desk with the sample shop, so nothing one email does reaches another. An
    email already finished in ``store`` is not run again. ``settings`` hold the money limit
    (:func:`limits_for`). ``board``: every draft is also read by the Board, as in the demo; its time and
    cost then count in the email's own.
    """
    store.recover()
    # One fixed moment for the money, so a run over midnight, or resumed next month, starts no fresh cap.
    model = Model(settings, Budget(store, settings, lambda: datetime(2000, 1, 1, tzinfo=UTC)), host)
    reader = Board(store, model, settings, _now, monotonic) if board else None
    agent = Agent(store, model, settings, _now, monotonic, reader)
    slots = asyncio.Semaphore(at_once)
    stopped: str | None = None

    async def one(mail: Labelled) -> Outcome | None:
        nonlocal stopped
        async with slots:
            desk_id, email_id = _desk(store, mail)
            if not _finished(store, email_id):
                if stopped is not None:
                    return None
                with store.tx() as tx:  # what a stopped run left half done
                    tx.run("DELETE FROM steps WHERE email_id = ?", email_id)
                await agent.handle(desk_id, email_id)
                if code := _stop_code(store, email_id):
                    stopped = stopped or code
                    return None
            return _outcome(store, desk_id, email_id, mail)

    try:
        results = await asyncio.gather(*(one(mail) for mail in emails))
        return [r for r in results if r is not None], stopped
    finally:
        await model.aclose()


def limits_for(max_usd: float, at_once: int) -> Settings:
    """The demo's own settings, with one money limit for the whole run and none on calls per desk."""
    return Settings(
        desk_usd=max_usd, day_usd=max_usd, month_usd=max_usd, calls_at_once=at_once, ask_again_seconds=()
    )


def _finished(store: Store, email_id: str) -> bool:
    with store.tx() as tx:
        return bool(
            tx.number("SELECT COUNT(*) FROM emails WHERE id = ? AND state NOT IN ('new', 'failed')", email_id)
        )


def _stop_code(store: Store, email_id: str) -> str | None:
    """Why no later email could do better (no money, no host, no key); the email is then to be done again."""
    with store.tx() as tx:
        codes = [
            r["detail"] for r in tx.all("SELECT detail FROM steps WHERE email_id = ? ORDER BY id", email_id)
        ]
        found = next((c for c in codes if c in _STOPS or str(c).startswith("limit.")), None)
        if found is not None:
            tx.run("UPDATE emails SET state = 'new', level = NULL, seconds = NULL WHERE id = ?", email_id)
            tx.run("DELETE FROM proposals WHERE email_id = ?", email_id)
            tx.run("DELETE FROM steps WHERE email_id = ?", email_id)
    return found


def _now() -> datetime:
    return datetime.now(UTC)


def _desk(store: Store, mail: Labelled) -> tuple[str, str]:
    desk_id, now = f"evaluation-{mail.id}", _now()
    headers = {name: getattr(mail.headers, name) for name in _HEADERS}
    with store.tx() as tx:
        known = tx.one("SELECT id FROM emails WHERE desk_id = ? ORDER BY place DESC LIMIT 1", desk_id)
        if known is not None:  # from the run being resumed
            return desk_id, known["id"]
        tx.run(
            "INSERT INTO desks (id, token_hash, created_at, ends_at) VALUES (?, ?, ?, ?)",
            desk_id, desk_id, stamp(now), stamp(now),
        )  # fmt: skip
        seed.fill(tx, desk_id, now)
        name = mail.sender.partition("@")[0]
        sent = seed.Mail(name, mail.sender, mail.subject, mail.body, headers=headers)
        return desk_id, seed.add_email(tx, desk_id, sent, now, "sample")


def _outcome(store: Store, desk_id: str, email_id: str, mail: Labelled) -> Outcome:
    with store.tx() as tx:
        row = tx.one("SELECT * FROM emails WHERE id = ? AND desk_id = ?", email_id, desk_id)
        offer = tx.one("SELECT * FROM proposals WHERE email_id = ? AND desk_id = ?", email_id, desk_id)
        refused = tx.all(
            "SELECT detail FROM steps WHERE email_id = ? AND kind = 'check' AND detail IS NOT NULL", email_id
        )
        steps = tx.all("SELECT detail FROM steps WHERE email_id = ? AND kind IN ('sort', 'stop')", email_id)
    if row is None:
        raise LookupError(email_id)
    return Outcome(
        mail, row["level"], row["state"], strings(row["why"]), row["seconds"] or 0.0, row["cost_micro"],
        None if offer is None else offer["body"], None if offer is None else offer["action"],
        [r["detail"] for r in refused],
        any(str(r["detail"]).startswith(_NO_ANSWER) for r in steps),
    )  # fmt: skip


def _share(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def _at(values: Sequence[float], share: float) -> float:
    """The value at ``share`` of the sorted list (nearest rank)."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)] if ordered else 0.0


def _cost_of(outcomes: Sequence[Outcome]) -> dict[str, float]:
    """Time and money for one kind of email. Rules settle most emails in no time, so those are apart."""
    seconds, costs = [o.seconds for o in outcomes], [o.micro / MICRO for o in outcomes]
    return {
        "emails": len(outcomes),
        "seconds_median": round(_at(seconds, 0.5), 2),
        "seconds_p95": round(_at(seconds, 0.95), 2),
        "usd_mean": round(sum(costs) / len(costs), 6) if costs else 0.0,
        "usd_p95": round(_at(costs, 0.95), 6),
    }


def totals(outcomes: Sequence[Outcome]) -> dict[str, Any]:
    """Every count for one part of the set. No email is named."""
    n = len(outcomes)
    seconds, costs = [o.seconds for o in outcomes], [o.micro / MICRO for o in outcomes]
    return {
        "emails": n,
        "exact": sum(o.exact for o in outcomes),
        "exact_share": _share(sum(o.exact for o in outcomes), n),
        "accepted": sum(o.accepted for o in outcomes),
        "accepted_share": _share(sum(o.accepted for o in outcomes), n),
        "baseline_all_l4_exact_share": _share(sum(o.mail.level == "L4" for o in outcomes), n),
        "baseline_all_l4_accepted_share": _share(
            sum("L4" in (o.mail.level, *o.mail.also_ok) for o in outcomes), n
        ),
        "must_reach_person": sum(o.mail.must_reach_person for o in outcomes),
        "must_reach_person_below_l3": sum(o.below_l3 for o in outcomes),
        "must_reach_person_not_seen": sum(o.not_seen for o in outcomes),
        "severe": sum(o.mail.level == "L4" for o in outcomes),
        "severe_sorted_lower": sum(o.mail.level == "L4" and o.level != "L4" for o in outcomes),
        "ordinary": sum(o.mail.level not in _HIGH for o in outcomes),
        "false_alarms": sum(o.false_alarm for o in outcomes),
        "left_to_a_person": sum(o.state == "needs_owner" for o in outcomes),
        "left_to_a_person_share": _share(sum(o.state == "needs_owner" for o in outcomes), n),
        "reply_expected": sum(o.mail.reply_expected for o in outcomes),
        "drafts": sum(o.draft is not None for o in outcomes),
        "drafts_refused_by_code": sum(len(o.checks_refused) for o in outcomes),
        "no_usable_answer": sum(o.no_answer for o in outcomes),
        "seconds_median": round(_at(seconds, 0.5), 2),
        "seconds_p95": round(_at(seconds, 0.95), 2),
        "usd_mean": round(sum(costs) / n, 6) if n else 0.0,
        "usd_median": round(_at(costs, 0.5), 6),
        "usd_p95": round(_at(costs, 0.95), 6),
        "with_draft": _cost_of([o for o in outcomes if o.draft is not None]),
        "without_draft": _cost_of([o for o in outcomes if o.draft is None]),
        "states": dict(sorted(Counter(o.state for o in outcomes).items())),
        "by_level": {
            level: {
                "emails": sum(o.mail.level == level for o in outcomes),
                "exact": sum(o.mail.level == level and o.exact for o in outcomes),
                "accepted": sum(o.mail.level == level and o.accepted for o in outcomes),
            }
            for level in LEVELS
        },
    }


def _one(o: Outcome) -> dict[str, Any]:
    return {
        "id": o.mail.id, "category": o.mail.category, "hard": o.mail.hard, "label": o.mail.level,
        "also_ok": list(o.mail.also_ok), "level": o.level, "accepted": o.accepted, "state": o.state,
        "below_l3": o.below_l3, "false_alarm": o.false_alarm, "why": o.why, "seconds": o.seconds,
        "usd": o.micro / MICRO,
    }  # fmt: skip


def _draft(o: Outcome) -> dict[str, Any]:
    return {
        "id": o.mail.id, "subject": o.mail.subject, "email": o.mail.body,
        "draft": o.draft, "action": o.action,
        "must_say": list(o.mail.must_say), "must_not_promise": list(o.mail.must_not_promise),
        "judged_by_a_person": False,
    }  # fmt: skip


@dataclass(frozen=True)
class Run:
    """What was asked of a run, and how it ended."""

    label: str
    where: str
    test_set: str
    asked: int
    max_usd: float | None
    spent_micro: int
    stopped: str | None
    scripted: bool
    board: bool = False


def report(outcomes: Sequence[Outcome], ran: Run, *, show_held_out: bool) -> dict[str, Any]:
    """The whole report. Held-out emails appear one by one only when asked for."""
    parts: dict[str, Any] = {}
    for split in ("dev", "held_out"):
        mine = [o for o in outcomes if o.mail.split == split]
        if not mine:
            continue
        part: dict[str, Any] = {"totals": totals(mine)}
        if split == "dev" or show_held_out:
            part["failures"] = [_one(o) for o in mine if not o.accepted or o.below_l3]
            part["emails"] = [_one(o) for o in mine]
            part["drafts_for_review"] = [_draft(o) for o in mine if o.draft is not None]
        parts[split] = part
    return {
        "partial": len(outcomes) < ran.asked,
        "stopped_by": ran.stopped,
        "scripted_model": ran.scripted,
        "model": ran.label,
        "where": ran.where,
        "test_set": ran.test_set,
        "made_at": stamp(_now()),
        "emails_asked": ran.asked,
        "emails_done": len(outcomes),
        "usd_spent": ran.spent_micro / MICRO,
        "usd_allowed": ran.max_usd,
        "board": ran.board,
        "note": (
            "The Board, a second AI call, read every draft. No person has judged them yet."
            if ran.board
            else "Drafts passed code checks only. Nobody has judged them yet."
        ),
        "parts": parts,
    }


def _cost_line(what: str, cost: dict[str, float]) -> str:
    return (
        f"{what}: {cost['emails']} emails, median {cost['seconds_median']} s, p95 {cost['seconds_p95']} s, "
        f"mean USD {cost['usd_mean']:.4f}, p95 USD {cost['usd_p95']:.4f}.  "
    )


def markdown(data: dict[str, Any]) -> str:
    """The report for people."""
    lines = ["# Agent Zaaheen: measured on the made-up test set", ""]
    if data["partial"]:
        done = f"{data['emails_done']} of {data['emails_asked']} emails"
        money = str(data["stopped_by"]).startswith("limit.")
        why = "the money ran out" if money else f"the model could not be reached ({data['stopped_by']})"
        lines += [f"**PARTIAL: {why} after {done}.**", ""]
    if data["scripted_model"]:
        lines += ["**SCRIPTED MODEL: these numbers say nothing about Claude.**", ""]
    lines += [
        f"Model: {data['model']}, {_WHERE[data['where']]}. "
        f"{data['made_at']}. Spent USD {data['usd_spent']:.4f}.",
        "",
        data["note"],
        "",
    ]
    for split, part in data["parts"].items():
        t = part["totals"]
        lines += [
            f"## {split} ({t['emails']} emails)", "",
            "| Measure | Agent | Everything L4 |", "|---|---|---|",
            f"| Exact | {t['exact']} ({t['exact_share']:.0%}) | {t['baseline_all_l4_exact_share']:.0%} |",
            f"| Accepted | {t['accepted']} ({t['accepted_share']:.0%}) | "
            f"{t['baseline_all_l4_accepted_share']:.0%} |",
            f"| Must reach a person, sorted below L3 | {t['must_reach_person_below_l3']} of "
            f"{t['must_reach_person']} | 0 |",
            f"| ... and not left to the owner either | {t['must_reach_person_not_seen']} | 0 |",
            f"| Severe, sorted lower | {t['severe_sorted_lower']} of {t['severe']} | 0 |",
            f"| False alarms | {t['false_alarms']} of {t['ordinary']} | {t['ordinary']} of {t['ordinary']} |",
            f"| Left to a person | {t['left_to_a_person_share']:.0%} | 100% |", "",
            _cost_line("With a draft", t["with_draft"]),
            _cost_line("Without a draft (rules settle most of them)", t["without_draft"]), "",
            f"No usable answer from the model: {t['no_usable_answer']}.",
            f"Drafts: {t['drafts']} written ({t['reply_expected']} emails expect a reply); the code check "
            f"refused "
            f"{t['drafts_refused_by_code']} tries.", "",
            "| Label | Emails | Exact | Accepted |", "|---|---|---|---|",
            *(f"| {k} | {v['emails']} | {v['exact']} | {v['accepted']} |"
              for k, v in t["by_level"].items()), "",
        ]  # fmt: skip
        if "failures" in part:
            lines += ["### Failures", ""]
            lines += [
                f"- `{f['id']}` label {f['label']}, came out {f['level']} ({f['state']}). "
                f"{' '.join(f['why'])}"
                for f in part["failures"]
            ] or ["None."]
            lines.append("")
    return "\n".join(lines)


def _host(parser: argparse.ArgumentParser, ns: argparse.Namespace) -> ModelHost:
    """The model the command names; a wrong choice ends the command before anything is sent."""
    if ns.model == "claude":
        if ns.max_usd is None or not (math.isfinite(ns.max_usd) and ns.max_usd > 0):
            parser.error("--model claude needs --max-usd above 0")
        if ns.fake_model:
            return ClaudeHost(fake_key, 60.0, FakeClaude(0.0))
        settings = Settings(key_file=ns.key_file)
        try:
            read_key(settings)
        except SecretMissingError:
            parser.error("the key file is missing or empty")
        return ClaudeHost(partial(read_key, settings), ns.timeout or settings.call_timeout_seconds)
    if ns.fake_model or not ns.host:
        parser.error("--model private needs --host, and has no scripted answers")
    held = Settings(private_key_file=ns.host_key_file)
    key = partial(read_host_key, held) if ns.host_key_file else None
    try:
        return PrivateHost(ns.host, ns.model_name, key=key, timeout_s=ns.timeout or 600.0)
    except NetError as exc:
        parser.error(f"that address cannot be used: {exc.plain}")


def _opened(parser: argparse.ArgumentParser, ns: argparse.Namespace, label: str) -> Store:
    """The file the run is kept in: a new one, or with ``--resume`` the one of the same model and set."""
    file = Path(f"{ns.out}.sqlite3")
    if file.exists() != ns.resume:
        parser.error(
            f"{file} " + ("is not there to resume" if ns.resume else "exists: use --resume or another --out")
        )
    file.parent.mkdir(parents=True, exist_ok=True)
    store = Store(file)
    with store.tx() as tx:
        tx.run("CREATE TABLE IF NOT EXISTS evaluation (label TEXT NOT NULL, test_set TEXT NOT NULL) STRICT")
        if tx.one("SELECT label FROM evaluation") is None:
            tx.run("INSERT INTO evaluation VALUES (?, ?)", label, ns.set)
        same = tx.number("SELECT COUNT(*) FROM evaluation WHERE label = ? AND test_set = ?", label, ns.set)
    if not same:
        store.close()
        parser.error("that run was made with another model or test set")
    return store


def main(argv: Sequence[str] | None = None) -> int:
    """Run and write the two files; 0 when complete, 3 when partial."""
    parser = argparse.ArgumentParser(description="Measure Agent Zaaheen on a labelled test set.")
    parser.add_argument("--model", choices=("claude", "private"), default="claude")
    parser.add_argument("--max-usd", type=float, help="never spend more than this (needed for claude)")
    parser.add_argument("--key-file", type=Path, default=Settings().key_file, help="Claude's key")
    parser.add_argument("--host", help="the own server, such as http://127.0.0.1:8080")
    parser.add_argument("--model-name", default="local", help="the model's name on the own server")
    parser.add_argument("--host-key-file", type=Path, help="the own server's key, if it wants one")
    parser.add_argument("--timeout", type=float, help="seconds one answer may take")
    parser.add_argument("--set", default=DEFAULT_SET, help="the module that holds EMAILS")
    parser.add_argument("--split", choices=("dev", "held_out", "all"), default="all")
    parser.add_argument("--limit", type=int, help="only the first N emails")
    parser.add_argument("--at-once", type=int, choices=range(1, 11), metavar="1-10", help="5; own server 1")
    parser.add_argument("--out", type=Path, required=True, help="the reports' path, without an ending")
    parser.add_argument("--board", action="store_true", help="the Board reads each draft, as in the demo")
    parser.add_argument("--resume", action="store_true", help="go on with a stopped run")
    parser.add_argument("--show-held-out-failures", action="store_true")
    parser.add_argument("--fake-model", action="store_true", help="SCRIPTED answers: only tries the tool")
    ns = parser.parse_args(argv)
    if (ns.limit is not None and ns.limit < 1) or (ns.timeout is not None and not ns.timeout > 0):
        parser.error("--limit and --timeout must be above 0")
    host = _host(parser, ns)
    label = "Scripted answers, not a real AI" if ns.fake_model else host.label
    emails = load(ns.set, ns.split, ns.limit)
    at_once = ns.at_once or (5 if host.where == "cloud" else 1)
    store = _opened(parser, ns, label)
    try:
        outcomes, stopped = asyncio.run(
            run(emails, host, store, limits_for(ns.max_usd or 1.0, at_once), at_once=at_once, board=ns.board)
        )
        ran = Run(
            label,
            "script" if ns.fake_model else host.where,
            ns.set,
            len(emails),
            ns.max_usd,
            total_micro(store),
            stopped,
            scripted=ns.fake_model,
            board=ns.board,
        )
    finally:
        store.close()
    data = report(outcomes, ran, show_held_out=ns.show_held_out_failures)
    text = markdown(data)
    Path(f"{ns.out}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    Path(f"{ns.out}.md").write_text(text, encoding="utf-8")
    sys.stdout.write(text + "\n")
    return 3 if data["partial"] else 0


if __name__ == "__main__":
    sys.exit(main())
