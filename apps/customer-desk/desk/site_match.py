"""Which product of a price list is meant, and which page a broken link meant. Pure functions.

Two names are the same product when they have the same words, numbers and sizes, however these are
written ("500ml" and "500 ml", "L" and "large"). Names that are only alike are never taken for the same.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from decimal import Decimal
from difflib import SequenceMatcher
from posixpath import splitext
from urllib.parse import unquote, urljoin, urlsplit

from desk.prices import readings, spelled
from desk.words import item_words, plain_text

_HOST = "shop.invalid"  # stands for the website itself while an address is worked out
_ALIKE = 0.75  # how alike two addresses must be before one is offered for the other
_TYPO = 0.85  # ... when the link's words do not name the page
MAX_NAME = 300
_LONG = 40
_UNITS = {
    **dict.fromkeys(("ml", "millilitre", "millilitres", "milliliter", "milliliters"), ("ml", 1)),
    **dict.fromkeys(("cl",), ("ml", 10)),
    **dict.fromkeys(("l", "lt", "ltr", "litre", "litres", "liter", "liters"), ("ml", 1000)),
    **dict.fromkeys(("g", "gr", "gm", "gms", "gram", "grams"), ("g", 1)),
    **dict.fromkeys(("kg", "kgs", "kilo", "kilos", "kilogram", "kilograms"), ("g", 1000)),
    **dict.fromkeys(("mm", "millimetre", "millimetres"), ("mm", 1)),
    **dict.fromkeys(("cm", "cms", "centimetre", "centimetres", "centimeter", "centimeters"), ("mm", 10)),
    **dict.fromkeys(("m", "metre", "metres", "meter", "meters"), ("mm", 1000)),
    **dict.fromkeys(("min", "mins", "minute", "minutes", "دقيقة"), ("min", 1)),
    **dict.fromkeys(("h", "hr", "hrs", "hour", "hours", "ساعة"), ("min", 60)),
    **dict.fromkeys(("dozen", "dozens"), (" piece", 12)),
    **dict.fromkeys(("مل",), ("ml", 1)),
    **dict.fromkeys(("لتر",), ("ml", 1000)),
    **dict.fromkeys(("جم", "غرام", "جرام"), ("g", 1)),
    **dict.fromkeys(("كجم", "كيلو"), ("g", 1000)),
    **dict.fromkeys(("سم",), ("mm", 10)),
}
_UNIT = "|".join(sorted(_UNITS, key=len, reverse=True))
_TOKEN = re.compile(
    rf"(?P<n>\d{{1,9}}(?:[.,]\d{{1,9}}){{0,3}})(?: ?(?P<u>{_UNIT})(?![^\W\d_]))?|(?P<w>[^\W\d_]+)"
)
_LARGER = re.compile(r"\b(?:(?:extra|x)[ -]?(?P<s>large|small)|(?P<n>[23]) ?xl)\b")
_SAME = {
    **dict.fromkeys(("s", "sm", "صغير", "صغيرة"), "small"),
    **dict.fromkeys(("m", "med", "وسط", "متوسط", "متوسطة"), "medium"),
    **dict.fromkeys(("l", "lg", "كبير", "كبيرة"), "large"),
    **dict.fromkeys(("pc", "pcs"), "piece"),
}
_NUMBER_WORD = {
    word: str(number)
    for number, word in enumerate(
        ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"),
        start=1,
    )
}
_NUMBER_WORDS = re.compile(rf"\b(?:{'|'.join(_NUMBER_WORD)})\b")
_SPELLING = {"gray": "grey", "color": "colour", "jewelry": "jewellery", "aluminum": "aluminium"}
_NO_SIZE = frozenset(("one size", "free size", "n/a", "-"))
_FILE_ENDINGS = frozenset((".html", ".htm", ".php", ".asp", ".aspx", ".jsp"))


def thing(item: str, size: str = "") -> str:
    """:func:`spelling`, or a short fingerprint of it when it is long, so that lists stay small."""
    text = spelling(item, size)
    return text if len(text) <= _LONG else hashlib.sha256(text.encode()).hexdigest()[:_LONG]


def spelling(item: str, size: str = "") -> str:
    """What a product is, in one spelling: its words, numbers and sizes in a fixed order."""
    size = "" if plain_text(size).strip() in _NO_SIZE else size
    text = plain_text(f"{item[:MAX_NAME]} {size[:MAX_NAME]}").replace("'", "").replace("\u2019", "")
    text = _LARGER.sub(lambda m: f" {'x' * int(m['n'] or 1)}{'s' if m['s'] == 'small' else 'l'} ", text)
    text = _NUMBER_WORDS.sub(lambda m: _NUMBER_WORD[m[0]], text)
    found = list[str]()
    for m in _TOKEN.finditer(text):
        if m["w"]:
            word = _SAME.get(m["w"], _singular(m["w"]))
            word = _SPELLING.get(word, word)
            if len(m["w"]) == 1 or item_words(m["w"]):
                found.append(word)
            continue
        means = readings(m["n"])
        unit, factor = _UNITS[m["u"]] if m["u"] else ("", 1)
        found += (spelled(means[0] * Decimal(factor)) + unit).split() if means else [m["n"]]
    return " ".join(sorted(found))


def _singular(word: str) -> str:
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-2] if word.endswith(("xes", "ches", "shes", "sses")) else word[:-1]
    return f"{word[:-2]}y" if len(word) > 4 and word.endswith("ie") else word


def resolved(page: str, to: str) -> str | None:
    """The path a browser asks this website for; ``None``: the link leads elsewhere, or asks for nothing.

    An address no browser can use comes back as it is written.
    """
    to = to.strip().replace("\\", "/")
    try:
        whole = urlsplit(urljoin(f"https://{_HOST}{page}", to))
        written = urlsplit(to)
    except ValueError:
        return to
    if written.scheme in {"http", "https"} and not written.netloc:
        return to
    if whole.scheme != "https" or whole.netloc != _HOST:
        return None
    return unquote(whole.path)


def _plain_path(path: str, root: str) -> str:
    """An address without what people get wrong: capitals, slashes, file endings, the folder."""
    name = path.lower().replace("_", "-").replace(" ", "-").strip("/")
    if (cut := splitext(name))[1] in _FILE_ENDINGS:
        name = cut[0]
    while name == (folder := root.strip("/")) or name.startswith(f"{folder}/"):  # also when it is there twice
        name = name.removeprefix(folder).strip("/")
    return "" if name == "index" else name.removesuffix("/index")


def meant(to: str, words: str, pages: Mapping[str, str], root: str) -> str | None:
    """The one page a broken address surely meant; ``None`` when there is a doubt. ``pages``: with titles."""
    name = _plain_path(to, root)
    same = [path for path in pages if _plain_path(path, root) == name]
    if same or not name:
        return same[0] if len(same) == 1 else None
    said, asked = _words(words), _words(name)
    numbers = sorted(re.findall(r"\d{1,20}", name))
    inside = [  # the page moved out of a folder; the words must not speak of what is lost with it
        path
        for path, title in pages.items()
        if (own := _plain_path(path, root))
        and name.endswith(f"/{own}")
        and not (asked & said) - _words(own) - _words(title)
    ]
    if inside:
        return max(inside, key=len)
    likely: list[tuple[int, float, str]] = []
    for path, title in pages.items():
        own = _plain_path(path, root)
        alike = SequenceMatcher(None, name[:MAX_NAME], own).ratio()
        has = _words(own) | _words(title)
        if alike < _ALIKE or sorted(re.findall(r"\d{1,20}", own)) != numbers or (asked & said) - has:
            continue
        likely.append((len(said & has), alike, path))
    if not likely:
        return None
    best = max(shared for shared, _, _ in likely)
    top = [(alike, path) for shared, alike, path in likely if shared == best]
    return top[0][1] if len(top) == 1 and (best or top[0][0] >= _TYPO) else None


def _words(text: str) -> set[str]:
    return {
        word for word in spelling(text.replace("-", " ").replace("/", " ")).split() if not word[0].isdigit()
    }
