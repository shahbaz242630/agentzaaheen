"""The form of a model's step, read as it was meant where nothing is lost by it (2 Jan 2027).

A run of the Code Reviewer ended with nothing though it had written its review: refused once for its
blocks, once for ``sources: github.read`` and once for a first finding that was only a heading. So:

- code quoted in fences inside an answer does not end it, and several ``answer`` blocks with a finding each
  are one answer (:func:`blocks`, :func:`joined`);
- a finding with a title and no text is a heading: its title goes on top of the next finding
  (:func:`with_headings`);
- a sources line that names only tools the run read, which have no link, is ``none`` (:func:`named_tools`);
- a line with only the word "block", and a rule at either end, go (:func:`tidy`).

No claim is ever changed or left out here. What could be two versions of one answer, a call beside an answer
or a source that was not read is still sent back.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from agentzaaheen.core.runner.number_sources import place

_FENCE = re.compile(r"```(?:[ \t]*([A-Za-z][\w+#-]{0,14})(?:[ \t]+block)?[ \t]*(?=\n|\Z))?")
_STEPS = ("tool", "answer")
_FIELD = re.compile(
    r"^[ \t]*(title|kind|severity|sources|board|declined)[ \t]*[:=][ \t]*(.*?)[ \t]*$", re.IGNORECASE
)
_RULE = re.compile(r"[ \t]*-{3,}[ \t]*")
_STRAY = re.compile(r"^block[ \t]*(?:\n|\Z)", re.MULTILINE)
_ENDS = re.compile(r"\A(?:\s*^-{3,}[ \t]*$)+|(?:^-{3,}[ \t]*$\s*)+\Z", re.MULTILINE)
_MORE = re.compile(r"\s*\S")
_NOTHING = frozenset({"", "none", "n/a", "na"})
_AROUND = " \t\n.,;:()[]`'\"*_-"
_TOKEN = re.compile(r"[^\s,;()\[\]`'\"]+")
# Words that say where in a tool's answer something stood, and claim no other source.
_PLAIN = frozenset(
    {"a", "and", "from", "in", "list", "none", "of", "open", "pr", "project", "prs", "pull", "read"}
    | {"request", "requests", "run", "the", "this", "tool", "tools"}
)
_WEB = ("web.search", "web.read")  # their sources are the links of the pages
_CODE = re.compile(r"```.*?```|`[^`\n]+`", re.DOTALL)
_INDEX = re.compile(r"(?<=[\w)\]])\[(?=\d{1,3}\])")
_HELD = "\ue000"  # stands for the "[" of an index while source numbers are read

SOURCES_WORDS = "Its sources line held words, not links, so it was left out."


def blocks(text: str) -> list[tuple[str, str]]:
    """Each finished ``tool`` or ``answer`` block: its kind and what it holds, quoted code included."""
    fences = list(_FENCE.finditer(text))
    bare_after = _bare_runs(fences)
    found: list[tuple[str, str]] = []
    n = 0
    while n < len(fences):
        kind = (fences[n][1] or "").lower()
        n += 1
        if kind not in _STEPS or text[fences[n - 1].end() : fences[n - 1].end() + 1] != "\n":
            continue
        end = n if kind == "tool" else _end(fences, n, bare_after)
        if end >= len(fences):
            break
        found.append((kind, text[fences[n - 1].end() + 1 : fences[end].start()]))
        # A fence that ends this block may begin the next one: "```tool" with lines after it.
        begins = (fences[end][1] or "").lower() in _STEPS and _MORE.match(text, fences[end].end())
        n = end if begins else end + 1
    return found


def _end(fences: Sequence[re.Match[str]], first: int, bare_after: Sequence[int]) -> int:
    """The fence that ends an answer, past the code quoted in it; ``len(fences)`` when none does."""
    quoted = False
    for n in range(first, len(fences)):
        word = (fences[n][1] or "").lower()
        if word in _STEPS:
            return n
        if quoted:
            quoted = bool(word)
        elif word or (bare_after[n] % 2 == 0 and bare_after[n] > 0):
            quoted = True  # code begins: it has a language, or this fence and the next are a pair
        else:
            return n
    return len(fences)


def _bare_runs(fences: Sequence[re.Match[str]]) -> list[int]:
    """For each fence, how many fences with no word follow it in a row."""
    runs = [0] * len(fences)
    for n in range(len(fences) - 2, -1, -1):
        runs[n] = 0 if fences[n + 1][1] else runs[n + 1] + 1
    return runs


def _fields(part: str) -> dict[str, str]:
    """The finding's own lines (``title:``, ``kind:``, ...), the first of each."""
    found: dict[str, str] = {}
    for line in part.splitlines():
        field = _FIELD.match(line)
        if field is not None:
            found.setdefault(field[1].lower(), field[2])
    return found


def joined(found: Sequence[tuple[str, str]]) -> tuple[str, str] | None:
    """The one step ``found`` holds, or none: several answers are one when each has a title of its own."""
    if len(found) < 2:
        return found[0] if found else None
    titles = [_fields(body).get("title", "").lower() for _, body in found]
    declines = any("declined" in _fields(body) for _, body in found)
    if declines or any(kind != "answer" for kind, _ in found) or len({*titles, ""}) != len(titles) + 1:
        return None
    return "answer", "\n---\n".join(body.strip("\n") for _, body in found)


def _only_heading(part: str) -> bool:
    lines = [line for line in part.splitlines() if line.strip() and not _RULE.fullmatch(line)]
    return bool(lines) and all(_FIELD.match(line) for line in lines) and bool(_fields(part).get("title"))


def with_headings(parts: Sequence[str]) -> list[str]:
    """The findings of an answer, each title that stands with no text put on top of the next finding.

    The last one's goes under the finding before it. Its board note goes along when that one has none.
    """
    heads = [_only_heading(part) for part in parts]
    if all(heads) or not any(heads):
        return list(parts)
    kept: list[str] = []
    waiting: list[str] = []
    note = ""
    for part, head in zip(parts, heads, strict=True):
        fields = _fields(part)
        if head:
            waiting.append(fields["title"])
            note = note or fields.get("board", "")
            continue
        lines = part.strip("\n").split("\n")
        text = next((n for n, line in enumerate(lines) if line.strip() and not _FIELD.match(line)), 0)
        kept.append("\n".join((*lines[:text], *waiting, *lines[text:])))
        waiting = []
    kept[-1] = "\n".join((kept[-1], *waiting))
    if note and not any("board" in _fields(part) for part in kept):
        kept[0] += f"\nboard: {note}"
    return kept


def no_sources(listed: str) -> bool:
    """Whether a sources line says that there are none."""
    return listed.strip(_AROUND).lower() in _NOTHING


def named_tools(listed: str, read: Sequence[str], seen: str) -> bool:
    """Whether a sources line names only tools the run read, and where in their answers (``seen``).

    Never for the web tools: their sources are links, so the line is sent back for them.
    """
    names = {name.lower() for name in read}
    names |= {place(name) for name in read if not name.startswith("mcp.")}
    tokens = [token.strip(_AROUND) for token in _TOKEN.findall(listed.lower())]
    if not names.intersection(tokens) or {*_WEB, "web"}.intersection(tokens):
        return False
    shown = seen.lower()
    return all(
        token in names
        or token in _PLAIN
        or token.lstrip("#").isdigit()
        or not token
        or ("/" in token and token in shown and f"//{token}" not in shown)
        for token in dict.fromkeys(tokens)
    )


def tidy(text: str) -> str:
    """``text`` without a line that is only the word "block" and without rules at its ends."""
    return _ENDS.sub("", _STRAY.sub("", text)).strip()


def hold_code(text: str) -> tuple[str, Callable[[str], str]]:
    """``text`` with the indexes in quoted code (``rows[1]``) hidden from source numbers, and the way back."""
    hidden = _CODE.sub(lambda m: _INDEX.sub(_HELD, m[0]), text.replace(_HELD, ""))
    return hidden, lambda said: said.replace(_HELD, "[")


__all__ = [
    "SOURCES_WORDS",
    "blocks",
    "hold_code",
    "joined",
    "named_tools",
    "no_sources",
    "tidy",
    "with_headings",
]
