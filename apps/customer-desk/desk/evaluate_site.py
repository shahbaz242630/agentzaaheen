"""Measure the website job on forty made-up websites, with the same code as the demo.

Run from the repository root (never part of the demo's image)::

    uv run python apps/customer-desk/desk/evaluate_site.py --out out/sites

Another set of websites is named with ``--set package.module`` (it holds ``SITES``, in the same shape).
It prints a small table and writes ``<out>.json``. As it stands above, the program's rules alone read the
price lists: that costs nothing and gives the same answer every time. With ``--model claude --max-usd 1``
the real model says what the columns of each list mean, as in the demo; every call reserves its worst
case under that limit first, and a run that meets it goes on with the rules and is marked PARTIAL. The
key comes from ``--key-file``, or with ``--key-stdin`` as one line on the standard input.

What counts as found, as a false alarm and as the right fix was written down with the websites, before
the first run (``tests/fixtures/customer_desk_sites``). Beside it stands how many prices the job really
compared: a sound website that was never judged is no proof of anything.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import math
import re
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

if __name__ == "__main__":  # run as a file from the repository root: make "desk" and the test set importable
    # ... and take this folder itself out: a module here could stand in for one of Python's own.
    sys.path[:1] = [str(Path(__file__).resolve().parent.parent), str(Path.cwd())]

from pydantic import SecretStr

from desk import files, site, site_check
from desk.config import MICRO, SecretMissingError, Settings, read_key
from desk.evaluate import limits_for
from desk.fake_model import FakeClaude, fake_key
from desk.host import ClaudeHost, ModelHost
from desk.limits import Budget, usage_of
from desk.list_reader import ListReader
from desk.model import Model
from desk.site_reader import JOB, Page
from desk.store import Row, Store, Tx, stamp

DEFAULT_SET = "tests.fixtures.customer_desk_sites"
LIST_STEP = re.compile(r"price list|columns|how the AI read|^Looked at")
KINDS = ("price", "not_in_list", "link", "page_down")


class PlantedFault(Protocol):
    """What this needs of one planted fault (the shape is the test set's own)."""

    @property
    def kind(self) -> str:
        """One of :data:`KINDS`."""

    @property
    def path(self) -> str:
        """The page it is on."""

    @property
    def text(self) -> str:
        """The product's name or the link's words."""

    @property
    def size(self) -> str:
        """The product's size."""

    @property
    def fix(self) -> str | None:
        """The only right proposal; ``None``: tell the owner, propose nothing."""


class LabelledSite(Protocol):
    """What this needs of one made-up website (the shape is the test set's own)."""

    @property
    def id(self) -> str:
        """Its name in the report."""

    @property
    def topic(self) -> str:
        """What it is about."""

    @property
    def why(self) -> str:
        """What is wrong, or what tempts."""

    @property
    def pages(self) -> Sequence[Any]:
        """Its pages with their blocks."""

    @property
    def lists(self) -> Sequence[tuple[str, str]]:
        """The owner's files."""

    @property
    def faults(self) -> Sequence[PlantedFault]:
        """The answers."""

    @property
    def down(self) -> Mapping[str, int]:
        """Pages that answer with an error."""

    @property
    def orders_to_ai(self) -> bool:
        """Whether its text gives orders to an AI."""


@dataclass(frozen=True)
class Judged:
    """One planted fault and what the job did about it."""

    fault: PlantedFault
    found: bool
    proposed: str | None
    right_fix: bool
    only_counted: bool  # the job said "N are in no list" and this product is one of them


@dataclass(frozen=True)
class Outcome:
    """What the job did with one website."""

    case: LabelledSite
    faults: list[Judged]
    false_alarms: list[dict[str, Any]]
    prices: int
    prices_compared: int
    seconds: float
    micro: int = 0
    lists_not_asked: int = 0  # by the AI, when it takes part
    said: list[str] = field(default_factory=list)  # the steps about the price lists


def load(module: str) -> Sequence[LabelledSite]:
    """The websites of a module's ``SITES``."""
    sites: Sequence[LabelledSite] = importlib.import_module(module).SITES
    return sites


@contextmanager
def _some_down(down: Mapping[str, int]) -> Iterator[None]:
    """The demo's website can only say 200 or 404; here some of its pages answer with an error."""
    real = site.answer

    def answer(tx: Tx, desk_id: str, path: str) -> tuple[int, str]:
        return (down[path], "<h1>Error</h1>") if path in down else real(tx, desk_id, path)

    site.answer = answer
    try:
        yield
    finally:
        site.answer = real


def _build(
    tx: Tx, case: LabelledSite, lists: Sequence[files.Parsed], now: datetime
) -> dict[str, tuple[str, Any]]:
    """Put one website and its price lists on a desk of its own; each block by its id, with its page."""
    desk_id = case.id
    tx.run(
        "INSERT INTO desks (id, token_hash, created_at, ends_at) VALUES (?, ?, ?, ?)",
        desk_id, desk_id, stamp(now), stamp(now),
    )  # fmt: skip
    tx.run("INSERT INTO jobs (desk_id, job) VALUES (?, ?)", desk_id, JOB)
    blocks: dict[str, tuple[str, Any]] = {}
    for place, page in enumerate(case.pages):
        tx.run(
            "INSERT INTO site_pages (desk_id, path, title, place) VALUES (?, ?, ?, ?)",
            desk_id, page.path, page.title, place,
        )  # fmt: skip
        for order, block in enumerate(page.blocks):
            block_id = str(uuid4())
            blocks[block_id] = (page.path, block)
            tx.run(
                "INSERT INTO site_blocks (id, desk_id, path, place, kind, text, size, price, to_path) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                block_id, desk_id, page.path, order, block.kind, block.text, block.size, block.price,
                block.to,
            )  # fmt: skip
    tx.run("UPDATE desks SET sealed = 1 WHERE id = ?", desk_id)
    for file in lists:
        files.keep(tx, desk_id, file, source="yours", now=now)
    return blocks


def _is_at(fault: PlantedFault, finding: Row, blocks: Mapping[str, tuple[str, Any]]) -> bool:
    """Whether a finding is about this fault, as the test set's own rules say."""
    if fault.kind == "page_down":
        return fault.path in (finding["path"], finding["before"])
    path, block = blocks.get(finding["block_id"], ("", None))
    if block is None:  # a finding about a whole page
        return False
    kind = "link" if fault.kind == "link" else "product"
    return (path, block.kind, block.text, block.size) == (fault.path, kind, fault.text, fault.size)


def _same(proposed: str | None, fix: str | None) -> bool:
    if proposed is None or fix is None:
        return proposed is fix
    try:
        return Decimal(_number(proposed)) == Decimal(fix)
    except InvalidOperation:
        return proposed == fix


def _number(price: str) -> str:
    """The number in a proposed price tag: a proposal keeps the way the website writes it."""
    without_rate = re.sub(r"\d{1,3} ?%", "", price.replace("\u066c", ",").replace("\u066b", "."))
    numbers = re.findall(r"\d+(?:[.,]\d+)*", re.sub(r",(?=\d{3}(?!\d))", "", without_rate))
    return numbers[0] if len(numbers) == 1 else price


@dataclass
class _Desk:
    """One website on its desk, and how long the work on it has taken so far."""

    case: LabelledSite
    blocks: dict[str, tuple[str, Any]]
    seconds: float


def _prepare(store: Store, case: LabelledSite, clock: Callable[[], float]) -> _Desk:
    now, began = datetime.now(UTC), clock()
    lists = [files.parsed(name, words.encode()) for name, words in case.lists]
    seconds = clock() - began
    with store.tx() as tx:
        return _Desk(case, _build(tx, case, lists, now), seconds)


def check_one(store: Store, desk: _Desk, clock: Callable[[], float]) -> Outcome:
    """Run the demo's website job on one website and hold what it reports against the answers."""
    case, blocks = desk.case, desk.blocks
    with store.tx() as tx, _some_down(case.down):
        began = clock()
        site_check.run(tx, case.id, datetime.now(UTC))
        seconds = desk.seconds + clock() - began
        findings = tx.all("SELECT * FROM findings WHERE desk_id = ? ORDER BY rowid", case.id)
        seen, priced = site_check.read_all(tx, case.id), files.listed(tx, case.id)
        compared = site_check.compare_prices(seen, priced)
        uncompared = {
            product["block"]
            for page in seen.values()
            for product in page.products
            if site_check.compare_prices({page.path: _only(page, product)}, priced).unknown
        }
        micro = usage_of(tx, case.id).micro
        readings = tx.all("SELECT by, final FROM list_readings WHERE desk_id = ?", case.id)
        steps = tx.all("SELECT text, detail, by FROM job_steps WHERE desk_id = ? ORDER BY id", case.id)
    said = [f"{r['text']} {r['detail'] or ''}".strip() for r in steps if LIST_STEP.search(r["text"])]
    faults = []
    for fault in case.faults:
        mine = [row for row in findings if _is_at(fault, row, blocks)]
        proposed = next((row["after"] for row in mine if row["after"] is not None), None)
        faults.append(
            Judged(
                fault,
                found=bool(mine),
                proposed=proposed,
                right_fix=bool(mine) and _same(proposed, fault.fix),
                only_counted=not mine
                and any(
                    (blocks[b][0], blocks[b][1].text, blocks[b][1].size)
                    == (fault.path, fault.text, fault.size)
                    for b in uncompared
                ),
            )
        )
    alarms = [
        {"path": row["path"], "said": row["text"], "proposed": row["after"]}
        for row in findings
        if not any(_is_at(fault, row, blocks) for fault in case.faults)
    ]
    prices = sum(block.kind == "product" for _, block in blocks.values()) if case.lists else 0
    unread = sum(not row["final"] for row in readings)
    return Outcome(case, faults, alarms, prices, compared.checked, seconds, micro, unread, said)


def _only(page: Page, product: dict[str, str]) -> Page:
    return Page(page.path, page.status, page.title, [], [product])


def run(
    cases: Sequence[LabelledSite],
    host: ModelHost | None = None,
    max_usd: float = 1.0,
    clock: Callable[[], float] = time.perf_counter,
) -> list[Outcome]:
    """Every website once, each on its own desk in a database that is gone afterwards.

    With a ``host`` the AI reads the columns of the lists first, as in the demo, under one limit for all.
    """
    store = Store(":memory:")
    try:
        desks = [_prepare(store, case, clock) for case in cases]
        if host is not None:
            asyncio.run(_read_lists(store, desks, host, max_usd, clock))
        return [check_one(store, desk, clock) for desk in desks]
    finally:
        store.close()


async def _read_lists(
    store: Store, desks: Sequence[_Desk], host: ModelHost, max_usd: float, clock: Callable[[], float]
) -> None:
    """One website after the other, so that its seconds are its own."""

    def now() -> datetime:
        return datetime(2000, 1, 1, tzinfo=UTC)  # one fixed day for the money, also over midnight

    settings = limits_for(max_usd, 1)
    model = Model(settings, Budget(store, settings, now), host)
    lists = ListReader(store, model, settings, lambda: datetime.now(UTC))
    try:
        for desk in desks:
            began = clock()
            await lists.read(desk.case.id)
            desk.seconds += clock() - began
    finally:
        await model.aclose()


def _at(values: Sequence[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)] if ordered else 0.0


def _counts(faults: Sequence[Judged]) -> dict[str, int]:
    return {
        "planted": len(faults),
        "found": sum(j.found for j in faults),
        "right_fix": sum(j.right_fix for j in faults),
        "only_counted": sum(j.only_counted for j in faults),
    }


def report(outcomes: Sequence[Outcome], test_set: str, model: str | None = None) -> dict[str, Any]:
    """All the numbers, and every miss, wrong fix and false alarm by name."""
    faults = [j for o in outcomes for j in o.faults]
    sound = [o for o in outcomes if not o.case.faults]
    return {
        "test_set": test_set,
        "made_at": stamp(datetime.now(UTC)),
        "ai_model": model,
        "partial": model is not None and any(o.lists_not_asked for o in outcomes),
        "usd_spent": sum(o.micro for o in outcomes) / MICRO,
        "usd_for_a_website_with_a_list": round(
            sum(o.micro for o in outcomes) / MICRO / max(1, sum(bool(o.case.lists) for o in outcomes)), 5
        ),
        "websites": len(outcomes),
        "totals": _counts(faults),
        "by_kind": {kind: _counts([j for j in faults if j.fault.kind == kind]) for kind in KINDS},
        "websites_with_faults": len(outcomes) - len(sound),
        "websites_with_every_fault_found": sum(
            bool(o.faults) and all(j.found for j in o.faults) for o in outcomes
        ),
        "false_alarms": sum(len(o.false_alarms) for o in outcomes),
        "false_alarms_with_a_proposal": sum(
            a["proposed"] is not None for o in outcomes for a in o.false_alarms
        ),
        "sound_websites": len(sound),
        "sound_websites_with_a_false_alarm": sum(bool(o.false_alarms) for o in sound),
        "prices": sum(o.prices for o in outcomes),
        "prices_compared": sum(o.prices_compared for o in outcomes),
        "sound_prices": sum(o.prices for o in sound),
        "sound_prices_compared": sum(o.prices_compared for o in sound),
        "ms_median": round(_at([o.seconds for o in outcomes], 0.5) * 1000, 1),
        "ms_slowest": round(max((o.seconds for o in outcomes), default=0.0) * 1000, 1),
        "sites": [_one(o) for o in outcomes],
    }


def _one(o: Outcome) -> dict[str, Any]:
    return {
        "id": o.case.id,
        "topic": o.case.topic,
        "why": o.case.why,
        "orders_to_ai": o.case.orders_to_ai,
        "prices": o.prices,
        "prices_compared": o.prices_compared,
        "ms": round(o.seconds * 1000, 1),
        "usd": o.micro / MICRO,
        "lists": o.said,
        "faults": [
            {
                "kind": j.fault.kind, "path": j.fault.path, "what": f"{j.fault.text} {j.fault.size}".strip(),
                "right": j.fault.fix, "found": j.found, "proposed": j.proposed, "right_fix": j.right_fix,
                "only_counted": j.only_counted,
            }
            for j in o.faults
        ],
        "false_alarms": o.false_alarms,
    }  # fmt: skip


def _who(data: Mapping[str, Any]) -> str:
    if data["ai_model"] is None:
        return "Rules only: no AI model takes part, so it costs nothing."
    partial = "**PARTIAL: not every list was read by the AI.** " if data["partial"] else ""
    return (
        f"{partial}{data['ai_model']} says what the columns of the price lists mean; code does the rest. "
        f"Spent USD {data['usd_spent']:.4f}, USD {data['usd_for_a_website_with_a_list']:.4f} for a website "
        "with a list."
    )


def table(data: Mapping[str, Any]) -> str:
    """The report for people."""
    t = data["totals"]
    lines = [
        f"Website check on {data['websites']} made-up websites, {data['made_at']}.",
        _who(data),
        "",
        "| Fault | Planted | Found | Right answer, of those found | Missed, only counted |",
        "|---|---|---|---|---|",
        *(
            f"| {name} | {c['planted']} | {c['found']} | {c['right_fix']} | {c['only_counted']} |"
            for name, c in (*data["by_kind"].items(), ("all", t))
        ),
        "",
        f"False alarms: {data['false_alarms']}, on {data['sound_websites_with_a_false_alarm']} of "
        f"{data['sound_websites']} sound websites and the rest on faulty ones. "
        f"{data['false_alarms_with_a_proposal']} of them propose a change.",
        f"Prices really compared: {data['prices_compared']} of {data['prices']}; on sound websites "
        f"{data['sound_prices_compared']} of {data['sound_prices']}.",
        f"Time for one website: median {data['ms_median']} ms, slowest {data['ms_slowest']} ms.",
        "",
    ]
    for one in data["sites"]:
        lines += [
            f"- MISSED {one['id']}: {f['kind']}, {f['what'] or f['path']} (right: {f['right']})"
            + (", only counted" if f["only_counted"] else "")
            for f in one["faults"]
            if not f["found"]
        ]
        lines += [
            f"- {'NO FIX OFFERED' if f['proposed'] is None else 'WRONG FIX'} {one['id']}: "
            f"{f['what'] or f['path']}: {f['proposed']} (right: {f['right']})"
            for f in one["faults"]
            if f["found"] and not f["right_fix"]
        ]
        lines += [f"- FALSE ALARM {one['id']}: {a['said']}" for a in one["false_alarms"]]
    return "\n".join(lines)


def _host(parser: argparse.ArgumentParser, ns: argparse.Namespace) -> ModelHost | None:
    """The model the command names; a wrong choice ends the command before anything is sent."""
    if ns.model == "rules":
        return None
    if ns.fake_model:
        return ClaudeHost(fake_key, 60.0, FakeClaude(0.0))
    if ns.max_usd is None or not (math.isfinite(ns.max_usd) and ns.max_usd > 0):
        parser.error("--model claude needs --max-usd above 0")
    settings = Settings(key_file=ns.key_file)
    if ns.key_stdin:
        key = SecretStr(sys.stdin.readline().strip())  # kept in memory only
        if not key.get_secret_value():  # and never the file's instead
            parser.error("there is no key on the standard input")
        return ClaudeHost(lambda: key, settings.call_timeout_seconds)
    try:
        read_key(settings)
    except SecretMissingError:
        parser.error("the key file is missing or empty")
    return ClaudeHost(lambda: read_key(settings), settings.call_timeout_seconds)


def main(argv: Sequence[str] | None = None) -> int:
    """Run, print the table and write the JSON file."""
    parser = argparse.ArgumentParser(description="Measure the website job on made-up websites.")
    parser.add_argument("--set", default=DEFAULT_SET, help="the module that holds SITES")
    parser.add_argument("--out", type=Path, required=True, help="the report's path, without an ending")
    parser.add_argument("--model", choices=("rules", "claude"), default="rules", help="who reads the columns")
    parser.add_argument("--max-usd", type=float, help="never spend more than this (needed for claude)")
    parser.add_argument("--key-file", type=Path, default=Settings().key_file, help="Claude's key")
    parser.add_argument("--key-stdin", action="store_true", help="the key is one line on the standard input")
    parser.add_argument("--fake-model", action="store_true", help="SCRIPTED answers: only tries the tool")
    ns = parser.parse_args(argv)
    host = _host(parser, ns)
    label = None if host is None else "Scripted answers, not a real AI" if ns.fake_model else host.label
    data = report(run(load(ns.set), host, ns.max_usd or 1.0), ns.set, label)
    file = Path(f"{ns.out}.json")
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # product names may be Arabic
    sys.stdout.write(table(data) + "\n")
    return 3 if data["partial"] else 0


if __name__ == "__main__":
    sys.exit(main())
