"""What happened, what waits for you and this month's revenue, for the chat model (F05, Home chat chips).

The chat's suggested questions are "Summarise yesterday's actions", "What is escalated to me?" and
"How is revenue this week?". The facts of the cards alone cannot answer the first two on Home, so the
chat also gets this small block, written by code from what the dashboard already shows:

- **Yesterday:** each project's newest daily summary (F17 slice 6) in counts, and today's changes so far
  (the timeline) counted by kind.
- **Waiting for you:** Home's "Action required" by kind: urgent health, things escalated for review,
  proposals waiting for approval, emails from the last 7 days waiting for a person (and how many are
  severe), and Customize requests.
- **Revenue:** the revenue cards' money numbers as the project chat shows them (MRR, this month's
  revenue). No weekly figure is kept, and the block says so, so the model never makes one up.
- **Agents:** each project's agents switch and each agent's title, role and on/off, so "is the analytics
  agent on?" can be answered. Plain state only, never spend figures: the block stays the same between
  questions while nothing is switched, so the model server can reuse what it already read.

Only counts, our own words, card labels and our own project names. Never an email's subject, sender or
body, and never a customer's name: this text can go to a cloud model (ADR-023, ADR-026). Kept small
(about 1,500 characters for six projects): a model on a CPU reads every character, and each one costs
time. A source that cannot be read says "could not check", never a made-up number.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol
from uuid import UUID

from agentzaaheen.core.api.emails_waiting import EmailsWaiting
from agentzaaheen.core.api.facts import metric_text
from agentzaaheen.core.api.summary import AgentsFact, DailySummary, InboxFact, read_summary
from agentzaaheen.core.api.views import Card, Health, Money, NotKnown, ProjectDetail, ProjectSummary
from agentzaaheen.core.metrics import Freshness
from agentzaaheen.core.policy.agents import WorkspaceAgents
from agentzaaheen.core.policy.proposals import ProposalView
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Change, StoreError, SummaryRow, WorkspaceRow

MAX_LINE = 220  # one project's line in one section, at most
REVENUE_CARD = "Revenue"  # the title every revenue connector's card has (Paddle, Stripe, RevenueCat)
_MONEY_LABELS = ("MRR", "Revenue")  # the revenue card's money numbers start with one of these
_CHANGE_WORDS = {
    "backend.changed": "backend changed",
    "site.down": "site down",
    "site.up": "site back up",
    "health.changed": "health changed",
}
_HEALTH_WORDS = {
    Health.OK: "all fine",
    Health.WARN: "needs a look",
    Health.ALERT: "needs you now",
    Health.UNKNOWN: "health unknown",
}
_NOT_CHECKED = "could not check"
MONTH = "This month"  # the revenue cards' period (``live.PERIOD``)


@dataclass(frozen=True)
class Project:
    """One project the block covers: its summary line, its workspace, and its cards."""

    summary: ProjectSummary
    workspace: WorkspaceRow
    detail: ProjectDetail | None


@dataclass(frozen=True)
class Waiting:
    """One project's emails and proposals waiting for a person; ``None`` where they could not be read."""

    emails: int | None
    severe: int
    proposals: int | None


def _count(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one}" if count == 1 else f"{count} {many or one + 's'}"


def _cut(line: str) -> str:
    return line if len(line) <= MAX_LINE else line[: MAX_LINE - 3] + "..."


def summary_counts(summary: DailySummary) -> str:
    """One day of one project in counts: 'needs a look; 2 alerts (1 back up); 12 emails (1 severe)'."""
    flagged = sum(len(s.flagged) for s in summary.sources)
    # A line that leaves the colour alone (failed payments) still needs a look: never "all fine" beside it.
    parts = [] if flagged and summary.health is Health.OK else [_HEALTH_WORDS[summary.health]]
    if summary.unread:
        parts.append(f"{len(summary.unread)} unread")
    if flagged:
        parts.append(f"{flagged} flagged")
    alerts = summary.alerts
    if alerts is not None and (alerts.opened or alerts.closed):
        parts.append(f"{_count(alerts.opened, 'alert')} ({alerts.closed} back up)")
    if summary.changes:
        parts.append(_count(len(summary.changes), "number moved", "numbers moved"))
    if summary.agents is not None and (summary.agents.missed_count or summary.agents.skipped_count):
        parts.append(_agents_counts(summary.agents))
    if summary.inbox is not None:
        parts.append(_inbox_counts(summary.inbox))
    return "; ".join(parts)


def _agents_counts(agents: AgentsFact) -> str:
    missed = [f"{agents.missed_count} missed"] if agents.missed_count else []
    missed += [f"{agents.skipped_count} skipped"] if agents.skipped_count else []
    return f"agent runs: {', '.join(missed)}"


def _inbox_counts(inbox: InboxFact) -> str:
    total = inbox.severe + inbox.high + inbox.other
    flagged = [f"{inbox.severe} severe"] if inbox.severe else []
    flagged += [f"{inbox.high} high"] if inbox.high else []
    words = _count(total, "email") + (f" ({', '.join(flagged)})" if flagged else "")
    return words + (f", {_count(inbox.drafts, 'draft')}" if inbox.drafts else "")


def yesterday_lines(projects: Sequence[Project], newest: Mapping[str, SummaryRow] | None) -> list[str]:
    """The newest daily summary of each project, in counts (it covers the 24 hours before it was made).

    The day is said once, in the heading; a project whose newest summary is older says its own.
    """
    if newest is None:
        return [f"Yesterday's actions and events (daily summaries): {_NOT_CHECKED}"]
    rows = {p.workspace.slug: newest[p.workspace.slug] for p in projects if p.workspace.slug in newest}
    day = max((r.day for r in rows.values()), default=None)
    heading = "Yesterday's actions and events"  # the words people ask with ("summarise yesterday's actions")
    lines = [f"{heading} (daily summary of {day.isoformat()}; counts only):" if day else f"{heading}:"]
    for project in projects:
        row = rows.get(project.workspace.slug)
        if row is None:
            lines.append(f"  - {project.summary.name}: no summary yet")
            continue
        summary = read_summary(row.facts)
        said = "unreadable" if summary is None else summary_counts(summary)
        older = "" if row.day == day else f" ({row.day.isoformat()})"
        lines.append(_cut(f"  - {project.summary.name}{older}: {said}"))
    return lines


def today_lines(
    projects: Sequence[Project], changes: Mapping[str, Sequence[Change]] | None, day: date | None
) -> list[str]:
    """Today's changes so far (the timeline), counted by kind; only projects with any are listed."""
    if changes is None:
        return [f"Changes today: {_NOT_CHECKED}"]
    when = "" if day is None else f" ({day.isoformat()})"
    found: list[str] = []
    for project in projects:
        kinds = Counter(change.kind for change in changes.get(project.workspace.slug, ()))
        if not kinds:
            continue
        words = [f"{_CHANGE_WORDS.get(kind, 'other')} {count}x" for kind, count in sorted(kinds.items())]
        found.append(_cut(f"  - {project.summary.name}: {', '.join(words)}"))
    if not found:
        return [f"Changes today{when}: none"]
    return [f"Changes today{when}:", *found]


def waiting_lines(
    projects: Sequence[Project], waiting: Mapping[str, Waiting], requests: int | None
) -> list[str]:
    """Home's "Action required", by project and kind: counts only, never an email's words."""
    found: list[str] = []
    for project in projects:
        bits: list[str] = []
        if project.summary.health is Health.ALERT:
            bits.append("urgent health")
        if project.summary.escalations:
            bits.append(f"{project.summary.escalations} escalated for review")
        seen = waiting.get(project.workspace.slug, Waiting(emails=0, severe=0, proposals=0))
        if seen.proposals is None:
            bits.append(f"proposals {_NOT_CHECKED}")
        elif seen.proposals:
            bits.append(f"{_count(seen.proposals, 'proposal')} to approve")
        if seen.emails is None:
            bits.append(f"emails {_NOT_CHECKED}")
        elif seen.emails:
            severe = f" ({seen.severe} severe)" if seen.severe else ""
            bits.append(f"{_count(seen.emails, 'email')} need a person{severe}")
        if bits:
            found.append(_cut(f"  - {project.summary.name}: {'; '.join(bits)}"))
    if requests is None:
        found.append(f"  - Customize requests: {_NOT_CHECKED}")
    elif requests:
        found.append(f"  - {_count(requests, 'Customize request')} to approve")
    if not found:
        return ["Escalated to you (Action required): nothing"]
    return ["Escalated to you (Action required; emails from the last 7 days):", *found]


def _money_metrics(card: Card) -> list[str]:
    """The card's money numbers: label and value, with a detail other than the usual "This month"."""
    found: list[str] = []
    for metric in card.metrics:
        if not metric.label.startswith(_MONEY_LABELS) or not isinstance(metric.value, Money | NotKnown):
            continue
        detail = "" if metric.detail in {None, MONTH} else f" ({metric.detail})"
        found.append(f"{metric.label} {metric_text(metric.model_copy(update={'detail': None}))}{detail}")
    return found


def revenue_lines(projects: Sequence[Project]) -> list[str]:
    """Each project's revenue cards' money numbers, as the project chat shows them; sample data says so."""
    found: list[str] = []
    for project in projects:
        cards = [
            c
            for c in (project.detail.cards if project.detail is not None else ())
            if c.title == REVENUE_CARD and c.connected
        ]
        for card in cards:
            numbers = _money_metrics(card)
            if not numbers:
                continue
            if card.freshness is Freshness.NEVER:  # never read: no numbers to give, only that
                found.append(f"  - {project.summary.name} ({card.source}): not read yet")
                continue
            tags = [card.source] + (["SAMPLE (made-up numbers)"] if card.sample else [])
            tags += [] if card.freshness is Freshness.FRESH else [f"data {card.freshness.value}"]
            found.append(_cut(f"  - {project.summary.name} ({'; '.join(tags)}): {'; '.join(numbers)}"))
    if not found:
        return ["Revenue: no revenue source is connected"]
    return ["Revenue (no weekly figure is kept: MRR, and this month for the rest):", *found]


def _cap_words(cap_minor: int | None, spent_minor: int) -> str | None:
    """Why a cap stops runs, or ``None`` when it does not: no cap set, or this month's used up."""
    if cap_minor is None:
        return "no monthly cap set"
    return "this month's cap used up" if spent_minor >= cap_minor else None


def agents_lines(projects: Sequence[Project], seen: Mapping[str, WorkspaceAgents | None]) -> list[str]:
    """Each project's agents switch, then one line per agent: its title, role and on/off.

    Only the projects in ``seen`` are listed (none when the agents are not kept here). A cap is named only
    when it stops runs; the amounts never are, so the lines change only when something is switched.
    """
    found: list[str] = []
    for project in projects:
        name = project.summary.name
        if project.workspace.slug not in seen:
            continue
        view = seen[project.workspace.slug]
        if view is None:
            found.append(f"  - {name}: {_NOT_CHECKED}")
            continue
        if not view.agents:
            found.append(f"  - {name}: no agents")
            continue
        bits = ["agents switch on" if view.enabled else "agents switch off"]
        bits += [w for w in [_cap_words(view.cap_minor, view.spent_minor)] if w]
        found.append(_cut(f"  - {name}: {'; '.join(bits)}"))
        for one in view.agents:
            state = ["on" if one.agent.enabled else "off"]
            state += [w for w in [_cap_words(one.agent.cap_minor, one.spent_minor)] if w]
            found.append(_cut(f"    - {one.title} (role {one.agent.role_id}): {'; '.join(state)}"))
    if not found:
        return []
    heading = "Agents (an agent runs only when it and its project's switch are on and both have a cap left):"
    return [heading, *found]


def home_facts_text(  # noqa: PLR0913  # the projects, then each source the block is written from
    projects: Sequence[Project],
    *,
    newest: Mapping[str, SummaryRow] | None,
    changes: Mapping[str, Sequence[Change]] | None,
    today: date | None,
    waiting: Mapping[str, Waiting],
    requests: int | None,
    revenue: bool = True,
    agents: Mapping[str, WorkspaceAgents | None] | None = None,
) -> str:
    """The whole block: the agents, yesterday, today so far, what waits for you, and revenue.

    ``revenue=False`` leaves revenue out: a project's chat already has its revenue cards in full.
    ``agents`` (by project address) come first: they change least, so the start of the block stays the same.
    """
    lines = [
        *agents_lines(projects, agents or {}),
        *yesterday_lines(projects, newest),
        *today_lines(projects, changes, today),
        *waiting_lines(projects, waiting, requests),
        *(revenue_lines(projects) if revenue else ()),
    ]
    return "\n".join(lines)


class Summaries(Protocol):
    """Each workspace's newest daily summary (``summaries.WorkspaceSummaries`` has it)."""

    async def newest(self) -> Mapping[str, SummaryRow]:
        """Each active workspace's newest summary, by its address."""
        ...


class Timeline(Protocol):
    """The Board's changes of one day (``timeline.WorkspaceTimeline`` has it)."""

    async def today(self) -> date:
        """The owner's date now."""
        ...

    async def board_day(self, day: date) -> Mapping[str, Sequence[Change]]:
        """Each active workspace's changes on ``day``, by its address."""
        ...


class Proposals(Protocol):
    """A workspace's proposals (``proposals.WorkspaceProposals`` has it)."""

    async def listed(self, workspace_id: UUID, *, limit: int = 50) -> list[ProposalView]:
        """The workspace's proposals, newest first."""
        ...


class Agents(Protocol):
    """A workspace's agents and switch (``policy.AgentControl`` has it)."""

    async def view(self, workspace_id: UUID) -> WorkspaceAgents:
        """The workspace's switch and cap, and each agent."""
        ...


@dataclass(frozen=True)
class HomeFacts:
    """Reads the block's sources for one chat question (each ``None`` here: nothing of it is kept).

    A source that fails to read is "could not check" in the block, and its failure is logged.
    """

    summaries: Summaries | None = None
    timeline: Timeline | None = None
    proposals: Proposals | None = None
    emails: EmailsWaiting | None = None
    agents: Agents | None = None

    async def text(
        self,
        projects: Sequence[Project],
        requests: Callable[[], Awaitable[int]] | None = None,
        *,
        revenue: bool = True,
    ) -> str:
        """The block for these projects (the Board: every project; a project's chat: that one).

        ``requests`` counts the Customize requests waiting: the Board's only, so a project's chat has none.
        ``revenue=False`` for a project's chat, whose revenue cards are already in its facts.
        """
        newest: Mapping[str, SummaryRow] | None = {}
        if self.summaries is not None:
            newest = await self._read("daily summaries", self.summaries.newest())
        today: date | None = None
        changes: Mapping[str, Sequence[Change]] | None = {}
        if self.timeline is not None:
            today = await self._read("timeline", self.timeline.today())
            changes = None if today is None else await self._read("timeline", self.timeline.board_day(today))
        waiting = {p.workspace.slug: await self._waiting(p.workspace) for p in projects}
        counted = 0 if requests is None else await self._read("Customize requests", requests())
        seen: dict[str, WorkspaceAgents | None] = {}
        if self.agents is not None:
            for project in projects:
                seen[project.workspace.slug] = await self._read(
                    "agents", self.agents.view(project.workspace.workspace_id)
                )
        return home_facts_text(
            projects,
            newest=newest,
            changes=changes,
            today=today,
            waiting=waiting,
            requests=counted,
            revenue=revenue,
            agents=seen,
        )

    async def _waiting(self, workspace: WorkspaceRow) -> Waiting:
        emails: int | None = 0
        severe = 0
        if self.emails is not None:
            counted = await self._read("emails", self.emails.count(workspace.workspace_id))
            emails, severe = (None, 0) if counted is None else (counted.waiting, counted.severe)
        proposals: int | None = 0
        if self.proposals is not None:
            listed = await self._read("proposals", self.proposals.listed(workspace.workspace_id))
            proposals = None if listed is None else sum(1 for p in listed if p.status == "proposed")
        return Waiting(emails=emails, severe=severe, proposals=proposals)

    async def _read[T](self, source: str, call: Awaitable[T]) -> T | None:
        try:
            return await call
        except StoreError as exc:
            say(get_logger("agentzaaheen.api"), "home_facts_not_read", source=source, code=exc.code.value)
            return None


__all__ = [
    "MAX_LINE",
    "Agents",
    "HomeFacts",
    "Project",
    "Waiting",
    "agents_lines",
    "home_facts_text",
    "revenue_lines",
    "summary_counts",
    "today_lines",
    "waiting_lines",
    "yesterday_lines",
]
