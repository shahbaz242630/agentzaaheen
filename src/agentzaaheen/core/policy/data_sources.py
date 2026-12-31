"""What an agent's data tools can answer in its own project, worked out by code before it works (31 Dec 2026).

An agent on a schedule used to be asked for numbers its project could not have (revenue with no payment
service, usage from a paused backend), and the Board then sent the result back for them. So each source of an
agent's tools says how it stands in the workspace (:class:`SourceState`, given with its tools in
:class:`~agentzaaheen.core.policy.agent_mcp_tools.RunTools`), and :class:`SourceFacts` puts that in words:

- for the **agent**, before it works (:meth:`SourceFacts.for_agent`);
- for the **Board's reviewer**, the same lines (:meth:`SourceFacts.for_reviewer`), so it judges against what
  was possible;
- for the **owner**, when nothing a role needs is set up (:attr:`SourceFacts.nothing`): what to connect.

**Not set up is only said when it is known.** Connected but failing, paused, stopped or never read is
:attr:`~SourceState.UNREADABLE`: news the agent reports. What could not be looked at is
:attr:`~SourceState.UNCHECKED`. Neither ever stops a run.

These words stand outside the prompts' untrusted fences, so every one of them is fixed here: no project name,
no vendor's answer, no error text, and a tool this module does not know is never named.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

NOT_CONNECTED = "task.not_connected"  # the code of a scheduled task that had nothing to work on


class SourceState(StrEnum):
    """How one source of an agent's data stands in its project now."""

    READY = "ready"
    PARTLY = "partly"  # several services behind one tool: some were read, at least one was not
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
        "CONNECTED, BUT ONLY PART OF IT CAN BE READ: at least one connected service gives nothing now. That "
        "is news to report; what it would say is unknown, never zero"
    ),
    SourceState.UNREADABLE: (
        "CONNECTED, BUT IT GIVES NOTHING NOW (failing, paused, stopped or not read yet). That is news to "
        "report; what it would say is unknown, never zero, and it is not the same as not set up"
    ),
    SourceState.UNCHECKED: "it could not be checked whether this is connected, so do not say that it is not",
    SourceState.NOT_SET_UP: "NOT SET UP in this project, so it has no data here",
    SourceState.NOT_HERE: "NOT AVAILABLE in this app, so it has no data here",
}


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
            "connected but gives nothing now is news: report it, and never call it not connected. Still use "
            "at least one of your tools before you answer, if only to confirm what is missing. If a reviewer "
            "asked for data that does not exist here, say that it does not.\n\n"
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


__all__ = ["NOT_CONNECTED", "SourceFacts", "SourceState", "absent"]
