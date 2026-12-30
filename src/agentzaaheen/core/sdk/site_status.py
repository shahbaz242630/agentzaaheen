"""Which items on a website's page are only planned, read from the page's code.

A page often marks a feature as not there yet with a short word beside it
("Soon"), or with a flag in its data that no visitor reads (``live: false``).
Without that mark, a planned feature reads like one that exists. The opposite
mistake is worse: agents would tell customers that a working feature does not
exist. So an item is marked only when both the words and the item are certain:

- **in data**: an object with a name of its own and a flag (``live: false``,
  ``comingSoon: true``) or a status that says it (``status: "Soon"``);
- **a badge**: a text that is *only* such words, where the smallest element
  around it holds one name (a heading of level 2 to 6, or a short text) and at
  most a sentence on it. Never a page's main heading, a link or a page header.

Any other badge is given back beside the texts next to it, with no mark: the
reader judges. The code is read once, left to right; it is a rough reader, and
code it does not follow gives no marks. The words are untrusted text.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

MARK = "[planned] "
MAX_READ = 50_000  # characters read for marks: far more than a page's words, and hostile code ends in time
BETWEEN = " | "  # between the texts of one item

_PLANNED = re.compile(
    r"soon|on (?:the|our) roadmap|in the works|not (?:yet )?(?:available|released|launched)(?: yet)?"
    r"|(?:coming|launching|arriving|releasing)(?: (?:very )?soon| later(?: this year)?"
    r"|(?: (?:in|this|next|early|late|by|mid))* (?:q[1-4]|20\d\d|spring|summer|autumn|fall|winter|week|month"
    r"|year|quarter|jan|feb|mar|apr|may|june?|july?|aug|sept?|oct|nov|dec|january|february|march|april|august"
    r"|september|october|november|december)(?: 20\d\d)?)"
)
_MAX_LABEL = 40  # characters of the longest status label
_FLAGS = {"live": "false", "released": "false", "launched": "false", "comingsoon": "true", "soon": "true"}
_STATUS_KEYS = ("status", "stage", "phase", "badge", "tag", "tags", "label", "availability", "release", "eta")
_NAME_KEYS = ("name", "title", "feature", "label")  # the first one an object has is its name
_MAX_OWN = 8  # an object with more texts of its own is a page's list of labels, not one item
# What stands before an object that is the page itself, not an item: "const hero =".
_PAGE = re.compile(r"(?:hero|landing|metadata|site|page)[^,;{}\[\n]*\Z", re.IGNORECASE)

_STRING = r"\"(?:[^\"\\\n]|\\.)*+\"?|'(?:[^'\\\n]|\\.)*+'?|`(?:[^`\\]|\\.)*+`?"
_DATA = re.compile(rf"(?P<string>{_STRING})|(?P<close>\}})|(?P<next>[{{,])\s*+", re.DOTALL)
_KEY = re.compile(r"[\"']?([\w$]++)[\"']?\s*+:\s*+")
_VALUE = re.compile(
    r"(true|false)\b(?=\s*+(?:[,}]|as\b))|(?:[A-Za-z_]\w*+\.)?([A-Za-z_]\w*+)(?=\s*+[,}])|\[\s*+"
)
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])|[_-]")

_BRACES = r"\{(?:[^{}]|\{(?:[^{}]|\{[^{}]*+\})*+\})*+\}"  # three deep, as in style={{ ... }}
_MARKUP = re.compile(
    rf"<(?P<end>/?)(?P<tag>[A-Za-z][\w.:-]*+|(?=>))(?:\"[^\"]*+\"|'[^']*+'|{_BRACES}|[^<>\"'{{}}/]|/(?!>))*+"
    r"(?P<alone>/?)>|(?P<brace>[{}])|(?P<text>[^<{}]++)"
)
_VOID = frozenset({"br", "img", "input", "meta", "link", "hr", "source", "area", "col", "wbr"})
_CLOSE_WITHIN = 32  # open elements looked at for the one a closing tag ends
_MAX_TEXTS = 6  # texts kept of one element: with more it is no single item
_MAX_NAME = 6  # words

# A word with a hyphen counts when it starts with a capital ("Follow-up"): "items-center" is styling.
_PLAIN_WORD = re.compile(
    r"[A-Z][a-z]*+(?:-[A-Za-z]++)+[,.;:!?)]*|[^\W\d_]+(?:['\u2019][^\W\d_]+)?[,.;:!?)]*|\(?[^\W\d_]+\)?|&"
    r"|[-\u2013\u2014]|[£$€]?\d[\d,.%]*"
)
_CODE_MARK = re.compile(r"=>|&&|\|\||===|[{};]\s*$|\bconst\b|\breturn\b|\$\{")
_MOSTLY = 0.75  # of a string's parts that must be plain words, or it is styling or code


@dataclass(frozen=True)
class SiteItem:
    """Texts that belong together, where they start; if ``planned``, the first one is the item's name."""

    at: int
    parts: tuple[str, ...]
    planned: bool


@dataclass(frozen=True)
class _Text:
    at: int
    words: str
    role: str  # of the element it stands in: "heading", "page", "link", "p" or ""
    key: str = ""  # in data
    badge: bool = False


@dataclass(eq=False)
class _Node:
    """An element, or a ``{`` in the markup (``tag`` is then ``{``)."""

    tag: str
    role: str
    parent: _Node | None
    texts: list[_Text] = field(default_factory=list)  # its own and its children's, in order
    unclear: bool = False  # holds words that only the running page knows


def is_planned(words: str) -> bool:
    """Whether the whole text says "not there yet"."""
    if len(words) > _MAX_LABEL:
        return False
    return _PLANNED.fullmatch(" ".join(re.sub(r"[^\w ]+", " ", words.lower()).split())) is not None


def plain_words(raw: str) -> str:
    """Text from code as a visitor sees it: one line, no escapes."""
    return " ".join(html.unescape(raw).replace("\\n", " ").replace("\\", "").split())


def mostly_words(words: str, least: int) -> bool:
    """Whether the text reads as at least ``least`` plain words, not styling or code."""
    parts = words.split()
    if len(parts) < least or _CODE_MARK.search(words):
        return False
    return sum(_PLAIN_WORD.fullmatch(p) is not None for p in parts) >= _MOSTLY * len(parts)


def site_items(code: str) -> list[SiteItem]:
    """The planned items in the page's data and markup, and the badges that belong to no certain item."""
    code = code[:MAX_READ]
    return [*_data_items(code), *_badge_items(code)]


def _data_items(code: str) -> list[SiteItem]:
    items: list[SiteItem] = []
    open_objects: list[tuple[list[_Text], set[str], str]] = []  # own texts, what it says, what stands before
    at, key = 0, ""
    while token := _DATA.search(code, at):
        at = token.end()
        texts, says, _ = open_objects[-1] if open_objects else ([], set(), "")
        if token.group("string"):
            texts.append(_Text(token.start(), plain_words(token.group().strip("\"'`")), "", key))
            key = ""
        elif token.group("close"):
            if open_objects:
                items += _data_item(*open_objects.pop())
        else:
            if token.group().startswith("{"):
                before = code[max(token.start() - _MAX_LABEL, 0) : token.start()]
                says = set()
                open_objects.append(([], says, before))
            key = ""
            if found := _KEY.match(code, at):
                key, at = found.group(1).lower().replace("_", ""), found.end()
                if value := _VALUE.match(code, at):
                    at = value.end()
                    says.update(_said(key, value.group(1), value.group(2)))
                elif code[at : at + 1] not in {'"', "'", "`"}:
                    key = ""  # worked out by the running page
    return items


def _said(key: str, flag: str | None, named: str | None) -> set[str]:
    """What ``live: false`` or ``status: Status.ComingSoon`` says of its object."""
    if flag:
        planned = _FLAGS.get(key.removeprefix("is"))
        return {"planned" if flag == planned else "live"} if planned else set()
    return {"planned"} if named and _is_status(key, _CAMEL.sub(" ", named)) else set()


def _is_status(key: str, words: str) -> bool:
    return key in _STATUS_KEYS and (
        is_planned(words) or (key in {"status", "stage"} and words.lower() == "planned")
    )


def _data_item(texts: list[_Text], says: set[str], before: str) -> list[SiteItem]:
    marks = [t for t in texts if _is_status(t.key, t.words)]
    names = [t for key in _NAME_KEYS for t in texts if t.key == key and t not in marks]
    if "live" in says or not (marks or says) or not names or len(texts) > _MAX_OWN or _PAGE.search(before):
        return []
    name = names[0]
    if not mostly_words(name.words, 1):
        return []
    others = [t.words for t in texts if t not in marks and t is not name and mostly_words(t.words, 3)]
    return [SiteItem(texts[0].at, (name.words, *others), planned=True)]


def _badge_items(code: str) -> list[SiteItem]:
    badges: list[tuple[_Text, _Node]] = []
    top = root = _Node("{", "", None)
    for token in _MARKUP.finditer(code):
        tag = (token.group("tag") or "").lower()
        if token.group("text"):
            words = plain_words(token.group())
            if top.tag == "{":
                top.unclear = top.unclear or bool(words.strip("\"'` "))  # {" "} is only a space
            elif any(c.isalpha() for c in words):
                text = _Text(token.start(), words, top.role, badge=is_planned(words))
                top.texts.append(text)
                if text.badge:
                    badges.append((text, top))
        elif token.group("end") or token.group() == "}":
            top = _closed(top, tag if token.group("end") else "{")
        elif token.group() == "{" or not (token.group("alone") or tag in _VOID):
            top = _Node(tag if token.group("tag") is not None else "{", _role(tag, top.role), top)
    while top is not root:
        top = _up(top)
    return [item for badge, holder in badges for item in _badge_item(badge, holder)]


def _role(tag: str, around: str) -> str:
    if around in {"page", "heading"}:
        return around
    if tag in {"h1", "header", "nav", "footer"}:
        return "page"
    if re.fullmatch(r"h[2-6]", tag) or (tag != "title" and tag.endswith(("title", "heading"))):
        return "heading"
    return "link" if tag in {"a", "button"} else "p" if tag == "p" else around


def _closed(top: _Node, tag: str) -> _Node:
    """The node around the one that ends here; a closing tag of nothing that is open changes nothing."""
    node: _Node | None = top
    for depth in range(1, _CLOSE_WITHIN):
        if node is None or node.parent is None or (node.tag == "{" and tag != "{"):
            break
        if node.tag == tag:
            for _ in range(depth):
                top = _up(top)
            break
        node = node.parent
    return top


def _up(node: _Node) -> _Node:
    around = node.parent or node
    around.texts += node.texts[: _MAX_TEXTS + 1 - len(around.texts)]
    around.unclear = around.unclear or node.unclear
    return around


def _badge_item(badge: _Text, holder: _Node) -> list[SiteItem]:
    node: _Node | None = holder
    for _ in range(_MAX_TEXTS):
        if node is None or node.tag == "{":
            return []  # shown on a condition, or for each entry of a list: it says nothing of one item
        if len(node.texts) > 1:
            break
        node = node.parent
    if node is None or badge not in node.texts or len(node.texts) < 2:
        return []
    if badge.role == "heading" and node.role != "heading":
        return []  # "Coming soon" as a heading: where its part of the page ends is not certain
    at = node.texts.index(badge)
    name = _name_beside(badge, node)
    if name is None:
        beside = [t.words for t in node.texts[max(at - 1, 0) : at + 2]]
        in_sentence = badge.role == "p" or badge.words[0].islower()
        whole = all(mostly_words(words, 1) for words in beside)
        return (
            []
            if in_sentence or not whole
            else [SiteItem(node.texts[max(at - 1, 0)].at, tuple(beside), False)]
        )
    texts = node.texts
    around = node.parent
    if len(texts) == 2 and around and around.tag != "{" and not around.unclear:
        after = around.texts[around.texts.index(texts[0]) + 2 :] if texts[0] in around.texts else []
        if len(around.texts) == 3 and after and _is_sentence(after[0]):
            texts = around.texts  # the name and its badge in a row of their own, the sentence below it
    others = [t.words for t in texts if t not in {badge, name} and mostly_words(t.words, 1)]
    return [SiteItem(texts[0].at, (name.words, *others), planned=True)]


def _name_beside(badge: _Text, node: _Node) -> _Text | None:
    """The one name in the element that the badge can belong to, or ``None``."""
    others = [t for t in node.texts if t is not badge]
    name = others[0]
    if node.unclear or node.role == "page" or any(t.badge or t.role in {"page", "link"} for t in others):
        return None
    if not mostly_words(name.words, 1):
        return None
    if name.role == "heading":
        beside = node.texts.index(badge) < 2
        return name if beside and (not others[1:] or (len(others) == 2 and _is_sentence(others[1]))) else None
    short = len(name.words.split()) <= _MAX_NAME and not re.search(r"[,.!?]", name.words)
    certain = len(others) == 1 and name.role == "" and short and not badge.words[0].islower()
    return name if certain else None


def _is_sentence(text: _Text) -> bool:
    """A sentence on the item, not the name of another one."""
    return (
        text.role == "p"
        and not text.badge
        and (len(text.words.split()) > _MAX_NAME or text.words[-1] in ".!?")
    )


__all__ = ["BETWEEN", "MARK", "SiteItem", "is_planned", "mostly_words", "plain_words", "site_items"]
