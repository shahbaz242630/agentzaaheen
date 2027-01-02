"""Whether a price in an answer stands on the page its source number points at.

From a live run (22 Dec 2026): an answer comparing two price pages gave the
second product's prices the number of the first product's page. The number
pointed at a real, opened page, so no other check saw it.

:class:`SourcePrices` keeps, for one run, the amounts of money each opened
page showed and those the other tools' answers (search excerpts) showed beside
a link. :meth:`SourcePrices.misplaced` then names the amounts on a line with
source numbers that none of the cited sources shows **and another opened page
does**. An amount no opened page shows is never named: it may be worked out,
come from an excerpt, or stand below where a page was cut. $0 is never named.

Amounts are compared by currency and value, however they are written: ``$1,200``,
``USD 1200.00`` and ``1 200 USD`` are the same. Every kind of dollar counts as
one currency, and a number that can be read two ways (``1.200``) matches either:
the check would rather miss a wrong number than doubt a right one.

Page text is someone else's words: it is only searched for amounts here, never
logged or repeated. What comes out is the amount as the answer wrote it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal

Amount = tuple[str, Decimal]  # (currency, value)

MAX_NAMED = 5  # amounts named for one finding
_CODES = "USD|EUR|GBP|AED|SAR|QAR|KWD|BHD|OMR|INR|PKR|CAD|AUD|NZD|SGD|HKD|CHF|JPY|CNY|SEK|NOK|DKK"
_MONEY = rf"(?:\b(?:US|CA|AU|NZ|HK|A|C|S))?\$|[€£¥₹]|\b(?:{_CODES}|Dhs?)\b\.?"
_SPACE = "[ \u00a0\u202f]"
# Digits with "," or "." groups, then groups of three set apart by a space ("1 200"). Every repeat is
# bounded, so a hostile page cannot make the search slow.
_NUMBER = rf"\d{{1,12}}(?:[.,]\d{{1,12}}){{0,4}}(?:{_SPACE}\d{{3}}(?!\d)){{0,3}}(?:[.,]\d{{1,2}}(?!\d))?"
_TIMES = r"(?:(?:[kKmMbB]|bn)\b|[ ](?:thousand|million|billion)\b)?"
_AMOUNT = re.compile(
    rf"(?P<before>{_MONEY})\s{{0,3}}(?P<n1>{_NUMBER})(?P<t1>{_TIMES})"
    rf"|(?<![\d.,])(?P<n2>{_NUMBER})(?P<t2>{_TIMES})\s{{0,3}}(?P<after>{_MONEY})(?!\s{{0,3}}\d)"
)
_SIGNS = {"€": "EUR", "£": "GBP", "¥": "JPY", "₹": "INR", "Dh": "AED", "Dhs": "AED"}
_DOLLARS = frozenset({"USD", "CAD", "AUD", "NZD", "SGD", "HKD"})
_TIMES_BY = {"k": 1_000, "t": 1_000, "m": 1_000_000, "b": 1_000_000_000}  # by the word's first letter
_COMMAS = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?")  # 1,200.50
_POINTS = re.compile(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?")  # 1.200,50
_LINK = re.compile(r"https://[^\s<>\"'`)\]]+")
_ADDRESS = re.compile(r"^Address: (https://\S+)$", re.MULTILINE)  # web.read's own line: where it ended up
_BLANK = re.compile(r"\n[ \t]*\n")
# A claim's source numbers: [1] or [2, 3], as the answer writes them.
MARKER = re.compile(r"\[\s*(\d{1,3}(?:\s*,\s*\d{1,3})*)\s*\]")


def marker_numbers(found: re.Match[str]) -> list[int]:
    """The numbers inside one source marker."""
    return [int(n) for n in found.group(1).split(",")]


def _currency(sign: str) -> str:
    sign = sign.rstrip(".")
    return "$" if sign.endswith("$") or sign in _DOLLARS else _SIGNS.get(sign, sign)


def _values(number: str) -> set[Decimal]:
    """Every way a written number can be read: "1.200" is 1.2 or 1200, "20 100" is 20100 or 20."""
    parts = re.split(_SPACE, number)
    read: set[Decimal] = set()
    for text in {"".join(parts), parts[0]}:
        ways = set()
        if _COMMAS.fullmatch(text):
            ways.add(text.replace(",", ""))
        if _POINTS.fullmatch(text):
            ways.add(text.replace(".", "").replace(",", "."))
        if text.count(",") + text.count(".") <= 1:
            ways.add(text.replace(",", "."))  # one mark may be the decimal point: 19.99 or 19,99
        read |= {Decimal(way) for way in ways}
    return read


def _amounts(text: str) -> Iterable[tuple[str, frozenset[Amount]]]:
    """Each amount of money in ``text``: as written, and every (currency, value) it can mean."""
    for found in _AMOUNT.finditer(text):
        first = found["before"] is not None
        currency = _currency(found["before"] if first else found["after"])
        times = (found["t1"] if first else found["t2"]).strip().lower()
        by = _TIMES_BY[times[0]] if times else 1
        values = _values(found["n1"] if first else found["n2"])
        yield " ".join(found[0].split()), frozenset((currency, value * by) for value in values)


def count_amounts(text: str) -> int:
    """How many amounts of money ``text`` writes."""
    return sum(1 for _ in _AMOUNT.finditer(text))


def has_amount(text: str) -> bool:
    """Whether ``text`` names an amount of money."""
    return _AMOUNT.search(text) is not None


def amounts_in(text: str) -> frozenset[Amount]:
    """Every (currency, value) that the amounts of money in ``text`` can mean."""
    return frozenset(amount for _, ways in _amounts(text) for amount in ways)


def _key(link: str) -> str:
    """A link without its #part and last slash: the same page."""
    return link.split("#", 1)[0].rstrip("/")


@dataclass(frozen=True)
class _Seen:
    """What one opened page, or one part of another tool's answer, showed: its links and amounts."""

    keys: frozenset[str]
    link: str  # the address to cite ("" for a part of another tool's answer)
    amounts: frozenset[Amount]


@dataclass(frozen=True)
class Misplaced:
    """An amount whose cited sources do not show it: ``right`` are the listed numbers that do.

    ``link`` is the opened page that shows it, for when the answer did not list that page.
    """

    said: str
    cited: tuple[int, ...]
    right: tuple[int, ...]
    link: str


class SourcePrices:
    """The amounts of money one run's tools showed, by the source that showed them."""

    def __init__(self) -> None:
        self._pages: list[_Seen] = []
        self._excerpts: list[_Seen] = []

    def opened(self, url: str, answer: str) -> None:
        """A page ``web.read`` opened: known by the address asked for and the one it ended at."""
        ended = _ADDRESS.search(answer)
        link = ended.group(1) if ended else url
        self._pages.append(_Seen(frozenset({_key(url), _key(link)}), link, amounts_in(answer)))

    def is_open(self, link: str) -> bool:
        """Whether ``link`` is a page this run opened, by the address asked for or the one it ended at."""
        return any(_key(link) in page.keys for page in self._pages)

    def answered(self, answer: str) -> None:
        """Another tool's answer: the amounts in each part of it (up to a blank line) go with its links."""
        for part in _BLANK.split(answer):
            keys = frozenset(_key(link.rstrip(".,;:")) for link in _LINK.findall(part))
            amounts = amounts_in(part)
            if keys and amounts:
                self._excerpts.append(_Seen(keys, "", amounts))

    def misplaced(self, text: str, links: Mapping[int, str]) -> tuple[Misplaced, ...]:
        """The amounts in ``text`` that stand on another opened page, not on the sources their line cites.

        ``links`` is what each source number in ``text`` points at.
        """
        found: dict[str, Misplaced] = {}
        for line in text.splitlines():
            cited = tuple(dict.fromkeys(n for m in MARKER.finditer(line) for n in marker_numbers(m)))
            keys = {_key(links[n]) for n in cited if n in links}
            if not keys:
                continue
            backing = [seen.amounts for seen in (*self._pages, *self._excerpts) if seen.keys & keys]
            for said, ways in _amounts(line):
                if any(value == 0 for _, value in ways) or any(ways & amounts for amounts in backing):
                    continue
                # None of these is a cited page: a cited one that shows it would have backed it above.
                others = [page for page in self._pages if ways & page.amounts]
                if others:
                    right = tuple(n for n, link in links.items() if any(_key(link) in p.keys for p in others))
                    found.setdefault(said, Misplaced(said, cited, right, others[0].link))
        return tuple(found.values())[:MAX_NAMED]


def hint(wrong: Misplaced) -> str:
    """What the model is told about one amount: the amount and the source that shows it, no page text."""
    where = f"source {' or '.join(f'[{n}]' for n in wrong.right)} does"
    if not wrong.right:
        where = f"the page you opened at {wrong.link} does: add it to your sources line and cite its number"
    return f"{wrong.said} is not on the page of {', '.join(f'[{n}]' for n in wrong.cited)}; {where}"
