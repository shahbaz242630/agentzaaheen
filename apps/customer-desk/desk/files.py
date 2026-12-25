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
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from functools import cache
from uuid import uuid4

from agentzaaheen.core.sdk.injection import MAX_SCANNED, injection_signs
from desk import prices
from desk.site_match import thing
from desk.store import Row, Tx, stamp
from desk.words import amount, item_words, plain_text

MAX_BYTES = 100 * 1024
MAX_LINES = 2_000
MAX_FILES = 5
MAX_FOUND = 5  # lines one lookup gives
_MAX_LINE = 300
_TOGETHER, _PAUSE = 40, 0.001  # lines worked on in one go, and the seconds the app gets after them
_KINDS = ("txt", "md", "csv")
_NAME = re.compile(r"\w[\w .()-]{0,58}\.(txt|md|csv)", re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # all of them but the new line and the tab
_CURRENCIES = (
    (re.compile(r"aed|dirham|dhs?\b|درهم"), "dirhams"),
    (re.compile(r"usd|dollar|\$"), "dollars"),
    (re.compile(r"eur|€"), "euros"),
    (re.compile(r"gbp|pound|£"), "pounds"),
)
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
    unsure: str = ""  # why the price may not be the one for shoppers
    named: str = ""  # the item in one spelling, and with its size: worked out once, when the file comes
    named_with_size: str = ""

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
    offers = _offers(name, kind, text)
    usable = _usable(name, text, signed, [offer for offer in offers if offer.price])
    words = "\n".join(" ".join(sorted(item_words(line.partition(": ")[2]))) for _, line, _ in _gently(usable))
    rows = [(place, line, None if offer is None else asdict(offer)) for place, line, offer in _gently(usable)]
    if any(offer.price for offer in offers):
        rows += [(offer.line, "", asdict(offer)) for offer in _gently(offers) if not offer.price]
    return Parsed(name, kind, text, len(raw), usable, len(signed), json.dumps(rows), words)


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
    """Keep a file, in place of one with the same name; its id."""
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


def all_of(tx: Tx, desk_id: str) -> Sequence[Row]:
    """This desk's files, oldest first, without their contents."""
    return tx.all(
        "SELECT id, name, kind, size, added_at, source, lines, prices, withheld FROM files "
        "WHERE desk_id = ? ORDER BY rowid",
        desk_id,
    )


def usable_lines(tx: Tx, desk_id: str, file_id: str) -> list[tuple[int, str, Offer | None]]:
    """The lines of one file the model may be shown, as worked out when it came."""
    return [(place, text, offer) for place, text, offer in _kept(tx, desk_id, file_id) if text]


def _kept(tx: Tx, desk_id: str, file_id: str) -> list[tuple[int, str, Offer | None]]:
    row = tx.one("SELECT usable FROM files WHERE id = ? AND desk_id = ?", file_id, desk_id)
    found = [] if row is None else json.loads(row["usable"])
    return [(place, text, None if offer is None else Offer(**offer)) for place, text, offer in found]


def price_lists(tx: Tx, desk_id: str) -> list[tuple[str, list[Offer]]]:
    """Each file with prices, by name, with its price lines."""
    return [(name, [offer for offer in offers if offer.price]) for name, offers in listed(tx, desk_id)]


def listed(tx: Tx, desk_id: str) -> list[tuple[str, list[Offer]]]:
    """The same with the lines whose price could not be used (it is empty): only to tell the owner so."""
    return [
        (row["name"], [offer for _, _, offer in _kept(tx, desk_id, row["id"]) if offer is not None])
        for row in all_of(tx, desk_id)
        if row["prices"]
    ]


def texts(tx: Tx, desk_id: str) -> list[tuple[str, str]]:
    """Every file's name and text, for the scout."""
    rows = tx.all("SELECT name, text FROM files WHERE desk_id = ? ORDER BY rowid", desk_id)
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


def _column(names: Sequence[str], *wanted: str, without: str = "\0") -> int | None:
    return next(
        (place for place, name in enumerate(names) if any(w in name for w in wanted) and without not in name),
        None,
    )


def _cell(cells: Sequence[str], place: int | None) -> str:
    return cells[place] if place is not None and place < len(cells) else ""


def _currency(*texts: str) -> str:
    for text in texts:
        for pattern, name in _CURRENCIES:
            if pattern.search(plain_text(text)):
                return name
    return SHOP_CURRENCY


def _offers(name: str, kind: str, text: str) -> list[Offer]:
    """The price lines of a file; none if it is not a table with an item and a price column.

    A line whose price cannot be used has an empty ``price``: it is never shown to the model.
    """
    if kind != "csv":
        return []
    table = _table(text)
    names = [plain_text(cell).replace("_", " ") for cell in table[0][1]]
    named = ["" if _NOT_A_NAME.search(name) else name for name in names]
    item = _column(named, "item", "product", "name", "article", "المنتج", "الصنف", "الاسم")
    item = item if item is not None else _column(names, "item", "product", "name", "article")
    chosen = _price_columns(names, [cells for _, cells in table[1:]])
    price = None if chosen is None else chosen.main
    if item is None or chosen is None or price is None or item == price:
        return []
    size = _column(names, "size", "variant", "volume", "weight", "المقاس", "الحجم")
    wholesale = _column(names, "wholesale price")
    least = _column(names, "wholesale from", "minimum")
    found = []
    rows = [" ".join(cells) for _, cells in table[1:]]
    hidden = lines_with_signs(rows)
    for place, (line, cells) in enumerate(_gently(table[1:])):
        if not _cell(cells, item):
            continue
        bulk = amount(_cell(cells, wholesale))
        start = amount(_cell(cells, least)) or ""
        both = bulk is not None and start.isdigit()
        offer = Offer(
            name, line, _cell(cells, item)[:80], plain_text(_cell(cells, size))[:20], "",
            _currency(_cell(cells, price), names[price]), bulk if both else None,
            int(start) if both else None,
        )  # fmt: skip
        offer = replace(offer, named=thing(offer.item), named_with_size=thing(offer.item, offer.size))
        found.append(offer if place in hidden else _priced(offer, chosen, cells))
    return found


_MAX_COLUMNS = 40  # how far right a price column is looked for
_NOT_A_NAME = re.compile(r"\b(?:code|sku|id|no|number|barcode|category|type|group)\b")
_A_PRICE = re.compile(r"\b(?:costs?|rrp|السعر)\b")
_FOR_THE_SHOP = re.compile(r"\b(?:cost|purchase|buying|supplier|trade|dealer|reseller|bulk|margin)\b")
_NO_PRICE = re.compile(r"\b(?:wholesale|old|previous|last|former|was|date|code|group|change|changed)\b")
_SALE = re.compile(r"\b(?:sale|offer|promo|promotion|special|discount|discounted)\b")


@dataclass(frozen=True)
class _Columns:
    """Which columns hold the price for shoppers, and which other prices they may see."""

    main: int
    sale: int | None
    also: tuple[int, ...]
    vat: str
    unsure: str
    commas: frozenset[int]  # the columns that write 349,50


def _price_columns(names: Sequence[str], rows: Sequence[Sequence[str]]) -> _Columns | None:
    """The price for shoppers: never what the shop itself pays, and with VAT rather than before it."""
    unsure = ""
    every = [
        place
        for place, name in enumerate(names[:_MAX_COLUMNS])
        if ("price" in name or _A_PRICE.search(name)) and not _NO_PRICE.search(name)
    ]
    open_to_all = [place for place in every if not _FOR_THE_SHOP.search(names[place])]
    if not open_to_all:
        open_to_all = every[:1]
        unsure = "the only price in your list may be what you pay yourself"
    if not open_to_all:
        return None

    def vat(place: int) -> str:
        said = prices.vat_of(names[place])
        net = {"net": prices.BEFORE, "gross": prices.INCLUDED}
        return said or next((basis for word, basis in net.items() if word in names[place].split()), "")

    sale = next((place for place in open_to_all if _SALE.search(names[place])), None)
    if sale is not None and len(open_to_all) > 1:
        open_to_all.remove(sale)
    else:
        sale = None
    main = min(open_to_all, key=lambda p: (_currency(names[p]) != SHOP_CURRENCY, vat(p) == prices.BEFORE, p))
    also = tuple(
        place
        for place in open_to_all
        if place != main and (_currency(names[place]), vat(place)) == (_currency(names[main]), vat(main))
    )
    commas = frozenset(
        place
        for place in {main, *also, *({sale} - {None})}
        if place is not None and prices.decimal_commas([_cell(cells, place) for cells in rows])
    )
    return _Columns(main, sale, also, vat(main), unsure, commas)


def _priced(offer: Offer, chosen: _Columns, cells: Sequence[str]) -> Offer:
    """The line with its price, or with all its price may mean when that is not certain."""

    def read(place: int) -> prices.Amount:
        return prices.read(_cell(cells, place), commas=place in chosen.commas)

    main = read(chosen.main)
    if not main.value:
        return replace(offer, also=[prices.spelled(value) for value in main.readings])
    others = [value for place in chosen.also if (value := read(place).value)]
    sale = read(chosen.sale).value if chosen.sale is not None else None
    unsure = chosen.unsure
    if not main.plain and not unsure:
        unsure = f'your list says "{_cell(cells, chosen.main)[:40]}", which is more than one plain price'
    return replace(
        offer,
        price=prices.spelled(main.value),
        vat=main.vat or chosen.vat,
        also=[prices.spelled(value) for value in others],
        sale=prices.spelled(sale) if sale else None,
        unsure=unsure,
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
