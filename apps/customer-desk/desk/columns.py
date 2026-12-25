"""What the columns of a price list mean: by rules, and by the AI's answer once code has checked it.

A :class:`Layout` holds column numbers and nothing else that anybody wrote. The rules read the headings
and look at what the cells hold; the AI (``list_reader``) names columns by number, and
:func:`checked` refuses numbers that do not fit what is really in them. :func:`together` joins the two:
where they differ about the price, no price is certain any more, and the owner is asked.

Pure functions. Only the first :data:`MAX_COLUMNS` columns and :data:`_LOOKED_AT` lines are looked at.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.sdk.injection import injection_signs
from desk import prices
from desk.words import plain_text

MAX_COLUMNS = 40
_LOOKED_AT = 60
_LONGEST_PRICE = 60  # characters
_MOST = 0.6  # of a column's filled cells must be what the column is said to be

_NOT_A_NAME = re.compile(r"\b(?:code|sku|id|no|number|barcode|category|type|group)\b")
_A_PRICE = re.compile(r"price|\b(?:costs?|rrp|fees?|السعر)\b")
_FOR_THE_SHOP = re.compile(
    r"\b(?:costs?|purchase|buying|supplier|trade|dealer|reseller|bulk|margin"
    r"|الشراء|شراء|التكلفة|تكلفة|الجملة|جملة)\b"
)
_NO_PRICE = re.compile(
    r"\b(?:wholesale|old|previous|last|former|was|date|code|groups?|changed?|stock|from \d+|\d+\+"
    r"|قديم|القديم|السابق|سابق|المخزون|مخزون)(?!\w)"
)
_NO_MONEY = re.compile(  # what counts, dates or measures is no price, whatever anybody says of it
    r"\b(?:qty|quantity|quantities|count|counts|units?|pcs|pieces?|years?|months?|dates?|packs?|weights?"
    r"|volume|length|width|height|size|stock|inventory|code|sku|id|barcode|no|number|age"
    r"|الكمية|كمية|العدد|عدد|السنة|سنة|العبوة|عبوة|الوزن|وزن|المقاس|الحجم|المخزون|مخزون|التاريخ|الرقم|رقم)\b"
)
_OF_MONEY = re.compile(r"price|\b(?:rate|fees?|charges?|rrp|mrp|سعر|السعر)\b|^per\b")
_SALE = re.compile(r"\b(?:sale|offer|promo|promotion|special|discounted)\b")
_DISCOUNT = re.compile(r"\b(?:discount|off)\b")
_ABOUT_VAT = re.compile(r"\b(?:vat|tax|net|gross|total|ضريبة|الضريبة)\b")
_ITEM = ("item", "product", "name", "article", "المنتج", "الصنف", "الاسم")
_SIZE = ("size", "variant", "volume", "weight", "المقاس", "الحجم")


@dataclass(frozen=True)
class Table:
    """A list as it was uploaded: the first line apart, and the lines nobody may use."""

    heads: list[str]
    lines: list[tuple[int, list[str]]]  # with their line numbers
    hidden: frozenset[int] = frozenset()  # places in ``lines`` that give orders to an AI
    names: list[str] = field(default_factory=list)  # the headings in one spelling

    def cells(self, place: int) -> list[str]:
        """The filled cells of one column, from the first lines."""
        some = [cells for at, (_, cells) in enumerate(self.lines[:_LOOKED_AT]) if at not in self.hidden]
        return [cells[place] for cells in some if place < len(cells) and cells[place]]

    @property
    def width(self) -> int:
        """How many columns are looked at."""
        return min(MAX_COLUMNS, max([len(self.heads), *(len(c) for _, c in self.lines[:_LOOKED_AT])]))

    def without_headings(self, line: int) -> Table:
        """The same list when its first line is a product like the others."""
        lines = [(line, self.heads), *self.lines]
        moved = frozenset(place + 1 for place in self.hidden)
        orders = frozenset({0}) if injection_signs(" ".join(self.heads)) else frozenset[int]()
        return Table([""] * len(self.heads), lines, moved | orders, [""] * len(self.heads))


def table_of(rows: Sequence[tuple[int, list[str]]], hidden: frozenset[int]) -> Table:
    """The rows of a file as a table."""
    heads = rows[0][1]
    return Table(list(heads), list(rows[1:]), hidden, [plain_text(h).replace("_", " ") for h in heads])


@dataclass(frozen=True)
class Layout:
    """Which column holds what, by place from 0."""

    items: tuple[int, ...]
    sizes: tuple[int, ...] = ()
    price: int | None = None
    across: tuple[int, ...] = ()  # price columns that each stand for one size, named by their heading
    sale: int | None = None
    discount: int | None = None  # a percentage off the price
    also: tuple[int, ...] = ()  # other prices that shoppers may see
    money: int | None = None  # the column that names the currency
    vat: str = ""
    unsure: str = ""  # why the price may be another one: then nothing is proposed
    heading: bool = True
    open: bool = False  # the rules saw several prices, and no heading that says which is the one

    @property
    def paid(self) -> tuple[object, ...]:
        """The columns that decide what a shopper pays."""
        return self.price, tuple(sorted(self.across)), self.sale, self.discount


def _share(cells: Sequence[str], is_one: Callable[[str], bool]) -> float:
    return sum(map(is_one, cells)) / len(cells) if cells else 0.0


def _is_price(cell: str) -> bool:
    if len(cell) > _LONGEST_PRICE:
        return False
    found = prices.read(cell)
    return bool(found.readings) and (found.plain or found.currency is not None)


def _may_be_price(cell: str) -> bool:
    short = len(cell) <= _LONGEST_PRICE
    return _is_price(cell) or (short and cell[:1].isdigit() and bool(prices.read(cell).readings))


def _is_words(cell: str) -> bool:
    return any(c.isalpha() for c in cell) and not _is_price(cell)


def _is_percent(cell: str) -> bool:
    return prices.percent(cell) is not None


def _is_currency(cell: str) -> bool:
    return bool(prices.currency_in(cell)) and not any(c.isdigit() for c in cell)


def vat_of_heading(table: Table, place: int) -> str:
    """What a column's heading says about VAT."""
    name = table.names[place] if place < len(table.names) else ""
    net = {"net": prices.BEFORE, "gross": prices.INCLUDED}
    return prices.vat_of(name) or next((basis for word, basis in net.items() if word in name.split()), "")


def _named(names: Sequence[str], wanted: Sequence[str]) -> int | None:
    return next((place for place, name in enumerate(names) if any(w in name for w in wanted)), None)


def by_rules(table: Table) -> Layout | None:
    """What the headings and the cells show without an AI; ``None`` without a price or a product.

    The price for shoppers is never what the shop itself pays, and with VAT rather than before it.
    """
    names = table.names[:MAX_COLUMNS]
    found = [place for place in range(len(names)) if _priced_heading(table, place)]
    priced = [place for place in found if not _FOR_THE_SHOP.search(names[place])]
    unsure = ""
    if not priced and found:
        priced, unsure = found[:1], "the only price in your list may be what you pay yourself"
    if not priced:
        return None
    sale = next((place for place in priced if _SALE.search(names[place])), None)
    if sale is not None and len(priced) > 1:
        priced.remove(sale)
    else:
        sale = None

    def order(place: int) -> tuple[bool, bool, int]:
        other_money = prices.currency_in(names[place]) not in {None, prices.SHOP}
        return other_money, vat_of_heading(table, place) == prices.BEFORE, place

    main = min(priced, key=order)
    also = tuple(place for place in priced if place != main and order(place)[:2] == order(main)[:2])
    money = next((p for p in range(len(names)) if _share(table.cells(p), _is_currency) >= 0.8), None)
    taken = {*found, money}
    items = _item_column(table, taken)
    if items is None:
        return None
    discount = next(
        (
            place
            for place, name in enumerate(names)
            if place not in {*taken, items}
            and _DISCOUNT.search(name)
            and any(map(_is_percent, table.cells(place)))
        ),
        None,
    )
    sizes = _size_column(table, {*taken, items, discount})
    return Layout(
        (items,), sizes, main, sale=sale, discount=discount, also=also, money=money,
        vat=vat_of_heading(table, main), unsure=unsure,
        open=bool(also) and not _A_PRICE.search(names[main]),
    )  # fmt: skip


def _priced_heading(table: Table, place: int) -> bool:
    name, cells = table.names[place], table.cells(place)
    if _NO_PRICE.search(name) or not any(map(_may_be_price, cells)):
        return False
    if _A_PRICE.search(name):
        return True
    says_money = prices.currency_in(name) is not None or bool(prices.vat_of(name))
    return says_money and _share(cells, _is_price) >= _MOST


def _item_column(table: Table, taken: set[int | None]) -> int | None:
    names = [name if place not in taken else "" for place, name in enumerate(table.names[:MAX_COLUMNS])]
    place = _named(["" if _NOT_A_NAME.search(name) else name for name in names], _ITEM)
    if place is None:
        place = _named(names, _ITEM)
    if place is not None:
        return place
    return next(
        (p for p in range(len(names)) if p not in taken and _share(table.cells(p), _is_words) >= _MOST), None
    )


def _size_column(table: Table, taken: set[int | None]) -> tuple[int, ...]:
    """The column named as a size; else the one column needed to tell lines of the same product apart."""
    names = [name if place not in taken else "" for place, name in enumerate(table.names[:MAX_COLUMNS])]
    if (place := _named(names, _SIZE)) is not None:
        return (place,)
    item = next(
        (p for p in range(len(names)) if p in taken and _share(table.cells(p), _is_words) >= _MOST), 0
    )
    products = table.cells(item)
    if len(set(products)) == len(products):
        return ()
    words = [p for p in range(len(names)) if p not in taken and _share(table.cells(p), _is_words) >= _MOST]
    return (words[0],) if len(words) == 1 else ()


def missing(table: Table) -> str:
    """What the rules did not find, in words for the owner."""
    priced = any(_priced_heading(table, place) for place in range(len(table.names[:MAX_COLUMNS])))
    return "which column names the product" if priced else "which column holds the price a customer pays"


def looks_like_prices(table: Table) -> bool:
    """Whether some column holds prices at all; a list of opening hours is nothing to ask the owner about."""
    return any(_share(table.cells(place), _is_price) >= _MOST for place in range(table.width))


# ---- the AI's answer

type Column = Annotated[int, Field(ge=1, le=MAX_COLUMNS)]


class Said(BaseModel):
    """What the model must answer: numbers of columns, and choices from fixed words."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    price_list: bool
    first_line_is_headings: bool
    item: Annotated[list[Column], Field(max_length=3)]
    size: Annotated[list[Column], Field(max_length=3)]
    price: Column | None
    sale_price: Column | None
    discount_percent: Column | None
    sizes_across: Annotated[list[Column], Field(max_length=MAX_COLUMNS)]
    currency_column: Column | None
    not_for_shoppers: Annotated[list[Column], Field(max_length=MAX_COLUMNS)]
    vat: Literal["included", "before", "not_said"]
    currency: Literal["AED", "USD", "EUR", "GBP", "other", "not_said"]
    unsure: bool


_MONEY = {"AED": prices.SHOP, "USD": "dollars", "EUR": "euros", "GBP": "pounds", "other": "another currency"}


def checked(said: Said, table: Table) -> Layout | str:  # noqa: PLR0911  # one return per reason
    """The answer as a layout, or the first reason it cannot be true. Never call it for "unsure"."""
    single = [said.price, said.sale_price, said.discount_percent, said.currency_column]
    used = [*said.item, *said.size, *said.sizes_across, *said.not_for_shoppers, *(n for n in single if n)]
    if any(n > table.width for n in used):
        return f"the list has only {table.width} columns"
    if len(set(used)) != len(used):
        return "one column has two meanings"
    if not said.item:
        return "no column names the product"
    if (said.price is None) == (not said.sizes_across) or len(said.sizes_across) == 1:
        return "give one price column, or two and more columns in sizes_across"
    if said.sizes_across and (said.sale_price or said.discount_percent):
        return "sizes_across cannot stand beside a sale price or a discount"
    priced = [n for n in (said.price, said.sale_price, *said.sizes_across) if n]
    for n in priced:
        if _share(table.cells(n - 1), _is_price) < _MOST:
            return f"column {n} does not hold prices"
    paid = [n for n in (said.price, said.sale_price) if n and said.first_line_is_headings]
    if odd := next((n for n in paid if _counts_or_measures(table, n - 1)), None):
        return f"the heading of column {odd} is not that of a price"
    if said.discount_percent and _share(table.cells(said.discount_percent - 1), _is_percent) < _MOST:
        return f"column {said.discount_percent} does not hold percentages"
    if said.currency_column and _share(table.cells(said.currency_column - 1), _is_currency) < _MOST:
        return f"column {said.currency_column} does not name currencies"
    if not any(_share(table.cells(n - 1), _is_words) >= _MOST for n in said.item):
        return "the product's column does not hold names"
    if said.sizes_across and not said.first_line_is_headings:
        return "sizes_across needs headings that name the sizes"

    def place(number: int | None) -> int | None:
        return None if number is None else number - 1

    vat = {"included": prices.INCLUDED, "before": prices.BEFORE, "not_said": ""}[said.vat]
    layout = Layout(
        tuple(n - 1 for n in said.item), tuple(n - 1 for n in said.size), place(said.price),
        tuple(n - 1 for n in said.sizes_across), place(said.sale_price), place(said.discount_percent),
        money=place(said.currency_column), vat=vat, heading=said.first_line_is_headings,
    )  # fmt: skip
    return _sure_of_money(layout, said, table)


def _counts_or_measures(table: Table, place: int) -> bool:
    head = table.names[place] if place < len(table.names) else ""
    of_money = _OF_MONEY.search(head) or prices.currency_in(head)
    return bool(_NO_MONEY.search(head)) and not of_money


def _not_for_customers(table: Table, ai: Layout) -> str:
    """Why the AI's own choice may not be what a customer pays, by the headings of all its price columns."""
    if not ai.heading:
        return ""
    for place in (ai.price, ai.sale, *ai.across):
        head = table.names[place] if place is not None and place < len(table.names) else ""
        if place is not None and (_NO_PRICE.search(head) or _FOR_THE_SHOP.search(head)):
            return f"{heading(table, place)} may not be the price for customers"
    return ""


def _sure_of_money(layout: Layout, said: Said, table: Table) -> Layout:
    """VAT and the currency are only believed where the list itself speaks of them."""
    main = layout.price if layout.price is not None else layout.across[0]
    written = vat_of_heading(table, main)
    unsure = ""
    if (layout.vat and written and layout.vat != written) or (
        layout.vat and not written and not any(_ABOUT_VAT.search(name) for name in table.names)
    ):
        unsure = "it is not certain whether the prices in your list are with or before VAT"
    head = table.names[main] if main < len(table.names) else ""
    money = prices.currency_in(head) or next(filter(None, map(prices.currency_in, table.cells(main))), None)
    meant = _MONEY.get(said.currency)
    if layout.money is None and meant is not None and meant != (money or prices.SHOP):
        unsure = "it is not certain in which currency the prices in your list are"
    return replace(layout, vat=written or layout.vat, unsure=unsure)


def only_ai(rules: Layout | None) -> bool:
    """Whether the AI alone says which column is the price: the rules found none, or none for certain."""
    return rules is None or bool(rules.unsure) or rules.open


def together(rules: Layout | None, ai: Layout, table: Table) -> Layout:
    """One layout from both. Where they differ about what a shopper pays, the price is not certain."""
    main = ai.price if ai.price is not None else ai.across[0]
    if only_ai(rules):  # without rules to hold against it, or with a price they doubt themselves
        own = rules.unsure if rules is not None and ai.price == rules.price else ""
        ai = replace(ai, unsure=ai.unsure or own or _not_for_customers(table, ai))
    if rules is None or rules.unsure:
        return ai
    if ai.paid == rules.paid:
        return replace(ai, also=() if rules.open else rules.also)
    same_sale = (ai.sale, ai.discount) == (rules.sale, rules.discount)
    if rules.open and same_sale and ai.price in {rules.price, *rules.also}:
        return ai
    other = rules.price if rules.price is not None else main
    also = {p for p in (rules.price, rules.sale, *rules.also, ai.sale) if p is not None} - {ai.price}
    why = "the program and the AI read your list in two ways"
    if other != main:
        why = f"the price in your list may be {heading(table, other)} or {heading(table, main)}"
    return replace(ai, also=tuple(sorted(also)), sale=None, discount=None, unsure=why)


def doubted(layout: Layout, why: str) -> Layout:
    """The rules' layout when the AI does not stand behind it."""
    return replace(layout, unsure=layout.unsure or why)


def heading(table: Table, place: int) -> str:
    """A column in words: its number, and its heading when that is harmless."""
    head = (
        " ".join(table.heads[place].split())[:40] if place < len(table.heads) and table.names[place] else ""
    )
    orders = injection_signs(head, " ".join(table.heads[:MAX_COLUMNS]))  # also when cut over several headings
    return f"column {place + 1}" + (f' ("{head}")' if head and not orders else "")


def in_words(layout: Layout, table: Table) -> str:
    """What was read, for a step on the page."""

    def some(places: Sequence[int]) -> str:
        return " and ".join(heading(table, place) for place in places)

    said = f"the product is in {some(layout.items)}"
    if layout.sizes:
        said += f", the size in {some(layout.sizes)}"
    if layout.across:
        said += f", and {len(layout.across)} columns hold the prices, one for each size"
    elif layout.price is not None:
        said += f", the price in {some([layout.price])}"
    if layout.sale is not None:
        said += f", the sale price in {some([layout.sale])}"
    if layout.discount is not None:
        said += f", the discount in {some([layout.discount])}"
    return f"{said}, {layout.vat}" if layout.vat else said
