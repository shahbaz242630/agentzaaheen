"""An Outlook connection's shared mailboxes on the Email tab (ADR-SEC-020): behind the door, plain words.

A stand-in for the policy (its rules: ``test_policy_email_shared``); no database. The link of an email from
a shared mailbox and its row are checked here too. Every address is example.com and made up here.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.email_needs_you import _ReplyState, _row, open_link
from agentzaaheen.core.api.email_shared import OTHER_PROBLEM, PROBLEMS, problem_words
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.email_shared import (
    SAYS,
    SharedConnection,
    SharedOutcome,
    SharedPage,
    SharedRowView,
    SharedVerdict,
)
from agentzaaheen.core.store import StoreError, StoreErrorCode
from agentzaaheen.core.store.email_report import NeedsYouGroup
from tests.fixtures.principals import OWNER

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
BASE = "/api/workspaces/eva/emails/shared"
HELP = "help@example.com"
ITEM = "AAMkAGI2-_x="


# ---- the link and the row of an email from a shared mailbox ----------------------------------------------


def test_an_email_of_a_shared_mailbox_opens_in_that_mailbox() -> None:
    assert open_link("outlook", ITEM, "support@example.com", HELP) == (
        "https://outlook.office365.com/owa/help@example.com/?ItemID=AAMkAGI2-_x%3D&exvsurl=1"
        "&viewmodel=ReadMessageItem"
    )
    # A personal account has no shared mailboxes: the shared address decides the door, never the main one.
    assert open_link("outlook", ITEM, "someone@outlook.com", HELP) is not None
    assert open_link("outlook", ITEM, "support@example.com", HELP).startswith(  # type: ignore[union-attr]
        "https://outlook.office365.com/owa/help@example.com/"
    )
    # The main mailbox keeps its own links as before.
    assert open_link("outlook", ITEM, "support@example.com") == (
        "https://outlook.office365.com/owa/?ItemID=AAMkAGI2-_x%3D&exvsurl=1&viewmodel=ReadMessageItem"
    )


@pytest.mark.parametrize("odd", ["Help@example.com", "help@example.com/../x", "x?y@example.com"])
def test_no_link_is_built_from_an_address_that_is_not_kept_exactly(odd: str) -> None:
    assert open_link("outlook", ITEM, "support@example.com", odd) is None


def _group(mailbox: str | None) -> NeedsYouGroup:
    return NeedsYouGroup(
        message_id=UUID(int=1), connector="outlook", provider_message_id=ITEM, mail_class="L4",
        received_at=NOW,
        sender="customer@example.org", subject="Refund", category="money", rule_ids=("severe.money",),
        model_outcome="triage.rules_only", repeats=1, mailbox=mailbox,
    )  # fmt: skip


def test_a_row_names_the_shared_mailbox_it_came_to_and_says_so() -> None:
    state = _ReplyState({"outlook": "support@example.com"}, {}, frozenset())
    shared = _row(_group(HELP), state)
    assert (shared.mailbox, shared.shared, shared.provider) == (HELP, True, "Outlook")
    assert shared.open_url is not None
    assert "/owa/help@example.com/" in shared.open_url
    main = _row(_group(None), state)
    assert (main.mailbox, main.shared) == ("support@example.com", False)


# ---- the plain words for a shared mailbox's last read ------------------------------------------------------


def test_a_last_read_code_reads_as_plain_words() -> None:
    assert problem_words(None) is None
    assert problem_words("email.read_ok") is None
    assert problem_words("net.auth") == PROBLEMS["net.auth"]
    assert "Full Access" in PROBLEMS["net.auth"]
    assert problem_words("net.timeout") == OTHER_PROBLEM


# ---- the routes ------------------------------------------------------------------------------------------


def _page() -> SharedPage:
    box = SharedRowView(HELP, NOW, NOW, "net.client_error", "Help Desk Team")
    connection = SharedConnection("outlook", "support@example.com", True, True, (box,))
    return SharedPage(may_read=True, may_change=True, connections=(connection,))


class FakeShared:
    def __init__(self) -> None:
        self.verdict = SharedVerdict.ADDED
        self.changes: list[tuple[str, str, str, object]] = []
        self.fail: Exception | None = None

    async def page(self, workspace_id: UUID, principal: Principal) -> SharedPage:
        if self.fail is not None:
            raise self.fail
        return _page()

    async def options(
        self, workspace_id: UUID, connector: str, address: str, change: Literal["add", "remove"],
        principal: Principal,
    ) -> dict[str, object]:  # fmt: skip
        if self.verdict is SharedVerdict.NOT_OPTED_IN:
            raise PasskeyError(self.verdict.value)
        return {"challenge": change}

    async def add(
        self, workspace_id: UUID, connector: str, address: str, credential: dict[str, object] | None, *,
        principal: Principal,
    ) -> SharedOutcome:  # fmt: skip
        self.changes.append(("add", connector, address, credential))
        return SharedOutcome(self.verdict, SAYS[self.verdict])

    async def remove(
        self, workspace_id: UUID, connector: str, address: str, credential: dict[str, object] | None, *,
        principal: Principal,
    ) -> SharedOutcome:  # fmt: skip
        self.changes.append(("remove", connector, address, credential))
        return SharedOutcome(self.verdict, SAYS[self.verdict])


def client(desk: FakeShared | None) -> TestClient:
    async def owner() -> Principal:
        return OWNER

    return TestClient(
        create_app(SamplePortfolio(NOW), email_shared=desk, owner=owner), base_url="http://127.0.0.1"
    )


def post(
    c: TestClient, path: str, body: dict[str, object] | None = None, *, ours: bool = True
) -> httpx.Response:
    response: httpx.Response = c.post(path, json=body or {}, headers=OURS if ours else {})
    return response


def test_the_section_lists_each_connection_with_each_mailboxs_last_check_in_plain_words() -> None:
    got = post(client(FakeShared()), f"{BASE}/read").json()
    assert (got["may_read"], got["may_change"], got["limit"]) == (True, True, 10)
    [connection] = got["connections"]
    assert (connection["connector"], connection["opted_in"]) == ("outlook", True)
    [box] = connection["mailboxes"]
    assert (box["address"], box["display_name"]) == (HELP, "Help Desk Team")
    assert box["problem"] == PROBLEMS["net.client_error"]
    assert box["last_checked_at"] == "2026-12-14T09:00:00Z"


def test_an_add_signed_once_answers_with_plain_words_and_the_section() -> None:
    desk = FakeShared()
    c = client(desk)
    done = post(c, f"{BASE}/add", {"connector": "outlook", "address": HELP, "credential": {"id": "c"}})
    assert done.status_code == 200
    assert (done.json()["done"], done.json()["code"], done.json()["says"]) == (
        True, "email_shared.added", SAYS[SharedVerdict.ADDED],
    )  # fmt: skip
    assert done.json()["page"]["connections"][0]["mailboxes"][0]["address"] == HELP
    assert desk.changes == [("add", "outlook", HELP, {"id": "c"})]
    desk.verdict = SharedVerdict.NO_ACCESS
    refused = post(c, f"{BASE}/add", {"connector": "outlook", "address": HELP, "credential": {"id": "c"}})
    assert (refused.status_code, refused.json()["done"]) == (200, False)
    assert "Full Access" in refused.json()["says"]


def test_without_a_signature_it_asks_for_windows_hello_and_an_admin_is_refused() -> None:
    desk = FakeShared()
    c = client(desk)
    desk.verdict = SharedVerdict.NEEDS_PASSKEY
    asked = post(c, f"{BASE}/remove", {"connector": "outlook", "address": HELP})
    assert (asked.status_code, asked.json()["detail"]) == (409, "email_shared.needs_passkey")
    desk.verdict = SharedVerdict.NOT_ALLOWED
    refused = post(c, f"{BASE}/remove", {"connector": "outlook", "address": HELP})
    assert (refused.status_code, refused.json()["detail"]) == (403, "email_shared.not_allowed")


def test_the_options_sign_exactly_one_change_or_say_why_not() -> None:
    desk = FakeShared()
    c = client(desk)
    got = post(c, f"{BASE}/options", {"connector": "outlook", "address": HELP, "change": "remove"})
    assert got.json() == {"options": {"challenge": "remove"}}
    desk.verdict = SharedVerdict.NOT_OPTED_IN
    refused = post(c, f"{BASE}/options", {"connector": "outlook", "address": HELP, "change": "add"})
    assert (refused.status_code, refused.json()["detail"]) == (409, "email_shared.not_opted_in")
    odd = post(c, f"{BASE}/options", {"connector": "Outlook!", "address": HELP, "change": "add"})
    assert odd.status_code == 422


def test_only_from_our_own_page_and_without_a_store_it_says_so() -> None:
    assert post(client(FakeShared()), f"{BASE}/read", ours=False).status_code == 403
    none = post(client(None), f"{BASE}/read")
    assert (none.status_code, none.json()["detail"]) == (503, "email_shared.read_only")
    desk = FakeShared()
    desk.fail = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    down = post(client(desk), f"{BASE}/read")
    assert (down.status_code, down.json()["detail"]) == (503, "email_shared.store_unavailable")
