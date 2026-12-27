"""What a made-up business is written down as. Words and clock times only; ``story`` works out the rest.

Every time is "the last 02:30 that is over" (and so many days before it), so a desk opened at any hour of
any day finds work that is a few hours old. Counts, spend, days and states are never written here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

type Json = dict[str, Any]
type Tone = Literal["ok", "info", "warn", "alert"]
type Verdict = Literal["ready", "needs_changes", "do_not_use"]
# ``board``: the Board accepted it itself; ``None``: it waits for the owner.
type Decision = Literal["accepted", "set_aside", "board"] | None

WEEK = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
WORKDAYS = WEEK[:5]
SAMPLE_MODEL = "a private model (made up)"


@dataclass(frozen=True)
class When:
    """The last ``time`` (Dubai) that is over, ``days`` days before it."""

    days: int
    time: str


@dataclass(frozen=True)
class Every:
    """A schedule: a local time and its weekdays."""

    time: str
    days: tuple[str, ...] = WEEK


@dataclass(frozen=True)
class Answer:
    """What an agent handed in, and what it read for it."""

    title: str
    body: str
    sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class Review:
    """The Board reviewer's note."""

    verdict: Verdict
    summary: str
    points: tuple[str, ...] = ()


@dataclass(frozen=True)
class Round:
    """A try the Board sent back, and why."""

    answer: Answer
    review: Review


@dataclass(frozen=True)
class Work:
    """One scheduled run that ended: the newest (``back`` 0) or one before it."""

    answers: tuple[Answer, ...]  # one per step of a chain; one for an agent by itself
    review: Review
    back: int = 0
    decision: Decision = None
    earlier: tuple[Round, ...] = ()  # newest first
    unseen: bool = False


@dataclass(frozen=True)
class Asked:
    """A task the owner gave by hand. ``code``: why it could not finish."""

    words: str
    at: When
    answer: Answer | None = None
    code: str | None = None
    unseen: bool = False


@dataclass(frozen=True)
class Agent:
    """One agent: who it is, when it works and what it made. Costs are in tenths of a US cent a run."""

    role: str
    title: str
    cap: int  # US cents a month
    cost: int
    minutes: int = 6
    every: Every | None = None
    task: str = ""  # its standing task
    works: tuple[Work, ...] = ()
    asked: tuple[Asked, ...] = ()
    on: bool = True
    model: str = SAMPLE_MODEL


@dataclass(frozen=True)
class Chain:
    """Agents one after another."""

    key: str
    name: str
    task: str
    steps: tuple[str, ...]  # role ids
    every: Every
    works: tuple[Work, ...]


@dataclass(frozen=True)
class Proposal:
    """One thing an agent wants to do outside; nothing goes before a yes."""

    key: str
    role: str
    server: str
    tool: str
    arguments: Mapping[str, Any]
    at: When
    status: Literal["proposed", "sent", "failed", "rejected"] = "proposed"
    held: bool = False
    outside: bool = False  # made after reading outside text
    outcome: str | None = None


@dataclass(frozen=True)
class Correction:
    """One thing that was corrected: what a lesson rests on."""

    kind: Literal["edit", "reject", "review"]
    at: When
    before: str | None = None
    after: str | None = None
    points: tuple[str, ...] = ()
    verdict: str | None = None


@dataclass(frozen=True)
class Lesson:
    """Something learned from corrections, or taught by a person."""

    key: str
    role: str
    text: str
    kind: Literal["draft.edited", "draft.rejected", "chain.review", "person.taught"]
    corrections: tuple[Correction, ...] = ()
    status: Literal["candidate", "active", "off"] = "candidate"
    since: When | None = None  # when it was accepted
    helped: int = 0
    corrected: int = 0  # work corrected after it
    retire: bool = False


@dataclass(frozen=True)
class Say:
    """One message, ``after`` so many minutes. ``role`` ``None``: the owner."""

    role: str | None
    text: str
    after: int = 0
    asks: bool = False


@dataclass(frozen=True)
class Talk:
    """One conversation on the message board."""

    key: str
    channel: str
    at: When
    says: tuple[Say, ...]


@dataclass(frozen=True)
class Number:
    """One number on a card. ``step``: how much it grew each day; ``swing``: how much it wavers."""

    label: str
    kind: Literal["count", "AED", "USD"]
    now: int
    step: int = 0
    swing: int = 0
    detail: str | None = None


@dataclass(frozen=True)
class Flag:
    """Something a check found, from ``since`` until ``until`` (still so when ``None``)."""

    text: str
    since: When
    tone: Tone = "warn"
    until: When | None = None


@dataclass(frozen=True)
class CardOf:
    """One Overview card."""

    key: str
    title: str
    source: str
    numbers: tuple[Number, ...]
    flags: tuple[Flag, ...] = ()
    notes: tuple[tuple[str, When], ...] = ()  # good news, with its time


@dataclass(frozen=True)
class Outage:
    """A page that did not answer for a while."""

    page: str
    at: When
    minutes: int


@dataclass(frozen=True)
class Advice:
    """What the scout said about one role."""

    role: str
    yes: bool
    reason: str
    files: tuple[str, ...] = ()


@dataclass(frozen=True)
class Scout:
    """The scout's report and the brief the owner approved."""

    summary: str
    advice: tuple[Advice, ...]
    brief: str
    documents: tuple[str, ...]
    at: When
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Provider:
    """An outside service found in the code."""

    key: str
    name: str
    category: str
    evidence: tuple[str, ...]


@dataclass(frozen=True)
class Folder:
    """A connected folder and its text files by path; ``blocked`` names are never opened."""

    path: str
    setting: Literal["local_only", "our_server"]
    files: Mapping[str, str]
    blocked: tuple[str, ...] = ()
    passages: tuple[When, ...] = ()  # when a short passage went to the private model


@dataclass(frozen=True)
class Slip:
    """One thing that went wrong and was dealt with, for the logs."""

    at: When
    event: str
    component: str
    what: str
    why: str
    then: str
    level: Literal["warning", "error"] = "warning"
    role: str | None = None


@dataclass(frozen=True)
class Business:
    """All that is made up about one business."""

    id: str
    name: str
    summary: str
    cap: int  # US cents a month for all its agents
    agents: tuple[Agent, ...]
    chains: tuple[Chain, ...]
    proposals: tuple[Proposal, ...]
    lessons: tuple[Lesson, ...]
    talks: tuple[Talk, ...]
    cards: tuple[CardOf, ...]
    outages: tuple[Outage, ...]
    pages: int  # addresses the uptime check looks at
    scout: Scout
    repo: str
    languages: Mapping[str, int]  # bytes
    providers: tuple[Provider, ...]
    folders: tuple[Folder, ...]
    slips: tuple[Slip, ...] = field(default=())
