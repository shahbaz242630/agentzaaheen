"""The proposals routes: behind the workspace door; approving needs a signature for exactly that proposal."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Decided, DecideVerdict, ProposalView
from agentzaaheen.core.store import StoreError, StoreErrorCode

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
ACTION = UUID("11111111-2222-4333-8444-555555555555")
RUN = UUID("22222222-3333-4444-8555-666666666666")
OTHER = UUID("33333333-4444-4555-8666-777777777777")


def view(status: str = "proposed") -> ProposalView:
    return ProposalView(
        id=ACTION,
        run_id=RUN,
        tool="mcp.example.send",
        server="example",
        server_tool="send",
        arguments={"to": "team", "text": "<b>not markup</b>"},
        status=status,
        held=False,
        tainted=True,
        approved_at=None,
        finished_at=None,
        outcome=None,
        created_at=NOW,
        reached=None,
        agent=str(OTHER),
    )


class FakeProposals:
    """Records what it was asked; approving without a signature needs a passkey, like the real one."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.fail: Exception | None = None
        self.send = Decided(DecideVerdict.SENT, "mcp_call.done")

    async def listed(self, workspace_id: UUID, *, limit: int = 50) -> list[ProposalView]:
        self.calls.append(("listed", limit))
        if self.fail is not None:
            raise self.fail
        return [view()]

    async def approvable(self, workspace_id: UUID, action_id: UUID) -> DecideVerdict | None:
        self.calls.append(("approvable", action_id))
        return None if action_id == ACTION else DecideVerdict.UNKNOWN

    async def options(self, action_id: UUID) -> dict[str, object]:
        self.calls.append(("options", action_id))
        if self.fail is not None:
            raise self.fail
        return {"challenge": "c"}

    async def approve(
        self, workspace_id: UUID, action_id: UUID, credential: dict[str, object] | None
    ) -> Decided:
        self.calls.append(("approve", (action_id, credential)))
        if credential is None:
            return Decided(DecideVerdict.NEEDS_PASSKEY)
        return self.send

    async def reject(self, workspace_id: UUID, action_id: UUID) -> Decided:
        self.calls.append(("reject", action_id))
        return Decided(DecideVerdict.REJECTED if action_id == ACTION else DecideVerdict.UNKNOWN)

    async def again(self, workspace_id: UUID, action_id: UUID) -> Decided:
        self.calls.append(("again", action_id))
        return Decided(DecideVerdict.PROPOSED_AGAIN if action_id == ACTION else DecideVerdict.NOT_FAILED)


def client(proposals: FakeProposals | None) -> TestClient:
    return TestClient(create_app(SamplePortfolio(NOW), proposals=proposals), base_url="http://127.0.0.1")


def post(c: TestClient, path: str, body: object | None = None) -> httpx.Response:
    response: httpx.Response = c.post(path, json=body or {}, headers=OURS)
    return response


def test_proposals_are_listed_with_their_arguments_as_data() -> None:
    fake = FakeProposals()
    (shown,) = client(fake).get("/api/workspaces/eva/proposals").json()["proposals"]
    assert shown["arguments"] == {"to": "team", "text": "<b>not markup</b>"}
    assert (shown["tool"], shown["server"], shown["server_tool"], shown["tainted"]) == (
        "mcp.example.send",
        "example",
        "send",
        True,
    )
    assert shown["agent"] == str(OTHER)  # who made it: the Proposals tab names the agent


def test_without_a_database_the_list_is_empty_and_nothing_can_be_decided() -> None:
    c = client(None)
    assert c.get("/api/workspaces/eva/proposals").json() == {"proposals": []}
    refused = post(c, f"/api/workspaces/eva/proposals/{ACTION}/reject")
    assert (refused.status_code, refused.json()["detail"]) == (503, "proposals.read_only")


def test_approving_needs_options_then_a_signed_answer_and_says_how_the_send_went() -> None:
    fake = FakeProposals()
    c = client(fake)
    options = post(c, f"/api/workspaces/eva/proposals/{ACTION}/options")
    assert options.json() == {"options": {"challenge": "c"}}
    unsigned = post(c, f"/api/workspaces/eva/proposals/{ACTION}/approve")
    assert (unsigned.status_code, unsigned.json()["detail"]) == (409, "proposal.needs_passkey")
    signed = post(c, f"/api/workspaces/eva/proposals/{ACTION}/approve", {"credential": {"id": "x"}})
    assert (signed.json()["verdict"], signed.json()["outcome"]) == ("proposal.sent", "mcp_call.done")
    fake.send = Decided(DecideVerdict.SEND_FAILED, "mcp_call.changed")
    failed = post(c, f"/api/workspaces/eva/proposals/{ACTION}/approve", {"credential": {"id": "x"}})
    assert (failed.status_code, failed.json()["verdict"]) == (200, "proposal.send_failed")  # it happened


def test_options_for_a_proposal_that_cannot_be_approved_say_why() -> None:
    fake = FakeProposals()
    refused = post(client(fake), f"/api/workspaces/eva/proposals/{OTHER}/options")
    assert (refused.status_code, refused.json()["detail"]) == (409, "proposal.unknown")
    assert ("options", OTHER) not in fake.calls  # no challenge was made for it


def test_rejecting_is_done_at_once() -> None:
    c = client(FakeProposals())
    done = post(c, f"/api/workspaces/eva/proposals/{ACTION}/reject")
    assert done.json()["verdict"] == "proposal.rejected"
    unknown = post(c, f"/api/workspaces/eva/proposals/{OTHER}/reject")
    assert (unknown.status_code, unknown.json()["detail"]) == (409, "proposal.unknown")


def test_a_store_or_passkey_problem_is_a_plain_refusal() -> None:
    fake = FakeProposals()
    c = client(fake)
    fake.fail = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    down = c.get("/api/workspaces/eva/proposals")
    assert (down.status_code, down.json()["detail"]) == (503, "proposals.store_unavailable")
    fake.fail = PasskeyError("passkey.no_passkey")
    no_key = post(c, f"/api/workspaces/eva/proposals/{ACTION}/options")
    assert (no_key.status_code, no_key.json()["detail"]) == (409, "passkey.no_passkey")


def test_decisions_come_only_from_our_own_page() -> None:
    fake = FakeProposals()
    c = client(fake)
    foreign = c.post(f"/api/workspaces/eva/proposals/{ACTION}/reject", json={})
    assert foreign.status_code == 403
    unknown = post(c, f"/api/workspaces/nowhere/proposals/{ACTION}/reject")
    assert unknown.status_code == 404
    assert fake.calls == []


def test_a_failed_proposal_is_proposed_again_from_our_page_only() -> None:
    fake = FakeProposals()
    c = client(fake)
    again = post(c, f"/api/workspaces/eva/proposals/{ACTION}/again")
    assert (again.status_code, again.json()["verdict"]) == (200, "proposal.proposed_again")
    assert again.json()["proposals"][0]["created_at"].startswith("2026-12-02")
    refused = post(c, f"/api/workspaces/eva/proposals/{OTHER}/again")
    assert (refused.status_code, refused.json()["detail"]) == (409, "proposal.not_failed")
    assert c.post(f"/api/workspaces/eva/proposals/{ACTION}/again", json={}).status_code == 403
