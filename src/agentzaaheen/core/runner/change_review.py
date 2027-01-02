"""Whether a review of proposed changes says where its problems stand, and judges only what it opened.

Trial of 2 Jan 2027: the Code Reviewer wrote that a pull request "appears to contain the same flaws" though
it never opened it, and told of problems with no file and line. What ``github.read`` showed in the run says
both (:func:`changes_in`): which pull requests were opened and listed, and each line with its number. So:

- a verdict on a change that was not opened, or a serious finding with neither a line nor quoted code, sends
  the answer back once, in one message (:func:`ask`);
- code itself adds what it knows (:func:`notes`): the line of quoted code, the open changes left unread, and
  that no changed file is a test.

A run that also read the team's findings is left alone: it may pass on what another agent opened.
These read words only: whether a problem is real stays the reviewer's.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from agentzaaheen.core.sdk.code_lines import is_code_file, is_test_file

GITHUB_READ = "github.read"  # core.api.connector_reads', whose words are read here
TEAM_READ = "findings.read"
MAX_NAMED = 10  # unread changes named in a note
MAX_TITLES = 3  # findings named in the question
MAX_PLACES = 4  # lines of quoted code given on one finding
MAX_SAME = 2  # places the same code may stand in and still be told
MAX_SPAN = 200  # lines of a span ("lines 12-14") that count as named
MAX_QUOTE = 60  # of quoted code repeated in a note
_CALL = "\ue001"  # around what a call asked for; taken out of every answer, so no text can hold it
_DIGITS = "\ue010\ue011\ue012\ue013\ue014\ue015\ue016\ue017\ue018\ue019"
# The call's own number is no figure the tool answered with, so it is kept in signs that no check reads.
_HIDE, _SHOW = str.maketrans("0123456789", _DIGITS), str.maketrans(_DIGITS, "0123456789")
_OTHER = "-"  # a call for something else than the list or one pull request
_OPENED = re.compile(r"Project: [^\n]{1,300}, pull request #(\d{1,8}): (?:open|closed|merged), from ")
_LISTED = re.compile(r"Open pull requests, the last updated first \([^\n]{1,60}:((?:\n- #[^\n]*)+)")
_LISTED_ONE = re.compile(r"^- #(\d{1,8}) \(updated ", re.MULTILINE)
_FILES = re.compile(r"^Changed files: \d+ \((all listed)?", re.MULTILINE)
_FILE = re.compile(r"--- (\S[^\n]*) \(\w+, \+\d+ -\d+\)")
_LINE = re.compile(r"(\d{1,9}) [+ ](.*)")
# A name with spaces, or of many words, could be a sentence of its author's.
_PLAIN_PATH = re.compile(r"[\w@.+~/()\[\]$-]{1,120}")
MAX_WORDS = 12  # of a path that a note of ours repeats

_SENTENCE = re.compile(r"(?<=[.;!?])\s+|\n+")
_NUMBER = re.compile(
    r"(\b(?:PRs?|pull requests?)\s{0,3}(?:number\s)?)?(?<![\w/&])#?(\d{1,8})\b", re.IGNORECASE
)
_JUDGES = re.compile(
    r"\b(?:appears?|seems?) to (?:also )?(?:contain|have|introduce|include|expose|break|leak|share|suffer)\b"
    r"|\b(?:exposes?|leaks?|breaks?|suffers?)\b"
    r"|\b(?:same|contains?|introduces?|has|have) (?:\w+ ){0,3}"
    r"(?:flaws?|issues?|vulnerabilit(?:y|ies)|problems?|risks?|bugs?|faults?)\b"
    r"|\b(?:contains?|introduces?|has|have) (?:\w+[ -]){0,3}"
    r"(?:injections?|backdoors?|(?:security )?holes?|leaks?"
    r"|weakness(?:es)?|regressions?|race conditions?)\b"
    r"|\b(?:contains?|introduces?|has|have|adds?) (?:\w+ ){0,2}"
    r"(?:hard-?coded|leaked|exposed|plain[- ]?text) (?:\w+ )?"
    r"(?:passwords?|secrets?|tokens?|credentials?|keys?)\b"
    r"|\bvulnerable\b|\bsafe to merge\b|\b(?:is|are|looks?) (?:safe|fine|good|correct|ok(?:ay)?)\b"
    r"|\b(?:can|should|must) be (?:merged|approved|blocked|fixed)\b"
    r"|\b(?:no|missing|lacks?|without) (?:\w+ )?(?:tests?|bugs?|issues?|problems?|flaws?)\b",
    re.IGNORECASE,
)
# "Like PR 40, this change ...": another change is named only to compare with it.
_COMPARED = re.compile(
    r"\b(?:like|unlike|than|as|similar to|compared (?:to|with)) (?:in )?(?:PRs?|pull requests?)?\s?#?\d{1,8}"
    r"(?:(?:, | and | or )#?\d{1,8})*\b",
    re.IGNORECASE,
)
# "The same flaws as #41" is a verdict on both.
_SHARED = re.compile(
    r"\b(?:same|similar|identical) (?:\w+ ){0,3}"
    r"(?:flaws?|issues?|vulnerabilit(?:y|ies)|problems?|risks?|bugs?|faults?)\b|\b(?:flaws?|issues?|vulnerabilit(?:y|ies)|problems?|risks?|bugs?|faults?)"
    r" (?:like|as)\b",
    re.IGNORECASE,
)
# It says that the change was not read, when it was, or what is to come: no verdict of this run.
_NO_VERDICT = re.compile(
    r"\b(?:not|never|cannot|without|yet|unread|unreviewed|unopened|unknown|unconfirmed|next|still|remaining|if"
    r"|whether|before|earlier|previous(?:ly)?|last (?:run|review|week|time)|yesterday|already|titled?"
    r"|\d{4}-\d\d-\d\d)\b|n['\u2019]t\b",
    re.IGNORECASE,
)
_PLACED = re.compile(r"\blines?\s{0,3}#?\d|\.[a-z]{1,6}[:#]L?\d|\bL\d{1,6}\b", re.IGNORECASE)
_LINE_SAID = re.compile(
    r"(?:\blines?\s{0,3}#?|\.[a-z]{1,6}[:#]L?|\bL)(\d{1,6})(?:\s?(?:-|to|and|,)\s?(\d{1,6}))?", re.IGNORECASE
)
_NO_LINE = re.compile(  # problems that stand in no changed line
    r"\b(?:tests?|untested|coverage|checks?|workflows?|builds?|CI|description|unread"
    r"|not (?:read|opened|reviewed)|size|too (?:large|big))\b",
    re.IGNORECASE,
)
_MISSING = re.compile(r"\b(?:missing|no|lacks?|without)\b", re.IGNORECASE)  # it stands in no line
_TESTS = re.compile(r"\b(?:un)?test(?:s|ed|ing)?\b|\bcoverage\b", re.IGNORECASE)
# Short names too, or the next pair would be read from the wrong mark.
_QUOTED = re.compile(r"`([^`\n]{1,300})`")
_FENCED = re.compile(r"```[\w+#-]{0,15}\n([^`]*)```")
_CODE_SIGN = re.compile(r"[()=\[\]{};'\"<>]")


@dataclass(frozen=True)
class Changes:
    """What ``github.read`` showed in a run; empty when it opened no pull request."""

    opened: tuple[int, ...] = ()
    listed: tuple[int, ...] = ()  # the open ones, the last updated first
    lines: tuple[tuple[str, int, str], ...] = ()  # file, number in the new file, the line with single spaces
    untested: tuple[int, ...] = ()  # opened ones that change code and no test file

    def unread(self) -> tuple[int, ...]:
        """The open pull requests that were listed and not opened."""
        return tuple(n for n in self.listed if n not in self.opened)


@dataclass(frozen=True)
class Told:
    """One finding of an answer. ``serious``: a risk or an incident, or rated above P3."""

    title: str
    body: str
    serious: bool


def called(tool: str, args: Mapping[str, object], text: str) -> str:
    """``text`` as the run keeps it, for the code host's tool under its call: which change that answer is of.

    What a pull request says is anybody's words and could copy our own lines; its call can not be faked.
    """
    if tool != GITHUB_READ:
        return text
    asked = str(args.get("pr", _OTHER)).translate(_HIDE) if args else ""
    return f"{_CALL}{asked}{_CALL}\n{text.replace(_CALL, '')}"


def changes_in(shown: Mapping[str, str]) -> Changes:
    """What the run was shown of proposed changes; nothing for a run that passes on others' findings."""
    _, *parts = shown.get(GITHUB_READ, "").split(_CALL)
    opened: list[int] = []
    listed: list[int] = []
    lines: list[tuple[str, int, str]] = []
    untested: list[int] = []
    for call, said in zip(parts[::2], parts[1::2], strict=True):
        number = int(asked) if (asked := call.translate(_SHOW)).isdecimal() else None
        head = _OPENED.search(said)  # the first one is ours: it stands above what people wrote
        if not call and (block := _LISTED.search(said)) is not None:
            listed += [int(n) for n in _LISTED_ONE.findall(block[1])]
        if (
            head is None or number is None or int(head[1]) != number
        ):  # the list, a file, or no such pull request
            continue
        opened.append(number)
        paths, found, whole = _changed(said[head.end() :])
        lines += found
        if whole and any(map(is_code_file, paths)) and not any(map(is_test_file, paths)):
            untested.append(number)
    if not opened or TEAM_READ in shown:
        return Changes()
    return Changes(
        tuple(dict.fromkeys(opened)),
        tuple(dict.fromkeys(listed)),
        tuple(dict.fromkeys(lines)),
        tuple(dict.fromkeys(untested)),
    )


def _changed(part: str) -> tuple[list[str], list[tuple[str, int, str]], bool]:
    """The changed files of one pull request, their numbered lines, and whether every file was listed.

    Only what follows the last "Changed files:": a description, which anyone may write, stands before it.
    """
    starts = list(_FILES.finditer(part))
    paths: list[str] = []
    lines: list[tuple[str, int, str]] = []
    for line in part[starts[-1].end() :].split("\n") if starts else ():
        head = _FILE.match(line)
        if head is not None:
            paths.append(head[1])
        elif paths and (numbered := _LINE.match(line)) is not None:
            lines.append((paths[-1], int(numbered[1]), _plain(numbered[2])))
    return paths, lines, bool(starts and starts[-1][1])


def _plain(code: str) -> str:
    return " ".join(code.split())


def _numbers(text: str, known: Sequence[int]) -> list[int]:
    """The pull requests ``text`` names: "PR 40", or "#40" when that one is known."""
    return [
        int(n) for word, n in _NUMBER.findall(text)
        if word or (int(n) in known and f"#{n}" in text)
    ]  # fmt: skip


def judged(finding: Told, seen: Changes) -> tuple[int, ...]:
    """The pull requests ``finding`` passes a verdict on though the run did not open them."""
    if not seen.opened:
        return ()
    about = [n for n in _numbers(finding.title, seen.listed) if n not in seen.opened]
    alone = bool(about) and not any(n in seen.opened for n in _numbers(finding.title, seen.listed))
    found: list[int] = []
    for sentence in (finding.title, *_SENTENCE.split(finding.body)):
        if _JUDGES.search(sentence) and not _NO_VERDICT.search(sentence):
            own = sentence if _SHARED.search(sentence) else _COMPARED.sub(" ", sentence)
            named = _numbers(own, seen.listed)
            found += [n for n in named if n not in seen.opened]
            found += about if alone or not named else []  # "this one has the same flaws as #41"
    return tuple(dict.fromkeys(found))


def _quotes(body: str) -> list[str]:
    """The code quoted in ``body``, a line at a time, without the marks of a patch."""
    fenced = [line.lstrip("+") for block in _FENCED.findall(body) for line in block.split("\n")]
    quoted = (_plain(text) for text in (*_QUOTED.findall(body), *fenced))
    return list(dict.fromkeys(q for q in quoted if len(q) >= 6 and _CODE_SIGN.search(q)))


def _places(quote: str, seen: Changes) -> list[tuple[str, int]]:
    """Where ``quote`` stands in the lines shown; none when it stands in too many to say which is meant."""
    at = [(path, number) for path, number, line in seen.lines if quote in line]
    return at if len(at) <= MAX_SAME else []


def _lines_said(text: str) -> set[int]:
    """The line numbers ``text`` gives, those inside a short span ("lines 12-14") too."""
    found: set[int] = set()
    for first, last in _LINE_SAID.findall(text):
        start, end = int(first), int(last or first)
        found |= {start, end}
        if end - start <= MAX_SPAN:
            found.update(range(start, end))
    return found


def _names_file(text: str, seen: Changes) -> bool:
    """Whether ``text`` names a changed file, by its path or its own name."""
    names = {name for path, _, _ in seen.lines for name in (path, path.rpartition("/")[2])}
    return any(re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", text) for name in names)


def _nowhere(finding: Told, seen: Changes) -> bool:
    """Whether ``finding`` is a problem in a change the run opened and does not say where it stands."""
    about = _numbers(finding.title, seen.listed)
    if not finding.serious or not seen.lines or _NO_LINE.search(finding.title):
        return False
    if about and not any(n in seen.opened for n in about):
        return False
    if _MISSING.search(finding.title) and _names_file(f"{finding.title}\n{finding.body}", seen):
        return False
    return _PLACED.search(finding.body) is None and not any(_places(q, seen) for q in _quotes(finding.body))


def ask(findings: Sequence[Told], seen: Changes) -> str:
    """What the run is told, once; "" when nothing is wrong."""
    words: list[str] = []
    guessed = list(dict.fromkeys(n for finding in findings for n in judged(finding, seen)))
    if guessed:
        named = ", ".join(f"#{n}" for n in guessed[:MAX_TITLES])
        words.append(
            f"You did not open pull request {named} in this run, but your answer judges it. Open it "
            f'({{"pr": {guessed[0]}}}) and say what it shows, or say only that it was not read.'
        )
    bare = [f'"{finding.title}"' for finding in findings if _nowhere(finding, seen)]
    if bare:
        words.append(
            f"Say where each problem stands: {', '.join(bare[:MAX_TITLES])}. Name the file, the number shown "
            "before the changed line, and quote that line."
        )
    if not words:
        return ""
    return " ".join((*words, "Give the whole answer again with this put right and everything else kept."))


def notes(findings: Sequence[Told], seen: Changes) -> list[tuple[str, ...]]:
    """For each finding, what code knows of the changes and the answer leaves out or has wrong."""
    found = [[*_guess_note(f, seen), *_line_note(f, seen)] for f in findings]
    said = "\n".join(f"{f.title}\n{f.body}" for f in findings)
    if found and seen.untested and not _TESTS.search(said):
        named = ", ".join(f"#{n}" for n in seen.untested)
        found[0].append(f"None of the changed files of pull request {named} is a test file.")
    unread = seen.unread()
    unsaid = set(unread) - _said_unread(said, seen)
    if found and unsaid:
        more = f" and {len(unread) - MAX_NAMED} more" if len(unread) > MAX_NAMED else ""
        found[0].append(
            f"Open and not read in this run: {', '.join(f'#{n}' for n in unread[:MAX_NAMED])}{more}."
        )
    return [tuple(one) for one in found]


def _said_unread(text: str, seen: Changes) -> set[int]:
    """The pull requests the answer itself says were not read."""
    return {
        n for sentence in _SENTENCE.split(text) if _NO_VERDICT.search(sentence)
        for n in _numbers(sentence, seen.listed)
    }  # fmt: skip


def _guess_note(finding: Told, seen: Changes) -> list[str]:
    named = ", ".join(f"#{n}" for n in judged(finding, seen)[:MAX_NAMED])
    if not named:
        return []
    return [f"It judges pull request {named}, which was not opened in this run: do not rely on that part."]


def _shown_path(path: str) -> str:
    """``path`` as a note of ours may say it: anybody may name a file, also with a whole sentence."""
    words = len(re.findall(r"[^\W_]+", path))
    return path if words <= MAX_WORDS and _PLAIN_PATH.fullmatch(path) else "a changed file"


def _line_note(finding: Told, seen: Changes) -> list[str]:
    """The lines of quoted code that the finding gives no number for, or another one."""
    whole = _lines_said(finding.body)
    beside = [(_plain(line), _lines_said(line)) for line in finding.body.split("\n")]
    told: list[str] = []
    for quote in _quotes(finding.body):
        places = _places(quote, seen)
        near = next((said for line, said in beside if quote in line and said), whole)
        if places and not any(number in near for _, number in places):
            short = quote if len(quote) <= MAX_QUOTE else f"{quote[:MAX_QUOTE]}..."
            told.append(
                f"`{short}` is "
                + " and ".join(f"line {number} of {_shown_path(path)}" for path, number in places)
            )
    return [f"In the change, {'; '.join(told[:MAX_PLACES])}."] if told else []


__all__ = ["Changes", "Told", "ask", "called", "changes_in", "judged", "notes"]
