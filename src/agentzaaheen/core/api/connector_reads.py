"""An agent reads its own project's live connector numbers (F15 slice 4).

The tools are ``github.read``, ``paddle.read`` and ``supabase.read``.

Each tool hands the agent **the card the Chairman sees** for its own project
(the Code, Revenue or Backend card), as plain text, exactly as the chat model
sees it. Nothing new is fetched: the dashboard already reads GitHub, Paddle and
Supabase every hour with its read-only keys, and an agent never touches a key
or the network through these tools. So:

- A tool reads only the project of the workspace the agent works in; it takes
  no arguments, so it cannot name another project.
- A card that is still sample (that connector is not live for this project, or
  is switched off) is never handed over as numbers: the agent is told it is not
  connected, so made-up numbers can never pass as real.
- Stale data is already "unknown" on the card (PRD F1.7), with the reason.
- Who may use which tool is decided by the agent's **frozen** job card (F15
  slice 1); the runner only takes the *run* from here, never the permission.

The answers are internal (our own business numbers) and, like every
connector's answer, untrusted (SECURITY §6.3): after one, the gate's split-run
rule closes the web tools for the rest of that run, so the numbers cannot be
carried out through a search or an address. Log lines name the tool and the
project only.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from uuid import UUID

from agentzaaheen.core.api.app import Portfolio
from agentzaaheen.core.api.facts import card_facts
from agentzaaheen.core.policy import RunTools, Target
from agentzaaheen.core.sdk import (
    DataClass,
    SourceError,
    SourceErrorCode,
    ToolLevel,
    ToolSpec,
    Trust,
    get_logger,
    say,
)
from agentzaaheen.core.store import WorkspaceRow

GITHUB_READ = "github.read"
PADDLE_READ = "paddle.read"
SUPABASE_READ = "supabase.read"
_AFTER = (
    "Our own numbers, read by code every hour; after this, web tools are closed for the rest of the run, "
    "so use them first. Takes no arguments: {}."
)
# Each tool: the card it hands over and what it holds.
_CARDS: Mapping[str, tuple[str, str, str]] = {
    GITHUB_READ: ("github", "GitHub", "This project's code on GitHub: open issues, open pull requests and "
                  "the newest build on its main branch (counts and the build's state only). "),
    PADDLE_READ: ("paddle", "Paddle", "This project's revenue from Paddle: monthly recurring revenue and "
                  "active subscribers (totals only, never a customer). "),
    SUPABASE_READ: ("supabase", "Supabase", "This project's Supabase backend: its health, its services and "
                    "how full its database disk is. "),
}  # fmt: skip
CONNECTOR_TOOLS: Mapping[str, ToolSpec] = {
    name: ToolSpec(
        name=name,
        level=ToolLevel.READ,
        output_data_class=DataClass.INTERNAL,
        outbound=False,
        result_trust=Trust.UNTRUSTED,  # what outside servers answered (SECURITY §6.3)
        description=what + _AFTER,
    )
    for name, (_card, _vendor, what) in _CARDS.items()
}

PortfolioNow = Callable[[], Portfolio]
ToolRunFn = Callable[[Mapping[str, object], Target | None], Awaitable[str]]
WorkspaceOf = Callable[[UUID], WorkspaceRow | None]


def not_connected(vendor: str, project: str) -> str:
    """What the agent is told when a project has no live card for that connector."""
    return (
        f"{vendor} is not connected for {project}: there are no real {vendor} numbers for this project. "
        "Say so; never guess them."
    )


class ConnectorReads:
    """Hands an asked agent's run the connector tools for its own workspace's project."""

    def __init__(self, portfolio: PortfolioNow, workspace_of: WorkspaceOf) -> None:
        """``portfolio``: the dashboard's numbers now; ``workspace_of``: an active workspace by its id."""
        self._portfolio = portfolio
        self._workspace_of = workspace_of
        self._log = get_logger("agentzaaheen.connector_reads")

    def answer(self, tool: str, workspace: WorkspaceRow) -> str:
        """The tool's answer for ``workspace``'s project: its live card as text, or "not connected"."""
        card_id, vendor, _what = _CARDS[tool]
        detail = self._portfolio().project(workspace.slug)
        card = next((c for c in detail.cards if c.id == card_id), None) if detail is not None else None
        if card is None or card.sample:
            say(self._log, "connector_tool_not_connected", tool=tool, project=workspace.slug)
            return not_connected(vendor, workspace.name)
        say(
            self._log,
            "connector_tool_read",
            tool=tool,
            project=workspace.slug,
            status=card.freshness.value,
        )
        return f"Project: {workspace.name}\n{card_facts(card)}"

    async def tools_for(self, workspace_id: UUID) -> RunTools:
        """How each connector tool runs for this workspace (the runner keeps the specs and the permission)."""
        workspace = self._workspace_of(workspace_id)
        if workspace is None:
            return RunTools()
        return RunTools(runs={name: self._run(name, workspace) for name in _CARDS})

    def _run(self, tool: str, workspace: WorkspaceRow) -> ToolRunFn:
        async def run(args: Mapping[str, object], _target: Target | None) -> str:
            if args:
                raise SourceError(SourceErrorCode.REFUSED, "this tool takes no arguments: {}")
            return self.answer(tool, workspace)

        return run
