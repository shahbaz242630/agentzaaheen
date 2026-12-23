"""Chain results on the Proposals tab (ADR-049 slice d): behind the workspace door, decided from our page.

The Board reviewer's note and the run's answers are a model's words: they come back as data, and a
refusal is a plain code. Each chain on the Agents tab carries its last review.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.agent_chains import DashboardChains
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.chain_results import (
    ChainResultsOut,
    DashboardChainResults,
    Decision,
    result_out,
    review_out,
)
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.board_list import (
    BOARD_AGENT_SENT_BACK_REASON,
    BOARD_FIXED_REASON,
    BOARD_SENT_BACK_REASON,
)
from agentzaaheen.core.policy.chain_results import ChainResult, ResultVerdict
from agentzaaheen.core.sdk import DataClass, Evidence, Finding, FindingKind, Severity, Trust
from agentzaaheen.core.store import (
    AgentChain,
    BoardFix,
    ChainReview,
    ChainState,
    ResultDecision,
    ReviewVerdict,
    StoreError,
    StoreErrorCode,
    WorkspaceRow,
)
from agentzaaheen.core.store.board_settings import BOARD_ACTOR
from tests.fixtures.principals import OWNER, acting_as, as_owner

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
A, B = UUID(int=1), UUID(int=2)
CHAIN, RUN, TASK, REVIEW = UUID(int=9), UUID(int=10), UUID(int=12), UUID(int=30)
BASE = "/api/workspaces/eva/chain-results"
EVA = WorkspaceRow(UUID(int=77), "eva", "Eva")
KEPT = ChainReview(
    REVIEW, CHAIN, RUN, TASK, NOW, ReviewVerdict.READY, "<b>It answers the task.</b>", ("Add a date.",),
    model="claude-sonnet-5-5", cost_micro=12_300,
)  # fmt: skip
ANSWER = Finding(
    tenant_id=UUID(int=3), project_id=EVA.workspace_id, run_id=TASK, kind=FindingKind.INFO,
    severity=Severity.P3, title="Status pages", body="Three pages.", evidence=(Evidence(url="https://example.com"),),
    trust=Trust.UNTRUSTED, data_class=DataClass.INTERNAL,
)  # fmt: skip


class FakeResults:
    def __init__(self, verdict: str = ResultVerdict.DONE) -> None:
        self.verdict = verdict
        self.decided: list[tuple[UUID, str]] = []
        self.fail = False

    async def view(self, workspace: WorkspaceRow) -> ChainResultsOut:
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        one = result_out(ChainResult(KEPT, "Morning news", (ANSWER,), tainted=False))
        return ChainResultsOut(connected=True, undecided=1, results=(one,))

    async def decide(self, workspace: WorkspaceRow, review_id: UUID, decision: Decision) -> str:
        self.decided.append((review_id, decision))
        return self.verdict


def client(results: FakeResults | None) -> TestClient:
    app = create_app(SamplePortfolio(NOW), chain_results=results, owner=as_owner)
    return TestClient(app, base_url="http://127.0.0.1")


def test_the_list_carries_the_result_and_the_review_as_plain_data() -> None:
    shown = client(FakeResults()).get(BASE).json()
    assert shown["undecided"] == 1
    (one,) = shown["results"]
    assert one["chain_name"] == "Morning news"
    assert one["answers"] == [{"title": "Status pages", "body": "Three pages."}]
    review = one["review"]
    assert (review["verdict"], review["summary"], review["points"]) == (
        "ready", "<b>It answers the task.</b>", ["Add a date."],
    )  # fmt: skip
    assert (review["skipped"], review["reason"], review["cost_usd"], review["decision"]) == (
        None, None, "0.0123", None,
    )  # fmt: skip
    assert client(None).get(BASE).json() == {"connected": False, "undecided": 0, "results": []}


def test_a_decision_goes_through_and_answers_the_list_refusals_are_plain_codes() -> None:
    results = FakeResults()
    done = client(results).post(f"{BASE}/{REVIEW}/decide", json={"decision": "set_aside"}, headers=OURS)
    assert done.status_code == 200
    assert done.json()["undecided"] == 1
    assert results.decided == [(REVIEW, "set_aside")]
    for verdict in (ResultVerdict.DECIDED, ResultVerdict.NOT_ALLOWED, ResultVerdict.UNKNOWN):
        refused = client(FakeResults(verdict)).post(
            f"{BASE}/{REVIEW}/decide", json={"decision": "accepted"}, headers=OURS
        )
        assert (refused.status_code, refused.json()["detail"]) == (409, verdict.value)


def test_only_our_page_may_decide_and_only_accept_or_set_aside() -> None:
    results = FakeResults()
    foreign = client(results).post(f"{BASE}/{REVIEW}/decide", json={"decision": "accepted"})
    assert foreign.status_code == 403
    odd = client(results).post(f"{BASE}/{REVIEW}/decide", json={"decision": "approved"}, headers=OURS)
    assert odd.status_code == 422
    assert results.decided == []
    none = client(None).post(f"{BASE}/{REVIEW}/decide", json={"decision": "accepted"}, headers=OURS)
    assert (none.status_code, none.json()["detail"]) == (503, "chain_result.not_connected")


def test_a_database_that_does_not_answer_is_a_503() -> None:
    results = FakeResults()
    results.fail = True
    answered = client(results).get(BASE)
    assert (answered.status_code, answered.json()["detail"]) == (503, "chain_result.store_unavailable")


def test_a_skipped_review_says_why_in_plain_words() -> None:
    skipped = ChainReview(REVIEW, CHAIN, RUN, TASK, NOW, skipped="review.no_budget")
    out = review_out(skipped)
    assert (out.verdict, out.skipped, out.cost_usd) == (None, "review.no_budget", "0.0000")
    assert out.reason == "Not reviewed: this month's Claude budget for reviews is used up."
    decided = review_out(
        ChainReview(
            REVIEW,
            CHAIN,
            RUN,
            TASK,
            NOW,
            skipped="review.no_model",
            decision=ResultDecision.ACCEPTED,
            decided_by=OWNER.actor,
            decided_at=NOW,
        )
    )
    assert (decided.decision, decided.decided_by) == ("accepted", OWNER.actor)


class FakeControl:
    def __init__(self) -> None:
        self.decided: list[tuple[UUID, ResultDecision, str]] = []

    async def listed(self, workspace_id: UUID) -> list[ChainResult]:
        return [ChainResult(KEPT, "Morning news", (ANSWER,), tainted=True)]

    async def undecided(self, workspace_id: UUID) -> int:
        return 1

    async def latest_by_chain(self, workspace_id: UUID) -> dict[UUID, ChainReview]:
        return {CHAIN: KEPT}

    async def decide(
        self, workspace_id: UUID, review_id: UUID, decision: ResultDecision, *, principal: Principal
    ) -> ResultVerdict:
        self.decided.append((review_id, decision, principal.actor))
        return ResultVerdict.DONE


def test_the_dashboards_part_lists_and_decides_for_the_person_acting() -> None:
    control = FakeControl()

    async def get_control() -> Any:
        return control

    part = DashboardChainResults(get_control)

    async def body() -> tuple[ChainResultsOut, str]:
        return await part.view(EVA), await acting_as(OWNER, part.decide(EVA, REVIEW, "accepted"))

    view, verdict = asyncio.run(body())
    assert (view.undecided, view.results[0].tainted, verdict) == (1, True, "chain_result.done")
    assert control.decided == [(REVIEW, ResultDecision.ACCEPTED, OWNER.actor)]


def test_each_chain_on_the_agents_tab_carries_its_last_review() -> None:
    who = OWNER.actor
    chains = [
        AgentChain(CHAIN, "Morning news", "T", (A, B), ChainState.ON, who, NOW, who, NOW, NOW),
        AgentChain(UUID(int=11), "Evening", "T", (A, B), ChainState.ON, who, NOW, who, NOW, NOW),
    ]

    class Control:
        async def listed(self, workspace_id: UUID) -> list[AgentChain]:
            return chains

        async def last_steps(self, workspace_id: UUID) -> dict[UUID, Any]:
            return {}

    class Agents:
        async def view(self, workspace_id: UUID) -> Any:
            class Seen:
                agents: tuple[Any, ...] = ()

            return Seen()

    async def control() -> Any:
        return Control()

    async def agents() -> Any:
        return Agents()

    async def zone() -> ZoneInfo:
        return ZoneInfo("Asia/Dubai")

    async def results() -> Any:
        return FakeControl()

    view = asyncio.run(DashboardChains(control, agents, None, zone=zone, results=results).view(EVA))
    first, second = view.chains
    assert first.last_review is not None
    assert first.last_review.verdict == "ready"
    assert second.last_review is None
    plain = asyncio.run(DashboardChains(control, agents, None, zone=zone).view(EVA))
    assert [c.last_review for c in plain.chains] == [None, None]


def test_a_result_the_board_accepted_is_marked_with_its_reason_and_its_taint() -> None:
    """ADR-051: "Accepted by the Board" and why; the web taint stays on the result."""
    by_board = ChainReview(
        REVIEW, CHAIN, RUN, TASK, NOW, ReviewVerdict.READY, "It answers the task.", (),
        model="claude-sonnet-5-5",
        decision=ResultDecision.ACCEPTED, decided_by="system:board", decided_at=NOW, untrusted=True,
    )  # fmt: skip
    out = result_out(ChainResult(by_board, "Morning news", (ANSWER,), tainted=False))
    assert out.untrusted is True
    assert out.review.decided_by_board is True
    assert out.review.board_reason is not None
    assert out.review.board_reason.startswith("The reviewer said it is ready with no points")
    by_person = review_out(KEPT)
    assert (by_person.decided_by_board, by_person.board_reason) == (False, None)
    assert result_out(ChainResult(KEPT, "Morning news", (ANSWER,), tainted=False)).untrusted is None


# ---- a single agent's scheduled result (0079)

AGENTS = replace(KEPT, chain_id=None, agent_id=B, decided_by=BOARD_ACTOR, decided_at=NOW, untrusted=True)


def test_what_the_board_did_is_said_for_a_chain_and_for_an_agent() -> None:
    sent = replace(AGENTS, decision=ResultDecision.SENT_BACK)
    assert review_out(sent).board_reason == BOARD_AGENT_SENT_BACK_REASON
    assert review_out(replace(sent, chain_id=CHAIN, agent_id=None)).board_reason == BOARD_SENT_BACK_REASON
    assert review_out(replace(AGENTS, decision=ResultDecision.FIXED)).board_reason == BOARD_FIXED_REASON


def test_the_boards_own_version_is_shown_with_whether_it_is_final_and_its_taint() -> None:
    own = BoardFix(REVIEW, NOW, NOW, "Final post", "Better.", read_outside=True)
    fixed = replace(AGENTS, decision=ResultDecision.FIXED)
    shown = result_out(ChainResult(fixed, "Writer", (ANSWER,), tainted=False, task="Write a post.", own=own))
    assert (shown.kind, shown.agent_id, shown.chain_id, shown.untrusted) == ("agent", B, None, True)
    version = shown.own_version
    assert version is not None
    assert (version.title, version.finished, version.is_final) == ("Final post", True, True)
    assert (version.refused, version.reason, version.read_outside) == (None, None, True)


def test_a_version_that_failed_its_checks_says_why_and_is_not_final() -> None:
    own = BoardFix(REVIEW, NOW, NOW, "Final post", "Use 9 cans.", refused="board.fix_checks")
    waits = replace(AGENTS, decision=None, decided_by=None, decided_at=None)
    version = result_out(ChainResult(waits, "Writer", (ANSWER,), tainted=False, own=own)).own_version
    assert version is not None
    assert (version.refused, version.is_final) == ("board.fix_checks", False)
    assert version.reason == "The Board's own version did not pass the checks an agent's answer gets."
