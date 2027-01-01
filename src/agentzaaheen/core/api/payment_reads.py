"""An agent reads its own project's revenue, whichever payment service it connected: ``revenue.read``.

A job card used to name a vendor's tool, so an agent in a project with another payment service got no
numbers at all. This tool names none: it answers from every service in
:data:`~agentzaaheen.core.sdk.revenue.PAYMENT_SERVICES` that **the agent's own workspace** has connected.

- ``{}`` gives each connected service's Revenue card as the owner sees it; ``{"since": "7d"}`` or
  ``{"since": "30d"}`` the totals the daily summary kept for each of those days. No argument can name
  another workspace or project.
- Each service answers on its own, under its name. Nothing is ever added up across services or
  currencies, and the answer says so when there are several.
- What is not known is said as what it is: a read that failed, a connection not read yet, one that was
  stopped, or a check of the connections that did not work. Only a workspace whose connections were
  checked and hold no payment service is told that none is connected; none of these is ever a zero.
- Sample cards are never handed over.

Nothing new is fetched: the dashboard already reads each connection on its own schedule. The answer is
internal and untrusted, totals only, like the other connector reads (``connector_reads``), and who may
use the tool is decided by the agent's frozen job card.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal
from uuid import UUID

from agentzaaheen.core.api.connector_reads import (
    AFTER,
    HISTORY_ARGS,
    SINCE,
    CardShown,
    Clock,
    History,
    PortfolioNow,
    Statuses,
    WorkspaceOf,
    history_text,
    since_problem,
    stand_of,
)
from agentzaaheen.core.api.facts import card_facts
from agentzaaheen.core.api.home_facts import REVENUE_CARD
from agentzaaheen.core.api.summary import read_summary
from agentzaaheen.core.api.views import Card
from agentzaaheen.core.policy import RunTools, Target
from agentzaaheen.core.policy.data_sources import PartlyRead, SourceState
from agentzaaheen.core.sdk import DataClass, ToolLevel, ToolSpec, Trust, get_logger, say
from agentzaaheen.core.sdk.revenue import PAYMENT_SERVICES, REVENUE_READ, PaymentService
from agentzaaheen.core.store import StoreError, SummaryRow, WorkspaceRow

REVENUE_TOOLS: Mapping[str, ToolSpec] = {
    REVENUE_READ: ToolSpec(
        name=REVENUE_READ,
        level=ToolLevel.READ,
        output_data_class=DataClass.INTERNAL,
        outbound=False,
        result_trust=Trust.UNTRUSTED,  # what outside servers answered (SECURITY §6.3)
        description="This project's revenue from each payment service it has connected: recurring revenue, "
        "subscribers, payments and refunds (totals only, never a customer). It names the service each number "
        "comes from, and says so when none is connected. " + HISTORY_ARGS + AFTER,
    )
}

# read: a real card with usable numbers; failed: its read did not work or is too old; waiting: connected,
# nothing read yet; stopped: its key can now change things; unchecked: we could not look; none: not connected.
State = Literal["read", "failed", "waiting", "stopped", "unchecked", "none"]
_BY_STATUS: Mapping[str, State] = {"live": "waiting", "failing": "failed", "refused_now_writes": "stopped"}
_NOT_ZERO = "Its numbers are unknown: say so. That is not zero, and not the same as not connected."


@dataclass(frozen=True)
class Standing:
    """One payment service in one workspace: how it stands, and its Revenue card if it has a real one."""

    service: PaymentService
    state: State
    card: Card | None = None

    @property
    def shown(self) -> CardShown:
        """Its card, as the daily summaries keep it."""
        return CardShown(self.service.card, self.service.name, REVENUE_CARD)


def no_payment_service(project: str) -> str:
    """What the agent is told when its project has no payment service."""
    return (
        f"No payment service is connected to this app for {project}, so there are no revenue numbers here. "
        "Say exactly that. It does not say that the product uses none: what it uses is a separate fact. "
        "Never guess the numbers, and never call it zero revenue. The owner can connect one on the "
        "Customize page."
    )


def _note(found: Standing) -> tuple[str, ...]:
    """What to know before reading a service's numbers; nothing when they were read well."""
    name = found.service.name
    if found.state == "failed":
        return (f"{name} is connected, but it could not be read. {_NOT_ZERO}",)
    if found.state == "waiting":
        why = "it was not read yet, or reading it is switched off"
        return (f"{name} is connected, but there are no numbers from it now ({why}). {_NOT_ZERO}",)
    if found.state == "stopped":
        why = "its key can now change things, so the owner must give a new read-only key"
        return (f"{name} is connected, but reading it was stopped: {why}. {_NOT_ZERO}",)
    if found.state == "none":
        return (f"{name} is not connected now; these are the totals kept while it was.",)
    return ()


def _unchecked(found: Sequence[Standing]) -> tuple[str, ...]:
    names = " or ".join(f.service.name for f in found if f.state == "unchecked")
    if not names:
        return ()
    return (f"Whether {names} is connected could not be checked just now: say so, not that it is not.",)


def _apart(found: Sequence[Standing]) -> tuple[str, ...]:
    """How to use the numbers of several services."""
    if len(found) < 2:
        return ()
    names = ", ".join(f.service.name for f in found)
    return (
        f"Several payment services ({names}), each on its own below. Say which one each number comes from; "
        "never add two services or two currencies together.",
    )


class PaymentReads:
    """Hands an asked agent's run ``revenue.read`` for its own workspace's project."""

    def __init__(  # noqa: PLR0913  # the numbers, whose they are, how each connection stands, the days kept
        self,
        portfolio: PortfolioNow,
        workspace_of: WorkspaceOf,
        *,
        statuses: Statuses | None = None,
        history: History | None = None,
        clock: Clock | None = None,
        services: Sequence[PaymentService] = PAYMENT_SERVICES,
    ) -> None:
        """``portfolio``: the dashboard's numbers now; ``workspace_of``: an active workspace by its id.

        ``statuses`` says how a workspace's connections stand (none: only the cards are looked at);
        ``history`` reads the daily summaries and ``clock`` says what day it is (none: only the newest).
        """
        self._portfolio = portfolio
        self._workspace_of = workspace_of
        self._statuses = statuses
        self._history = history
        self._clock = clock
        self._services = tuple(services)
        self._log = get_logger("agentzaaheen.payment_reads")

    async def tools_for(self, workspace_id: UUID) -> RunTools:
        """How ``revenue.read`` runs for this workspace (the runner keeps the spec and the permission)."""
        workspace = self._workspace_of(workspace_id)
        if workspace is None:
            return RunTools()

        async def run(args: Mapping[str, object], _target: Target | None) -> str:
            if not args:
                return await self.newest(workspace)
            problem = since_problem(args)
            if problem is not None:
                say(self._log, "connector_tool_bad_args", tool=REVENUE_READ, project=workspace.slug)
                return f"Not read: {problem}. {HISTORY_ARGS.strip()}"
            return await self.days(workspace, SINCE[str(args["since"])])

        found = await self._standings(workspace)
        linked = {f.service.name: None if f.state == "unchecked" else f.state != "none" for f in found}
        return RunTools(runs={REVENUE_READ: run}, stands={REVENUE_READ: _as_source(found)}, linked=linked)

    async def newest(self, workspace: WorkspaceRow) -> str:
        """Each connected service's Revenue card as text, or why there are no numbers."""
        found = await self._standings(workspace)
        shown = [f for f in found if f.state not in ("none", "unchecked")]
        if not shown:
            return self._nothing(workspace, found)
        lines = [f"Project: {workspace.name}", *_apart(shown)]
        for one in shown:
            self._said(workspace, one)
            lines += [f"From {one.service.name}:", *_note(one)]
            if one.card is not None:
                lines.append(card_facts(one.card))
        return _told("\n".join((*lines, *_unchecked(found))), found)

    async def days(self, workspace: WorkspaceRow, days: int) -> str:
        """Each service's totals for each of the last ``days`` days, from the daily summaries.

        A service that is no longer connected is still shown for the days it has numbers.
        """
        if self._history is None or self._clock is None:
            return "Day-by-day numbers cannot be read here: only {} works (the newest totals)."
        found = await self._standings(workspace)
        today = self._clock().date()
        rows = await self._history(workspace, today, min(days + 1, 31))
        kept = _cards_kept(rows, today - timedelta(days=days - 1), today)
        shown = [f for f in found if f.state not in ("none", "unchecked") or f.service.card in kept]
        if not shown:
            return self._nothing(workspace, found)
        say(
            self._log,
            "connector_tool_history",
            tool=REVENUE_READ,
            project=workspace.slug,
            count=len(rows),
        )
        cards = tuple(f.service.card for f in shown)
        lines = list(_apart(shown))
        for one in shown:
            lines += _note(one)
            lines.append(
                history_text(one.shown, workspace.name, rows, days=days, today=today, together=cards)
            )
        return _told("\n".join((*lines, *_unchecked(found))), found)

    async def connected(self, workspace: WorkspaceRow) -> bool | None:
        """Whether the workspace has a payment service connected; ``None``: that could not be checked."""
        states = {found.state for found in await self._standings(workspace)}
        if states - {"none", "unchecked"}:
            return True
        return None if "unchecked" in states else False

    async def _standings(self, workspace: WorkspaceRow) -> list[Standing]:
        """How each payment service stands in ``workspace``, in the list's order."""
        detail = self._portfolio().project(workspace.slug)
        cards = {} if detail is None else {c.id: c for c in detail.cards if c.connected and not c.sample}
        statuses: Mapping[str, str] | None = {}
        if self._statuses is not None and any(s.card not in cards for s in self._services):
            try:
                statuses = await self._statuses(workspace)
            except StoreError as exc:
                statuses = None
                say(
                    self._log,
                    "revenue_tool_not_checked",
                    tool=REVENUE_READ,
                    project=workspace.slug,
                    code=exc.code.value,
                )
        return [_standing(service, cards.get(service.card), statuses) for service in self._services]

    def _nothing(self, workspace: WorkspaceRow, found: Sequence[Standing]) -> str:
        """No service to answer from: none is connected, or that could not be checked."""
        unchecked = _unchecked(found)
        if unchecked:
            return _told("\n".join((f"Project: {workspace.name}", *unchecked)), found)
        say(self._log, "connector_tool_not_connected", tool=REVENUE_READ, project=workspace.slug)
        return no_payment_service(workspace.name)

    def _said(self, workspace: WorkspaceRow, one: Standing) -> None:
        say(
            self._log,
            "revenue_tool_read",
            tool=REVENUE_READ,
            project=workspace.slug,
            source=one.service.connector,
            status=one.state if one.card is None else one.card.freshness.value,
        )


def _as_source(found: Sequence[Standing]) -> SourceState:
    """How all the payment services stand together: not set up only when each was checked and none is.

    Ready only when each was checked and every connected one was read.
    """
    connected = [f for f in found if f.state not in ("none", "unchecked")]
    if not connected:
        unsure = any(f.state == "unchecked" for f in found)
        return SourceState.UNCHECKED if unsure else SourceState.NOT_SET_UP
    given = [f for f in connected if f.card is not None and stand_of(f.card) is SourceState.READY]
    if not given:
        return SourceState.UNREADABLE
    known = [f for f in found if f.state != "none"]  # one nobody could look at may be connected too
    return SourceState.READY if len(given) == len(known) else SourceState.PARTLY


def _told(text: str, found: Sequence[Standing]) -> str:
    """``text``, marked as only partly read when a service failed or could not be looked at."""
    whole = all(f.state in ("read", "none") for f in found)
    return text if whole else PartlyRead(text, "source.unavailable")


def _standing(service: PaymentService, card: Card | None, statuses: Mapping[str, str] | None) -> Standing:
    """``service`` from its real card if it has one, else from its connection's status."""
    if card is not None:
        return Standing(service, "read" if card.freshness.usable else "failed", card)
    if statuses is None:
        return Standing(service, "unchecked")
    return Standing(service, _BY_STATUS.get(statuses.get(service.connector, ""), "none"))


def _cards_kept(rows: Sequence[SummaryRow], first: date, last: date) -> frozenset[str]:
    """The cards with numbers in any daily summary from ``first`` to ``last``."""
    summaries = (read_summary(row.facts) for row in rows if first <= row.day <= last)
    return frozenset(s.card for summary in summaries if summary is not None for s in summary.sources)
