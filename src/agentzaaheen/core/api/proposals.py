"""Proposals: what agents proposed, and the Chairman's decision on each (ADR-SEC-011, F20 slice 3b-2a).

Every route sits behind the workspace door (``/api/workspaces/{slug}/...``).
``GET .../proposals`` lists them, newest first. Approving is signed with
Windows Hello for that one proposal: the page asks ``.../proposals/{id}/options``
(refused with the reason if it cannot be approved now), then sends
``.../proposals/{id}/approve`` with the signed answer; an approved proposal
is sent once at that moment, and the answer says whether it went
(``proposal.sent``) or not (``proposal.send_failed`` with the reason).
Rejecting (``.../reject``) is done at once. A failed proposal can be proposed
again, once (``.../again``): a new proposal with the same arguments, still to
be approved. The arguments were written by an
agent: the page shows them as plain text, never as markup.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict

from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Decided, DecideVerdict, ProposalView
from agentzaaheen.core.store import StoreError, WorkspaceRow


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ProposalOut(_View):
    """One proposal on the page."""

    id: UUID
    run_id: UUID
    tool: str
    server: str | None
    server_tool: str | None
    arguments: dict[str, Any]
    status: str
    held: bool
    tainted: bool
    approved_at: datetime | None
    finished_at: datetime | None
    outcome: str | None
    created_at: datetime | None
    reached: str | None
    # Who made it: the run's agent (an agent's id, or a built-in job's name); None if unknown.
    agent: str | None = None


class ProposalsOut(_View):
    """A workspace's proposals, newest first."""

    proposals: tuple[ProposalOut, ...]


class DecidedOut(_View):
    """How a decision ended, and the list after it."""

    verdict: str
    outcome: str | None
    proposals: tuple[ProposalOut, ...]


class SignedIn(_View):
    """Windows Hello's signed answer for one proposal."""

    credential: dict[str, Any] | None = None


class StepUpOptionsOut(_View):
    """WebAuthn options for signing one proposal."""

    options: dict[str, Any]


class WorkspaceProposals(Protocol):
    """What the page needs (``policy.Proposals`` in real use)."""

    async def listed(self, workspace_id: UUID, *, limit: int = 50) -> list[ProposalView]:
        """The workspace's proposals, newest first."""
        ...

    async def approvable(self, workspace_id: UUID, action_id: UUID) -> DecideVerdict | None:
        """Why it cannot be approved now, or None."""
        ...

    async def options(self, action_id: UUID) -> dict[str, object]:
        """Windows Hello options for exactly this proposal."""
        ...

    async def approve(
        self, workspace_id: UUID, action_id: UUID, credential: dict[str, object] | None
    ) -> Decided:
        """Approve once signed, then send once."""
        ...

    async def reject(self, workspace_id: UUID, action_id: UUID) -> Decided:
        """Reject at once."""
        ...

    async def again(self, workspace_id: UUID, action_id: UUID) -> Decided:
        """Propose a failed one again, once."""
        ...


def _out(view: ProposalView) -> ProposalOut:
    return ProposalOut(
        id=view.id,
        run_id=view.run_id,
        tool=view.tool,
        server=view.server,
        server_tool=view.server_tool,
        arguments=dict(view.arguments),
        status=view.status,
        held=view.held,
        tainted=view.tainted,
        approved_at=view.approved_at,
        finished_at=view.finished_at,
        outcome=view.outcome,
        created_at=view.created_at,
        reached=view.reached,
        agent=view.agent,
    )


# A decision that happened, whatever its result: the page shows it with the list.
_DECIDED = frozenset(
    {DecideVerdict.SENT, DecideVerdict.SEND_FAILED, DecideVerdict.REJECTED, DecideVerdict.PROPOSED_AGAIN}
)


def proposal_routes(
    app: FastAPI, proposals: WorkspaceProposals | None, refuse_foreign: Callable[..., Any]
) -> None:
    """The proposals routes, every one behind the workspace door."""

    def ready() -> WorkspaceProposals:
        if proposals is None:
            raise HTTPException(status_code=503, detail="proposals.read_only")
        return proposals

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="proposals.store_unavailable") from None
        except PasskeyError as exc:
            raise HTTPException(status_code=409, detail=exc.code) from None

    async def listed(workspace: WorkspaceRow) -> tuple[ProposalOut, ...]:
        return tuple(_out(v) for v in await stored(ready().listed(workspace.workspace_id)))

    async def decided(workspace: WorkspaceRow, call: Awaitable[Decided]) -> DecidedOut:
        result = await stored(call)
        if result.verdict not in _DECIDED:
            raise HTTPException(status_code=409, detail=result.verdict.value)
        return DecidedOut(
            verdict=result.verdict.value, outcome=result.outcome, proposals=await listed(workspace)
        )

    @app.get("/api/workspaces/{slug}/proposals")
    async def list_proposals(workspace: InWorkspace) -> ProposalsOut:
        if proposals is None:
            return ProposalsOut(proposals=())
        return ProposalsOut(proposals=await listed(workspace))

    @app.post("/api/workspaces/{slug}/proposals/{action_id}/options", dependencies=[Depends(refuse_foreign)])
    async def proposal_options(workspace: InWorkspace, action_id: UUID) -> StepUpOptionsOut:
        problem = await stored(ready().approvable(workspace.workspace_id, action_id))
        if problem is not None:
            raise HTTPException(status_code=409, detail=problem.value)
        return StepUpOptionsOut(options=await stored(ready().options(action_id)))

    @app.post("/api/workspaces/{slug}/proposals/{action_id}/approve", dependencies=[Depends(refuse_foreign)])
    async def approve_proposal(workspace: InWorkspace, action_id: UUID, signed: SignedIn) -> DecidedOut:
        return await decided(workspace, ready().approve(workspace.workspace_id, action_id, signed.credential))

    @app.post("/api/workspaces/{slug}/proposals/{action_id}/reject", dependencies=[Depends(refuse_foreign)])
    async def reject_proposal(workspace: InWorkspace, action_id: UUID) -> DecidedOut:
        return await decided(workspace, ready().reject(workspace.workspace_id, action_id))

    @app.post("/api/workspaces/{slug}/proposals/{action_id}/again", dependencies=[Depends(refuse_foreign)])
    async def propose_again(workspace: InWorkspace, action_id: UUID) -> DecidedOut:
        return await decided(workspace, ready().again(workspace.workspace_id, action_id))
