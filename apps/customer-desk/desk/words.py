"""Finding days, numbers, prices, links and order numbers in a text, in English and Arabic.

Pure functions. The checks compare what they find in a draft with what they find in
the facts and in the customer's own email.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable
from datetime import date, timedelta, timezone

SHOP_ZONE = timezone(timedelta(hours=4))  # Dubai: no clock changes

_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DAYS_AR = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december")  # fmt: skip
_MONTHS_AR = ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر",
              "نوفمبر", "ديسمبر")  # fmt: skip
_NUMBER_WORDS = {
    word: number
    for number, word in enumerate(
        ("two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
         "thirteen",
         "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty"),
        start=2,
    )
} | {"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
     "hundred": 100, "thousand": 1000}  # fmt: skip


_SMALL_WORDS = frozenset(
    ("of", "the", "and", "for", "in", "on", "to", "an", "is", "it", "with", "from", "price",
     "size", "how", "much")
)  # fmt: skip


def plain_text(text: str) -> str:
    """One spelling for the same text: compatibility forms joined, invisible marks out, lower case."""
    if text.isascii():  # nothing to join and no invisible mark: the same answer, much sooner
        return text.lower()
    joined = unicodedata.normalize("NFKC", text)
    return "".join(c for c in joined if unicodedata.category(c) != "Cf").lower()


def _names(english: Iterable[str], arabic: Iterable[str]) -> dict[str, int]:
    names: dict[str, int] = {}
    for place, name in enumerate(english):
        names[name] = names[name[:3]] = place
    names |= {plain_text(name): place for place, name in enumerate(arabic)}
    return names


_DAY_OF = _names(_DAYS, _DAYS_AR) | {"tues": 1, "weds": 2, "thur": 3, "thurs": 3, "الاحد": 6, "الاربعاء": 2}
_MONTH_OF = _names(_MONTHS, _MONTHS_AR) | {"sept": 8, "ابريل": 3, "اغسطس": 7, "اكتوبر": 9}
_ANY_DAY = "|".join(sorted(map(re.escape, _DAY_OF), key=len, reverse=True))
_ANY_MONTH = "|".join(sorted(map(re.escape, _MONTH_OF), key=len, reverse=True))
_ISO = re.compile(r"\b(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})\b")
_SLASHED = re.compile(
    r"\b(?P<a>\d{1,2})[/.](?P<b>\d{1,2})[/.](?P<y>\d{4}|\d{2})\b|\b(?P<c>\d{1,2})/(?P<e>\d{1,2})\b"
)
_DAY_MONTH = re.compile(rf"\b(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?: of)? (?P<m>{_ANY_MONTH})\b")
_MONTH_DAY = re.compile(rf"\b(?P<m>{_ANY_MONTH})\.? (?P<d>\d{{1,2}})(?:st|nd|rd|th)?\b(?!:)")
_WEEKDAY = re.compile(rf"\b(?P<w>{_ANY_DAY})s?\b")
_WEEKDAY_DATE = re.compile(
    rf"\b(?P<w>{_ANY_DAY})\b[,.]?(?: the)? (?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?: of)? (?P<m>{_ANY_MONTH})\b"
)
_BEFORE_DAY = re.compile(r"\b(?:on|this|next|by)\s$")
_TOMORROW = re.compile(r"\btomorrow\b|غدا")
_LOOSE_DAY = re.compile(r"\b(tomorrow|tonight|next week|this week|this weekend|next month)\b|(غدا|بكرة)")
# Visitors type what these read, so every run in them has an end (a pattern that may start anywhere in a
# long run and read on to its end takes the square of its length: a few kilobytes then stop the whole app).
_ORDER = re.compile(r"\bdr[- ]?(\d{1,12})\b")
_TIME = re.compile(r"\b(\d{1,2}):(\d{2})\b")
_AMOUNT = r"(?<!\d)(\d{1,12}(?:[.,]\d{1,12}){0,4})"
_NUMBER = re.compile(r"\d{1,15}(?:[.,]\d{1,15}){0,8}")
_NUMBER_WORD = re.compile(rf"\b({'|'.join(sorted(_NUMBER_WORDS, key=len, reverse=True))})\b")
_CURRENCY = r"(?:aed|usd|eur|gbp|dhs?|dirhams?|dollars?|euros?|pounds?|دراهم|درهم|[$€£])"
_PRICE = re.compile(rf"{_CURRENCY}\s?{_AMOUNT}|{_AMOUNT}\s?{_CURRENCY}(?!\w)")
_BARE_PRICE = re.compile(
    rf"{_AMOUNT}\s(?:each|apiece|per (?:piece|item|unit))\b|"
    rf"\bprices?\b[^.\n\d]{{0,60}}{_AMOUNT}(?![\d.,]{{0,40}}\d)(?!\s?(?:pieces?|items?|units?)\b)"
)
_LABEL = r"[a-z0-9-]{1,63}"
_LINK = re.compile(
    r"(?:https?://|www\.)[^\s<>()]+|"
    r"(?<![\w.+-])[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}|"
    rf"(?<![a-z0-9-]){_LABEL}(?:\.{_LABEL}){{0,8}}"
    r"\.(?:com|net|org|ae|io|co|shop|store|info|biz|example|me|ly|link|app)\b(?:/\S*)?"
)


def day_text(day: date) -> str:
    """A day for people: ``Thursday 31 December 2026``."""
    return f"{_DAYS[day.weekday()].capitalize()} {day.day} {_MONTHS[day.month - 1].capitalize()} {day.year}"


def days_named(text: str) -> set[tuple[int, int]]:
    """Every (month, day) written in ``text``. ``3/4`` counts both ways round."""
    return _take_days(plain_text(text))[0]


def _take_days(text: str) -> tuple[set[tuple[int, int]], str]:
    """The days in a plain text, and the text without them (a year stays, to be checked as a number)."""
    found: set[tuple[int, int]] = set()

    def iso(m: re.Match[str]) -> str:
        found.add((int(m["m"]), int(m["d"])))
        return f" {m['y']} "

    def slashed(m: re.Match[str]) -> str:
        first, second = int(m["a"] or m["c"]), int(m["b"] or m["e"])
        found.update({(first, second), (second, first)})
        return f" {m['y'] or ''} "

    def named(m: re.Match[str]) -> str:
        found.add((_MONTH_OF[m["m"]] + 1, int(m["d"])))
        return " "

    text = _SLASHED.sub(slashed, _ISO.sub(iso, text))
    return found, _MONTH_DAY.sub(named, _DAY_MONTH.sub(named, text))


def weekdays_named(text: str) -> set[int]:
    """Every weekday named in ``text`` (Monday is 0). "sat", "sun" and "wed" count only as "on sat"."""
    plain = plain_text(text)
    return {
        _DAY_OF[m["w"]]
        for m in _WEEKDAY.finditer(plain)
        if m["w"] not in {"sat", "sun", "wed"} or _BEFORE_DAY.search(plain[max(0, m.start() - 8) : m.start()])
    }


def wrong_weekday(text: str, today: date) -> bool:
    """Whether ``text`` joins a weekday to a date that is another weekday ("Monday 31 December")."""
    for m in _WEEKDAY_DATE.finditer(plain_text(text)):
        options = []
        for year in (today.year - 1, today.year, today.year + 1):
            try:
                options.append(date(year, _MONTH_OF[m["m"]] + 1, int(m["d"])))
            except ValueError:
                continue
        nearest = min(options, key=lambda d: abs(d - today), default=None)
        if nearest is None or nearest.weekday() != _DAY_OF[m["w"]]:
            return True
    return False


def tomorrow_named(text: str) -> bool:
    """Whether ``text`` says "tomorrow"."""
    return bool(_TOMORROW.search(plain_text(text)))


def loose_days(text: str) -> set[str]:
    """Words such as "tomorrow" and "next week"."""
    return {m.group() for m in _LOOSE_DAY.finditer(plain_text(text))}


def orders_named(text: str) -> set[str]:
    """Order numbers, as ``DR-1042``."""
    return {f"DR-{int(m[1])}" for m in _ORDER.finditer(plain_text(text))}


def _value(number: str) -> str:
    """One spelling for a number: ``1,200.50`` and ``1200.5`` are the same."""
    whole, _, rest = re.sub(r",(?=\d{3}(?!\d))", "", number).replace(",", ".").partition(".")
    digits = "".join(str(int(c)) for c in rest if c.isdigit()).rstrip("0")
    return f"{int(whole)}.{digits}" if digits else str(int(whole))


def numbers_named(text: str) -> set[str]:
    """Every other number: digits, clock times and English number words. Days and order numbers are out."""
    rest = _ORDER.sub(" ", _LINK.sub(" ", plain_text(text)))
    _, rest = _take_days(rest)
    found = {f"{int(m[1])}:{m[2]}" for m in _TIME.finditer(rest)}
    rest = _TIME.sub(" ", rest)
    found |= {_value(m.group()) for m in _NUMBER.finditer(rest)}
    return found | {str(_NUMBER_WORDS[m[1]]) for m in _NUMBER_WORD.finditer(rest)}


def prices_named(text: str) -> set[str]:
    """Every amount written with a currency."""
    return {_value(m[1] or m[2]) for m in _PRICE.finditer(plain_text(text))}


def amounts_named(text: str) -> set[str]:
    """Amounts without a currency that are still prices: "36 each", "the price is 36"."""
    return {_value(m[1] or m[2]) for m in _BARE_PRICE.finditer(plain_text(text))}


def amount(cell: str) -> str | None:
    """The one number in a table's cell, spelled as :func:`prices_named` spells it, or ``None``."""
    found = _NUMBER.findall(plain_text(cell))
    return _value(found[0]) if len(found) == 1 else None


def item_words(text: str) -> set[str]:
    """The words that name a thing, plural or not ("Ceramic bowls" and "ceramic bowl" are the same)."""
    words = re.findall(r"[^\W\d_]{2,}", plain_text(text))
    return {word[:-1] if word.endswith("s") and len(word) > 3 else word for word in words} - _SMALL_WORDS


def search_words(text: str) -> set[str]:
    """Every word and number of a search, plural or not: "price" and "49" are words to look for too."""
    words = re.findall(r"[^\W_]+", plain_text(text))
    return {word[:-1] if word.endswith("s") and len(word) > 3 else word for word in words}


def links_named(text: str) -> set[str]:
    """Every web address, domain and email address."""
    return {m.group().rstrip(".,;:!?/") for m in _LINK.finditer(plain_text(text))}


def shortened(text: str, most: int) -> str:
    """The text on one line, at most ``most`` characters: cut after a whole word, and marked as cut."""
    line = " ".join(text.split())
    if len(line) <= most:
        return line
    start = line[: most - 2]
    return (start.rpartition(" ")[0] or start).rstrip(' ,;:“"(') + " …"


def cleaned(text: str) -> str:
    """Typed text without control characters (new lines and tabs stay)."""
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in {"Cc", "Cf", "Cs", "Co"})


MAX_TRIES = 200  # places in an answer where an object may begin


def last_object(text: str) -> str:
    """The last JSON object in ``text`` (the model sometimes writes a line before it), or ``text`` itself."""
    decoder, place, found = json.JSONDecoder(), 0, text
    for _ in range(MAX_TRIES):
        if (start := text.find("{", place)) < 0:
            break
        try:
            _, place = decoder.raw_decode(text, start)
            found = text[start:place]
        except (ValueError, RecursionError):
            place = start + 1
    return found
