"""Whether a sentence says that a planned thing already works.

A project plans "Guest Follow-up"; the model writes "it handles invoices, guest
follow-ups and more". Agents that read that would promise it to customers. Code
knows the planned names, so it can tell, whatever the project:

- :func:`names_it`: does the text name the thing? Case, plurals, hyphens and
  "followup" for "follow-up" make no difference. A name of three words or more
  is also found in another order ("follows up your guests"). A name of one word
  ("Calendar") is too little to go by: it counts only when it stands alone.
- :func:`says_it_works`: does the text name it *without* saying that it is
  planned? "Guest follow-up is coming" is fine; "it handles guest follow-ups, and
  can eventually manage calls" is not: "eventually" speaks of the calls.

These are word rules, not understanding. A planned thing said in quite other
words is not found, and an unusual sentence can be read wrongly. The texts are
short and every loop here is bounded by them, whatever they hold.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence

_TOKEN = re.compile(r"\w+(?:['\u2019]\w+)*|&|[,;:()\u2013\u2014]|[.!?]+(?=\s|$)")
_WORD = re.compile(r"\w")
_ARTICLES = frozenset({"a", "an", "the"})
_LEAST_ANY_ORDER = 3  # words a name needs to be looked for in another order
_EXTRA_WORDS = 2  # that may stand between them ("follows up all your guests")

_LATER = frozenset(
    {
        "soon",
        "coming",
        "later",
        "eventually",
        "upcoming",
        "forthcoming",
        "planned",
        "roadmap",
        "future",
        "yet",
    }
)
_WISHES = frozenset({"plan", "plans", "aim", "aims", "intend", "intends", "hope", "hopes", "going"})  # + "to"
_NOT = frozenset({"not", "no", "without", "cannot", "never"})
_NOT_REACH = 4  # words before the name in which a "not" speaks of it
_ONLY_PARTLY = frozenset({"basic", "simple", "manual", "limited"})  # a first version that works
_STOPS = frozenset({";", "but", "while", "whereas", "today", "now", "already", "currently"})
# What may follow a "later" word that ends its clause: "are coming later this year", "will arrive in spring".
_CLOSING = _LATER | frozenset(
    {
        "a", "an", "the", "is", "are", "be", "as", "for", "in", "on", "our", "this", "next", "early", "late",
        "arrive", "come", "follow", "launch", "launched", "added", "available", "released", "ship", "year",
        "month", "quarter", "week", "release", "version", "spring", "summer", "autumn", "winter",
    }
)  # fmt: skip


def names_it(name: str, text: str) -> bool:
    """Whether ``text`` names the thing; a name of one word only when it stands alone, before any colon."""
    words = _name_words(name)
    if len(words) == 1:
        return _name_words(re.split(r"[:\u2013\u2014]", text, maxsplit=1)[0]) == words
    return bool(words) and next(iter(_mentions(_tokens(text), words)), None) is not None


def says_it_works(name: str, text: str, *, will_is_later: bool = True) -> bool:
    """Whether ``text`` names the thing (two words or more) and does not say there that it is planned.

    ``will_is_later``: "it will answer calls" speaks of the future. Not so in a role's reason, where
    "will" tells what the agent does.
    """
    words = _name_words(name)
    if len(words) < 2:
        return False
    tokens = _tokens(text)
    return any(not _said_later(tokens, at, end, will_is_later) for at, end in _mentions(tokens, words))


def name_key(name: str) -> str:
    """The same text for names that differ only in case, plural, spaces and hyphens; empty for no name."""
    return "".join(_name_words(name))


def _tokens(text: str) -> list[str]:
    said = re.sub(r"['\u2019]s\b", "", text.casefold())
    return ["and" if t == "&" else t for t in _TOKEN.findall(said)]


def _name_words(name: str) -> list[str]:
    """The name's words in their plain form, without a leading article and without its own "coming soon"."""
    words = [t for t in _tokens(name) if _WORD.match(t)]
    while words and words[0] in _ARTICLES:
        words.pop(0)
    while words and words[-1] in _LATER:
        words.pop()
    return [_singular(w) for w in words]


def _singular(word: str) -> str:
    """A word without its plural ending. Rough, but the same for both sides of a comparison."""
    if len(word) > 2 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    if word.endswith("ie"):
        return word[:-2] + "y"
    return word[:-1] if word.endswith(("xe", "che", "she", "sse")) else word


def _root(word: str) -> str:
    """The singular without "-ing" or "-ed": only for names of several words, where the rest must fit too."""
    word = _singular(word)
    for ending in ("ing", "ed"):
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            return word[: -len(ending)]
    return word


def _mentions(tokens: Sequence[str], words: Sequence[str]) -> list[tuple[int, int]]:
    """Where the name stands in the text: first and one past the last token."""
    wanted = "".join(words)
    found: list[tuple[int, int]] = []
    for at in range(len(tokens)):
        said = ""
        for end in range(at, len(tokens)):
            if not _WORD.match(tokens[end]):
                break
            said += _singular(tokens[end])
            if said == wanted:
                found.append((at, end + 1))
            if not wanted.startswith(said):
                break
    if not found and len(words) >= _LEAST_ANY_ORDER:
        found = _in_any_order(tokens, Counter(_root(w) for w in words))
    return found


def _in_any_order(tokens: Sequence[str], wanted: Counter[str]) -> list[tuple[int, int]]:
    roots = [_root(t) if _WORD.match(t) else t for t in tokens]
    if wanted - Counter(roots):
        return []
    size = wanted.total() + _EXTRA_WORDS
    for at, root in enumerate(roots):
        if root not in wanted:
            continue
        near = roots[at : at + size]
        clause = near[: next((n for n, t in enumerate(near) if not _WORD.match(t)), len(near))]
        if not wanted - Counter(clause):
            return [(at, at + len(clause))]
    return []


def _said_later(tokens: Sequence[str], at: int, end: int, will: bool) -> bool:
    before = _since_stop(tokens[:at])
    if before and before[-1] in _ONLY_PARTLY:
        return True
    near = before[-_NOT_REACH:]
    if any(_is_not(t) and near[n + 1 : n + 2] != ["only"] for n, t in enumerate(near)):
        return True
    if any(_is_later(before, n, will) for n in range(len(before))):
        return True
    after = _until_stop(tokens[end:])
    return any(_is_later(after, n, will) and _speaks_back(after, n) for n in range(len(after)))


def _since_stop(tokens: Sequence[str]) -> list[str]:
    last = next((n for n in range(len(tokens) - 1, -1, -1) if _stops(tokens[n])), -1)
    return list(tokens[last + 1 :])


def _until_stop(tokens: Sequence[str]) -> list[str]:
    return list(tokens[: next((n for n, t in enumerate(tokens) if _stops(t) or t == "with"), len(tokens))])


def _stops(token: str) -> bool:
    return token in _STOPS or token[0] in ".!?"


def _is_not(token: str) -> bool:
    return token in _NOT or token.endswith(("n't", "n\u2019t"))


def _is_later(tokens: Sequence[str], n: int, will: bool) -> bool:
    """Whether the word at ``n`` says "not there yet", and not something else ("as soon as", "coming in")."""
    word = tokens[n]
    before = tokens[n - 1] if n else ""
    after = tokens[n + 1] if n + 1 < len(tokens) else ""
    if word == "will":
        return will
    if word in _WISHES:
        return after == "to"
    if word == "yet":
        return not after or not _WORD.match(after) or _is_not(before)
    if word == "coming":
        return (
            before in {"is", "are"}
            or not _WORD.match(after or ",")
            or after in _CLOSING - {"in", "on", "for"}
        )
    other = (word == "soon" and before == "as") or (word == "future" and after == "proof")
    return word in _LATER and not other


def _speaks_back(after: Sequence[str], n: int) -> bool:
    """Whether the "later" word at ``n`` speaks of what stands before it, not only of what comes next."""
    between = after[:n]
    if between[:1] == [","] and between[1:2] and between[1] in {"which", "that", "both"}:
        return True
    if not any(t in {"and", "or"} or not _WORD.match(t) for t in between):
        return True
    rest = after[n + 1 :]
    clause = rest[: next((k for k, t in enumerate(rest) if not _WORD.match(t)), len(rest))]
    return all(t in _CLOSING or t.isdigit() or t == "to" for t in clause)


__all__ = ["name_key", "names_it", "says_it_works"]
