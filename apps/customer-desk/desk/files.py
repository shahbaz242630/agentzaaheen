"""The owner's own files: a price list or some notes, as a source of facts.

A file is plain text (.txt, .md, .csv), small, on one desk, and gone with it. Its bytes are
checked here and only ever read as text: nothing runs it or opens it with another program.

What a file says is **data**. It reaches the model a few lines at a time, through a lookup and
inside the untrusted fence; a line that gives orders to an AI is never shown to it at all.
A price list (a table with an item and a price column) is also read by code, so a price in a
draft can be traced to its line (``checks``) and the website can be compared with it.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from agentzaaheen.core.sdk.injection import injection_signs
from desk.store import Row, Tx, stamp
from desk.words import amount, item_words, plain_text

MAX_BYTES = 100 * 1024
MAX_FILES = 5
MAX_FOUND = 5  # lines one lookup gives
_MAX_LINE = 300
_KINDS = ("txt", "md", "csv")
_NAME = re.compile(r"\w[\w .()-]{0,58}\.(txt|md|csv)", re.IGNORECASE)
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
    if any(unicodedata.category(c) == "Cc" and c not in "\n\t" for c in text) or text.startswith("%PDF"):
        raise FileError("file.not_text", 415)
    if not text.strip():
        raise FileError("file.empty", 422)
    if kind == "csv" and max(len(cells) for _, cells in _table(text)) < 2:
        raise FileError("file.not_csv", 415)
    return text


def add(tx: Tx, desk_id: str, name: str, raw: bytes, *, source: str, now: datetime) -> str:  # noqa: PLR0913  # one field each
    """Keep a file, in place of one with the same name; its id."""
    name, kind = checked_name(name)
    text = checked_text(raw, kind)
    for row in all_of(tx, desk_id):
        if row["name"].casefold() == name.casefold():
            tx.run("DELETE FROM files WHERE id = ? AND desk_id = ?", row["id"], desk_id)
    if len(all_of(tx, desk_id)) >= MAX_FILES:
        raise FileError("file.too_many", 409)
    file_id = str(uuid4())
    tx.run(
        "INSERT INTO files (id, desk_id, name, kind, text, size, added_at, source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        file_id, desk_id, name, kind, text, len(raw), stamp(now), source,
    )  # fmt: skip
    tx.history(desk_id, now, "you", f"You gave the agent a file: {name}.")
    return file_id


def add_sample(tx: Tx, desk_id: str, now: datetime) -> str:
    """The ready price list; the same file when it is already there."""
    here = tx.one("SELECT id FROM files WHERE desk_id = ? AND source = 'sample'", desk_id)
    if here is not None:
        return str(here["id"])
    return add(tx, desk_id, SAMPLE_NAME, SAMPLE.encode(), source="sample", now=now)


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
    """This desk's files, oldest first."""
    return tx.all("SELECT * FROM files WHERE desk_id = ? ORDER BY rowid", desk_id)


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


def offers(row: Row) -> list[Offer]:
    """The price lines of a file; none if it is not a table with an item and a price column."""
    if row["kind"] != "csv":
        return []
    table = _table(row["text"])
    names = [plain_text(cell).replace("_", " ") for cell in table[0][1]]
    item = _column(names, "item", "product", "name", "article")
    price = _column(names, "price", "cost", without="wholesale")
    if item is None or price is None or item == price:
        return []
    size, wholesale = _column(names, "size"), _column(names, "wholesale price")
    least = _column(names, "wholesale from", "minimum")
    found = []
    for line, cells in table[1:]:
        one_price, bulk = amount(_cell(cells, price)), amount(_cell(cells, wholesale))
        start = amount(_cell(cells, least)) or ""
        if not _cell(cells, item) or one_price is None or injection_signs(" ".join(cells)):
            continue
        both = bulk is not None and start.isdigit()
        found.append(
            Offer(
                row["name"], line, _cell(cells, item)[:80], plain_text(_cell(cells, size))[:20], one_price,
                _currency(_cell(cells, price), names[price]), bulk if both else None,
                int(start) if both else None,
            )
        )  # fmt: skip
    return found


def withheld(row: Row) -> int:
    """How many lines give orders to an AI, so they are never shown to it."""
    return sum(1 for line in row["text"].split("\n") if injection_signs(line))


def _lines(row: Row) -> list[tuple[int, str, Offer | None]]:
    """The lines of a file the model may be shown."""
    if priced := offers(row):
        return [(offer.line, offer.text, offer) for offer in priced]
    return [
        (place, f"{row['name']}, line {place}: {' '.join(line.split())[:_MAX_LINE]}", None)
        for place, line in enumerate(row["text"].split("\n"), start=1)
        if line.strip() and not injection_signs(line)
    ]


def search(tx: Tx, desk_id: str, query: str) -> list[Found]:
    """The lines of this desk's files that fit ``query`` best, at most :data:`MAX_FOUND`."""
    wanted = item_words(query)
    scored: list[tuple[int, Found]] = []
    for number, row in enumerate(all_of(tx, desk_id), start=1):
        for place, text, offer in _lines(row):
            score = len(wanted & item_words(text.partition(": ")[2]))
            if score:
                scored.append((score, Found(f"file:{number}:{place}", text, offer)))
    return [found for _, found in sorted(scored, key=lambda pair: -pair[0])[:MAX_FOUND]]


def first_lines(tx: Tx, desk_id: str, most: int) -> list[Found]:
    """The first lines of this desk's files, a fair share of each, with the same ids as a search gives."""
    kept = all_of(tx, desk_id)
    share = most // max(1, len(kept))
    return [
        Found(f"file:{number}:{place}", text, offer)
        for number, row in enumerate(kept, start=1)
        for place, text, offer in _lines(row)[:share]
    ]
