"""What in an answer is its text, what is its list of claims, and what are this app's own notes.

Code adds plain notes under an answer ("2 of 5 points name no source."). Read at the end of a draft they
looked like a stray part of it (seen live, 2 Jan 2027), so they stand under one fixed line,
:data:`NOTES_HEAD`, that says what they are. Everything that tells the three parts of an answer apart asks
here:

- :func:`with_notes` and :func:`split_notes`: the notes, put under an answer and taken off again, also where a
  model copied them into the middle of its text. Results from before 2 Jan 2027 have no fixed line: there
  only the notes this app is known to have written are taken off (:data:`_KNOWN`). Any other line in brackets
  may be the writer's own and stays.
- :func:`split_claims`: the list a writer adds after its text ("Claims and sources:"), for whoever checks it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

# In brackets and last, as the reviewer's rules describe code's notes. It has no "not" and no word of change,
# so a finding still compares with an earlier one (core.runner.repeats takes it out all the same).
NOTES_HEAD = "(The text ends above. What follows are this app's own notes on it, for its editor:)"

MARK = r"\[\s*\d{1,2}(?:\s*,\s*\d{1,2})*\s*\]"  # a source number: [1], [1, 2]
_POINT = re.compile(r"\s*(?:[-*\u2022]|\d{1,2}[.)])\s+\S")
_HEADING = re.compile(
    r"(?:(?:a |the )?list of )?(?:the )?claims"
    r"(?P<sources>(?: and| &|,) (?:their |the )?sources?| and where (?:they|each) (?:came|comes) from)?"
    r"\s*:?\s*(?:\([^()]{1,120}\))?\s*:?",
    re.IGNORECASE,
)
_SOURCES = re.compile(r"[\s*_#]*sources?[\s*_]*:", re.IGNORECASE)  # "Sources: ...", closing a list of claims
_TOOLS = r"[\w.-]{1,80}(?:, [\w.-]{1,80}){0,15}"
_DAY = r"\d{4}-\d{2}-\d{2}"
_COVER = rf"the \d{{1,3}} days asked for, from {_DAY} to {_DAY}\."
# Every note a result without the fixed line may hold, as it was written then. Closed: newer notes never stand
# without the line, so nothing has to be added here.
_KNOWN = re.compile(
    r"\((?:"
    r"\d+ of \d+ points name no source\."
    r"|\d+ listed link\(s\) that no claim cites were left out\."
    r"|\d+ link\(s\) written in the text were taken out: links count only as sources\."
    r"|\d+ source number\(s\) with no listed link were taken out\."
    r"|These claims are not tied to their sources one by one\."
    r"|The source number may be wrong for [^()\n]{1,300}: another page opened shows it\."
    r"|Its kind was not one we know \(incident, risk, opportunity, info or question\), so it was "
    r"kept as info\."
    r"|Its severity was not one we know \(P1, P2 or P3\), so it was kept as P3\."
    r"|It was rated P1, but P1 needs at least one cited source link: it was kept as P2\."
    r"|The agent rated it P1\. Code keeps P1 only with a cited source link, so it stands as P2 "
    r"here: a stronger "
    r"word in the text is the agent's own rating\."
    r"|This agent said the task is outside its job card\. Give it to the agent it names, or change the task\."
    r"|No page was opened with web\.read: these claims rest on search excerpts only\."
    r"|Some claims rest only on search excerpts: the pages they cite were not opened\."
    r"|Its web search did not show the product, so what it says of it rests on the project's brief\."
    r"|It did not open the team's findings \(findings\.read\): do not rely on what it says of them\."
    r"|The task asks what the team found, but it did not open the team's findings \(findings\.read\)\."
    r"|The task asks what the team found\. It read the team's findings, but does not say what they were\."
    r"|The team does have findings with a title about this: \d+, the newest from [^()\n]{1,120}\. "
    r"If the words "
    r"above say it found nothing, do not rely on them\."
    r"|Some numbers do not say which source they came from\."
    r"|A change is given without the number it started from\."
    r"|It used none of its tools in this run, so nothing it says was checked\."
    rf"|It used none of its tools in this run: besides what it was told, it had only the facts "
    rf"code collected on "
    rf"{_DAY}\."
    r"|Not one of its tools has anything to answer from in this project, so nothing it says was checked\."
    rf"|It names {_TOOLS}, but did not call it in this run: do not rely on that part\."
    rf"|It could not use {_TOOLS} in this run: not checked\."
    r"|It says that its tool calls were used up\. That is not so: it made \d+ of \d+\."
    rf"|In this run {_TOOLS} had an outage, for a time or for a part\."
    r"|\d+ claim\(s\) rated strong rest on no page opened with web\.read and not on two different "
    r"sites: treat "
    r"them as weak\."
    rf"|This answer rests on (?:no source|what {_TOOLS} answered in this run"
    rf"|no tool's answer, only on the facts code collected on {_DAY})\."
    rf"|[^()\n]{{1,60}} had no numbers for {_COVER}"
    rf"|[^()\n]{{1,60}} had numbers for only \d{{1,3}} of {_COVER} The first is from {_DAY} and "
    rf"the last from {_DAY}\."
    r")\)"
)


def with_notes(text: str, notes: Sequence[str], most: int) -> str:
    """``text`` with each of ``notes`` in brackets under the fixed line; the text is cut, never a note."""
    if not notes:
        return text
    said = "\n\n" + "\n".join([NOTES_HEAD, *(f"({note})" for note in notes)])
    return text[: max(1, most - len(said))] + said


def _is_head(line: str) -> bool:
    return line.strip(" \t\r*_>").replace("\u2019", "'") == NOTES_HEAD


def _is_known(line: str) -> bool:
    return _KNOWN.fullmatch(line.strip()) is not None


def split_notes(body: str) -> tuple[str, tuple[str, ...]]:
    """(the text, this app's notes without their brackets); ``body`` as it was when it holds none.

    Right under the fixed line every line in brackets is a note, wherever the line stands: a model that does a
    text again may copy it into the middle. Elsewhere only a known note is one, and only at the very end.
    """
    kept: list[str] = []
    notes: list[str] = []
    found = under = False  # a fixed line was seen; the next lines in brackets stand right under one
    near = False  # only blank lines and notes since the fixed line
    for line in body.split("\n"):
        said = line.strip()
        if _is_head(line):
            found = under = near = True
        elif near and ((under and said.startswith("(") and said.endswith(")")) or _is_known(line)):
            notes.append(said[1:-1])
        else:
            under = False
            near = near and not said
            kept.append(line)
    last: list[str] = []
    while kept and (_is_known(kept[-1]) or not kept[-1].strip()):
        said = kept.pop().strip()
        last += [said[1:-1]] if said else []
    if not found and not last:
        return body, ()
    return "\n".join(kept).rstrip(), (*reversed(last), *notes)


def split_claims(text: str, *, bare: bool = False) -> tuple[str, str]:
    """(the text, the list of claims after it with its heading); "" for a text that ends with none.

    Only under a heading that says "claims" and where they came from, with nothing but a list up to the end (a
    line "Sources: ..." may close it). "Claims" alone may be a part of an article, on insurance or the law: it
    counts only with ``bare``, for a reader of the text that takes nothing out of it.
    """
    lines = text.splitlines()
    for at in range(len(lines) - 1, 0, -1):
        found = _HEADING.fullmatch(lines[at].strip().strip("#*_ ").replace("**", ""))
        if found is None:
            continue
        after = [line for line in lines[at + 1 :] if line.strip()]
        draft = "\n".join(lines[:at]).rstrip()
        listed = bool(after) and all(
            _POINT.match(line) or (number and _SOURCES.match(line)) for number, line in enumerate(after)
        )
        if not draft.strip() or not listed or (found["sources"] is None and not bare):
            return text, ""
        return draft, "\n".join(lines[at:])
    return text, ""


__all__ = ["MARK", "NOTES_HEAD", "split_claims", "split_notes", "with_notes"]
