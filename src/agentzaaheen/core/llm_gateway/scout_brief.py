"""The project's draft brief: every claim with the words it was read from, and code's own facts.

The model gives each claim as ``{"quote": ..., "text": ...}``. Code takes one
out **only on hard evidence**: its quote is not in the text the scout was
shown, or it says that a planned thing works (by its name, or read from a line
that is planned). It goes out whole, so no sentence is cut in two and nothing
is made up in its place. A part with no claim left says so in the brief.

What code only suspects stays, with the reason in the claim's ``check``: the
owner sees it beside the quote and decides. Code reads no language, so it must
not decide by guesses about one.

What is planned is code's to say where it can: the marks on the website and
the planned items in documents are in the brief on every run. Where one
document lists a thing as working and another as planned, the brief says that
instead of choosing.

:func:`check_brief` also says what was wrong, so that the model can be asked
once more (:class:`Fault`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.llm_gateway.scout_planned import PlannedName
from agentzaaheen.core.llm_gateway.scout_sources import BOTH, Place, Planned, Sources, safe_name
from agentzaaheen.core.llm_gateway.scout_text import plain_text
from agentzaaheen.core.sdk import RepoProfile, contains_secret
from agentzaaheen.core.sdk.doc_status import Status

Part = Literal["what", "problem", "who", "does", "planned"]
MAX_BRIEF = 2_500  # the whole brief, code's facts included
MAX_CLAIMS: dict[Part, int] = {"what": 3, "problem": 2, "who": 2, "does": 6, "planned": 6}
MAX_CLAIM: dict[Part, int] = {"what": 170, "problem": 150, "who": 150, "does": 120, "planned": 80}
MAX_QUOTE = 100  # characters: enough to find the place, short enough for the longest answer
MAX_CHECK = 300
MAX_ALL_CLAIMS = sum(MAX_CLAIMS.values())
_LEAD: dict[Part, str] = {
    "what": "What it is:",
    "problem": "Why people need it:",
    "who": "Who it is for:",
    "does": "What it does:",
}
PLANNED_LEAD = "Coming, not available yet:"  # the lines under it are the repository's words
NOT_FOUND = "I could not find this in the project's documents or website."
Why = Literal["unsourced", "planned", "perhaps", "missing", "thin", "secret"]
_ASK_FOR = frozenset({"unsourced", "planned", "perhaps", "missing", "thin"})
LEAST_DOES = 3  # things a brief names, when the texts tell of more
PLAN_ONLY = "from a plan document: check that it is built"


class BriefClaim(BaseModel):
    """One thing the brief says, and the words it was read from. The quote is untrusted text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    part: Part
    text: str = Field(max_length=max(MAX_CLAIM.values()))
    file: str = Field(max_length=400)
    quote: str = Field(max_length=MAX_QUOTE)
    check: str = Field(default="", max_length=MAX_CHECK)  # why a person should look at it; empty: nothing


@dataclass(frozen=True)
class Fault:
    """What is wrong with a claim: where it stood (``brief.does, item 2``) and what it named, if anything.

    ``perhaps``: the claim stays, but it may speak of a planned thing, so the model is asked again.
    ``named`` holds words from the repository or the model, so it is untrusted.
    """

    where: str
    why: Why
    named: tuple[str, ...] = ()


@dataclass(frozen=True)
class CheckedBrief:
    """The brief, its claims, what code changed (``notes``) and what was wrong (``faults``)."""

    text: str
    claims: tuple[BriefClaim, ...]
    notes: tuple[str, ...]
    faults: tuple[Fault, ...]
    planned: tuple[PlannedName, ...]  # what no other text may say works
    more_planned: int = 0  # planned things there is no room for

    def said(self, part: Part) -> str:
        """The part as one text; it says so when nothing was found."""
        return _joined([c for c in self.claims if c.part == part]) or NOT_FOUND


def check_brief(given: object, sources: Sources, profile: RepoProfile | None) -> CheckedBrief:
    """The model's claims checked by code, with code's own facts added."""
    parts = given if isinstance(given, dict) else {}
    kept: list[BriefClaim] = []
    faults: list[Fault] = []
    for part in ("what", "problem", "who", "does"):
        good, bad = _claims(part, parts.get(part), sources)
        kept += good
        faults += bad
    does = [c for c in kept if c.part == "does"]
    planned = _planned(parts.get("planned"), sources, does)
    claims = (*kept, *planned)
    if not any(c.part == "what" for c in kept) and not any(f.where.startswith("brief.what") for f in faults):
        faults.append(Fault("brief.what", "missing"))
    if len(does) < LEAST_DOES and sources.says_much:
        faults.append(Fault("brief.does", "thin", (str(len(does)),)))
    names = tuple(p.name for p in sources.planned if not p.conflict)
    more = sources.more_planned + max(len(sources.planned) - len(planned), 0)
    notes = _notes(claims, faults, empty=sources.empty)
    return CheckedBrief(_text_of(claims, profile, more), claims, notes, tuple(faults), names, more)


def filled(brief: CheckedBrief, other: CheckedBrief, profile: RepoProfile | None) -> CheckedBrief:
    """``brief`` with what only the ``other`` answer found: a part it lacks, and more things it does.

    Every claim of both was checked, so nothing unchecked comes in. Each line is used once.
    """
    parts = {part: [c for c in brief.claims if c.part == part] for part in get_args(Part)}
    for part in ("what", "problem", "who"):
        parts[part] = parts[part] or [c for c in other.claims if c.part == part]
    quotes = {c.quote.casefold() for c in parts["does"]}
    texts = {PlannedName(c.text).key for c in parts["does"]}
    parts["does"] += [
        c for c in other.claims
        if c.part == "does" and c.quote.casefold() not in quotes and PlannedName(c.text).key not in texts
    ]  # fmt: skip
    parts["does"] = parts["does"][: MAX_CLAIMS["does"]]
    claims = tuple(c for claims in parts.values() for c in claims)
    return replace(brief, claims=claims, text=_text_of(claims, profile, brief.more_planned),
                   notes=_notes(claims, brief.faults, empty=False))  # fmt: skip


def tell(faults: Sequence[Fault]) -> str | None:
    """The faults in plain words for the model; ``None`` when there is nothing to ask again."""
    asked = [f for f in faults if f.why in _ASK_FOR]
    if not asked:
        return None
    lines = [
        f"{fault.where}: {_TELLS[fault.why].format(*fault.named)}"
        f"{'' if fault.why == 'thin' else _named(fault.named)}."
        for fault in sorted(asked, key=lambda f: f.why == "perhaps")[:8]
    ]
    return (
        "some of what it says is not backed by the product texts. " + " ".join(lines) + " Correct these, "
        "or leave them out if the product texts do not say them. Keep the rest. For each thing that goes out "
        'of "does", give another thing that works today, from another line, if there is one.'
    )


_TELLS: dict[Why, str] = {
    "unsourced": "the quote is not in the product texts word for word",
    "planned": "it says that this works, but it is only planned:",
    "perhaps": "it may speak of something that is only planned:",
    "missing": "it does not say what the product is",
    "thin": "it names only {0} thing(s) it does; add what else the product texts say works, if they do",
    "secret": "it holds a key or password",
}


def _named(words: Sequence[str]) -> str:
    """What the fault names, marked untrusted and unable to close the tag it sits in."""
    said = "; ".join(plain_text(w, 80) for w in words[:3]).replace("<", "(").replace(">", ")")
    return f" <untrusted>{said}</untrusted>" if said else ""


def _claims(part: Part, given: object, sources: Sources) -> tuple[list[BriefClaim], list[Fault]]:
    good: list[BriefClaim] = []
    faults: list[Fault] = []
    for n, (text, quote, cut) in enumerate(_pairs(part, given), start=1):
        where = f"brief.{part}, item {n}"
        place = sources.find(quote, text, cut=cut)
        if place is None:
            faults.append(Fault(where, "unsourced"))
            continue
        if contains_secret(f"{text}\n{quote}"):
            faults.append(Fault(where, "secret"))
            continue
        against = _against_plans(part, text, quote, place, sources)
        if against.why is not None:
            faults.append(Fault(where, against.why, against.named))
        if against.why != "planned" and all(text.casefold() != c.text.casefold() for c in good):
            plan = PLAN_ONLY if part in {"what", "does"} and sources.only_planned_in(text, place) else ""
            doubts = [against.check, plan, place.doubt, *sources.doubts(text, quote, place.line)]
            check = plain_text("; ".join(d for d in doubts if d), MAX_CHECK)
            good.append(BriefClaim(part=part, text=text, file=place.path, quote=quote, check=check))
    return good, faults


@dataclass(frozen=True)
class _Against:
    """How a claim stands to what is planned: a fault, or only a doubt to show (``check``)."""

    why: Literal["planned", "perhaps"] | None = None
    named: tuple[str, ...] = ()
    check: str = ""


def _against_plans(part: Part, text: str, quote: str, place: Place, sources: Sources) -> _Against:
    """Whether the claim says that a planned thing works (``planned``), or perhaps does."""
    if part != "problem" and (disagree := _conflicts(text, place, sources)):
        return _Against(check=disagree)
    said = {p.shown: p.name.said_in(text) for p in sources.planned}
    # The website's own mark on an item is sure enough for its words in any order ("follows up your guests").
    sure = {p.shown for p in sources.planned if p.marked and part != "problem"}
    works = tuple(name for name, how in said.items() if how == "works" or (how == "maybe" and name in sure))
    if part == "problem":  # it tells what people lack, so a planned thing may well be named in it
        return _Against("perhaps", works, f"it may be planned: {works[0]}") if works else _Against()
    if works:
        return _Against("planned", works)
    if place.status is Status.PLANNED:  # said in other words, but read from a planned line
        return _Against("planned", (place.line,))
    if hedged := tuple(name for name, how in said.items() if how == "hedged"):
        return _Against("perhaps", hedged, f"it may be planned: {hedged[0]}")
    return _told_otherwise(text, quote, place, sources, [n for n, how in said.items() if how == "maybe"])


def _told_otherwise(
    text: str, quote: str, place: Place, sources: Sources, perhaps: Sequence[str]
) -> _Against:
    """Whether the claim, or its quote, tells in other words what a planned thing is said to do."""
    described = sources.described(text, quote, place)
    if described is not None and described[1]:
        return _Against("planned", (described[0].line,))
    if perhaps:
        return _Against("perhaps", tuple(perhaps), f"it may be planned: {perhaps[0]}")
    described = described or sources.described(quote, quote, place)
    if described is None:
        return _Against()
    line = plain_text(described[0].line, 120)
    return _Against(check=f'it may be planned: {described[0].path} says "{line}"')


def _conflicts(text: str, place: Place, sources: Sources) -> str:
    """The two sources that disagree on the thing the claim names, in plain words; or empty."""
    for planned in sources.planned:
        if planned.name.said_in(text) == "no" and place.line != planned.line:
            continue
        if planned.conflict:
            return planned.conflict
        if place.listed and not planned.marked and planned.name.words_in(place.line):
            return f"{place.path}{BOTH}{planned.path} as planned"
    return ""


def _planned(given: object, sources: Sources, does: Sequence[BriefClaim]) -> list[BriefClaim]:
    """What is planned: first what code found, then what the model read.

    A planned thing is always named here, whatever else is said of it. What the model gives as planned
    and also as working stays working.
    """
    found = [_planned_claim(p) for p in sources.planned]
    for text, quote, cut in _pairs("planned", given):
        place = sources.find(quote, text, cut=cut)
        name, shown = PlannedName(text), safe_name(text)
        if place is None or not shown or contains_secret(f"{text}\n{quote}"):
            continue
        listed = [*(c.text for c in does), *(c.text for c in found)]
        if any(name.said_in(t) != "no" for t in listed) or any(
            p.name.said_in(text) != "no" or place.line == p.line for p in sources.planned
        ):
            continue
        sure = place.status is Status.PLANNED
        check = "" if sure else "the quoted words do not clearly say that it is planned"
        found.append(BriefClaim(part="planned", text=shown, file=place.path, quote=quote, check=check))
    return found[: MAX_CLAIMS["planned"]]


def _planned_claim(planned: Planned) -> BriefClaim:
    quote = plain_text(planned.line, MAX_QUOTE)
    return BriefClaim(
        part="planned", text=planned.shown, file=planned.path, quote=quote, check=planned.conflict[:MAX_CHECK]
    )


def _pairs(part: Part, given: object) -> list[tuple[str, str, bool]]:
    """The claims of one part as (text, quote, whether the quote was cut), cleaned and capped."""
    items = given if isinstance(given, list) else []
    pairs: list[tuple[str, str, bool]] = []
    for item in items[: MAX_CLAIMS[part]]:
        text, quote = (item.get("text"), item.get("quote")) if isinstance(item, dict) else (item, "")
        if isinstance(text, str) and text.strip():
            said = quote if isinstance(quote, str) else ""
            whole = plain_text(said, len(said) + 1)
            pairs.append((plain_text(text, MAX_CLAIM[part]), whole[:MAX_QUOTE], len(whole) >= MAX_QUOTE))
    return pairs


def _text_of(claims: Sequence[BriefClaim], profile: RepoProfile | None, more_planned: int) -> str:
    said = {part: [c for c in claims if c.part == part] for part in get_args(Part)}
    lines = [f"{_LEAD[part]} {_joined(said[part]) or NOT_FOUND}" for part in ("what", "problem", "who")]
    later = [f"- {_marked(c)}" for c in said["planned"]]
    if more_planned:
        later.append(f"- and {more_planned} more, not listed here")
    later = [PLANNED_LEAD, *later] if later else []
    facts = []
    if profile is not None and profile.languages:
        facts.append(f"Built with: {', '.join(lang.name for lang in profile.languages[:5])}.")
    if profile is not None and profile.providers:
        facts.append(f"Services it uses: {', '.join(p.name for p in profile.providers[:20])}.")
    # What is planned keeps its place: when there is too little room, the least important points go.
    room = MAX_BRIEF - len("\n".join([*lines, _LEAD["does"], *later, *facts])) - 1
    points = []
    for claim in said["does"]:
        room -= len(_marked(claim)) + 3
        if room >= 0:
            points.append(f"- {_marked(claim)}")
    does = [_LEAD["does"], *points] if points else [f"{_LEAD['does']} {NOT_FOUND}"]
    return "\n".join([*lines, *does, *later, *facts])[:MAX_BRIEF]


def _marked(claim: BriefClaim) -> str:
    """The claim; when documents disagree on it, the brief itself says so, for the agents too."""
    if BOTH not in claim.check:
        return claim.text
    return f"{claim.text} (check this: the documents disagree on whether it is there yet)"


def _joined(claims: Sequence[BriefClaim]) -> str:
    ends = (".", "!", "?", "\u2026", "\u3002")
    return " ".join(c.text if c.text.endswith(ends) else f"{c.text}." for c in claims)


def _notes(claims: Sequence[BriefClaim], faults: Sequence[Fault], *, empty: bool) -> tuple[str, ...]:
    if empty:
        return ("The scout read no document or website text that says what this project is.",)
    said = {
        "unsourced": "had no source in the project's own texts and were left out",
        "planned": "said that a planned thing works and were left out",
        "secret": "held something that looks like a key or password and were left out",
    }
    notes = [
        f"{n} claim(s) {words}." for why, words in said.items() if (n := sum(f.why == why for f in faults))
    ]
    if marked := sum(bool(c.check) for c in claims):
        notes.append(f"{marked} claim(s) need your check: each says why, beside its quote.")
    return tuple(notes)
