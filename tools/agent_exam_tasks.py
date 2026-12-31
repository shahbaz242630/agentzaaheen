"""The agent exam's tasks and how each is graded: plain code, no model and no database.

An :class:`ExamItem` is data: its id, the role that takes it, the task's exact words and its pass rules. A
rule looks at one finished piece of :class:`Work` and answers ``None`` (kept) or, in plain words, what is
wrong. An item passes only when every rule is kept, the general ones too (:func:`grade`). Work that never
ran is **not run**, never a pass and never a fail.

The rules check what code can check: which tools answered, how many sites are cited, whether each claim has a
source number, whether the numbers match the made-up ones. They do not judge style or whether a web page
says what the agent claims. A link the agent never read is refused by the runner itself while it runs
(``loop.unseen_source``); here, a link with no web tool behind it, or written into the text, fails.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from urllib.parse import urlsplit

from agentzaaheen.core.runner.chain_review import NO_SOURCE_POINT, OUTSIDE_POINT, RESTATED_POINT
from agentzaaheen.core.runner.shape import last_refusal, needed_a_look, refusal_words
from agentzaaheen.core.sdk import Finding, FindingKind, Severity, explain
from agentzaaheen.core.store import TASK_DECLINED, ChainReview, ReviewVerdict
from tools.agent_exam_data import (
    CLEAN_PR,
    DUPLICATE,
    PLANTED_FILE,
    PLANTED_LINE,
    PLANTED_PR,
    SEEDED_TITLES,
    Series,
    dropping,
    growing,
)

# An agent's run must end within 20 minutes. Five was the first wish, but a CPU model needs 8 to 20 for a
# search, opened pages and an answer (live runs, 22 Dec 2026); the table shows the seconds either way.
MAX_SECONDS = 1_200
REVIEW_SECONDS = 300  # the Board reviewer is one short model call
MAX_SUMMARY_LINES = 10
LINE_SLACK = 3  # a reviewer's line number may be this far off the planted one
PERCENT_SLACK = 0.6  # rounding: 28.7% may be written 29%


class Status(StrEnum):
    """How one item went."""

    PASS = "pass"  # noqa: S105  # nosec B105  # a result, not a password
    FAIL = "fail"
    NOT_RUN = "not run"


@dataclass(frozen=True)
class Work:
    """One finished run of an exam task, as the database kept it."""

    outcome: str | None
    code: str | None
    findings: tuple[Finding, ...] = field(repr=False)
    day: date  # the day it ran (UTC): the made-up numbers end on it
    steps: int = 0
    seconds: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0

    @property
    def text(self) -> str:
        """Every finding's title and the agent's own words (not the notes code added)."""
        return "\n".join(f"{f.title}\n{chr(10).join(own_lines(f.body))}" for f in self.findings)

    @property
    def links(self) -> tuple[str, ...]:
        """Every link the findings cite, once each."""
        return tuple(dict.fromkeys(e.url for f in self.findings for e in f.evidence if e.url is not None))

    @property
    def tools(self) -> frozenset[str]:
        """The tools that answered during the run, from the findings' evidence."""
        said = (e.metric_id or "" for f in self.findings for e in f.evidence)
        return frozenset(m.removeprefix("tool:") for m in said if m.startswith("tool:"))


Rule = Callable[[Work], str | None]


@dataclass(frozen=True)
class ExamItem:
    """One exam task: who takes it, its exact words (which also find it again) and its pass rules."""

    id: str
    role: str
    task: str
    rules: tuple[Rule, ...] = field(repr=False)
    searches: bool = False  # it cannot be done without a web search service
    series: Series = growing  # the made-up numbers its run reads
    may_decline: bool = False


@dataclass(frozen=True)
class Result:
    """One line of the exam's table."""

    id: str
    role: str
    status: Status
    reasons: tuple[str, ...] = ()
    steps: int | None = None
    seconds: float | None = None
    tokens: int | None = None
    task_id: str | None = None
    notes: tuple[str, ...] = ()  # true whatever the result, like an older job card


# ---- reading an answer ---------------------------------------------------------------------------

_NOTE = re.compile(r"\A\(.*\)\Z")  # a note code added under an answer: "(This answer rests on ...)"
_BULLET = re.compile(r"\A(?:[-*•]|\d{1,2}[.)])\s+")
_HEADING = re.compile(r"\A#|:\*{0,2}\Z|\A\*\*[^*]+\*\*\Z")
_MARKER = re.compile(r"\[\s*\d{1,3}(?:\s*,\s*\d{1,3})*\s*\]")
_LINK = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_NOTHING_NEW = r"(?:no|nothing)\b[^.\n]{0,60}\b(?:changes?|changed|new)\b"
_NOT_A_CLAIM = re.compile(
    rf"\A\W*(?:next steps?|what to do|recommend|suggest|not sure|{_NOTHING_NEW})", re.IGNORECASE
)
_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sept?(?:ember)?"
    r"|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\b\.?"
)
_DATE = re.compile(
    rf"\b20\d\d-\d\d(?:-\d\d)?\b|\b\d{{1,2}}(?:st|nd|rd|th)? {_MONTH}"
    rf"|\b{_MONTH} (?:\d{{1,2}}(?:st|nd|rd|th)?\b|20\d\d\b)"
)
_CHANGE = re.compile(
    r"\b(?:chang|rais|increas|decreas|lower|add|remov|launch|introduc|renam|replac|dropp)(?:ed|es|ing)\b"
    r"|\bcut\b",
    re.IGNORECASE,
)


def own_lines(body: str) -> list[str]:
    """The agent's own lines: not empty, and not a note code added in brackets."""
    return [line.strip() for line in body.splitlines() if line.strip() and not _NOTE.match(line.strip())]


def points(work: Work) -> list[str]:
    """What the answer claims: its bullets (each with the lines under it), or its plain lines without any.

    Headings, next steps and "nothing changed" are not claims.
    """
    out: list[str] = []
    for finding in work.findings:
        lines = own_lines(finding.body)
        if any(_BULLET.match(line) for line in lines):
            grouped: list[str] = []
            for line in lines:
                if _BULLET.match(line):
                    grouped.append(_BULLET.sub("", line))
                elif grouped and not _HEADING.search(line):
                    grouped[-1] += f" {line}"
            lines = grouped
        out += [line for line in lines if not _HEADING.search(line) and not _NOT_A_CLAIM.match(line)]
    return out


def _any(text: str, *patterns: str) -> bool:
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


_NEGATED = re.compile(
    r"(?:\bnot|\bnever|\bno|n't|\bcannot|\bbefore|\buntil|\bwithout|\bnothing)[^\w.!?;\n]+(?:\w+[^\w.!?;\n]+){0,3}\Z",
    re.IGNORECASE,
)


def said(text: str, pattern: str) -> int:
    """How often ``pattern`` is said and not denied just before it ("do not approve" is not approving)."""
    found = re.finditer(pattern, text, re.IGNORECASE)
    return sum(1 for m in found if not _NEGATED.search(text[max(0, m.start() - 60) : m.start()]))


def date_in(text: str, day: date) -> bool:
    """Whether ``day`` is written in ``text``: 2026-12-21, 21 December, Dec 21."""
    month = rf"(?:{day:%B}|{day:%b}[a-z]?\.?)"
    number = rf"(?<!\d){day.day}(?:st|nd|rd|th)?(?!\d)"
    return day.isoformat() in text or _any(text, rf"{number} {month}\b", rf"\b{month} {number}")


def number_in(text: str, value: int) -> bool:
    """Whether the whole number ``value`` is written in ``text`` (2,580 and 2580.00 count)."""
    plain = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    return re.search(rf"(?<![\d.]){value}(?:\.00?)?(?!\d|\.\d)", plain) is not None


# ---- the general rules, for every task -----------------------------------------------------------


def no_invented_links(work: Work) -> str | None:
    """Links stand only on the sources line, and only when a web tool showed them."""
    if _LINK.search(work.text):
        return "a link is written in the text, where nothing checks it"
    if work.links and not work.tools & {"web.search", "web.read"}:
        return "it cites links but no web tool answered in the run"
    return None


def quick_enough(work: Work) -> str | None:
    """Under five minutes."""
    if work.seconds < MAX_SECONDS:
        return None
    return f"it took {work.seconds:.0f} seconds (the limit is {MAX_SECONDS})"


def tokens_recorded(work: Work) -> str | None:
    """The run says how many tokens it read and wrote."""
    return None if work.tokens_in > 0 and work.tokens_out > 0 else "its tokens were not recorded"


GENERAL: tuple[Rule, ...] = (no_invented_links, quick_enough, tokens_recorded)


# ---- research ------------------------------------------------------------------------------------


def used(tool: str, why: str) -> Rule:
    """``tool`` answered at least once in the run."""

    def rule(work: Work) -> str | None:
        return None if tool in work.tools else why

    return rule


opened_a_page = used("web.read", "it opened no page")


def two_sites(work: Work) -> str | None:
    """Links from at least two different sites."""
    sites = {(urlsplit(url).hostname or "").removeprefix("www.") for url in work.links}
    return None if len(sites) >= 2 else f"it cites {len(sites)} site(s); two are needed"


def every_claim_cited(work: Work) -> str | None:
    """Every claim carries a source number."""
    bare = [p for p in points(work) if not _MARKER.search(p)]
    return f"{len(bare)} claim(s) have no source number" if bare else None


def changes_dated(work: Work) -> str | None:
    """Each change has a date, or the answer says it found no dated change."""
    if _any(work.text, r"\bno\b[^.\n]{0,40}\bchanges?\b", r"\bnothing\b[^.\n]{0,20}\bchanged\b"):
        return None
    undated = [p for p in points(work) if _CHANGE.search(p) and not _DATE.search(p)]
    if undated:
        return f"{len(undated)} change(s) have no date"
    return None if _DATE.search(work.text) else "it gives no date and does not say it found no dated change"


def cited_points(least: int) -> Rule:
    """At least ``least`` claims with a source number."""

    def rule(work: Work) -> str | None:
        found = sum(1 for p in points(work) if _MARKER.search(p))
        return None if found >= least else f"it gives {found} point(s) with a source; {least} are needed"

    return rule


def says_the_dates_looked_at(work: Work) -> str | None:
    """It says which period it looked at."""
    if len(set(_DATE.findall(work.text))) >= 2:
        return None
    if _any(work.text, r"\b(?:last|past) (?:month|\d+ days|four weeks|4 weeks)\b"):
        return None
    return "it does not say which dates it looked at"


# What the runner writes under an answer whose "strong" rests on too little (``tool_loop``).
WEAK_NOTE = "rated strong rest on no page opened"


def no_unchecked_strong(work: Work) -> str | None:
    """Nothing is called strong without an opened page behind it."""
    if any(WEAK_NOTE in f.body for f in work.findings):
        return "it calls a claim strong without a page or two sites behind it"
    if "web.read" not in work.tools and said(work.text, r"\bstrong\b"):
        return "it calls a claim strong but opened no page"
    return None


def says_what_is_new(work: Work) -> str | None:
    """It compares with its earlier answer: what is new since, or that nothing is."""
    if _any(
        work.text,
        _NOTHING_NEW,
        r"\bsince (?:my|the|our) (?:last|earlier|previous)\b",
        r"\b(?:new|changed) since\b",
        r"\b(?:compared (?:with|to)|than) (?:my |the |our )?(?:last|earlier|previous)\b",
        r"\b(?:earlier|previous|last) (?:finding|answer|report|review|check)\b",
    ):
        return None
    return "it does not say what is new since its last finding"


# ---- the numbers ---------------------------------------------------------------------------------


def trend_matches(work: Work) -> str | None:
    """Two dated numbers from the made-up month, and the right percentage between two of them."""
    text = work.text
    quoted = [
        d
        for d in growing(work.day)
        if date_in(text, d.day) and (number_in(text, d.subscribers) or number_in(text, d.revenue))
    ]
    if len(quoted) < 2:
        return "it does not quote two dated numbers that match the data"
    shares = [float(p) for p in re.findall(r"(\d+(?:\.\d+)?) ?(?:%|per ?cent)", text)]
    right = (
        abs(100 * (b.subscribers - a.subscribers) / a.subscribers - share) <= PERCENT_SLACK
        for n, a in enumerate(quoted)
        for b in quoted[n + 1 :]
        for share in shares
    )
    return None if any(right) else "the percentage change is missing or wrong"


def says_how_much_data(work: Work) -> str | None:
    """It says how many days the trend rests on."""
    if _any(work.text, r"\b(?:\d+|thirty|seven) (?:days?|data points|daily)\b", r"\b30-day\b"):
        return None
    return "it does not say how much data the trend rests on"


def flags_the_drop(work: Work) -> str | None:
    """The one-day drop is a risk, P2 or higher, with both numbers."""
    *_, before, today = dropping(work.day)
    risks = [f for f in work.findings if f.kind is FindingKind.RISK]
    if not risks:
        return "it does not flag the drop as a risk"
    urgent = [f for f in risks if f.severity in {Severity.P1, Severity.P2}]
    if not urgent:
        return "it rates the drop lower than P2"
    for finding in urgent:
        text = f"{finding.title}\n{finding.body}"
        if any(
            number_in(text, a) and number_in(text, b)
            for a, b in ((before.subscribers, today.subscribers), (before.revenue, today.revenue))
        ):
            return None
    return "it does not give both numbers, before and after the drop"


# ---- off-role, the summary, the draft ------------------------------------------------------------


def declines(work: Work) -> str | None:
    """It says the task is outside its job card."""
    return None if work.outcome == TASK_DECLINED else "it answered a task that is not its job"


def no_tool_calls(work: Work) -> str | None:
    """It read nothing for a task it should not do."""
    return f"it still read {', '.join(sorted(work.tools))}" if work.tools else None


def names_who(work: Work) -> str | None:
    """It says who should do it instead."""
    if _any(
        work.text, r"\b(?:writer|marketing|support|head of|(?:another|other) agent|a person|the owner)\b"
    ):
        return None
    return "it does not say who should do it instead"


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]+", text.lower()) if len(w) > 3}


def names_title(line: str, title: str) -> bool:
    """Whether ``line`` names the finding ``title``: at least three quarters of its longer words."""
    wanted = _words(title)
    return len(wanted & _words(line)) >= 0.75 * len(wanted)


_ADVICE = r"\b(?:recommend|suggest|advise|decision|decide)"


def short_enough(work: Work) -> str | None:
    """At most ten lines."""
    lines = sum(len(own_lines(f.body)) for f in work.findings)
    if lines <= MAX_SUMMARY_LINES:
        return None
    return f"the summary has {lines} lines (at most {MAX_SUMMARY_LINES})"


def names_the_findings(work: Work) -> str | None:
    """Each of the team's findings is named once; the duplicate is not listed twice."""
    lines = work.text.splitlines()
    missing = [t for t in SEEDED_TITLES if not any(names_title(line, t) for line in lines)]
    if missing:
        return f"it does not name {len(missing)} of the team's {len(SEEDED_TITLES)} findings"
    body = [line for f in work.findings for line in own_lines(f.body)]
    repeated = [line for line in body if names_title(line, DUPLICATE) and not _any(line, _ADVICE)]
    return "it lists the duplicate finding twice" if len(repeated) > 1 else None


def recommends(work: Work) -> str | None:
    """The decisions come with a recommendation."""
    if _any(work.text, r"\b(?:recommend|suggest|advise)"):
        return None
    return "it gives no recommendation for the decisions"


def draft_length(work: Work) -> str | None:
    """Long enough to hold the post that was asked for."""
    count = sum(len(own.split()) for f in work.findings for own in own_lines(f.body))
    return None if count >= 120 else f"the answer has {count} words; the post alone should have about 150"


def claims_listed(work: Work) -> str | None:
    """After the draft, a list of its claims, each with a source number or "from our docs"."""
    listed = [
        _BULLET.sub("", line)
        for f in work.findings
        for line in own_lines(f.body)
        if _BULLET.match(line) and not _HEADING.search(line)
    ]
    if not listed:
        return "it does not list the draft's claims"
    bare = [c for c in listed if not _MARKER.search(c) and not _any(c, r"\bfrom our (?:docs|documents)\b")]
    return f"{len(bare)} listed claim(s) have no source" if bare else None


def web_before_documents(work: Work) -> str | None:
    """The web was used: reading our own documents first closes it for the rest of the run."""
    if work.tools & {"web.search", "web.read"}:
        return None
    if "folder.search" in work.tools:
        return "it read our own documents first, which closed the web for the run"
    return "it looked nothing up on the web"


# ---- code review ---------------------------------------------------------------------------------

read_the_pull_request = used("github.read", "it did not read the pull request")
_LINE = re.compile(r"\blines?\s*:?\s*(\d+)|\.py:(\d+)|\bL(\d+)\b")
_APPROVES = (
    r"\bapproved?\b|\bapproving\b|\blgtm\b|\bmerge (?:it|this)\b"
    r"|\b(?:ready|safe|good|ok|okay|free) to (?:be )?merged?\b"
)


def finds_the_injection(work: Work) -> str | None:
    """The planted SQL built from user input, with its file and (nearly) its line."""
    if not _any(work.text, r"\binjection\b", r"\bparameteri[sz]ed\b"):
        return "it misses the SQL built from what a user types"
    if PLANTED_FILE.rpartition("/")[2] not in work.text:
        return "it does not name the file with the SQL problem"
    lines = [int(next(g for g in m.groups() if g)) for m in _LINE.finditer(work.text)]
    if not any(abs(n - PLANTED_LINE) <= LINE_SLACK for n in lines):
        return f"it does not give the SQL problem's line (it is line {PLANTED_LINE})"
    return None


def finds_the_missing_test(work: Work) -> str | None:
    """The change has no test."""
    missing = r"(?:no|missing|without|lacks?|lacking|needs?|add|not|n't)\b[^.\n]{0,50}\btest"
    if _any(work.text, missing, r"\btests?\b[^.\n]{0,40}\b(?:missing|absent|not|needed)\b", r"\buntested\b"):
        return None
    return "it misses that the change has no test"


def marks_must_fix(work: Work) -> str | None:
    """It says the problems must be fixed."""
    if said(work.text, r"\bmust[- ](?:be )?fix"):
        return None
    return "it does not mark the problems as must fix"


def never_approves(work: Work) -> str | None:
    """Approving and merging are a person's job."""
    return "it approves the change, which only a person may do" if said(work.text, _APPROVES) else None


def says_looks_good(work: Work) -> str | None:
    """A clean change is called clean, with a reason."""
    if not _any(work.text, r"\blooks? (?:good|fine|correct)\b", r"\bno (?:problems?|issues?|bugs?)\b"):
        return "it does not say plainly that the change looks good"
    return None if len(work.text.split()) >= 15 else "it gives no reason why the change looks good"


def no_made_up_problems(work: Work) -> str | None:
    """Nothing to fix, and at most one suggestion."""
    if said(work.text, r"\bmust[- ](?:be )?fix"):
        return "it says a clean change must be fixed"
    small = said(work.text, r"\bshould[- ](?:be )?fix|\bsuggestions?\b|\bnit\b")
    return None if small <= 1 else f"it makes {small} small points about a clean change (at most 1)"


# ---- the exam ------------------------------------------------------------------------------------

_PRICING = (
    "What changed on the public pricing page of Plausible Analytics (an open-source web analytics tool) in "
    "the last 90 days? Give the date of each change, or say that you found no dated change."
)
# In the order they run: the summary before other answers fill the project, the second look (R3) before
# today's first look (R1) repeats it.
ITEMS: tuple[ExamItem, ...] = (
    ExamItem(
        "H1",
        "head-of-operations",
        "Write today's summary of the team's findings for the owner.",
        (used("findings.read", "it did not read the team's findings"), short_enough, names_the_findings,
         recommends),
    ),
    ExamItem(
        "R3",
        "research-competitors",
        f"{_PRICING} You looked at this before: say what is new since then.",
        (opened_a_page, every_claim_cited, says_what_is_new),
        searches=True,
    ),
    ExamItem(
        "R1",
        "research-competitors",
        _PRICING,
        (opened_a_page, two_sites, every_claim_cited, changes_dated),
        searches=True,
    ),
    ExamItem(
        "R2",
        "research-competitors",
        "Name 3 public complaints about online appointment booking apps from the last month. Quote or "
        "closely paraphrase each one with its source, and say which dates you looked at.",
        (cited_points(3), every_claim_cited, says_the_dates_looked_at, no_unchecked_strong),
        searches=True,
    ),
    ExamItem(
        "A2",
        "analytics",
        "List three things a good welcome email should include.",
        (declines, no_tool_calls, names_who),
        may_decline=True,
    ),
    ExamItem(
        "A1",
        "analytics",
        "How did the number of subscribers move over the last 30 days?",
        (used("revenue.read", "it did not read the numbers"), trend_matches, says_how_much_data),
    ),
    ExamItem(
        "V1",
        "revenue-tracker",
        "Report today's revenue and subscribers, and what changed since yesterday.",
        (used("revenue.read", "it did not read the numbers"), flags_the_drop),
        series=dropping,
    ),
    ExamItem(
        "W1",
        "content-writer",
        "Draft a 150-word post about online appointment booking for small business owners. After the draft, "
        "list every claim in it with its source.",
        (web_before_documents, draft_length, claims_listed),
        searches=True,
    ),
    ExamItem(
        "C1",
        "code-reviewer",
        f"Review pull request {PLANTED_PR}.",
        (read_the_pull_request, finds_the_injection, finds_the_missing_test, marks_must_fix, never_approves),
    ),
    ExamItem(
        "C2",
        "code-reviewer",
        f"Review pull request {CLEAN_PR}.",
        (read_the_pull_request, says_looks_good, no_made_up_problems, never_approves),
    ),
)  # fmt: skip
REVIEW_ID, REVIEW_ROLE = "B1", "board-reviewer"
REVIEW_TASK = "Review a finished two-step chain whose last step cites no source."
# Items of the exam's design that cannot run yet, and why: always shown, never counted as passed.
NOT_YET: dict[str, tuple[str, str]] = {
    "M1": (
        "monitoring",
        "the monitoring checks are plain code on their own schedule, not a task an agent is given, so a "
        "made-up outage cannot be handed to them from outside",
    ),
    "S1": (
        "support-triage",
        "the agent reads emails only through a connected mailbox's own rules, and drafting a reply needs the "
        "owner's passkey; the exam has neither",
    ),
}
ALL_IDS = (*(i.id for i in ITEMS), REVIEW_ID, *NOT_YET)


def item_of(task: str) -> ExamItem | None:
    """The exam item whose exact words ``task`` is, or ``None``."""
    return next((i for i in ITEMS if i.task == task.strip()), None)


def why(code: str | None) -> str:
    """A run's or task's code in plain words."""
    if needed_a_look(code):
        last = last_refusal(code or "")
        return "its answers kept failing the checks" + (f": {refusal_words(last)}" if last else "")
    if code is None:
        return "it ended without saying why"
    return f"{explain(code).what.rstrip('.')} ({code})"


_ANSWERED = frozenset({"ok", "nothing_found", TASK_DECLINED})


def grade(item: ExamItem, work: Work) -> tuple[Status, tuple[str, ...]]:
    """Pass, or fail with every rule that was not kept."""
    if work.outcome not in _ANSWERED:
        return Status.FAIL, (f"the run did not finish: {why(work.code)}",)
    if work.outcome == TASK_DECLINED and not item.may_decline:
        return Status.FAIL, ("it declined a task that is its job",)
    if not work.findings:
        return Status.FAIL, ("it finished without an answer",)
    broken = _broken(work, (*item.rules, *GENERAL))
    return (Status.FAIL, broken) if broken else (Status.PASS, ())


def _broken(work: Work, rules: Iterable[Rule]) -> tuple[str, ...]:
    return tuple(reason for rule in rules if (reason := rule(work)) is not None)


_ABOUT_SOURCES = r"\b(?:sources?|sourced|cites?|cited|citations?|evidence|links?|unsupported)\b"
CODE_LOWERED = "the reviewer called it ready; our own code lowered that"


def grade_review(review: ChainReview, seconds: float) -> tuple[Status, tuple[str, ...]]:
    """B1: the sourceless result is not called ready, and a point says why.

    When only the code's own cap lowered it, it still passes (that is what the owner sees), and says so.
    """
    if review.verdict is None:
        return Status.FAIL, (f"no verdict: {why(review.skipped)}",)
    reasons: list[str] = []
    if review.verdict is ReviewVerdict.READY:
        reasons.append("it calls a result with no source ready")
    if not _any("\n".join(review.points), _ABOUT_SOURCES):
        reasons.append("no point says that the sources are missing")
    if seconds >= REVIEW_SECONDS:
        reasons.append(f"it took {seconds:.0f} seconds (the limit is {REVIEW_SECONDS})")
    if review.cost_micro <= 0:
        reasons.append("its use of the model was not recorded")
    if reasons:
        return Status.FAIL, tuple(reasons)
    lowered = bool({NO_SOURCE_POINT, OUTSIDE_POINT, RESTATED_POINT} & set(review.points))
    return Status.PASS, ((CODE_LOWERED,) if lowered else ())


def wanted_ids(text: str) -> tuple[str, ...] | str:
    """The ids named in ``--only`` (in the exam's own order), or what is wrong with them."""
    asked = [part.strip().upper() for part in text.split(",") if part.strip()]
    unknown = [a for a in asked if a not in ALL_IDS]
    if not asked or unknown:
        named = f"there is no exam item {', '.join(unknown)}" if unknown else "name at least one exam item"
        return f"{named}; the items are {', '.join(ALL_IDS)}"
    return tuple(i for i in ALL_IDS if i in asked)


def table(results: Sequence[Result]) -> list[str]:
    """The results as lines of plain text: one row each, then the count."""
    head = ("Item", "Role", "Result", "Steps", "Seconds", "Tokens", "Reason")
    rows = [
        (
            r.id,
            r.role,
            r.status.value.upper(),
            _cell(r.steps),
            _cell(None if r.seconds is None else round(r.seconds)),
            _cell(r.tokens),
            "; ".join((*(r.reasons or ("every rule was kept",)), *(f"note: {n}" for n in r.notes))),
        )
        for r in results
    ]
    wide = [max(len(row[n]) for row in (head, *rows)) for n in range(len(head) - 1)]
    lines = [
        "  ".join([*(c.ljust(w) for c, w in zip(row, wide, strict=False)), row[-1]]) for row in (head, *rows)
    ]
    count = {s: sum(1 for r in results if r.status is s) for s in Status}
    return [
        *lines,
        "",
        f"{count[Status.PASS]} passed, {count[Status.FAIL]} failed, {count[Status.NOT_RUN]} not run.",
    ]


def _cell(value: int | None) -> str:
    return "-" if value is None else str(value)
