"""Chain results on the Proposals tab (ADR-049 slice d, F22).

Every route sits behind the workspace door (``/api/workspaces/{slug}/...``):

- ``GET .../chain-results``: the workspace's finished chain runs, newest first,
  each with its result (the last step's answers: titles and bodies), the Board
  reviewer's note (``ready`` / ``needs_changes`` / ``do_not_use``, a summary and
  up to 5 points) or why it was not reviewed (a ``review.*`` code with its plain
  words), and the decision once made (``decided_by_board`` with its reason when
  the Board accepted it itself, ADR-051), and ``untrusted`` when a step read
  outside text; plus ``undecided``, how many wait for a
  decision (Home's "Action required" counts it). Anyone with a role here reads
  it, as they read the agents' answers on the Agents tab.
- ``POST .../chain-results/{id}/decide`` with ``{"decision": "accepted"}`` or
  ``{"decision": "set_aside"}``: an owner's or admin's, no passkey (nothing
  leaves Agent Zaaheen), once. A refusal is a plain code (409):
  ``chain_result.not_allowed``, ``chain_result.unknown``,
  ``chain_result.decided``.

The answers and the reviewer's words are a model's: the page shows them as
plain text, never as markup.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.llm_gateway.model_map import usd
from agentzaaheen.core.policy.board_list import BOARD_REASON
from agentzaaheen.core.policy.chain_results import ChainResult, ChainResults, ResultVerdict
from agentzaaheen.core.sdk import explain
from agentzaaheen.core.store import ChainReview, ResultDecision, StoreError, WorkspaceRow
from agentzaaheen.core.store.board_settings import BOARD_ACTOR
from agentzaaheen.core.store.chain_reviews import MAX_POINTS

type Verdict = Literal["ready", "needs_changes", "do_not_use"]
type Decision = Literal["accepted", "set_aside"]


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ReviewOut(_View):
    """The Board reviewer's note on a run, or why there is none (``skipped`` and ``reason``)."""

    verdict: Verdict | None
    summary: str | None
    points: tuple[str, ...] = Field(max_length=MAX_POINTS)
    skipped: str | None  # a "review.*" code
    reason: str | None  # its plain words, e.g. "Not reviewed: no Claude key is saved for the Board reviewer."
    model: str | None
    cost_usd: str  # what the review cost, e.g. "0.0123" (0 when it was not sent)
    at: datetime
    decision: Decision | None
    decided_by: str | None
    decided_at: datetime | None
    decided_by_board: bool = False  # accepted by the Board itself (ADR-051), not a person
    board_reason: str | None = None  # why, in plain words, when the Board decided


class AnswerOut(_View):
    """One answer of the run's last step: its title and body, as the agent wrote them (plain text)."""

    title: str
    body: str


class ChainResultOut(_View):
    """One finished chain run: which chain, its result, its review, its decision."""

    id: UUID  # the review's id: what a decision names
    chain_id: UUID
    chain_name: str
    chain_run: UUID
    answers: tuple[AnswerOut, ...]
    tainted: bool  # it may hold customer words
    untrusted: bool | None = None  # a step read outside text (web); None: not known (reviewed before 0074)
    review: ReviewOut


class ChainResultsOut(_View):
    """A workspace's chain results, newest first, and how many wait for a decision."""

    connected: bool
    undecided: int = Field(ge=0)
    results: tuple[ChainResultOut, ...]


class DecisionIn(_View):
    """Accept the result, or set it aside."""

    decision: Decision


class ChainResultsApi(Protocol):
    """What the routes need (``DashboardChainResults`` in real use)."""

    async def view(self, workspace: WorkspaceRow) -> ChainResultsOut:
        """The workspace's chain results."""
        ...

    async def decide(self, workspace: WorkspaceRow, review_id: UUID, decision: Decision) -> str:
        """Record a decision as the person acting; its verdict (``chain_result.done`` or why not)."""
        ...


def review_out(review: ChainReview) -> ReviewOut:
    """A review as the page shows it, with its plain reason when it was not reviewed."""
    skipped = review.skipped
    return ReviewOut(
        verdict=None if review.verdict is None else review.verdict.value,
        summary=review.summary,
        points=review.points,
        skipped=skipped,
        reason=None if skipped is None else explain(skipped).what,
        model=review.model,
        cost_usd=usd(review.cost_micro),
        at=review.created_at,
        decision=None if review.decision is None else review.decision.value,
        decided_by=review.decided_by,
        decided_at=review.decided_at,
        decided_by_board=review.decided_by == BOARD_ACTOR,
        board_reason=BOARD_REASON if review.decided_by == BOARD_ACTOR else None,
    )


def result_out(result: ChainResult) -> ChainResultOut:
    """One chain result as the page shows it."""
    return ChainResultOut(
        id=result.review.review_id,
        chain_id=result.review.chain_id,
        chain_name=result.chain_name,
        chain_run=result.review.chain_run,
        answers=tuple(AnswerOut(title=f.title, body=f.body) for f in result.answers),
        tainted=result.tainted,
        untrusted=result.review.untrusted,
        review=review_out(result.review),
    )


class DashboardChainResults:
    """The Proposals tab's chain results on this laptop, decided by the person the request acts for."""

    def __init__(self, control: Callable[[], Awaitable[ChainResults]]) -> None:
        self._control = control  # opens the database on first use

    async def view(self, workspace: WorkspaceRow) -> ChainResultsOut:
        """The workspace's chain results and the count still undecided."""
        control = await self._control()
        results = await control.listed(workspace.workspace_id)
        return ChainResultsOut(
            connected=True,
            undecided=await control.undecided(workspace.workspace_id),
            results=tuple(result_out(r) for r in results),
        )

    async def decide(self, workspace: WorkspaceRow, review_id: UUID, decision: Decision) -> str:
        """Accept or set aside, once, as the person acting."""
        verdict = await (await self._control()).decide(
            workspace.workspace_id, review_id, ResultDecision(decision), principal=acting()
        )
        return verdict.value


def chain_result_routes(
    app: FastAPI, results: ChainResultsApi | None, refuse_foreign: Callable[..., Any]
) -> None:
    """The chain results routes, every one behind the workspace door."""

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="chain_result.store_unavailable") from None

    @app.get("/api/workspaces/{slug}/chain-results")
    async def list_chain_results(workspace: InWorkspace) -> ChainResultsOut:
        if results is None:
            return ChainResultsOut(connected=False, undecided=0, results=())
        return await stored(results.view(workspace))

    @app.post(
        "/api/workspaces/{slug}/chain-results/{review_id}/decide", dependencies=[Depends(refuse_foreign)]
    )
    async def decide_chain_result(
        workspace: InWorkspace, review_id: UUID, wanted: DecisionIn
    ) -> ChainResultsOut:
        if results is None:
            raise HTTPException(status_code=503, detail="chain_result.not_connected")
        verdict = await stored(results.decide(workspace, review_id, wanted.decision))
        if verdict != ResultVerdict.DONE:
            raise HTTPException(status_code=409, detail=verdict)
        return await stored(results.view(workspace))
