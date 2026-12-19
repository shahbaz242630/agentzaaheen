"""The drafts page's approve-and-send routes (ADR-SEC-002): behind the workspace door, plain words back.

A stand-in for the sender (``core.policy.email_send.EmailSending`` holds the real rules, tested in
``test_policy_email_send``): no database, no network.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal, Role
from agentzaaheen.core.policy.email_send import SAYS, SendCode, SendOutcome, SendsPage, SendView
from agentzaaheen.core.store import StoreError, StoreErrorCode

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
DRAFT = UUID("11111111-2222-4333-8444-555555555555")
EMAIL = UUID("22222222-3333-4444-8555-666666666666")
OWNER = Principal(role=Role.OWNER, user_id=UUID("55555555-6666-4777-8888-999999999999"))
VIEW = SendView(
    DRAFT, "gmail", EMAIL, "maybe", "maybe", "email.no_answer", SAYS[SendCode.NO_ANSWER], NOW, None
)


class FakeSends:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.refuse: str | None = None
        self.outcome = SendOutcome(SendCode.SENT, SAYS[SendCode.SENT], "yes")
        self.fail: Exception | None = None

    async def page(self, workspace_id: UUID, principal: Principal) -> SendsPage:
        self.calls.append(("page", principal.role))
        if self.fail is not None:
            raise self.fail
        return SendsPage(
            may_read=True, senders={"gmail": True}, sends=(VIEW,), shared_senders={"gmail": False}
        )

    async def options(self, workspace_id: UUID, action_id: UUID, principal: Principal) -> dict[str, object]:
        self.calls.append(("options", action_id))
        if self.refuse is not None:
            raise PasskeyError(self.refuse)
        return {"challenge": "x"}

    async def send(
        self,
        workspace_id: UUID,
        action_id: UUID,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> SendOutcome:
        self.calls.append(("send", (action_id, credential)))
        return self.outcome


def client(sends: FakeSends | None) -> TestClient:
    async def owner() -> Principal:
        return OWNER

    return TestClient(
        create_app(SamplePortfolio(NOW), email_sends=sends, owner=owner), base_url="http://127.0.0.1"
    )


def post(c: TestClient, path: str, body: object | None = None) -> httpx.Response:
    response: httpx.Response = c.post(path, json=body or {}, headers=OURS)
    return response


def test_an_approver_reads_which_mailboxes_can_send_and_the_newest_sends() -> None:
    answered = post(client(FakeSends()), "/api/workspaces/eva/email-sends/read").json()
    assert answered["may_read"] is True
    assert answered["senders"] == {"gmail": True}
    assert answered["shared_senders"] == {"gmail": False}  # may it reply from shared mailboxes (SEC-002 b)
    [one] = answered["sends"]
    assert (one["state"], one["reached"], one["says"]) == ("maybe", "maybe", SAYS[SendCode.NO_ANSWER])


def test_without_a_sender_part_the_page_shows_nothing_and_sending_is_not_available() -> None:
    c = client(None)
    assert post(c, "/api/workspaces/eva/email-sends/read").json() == {
        "may_read": False,
        "senders": {},
        "sends": [],
        "shared_senders": {},
    }
    answered = post(c, f"/api/workspaces/eva/email-drafts/{DRAFT}/send/options")
    assert (answered.status_code, answered.json()["detail"]) == (503, "email_send.not_available")


def test_options_for_a_sendable_reply_are_windows_hellos() -> None:
    sends = FakeSends()
    answered = post(client(sends), f"/api/workspaces/eva/email-drafts/{DRAFT}/send/options").json()
    assert answered == {"ready": True, "options": {"challenge": "x"}, "code": None, "says": None}


def test_options_for_a_reply_that_would_be_refused_say_why_in_plain_words() -> None:
    sends = FakeSends()
    sends.refuse = SendCode.NAMES_OFF.value
    answered = post(client(sends), f"/api/workspaces/eva/email-drafts/{DRAFT}/send/options").json()
    assert answered == {"ready": False, "options": None, "code": "email.names_check_off",
                        "says": SAYS[SendCode.NAMES_OFF]}  # fmt: skip
    sends.refuse = "passkey.something_else"
    other = post(client(sends), f"/api/workspaces/eva/email-drafts/{DRAFT}/send/options").json()
    assert (other["ready"], other["says"]) == (False, "It cannot be sent right now.")


def test_sending_hands_on_the_signed_answer_and_says_how_it_ended() -> None:
    sends = FakeSends()
    answered = post(
        client(sends), f"/api/workspaces/eva/email-drafts/{DRAFT}/send", {"credential": {"id": "c"}}
    )
    assert answered.status_code == 200, answered.text
    body = answered.json()
    assert (body["sent"], body["code"], body["says"], body["reached"]) == (True, "email.sent", "Sent.", "yes")
    assert body["sends"]["senders"] == {"gmail": True}
    assert ("send", (DRAFT, {"id": "c"})) in sends.calls


def test_a_refused_send_comes_back_as_its_plain_words() -> None:
    sends = FakeSends()
    sends.outcome = SendOutcome(SendCode.ALREADY_ANSWERED, SAYS[SendCode.ALREADY_ANSWERED])
    body = post(client(sends), f"/api/workspaces/eva/email-drafts/{DRAFT}/send", {"credential": None}).json()
    assert (body["sent"], body["code"]) == (False, "email.already_answered")
    assert body["says"] == SAYS[SendCode.ALREADY_ANSWERED]


def test_a_store_failure_is_a_503() -> None:
    sends = FakeSends()
    sends.fail = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    answered = post(client(sends), "/api/workspaces/eva/email-sends/read")
    assert (answered.status_code, answered.json()["detail"]) == (503, "email_send.store_unavailable")


def test_the_send_routes_refuse_a_foreign_request() -> None:
    answered = client(FakeSends()).post(f"/api/workspaces/eva/email-drafts/{DRAFT}/send", json={})
    assert answered.status_code in {401, 403}
