"""The project's draft brief: every claim with the words it was read from, and code's own facts.

The model gives each claim as ``{"quote": ..., "text": ...}``. Code leaves one
out in one case only: its quote is not in the text the scout was shown (or it
holds a key or password). Every other claim gets a place, by one rule:

- **what the product does** (and what it is, and who it is for): claims with a
  real quote that touch nothing planned;
- **coming, not available yet**: planned things, by name. Code finds them: the
  marks on the website and the planned items in documents;
- **not clear if it works yet**: a claim that may speak of a planned thing, by
  its name or its description. It is neither taken out nor said to work: the
  owner sees the claim, its quote and the planned line, and settles it.

Code reads no language, so it does not decide by guesses about one. What else
it only suspects stays where it is, with the reason in the claim's ``check``.

The two lists of things that may not work are fields of their own, apart from
the brief's text (:data:`CheckedBrief.planned`, ``unclear``): they hold the
repository's words, so agents read them marked untrusted.

:func:`check_brief` also says what was wrong, so that the model can be asked
once more (:class:`Fault`); :func:`merged` joins two answers and places all
their claims anew.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.llm_gateway.scout_planned import PlannedThing, says_to_come, telling
from agentzaaheen.core.llm_gateway.scout_sources import Place, Sources, may_be_planned, safe_name
from agentzaaheen.core.llm_gateway.scout_text import plain_text
from agentzaaheen.core.sdk import RepoProfile, contains_secret
from agentzaaheen.core.sdk.doc_status import Status

Part = Literal["what", "problem", "who", "does", "planned"]  # as the model is asked
Section = Literal["what", "problem", "who", "does", "planned", "unclear"]  # as the brief has them
MAX_BRIEF = 2_500  # the brief's own text, code's facts included
MAX_CLAIMS: dict[Part, int] = {"what": 3, "problem": 2, "who": 2, "does": 6, "planned": 6}
MAX_CLAIM: dict[Part, int] = {"what": 170, "problem": 150, "who": 150, "does": 120, "planned": 80}
MAX_UNCLEAR = 8
MAX_LINES = MAX_UNCLEAR + 1  # of a list; the planned one may end in "and 3 more"
MAX_QUOTE = 100  # characters: enough to find the place, short enough for the longest answer
MAX_CHECK = 300
MAX_ALL_CLAIMS = sum(MAX_CLAIMS.values()) + MAX_UNCLEAR
_LEAD: dict[Section, str] = {
    "what": "What it is:",
    "problem": "Why people need it:",
    "who": "Who it is for:",
    "does": "What it does:",
}
PLANNED_LEAD = "Coming, not available yet:"  # stood in the text of briefs made before January 2027
FACT_LEADS = ("Built with: ", "Services it uses: ")
NOT_FOUND = "I could not find this in the project's documents or website."
WAITS = "Not settled yet: what was found stands under 'Not clear if it works yet'."
Why = Literal["unsourced", "missing", "thin", "secret"]
LEAST_DOES = 3  # things a brief names, when the texts tell of more
PLAN_ONLY = "from a plan document: check that it is built"


class BriefClaim(BaseModel):
    """One thing the brief says, and the words it was read from. The quote is untrusted text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    part: Section
    text: str = Field(max_length=max(MAX_CLAIM.values()))
    file: str = Field(max_length=400)
    quote: str = Field(max_length=MAX_QUOTE)
    check: str = Field(default="", max_length=MAX_CHECK)  # why a person should look at it; empty: nothing


@dataclass(frozen=True)
class Fault:
    """What is wrong with an answer: where (``brief.does, item 2``), and how many things it names if few."""

    where: str
    why: Why
    count: int = 0


@dataclass(frozen=True)
class _Read:
    """One claim whose quote was found, before it has its place."""

    part: Part
    text: str
    quote: str
    place: Place


@dataclass(frozen=True)
class CheckedBrief:
    """The brief's own text and its two lists, its claims, what code did (``notes``) and what was wrong."""

    text: str
    planned: tuple[str, ...]
    unclear: tuple[str, ...]
    claims: tuple[BriefClaim, ...]
    notes: tuple[str, ...]
    faults: tuple[Fault, ...]
    read: tuple[_Read, ...]
    waiting: frozenset[Part]  # parts with a claim that is not clear

    def said(self, part: Part) -> str:
        """The part as one text; it says so when nothing was found, or when it waits for the owner."""
        found = _joined([c for c in self.claims if c.part == part])
        return found or (WAITS if part in self.waiting else NOT_FOUND)


def check_brief(given: object, sources: Sources, profile: RepoProfile | None) -> CheckedBrief:
    """The model's claims looked up and placed by code, with code's own facts added."""
    parts = given if isinstance(given, dict) else {}
    read: list[_Read] = []
    faults: list[Fault] = []
    for part in get_args(Part):
        for n, (text, quote, cut) in enumerate(_pairs(part, parts.get(part)), start=1):
            where = f"brief.{part}, item {n}"
            place = sources.find(quote, text, cut=cut)
            if contains_secret(f"{text}\n{quote}"):
                faults.append(Fault(where, "secret"))
            elif place is not None:
                read.append(_Read(part, text, quote, place))
            elif part != "planned":
                faults.append(Fault(where, "unsourced"))
    return _placed(read, faults, sources, profile)


def merged(
    one: CheckedBrief, other: CheckedBrief, sources: Sources, profile: RepoProfile | None
) -> CheckedBrief:
    """``one`` with what only the ``other`` answer found: a part it lacks, more things it does or plans.

    Every claim of both was looked up. All of them are placed anew, since what one answer read as
    planned may be what the other says works.
    """
    parts = {part: [r for r in one.read if r.part == part] for part in get_args(Part)}
    theirs = {part: [r for r in other.read if r.part == part] for part in get_args(Part)}
    for part in ("what", "problem", "who"):
        if all(c.part != part for c in one.claims):
            parts[part] += theirs[part]
    for part in ("does", "planned"):
        lines = {r.place.line for r in parts[part]}
        parts[part] += [r for r in theirs[part] if r.place.line not in lines]
    faults = [f for f in one.faults if f.why in {"unsourced", "secret"}]
    return _placed([r for reads in parts.values() for r in reads], faults, sources, profile)


def tell(faults: Sequence[Fault]) -> str | None:
    """The faults in plain words for the model; ``None`` when there is nothing to ask again."""
    asked = [f for f in faults if f.why != "secret"]
    if not asked:
        return None
    lines = [f"{f.where}: {_TELLS[f.why].format(f.count)}." for f in asked[:8]]
    return (
        "some of what it says is not backed by the product texts. " + " ".join(lines) + " Correct these, "
        "or leave them out if the product texts do not say them. Keep the rest. For each thing that goes out "
        'of "does", give another thing that works today, from another line, if there is one.'
    )


_TELLS: dict[Why, str] = {
    "unsourced": "the quote is not in the product texts word for word",
    "missing": "it does not say what the product is, apart from things that are only planned",
    "thin": "it names only {0} thing(s) it does; add what else the product texts say works, if they do",
    "secret": "it holds a key or password",  # nosec B105  # words for the owner, not a password
}


def _placed(
    read: Sequence[_Read], faults: Sequence[Fault], sources: Sources, profile: RepoProfile | None
) -> CheckedBrief:
    """Every claim in its section, and the brief made of them."""
    planned = [
        BriefClaim(part="planned", text=p.shown, file=p.path, quote=plain_text(p.line, MAX_QUOTE),
                   check=p.conflict[:MAX_CHECK])
        for p in sources.planned if p.shown
    ]  # fmt: skip
    hidden = len(sources.planned) - len(planned)
    things = [(p.thing, p.why) for p in sources.planned]
    unsure: list[_Read] = []
    for r in read:
        if r.part != "planned" or any(t.overlaps(r.text) or t.line == r.place.line for t, _ in things):
            continue
        if r.place.status is Status.PLANNED and (shown := safe_name(r.text)):
            planned.append(_claim(r, "planned", shown))
            things.append((PlannedThing(r.text, r.place.line), may_be_planned(r.place.path, r.place.line)))
        else:
            unsure.append(r)
    maybe = [PlannedThing(r.text) for r in unsure]  # what the model alone calls planned
    things += [(thing, "the scout also read it as planned") for thing in maybe]
    sections: dict[Section, list[BriefClaim]] = {s: [] for s in get_args(Section)}
    waiting: set[Part] = set()
    for r in read:
        if r.part == "planned":
            continue
        unclear, doubt = _overlap(r, things, sources)
        section: Section = "unclear" if unclear else r.part
        plan = PLAN_ONLY if section == "does" and sources.only_planned_in(r.text, r.place) else ""
        doubts = [doubt, plan, r.place.doubt, *sources.doubts(r.text, r.quote, r.place.line)]
        claim = _claim(r, section, r.text, "; ".join(d for d in dict.fromkeys(doubts) if d))
        if unclear:
            waiting.add(r.part)
        if all(claim.text.casefold() != c.text.casefold() for c in sections[section]):
            sections[section].append(claim)
    told = [c.text for c in sections["unclear"]]
    for r, thing in zip(unsure, maybe, strict=True):
        if not any(thing.named_in(text) for text in told):
            sections["unclear"].append(_claim(r, "unclear", r.text, "the scout read it as planned: check"))
    all_faults = [*faults, *_lacks(sections, faults, sources)]
    unclear_ones = len(sections["unclear"])
    more_planned = hidden + max(len(planned) - MAX_CLAIMS["planned"], 0)
    sections["does"] = sections["does"][: MAX_CLAIMS["does"]]
    sections["unclear"] = sections["unclear"][:MAX_UNCLEAR]
    sections["planned"] = planned[: MAX_CLAIMS["planned"]]
    claims = tuple(c for found in sections.values() for c in found)
    return CheckedBrief(
        text=_text_of(sections, waiting, profile),
        planned=_list_of(sections["planned"], more_planned),
        unclear=_list_of(sections["unclear"], unclear_ones - len(sections["unclear"])),
        claims=claims,
        notes=_notes(claims, all_faults, unclear_ones, empty=sources.empty),
        faults=tuple(all_faults),
        read=tuple(read),
        waiting=frozenset(waiting),
    )


def _list_of(claims: Sequence[BriefClaim], more: int) -> tuple[str, ...]:
    """The claims' texts, and a last line when there are more than are listed."""
    return (*(c.text for c in claims), *([f"and {more} more, not listed here"] if more else []))


def _claim(read: _Read, section: Section, text: str, check: str = "") -> BriefClaim:
    return BriefClaim(
        part=section, text=text, file=read.place.path, quote=read.quote, check=plain_text(check, MAX_CHECK)
    )


def _overlap(read: _Read, things: Sequence[tuple[PlannedThing, str]], sources: Sources) -> tuple[bool, str]:
    """Whether it is not clear that the claim is about something that works, and why.

    With ``False`` the reason, if any, only marks the claim, which stays where it is.
    """
    if read.place.status is Status.PLANNED:
        return True, may_be_planned(read.place.path, read.place.line)
    # A claim in quite other words than its quote (another language, say) is judged by the quote.
    said = f"{read.text} {read.quote}" if telling(read.text).isdisjoint(telling(read.quote)) else read.text
    mark = ""
    for thing, why in things:
        named = thing.named_in(said)
        if not named and not thing.told_in(said, sources.ordinary):
            continue
        if read.part == "problem" and (not named or thing.lacking_in(said)):
            # What goes wrong without a thing is told in the words of the thing.
            mark = mark or ("" if named else why)
        elif named and thing.one_word and read.place.says_so and not thing.told_in(said, sources.ordinary):
            mark = mark or why  # "Search" on a roadmap, where the README lists a search that works
        else:
            return True, why
    if read.place.status is Status.UNSURE:
        return True, read.place.doubt
    if read.part != "problem" and says_to_come(read.text):
        return True, "it says itself that it is not there yet"
    return False, mark


def _lacks(
    sections: dict[Section, list[BriefClaim]], faults: Sequence[Fault], sources: Sources
) -> list[Fault]:
    """What the brief should hold and does not."""
    lacks = []
    if not sections["what"] and all(not f.where.startswith("brief.what") for f in faults):
        lacks.append(Fault("brief.what", "missing"))
    named = len(sections["does"]) + len(sections["unclear"])
    if named < LEAST_DOES and sources.says_much:
        lacks.append(Fault("brief.does", "thin", named))
    return lacks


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


def _text_of(
    sections: dict[Section, list[BriefClaim]], waiting: Collection[Part], profile: RepoProfile | None
) -> str:
    none = {part: WAITS if part in waiting else NOT_FOUND for part in get_args(Part)}
    lines = [f"{_LEAD[part]} {_joined(sections[part]) or none[part]}" for part in ("what", "problem", "who")]
    facts = []
    if profile is not None and profile.languages:
        facts.append(f"{FACT_LEADS[0]}{', '.join(lang.name for lang in profile.languages[:5])}.")
    if profile is not None and profile.providers:
        facts.append(f"{FACT_LEADS[1]}{', '.join(p.name for p in profile.providers[:20])}.")
    # When there is too little room, the least important points go.
    room = MAX_BRIEF - len("\n".join([*lines, _LEAD["does"], *facts])) - 1
    points = []
    for claim in sections["does"]:
        room -= len(claim.text) + 3
        if room >= 0:
            points.append(f"- {claim.text}")
    does = [_LEAD["does"], *points] if points else [f"{_LEAD['does']} {none['does']}"]
    return "\n".join([*lines, *does, *facts])[:MAX_BRIEF]


def _joined(claims: Sequence[BriefClaim]) -> str:
    ends = (".", "!", "?", "\u2026", "\u3002")
    return " ".join(c.text if c.text.endswith(ends) else f"{c.text}." for c in claims)


def _notes(
    claims: Sequence[BriefClaim], faults: Sequence[Fault], unclear: int, *, empty: bool
) -> tuple[str, ...]:
    if empty:
        return ("The scout read no document or website text that says what this project is.",)
    said = {
        "unsourced": "had no source in the project's own texts and were left out",
        "secret": "held what looks like a key or password and were left out",  # nosec B105  # words, not one
    }
    notes = [
        f"{n} claim(s) {words}." for why, words in said.items() if (n := sum(f.why == why for f in faults))
    ]
    if unclear:
        notes.append(
            f"{unclear} claim(s) may be about planned things: they stand under 'Not clear if it works yet'."
        )
    if marked := sum(bool(c.check) and c.part != "unclear" for c in claims):
        notes.append(f"{marked} claim(s) need your check: each says why, beside its quote.")
    return tuple(notes)
