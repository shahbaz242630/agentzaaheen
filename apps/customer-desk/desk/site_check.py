"""The website job: read every page, follow every link, compare every price. Code only, no model.

It reads the desk's own made-up website through ``site.answer``, starting at its front page
and following only links that stay under ``/shop/``. A price is only judged against a price
list the owner gave; without one it is not judged at all. What can be put right safely becomes
a proposal with "before" and "after"; everything else is told to the owner.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from difflib import get_close_matches
from uuid import uuid4

from desk import approvals, files, site
from desk.site_reader import JOB, Page, count, read_page, settle
from desk.store import Row, Tx
from desk.words import amount, item_words

MAX_PAGES = 40
_CLOSE = 0.75  # how alike two addresses must be before one is offered for the other


@dataclass(frozen=True)
class Problem:
    """One thing that is wrong. ``after`` is the safe fix, if there is one."""

    kind: str
    path: str
    block: str
    text: str
    before: str
    after: str | None


def read_all(tx: Tx, desk_id: str) -> dict[str, Page]:
    """Every page that can be reached from the front page by links inside the website."""
    found: dict[str, Page] = {}
    waiting = [site.ROOT]
    while waiting and len(found) < MAX_PAGES:
        path = waiting.pop(0)
        if path in found:
            continue
        found[path] = read_page(tx, desk_id, path)
        if found[path].status == 200:
            waiting += [
                to for to, _, _ in found[path].links if to.startswith(site.ROOT) and to != site.STYLE_PATH
            ]
    return found


def _name(path: str) -> str:
    """A page's own part of its address: what somebody misspells."""
    return path.removeprefix(site.ROOT)


def broken_links(seen: dict[str, Page]) -> list[Problem]:
    """Links to pages that do not answer, with the page they most likely meant."""
    names = {_name(path): path for path, page in seen.items() if page.status == 200 and _name(path)}
    problems = []
    for page in seen.values():
        for to, words, block in page.links if page.status == 200 else []:
            if not block or to not in seen or seen[to].status == 200:
                continue
            meant = get_close_matches(_name(to), names, n=2, cutoff=_CLOSE)
            after = names[meant[0]] if len(meant) == 1 else None
            text = f'The link "{words}" goes to {to}, which does not exist.'
            problems.append(Problem("link", page.path, block, text, to, after))
    return problems


@dataclass(frozen=True)
class Compared:
    """How the prices compare with the owner's lists."""

    problems: list[Problem]
    names: list[str]  # the lists used
    checked: int
    unknown: int  # on the website, but in no list


def compare_prices(seen: dict[str, Page], lists: Sequence[Row]) -> Compared:
    """Every price on the website against the owner's price lists."""
    known: dict[tuple[frozenset[str], str], list[files.Offer]] = {}
    names = []
    for row in lists:
        priced = files.offers(row)
        if priced:
            names.append(str(row["name"]))
        for offer in priced:
            known.setdefault((frozenset(item_words(offer.item)), offer.size), []).append(offer)
    problems, checked, unknown = [], 0, 0
    for page in seen.values():
        for product in page.products if names else []:
            item, size = product.get("item", ""), product.get("size", "")
            shown = amount(product.get("price", "")) or ""
            words = frozenset(item_words(item))
            fits = known.get((words, size)) or known.get((words, "")) or []
            fits = [offer for offer in fits if offer.currency == files.SHOP_CURRENCY]
            if not fits:
                unknown += 1
                continue
            checked += 1
            prices = {offer.price for offer in fits}
            if prices == {shown}:
                continue
            name = f"{item}, size {size}"
            if len(prices) > 1:
                text, after = f"{name}: your files give different prices, so I did not choose one.", None
            else:
                after = fits[0].price
                text = f"{name}: the website says {shown}, {fits[0].file} line {fits[0].line} says {after}."
            problems.append(Problem("price", page.path, product["block"], text, shown, after))
    return Compared(problems, names, checked, unknown)


def run(tx: Tx, desk_id: str, now: datetime) -> None:
    """Check the whole website and keep what was found, with a proposal for each safe fix."""
    seen = read_all(tx, desk_id)
    for page in seen.values():
        tx.run(
            "UPDATE site_pages SET status = ? WHERE desk_id = ? AND path = ?", page.status, desk_id, page.path
        )
    alive = sum(page.status == 200 for page in seen.values())
    tx.job_step(desk_id, JOB, now, "read", f"Read your website: {alive} pages answer.", by="code",
                detail="\n".join(f"{p.path} {p.status}" for p in seen.values()))  # fmt: skip
    links = broken_links(seen)
    tx.job_step(
        desk_id,
        JOB,
        now,
        "check",
        f"Followed every link: {_said(len(links), 'is', 'are')} broken.",
        by="code",
    )
    prices = compare_prices(seen, files.all_of(tx, desk_id))
    if prices.names:
        wrong = len(prices.problems)
        result = f"{_said(wrong, 'does', 'do')} not match" if wrong else "all match"
        text = f"Compared {prices.checked} prices with {', '.join(prices.names)}: {result}."
        if prices.unknown:
            text += f" {prices.unknown} are in no list, so I did not judge them."
    else:
        text = "You gave me no price list, so I did not check any price. I do not guess."
    tx.job_step(desk_id, JOB, now, "compare", text, by="code")
    tx.run("UPDATE desks SET price_list = ? WHERE id = ?", ", ".join(prices.names) or None, desk_id)
    _keep(tx, desk_id, [*links, *prices.problems], titles={p.path: p.title for p in seen.values()})
    settle(tx, desk_id)
    waiting = count(tx, desk_id, "waiting")
    if waiting:
        fixes = "fix waits" if waiting == 1 else "fixes wait"
        text = f"{waiting} {fixes} for your yes. Nothing changes before it."
        tx.job_step(desk_id, JOB, now, "wait", text, by="code")


def _said(count: int, one: str, many: str) -> str:
    return f"{count or 'none'} {one if count == 1 else many}"


def _keep(tx: Tx, desk_id: str, problems: Sequence[Problem], titles: dict[str, str]) -> None:
    """Keep the findings: what still stands stays as it is, what is gone goes, what is new is added.

    A fix the owner turned down is not proposed again while nothing about it changed.
    """
    before = {
        (row["block_id"], row["before"], row["after"]): row
        for row in tx.all("SELECT * FROM findings WHERE desk_id = ? AND state != 'fixed'", desk_id)
    }
    for problem in problems:
        if before.pop((problem.block, problem.before, problem.after), None) is not None:
            continue
        proposal_id = None
        if problem.after is not None:
            proposal_id = approvals.propose_change(
                tx, desk_id, block=problem.block, path=problem.path, title=titles[problem.path],
                what=problem.text, before=problem.before, after=problem.after, kind=problem.kind,
            )  # fmt: skip
        tx.run(
            "INSERT INTO findings (id, desk_id, kind, path, page_title, block_id, text, before, "
            "after, state, "
            "proposal_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            str(uuid4()), desk_id, problem.kind, problem.path, titles[problem.path], problem.block,
            problem.text, problem.before, problem.after, "waiting" if proposal_id else "owner", proposal_id,
        )  # fmt: skip
    for gone in before.values():
        tx.run("DELETE FROM findings WHERE id = ?", gone["id"])
        tx.run(
            "UPDATE proposals SET state = 'turned_down' WHERE id = ? AND state = 'open'", gone["proposal_id"]
        )
