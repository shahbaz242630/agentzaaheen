"""The project's draft brief: every claim with the words it was read from, and code's own facts.

The model gives each claim as ``{"quote": ..., "text": ...}``. A claim stays
only if code finds its quote (:mod:`.scout_sources`) and it does not go
against what code knows: a planned thing said to work (:mod:`.scout_planned`),
a service, number or name that is nowhere. A claim that fails is left out
whole, so no sentence is ever cut in two and nothing is made up in its place.
A part with no claim left says so in the brief.

What is planned is code's to say where it can: the marks on the website and
the "Roadmap" lists in documents are always in the brief, the same on every
run. The model may add a planned thing only with a quote that says it is not
there yet.

:func:`check_brief` also says what was wrong, so that the model can be asked
once more (:class:`Fault`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.llm_gateway.scout_planned import name_key, names_it, says_it_works
from agentzaaheen.core.llm_gateway.scout_sources import Place, Sources
from agentzaaheen.core.llm_gateway.scout_text import plain_text
from agentzaaheen.core.sdk import RepoProfile, contains_secret

Part = Literal["what", "problem", "who", "does", "planned"]
MAX_BRIEF = 2_500  # the whole brief, code's facts included
MAX_CLAIMS: dict[Part, int] = {"what": 3, "problem": 2, "who": 2, "does": 6, "planned": 6}
MAX_CLAIM: dict[Part, int] = {"what": 170, "problem": 150, "who": 150, "does": 120, "planned": 80}
MAX_QUOTE = 100  # characters: enough to find the place, short enough for the longest answer
MAX_ALL_CLAIMS = sum(MAX_CLAIMS.values())
_LEAD: dict[Part, str] = {
    "what": "What it is:",
    "problem": "Why people need it:",
    "who": "Who it is for:",
    "does": "What it does:",
}
NOT_FOUND = "I could not find this in the project's documents or website."
Why = Literal["unsourced", "planned", "unknown", "service", "missing"]


class BriefClaim(BaseModel):
    """One thing the brief says, and the words it was read from. The quote is untrusted text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    part: Part
    text: str = Field(max_length=max(MAX_CLAIM.values()))
    file: str = Field(max_length=400)
    quote: str = Field(max_length=MAX_QUOTE)


@dataclass(frozen=True)
class Fault:
    """Why a claim was left out: where it stood (``brief.does, item 2``) and what it named, if anything.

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
    planned: tuple[str, ...]  # names that no other text may say work

    def said(self, part: Part) -> str:
        """The part as one text; it says so when nothing was found."""
        return " ".join(_sentence(c.text) for c in self.claims if c.part == part) or NOT_FOUND


def check_brief(given: object, sources: Sources, profile: RepoProfile | None) -> CheckedBrief:
    """The model's claims checked by code, with code's own facts added."""
    parts = given if isinstance(given, dict) else {}
    marked = [name for name, _, _ in sources.planned]
    does, faults = _claims("does", parts.get("does"), sources, marked)
    planned = _planned(parts.get("planned"), sources, does)
    names = tuple(dict.fromkeys([*marked, *(c.text for c in planned)]))
    kept: list[BriefClaim] = []
    for part in ("what", "problem", "who"):
        good, bad = _claims(part, parts.get(part), sources, names)
        kept += good
        faults += bad
    claims = (*kept, *does, *planned)
    if not any(c.part == "what" for c in kept) and not any(f.where.startswith("brief.what") for f in faults):
        faults.append(Fault("brief.what", "missing"))
    text = _text_of(claims, profile)
    if contains_secret("\n".join([text, *(c.quote for c in claims)])):
        note = "The brief held something that looks like a key or password, so it was dropped."
        return CheckedBrief("", (), (note,), tuple(faults), names)
    return CheckedBrief(text, claims, _notes(faults, sources), tuple(faults), names)


def tell(faults: Sequence[Fault]) -> str:
    """The faults in plain words for the model, the most telling first. What they name stays untrusted."""
    lines = []
    for fault in sorted(faults, key=lambda f: f.why == "missing")[:8]:
        lines.append(f"{fault.where}: {_TELLS[fault.why]}{_named(fault.named)}.")
    return (
        "some of what it says is not backed by the product texts. " + " ".join(lines) + " Correct these, "
        "or leave them out if the product texts do not say them. Keep the rest."
    )


_TELLS: dict[Why, str] = {
    "unsourced": "the quote is not in the product texts word for word",
    "planned": "it says that this works, but it is only planned:",
    "unknown": "no product text holds this number or name:",
    "service": "code did not find that the project uses this service:",
    "missing": "it does not say what the product is",
}


def _named(words: Sequence[str]) -> str:
    """What the fault names, marked untrusted and unable to close the tag it sits in."""
    said = "; ".join(plain_text(w, 80) for w in words[:3]).replace("<", "(").replace(">", ")")
    return f" <untrusted>{said}</untrusted>" if said else ""


def _claims(
    part: Part, given: object, sources: Sources, planned: Sequence[str]
) -> tuple[list[BriefClaim], list[Fault]]:
    good: list[BriefClaim] = []
    faults: list[Fault] = []
    for n, (text, quote) in enumerate(_pairs(part, given), start=1):
        place = sources.find(quote)
        fault = _fault(part, (text, quote), place, sources, planned)
        if place is None or fault is not None:
            why, named = fault or ("unsourced", ())
            faults.append(Fault(f"brief.{part}, item {n}", why, named))
        elif all(name_key(text) != name_key(c.text) for c in good):
            good.append(BriefClaim(part=part, text=text, file=place.path, quote=quote))
    return good, faults


def _fault(
    part: Part, claim: tuple[str, str], place: Place | None, sources: Sources, planned: Sequence[str]
) -> tuple[Why, tuple[str, ...]] | None:
    """What is wrong with one claim (its text and quote), or ``None``."""
    text, quote = claim
    works = [n for n in planned if (names_it(n, text) if part == "does" else _states(part, n, text))]
    if works:
        return "planned", tuple(works)
    if place is None:
        return "unsourced", ()
    if place.planned and part != "problem":  # said in other words, but read from a planned item's line
        return "planned", (place.line,)
    service = sources.service_not_found(text, quote)
    if service is not None:
        return "service", (service,)
    unknown = sources.unknown_words(text)
    return ("unknown", unknown) if unknown else None


# A problem is about people who lack the thing: "guest follow-up takes hours" does not say that it works here.
_PRODUCT = (
    "app", "platform", "product", "tool", "service", "software", "system", "automat", "helps", "handles",
    "offers", "provides",
)  # fmt: skip


def _states(part: Part, name: str, text: str) -> bool:
    if part == "problem" and not any(word in text.casefold() for word in _PRODUCT):
        return False
    return says_it_works(name, text)


def _planned(given: object, sources: Sources, does: Sequence[BriefClaim]) -> list[BriefClaim]:
    """What is planned: first what code found, then what the model read in words that say so.

    What the model gives as planned and also as working stays working: a working thing called planned
    is the worse mistake.
    """
    most = MAX_CLAIMS["planned"]
    found = [
        BriefClaim(part="planned", text=plain_text(name, MAX_CLAIM["planned"]), file=path,
                   quote=plain_text(line, MAX_QUOTE))
        for name, path, line in sources.planned[:most]
    ]  # fmt: skip
    for text, quote in _pairs("planned", given):
        place = sources.find(quote)
        if (
            place is not None
            and (place.planned or place.says_later)
            and not any(names_it(text, d.text) for d in does)
            and not any(names_it(c.text, text) or names_it(text, c.text) for c in found)
        ):
            found.append(BriefClaim(part="planned", text=text, file=place.path, quote=quote))
    return found[:most]


def _pairs(part: Part, given: object) -> list[tuple[str, str]]:
    """The claims of one part as (text, quote), cleaned and capped; a claim with no quote has an empty one."""
    items = given if isinstance(given, list) else []
    pairs: list[tuple[str, str]] = []
    for item in items[: MAX_CLAIMS[part]]:
        text, quote = (item.get("text"), item.get("quote")) if isinstance(item, dict) else (item, "")
        if isinstance(text, str) and text.strip():
            said = quote if isinstance(quote, str) else ""
            # Cut without a "…": what is left of a long quote can still be found.
            pairs.append((plain_text(text, MAX_CLAIM[part]), plain_text(said, len(said))[:MAX_QUOTE]))
    return pairs


def _text_of(claims: Sequence[BriefClaim], profile: RepoProfile | None) -> str:
    said = {part: [c.text for c in claims if c.part == part] for part in get_args(Part)}
    lines = [
        f"{_LEAD[part]} {' '.join(map(_sentence, said[part])) or NOT_FOUND}"
        for part in ("what", "problem", "who")
    ]
    later = ["Coming, not available yet:", *(f"- {p}" for p in said["planned"])] if said["planned"] else []
    facts = []
    if profile is not None and profile.languages:
        facts.append(f"Built with: {', '.join(lang.name for lang in profile.languages[:5])}.")
    if profile is not None and profile.providers:
        facts.append(f"Services it uses: {', '.join(p.name for p in profile.providers[:20])}.")
    # What is planned keeps its place: when there is too little room, the least important points go.
    room = MAX_BRIEF - len("\n".join([*lines, _LEAD["does"], *later, *facts])) - 1
    points = []
    for point in said["does"]:
        room -= len(point) + 3
        if room >= 0:
            points.append(f"- {point}")
    does = [_LEAD["does"], *points] if points else [f"{_LEAD['does']} {NOT_FOUND}"]
    return "\n".join([*lines, *does, *later, *facts])[:MAX_BRIEF]


def _sentence(text: str) -> str:
    return text if text.endswith((".", "!", "?", "\u2026")) else f"{text}."


def _notes(faults: Sequence[Fault], sources: Sources) -> tuple[str, ...]:
    if sources.empty:
        return ("The scout read no document or website text that says what this project is.",)
    count = {why: sum(f.why == why for f in faults) for why in ("unsourced", "planned", "unknown", "service")}
    notes = []
    if count["unsourced"]:
        notes.append(
            f"{count['unsourced']} claim(s) had no source in the project's own texts and were left out."
        )
    if count["planned"]:
        notes.append(f"{count['planned']} claim(s) said that a planned thing works and were left out.")
    if other := count["unknown"] + count["service"]:
        notes.append(
            f"{other} claim(s) named a number, name or service that code could not find and were left out."
        )
    return tuple(notes)
