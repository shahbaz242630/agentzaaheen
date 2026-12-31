"""Whether a sentence speaks of a planned thing by its name.

A project plans "Guest Follow-up"; the model writes "it handles invoices, guest
follow-ups and more". Agents that read that would promise it to customers.
:meth:`PlannedName.said_in` compares the words of the *whole* name; case,
plurals, hyphens and "followup" for "follow-up" make no difference. It says

- **works** when the name stands there and nothing beside it says that it is
  still to come, or is not there;
- **hedged** when something does;
- **maybe** when only the words are there, in another order ("follows up your
  guests");
- **no** otherwise. A name of one word ("Calendar") is too little to go by: it
  counts only when it is the whole text, or stands alone before a colon.

"Works" is what a claim is taken out for, so it needs the name itself; the others
only mark it for a person. The few English words here can only turn "works"
into "hedged". Texts and names are short, and every loop is bounded by them.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from functools import lru_cache
from itertools import takewhile
from typing import Literal

Said = Literal["works", "hedged", "maybe", "no"]

# Chinese, Japanese, Thai, Lao, Khmer and Burmese put no space between words.
UNSPACED = re.compile(r"[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")
_TOKEN = re.compile(r"\w+(?:['\u2019]\w+)*|&|[,;:()\u2013\u2014\u3001\u3002]|[.!?]+(?=\s|$)")
_WORD = re.compile(r"\w")
_ARTICLES = frozenset({"a", "an", "the"})
_LEAST_ANY_ORDER = 3  # words a name needs to be looked for in another order
_EXTRA_WORDS = 2  # that may stand between them ("follows up all your guests")
_LEAST_UNSPACED = 4  # characters of a name in a script without spaces
_LEAST_LETTERS = 3  # of a telling word
_SAY_LITTLE = frozenset(
    {"the", "and", "you", "your", "for", "from", "with", "its", "are", "can", "all", "any", "each", "every",
     "that", "this", "what", "when", "who", "how", "has", "have", "will", "not", "one", "into", "their",
     "they", "them", "our", "out", "own", "other", "more", "even", "while", "planned"}
)  # fmt: skip
_COLONS = frozenset({":", "\u2013", "\u2014"})
_ENDS_PIECE = frozenset({"and", "or", "but", "with", "while"})
_TO_COME = frozenset(
    {"soon", "coming", "later", "planned", "upcoming", "roadmap", "eventually", "future", "yet",
     "not", "no", "without", "cannot", "basic", "simple", "limited"}
)  # fmt: skip


class PlannedName:
    """A planned thing's name, read once and compared with many texts."""

    def __init__(self, name: str) -> None:
        tokens = [t for t in _tokens(name) if _WORD.match(t)]
        while tokens and tokens[0] in _ARTICLES:
            tokens.pop(0)
        self.name = name
        self.words = tuple(_singular(t) for t in tokens)
        self.key = "".join(self.words)  # the same for names that differ only in spelling
        self._roots = Counter(_root(t) for t in tokens)
        self._unspaced = len(UNSPACED.findall(self.key)) >= _LEAST_UNSPACED

    def said_in(self, text: str) -> Said:
        """Whether the text speaks of the thing."""
        tokens = _tokens(text)
        if not self.key:
            return "no"
        if self._unspaced and self.key in "".join(map(_singular, tokens)):
            return "works"
        if len(self.words) == 1:
            head = [_singular(t) for t in takewhile(lambda t: t not in _COLONS, tokens) if _WORD.match(t)]
            return "works" if head == list(self.words) else "no"
        spans = self._spans(tokens)
        if any(not _to_come(tokens, at, end) for at, end in spans):
            return "works"
        if spans:
            return "hedged"
        return "maybe" if self.words_in(tokens) else "no"

    def words_in(self, tokens: Sequence[str] | str) -> bool:
        """Whether all its words stand near each other in one clause, in any order (three words or more)."""
        if isinstance(tokens, str):
            tokens = _tokens(tokens)
        if len(self.words) < _LEAST_ANY_ORDER:
            return False
        roots = [_root(t) if _WORD.match(t) else "" for t in tokens]
        if self._roots - Counter(roots):
            return False
        size = self._roots.total() + _EXTRA_WORDS
        for at, root in enumerate(roots):
            if root in self._roots:
                near = roots[at : at + size]
                clause = near[: near.index("")] if "" in near else near
                if not self._roots - Counter(clause):
                    return True
        return False

    def _spans(self, tokens: Sequence[str]) -> list[tuple[int, int]]:
        """Where the name stands: first and one past the last token."""
        found: list[tuple[int, int]] = []
        for at in range(len(tokens)):
            said = ""
            for end in range(at, len(tokens)):
                said += _singular(tokens[end]) if _WORD.match(tokens[end]) else "\0"
                if said == self.key:
                    found.append((at, end + 1))
                if not self.key.startswith(said):
                    break
        return found


@lru_cache(maxsize=256)  # one text is compared with every planned name
def _tokens(text: str) -> tuple[str, ...]:
    said = re.sub(r"['\u2019]s\b", "", text.casefold())
    return tuple("and" if t == "&" else t for t in _TOKEN.findall(said))


def pieces(text: str) -> list[frozenset[str]]:
    """The telling words of each clause, in their plain form ("answers your calls": answer, call)."""
    found: list[set[str]] = [set()]
    for token in _tokens(text):
        if _ends_piece(token):
            found.append(set())
        elif len(token) >= _LEAST_LETTERS and token not in _SAY_LITTLE:
            found[-1].add(_root(token))
    return [frozenset(p) for p in found if p]


def _singular(word: str) -> str:
    """A word without its plural ending. Rough, but the same for both sides of a comparison."""
    if len(word) > 2 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    if word.endswith("ie"):
        return word[:-2] + "y"
    return word[:-1] if word.endswith(("xe", "che", "she", "sse")) else word


def _root(word: str) -> str:
    """The singular without "-ing" or "-ed"."""
    word = _singular(word)
    for ending in ("ing", "ed"):
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            return word[: -len(ending)]
    return word


def _to_come(tokens: Sequence[str], at: int, end: int) -> bool:
    """Whether the words right around the name, up to the next comma or "and", say it is not there yet."""
    while at > 0 and not _ends_piece(tokens[at - 1]):
        at -= 1
    while end < len(tokens) and not _ends_piece(tokens[end]):
        end += 1
    return any(t in _TO_COME or t.endswith(("n't", "n\u2019t")) for t in tokens[at:end])


def _ends_piece(token: str) -> bool:
    return token in _ENDS_PIECE or not _WORD.match(token)


__all__ = ["UNSPACED", "PlannedName", "Said", "pieces"]
