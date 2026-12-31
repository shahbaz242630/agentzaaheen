"""Model and repository text made safe to keep and show, for the scout and for the brief agents read.

One rule for what nobody sees: characters whose Unicode category is control,
format, surrogate or a line separator go, and the few invisible ones that
Unicode files under letters or marks (variation selectors, fillers). Signs that
join letters stay where they belong to ordinary writing: once between two
letters of a script that joins them (Arabic, Persian, Indic ...), and in emoji.
Every function here changes nothing when it is used a second time.
"""

from __future__ import annotations

import re
from functools import lru_cache
from unicodedata import category, name

_HIDDEN = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
_HIDDEN_NAMES = ("VARIATION SELECTOR", "FILLER", "GRAPHEME JOINER", "VOWEL INHERENT")
_JOINERS = "\u200c\u200d"
_EMOJI_STYLE = "\ufe0f"
_JOINING = range(0x0600, 0x1900)  # Arabic to Mongolian: the scripts whose letters are joined or kept apart
_BREAKS = dict.fromkeys((*range(0x20), *range(0x7F, 0xA0), 0x2028, 0x2029), " ")  # they part words
_BULLETS = re.compile(r"(?:[-*+\u2022]\s+)+")


def visible(text: str) -> str:
    """``text`` without the characters nobody sees (tab and new line stay)."""
    if text.isascii() and text.isprintable():
        return text
    while True:  # taking one out may bring two others together
        kept: list[str] = []
        for at, char in enumerate(text):
            after = text[at + 1 : at + 2]
            if not _hidden(char) or _belongs(char, kept[-1] if kept else "", after):
                kept.append(char)
        cleaned = "".join(kept)
        if cleaned == text:
            return text
        text = cleaned


@lru_cache(maxsize=4096)
def _hidden(char: str) -> bool:
    if char in "\t\n":
        return False
    return category(char) in _HIDDEN or any(part in name(char, "") for part in _HIDDEN_NAMES)


def _belongs(char: str, before: str, after: str) -> bool:
    """Whether an invisible sign is a part of ordinary writing where it stands."""
    if not before:
        return False
    if char == _EMOJI_STYLE:
        return category(before) == "So"
    if char not in _JOINERS or not after:
        return False
    if ord(before) in _JOINING and ord(after) in _JOINING:
        return category(before)[0] in "LM" and category(after)[0] in "LM"
    emoji = category(before) in {"So", "Sk"} or before == _EMOJI_STYLE
    return char == _JOINERS[1] and emoji and category(after) == "So"


def plain_text(value: str, limit: int) -> str:
    """Text made safe to show on one line: nothing invisible, trimmed, capped."""
    cleaned = " ".join(visible(value.translate(_BREAKS)).split())
    return cleaned if len(cleaned) <= limit else visible(cleaned[: limit - 1]).rstrip() + "\u2026"


def listed_thing(value: str, limit: int) -> str:
    """One thing of a list, on one line and without its bullets; empty when nothing is left."""
    words = plain_text(value, max(len(value), 1))
    words = words[found.end() :] if (found := _BULLETS.match(f"{words} ")) else words
    return plain_text(words, limit)


__all__ = ["listed_thing", "plain_text", "visible"]
