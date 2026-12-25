"""Reading the made-up website as a visitor sees it, and the one place that changes it.

Used by the website job (``site_check``) and, after the owner's yes, by ``approvals``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser

from desk import site
from desk.store import Row, Tx

JOB = "website"
_FIELDS = frozenset({"item", "size", "price"})


@dataclass
class Page:
    """One page as the agent read it."""

    path: str
    status: int
    title: str = ""
    links: list[tuple[str, str, str]] = field(default_factory=list)  # address, words, block id
    products: list[dict[str, str]] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)


class _Reader(HTMLParser):
    """Takes the title, the links and the products out of a page, as a visitor sees them."""

    def __init__(self, page: Page) -> None:
        super().__init__()
        self._page, self._into = page, ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """A tag opens."""
        found = {name: value or "" for name, value in attrs}
        self._into = ""
        if tag == "a":
            self._page.links.append((found.get("href", ""), "", found.get("data-block", "")))
            self._into = "a"
        elif found.get("class") == "product":
            self._page.products.append({"block": found.get("data-block", "")})
        elif found.get("class") in _FIELDS:
            self._into = found["class"]
        elif found.get("class") == "lead":
            self._page.texts.append("")
            self._into = "lead"
        elif tag == "h1":
            self._into = "h1"

    def handle_endtag(self, tag: str) -> None:  # noqa: ARG002  # the parser's own shape
        """A tag closes."""
        self._into = ""

    def handle_data(self, data: str) -> None:
        """The words inside it."""
        if self._into == "h1":
            self._page.title += data
        elif self._into == "lead":
            self._page.texts[-1] += data
        elif self._into == "a":
            to, words, block = self._page.links[-1]
            self._page.links[-1] = (to, words + data, block)
        elif self._into:
            self._page.products[-1][self._into] = self._page.products[-1].get(self._into, "") + data


def price_tag(shown: str) -> str:
    """A price exactly as it is kept: what the page shows, without the word the page itself adds."""
    return shown.removesuffix(site.AFTER_PRICE)


def read_page(tx: Tx, desk_id: str, path: str) -> Page:
    """Read one page of this desk's own website."""
    status, html = site.answer(tx, desk_id, path)
    page = Page(path, status)
    reader = _Reader(page)
    reader.feed(html)
    reader.close()
    return page


def count(tx: Tx, desk_id: str, state: str) -> int:
    """How many findings are in this state."""
    return tx.number("SELECT COUNT(*) FROM findings WHERE desk_id = ? AND state = ?", desk_id, state)


def settle(tx: Tx, desk_id: str) -> None:
    """The job's state, from what is still open."""
    state = "done"
    if count(tx, desk_id, "waiting"):
        state = "needs_approval"
    elif count(tx, desk_id, "owner"):
        state = "needs_owner"
    tx.run("UPDATE jobs SET state = ? WHERE desk_id = ? AND job = ?", state, desk_id, JOB)


def carry_out(tx: Tx, desk_id: str, proposal: Row, now: datetime) -> bool:
    """Change the one block an approved proposal names, then read that page again.

    ``False``: the page changed since, so nothing was done. The database checks the approval again.
    """
    change = json.loads(proposal["action"])
    column = {"price": "price", "link": "to_path"}[change["kind"]]
    changed = tx.run(
        f"UPDATE site_blocks SET {column} = ?, proposal_id = ? WHERE desk_id = ? AND id = ? AND {column} = ?",  # noqa: S608  # the column is one of the two fixed names above
        change["after"], proposal["id"], desk_id, change["block"], change["before"],
    )  # fmt: skip
    if changed != 1:
        return False
    tx.job_step(
        desk_id,
        JOB,
        now,
        "act",
        f"Changed {change['before']} to {change['after']} on {change['page']}.",
        by="code",
    )
    clean = _looks_right(tx, desk_id, change)
    text = "Read the page again: it is right now." if clean else "Read the page again: it is still not right."
    tx.job_step(desk_id, JOB, now, "check", text, by="code")
    state = "fixed" if clean else "owner"
    tx.run(
        "UPDATE findings SET state = ? WHERE desk_id = ? AND proposal_id = ?", state, desk_id, proposal["id"]
    )
    settle(tx, desk_id)
    return True


def _looks_right(tx: Tx, desk_id: str, change: dict[str, str]) -> bool:
    page = read_page(tx, desk_id, change["page"])
    if change["kind"] == "price":
        return any(
            p["block"] == change["block"] and price_tag(p.get("price", "")) == change["after"]
            for p in page.products
        )
    linked = any(block == change["block"] and to == change["after"] for to, _, block in page.links)
    return linked and read_page(tx, desk_id, change["after"]).status == 200
