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

**What happened while it worked** is recorded too: a tool that failed, or answered that it could not read all
of its source (:class:`PartlyRead`), is kept with the finding (:func:`failed_mark`) and shown to the reviewer
(:func:`run_record`), so an honest "it could not be read" is told apart from an excuse.

These words stand outside the prompts' untrusted fences, so every one of them is fixed here: no project name,
no vendor's answer, no error text, and a tool this module does not know is never named.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum

NOT_CONNECTED = "task.not_connected"  # the code of a scheduled task that had nothing to work on


class SourceState(StrEnum):
    """How one source of an agent's data stands in its project now."""

    READY = "ready"
    PARTLY = "partly"  # several services behind one tool: some were read, at least one was not
    PAUSED = "paused"  # read, and it says itself that it is paused
    TROUBLED = "troubled"  # read, and it says itself that it is not running as it should
    KEPT = "kept"  # taken away, and what was read before is still here
    UNREADABLE = "unreadable"  # set up, but it gives nothing now: failing, paused, stopped or not read yet
    UNCHECKED = "unchecked"  # we could not look
    NOT_SET_UP = "not_set_up"
    NOT_HERE = "not_here"  # this install does not offer it, so connecting something cannot help


_MISSING = frozenset({SourceState.NOT_SET_UP, SourceState.NOT_HERE})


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
    "web.search": _Source("web search", "web search service", "a web search service", "web"),
    "web.read": _Source("public web pages", "", "", ""),
    "findings.read": _Source("what the project's team found", "", "", ""),
}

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
        "CONNECTED, BUT NOT RUNNING AS IT SHOULD (unhealthy, failed, restarting or removed). That is news to "
        "report, whatever its numbers say; what it does not give is unknown, never zero"
    ),
    SourceState.KEPT: (
        "NOT CONNECTED ANY MORE: only what was read before is kept here, and nothing new comes in. Say so"
    ),
    SourceState.UNREADABLE: (
        "CONNECTED, BUT IT GIVES NOTHING NOW (failing, stopped or not read yet). That is news to "
        "report; what it would say is unknown, never zero, and it is not the same as not set up"
    ),
    SourceState.UNCHECKED: "it could not be checked whether this is connected, so do not say that it is not",
    SourceState.NOT_SET_UP: "NOT SET UP in this project, so it has no data here",
    SourceState.NOT_HERE: "NOT AVAILABLE in this app, so it has no data here",
}


_USE_ONE = "Use at least one of the tools that can answer before you do."
_NO_TOOL = (
    "Not one of your tools has anything to answer from here: call none of them, say what is missing, and "
    "claim nothing else."
)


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

    @property
    def nothing(self) -> bool:
        """Whether its job rests on sources of which not one is set up here."""
        return (
            bool(self.needs)
            and not self.custom
            and all(self.states.get(tool) in _MISSING for tool in self.needs)
        )

    @property
    def unable(self) -> bool:
        """Whether not one tool of the agent has anything to answer from here.

        Opening web pages does not count without a search: nothing says which page to open.
        """
        without_search = self.states.get("web.search") in _MISSING
        tools = [t for t in self.states if not (t == "web.read" and without_search)]
        return bool(tools) and not self.custom and all(self.states[t] in _MISSING for t in tools)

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
        return f"No {missing} is connected in this project. Connect {ways} and I can do this."

    def _lines(self) -> str:
        said = [
            f"- {_SOURCES[tool].what} ({tool}): {_STATE_WORDS[state]}."
            for tool, state in sorted(self.states.items())
            if tool in _SOURCES
        ]
        if said and self.custom:
            said.append(
                "- a person also gave this agent tools of a custom server: what they can read is not checked."
            )
        return "\n".join(said)

    def for_agent(self) -> str:
        """The prompt's section on what can be read here; "" when there is nothing to say."""
        lines = self._lines()
        if not lines:
            return ""
        return (
            "## What can be read in this project\n"
            "Worked out by the system just now, so it counts over older notes and findings:\n"
            f"{lines}\n"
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
            f"against what was possible:\n{lines}"
        )


class PartlyRead(str):
    """A tool's answer that says itself that (part of) its source could not be read; ``code``: why."""

    __slots__ = ("code",)
    code: str

    def __new__(cls, text: str, code: str) -> PartlyRead:
        """``text`` as the agent reads it, with the reason beside it for the run's record."""
        made = super().__new__(cls, text)
        made.code = code
        return made


FAILED_MARK = "tool_failed:"  # how a finding's evidence names a tool that failed in its run
_CODE = re.compile(r"[a-z0-9_]+(?:\.[a-z0-9_]+)*")


def failed_mark(tool: str, code: str) -> str:
    """The evidence entry of a tool that failed: its name and a fixed code, never a vendor's words."""
    kept = code[:48].rstrip(".")
    return f"{FAILED_MARK}{tool[:60].rstrip('.')}:{kept if _CODE.fullmatch(kept) else 'source.unavailable'}"


def failed_in(marks: Iterable[str | None]) -> dict[str, str]:
    """The tools the ``marks`` say failed, each with its code; an entry of another shape is left out."""
    found: dict[str, str] = {}
    for mark in marks:
        if mark is None or not mark.startswith(FAILED_MARK):
            continue
        tool, _, code = mark.removeprefix(FAILED_MARK).partition(":")
        if _CODE.fullmatch(tool) and _CODE.fullmatch(code):
            found.setdefault(tool, code)
    return found


def _listed(tools: Iterable[str]) -> str:
    """Tools by name; one of a custom server, whose name is somebody else's words, only as what it is."""
    shown = ("another tool" if t.startswith("mcp.") or not _CODE.fullmatch(t) else t for t in tools)
    return ", ".join(dict.fromkeys(shown)) or "none"


def run_record(answered: Iterable[str], failed: Mapping[str, str]) -> str:
    """What code saw the agent's tools do in the run under review, in fixed words and codes."""
    tried = ", ".join(f"{_listed([tool])} ({code})" for tool, code in failed.items()) or "none"
    return (
        "## What its tools did in this run\n"
        "Recorded by code as it happened, not written by the agent:\n"
        f"- answered: {_listed(answered)}\n"
        f"- tried, and failed or could not read all of their source: {tried}"
    )


__all__ = [
    "FAILED_MARK",
    "NOT_CONNECTED",
    "PartlyRead",
    "SourceFacts",
    "SourceState",
    "absent",
    "failed_in",
    "failed_mark",
    "run_record",
]
