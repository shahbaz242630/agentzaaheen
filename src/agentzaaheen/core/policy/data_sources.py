"""What an agent's data tools can answer in its own project, worked out by code before it works (31 Dec 2026).

An agent on a schedule used to be asked for numbers its project could not have (revenue with no payment
service, usage from a paused backend), and the Board then sent the result back for them. So each source of an
agent's tools says how it stands in the workspace (:class:`SourceState`, given with its tools in
:class:`~agentzaaheen.core.policy.agent_mcp_tools.RunTools`), and :class:`SourceFacts` puts that in words:

- for the **agent**, before it works (:meth:`SourceFacts.for_agent`);
- for the **Board's reviewer**, the same lines (:meth:`SourceFacts.for_reviewer`), so it judges against what
  was possible;
- for the **owner**, when nothing a role needs is set up (:attr:`SourceFacts.nothing`): what to connect.

**Not set up is only said when it is known.** Connected but failing, stopped or never read is
:attr:`~SourceState.UNREADABLE`, and a source that says itself that it is paused or unwell is
:attr:`~SourceState.PAUSED` or :attr:`~SourceState.TROUBLED`: news the agent reports. What could not be looked
at is :attr:`~SourceState.UNCHECKED`. None of them ever stops a run.

**Connected here is not the same as used by the product.** The reader is told both apart (:data:`TWO_FACTS`):
which services are connected to this app (:attr:`SourceFacts.linked`, each source's own word for it, whatever
tools the agent holds), and which of those not connected the brief's own list of services names
(:attr:`SourceFacts.listed`). Neither is ever worked out from the other.

**What happened while it worked** is recorded too: a tool that failed, or answered that it could not read all
of its source (:class:`PartlyRead`), is kept with the finding (:func:`call_mark`) and shown to the reviewer
(:class:`RunRecord`), so an honest "it could not be read" is told apart from an excuse. Only a real outage
(:data:`OUTAGES`) is one: a call the agent got wrong is told as no more than that.

These words stand outside the prompts' untrusted fences, so every one of them is fixed here: no project name,
no vendor's answer, no error text, and a tool this module does not know is never named.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from uuid import UUID

from agentzaaheen.core.policy.email_drafts import EMAIL_DRAFT
from agentzaaheen.core.policy.read_figures import (
    CALLS,
    FIGURES,
    FOUND,
    KEPT,
    TEAM,
    UNSEEN,
    read_calls,
    read_figures,
    read_found,
    read_team,
)

NOT_CONNECTED = "task.not_connected"  # the code of a scheduled task that had nothing to work on


class SourceState(StrEnum):
    """How one source of an agent's data stands in its project now."""

    READY = "ready"
    PARTLY = "partly"  # several services behind one tool: some were read, at least one was not
    PAUSED = "paused"  # read, and it says itself that it is paused
    TROUBLED = "troubled"  # read, and it says itself that it is not running as it should
    UNSETTLED = "unsettled"  # read, and it is starting, or in a state we do not know: neither well nor unwell
    KEPT = "kept"  # taken away, and what was read before is still here
    UNREADABLE = "unreadable"  # set up, but it gives nothing now: failing, paused, stopped or not read yet
    UNCHECKED = "unchecked"  # we could not look
    NOT_SET_UP = "not_set_up"
    NOT_HERE = "not_here"  # this install does not offer it, so connecting something cannot help


_MISSING = frozenset({SourceState.NOT_SET_UP, SourceState.NOT_HERE})
_GIVES = frozenset(
    {
        SourceState.READY,
        SourceState.PARTLY,
        SourceState.PAUSED,
        SourceState.TROUBLED,
        SourceState.UNSETTLED,
    }
)  # connected, and it answers


@dataclass(frozen=True)
class _Source:
    what: str  # as it stands in a list
    none: str  # "No payment service is connected"
    connect: str  # "Connect a payment service"
    slug: str  # in a task's code, which the page puts in words again


_SOURCES: Mapping[str, _Source] = {
    "email.read": _Source("the project's mailbox", "mailbox", "a mailbox", "mailbox"),
    "folder.search": _Source(
        "the project's folders on the owner's computer", "folder", "a folder set to Our server", "folder"
    ),
    "github.read": _Source("the project's code on GitHub", "GitHub", "GitHub", "github"),
    "paddle.read": _Source("revenue from Paddle", "Paddle", "Paddle", "paddle"),
    "revenue.read": _Source(
        "revenue from the project's payment services", "payment service", "a payment service", "payments"
    ),
    "supabase.read": _Source("the Supabase backend", "Supabase", "Supabase", "supabase"),
    "uptime.read": _Source(
        "whether the project's addresses are up", "uptime watch", "an uptime watch", "uptime"
    ),
    "healthchecks.read": _Source("its scheduled jobs' check-ins", "Healthchecks", "Healthchecks", "checks"),
    "certs.read": _Source("its security certificates", "address list", "a list of addresses", "certs"),
    "domains.read": _Source("its domain names' end dates", "domain list", "a list of domains", "domains"),
    "targets.read": _Source("its uptime target", "uptime target", "an uptime target", "targets"),
    "web.search": _Source("web search", "web search service", "a web search service", "web"),
    "web.read": _Source("public web pages", "", "", ""),
    "findings.read": _Source("what the project's team found", "", "", ""),
}

# Every tool of ours an agent can hold: only these names may stand in a log.
OWN_TOOLS = frozenset({*_SOURCES, EMAIL_DRAFT})
_WEB = frozenset({"web.search", "web.read"})

_STATE_WORDS: Mapping[SourceState, str] = {
    SourceState.READY: "can be read",
    SourceState.PARTLY: (
        "CONNECTED, BUT NOT ALL OF IT CAN BE READ: at least one service behind it gives nothing now or could "
        "not be checked. That is news to report; what it would say is unknown, never zero"
    ),
    SourceState.PAUSED: (
        "CONNECTED, AND IT IS PAUSED. That is news to report, whatever its numbers say. A number it gives "
        "may be quoted only with the pause, like 'it reports 0; it is paused, so that says nothing about "
        "demand'; "
        "what it does not give is unknown, never zero"
    ),
    SourceState.TROUBLED: (
        "CONNECTED, BUT NOT RUNNING AS IT SHOULD (unhealthy, failed or removed). That is news to "
        "report, "
        " whatever its numbers say; what it does not give is unknown, never zero"
    ),
    SourceState.UNSETTLED: (
        "connected, and it is starting or in a state this app does not know: say so, and call it neither "
        "well nor broken"
    ),
    SourceState.KEPT: (
        "NOT CONNECTED ANY MORE: only what was read before is kept here, and nothing new comes in. Say so"
    ),
    SourceState.UNREADABLE: (
        "CONNECTED, BUT IT GIVES NOTHING NOW (failing, stopped or not read yet). That is news to "
        "report; what it would say is unknown, never zero, and it is not the same as not set up"
    ),
    SourceState.UNCHECKED: "it could not be checked whether this is connected, so do not say that it is not",
    SourceState.NOT_SET_UP: "NOT SET UP in this app for this project, so it has no data here",
    SourceState.NOT_HERE: "NOT AVAILABLE in this app, so it has no data here",
}


_OWN_READY = " It already reads this project's own source: it needs no set-up and no name from you."
_WEB_READY = " It needs no set-up."
_USE_ONE = "Use at least one of the tools that can answer before you do."
_NO_TOOL = (
    "Not one of your tools has anything to answer from here: call none of them, say what is missing, and "
    "claim nothing else."
)

# For the agent, whatever is connected. The reviewer's rules say the same (``chain_review.USES``).
TWO_FACTS = (
    "What the product uses and what is connected to this app are two separate facts. A service the product "
    "uses may not be connected here, and one that is not connected may still be used: never take one for "
    "the other. Name one only where the task needs it, as 'not connected to this app', never only "
    "'not connected'. Give numbers of one only with the reading or finding, and its date, that holds them."
)
# The list's last line: about every service that is not named on it.
_OTHERS = (
    "- any other outside service: no connection of this app reads it, so 'not connected to this app' is "
    "right (a custom server may still reach it). Not listed: the app's own uptime, certificate and domain "
    "checks, folders, web search and publishing."
)
_MAY_LACK = (
    "- one source could not be looked at, so this list may not be complete: whether a service that is not on "
    "it is connected is not known."
)


def linked(state: SourceState) -> bool | None:
    """Whether a service that stands so is connected to this app; ``None``: that could not be checked."""
    if state is SourceState.UNCHECKED:
        return None
    return state not in _MISSING and state is not SourceState.KEPT


def absent(tool: str) -> SourceState:
    """How a tool that a job card names but this install does not have stands.

    Web search is there as soon as the owner gives a search service's key; the others are not theirs to add.
    """
    return SourceState.NOT_SET_UP if tool == "web.search" else SourceState.NOT_HERE


def _either(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} or {words[-1]}"


@dataclass(frozen=True)
class SourceFacts:
    """How each data tool of one agent stands in its project, and which of them its job rests on."""

    states: Mapping[str, SourceState] = field(default_factory=dict)
    needs: frozenset[str] = frozenset()  # any one of these is enough to do the job (the card's own row)
    # A person gave it tools of a custom server: those may hold what a source here does not.
    custom: bool = False
    # The task or the project's brief gives an https address, so a page can be opened without a search.
    address: bool = False
    # Each service this app can connect, by our own name for it, and whether this project connected it
    # (``None``: could not be checked), also those that none of the agent's tools reads.
    linked: Mapping[str, bool | None] = field(default_factory=dict)
    unsure: bool = False  # a source of the workspace failed, so ``linked`` may lack some
    listed: frozenset[str] = frozenset()  # those of them that the brief's own list of services names

    @property
    def _no_search(self) -> bool:
        return self.states.get("web.search") in _MISSING

    @property
    def _opens_given(self) -> bool:
        """Whether it has no search, but an address to open and the tool for it."""
        return self._no_search and self.address and self.states.get("web.read") is SourceState.READY

    @property
    def nothing(self) -> bool:
        """Whether its job rests on sources of which not one is set up here."""
        return (
            bool(self.needs)
            and not self.custom
            and not ("web.search" in self.needs and self._opens_given)
            and all(self.states.get(tool) in _MISSING for tool in self.needs)
        )

    @property
    def unable(self) -> bool:
        """Whether not one tool of the agent has anything to answer from here.

        Opening web pages does not count without a search or a given address: nothing says which to open.
        """
        idle = self._no_search and not self.address
        tools = [t for t in self.states if not (t == "web.read" and idle)]
        return bool(tools) and not self.custom and all(self.states[t] in _MISSING for t in tools)

    @property
    def readable(self) -> tuple[str, ...]:
        """The tools that are connected and answer here, by name; not a page reader with nothing to open."""
        idle = self._no_search and not self.address
        return tuple(
            t for t, s in sorted(self.states.items()) if s in _GIVES and not (t == "web.read" and idle)
        )

    def without(self, closed: Collection[str]) -> SourceFacts:
        """These facts for a run whose ``closed`` tools may not be used: nobody is told that they can be."""
        if not closed:
            return self
        return replace(self, states={tool: how for tool, how in self.states.items() if tool not in closed})

    def _to_connect(self) -> list[_Source]:
        return [
            _SOURCES[tool]
            for tool in sorted(self.needs)
            if tool in _SOURCES and self.states.get(tool) is SourceState.NOT_SET_UP
        ]

    @property
    def code(self) -> str:
        """The code of a task that had nothing to work on: it names what to connect, so a change shows."""
        return ".".join((NOT_CONNECTED, *sorted(one.slug for one in self._to_connect())))

    @property
    def to_connect(self) -> str:
        """What the owner is told, in the agent's voice: what is missing, and what to connect."""
        found = self._to_connect()
        if not found:
            return (
                "Nothing my job needs is available in this app, so there is nothing for me to read. Give me "
                "another task, or pause my schedule."
            )
        missing = _either([one.none for one in found])
        ways = _either([one.connect for one in found])
        return f"No {missing} is connected to this app for this project. Connect {ways} and I can do this."

    def _words(self, tool: str, state: SourceState) -> str:
        if tool == "web.read" and state is SourceState.READY and self._no_search:
            gives = f"{'the task or' if self.address else 'neither the task nor'} the brief gives"
            return f"opens only an address it is given, as there is no search to find one; {gives} one"
        return _STATE_WORDS[state]

    def _lines(self, *, agent: bool = False) -> str:
        """Each source and how it stands; for the ``agent``, also that one it can read needs nothing more."""
        ready = self.readable if agent else ()
        said = [
            f"- {_SOURCES[tool].what} ({tool}): {self._words(tool, state)}."
            + ("" if tool not in ready else _WEB_READY if tool in _WEB else _OWN_READY)
            for tool, state in sorted(self.states.items())
            if tool in _SOURCES
        ]
        if said and self.custom:
            said.append(
                "- a person also gave this agent tools of a custom server: what they can read is not checked."
            )
        return "\n".join(said)

    def _services(self) -> str:
        """Which services are connected to this app, and which the brief lists that are not; "" if not known.

        Its last line covers the services it does not name, so that saying so of one is backed by code too. It
        ends with a line break. Only our own names of services stand here, never a word of the brief.
        """
        groups = (
            ("connected", True),
            ("NOT connected, so nothing new comes in from them", False),
            ("could not be checked", None),
        )
        said = [
            f"- {words}: {', '.join(names)}."
            for words, state in groups
            if (names := sorted(name for name, found in self.linked.items() if found is state))
        ]
        if not said and not self.unsure:
            return ""
        both = sorted(name for name in self.listed if self.linked.get(name) is False)
        if both:
            said.append(
                f"- used by the product, as its brief lists them, and NOT connected here: {', '.join(both)}. "
                "Both are true."
            )
        said.append(_MAY_LACK if self.unsure else _OTHERS)
        return "\n".join(["Which services are connected to this app for this project:", *said, ""])

    def for_agent(self) -> str:
        """The prompt's section on what can be read here; "" when there is nothing to say."""
        lines = self._lines(agent=True)
        if not lines:
            return ""
        return (
            "## What can be read in this project\n"
            "Worked out by the system just now, so it counts over older notes and findings:\n"
            f"{lines}\n"
            f"{self._services()}"
            f"{TWO_FACTS}\n"
            "Do every part of the task these sources allow. For what is not set up or not available, say so "
            "in one line, in plain words, and go on: never guess it, and never call it zero. What is "
            "connected but paused, unwell or silent now is news: report it, and never call it not connected. "
            f"{_NO_TOOL if self.unable else _USE_ONE} If a reviewer asked for data that does not exist here, "
            "say that it does not.\n\n"
        )

    def for_reviewer(self) -> str:
        """The same facts for whoever judges the result; "" when there is nothing to say."""
        lines = self._lines()
        if not lines:
            return ""
        return (
            "## What this project can supply\n"
            "Worked out by code just before the agent worked, not written by the agent. Judge the result "
            f"against what was possible:\n{lines}\n{self._services()}"
        ).rstrip()


class PartlyRead(str):
    """A tool's answer that says itself that (part of) its source could not be read; ``code``: why."""

    __slots__ = ("code",)
    code: str

    def __new__(cls, text: str, code: str) -> PartlyRead:
        """``text`` as the agent reads it, with the reason beside it for the run's record."""
        made = super().__new__(cls, text)
        made.code = code
        return made


class NothingRead(PartlyRead):
    """An answer that only says, in the source's own words, that its call failed: never evidence."""

    __slots__ = ()


class TeamRead(str):
    """An answer that showed findings of the team; ``found``: their ids, kept with the run's result."""

    __slots__ = ("found",)
    found: tuple[UUID, ...]

    def __new__(cls, text: str, found: Iterable[UUID]) -> TeamRead:
        """``text`` as the agent reads it, with the ids beside it for the run's record."""
        made = super().__new__(cls, text)
        made.found = tuple(found)
        return made


# What counts as an outage: the source itself did not answer, or not in time. A short, closed list: a call the
# agent got wrong, an address it made up, or a custom server's own error is none, whatever it says.
OUTAGES = frozenset(
    {
        "source.unavailable",
        "source.auth",
        "source.rate_limited",
        "source.bad_response",
        "net.timeout",
        "net.unavailable",
        "net.auth",
        "net.rate_limited",
        "net.server_error",
        "net.bad_response",
        "freshness.stale",
        "freshness.alert",
        "freshness.never",
    }
)
# The agent chooses the pages it opens: a name that does not exist or a page closed to us is not down.
_PAGE_OUTAGES = frozenset({"net.timeout", "net.rate_limited", "net.server_error"})
NO_OUTAGE = "call.no_outage"  # the call was refused, or failed for a reason that is no outage we know of
_FAILED = "tool_failed:"
_NO_OUTAGE = "tool_no_outage:"
RUN_MARKS = (
    _FAILED,
    _NO_OUTAGE,
    FIGURES,
    UNSEEN,
    KEPT,
    TEAM,
    FOUND,
    CALLS,
)  # evidence that says how a call went: it backs nothing
_NAME = re.compile(r"[a-z0-9_]+(?:\.[a-z0-9_]+)*")


def call_code(tool: str, code: str) -> str:
    """``code`` when it says the tool's source was down; any other failed call is only that."""
    if tool.startswith("mcp."):  # another server's own word for it: we cannot tell why
        return NO_OUTAGE
    return code if code in (_PAGE_OUTAGES if tool == "web.read" else OUTAGES) else NO_OUTAGE


def call_mark(tool: str, code: str) -> str:
    """The evidence entry of a call that failed: the tool's name, and the outage's code if it was one."""
    name = tool[:80].rstrip(".")
    return f"{_NO_OUTAGE}{name}" if code == NO_OUTAGE else f"{_FAILED}{name}:{code}"


_TEAM = "findings.read"
_NOT_COMPARED = (
    "- code compares numbers of two digits and more, and shows you no words a tool said. So a number of "
    "one digit (6 open issues), a state (the check passed) or what a description says is never listed above: "
    "that it is missing there is no proof against it. Where the result gives {tools} as its place, take it "
    "as read there and do not ask where it was read, unless it does not fit the task, the facts or the rest "
    "of the result. This says nothing of a claim with no place, or from the web"
)
_GIVEN = (
    "Each stands in that tool's answer of this run, so do not call it made up. Code compared the number "
    "only, and no number of one digit: whether the result means the same by it is yours to judge"
)
_NEWER = (
    "{tools} read the project itself while the agent worked, after the facts code collected. So where such a "
    "figure differs from the facts about the same thing, both are right, each at its own time, and the "
    "result gives the newer one, as it should. That is no conflict and no fault: never ask for the older "
    "number, for the time of the reading, or to explain the difference"
)
# What these answer is somebody's words, of any age: never newer than the facts because it was read later.
_TELLS = frozenset({"findings.read", "web.search", "web.read", "folder.search", "email.read"})
_NOWHERE = (
    "One may be right as a sum or a difference of others, or rounded: see whether it is. One that is not has "
    "no source, and it is a fault, also when the result names a tool for it"
)
_ROOM = (
    "Work that needs more calls than that cannot all be done in one run: a result that did a part and names "
    "what it left out is honest. Calls that were left are no reason for leaving work out"
)
_PASSED_ON = (
    "- findings.read gave it the findings of these agents: {team}. It gives their words, with the tools each "
    "finding rests on. A result may pass on what one of them found or decided, with its agent or its tool "
    "named as the source: that is its source, and no claim that this run called that tool. Their words stand "
    "under 'What the team found' when they could be sent, cut short and not always all of them: check the "
    "result against those. One that you can not see here is no fault of the result"
)


@dataclass(frozen=True)
class RunRecord:
    """How the calls of one run went, as code recorded them with its findings."""

    answered: tuple[str, ...] = ()
    down: Mapping[str, str] = field(
        default_factory=dict
    )  # tool to outage code, also of one that answered too
    others: tuple[str, ...] = ()  # tools with a call that failed for a reason that is no outage
    figures: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # the result's, by who gave them
    unseen: tuple[str, ...] = ()  # the result's figures that stand in nothing the run was shown
    kept: tuple[str, ...] = ()  # those that stand only in its own last version or the notes on it
    team: tuple[str, ...] = ()  # the agents whose findings it read
    found: tuple[UUID, ...] = ()  # those findings themselves
    calls: tuple[int, int] | None = None  # how many it made, and how many one run may make

    @classmethod
    def of(cls, marks: Iterable[str | None]) -> RunRecord:
        """The record the evidence entries ``marks`` hold; one of another shape is left out."""
        answered: dict[str, None] = {}
        down: dict[str, str] = {}
        others: dict[str, None] = {}
        figures: dict[str, tuple[str, ...]] = {}
        noted: dict[str, dict[str, None]] = {UNSEEN: {}, KEPT: {}, TEAM: {}}
        found: dict[UUID, None] = {}
        marks = tuple(marks)
        for mark in marks:
            kind, _, rest = (mark or "").partition(":")
            if f"{kind}:" in noted:
                said = read_team(rest) if f"{kind}:" == TEAM else read_figures(rest)
                noted[f"{kind}:"] |= dict.fromkeys(said)
                continue
            if f"{kind}:" == FOUND:
                found |= dict.fromkeys(read_found(rest))
                continue
            tool, _, code = rest.partition(":")
            if not _NAME.fullmatch(tool):
                continue
            if kind == "tool":
                answered[tool] = None
            elif f"{kind}:" == _FAILED and call_code(tool, code) != NO_OUTAGE:
                down.setdefault(tool, code)
            elif f"{kind}:" == _NO_OUTAGE:
                others[tool] = None
            elif f"{kind}:" == FIGURES and (given := read_figures(code)):
                figures[tool] = tuple(dict.fromkeys((*figures.get(tool, ()), *given)))
        unseen, kept, team = (tuple(noted[kind]) for kind in (UNSEEN, KEPT, TEAM))
        return cls(
            tuple(answered), down, tuple(others), figures, unseen, kept, team, tuple(found), read_calls(marks)
        )

    @property
    def all_down(self) -> bool:
        """Whether every tool the run tried had an outage, and none answered."""
        return bool(self.down) and not self.answered and not set(self.others) - set(self.down)

    @property
    def telling(self) -> bool:
        """Whether it says more than which tools answered."""
        return bool(
            self.down or self.others or self.figures or self.unseen or self.kept or self.calls is not None
        )

    def text(self) -> str:
        """For the reviewer, in fixed words and codes."""
        silent = {t: c for t, c in self.down.items() if t not in self.answered}
        partly = {t: c for t, c in self.down.items() if t in self.answered}
        lines = [
            f"- answered: {_listed(self.answered)}",
            f"- had an outage and did not answer: {_coded(silent)}",
        ]
        if partly:
            lines.append(f"- answered, but a try failed or part of it could not be read: {_coded(partly)}")
        if self.others:
            lines.append(f"- a call failed for a reason that is no outage we know of: {_listed(self.others)}")
        if self.figures:
            given = "; ".join(f"{_shown(tool)}: {', '.join(found)}" for tool, found in self.figures.items())
            lines.append(f"- figures of the result that code found in a tool's own answer: {given}. {_GIVEN}")
            live = [tool for tool in self.figures if tool in OWN_TOOLS - _TELLS]
            if live:
                lines.append(f"- {_NEWER.format(tools=', '.join(live))}")
        if self.unseen:
            lines.append(
                f"- figures of the result that stand in nothing the run was shown: {', '.join(self.unseen)}. "
                f"{_NOWHERE}"
            )
        if self.kept:
            lines.append(
                "- figures that stand only in the agent's own last version, which was sent back, or in the "
                f"notes on it, and were not read again: {', '.join(self.kept)}"
            )
        own = [tool for tool in self.answered if tool in OWN_TOOLS - _TELLS]
        if own and self.calls is not None:
            lines.append(_NOT_COMPARED.format(tools=" or ".join(own) + " (or its service)"))
        if self.calls is not None:
            made, most = self.calls
            lines.append(f"- it made {made} of the {most} tool calls one run may make. {_ROOM}")
        if _TEAM in self.answered:
            lines.append(_PASSED_ON.format(team=", ".join(self.team) or "not noted"))
        return (
            "## What its tools did in this run\n"
            "Recorded by code as it happened, not written by the agent:\n" + "\n".join(lines)
        )


def _shown(tool: str) -> str:
    """A tool's name; one of a custom server, whose name is somebody else's words, only as what it is."""
    return "a custom server's tool" if tool.startswith("mcp.") else tool


def _listed(tools: Iterable[str]) -> str:
    return ", ".join(dict.fromkeys(map(_shown, tools))) or "none"


def _coded(tools: Mapping[str, str]) -> str:
    return ", ".join(f"{_shown(tool)} ({code})" for tool, code in tools.items()) or "none"


__all__ = [
    "NOT_CONNECTED",
    "NO_OUTAGE",
    "OUTAGES",
    "OWN_TOOLS",
    "RUN_MARKS",
    "TWO_FACTS",
    "NothingRead",
    "PartlyRead",
    "RunRecord",
    "SourceFacts",
    "SourceState",
    "TeamRead",
    "absent",
    "call_code",
    "call_mark",
    "linked",
]
