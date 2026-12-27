"""The owner's own files: a price list or some notes, as a source of facts.

A file is plain text (.txt, .md, .csv), small, on one desk, and gone with it. Its bytes are
checked here and only ever read as text: nothing runs it or opens it with another program.

What a file says is **data**. It reaches the model a few lines at a time, through a lookup and
inside the untrusted fence; a line that gives orders to an AI is never shown to it at all.
Every file is worked through **once**, when it comes (:func:`parsed`, on a thread and outside any
transaction); what was found is kept with it, so reading a desk never reads its files again.
A price list (a table with an item and a price column) is also read by code, so a price in a
draft can be traced to its line (``checks``) and the website can be compared with it.
"""

from __future__ import annotations

import csv
import io
import json
import re
import time
import unicodedata
import zlib
from base64 import b64decode, b64encode
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from functools import cache, cached_property
from typing import Any
from uuid import uuid4

from agentzaaheen.core.sdk.injection import MAX_SCANNED, injection_signs
from desk import columns, prices
from desk.site_match import thing
from desk.store import Row, Tx, stamp
from desk.words import amount, item_words, plain_text

MAX_BYTES = 100 * 1024
MAX_LINES = 2_000
MAX_FILES = 5
MAX_OFFERS = 2_000  # prices read of one list, also when it has a column for each size
MAX_FOUND = 5  # lines one lookup gives
_MAX_LINE = 300
_TOGETHER, _PAUSE = 40, 0.001  # lines worked on in one go, and the seconds the app gets after them
_KINDS = ("txt", "md", "csv")
_NAME = re.compile(r"\w[\w .()-]{0,58}\.(txt|md|csv)", re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # all of them but the new line and the tab
SHOP_CURRENCY = "dirhams"  # the shop's own, when a list names none

SAMPLE_NAME = "sample-price-list.csv"
SAMPLE = """item,size,price_aed,wholesale_price_aed,wholesale_from
Clay incense burner,small,35,,
Clay incense burner,large,55,,
Candle set,medium,40,32,50
Brass table lamp,medium,120,,
Linen throw,small,90,,
Linen throw,medium,110,,
Linen throw,large,130,,
Wool throw,medium,140,,
Cushion cover,small,30,24,50
Cushion cover,large,45,36,50
Ceramic bowl,small,25,20,50
Ceramic bowl,large,48,38,50
Gift box of dates,medium,60,,
"""


class FileError(Exception):
    """The file was not taken. ``code`` says why; ``status`` is the web's number for it."""

    def __init__(self, code: str, status: int) -> None:
        super().__init__(code)
        self.code, self.status = code, status


@dataclass(frozen=True)
class Offer:
    """One line of a price list: an item, perhaps a size, and its prices."""

    file: str
    line: int
    item: str
    size: str
    price: str
    currency: str
    wholesale: str | None = None
    wholesale_from: int | None = None
    vat: str = ""  # whether the price is with or before VAT, when the list says so
    also: Sequence[str] = ()  # other prices for shoppers on the line; without ``price``: what it may mean
    sale: str | None = None
    no_sale: bool = False  # the list has a place for a sale price, and it is empty here
    unsure: str = ""  # why the price may not be the one for shoppers
    named: str = ""  # the item in one spelling, and with its size: worked out once, when the file comes
    named_with_size: str = ""
    only_ai: bool = False  # nobody but the AI says that this is the price

    @property
    def text(self) -> str:
        """The line in words, with where it stands."""
        size = f", size {self.size}" if self.size else ""
        text = f"{self.file}, line {self.line}: {self.item}{size}: {self.price} {self.currency}"
        if self.wholesale is not None and self.wholesale_from is not None:
            text += f"; wholesale {self.wholesale} {self.currency} from {self.wholesale_from} pieces"
        return text


@dataclass(frozen=True)
class Found:
    """One line a lookup found."""

    id: str
    text: str
    offer: Offer | None = None


def checked_name(name: str) -> tuple[str, str]:
    """The file's name and kind; refused if it is not a plain name with one of the three endings."""
    plain = " ".join(unicodedata.normalize("NFC", name).split())
    if "." not in plain or plain.rpartition(".")[2].lower() not in _KINDS:
        raise FileError("file.type", 415)
    found = _NAME.fullmatch(plain)
    if found is None or injection_signs(plain):
        raise FileError("file.name", 422)
    return plain, found[1].lower()


def checked_text(raw: bytes, kind: str) -> str:
    """The bytes as text, judged by what they hold and not by the name."""
    if len(raw) > MAX_BYTES:
        raise FileError("file.too_large", 413)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise FileError("file.not_text", 415) from None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if _CONTROL.search(text) or text.startswith("%PDF"):
        raise FileError("file.not_text", 415)
    if not text.strip():
        raise FileError("file.empty", 422)
    if text.rstrip("\n").count("\n") >= MAX_LINES:
        raise FileError("file.too_many_lines", 413)
    if kind == "csv" and max((len(cells) for _, cells in _table(text)), default=0) < 2:
        raise FileError("file.not_csv", 415)
    return text


@dataclass(frozen=True)
class Parsed:
    """A checked file and all that was worked out about it."""

    name: str
    kind: str
    text: str
    size: int
    usable: list[tuple[int, str, Offer | None]]  # the lines the model may be shown
    withheld: int
    kept: str  # ``usable`` as it is stored
    words: str  # what a search looks in: the words of each usable line, a line each
    reading: Reading  # what the website is compared with, as far as the rules can read it

    @property
    def lines(self) -> int:
        """How many lines it has."""
        return self.text.rstrip("\n").count("\n") + 1

    @property
    def prices(self) -> int:
        """How many price lines the program could read."""
        return sum(1 for _, _, offer in self.usable if offer is not None)


def parsed(name: str, raw: bytes) -> Parsed:
    """Check a file and work out everything that is ever asked about it. Slow: call it on a thread."""
    name, kind = checked_name(name)
    text = checked_text(raw, kind)
    signed = lines_with_signs(text.split("\n"))
    reading = reading_by_rules(name, list_table(kind, text))
    usable = _usable(name, text, signed, [offer for offer in reading.offers if offer.price])
    words = "\n".join(" ".join(sorted(item_words(line.partition(": ")[2]))) for _, line, _ in _gently(usable))
    _ = reading.kept  # packed here, on the thread
    rows = [
        (place, line, None) if offer is None else (place, "", _small(offer))
        for place, line, offer in _gently(usable)
    ]
    return Parsed(name, kind, text, len(raw), usable, len(signed), _packed(rows), words, reading)


def _gently[T](items: Sequence[T]) -> Iterator[T]:
    """The same items, with a pause now and then for the app beside this thread."""
    for start in range(0, len(items), _TOGETHER):
        yield from items[start : start + _TOGETHER]
        time.sleep(_PAUSE)


def lines_with_signs(lines: Sequence[str]) -> set[int]:
    """The places of the lines that give orders to an AI, as if each were looked at alone.

    Clean lines are looked at many together: a sign in one line is there in the joined text too. The
    app gets the processor back in between, because this runs on a thread beside it.
    """
    found: set[int] = set()
    for start in range(0, len(lines), _TOGETHER):
        some = lines[start : start + _TOGETHER]
        joined = "\n".join(some)
        if len(joined) > MAX_SCANNED or injection_signs(joined):
            found.update(place for place, line in enumerate(some, start) if injection_signs(line))
        time.sleep(_PAUSE)
    return found


@cache
def _sample() -> Parsed:
    return parsed(SAMPLE_NAME, SAMPLE.encode())


def keep(tx: Tx, desk_id: str, file: Parsed, *, source: str, now: datetime) -> str:
    """Keep a file, in place of one with the same name; its id. Bringing one opens a closed folder again."""
    open_all(tx, desk_id)
    for row in all_of(tx, desk_id):
        if row["name"].casefold() == file.name.casefold():
            tx.run("DELETE FROM files WHERE id = ? AND desk_id = ?", row["id"], desk_id)
    if len(all_of(tx, desk_id)) >= MAX_FILES:
        raise FileError("file.too_many", 409)
    file_id = str(uuid4())
    tx.run(
        "INSERT INTO files (id, desk_id, name, kind, text, size, added_at, source, lines, prices, withheld, "
        "usable, words) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        file_id, desk_id, file.name, file.kind, file.text, file.size, stamp(now), source, file.lines,
        file.prices, file.withheld, file.kept, file.words,
    )  # fmt: skip
    keep_reading(tx, desk_id, file_id, file.reading)
    tx.history(desk_id, now, "you", f"You gave the agent a file: {file.name}.")
    return file_id


def add_sample(tx: Tx, desk_id: str, now: datetime) -> str:
    """The ready price list; the same file when it is already there."""
    here = tx.one("SELECT id FROM files WHERE desk_id = ? AND source = 'sample'", desk_id)
    if here is not None:
        return str(here["id"])
    return keep(tx, desk_id, _sample(), source="sample", now=now)


def one(tx: Tx, desk_id: str, file_id: str) -> Row:
    """One file of this desk."""
    row = tx.one("SELECT * FROM files WHERE id = ? AND desk_id = ?", file_id, desk_id)
    if row is None:
        raise FileError("file.unknown", 404)
    return row


def remove(tx: Tx, desk_id: str, file_id: str, now: datetime) -> None:
    """Delete a file for good."""
    row = one(tx, desk_id, file_id)
    tx.run("DELETE FROM files WHERE id = ? AND desk_id = ?", file_id, desk_id)
    tx.history(desk_id, now, "you", f"You removed the file {row['name']}.")


def close_all(tx: Tx, desk_id: str) -> None:
    """Keep the files, but let nothing read them: every read below leaves a closed one out."""
    tx.run("UPDATE files SET closed = 1 WHERE desk_id = ?", desk_id)


def open_all(tx: Tx, desk_id: str) -> None:
    """Let the files be read again."""
    tx.run("UPDATE files SET closed = 0 WHERE desk_id = ?", desk_id)


def closed(tx: Tx, desk_id: str) -> int:
    """How many files are kept in a closed folder."""
    return tx.number("SELECT COUNT(*) FROM files WHERE desk_id = ? AND closed = 1", desk_id)


def all_of(tx: Tx, desk_id: str) -> Sequence[Row]:
    """This desk's files that may be read, oldest first, without their contents."""
    return tx.all(
        "SELECT id, name, kind, size, added_at, source, lines, prices, withheld FROM files "
        "WHERE desk_id = ? AND closed = 0 ORDER BY rowid",
        desk_id,
    )


def usable_lines(tx: Tx, desk_id: str, file_id: str) -> list[tuple[int, str, Offer | None]]:
    """The lines of one file the model may be shown, as worked out when it came."""
    row = tx.one("SELECT name, usable FROM files WHERE id = ? AND desk_id = ?", file_id, desk_id)
    if row is None:
        return []
    found: list[tuple[int, str, Offer | None]] = []
    for place, text, kept in _unpacked(row["usable"]):
        offer = None if kept is None else _whole(row["name"], kept)
        found.append((place, text if offer is None else offer.text, offer))
    return found


def price_lists(tx: Tx, desk_id: str) -> list[tuple[str, list[Offer]]]:
    """Each file with prices, by name, with its price lines."""
    read = [(name, [offer for offer in offers if offer.price]) for name, offers in listed(tx, desk_id)]
    return [(name, offers) for name, offers in read if offers]


def listed(tx: Tx, desk_id: str) -> list[tuple[str, list[Offer]]]:
    """The same with the lines whose price could not be used (it is empty): only to tell the owner so."""
    rows = tx.all(
        "SELECT f.name, r.offers FROM files f JOIN list_readings r ON r.file_id = f.id "
        "WHERE f.desk_id = ? AND f.closed = 0 ORDER BY f.rowid",
        desk_id,
    )
    return [(row["name"], [_whole(row["name"], offer) for offer in _unpacked(row["offers"])]) for row in rows]


def doubts(tx: Tx, desk_id: str) -> list[tuple[str, str]]:
    """The lists the owner must hear about as a whole: the file's name, and what is not clear."""
    rows = tx.all(
        "SELECT f.name, r.doubt FROM files f JOIN list_readings r ON r.file_id = f.id "
        "WHERE f.desk_id = ? AND f.closed = 0 AND r.doubt != '' ORDER BY f.rowid",
        desk_id,
    )
    return [(row["name"], row["doubt"]) for row in rows]


def texts(tx: Tx, desk_id: str) -> list[tuple[str, str]]:
    """Every file's name and text, for the scout."""
    rows = tx.all("SELECT name, text FROM files WHERE desk_id = ? AND closed = 0 ORDER BY rowid", desk_id)
    return [(row["name"], row["text"]) for row in rows]


def _table(text: str) -> list[tuple[int, list[str]]]:
    """The rows of a table with their line numbers; the separator is the one the first line uses most."""
    first = next((line for line in text.split("\n") if line.strip()), "")
    reader = csv.reader(io.StringIO(text), delimiter=max(",;\t", key=first.count))
    rows: list[tuple[int, list[str]]] = []
    try:
        for cells in reader:
            if any(cell.strip() for cell in cells):
                rows.append((reader.line_num, [" ".join(cell.split())[:_MAX_LINE] for cell in cells]))
    except csv.Error:
        raise FileError("file.not_csv", 415) from None
    return rows


def _cell(cells: Sequence[str], place: int | None) -> str:
    return cells[place] if place is not None and place < len(cells) else ""


def _offers(name: str, table: columns.Table, layout: columns.Layout | None) -> list[Offer]:
    """The price lines of a list whose columns are known.

    A line whose price cannot be used has an empty ``price``: it is never shown to the model.
    """
    if layout is None:
        return []
    main = layout.across or (layout.price,)
    used = [place for place in (*main, layout.sale, *layout.also) if place is not None]
    commas = frozenset(
        p for p in used if prices.decimal_commas([_cell(cells, p) for _, cells in table.lines])
    )
    bulk_at = next((p for p, head in enumerate(table.names) if "wholesale price" in head), None)
    least_at = next(
        (p for p, head in enumerate(table.names) if "wholesale from" in head or "minimum" in head), None
    )
    found = []
    for place, (line, cells) in enumerate(_gently(table.lines)):
        item = " ".join(part for p in layout.items if (part := _cell(cells, p)))
        if not item:
            continue
        bulk, start = amount(_cell(cells, bulk_at)), amount(_cell(cells, least_at)) or ""
        both = bulk is not None and start.isdigit()
        for price in main:
            if price is None or (layout.across and not _cell(cells, price)):
                continue
            size = " ".join(part for p in layout.sizes if (part := _cell(cells, p)))
            if layout.across:
                size = f"{size} {prices.without_currency(table.heads[price])}".strip()
            offer = Offer(
                name, line, item[:80], plain_text(size)[:20], "", _currency(table, layout, price, cells),
                bulk if both else None, int(start) if both else None,
                named=thing(item), named_with_size=thing(item, size),
            )  # fmt: skip
            found.append(offer if place in table.hidden else _priced(offer, layout, price, cells, commas))
            if len(found) == MAX_OFFERS:
                return found
    return found


def _currency(table: columns.Table, layout: columns.Layout, price: int, cells: Sequence[str]) -> str:
    """The currency the cell names, or its line, or the heading, or all headings together."""
    head = table.names[price] if price < len(table.names) else ""
    for text in (
        _cell(cells, price),
        _cell(cells, layout.money),
        head,
        " ".join(table.names) if not head else "",
    ):
        if text and (found := prices.currency_in(text)):
            return found
    return SHOP_CURRENCY


def _priced(
    offer: Offer, layout: columns.Layout, price: int, cells: Sequence[str], commas: frozenset[int]
) -> Offer:
    """The line with its price, or with all its price may mean when that is not certain."""

    def read(place: int) -> prices.Amount:
        return prices.read(_cell(cells, place), commas=place in commas)

    main = read(price)
    if not main.value:
        return replace(offer, also=[prices.spelled(value) for value in main.readings])
    sale, no_sale, unsure = None, False, layout.unsure
    if layout.sale is not None:
        no_sale = not _cell(cells, layout.sale)
        sale = read(layout.sale).value
    elif layout.discount is not None:
        no_sale = not (text := _cell(cells, layout.discount))
        off = prices.percent(text)
        sale = None if off is None else (main.value * (100 - off) / 100).quantize(Decimal("0.01"))
        if off is None and text and not unsure:
            unsure = "I cannot read the discount in your list"
    if not main.plain and not unsure:
        unsure = f'your list says "{_cell(cells, price)[:40]}", which is more than one plain price'
    return replace(
        offer,
        price=prices.spelled(main.value),
        vat=main.vat or layout.vat,
        also=[prices.spelled(value) for place in layout.also if (value := read(place).value)],
        sale=prices.spelled(sale) if sale else None,
        no_sale=no_sale,
        unsure=unsure,
    )


def _packed(rows: Sequence[object]) -> str:
    """What was worked out about a file, as it is stored: a full desk stays small."""
    return b64encode(zlib.compress(json.dumps(rows, ensure_ascii=False).encode())).decode()


def _unpacked(kept: str) -> list[Any]:
    rows: list[Any] = json.loads(kept if kept.startswith("[") else zlib.decompress(b64decode(kept)))
    return rows


def _small(offer: Offer) -> dict[str, Any]:
    """A line as it is stored: only what is not empty, and without the file's name, which the file has."""
    kept = {name: value for name, value in vars(offer).items() if value and name != "file"}
    if kept.get("named_with_size") == kept.get("named"):
        kept.pop("named_with_size", None)
    return kept


def _whole(file: str, kept: dict[str, Any]) -> Offer:
    """The line again."""
    empty = {"item": "", "size": "", "price": "", "named_with_size": kept.get("named", "")}
    return Offer(**{**empty, **kept, "file": file})


def too_long(name: str) -> str:
    """What the owner is told about a list with more prices than are read."""
    return f"Your list {name} is long: I read its first {MAX_OFFERS} prices and compared none of the others."


@dataclass(frozen=True)
class Reading:
    """What the website is compared with: a list's lines, and what is wrong with the list as a whole."""

    offers: list[Offer]
    by: str = "rules"  # or "ai", or "both"
    final: bool = False  # the AI had its say, so it is never asked again about this file
    doubt: str = ""

    @cached_property
    def kept(self) -> str:
        """The lines as they are stored. Slow the first time: ask for it on a thread."""
        return _packed([_small(offer) for offer in _gently(self.offers)])


def list_table(kind: str, text: str) -> columns.Table | None:
    """A file as a table with its hidden lines; ``None`` for a text or a list without lines."""
    rows = _table(text) if kind == "csv" else []
    if len(rows) < 2:
        return None
    return columns.table_of(rows, frozenset(lines_with_signs([" ".join(cells) for _, cells in rows[1:]])))


def reading_by_rules(name: str, table: columns.Table | None, *, final: bool = False) -> Reading:
    """The list as the rules read it."""
    if table is None:
        return Reading([], final=True)
    offers = _offers(name, table, columns.by_rules(table))
    if any(offer.price for offer in offers) or not columns.looks_like_prices(table):
        return Reading(offers, final=final, doubt=too_long(name) if len(offers) == MAX_OFFERS else "")
    return Reading([], final=final, doubt=unread(name, columns.missing(table)))


def unread(name: str, what: str) -> str:
    """What the owner is told about a list nobody could read."""
    return (
        f"I could not read your list {name}: I cannot tell {what}. So I compared no price with it. "
        'Headings such as "item", "size" and "price" would help.'
    )


def reading_of(name: str, table: columns.Table, layout: columns.Layout, by: str) -> Reading:
    """The list read with a layout that the AI had a part in."""
    first = max(1, table.lines[0][0] - 1)
    table = table if layout.heading else table.without_headings(first)
    offers = _offers(name, table, layout)
    if not any(offer.price for offer in offers):
        return Reading([], by, final=True, doubt=unread(name, "the prices in it"))
    doubt = too_long(name) if len(offers) == MAX_OFFERS else ""
    if layout.unsure:
        doubt = (
            f"Your list {name} is not clear: {layout.unsure}. So I propose no price from it. {doubt}".strip()
        )
    if by == "ai":
        offers = [replace(offer, only_ai=True) for offer in offers]
    return Reading(offers, by, final=True, doubt=doubt)


def keep_reading(tx: Tx, desk_id: str, file_id: str, reading: Reading) -> None:
    """Keep a reading with its file, unless the file is gone. The file then counts the prices read."""
    if tx.one("SELECT id FROM files WHERE id = ? AND desk_id = ?", file_id, desk_id) is None:
        return
    tx.run(
        "INSERT OR REPLACE INTO list_readings (file_id, desk_id, by, final, offers, doubt) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        file_id, desk_id, reading.by, int(reading.final), reading.kept, reading.doubt,
    )  # fmt: skip
    if count := sum(1 for offer in reading.offers if offer.price):
        tx.run("UPDATE files SET prices = ? WHERE id = ? AND desk_id = ?", count, file_id, desk_id)


def unasked(tx: Tx, desk_id: str) -> Sequence[Row]:
    """The tables the AI has not had its say about, with their text."""
    return tx.all(
        "SELECT f.id, f.name, f.kind, f.text FROM files f LEFT JOIN list_readings r ON r.file_id = f.id "
        "WHERE f.desk_id = ? AND f.closed = 0 AND f.kind = 'csv' "
        "AND COALESCE(r.final, 0) = 0 ORDER BY f.rowid",
        desk_id,
    )


def _usable(
    name: str, text: str, signed: set[int], priced: Sequence[Offer]
) -> list[tuple[int, str, Offer | None]]:
    if priced:
        return [(offer.line, offer.text, offer) for offer in priced]
    return [
        (place, f"{name}, line {place}: {' '.join(line.split())[:_MAX_LINE]}", None)
        for place, line in enumerate(text.split("\n"), start=1)
        if line.strip() and place - 1 not in signed
    ]


def search(tx: Tx, desk_id: str, query: str) -> list[Found]:
    """The lines of this desk's files that fit ``query`` best, at most :data:`MAX_FOUND`."""
    wanted = item_words(query)
    scored: list[tuple[int, int, str, int]] = []
    for number, row in enumerate(all_of(tx, desk_id), start=1):
        kept = tx.one("SELECT words FROM files WHERE id = ?", row["id"])
        for place, words in enumerate(kept["words"].split("\n") if kept else []):
            if score := len(wanted.intersection(words.split())):
                scored.append((-score, number, row["id"], place))
    found, read = [], dict[str, list[tuple[int, str, Offer | None]]]()
    for _, number, file_id, place in sorted(scored)[:MAX_FOUND]:
        if file_id not in read:
            read[file_id] = usable_lines(tx, desk_id, file_id)
        line, text, offer = read[file_id][place]
        found.append(Found(f"file:{number}:{line}", text, offer))
    return found


def first_lines(tx: Tx, desk_id: str, most: int) -> list[Found]:
    """The first lines of this desk's files, a fair share of each, with the same ids as a search gives."""
    kept = all_of(tx, desk_id)
    share = most // max(1, len(kept))
    return [
        Found(f"file:{number}:{place}", text, offer)
        for number, row in enumerate(kept, start=1)
        for place, text, offer in usable_lines(tx, desk_id, row["id"])[:share]
    ]
