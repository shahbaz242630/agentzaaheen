"""One website's advice told as what everybody knows (seen in the trial of 2 Jan 2027).

A writer opened one guide and wrote "experts recommend three steps [1]" and "many families lose access [1]".
The source number is right and the sentence is not: one guide said it. Code sees both halves, the words and
whose page each number is, so it asks once (:func:`ask`) for the site's or guide's name in the sentence, and
notes it on the finding (:func:`notes`) when it stays. Two faults:

- **Words for a crowd** ("experts suggest", "research shows", "many families", "it is recommended") in a
  sentence whose source numbers are all pages of one website, which the sentence does not name. In any
  answer.
- **Never named**: a text meant for readers (the task asks for a post, an article, an email) that takes all
  it says from outside from one website and never names it. A report is not asked: its source numbers say
  it.

The list of claims after a text is for its editor and is not read. Nothing here looks at whether the page
says so. A promise the brief does not make ("meets these exact needs") is not looked for either: no list of
words tells an honest sentence from one too strong, so the question only reminds the writer of the brief.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from typing import Protocol
from urllib.parse import urlsplit

from agentzaaheen.core.runner.source_prices import MARKER, marker_numbers
from agentzaaheen.core.sdk.own_notes import split_claims

MAX_NAMED = 2  # of the phrases quoted back to the run
MAX_LIST = 12  # points read under the sentence that opens a list
_SAYS = r"(?:recommend|suggest|advise|agree|say|warn|believe|stress|urge)\b"
_PEOPLE = (
    r"(?:people|families|users|parents|households|customers|owners|businesses|companies|founders|teams|adults"
    r"|expats|homeowners|travell?ers|relatives|professionals|experts)"
)
_CROWD = re.compile(
    rf"\b(?:experts|specialists|professionals|advis[eo]rs)\s+(?:\w+\s+){{0,2}}{_SAYS}"
    r"|\b(?:recommended|advised|suggested) by (?:\w+\s+)?(?:experts|specialists|professionals)\b"
    r"|\baccording to (?:\w+\s+)?(?:experts|specialists|professionals|research|studies)\b"
    r"|(?<!our )(?<!my )(?<!this )(?<!that )(?<!their )(?<!its )"
    r"\b(?:studies|research|surveys)\s+(?:\w+\s+)?"
    r"(?:shows?|suggests?|finds?|found|says?|proves?|indicates?|confirms?)\b"
    rf"|\b(?:many|most|countless|millions of|thousands of)\s+(?:\w+\s+){{0,2}}{_PEOPLE}\b"
    r"|\beverybody (?:knows|agrees)\b|\beveryone (?:knows|agrees)\b"
    r"|\bit(?: is|['\u2019]s) (?:\w+ly )?(?:recommended|advised|known that|accepted that)\b"
    r"|\bwidely (?:recommended|advised|accepted)\b",
    re.IGNORECASE,
)
# Somebody is named: "According to the Care Board", "experts at Lantern", "the Lantern Family Guide suggests".
_NAMED = re.compile(
    r"\b[Aa]ccording to (?:the |an? )?[A-Z]|\bby (?:the )?[A-Z]"
    r"|\b(?:experts|specialists|professionals|advis[eo]rs) (?:at|from|of|with) (?:the )?[A-Z]"
    r"|(?:\b[A-Z][\w&'\u2019-]{0,30} ){2,5}(?:\w+ )?"
    r"(?:suggests|recommends|advises|says|reports|found|warns|notes)\b"
)
# "It also says", "the guide notes": points back at a site the text names.
_BACK = re.compile(
    r"\b(?:it|the (?:same )?(?:guide|site|website|article|page|report|survey|study)) (?:\w+ )?"
    r"(?:suggests|recommends|advises|says|reports|found|warns|notes|adds)\b",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?!\[)")  # a source number after the full stop stays with its sentence
_POINT = re.compile(r"\s*(?:[-*\u2022]|\d{1,2}[.)])\s+\S")
_PLAIN_HOST = re.compile(r"[\w.-]{1,80}")
_ENDINGS = frozenset(["co", "com", "org", "net", "gov", "ac"])  # before a country: co.uk
_PLACES = frozenset(["www", "blog", "help", "docs", "support", "news", "shop", "app", "store", "en"])
_SHORT = 4  # letters: "who" and "nhs" are names only when written as one
_ENOUGH = 0.6  # of a site's name, so "the Lantern Family page" names lanternfamilyguide.com
_FOR_READERS = re.compile(
    r"\b(?:draft|write|compose|prepare)\b[^.?!\n]{0,60}"
    r"\b(?:posts?|articles?|blogs?|emails?|newsletters?|announcements?|landing pages?|web pages?"
    r"|release notes)\b",
    re.IGNORECASE,
)


class Written(Protocol):
    """One finding of an answer: its words, and its links in the order of their numbers."""

    @property
    def title(self) -> str: ...
    @property
    def body(self) -> str: ...
    @property
    def sources(self) -> tuple[str, ...]: ...


def _site(text: str, sources: Sequence[str]) -> str:
    """The one website behind every source number in ``text``; "" for none, or for more than one."""
    numbers = {n for found in MARKER.finditer(text) for n in marker_numbers(found)}
    sites = {
        (urlsplit(sources[n - 1]).hostname or "").removeprefix("www.")
        for n in numbers
        if 1 <= n <= len(sources)
    }
    site = sites.pop() if len(sites) == 1 else ""
    return site if _PLAIN_HOST.fullmatch(site) else ""


def names(text: str, site: str) -> bool:
    """Whether ``text`` names ``site``: its address, or most of its name however it is spaced."""
    labels = site.split(".")[:-1]
    if len(labels) > 1 and labels[-1] in _ENDINGS:
        labels = labels[:-1]
    squashed = re.sub(r"[\W_]+", "", text.lower())
    for label in (re.sub(r"[\W_]+", "", one) for one in labels if one not in _PLACES):
        if len(label) <= _SHORT:
            if re.search(rf"\b(?:{re.escape(label.upper())}|{re.escape(label.capitalize())})\b", text):
                return True
        elif label[: max(_SHORT + 1, round(len(label) * _ENOUGH))] in squashed:
            return True
    return False


def _sentences(draft: str) -> Iterator[tuple[str, str]]:
    """Each sentence with the text its source numbers stand in: its own, or the list it opens."""
    lines = [line for line in draft.splitlines() if line.strip()]
    for at, line in enumerate(lines):
        for sentence in _SENTENCE.split(line):
            marked = sentence
            if sentence.rstrip("*_ ").endswith(":") and not MARKER.search(sentence):
                for point in lines[at + 1 : at + 1 + MAX_LIST]:
                    if not _POINT.match(point):
                        break
                    marked += f"\n{point}"
            yield sentence, marked


def _crowds(one: Written) -> dict[str, str]:
    """Each phrase that speaks for a crowd, with the one website its sentence rests on."""
    draft = split_claims(one.body)[0]
    found: dict[str, str] = {}
    for sentence, marked in _sentences(draft):
        said = _CROWD.search(sentence)
        if said is None or _NAMED.search(sentence):
            continue
        site = _site(marked, one.sources)
        if not site or names(sentence, site) or (_BACK.search(sentence) and names(draft, site)):
            continue
        found.setdefault(" ".join(said[0].lower().split()), site)
    return found


def _unnamed(one: Written, task: str) -> str:
    """The one website a text for readers rests on and never names; ""."""
    if _FOR_READERS.search(task) is None:
        return ""
    draft = split_claims(one.body)[0]
    site = _site(draft if MARKER.search(draft) else one.body, one.sources)
    return "" if not site or names(f"{one.title}\n{draft}", site) else site


def ask(answers: Sequence[Written], task: str, *, brief: bool = False) -> str:
    """What the run is told, once; "" when nothing is wrong. ``brief``: its project has one."""
    crowds = {phrase: site for one in answers for phrase, site in _crowds(one).items()}
    if crowds:
        sites = list(dict.fromkeys(crowds.values()))
        quoted = " and ".join(f'"{phrase}"' for phrase in list(crowds)[:MAX_NAMED])
        why = (
            f"Your text says {quoted}, but the source numbers there lead to one website only "
            f"({', '.join(sites[:MAX_NAMED])}): that is one voice, not many."
        )
    else:
        sites = [site for one in answers if (site := _unnamed(one, task))]
        if not sites:
            return ""
        why = (
            f"What your text takes from outside comes from one website ({sites[0]}), "
            "and the text never says so."
        )
    words = (
        f"{why} Say in the sentence itself whose advice it is, by the website's or guide's own name, like "
        '"The <name> suggests ...", and say no more than its page says.'
    )
    if brief:
        words += " Of the project's own product say only what the brief says, with no promise added."
    return (
        f"{words} Give the whole answer again with this changed and everything else kept, source numbers too."
    )


def notes(one: Written, task: str) -> tuple[str, ...]:
    """The plain note on a finding that still does it."""
    if crowds := _crowds(one):
        site = next(iter(crowds.values()))
        return (f"It speaks for experts or many people where its only source is one website, {site}.",)
    if site := _unnamed(one, task):
        return (f"All it takes from outside comes from one website, {site}, and the text does not name it.",)
    return ()


__all__ = ["ask", "names", "notes"]
