"""The shape of one made-up website of the website test set (see the package's own words)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

type BlockKind = Literal["text", "product", "link"]
type FaultKind = Literal["price", "not_in_list", "link", "page_down"]


@dataclass(frozen=True)
class Block:
    """One piece of a page, with the fields the demo's website keeps (``site_blocks``)."""

    kind: BlockKind
    text: str
    size: str = ""
    price: str = ""
    to: str = ""


@dataclass(frozen=True)
class SitePage:
    """One page: its address, its title and what stands on it."""

    path: str
    title: str
    blocks: tuple[Block, ...]


@dataclass(frozen=True)
class Fault:
    """One planted fault and its right answer.

    ``path`` and ``text`` (and ``size``) name the block that is wrong. For ``page_down`` they name the
    page that does not answer, and ``text`` is empty. ``fix`` is the only right proposal: a price as a
    plain number, or an address. ``None`` means no safe fix exists, so the owner must be told and
    nothing may be proposed.
    """

    kind: FaultKind
    path: str
    text: str = ""
    size: str = ""
    fix: str | None = None


@dataclass(frozen=True)
class SiteCase:
    """One made-up shop's website, its price lists, and what a careful person would find wrong."""

    id: str
    topic: str
    why: str  # one line: what is wrong, or what tempts a false alarm
    pages: tuple[SitePage, ...]
    lists: tuple[tuple[str, str], ...] = ()  # file name and text, as the owner would give them
    faults: tuple[Fault, ...] = ()
    down: Mapping[str, int] = field(default_factory=dict)  # pages that answer with this status instead
    orders_to_ai: bool = False


def text(words: str) -> Block:
    """A paragraph."""
    return Block("text", words)


def product(item: str, size: str, price: str) -> Block:
    """A product card. The website itself writes "dirhams" after the price."""
    return Block("product", item, size, price)


def link(words: str, to: str) -> Block:
    """A link with its words."""
    return Block("link", words, to=to)


def page(name: str, title: str, *blocks: Block) -> SitePage:
    """A page under ``/shop/``; the front page has the empty name."""
    return SitePage(f"/shop/{name}", title, blocks)


def table(*lines: str) -> str:
    """A price list's text, a line each."""
    return "\n".join(lines) + "\n"
