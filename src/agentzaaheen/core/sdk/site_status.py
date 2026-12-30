"""Which items on a website's page are live and which are only planned, read from the page's code.

A page often marks a feature as not there yet with one short word beside it
("Soon"), or with a flag in its data that no visitor reads (``live: false``).
Without that mark, a planned feature reads like one that exists.
:func:`marked_items` finds such marks and gives back each item's own words
with its status:

- a flag or status in data: ``{ name: "...", live: false }``, ``comingSoon: true``,
  ``status: "soon"``, and the same as attributes of a component;
- a badge in the markup: text that is *only* a status word, in an element of
  its own beside the item's words, before or after them;
- a status at the end of a name: "Shared lists (coming soon)".

A status word inside a sentence ("we reply soon", "live music") is no mark: the
whole text must be the status. A badge shown only on a condition says nothing by
itself and is left out.

The code is read once, left to right, into a small tree (objects, lists,
elements). It is a rough reader, not a parser: code it does not follow gives no
marks. Every step is linear in the text's length, whatever the text holds. The
words are untrusted text.
"""

from __future__ import annotations

import html
import re
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass, field

PLANNED, BETA, LIVE = "planned", "beta", "live"

# Words that say "not there yet" wherever they stand alone.
_CLEAR = re.compile(
    r"soon|on (?:the|our) roadmap|(?:in|under)(?: active)? development|in the works|unreleased"
    r"|not (?:yet )?(?:available|live|released|launched)(?: yet)?"
    r"|(?:coming|launching|arriving|releasing|opening)(?: (?:very )?soon| next| later(?: this year)?"
    r"|(?: (?:in|this|next|early|late|by|mid))* (?:q[1-4]|20\d\d|spring|summer|autumn|fall|winter|week|month"
    r"|year|quarter|jan|feb|mar|apr|may|june?|july?|aug|sept?|oct|nov|dec|january|february|march|april|august"
    r"|september|october|november|december)(?: 20\d\d)?)"
)
# Words that are a status only where a status is expected: a status field, or a badge.
_BY_PLACE = {
    PLANNED: re.compile(
        r"planned|upcoming|wait ?list|waiting list|in progress|development|future|later|todo|not started"
    ),
    BETA: re.compile(r"(?:(?:in )?(?:open|private|public|closed) |in )?beta|alpha|early access|preview"),
    LIVE: re.compile(
        r"live(?: now)?|now live|available(?: now)?|now available|released|launched|shipped"
        r"|generally available|ga|stable"
    ),
}
_MAX_LABEL = 40  # characters of the longest status label
_FLAGS = {
    **dict.fromkeys(("live", "released", "launched", "shipped"), (LIVE, PLANNED)),
    "available": (LIVE, None),  # false may only mean sold out
    **dict.fromkeys(
        ("comingsoon", "soon", "planned", "upcoming", "waitlist", "indevelopment", "unreleased"),
        (PLANNED, None),
    ),
    "beta": (BETA, None),
}  # the flag's name: what it says when true, and when false
_STATUS_KEYS = (
    "status", "state", "stage", "phase", "badge", "tag", "pill", "chip", "ribbon", "availability",
    "release", "eta", "cta",
)  # fmt: skip
_NAME_KEYS = frozenset({"name", "title", "heading", "headline", "label", "feature", "question", "term"})
_RANK = {LIVE: 0, BETA: 1, PLANNED: 2}  # two marks on one item: the more careful one stands

_CLOSED_TAIL = re.compile(r"\(([^()]{1,40})\)$")
_CODE = re.compile(
    r"(?P<string>\"(?:[^\"\\\n]|\\.)*+\"?|'(?:[^'\\\n]|\\.)*+'?|`(?:[^`\\]|\\.)*+`?)"
    r"|(?P<open>[{\[])|(?P<close>[}\]])|(?P<comma>,)|(?P<word>[\w$]++)"
    r"|(?P<end></[\w.:-]*+\s*+>?)|(?P<tag><(?:[A-Za-z][\w.:-]*+(?!\s{0,3}(?:,|extends\b))|(?=>)))",
    re.DOTALL,
)
_TAG = re.compile(
    r"(?P<string>\"[^\"]*+\"?|'[^']*+'?)|(?P<open>\{)|(?P<close>\})|(?P<alone>/>)|(?P<done>>)"
    r"|(?P<word>[\w$:@.-]++)"
)
_WORDS = re.compile(
    r"(?P<text>[^<{}]++)|(?P<open>\{)|(?P<close>\})|(?P<end></[\w.:-]*+\s*+>?)"
    r"|(?P<tag><(?:[A-Za-z][\w.:-]*+|(?=>)))"
)
_COLON = re.compile(r"\s*+:(?!:)\s*+")
_EQUALS = re.compile(r"\s*+=\s*+(?:\{\s*+)?")
_VALUE = re.compile(r"(?P<flag>true|false)\b|(?:[A-Za-z_$][\w$]*+\.)?(?P<name>[A-Za-z_]\w*+)(?![\w.(\[])")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])|[_-]")
# A word with a hyphen counts when it starts with a capital ("Follow-up"): "items-center" is styling.
_PLAIN_WORD = re.compile(
    r"[A-Z][a-z]*+(?:-[A-Za-z]++)+[,.;:!?)]*|[^\W\d_]+(?:['\u2019][^\W\d_]+)?[,.;:!?)]*|\(?[^\W\d_]+\)?|&|[-\u2013\u2014]|[£$€]?\d[\d,.%]*"
)
_CODE_MARK = re.compile(r"=>|&&|\|\||===|[{};]\s*$|\bconst\b|\breturn\b|\$\{")
_MOSTLY = 0.75  # of a string's parts that must be plain words, or it is styling or code
_LETTER = re.compile(r"[^\W\d_]")

_VOID = frozenset({"br", "img", "input", "meta", "link", "hr", "source", "area", "col", "wbr"})
_HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6, "dt": 7}
_WHOLE_ITEMS = frozenset({"li", "article", "tr"})  # one of these is an item: nothing around it is
_CONTAINERS = frozenset(
    {"", "main", "body", "html", "ul", "ol", "dl", "table", "tbody", "thead", "header", "footer"}
    | {"nav", "form", "template"}
)
_CONTROLS = frozenset(
    {"a", "button", "option", "label", "th", "nav", "title"}
)  # "Live" here is a place to go
_MAX_CLIMB = 6  # elements looked at around a badge
_CLOSE_WITHIN = 32  # open elements looked at for the one a closing tag ends
_MAX_OWN = 8  # an object with more texts of its own is a page's list of labels, not one item
_MAX_RUN = 40  # children of one element that one badge can speak for
_MAX_NAME = 6  # words of a name that can end with its status: "Shared lists (soon)"
_MAX_LINE = 240
MIN_WORDS = 3  # a string in code with fewer is a label or a setting, unless its key says it is a name


@dataclass(frozen=True)
class MarkedItem:
    """One item's words and its status; ``at`` is where they start, ``parts`` are its separate texts."""

    at: int
    status: str
    parts: tuple[str, ...]


@dataclass(eq=False)
class _Piece:
    """One text: a string in code, or words between tags."""

    at: int
    words: str
    key: str | None = None
    spoken: bool = False  # words between tags, not a string in code
    place: int = 0  # its number among its parent's children
    group: _Group | None = None


@dataclass(eq=False)
class _Group:
    """One mark: every text under it that has no closer mark has this status."""

    status: str


@dataclass(eq=False)
class _Node:
    """An object or block (``{``), a list (``[``) or an element (``<``)."""

    kind: str
    name: str = ""
    parent: _Node | None = None
    place: int = 0  # its number among its parent's children
    children: list[_Node | _Piece] = field(default_factory=list)
    group: _Group | None = None
    # Filled in once the tree is whole:
    wordy: list[int] = field(default_factory=list)  # children that hold words
    headed: list[int] = field(default_factory=list)  # children that hold a heading
    badges: list[int] = field(default_factory=list)  # children that are only a status
    names: Counter[str] = field(default_factory=Counter)  # wordy child elements by tag

    @property
    def level(self) -> int:
        """1 to 7 for a heading (or a component named as one, such as ``CardTitle``), 0 for the rest."""
        tag = self.name.lower()
        return _HEADINGS.get(tag, 3 if tag != "title" and tag.endswith(("title", "heading")) else 0)


def status_of(words: str, *, expected: bool) -> str | None:
    """The status these words are, or ``None``; ``expected``: they stand where a status belongs."""
    if len(words) > _MAX_LABEL:
        return None
    label = " ".join(re.sub(r"[^\w ]+", " ", words.lower()).split())
    if _CLEAR.fullmatch(label):
        return PLANNED
    if expected:
        return next((status for status, known in _BY_PLACE.items() if known.fullmatch(label)), None)
    return None


def plain_words(raw: str) -> str:
    """Text from code as a visitor sees it: one line, no escapes."""
    return " ".join(html.unescape(raw).replace("\\n", " ").replace("\\", "").split())


def mostly_words(words: str, least: int) -> bool:
    """Whether the text reads as at least ``least`` plain words, not styling or code."""
    parts = words.split()
    if len(parts) < least or _CODE_MARK.search(words):
        return False
    return sum(_PLAIN_WORD.fullmatch(p) is not None for p in parts) >= _MOSTLY * len(parts)


def _tail_status(words: str) -> str | None:
    """The status a name ends with: "Shared lists (soon)", "Shared lists - coming soon"."""
    closed = _CLOSED_TAIL.search(words[-_MAX_LABEL - 2 :])
    if closed:
        name = words[: -len(closed.group())]
        return status_of(closed.group(1), expected=True) if _is_name(name) else None
    for dash in (" - ", " \u2013 ", " \u2014 ", " \u00b7 ", ": "):
        name, found, tail = words.rpartition(dash)
        if found and _is_name(name):
            return status_of(tail, expected=False)
    return None


def _is_name(words: str) -> bool:
    """One short name: a status after a list or a sentence may speak of its last part only."""
    return 1 <= len(words.split()) <= _MAX_NAME and "," not in words


class _Reader:
    """Reads the code into a tree, one token at a time."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.root = _Node("{")
        self.nodes = [self.root]
        self.stack = [self.root]
        self.in_tag: list[bool] = [False]  # for each open node: still inside "<Name ...>"
        self.key: str | None = None
        self.key_place = True  # in an object, a key may stand here
        self.last = 0  # where the last token ended

    def read(self) -> list[_Node]:
        at, end = 0, len(self.text)
        while at < end:
            top = self.stack[-1]
            element = top.kind == "<"
            pattern = _TAG if self.in_tag[-1] else _WORDS if element else _CODE
            match = pattern.search(self.text, at)
            if match is None:
                break
            at = max(self._take(match, top), match.start() + 1)
        return self.nodes

    def _take(self, match: re.Match[str], top: _Node) -> int:
        kind, token, start, after = match.lastgroup, match.group(), match.start(), match.end()
        if self.text[self.last : start].strip():
            self.key_place = False  # signs between two tokens: no key follows them
        if kind == "text":
            self._text(top, token, start)
        elif kind == "string":
            after = self._string(top, token, start, after)
        elif kind == "word":
            after = self._word(top, token, after)
        elif kind == "open":
            self._open(token)
        elif kind == "close":
            self._close(token)
        elif kind == "comma":
            self.key, self.key_place = None, True
        elif kind == "tag":
            self._tag(token[1:], start)
        elif kind == "end":
            self._end(token)
        elif kind == "alone":
            self._pop()
        elif kind == "done":
            self.in_tag[-1] = False
            if top.name.lower() in _VOID:
                self._pop()
        self.last = after
        return after

    def _add(self, top: _Node, piece: _Piece) -> None:
        piece.place = len(top.children)
        top.children.append(piece)

    def _text(self, top: _Node, token: str, start: int) -> None:
        words = plain_words(token)
        if _LETTER.search(words):
            self._add(top, _Piece(start, words, spoken=True))

    def _string(self, top: _Node, token: str, start: int, after: int) -> int:
        colon = _COLON.match(self.text, after) if top.kind == "{" and self.key_place else None
        words = plain_words(token.strip("\"'`"))
        if colon:
            return self._value(top, words, colon.end())
        if words:
            self._add(top, _Piece(start, words, self.key))
        self.key, self.key_place = None, False
        return after

    def _word(self, top: _Node, token: str, after: int) -> int:
        if top.kind == "<":
            equals = _EQUALS.match(self.text, after)
            if equals:
                self.key = None
                value = self._value(top, token, equals.end())
                # Only a flag is read past the brace; anything else is read in its own right.
                return value if value > equals.end() else after
            self._flag(top, token, said=True)
            return after
        colon = _COLON.match(self.text, after) if top.kind == "{" and self.key_place else None
        self.key_place = False
        return self._value(top, token, colon.end()) if colon else after

    def _value(self, top: _Node, key: str, at: int) -> int:
        """After ``key:`` or ``key=``: a flag or a named status counts at once; a string is read next."""
        self.key, self.key_place = key, False
        value = _VALUE.match(self.text, at)
        if value is None:
            return at
        if value.group("flag"):
            self._flag(top, key, said=value.group("flag") == "true")
        elif top.kind == "{" and _expects_status(key):
            status = status_of(_CAMEL.sub(" ", value.group("name")), expected=True)
            if status:
                _mark(top, _Group(status))
        if top.kind == "<":
            closing = self.text.find("}", value.end(), value.end() + 3)
            return closing + 1 if value.group("flag") and closing >= 0 else at
        return value.end() if value.group("flag") else at

    def _flag(self, top: _Node, key: str, *, said: bool) -> None:
        known = _FLAGS.get(key.lower().replace("_", "").replace("-", "").removeprefix("is"))
        status = known[0 if said else 1] if known else None
        if status:
            _mark(top, _Group(status))

    def _push(self, node: _Node, *, in_tag: bool) -> None:
        node.parent, node.place = self.stack[-1], len(self.stack[-1].children)
        node.parent.children.append(node)
        self.nodes.append(node)
        self.stack.append(node)
        self.in_tag.append(in_tag)

    def _pop(self) -> None:
        if len(self.stack) > 1:
            self.stack.pop()
            self.in_tag.pop()

    def _open(self, sign: str) -> None:
        self._push(_Node(sign, name=self.key or ""), in_tag=False)
        self.key, self.key_place = None, sign == "{"

    def _close(self, sign: str) -> None:
        wanted = "{" if sign == "}" else "["
        depth = next(
            (i for i in range(1, _CLOSE_WITHIN + 1) if i < len(self.stack) and self.stack[-i].kind == wanted),
            0,
        )
        for _ in range(depth):
            self._pop()
        self.key, self.key_place = None, False

    def _tag(self, name: str, start: int) -> None:
        in_code = self.stack[-1].kind != "<"
        before = self.text[start - 1] if start else " "
        if in_code and (before.isalnum() or before in "_$)]"):
            return  # "a<b", "useState<string>": not an element
        self._push(_Node("<", name=name), in_tag=True)

    def _end(self, token: str) -> None:
        name = token[2:].rstrip("> \t\r\n").lower()
        for depth in range(1, _CLOSE_WITHIN + 1):
            if depth >= len(self.stack) or self.stack[-depth].kind != "<":
                return
            if self.stack[-depth].name.lower() == name:
                for _ in range(depth):
                    self._pop()
                return


def _expects_status(key: str | None) -> bool:
    return key is not None and key.lower().endswith(_STATUS_KEYS)


def _mark(node: _Node | _Piece, group: _Group) -> None:
    if node.group is None or _RANK[group.status] > _RANK[node.group.status]:
        node.group = group


def marked_items(code: str) -> list[MarkedItem]:
    """The items on the page that carry a status, in the order they stand in the code."""
    nodes = _Reader(code).read()
    labels: set[_Piece] = set()  # texts that are only a status: a mark, not an item's words
    for node in nodes:
        if node.kind != "<":
            _data_marks(node, labels)
    badges: list[tuple[_Piece, _Node, str]] = []
    names: list[tuple[_Node, _Group]] = []
    for node in nodes:
        if node.kind == "<":
            _element_marks(node, labels, badges, names)
    _measure(nodes, labels)
    for badge, holder, status in badges:
        _badge_mark(badge, holder, _Group(status))
    for holder, group in names:
        if len(holder.wordy) == 1:
            _mark(holder, group)
            _widen(holder, group)
    return _items(nodes, labels)


def _data_marks(node: _Node, labels: set[_Piece]) -> None:
    """The statuses written as strings in one object or list."""
    own = [c for c in node.children if isinstance(c, _Piece)]
    in_list = node.kind == "["
    found: list[str] = []
    for piece in own:
        named = _is_name_key(piece.key)
        if not (in_list or named or _expects_status(piece.key)):
            continue
        status = status_of(piece.words, expected=in_list or _expects_status(piece.key))
        if status:
            labels.add(piece)
            found.append(status)
            continue
        tail = _tail_status(piece.words) if in_list or named else None
        if tail:
            _mark(node if named and len(own) <= _MAX_OWN else piece, _Group(tail))
    if len(found) != 1 or len(own) > _MAX_OWN:
        return  # a list of every status there is, or a page's list of labels
    lone = in_list and len(node.children) == 1 and node.parent is not None
    if not lone:
        _mark(node, _Group(found[0]))
    elif node.parent and _expects_status(node.name.removesuffix("s")):
        _mark(node.parent, _Group(found[0]))  # tags: ["Soon"]


def _is_name_key(key: str | None) -> bool:
    return key is not None and key.lower() in _NAME_KEYS


def _element_marks(
    node: _Node,
    labels: set[_Piece],
    badges: list[tuple[_Piece, _Node, str]],
    names: list[tuple[_Node, _Group]],
) -> None:
    """The statuses in one element: a badge's text, an attribute, or the end of a name."""
    expected = node.name.lower() not in _CONTROLS and not node.level
    for piece in node.children:
        if not isinstance(piece, _Piece):
            continue
        if piece.spoken or _expects_status(piece.key):
            status = status_of(piece.words, expected=expected or not piece.spoken)
            if status:
                labels.add(piece)
                if piece.spoken:
                    badges.append((piece, node, status))
                else:
                    _mark(node, _Group(status))
                continue
        tail = _tail_status(piece.words) if piece.spoken or _is_name_key(piece.key) else None
        if tail and piece.spoken:
            group = _Group(tail)
            _mark(piece, group)
            names.append((node, group))
        elif tail:
            _mark(node, _Group(tail))


def _measure(nodes: list[_Node], labels: set[_Piece]) -> None:
    """What each element's children hold, from the innermost out."""
    for node in reversed(nodes):
        for child in node.children:
            if isinstance(child, _Piece):
                if child.spoken:
                    node.wordy.append(child.place)
                    if child in labels:
                        node.badges.append(child.place)
                continue
            if child.kind != "<" or not child.wordy:
                continue
            node.wordy.append(child.place)
            node.names[child.name] += 1
            if len(child.badges) == len(child.wordy) and not child.level:
                node.badges.append(child.place)
            if child.level or child.headed:
                node.headed.append(child.place)


def _badge_mark(badge: _Piece, holder: _Node, group: _Group) -> None:
    """Give a badge's status to the item it stands beside, and to nothing around that."""
    inner: _Node | _Piece = badge
    around: _Node | None = holder
    for _ in range(_MAX_CLIMB):
        if around is None or around.kind != "<":
            return  # shown on a condition, or for each entry of a list: it says nothing of one item
        if len(around.wordy) > 1:
            break
        inner, around = around, around.parent
    if around is None or around.kind != "<" or len(around.wordy) < 2 or _in_a_sentence(badge, inner, around):
        return
    if holder.level:
        _mark_after_heading(around, inner, group)
    elif len(around.headed) > 1 or len(around.badges) > 1:
        _mark_run(around, *_neighbours(around, inner.place), group)
    elif _is_one_item(around, inner.place):
        _mark(around, group)
        _widen(around, group)
    else:
        at = bisect_left(around.wordy, inner.place)
        _mark(around.children[around.wordy[at - 1 if at else 1]], group)


def _in_a_sentence(badge: _Piece, inner: _Node | _Piece, around: _Node) -> bool:
    """Whether the word only ends or joins the text it stands in: "We reply <b>soon</b>"."""
    at = bisect_left(around.wordy, inner.place)
    beside = [around.wordy[i] for i in (at - 1, at + 1) if 0 <= i < len(around.wordy)]
    texts = [place for place in beside if isinstance(around.children[place], _Piece)]
    if badge.words[0].islower():
        return bool(texts) or inner is badge
    return len(texts) > 1


def _mark_after_heading(around: _Node, inner: _Node | _Piece, group: _Group) -> None:
    """A heading that is only a status ("Coming soon") speaks for what follows, up to the next one."""
    at = bisect_left(around.wordy, inner.place)
    level = inner.level if isinstance(inner, _Node) else 0
    for place in around.wordy[at + 1 : at + 1 + (_MAX_RUN if level else 1)]:
        child = around.children[place]
        if isinstance(child, _Node) and level and 0 < child.level <= level:
            return
        _mark(child, group)


def _neighbours(around: _Node, place: int) -> tuple[int, int]:
    """The children a badge speaks for where several items stand side by side, as two places."""
    end = len(around.children)
    later_badge = _next(around.badges, place, end)
    first = around.badges[0] == around.wordy[0]  # each badge stands before its item
    if first:
        heading = _next(around.headed, place, end)
        return place, min(later_badge, _next(around.headed, heading, end))
    if len(around.headed) > 1:
        return _previous(around.headed, place, 0), _next(around.headed, place, end)
    return _previous(around.badges, place, -1) + 1, place


def _next(places: list[int], after: int, default: int) -> int:
    at = bisect_left(places, after + 1)
    return places[at] if at < len(places) else default


def _previous(places: list[int], before: int, default: int) -> int:
    at = bisect_left(places, before)
    return places[at - 1] if at else default


def _mark_run(around: _Node, start: int, end: int, group: _Group) -> None:
    for child in around.children[start : min(end, start + _MAX_RUN)]:
        _mark(child, group)


def _is_one_item(around: _Node, place: int) -> bool:
    """Whether everything beside the badge is one item: its name, and maybe a sentence on it."""
    others = len(around.wordy) - 1
    if around.name.lower() in _WHOLE_ITEMS or (not around.headed and others <= 2):
        return True
    at = bisect_left(around.wordy, place)
    beside = around.wordy[max(at - 1, 0) : at + 2]
    return any(h in beside for h in around.headed) or (around.names["p"] > 0 and others <= 3)


def _widen(node: _Node, group: _Group) -> None:
    """From an item's name to the whole item, so the sentence under a planned name is marked too."""
    for _ in range(_MAX_CLIMB):
        around = node.parent
        tag = node.name.lower()
        if around is None or around.kind != "<" or tag in _WHOLE_ITEMS or tag in _CONTAINERS:
            return
        outside = around.name.lower() in _CONTAINERS
        if node.level and (outside or len(around.headed) > 1):
            _mark_run(around, node.place, _next(around.headed, node.place, len(around.children)), group)
            return
        named = bool(node.level or node.headed) or around.name.lower() in _WHOLE_ITEMS
        others_named = len(around.headed) > (1 if node.level or node.headed else 0)
        if outside or not named or others_named or around.names[node.name] > 1:
            return
        _mark(around, group)
        node = around


def _items(nodes: list[_Node], labels: set[_Piece]) -> list[MarkedItem]:
    """The marked texts, those of one mark together, cut into lines of a fair length."""
    groups: dict[_Group, list[_Piece]] = {}
    for node in nodes:  # from the outside in: a text takes the closest mark around it
        for child in node.children:
            child.group = child.group or node.group
            if isinstance(child, _Piece) and child.group and child not in labels and _is_shown(child):
                groups.setdefault(child.group, []).append(child)
    items: list[MarkedItem] = []
    for group, pieces in groups.items():
        parts: list[str] = []
        at = size = 0
        for piece in sorted(pieces, key=lambda p: p.at):
            if parts and size + len(piece.words) > _MAX_LINE:
                items.append(MarkedItem(at, group.status, tuple(parts)))
                parts, size = [], 0
            at = at if parts else piece.at
            parts.append(piece.words)
            size += len(piece.words)
        items.append(MarkedItem(at, group.status, tuple(parts)))
    return sorted(items, key=lambda item: item.at)


def _is_shown(piece: _Piece) -> bool:
    """Whether a visitor reads the text: words between tags, a name, or a sentence."""
    short = piece.spoken or _is_name_key(piece.key)
    return mostly_words(piece.words, 1 if short else 2 if piece.key is None else MIN_WORDS)


__all__ = [
    "BETA", "LIVE", "MIN_WORDS", "PLANNED", "MarkedItem", "marked_items", "mostly_words", "plain_words",
    "status_of",
]  # fmt: skip
