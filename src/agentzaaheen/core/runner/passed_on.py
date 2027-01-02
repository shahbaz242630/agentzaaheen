"""How a run passes on what the team found: never an unproven finding as fact, and always with its finder.

Trial of 2 Jan 2027, three whole jobs, not one accepted: a summary wrote "All monitored services are
operational" under "Working" and lower down called the same finding unconfirmed; no line said who found it;
and loose lists of tool names stood in the text. ``findings.read`` tells the run all of this, and the small
model does not keep to it. Code knows each finding it was shown, so it compares (:func:`faults`), names the
exact lines once (:func:`ask`), and notes an unproven one that stays (:func:`notes`).

- Only for a run that read nothing but the team's findings and the project's documents: with a data tool of
  its own, the same words may be its own reading.
- A sentence is taken for a finding's when at least two of its words, and half of them, stand in it. So a free
  rewording is missed, which costs nothing; nothing in the text is ever changed for such a likeness.
- A summary of findings is no proof and no finder: one that rests on ``findings.read`` alone is passed over.
- :func:`tidy` takes out only what claims nothing: an empty bullet, and bare names of tools or agents that no
  sentence or heading gives a meaning.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import islice

FINDINGS = "findings.read"
_SECOND_HAND = frozenset({FINDINGS, "folder.search"})
MAX_NAMED = 5  # lines named of each fault
MAX_QUOTE = 90  # characters of a line named
MAX_SENTENCES = 400  # of one answer that are compared
_ALIKE = 0.5  # the part of a sentence's words that must stand in the finding
_CLOSE = 0.8  # of the likest finding's shared words: as good a match as that one

_HEAD = re.compile(
    r"^- (\d{4}-\d{2}-\d{2})[^|\n]{0,60}\| ([^|\n]{1,80}) \| \w+ (P[123]) \| [^|\n]{1,40} \| "
    r"(UNCONFIRMED: )?(.*)$"
)
_ROLE_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_TOOL_ID = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+")
_WORD = re.compile(r"[a-z]{2,}|\d+(?:[.,]\d+)*")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_BULLET = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)])(?=\s|$)")
_DATED = re.compile(r"\(?\b\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2})?(?: UTC)?\)?")
_LABEL = re.compile(r"^[\s*_#•-]{0,12}([A-Za-z][\w &/'-]{0,40}):[*_]{0,2}\s+\S")
_HEDGED = re.compile(
    r"\bun(?:confirmed|proven|verified|supported|checked|known|clear)\b"
    r"|(?:\b(?:not|never|cannot be)|n['\u2019]t)\s+(?:\w+\s+){0,2}"
    r"(?:confirmed|proven|verified|checked|known|sure|certain)\b"
    r"|\b(?:rests?|rested|based) on nothing\b|\b(?:read|checked|opened) nothing\b"
    r"|\b(?:no|without|lacks?)\s+(?:\w+\s+)?(?:evidence|proof|sources?|support)\b|\bwhether\b",
    re.IGNORECASE,
)
# "Ask monitoring to look again": something to do, not something found.
_TO_DO = re.compile(
    r"\W*(?:please\s+)?(?:ask|confirm|check|verify|re-?check|re-?run|fix|decide|approve|merge)\b", re.I
)
_DECIDES = re.compile(r"\b(?:decisions?|decide|recommend\w*|next steps?|actions?|to[- ]do)\b", re.IGNORECASE)
_WORKING = re.compile(r"\bworking\b", re.IGNORECASE)
_SECTION = re.compile(r"\b(?:working|broken|news|risks?)\b", re.IGNORECASE)
_SERIOUS = re.compile(r"\b(?:security|critical|serious|urgent|severe|leak\w*|must)\b", re.IGNORECASE)
_FACTS = re.compile(r"\(facts,", re.IGNORECASE)
_SOURCES = re.compile(r"^[\s*_#•-]{0,12}sources?[*_]{0,2}:?[*_]{0,2}(.*)$", re.IGNORECASE)
# A sentence with one of these may be what gives the names after it a meaning.
_MEANS = re.compile(
    r"\b(?:agents?|roles?|tools?|team|members?|sources?|by|from"
    r"|nobody|no one|nothing|none|these|those|following)\b",
    re.IGNORECASE,
)
# "up", "healthy" and "operational" say the same of a service.
_FINE = frozenset(["operational", "up", "healthy", "online", "running"])
_PLAIN_WORDS = """
about after again agent all also an and answer any are as at be been before but by can checked
could daily date day do does finding for found from had has have in into is it its may must no
none not nothing now of on only or our out over report rest review run said say should so status
still summary team than that the their then there these they this to today tool used was we were
when which will with would yesterday you your
"""
_PLAIN = frozenset(_PLAIN_WORDS.split())  # they name no subject


@dataclass(frozen=True)
class Shown:
    """One finding as ``findings.read`` showed it: its words are an agent's, and never repeated to a run."""

    day: str
    role: str  # "" when no agent found it
    severity: str
    proven: bool
    outside: bool  # it rests on web pages alone
    words: frozenset[str]

    @property
    def finder(self) -> str:
        """How a line names it, in brackets."""
        return f"({self.role}, {self.day})"


@dataclass(frozen=True)
class Passed:
    """One sentence of the answer that passes on ``finding``."""

    text: str
    finding: Shown
    working: bool = False  # it stands under "Working"


@dataclass(frozen=True)
class Faults:
    """The sentences that tell an unproven finding as fact, and those that do not say who found it."""

    unproven: tuple[Passed, ...] = ()
    unnamed: tuple[Passed, ...] = ()


def _words(text: str) -> frozenset[str]:
    plain = (w.removesuffix("s") if len(w) > 3 else w for w in _WORD.findall(_DATED.sub(" ", text.lower())))
    return frozenset("fine" if w in _FINE else w for w in plain if w not in _PLAIN)


def shown_findings(said: str) -> tuple[Shown, ...]:
    """The findings in ``said`` (what ``findings.read`` answered), each once, without other summaries."""
    lines = said.splitlines()
    found: dict[Shown, None] = {}
    for n, line in enumerate(lines):
        head = _HEAD.match(line)
        if head is None:
            continue
        rests, body = (part.strip() for part in (*lines[n + 1 : n + 3], "", "")[:2])
        tools, _, pages = rests.removeprefix("rests on:").partition("; pages:")
        names = {t.strip() for t in tools.split(",")}
        if names <= _SECOND_HAND and not pages:
            continue
        day, role, severity, unproven, title = head.groups()
        one = Shown(
            day=day,
            role=role if _ROLE_ID.fullmatch(role) else "",
            severity=severity,
            # That an agent declined its task is known from the finding itself.
            proven=not unproven or title.startswith("Declined:"),
            outside=bool(pages) and all(t == "no tool" or t.startswith("web.") for t in names),
            words=_words(f"{title} {'' if body.startswith('- ') else body}"),
        )
        found[one] = None
    return tuple(found)


def _naming(roles: Iterable[str]) -> dict[str, re.Pattern[str]]:
    """How each role may be named: its id, its words, or its first word and "agent"."""
    known: dict[str, re.Pattern[str]] = {}
    for role in roles:
        parts = role.split("-")
        whole = r"[\s_-]{1,3}(?:(?:&|and)\s{1,3})?".join(map(re.escape, parts))
        known[role] = re.compile(rf"\b(?:{whole}|{re.escape(parts[0])} agent)", re.IGNORECASE)
    return known


def _is_heading(line: str) -> bool:
    plain = line.strip()
    if plain.startswith("#") or plain.rstrip("*_ ").endswith(":"):
        return True
    short = len(plain.split()) <= 3 and plain[-1] not in ".!?)" and not re.search(r"\d", plain)
    return short and not _BULLET.match(line)


def _sentences(body: str) -> Iterator[tuple[str, str, str, str]]:
    """(the sentence, it with its neighbours, its whole line, the heading or label it stands under)."""
    heading, label = "", ""  # a label ("Unconfirmed: ...") holds to the next empty line, a heading longer
    for line in body.splitlines():
        if not line.strip():
            label = ""
            continue
        if _is_heading(line):
            heading, label = line, ""
            continue
        found = _LABEL.match(line)
        own = found[1] if found and any(w.search(found[1]) for w in (_SECTION, _HEDGED, _DECIDES)) else ""
        if own and not _BULLET.match(line):
            label = own
        parts = _SENTENCE.split(line)
        for n, part in enumerate(parts):
            yield part, " ".join(parts[max(0, n - 1) : n + 2]), line, own or label or heading


def _alike(text: str, findings: Sequence[Shown]) -> tuple[list[Shown], list[Shown]]:
    """(the findings ``text`` most likely passes on, all it may pass on), the likest first."""
    words = _words(text)
    scored = [(len(words & one.words), one) for one in findings]
    may = sorted(
        ((n, one) for n, one in scored if n >= 2 and n >= _ALIKE * len(words)), key=lambda pair: -pair[0]
    )
    return [one for n, one in may if n >= _CLOSE * may[0][0]], [one for _, one in may]


def faults(answers: Iterable[tuple[str, str]], read: Collection[str], shown: Mapping[str, str]) -> Faults:
    """What is wrong in ``answers`` (title, body) with how they pass on the findings the run was shown."""
    findings = shown_findings(shown.get(FINDINGS, "")) if set(read) <= _SECOND_HAND else ()
    if not findings:
        return Faults()
    naming = _naming({one.role for one in findings if one.role})
    unproven: list[Passed] = []
    unnamed: list[Passed] = []
    for title, body in answers:
        best, _ = _alike(title, findings)
        if best and not any(one.proven for one in best) and not _HEDGED.search(title):
            unproven.append(Passed(title, best[0]))
        for text, around, line, under in islice(_sentences(body), MAX_SENTENCES):
            if text.rstrip("*_ ").endswith("?") or _TO_DO.match(text):
                continue
            if _DECIDES.search(under) or _FACTS.search(line):
                continue
            best, may = _alike(text, findings)
            if not best:
                continue
            source = next((one for one in best if one.proven), best[0])
            passed = Passed(text, source, working=_WORKING.search(under) is not None)
            if not source.proven and not _HEDGED.search(f"{under}\n{around}"):
                unproven.append(passed)  # one thing asked of a line: what it is told names the finder too
            elif source.role and not _named(text, f"{under}\n{line}", may, naming):
                unnamed.append(passed)
    return Faults(tuple(unproven), tuple(unnamed))


def _named(text: str, around: str, may: Sequence[Shown], naming: Mapping[str, re.Pattern[str]]) -> bool:
    """Whether the sentence names an agent, or its line or heading names one that may have found it."""
    if any(name.search(text) for name in naming.values()):
        return True
    return any(naming[one.role].search(around) for one in may if one.role)


def _quoted(text: str) -> str:
    plain = " ".join(_BULLET.sub("", text).replace('"', "'").split())
    return f'"{plain if len(plain) <= MAX_QUOTE else plain[: MAX_QUOTE - 1].rstrip() + "…"}"'


def _who(one: Shown) -> str:
    return f"the {one.role} finding of {one.day}" if one.role else f"a finding of {one.day}"


def ask(found: Faults) -> str:
    """What the run is told, once, with the exact lines; "" when nothing is wrong."""
    words = []
    if found.unproven:
        named = "; ".join(f"{_quoted(p.text)} (from {_who(p.finding)})" for p in found.unproven[:MAX_NAMED])
        first = next((p.finding.finder for p in found.unproven if p.finding.role), "")
        end = f", and end it with the agent and the day, like {first}" if first else ""
        words.append(
            "Your answer tells as fact what rests on nothing, because the run behind it read nothing: "
            f"{named}. "
            'Take it out of there. Say it once, under "Unconfirmed": what was reported, and that the run '
            f"behind it read nothing{end}."
        )
    if found.unnamed:
        named = "; ".join(f"{_quoted(p.text)} ends with {_tag(p)}" for p in found.unnamed[:MAX_NAMED])
        words.append(
            "Say who found each thing you pass on: the agent and the day, in brackets at the end of its "
            f"line, not the tool it used. So: {named}. Do the same for every other line that passes on "
            "a finding."
        )
    if not words:
        return ""
    news = next((p for p in found.unnamed if p.working and p.finding.outside), None)
    if news is not None:
        words.append(
            f'If {_quoted(news.text)} is about another company, it is not our work: put it under "News".'
        )
    words.append(
        "Then give the whole answer again with everything else kept, and no list of tools or agents in it."
    )
    return " ".join(words)


def _tag(passed: Passed) -> str:
    """The finder, and the finder's own rating where the answer's words sound graver than that."""
    one = passed.finding
    if one.severity == "P3" and _SERIOUS.search(passed.text):
        return f"({one.role}, {one.day}, rated P3 there)"
    return one.finder


def notes(found: Faults) -> tuple[str, ...]:
    """The plain note on a finding that still tells an unproven one as fact."""
    if not found.unproven:
        return ()
    named = "; ".join(f"{_quoted(p.text)} ({_who(p.finding)})" for p in found.unproven[:MAX_NAMED])
    return (f"Unconfirmed, because the run behind it read nothing: {named}.",)


def as_team(body: str, shown: Mapping[str, str]) -> str:
    """``body`` with each finder in brackets written as "(the team)", the place the number check knows."""
    roles = {one.role for one in shown_findings(shown.get(FINDINGS, "")) if one.role}
    if not roles:
        return body
    names = "|".join(map(re.escape, sorted(roles, key=len, reverse=True)))
    return re.sub(rf"\.?[ \t]{{0,3}}\((?:{names})\b[^()\n]{{0,60}}\)", " (the team)", body)


def _bare(text: str, roles: Collection[str] = ()) -> bool:
    """Whether ``text`` is nothing but names of tools, or of ``roles`` too, with or without a time."""
    parts = [p for p in re.split(r"[\s,;]+", _DATED.sub(" ", _BULLET.sub("", text))) if p]
    return bool(parts) and all(_TOOL_ID.fullmatch(p) or p in roles for p in parts)


def tidy(title: str, body: str, shown: Mapping[str, str]) -> str:
    """``body`` of a run that read the team's findings, without the lines that claim nothing."""
    if FINDINGS not in shown:
        return body
    roles = {one.role for one in shown_findings(shown[FINDINGS]) if one.role}
    before = body.splitlines()
    lines = [line for line in before if not line.strip() or _BULLET.sub("", line).strip()]
    kept: list[str] = []
    n = 0
    while n < len(lines):
        end, junk = _names_block(lines, n, roles, title, kept)
        if not junk:
            kept += lines[n:end]
        n = end
    if len(kept) == len(before) or not any(line.strip() for line in kept):
        return body  # nothing to take out, or nothing would be left
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept).strip("\n"))


def _names_block(
    lines: Sequence[str], n: int, roles: Collection[str], title: str, kept: Sequence[str]
) -> tuple[int, bool]:
    """(where the block that starts at line ``n`` ends, whether it is bare names that claim nothing)."""
    headed = _SOURCES.match(lines[n])
    inline = headed[1].strip() if headed else ""
    if headed is None and not _bare(lines[n], roles):
        return n + 1, False
    if inline and not _bare(inline):  # words, or agents: those say who found it
        return n + 1, False
    known = () if headed else roles
    last = end = n + 1
    while end < len(lines) and (not lines[end].strip() or _bare(lines[end], known)):
        end += 1
        last = end if lines[end - 1].strip() else last
    if headed is not None:
        return last, bool(inline) or last > n + 1
    said = next((line for line in reversed(kept) if line.strip()), "")
    if not said:  # at the very start: tools only, as an agent's name there may be a heading
        return last, all(_bare(x) for x in lines[n:last] if x.strip()) and not _MEANS.search(title)
    loose = end == len(lines) and not kept[-1].strip() and said.rstrip()[-1] in ".!?)"
    return last, loose and not _MEANS.search(said)


__all__ = ["Faults", "Passed", "Shown", "as_team", "ask", "faults", "notes", "shown_findings", "tidy"]
