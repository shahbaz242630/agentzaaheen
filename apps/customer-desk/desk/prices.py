"""Reading one price as people write it, and comparing it with the owner's list. Pure functions.

A price that can be read in two ways is given with both readings and never guessed. Whatever is not
plain (two prices, "from", a discount, another currency, before or after VAT) is said to be unclear, and
the website check then asks the owner instead of proposing a change.

Every pattern has an end, and a cell longer than :data:`MAX_CELL` is not read at all, so no text can make
this slow.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from desk.words import plain_text

MAX_CELL = 300
SHOP = "dirhams"
INCLUDED, BEFORE = "with VAT", "before VAT"
VAT = Decimal("1.05")
PEG = Decimal("3.6725")  # dirhams for one US dollar: fixed by the central bank, not a daily rate
_CENT = Decimal("0.01")
_NEAR = Decimal("0.5")  # a shop rounds a price it worked out (VAT, dollars) to a whole number

_NUMBER = re.compile(r"\d{1,15}(?:[.,]\d{1,15}){0,8}")
_SPACED = re.compile(r"(?<!\d)\d{1,3}(?: \d{3}){1,4}(?!\d)")
_PERCENT = re.compile(r"(?<![\d.,])(\d{1,3}(?:[.,]\d{1,2})?) {0,3}%")
_FORMER = re.compile(r"\b(?:was|rrp|before|instead of|old price|كان)[^\w\d]{0,3}(?:aed|dhs?|usd)?[ .$]{0,3}$")
_WORD = re.compile(r"[^\W\d_]+|[+$€£%-]")
_THOUSANDS = re.compile(r"\d[.,]\d{3}(?!\d)")
_ONE_FOR_ONE = str.maketrans("\u066b\u066c\u00a0\u202f\u2009", ".,   ")  # Arabic marks and thin spaces
_ARABIC_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
_CURRENCY = {
    **dict.fromkeys(("aed", "dirham", "dirhams", "dh", "dhs", "درهم", "دراهم", "د", "إ"), SHOP),
    **dict.fromkeys(("usd", "dollar", "dollars", "$"), "dollars"),
    **dict.fromkeys(("eur", "euro", "euros", "€"), "euros"),
    **dict.fromkeys(("gbp", "pound", "pounds", "£"), "pounds"),
    **dict.fromkeys(("sar", "qar", "omr", "bhd", "kwd", "inr", "pkr", "ريال", "دينار"), "another currency"),
}
_VAT_WORDS = frozenset(("vat", "tax", "taxes", "ضريبة", "الضريبة"))
_IN = frozenset(("incl", "include", "includes", "included", "including", "inclusive", "inc", "شامل", "شاملة",
                 "يشمل", "تشمل"))  # fmt: skip
_OUT = frozenset(("excl", "exclude", "excludes", "excluded", "excluding", "exclusive", "exc", "added"))
_NOT = frozenset(("not", "no", "don", "doesn", "never", "غير", "لا"))
_NEXT_IN, _NEXT_OUT = frozenset(("with",)), frozenset(("before", "without", "plus", "ex", "+", "بدون", "قبل"))
_PRICE_WORDS = frozenset(("price", "prices", "السعر", "أسعار", "الأسعار", "اسعار", "الاسعار"))
_TRADE = frozenset(("wholesale", "trade", "bulk", "reseller", "resellers"))
_WAS = frozenset(("was", "rrp", "before", "كان"))
_HARMLESS = frozenset(("only", "just", "now", "each", "price", "فقط"))


@dataclass(frozen=True)
class Amount:
    """What one cell or price tag says."""

    readings: tuple[Decimal, ...]  # none: no single price; two: it can be read in two ways
    currency: str | None = None
    vat: str = ""  # :data:`INCLUDED`, :data:`BEFORE`, or nothing said
    plain: bool = False  # one number, and nothing beside it that changes its meaning
    blank: bool = False
    span: tuple[int, int] = (0, 0)  # where the number stands
    former: Decimal | None = None  # "was 240" beside it, and nothing else

    @property
    def value(self) -> Decimal | None:
        """The price, when it can be read in one way only."""
        return self.readings[0] if len(self.readings) == 1 else None


def spelled(value: Decimal) -> str:
    """A number as the price lists keep it: ``1200.5``, ``48``."""
    text = f"{value:f}"
    return (text.rstrip("0").rstrip(".") if "." in text else text) or "0"


def readings(number: str, *, commas: bool = False) -> tuple[Decimal, ...]:
    """What a written number may mean. ``commas``: this list writes its decimals with a comma."""
    marks = [c for c in number if c in ".,"]
    if not marks:
        return (Decimal(number),)
    last = marks[-1]
    if len(set(marks)) == 2:
        whole, _, rest = number.rpartition(last)
        other = "," if last == "." else "."
        return (Decimal(f"{whole.replace(other, '')}.{rest}"),) if _grouped(whole.split(other)) else ()
    parts = number.split(last)
    if len(parts) > 2:
        return (Decimal("".join(parts)),) if _grouped(parts) else ()
    fraction = Decimal(".".join(parts))
    if len(parts[1]) < 3 or not _grouped(parts) or int(parts[0]) == 0:
        return (fraction,)
    thousands = Decimal("".join(parts))
    if commas:
        return (thousands,) if last == "." else (fraction, thousands)
    return (thousands,) if last == "," else (thousands, fraction)


def _grouped(parts: Sequence[str]) -> bool:
    return 1 <= len(parts[0]) <= 3 and all(len(part) == 3 for part in parts[1:])


def decimal_commas(cells: Sequence[str]) -> bool:
    """Whether a column writes ``349,50``: some cell does, and none writes ``349.50``."""
    found = [m for cell in cells for m in _NUMBER.findall(cell[:MAX_CELL].translate(_ONE_FOR_ONE))]
    tails = {n[-3] if len(n) > 3 and n[-3] in ".," else n[-2:-1] for n in found}
    return "," in tails and "." not in tails


def vat_of(text: str) -> str:
    """Whether a text says that VAT is in the price or comes on top; nothing when it does not or says both."""
    words = _WORD.findall(plain_text(text).replace("%", " ").replace("value added tax", "vat"))
    if not _VAT_WORDS.intersection(words):
        return ""
    said = set()
    for place, word in enumerate(words):
        denied = bool(_NOT.intersection(words[max(0, place - 2) : place]))
        if word in _IN:
            said.add(BEFORE if denied else INCLUDED)
        elif word in _OUT:
            said.add(INCLUDED if denied else BEFORE)
        elif place + 1 < len(words) and words[place + 1] in _VAT_WORDS:
            said |= {INCLUDED} if word in _NEXT_IN else {BEFORE} if word in _NEXT_OUT else set()
    return said.pop() if len(said) == 1 else ""


def vat_said_of_prices(text: str) -> str:
    """The same, for a paragraph that speaks of the shop's prices in general."""
    words = set(_WORD.findall(plain_text(text)))
    return vat_of(text) if words & _PRICE_WORDS and not words & _TRADE else ""


def currency_in(text: str) -> str | None:
    """The one currency a text names."""
    found = {
        _CURRENCY[w] for w in _WORD.findall(plain_text(text[:MAX_CELL])) if w in _CURRENCY and len(w) > 1
    }
    found |= {_CURRENCY[sign] for sign in "$€£" if sign in text[:MAX_CELL]}
    return found.pop() if len(found) == 1 else None


def without_currency(text: str) -> str:
    """The words of a heading without the currency in it."""
    return " ".join(part for part in text.split() if plain_text(part).strip("().") not in _CURRENCY)


def percent(cell: str) -> Decimal | None:
    """A cell that is one percentage, such as ``25%``."""
    if len(cell) > MAX_CELL:
        return None
    found = _PERCENT.fullmatch(cell.translate(_ONE_FOR_ONE).strip(" -"))
    return Decimal(found[1].replace(",", ".")) if found else None


def read(cell: str, *, commas: bool = False) -> Amount:
    """Read one price."""
    if len(cell) > MAX_CELL:
        return Amount(())
    text = cell.translate(_ONE_FOR_ONE)
    rates = _PERCENT.findall(text)
    text = _PERCENT.sub(lambda m: " " * len(m.group()), text)
    vat, former, spaced = vat_of(cell), False, _SPACED.search(text)
    numbers = [spaced] if spaced else list(_NUMBER.finditer(text))
    now = [m for m in numbers if not _FORMER.search(plain_text(text[max(0, m.start() - 24) : m.start()]))]
    former = len(now) < len(numbers)
    rest = _WORD.findall(plain_text(_NUMBER.sub(" ", text)).replace("/-", " "))
    money = {_CURRENCY[word] for word in rest if word in _CURRENCY}
    about_vat = _VAT_WORDS | _IN | _OUT | _NOT | _NEXT_IN | _NEXT_OUT if vat else frozenset[str]()
    other = [word for word in rest if word not in _CURRENCY and word not in about_vat | _HARMLESS]
    currency = money.pop() if len(money) == 1 else "several currencies" if money else None
    if len(now) != 1:
        return Amount((), currency, vat, blank=not numbers and not rest)
    found = now[0]
    if spaced:
        means: tuple[Decimal, ...] = (Decimal(found.group().replace(" ", "")),)
    else:
        means = readings(found.group(), commas=commas)
    fair_rate = not rates or (bool(vat) and all(Decimal(r.replace(",", ".")) == 5 for r in rates))
    plain = not (former or spaced or other) and fair_rate
    was = None
    if former and len(numbers) == 2 and not spaced and not rates and set(other) <= _WAS:
        old = readings(next(m for m in numbers if m not in now).group(), commas=commas)
        was = old[0] if len(old) == 1 else None
    return Amount(means, currency, vat, plain, span=found.span(), former=was)


def restyled(cell: str, value: Decimal) -> str | None:
    """The same price tag with another number, written the same way; ``None`` when that is not certain."""
    was = read(cell)
    if was.blank or (was.former is not None and not was.plain):  # "75 (was 110)" becomes "110"
        return spelled(value)
    start, end = was.span
    old = cell[start:end].translate(_ONE_FOR_ONE)
    cents = value != value.to_integral_value() or old[-3:-2] in {".", ","}
    new = f"{value:,.2f}" if cents else f"{value:,.0f}"
    if not _THOUSANDS.search(old):
        new = new.replace(",", "")
    if any("\u0660" <= c <= "\u0669" for c in old):
        new = new.replace(",", "\u066c").replace(".", "\u066b").translate(_ARABIC_DIGITS)
    after = cell[:start] + new + cell[end:]
    now = read(after)
    return after if now.plain and now.value == value else None


@dataclass(frozen=True)
class Verdict:
    """What the comparison came to: right, a certain new price, or a reason to ask the owner."""

    right: bool = False
    price: Decimal | None = None
    why: str = ""


@dataclass(frozen=True)
class Listed:
    """One product's price in the owner's list."""

    price: Decimal
    vat: str = ""
    also: tuple[Decimal, ...] = ()  # other selling prices on the same line
    sale: Decimal | None = None
    no_sale: bool = False  # the list has a place for a sale price, and it is empty here
    unsure: str = ""  # why this number may not be the selling price


def judge(shown: Amount, listed: Listed, site_vat: str) -> Verdict:
    """Compare a price in dirhams on the website with the list's, both in dirhams."""
    if shown.currency not in {None, SHOP}:
        return Verdict(why=f"the website shows {shown.currency}, your list dirhams")
    vat = shown.vat or site_vat
    wanted, worked_out, why = _wanted(listed, vat, shown)
    current = listed.sale if listed.sale is not None else wanted
    if any(near(price, current, exact=not worked_out) for price in shown.readings):
        return Verdict(right=True)
    if any(price in listed.also for price in shown.readings):
        return Verdict(right=True)
    if listed.sale is not None:
        why = f"your list has the price {spelled(wanted)} and the sale price {spelled(listed.sale)}"
    elif listed.also:
        why = "your list has more than one price for it"
    why = listed.unsure or why
    if not why and listed.no_sale and shown.former == wanted:  # the page still shows a sale that is over
        return Verdict(price=wanted)
    if not why and not shown.plain and not shown.blank:
        why = "I cannot read one certain price there"
    if not why and len(shown.readings) > 1:
        why = "the number on the website can be read in two ways"
    return Verdict(why=why) if why else Verdict(price=wanted)


def _wanted(listed: Listed, vat: str, shown: Amount) -> tuple[Decimal, bool, str]:
    """The price the website should show, whether it was worked out, and why it may be unclear."""
    price = listed.price
    more, less = (price * VAT).quantize(_CENT), (price / VAT).quantize(_CENT)
    if listed.vat == BEFORE and vat == INCLUDED:
        return more, True, ""
    if listed.vat == BEFORE and not vat:
        return more, True, "your list is before VAT, and the website does not say if VAT is in its price"
    if listed.vat == INCLUDED and vat == BEFORE:
        return less, True, "your list is with VAT and the website's price is before VAT"
    if (listed.vat != vat or not vat) and any(p in {more, less} for p in shown.readings):
        return price, False, "the two differ by exactly 5%, so it may only be the VAT"
    return price, False, ""


def near(price: Decimal, other: Decimal, *, exact: bool) -> bool:
    """Whether two prices are the same; one that was worked out may be rounded to a whole number."""
    return price == other or (not exact and abs(price - other) <= min(_NEAR, other / 100))
