"""Whether a text may speak of a planned thing.

A project plans "Guest Follow-up"; the model writes "it handles invoices, guest
follow-ups and more". Agents that read that would promise it to customers.
:meth:`PlannedThing.overlaps` finds such a text, on purpose too often rather
than too seldom: an overlap removes nothing. It only puts the claim among the
things that are "not clear if they work yet", for the owner to settle. A text
overlaps when it holds

- every telling word of the thing's name, in any order ("follows up your
  guests"); for a name of one word that one word is enough;
- or two telling words of the thing's whole line, its description included:
  "answers calls", where the planned "Phone desk" says "Calls answered,
  messages taken".

Words are compared by their beginnings and small letters, never by meaning, so
this needs no list of languages. In scripts that put no space between words the
name itself, or a run of characters of the line, is looked for.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from functools import lru_cache

# Chinese, Japanese, Thai, Lao, Khmer and Burmese put no space between words.
UNSPACED = re.compile(r"[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")
# With Korean, whose words carry their endings: a name is looked for inside them too.
_JOINED = re.compile(
    r"[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\uac00-\ud7af]+"
)
_TOKEN = re.compile(r"[^\W_]+")
_LEAST_NAME = 2  # characters of a name in such a script
_RUN = 6  # characters of a line in such a script that a text must hold in a row
_LEAST_LETTERS = 4  # of a telling word of a description
_INSIDE = 5  # letters a word needs to be found inside a longer one ("Kalender", "Kalenderansicht")
_WRITTEN_AS_ONE = 8  # letters of a name of several words, looked for without its spaces
_SHARED = 2  # telling words of a description
_SAY_LITTLE = frozenset(
    {"a", "an", "the", "and", "or", "of", "to", "in", "on", "at", "by", "it", "is", "are", "be", "as", "we",
     "you", "your", "for", "from", "with", "its", "can", "all", "any", "each", "every", "that", "this",
     "what", "when", "while", "who", "how", "has", "have", "will", "not", "into", "their", "they", "them",
     "our", "own", "other", "more", "even", "than", "then", "there", "here", "where", "which", "coming",
     "soon", "planned", "later"}
)  # fmt: skip
# Words that say people do without something, in the few words before it.
_LACKING = frozenset(
    {"without", "no", "not", "never", "lack", "lacks", "lacking", "miss", "missing", "nobody"}
)
_REACH = 4
# Words that say "not there yet": enough to doubt a claim, never to decide.
_TO_COME = re.compile(
    r"\b(?:not yet|yet to|soon|eventually|in the future|on (?:its|the) way|coming later|(?:is|are) coming"
    r"|(?:is|are) (?:only )?planned|will be (?:added|available|released))\b",
    re.IGNORECASE,
)


class PlannedThing:
    """A planned thing's name and the line that tells of it, read once and compared with many texts."""

    def __init__(self, name: str, line: str = "") -> None:
        words = [_root(t) for t in _tokens(name)]
        self.name = name
        self.line = line
        self.key = "".join(w for w in words if w not in _SAY_LITTLE) or "".join(words)
        self._name = frozenset(w for w in words if w not in _SAY_LITTLE) or frozenset(words)
        self._line = telling(line)
        self._joined = "".join(_JOINED.findall(name))
        self._runs = _runs(line)
        self.one_word = len(self._name) == 1  # "Search", "API": an everyday word, or a script without spaces

    def named_in(self, text: str) -> bool:
        """Whether the text holds every telling word of the name."""
        said = _said(text)
        if len(self._joined) >= _LEAST_NAME and self._joined in said.joined:
            return True
        if not self.one_word and len(self.key) >= _WRITTEN_AS_ONE and self.key in said.as_one:
            return True  # "followup" for "follow-up"
        return bool(self._name) and all(said.holds(word) for word in self._name)

    def told_in(self, text: str, ordinary: Collection[str] = ()) -> bool:
        """Whether the text shares two telling words, or a run of characters, with the thing's line.

        ``ordinary``: words that say nothing in this project.
        """
        if not self._runs.isdisjoint(_runs(text)):
            return True
        words = frozenset(w for w in telling(text) if w not in ordinary and _held(w, self._line))
        return len(words) >= _SHARED and sum(_held(of, words) for of in self._line) >= _SHARED

    def overlaps(self, text: str, ordinary: Collection[str] = ()) -> bool:
        """Whether the text may speak of the thing, by its name or its description."""
        return self.named_in(text) or self.told_in(text, ordinary)

    def lacking_in(self, text: str) -> bool:
        """Whether the text names the thing as something people do without ("cafes with no phone desk")."""
        tokens = _tokens(text)
        first = next((n for n, t in enumerate(tokens) if _held(_root(t), self._name)), len(tokens))
        return not _LACKING.isdisjoint(tokens[max(first - _REACH, 0) : first])


@dataclass(frozen=True)
class _Said:
    """A text's words, read once for all the planned things it is compared with."""

    words: frozenset[str]
    long: tuple[str, ...]  # those that may stand inside a longer one
    as_one: str
    apart: str
    joined: str

    def holds(self, word: str) -> bool:
        """Whether one of the words is this one, or holds it, or stands inside it."""
        if word in self.words:
            return True
        return len(word) >= _INSIDE and (word in self.apart or any(w in word for w in self.long))


@lru_cache(maxsize=256)
def _said(text: str) -> _Said:
    words = [_root(t) for t in _tokens(text)]
    long = tuple({w for w in words if len(w) >= _INSIDE})
    joined = "".join(_JOINED.findall(text))
    return _Said(frozenset(words), long, "".join(words), " ".join(words), joined)


def says_to_come(text: str) -> bool:
    """Whether the text itself says that something is not there yet (in English; elsewhere never)."""
    return _TO_COME.search(text) is not None


@lru_cache(maxsize=256)  # one text is compared with every planned thing
def telling(text: str) -> frozenset[str]:
    """The words of a text that say something, by their roots."""
    words = (t for t in _tokens(text) if len(t) >= _LEAST_LETTERS and t not in _SAY_LITTLE)
    return frozenset(_root(t) for t in words)


@lru_cache(maxsize=256)
def _tokens(text: str) -> tuple[str, ...]:
    return tuple(_TOKEN.findall(re.sub(r"['\u2019]s\b", "", text.casefold())))


@lru_cache(maxsize=256)
def _runs(text: str) -> frozenset[str]:
    return frozenset(
        run[at : at + _RUN] for run in _JOINED.findall(text) for at in range(len(run) - _RUN + 1)
    )


def _root(word: str) -> str:
    """A word without a plural, "-ing" or "-ed". Rough, but the same for both sides of a comparison."""
    if len(word) > 2 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    if word.endswith("ie"):
        word = word[:-2] + "y"
    for ending in ("ing", "ed"):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[: -len(ending)]
    return word[:-1] if len(word) > 3 and word.endswith("e") else word


def _held(word: str, words: frozenset[str]) -> bool:
    """Whether the word is one of these, or one stands inside the other."""
    if word in words:
        return True
    return any((len(word) >= _INSIDE and word in of) or (len(of) >= _INSIDE and of in word) for of in words)


__all__ = ["UNSPACED", "PlannedThing", "says_to_come", "telling"]
