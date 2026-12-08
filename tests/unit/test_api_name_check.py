"""Customize -> Customer names' routes (white label G24): counts and codes only, never a name.

Typed names are read from the raw body by hand, so no refusal can echo them back; every refusal is
one fixed code with its own status. The real policy is behind them in ``tests/unit/test_name_check.py``
(store faked) and ``tests/integration/test_name_check.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.name_check import EXPLAINS, MAX_BODY_BYTES, label_of
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.name_check import (
    SOURCE_READ,
    NameCheckStatus,
    NameCheckVerdict,
    ProjectNames,
    SourceFill,
    TypedCount,
)
from agentzaaheen.core.store import NoNamesRow, StoreError, StoreErrorCode, WorkspaceRow
from tests.fixtures.principals import ADMIN

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
SLUG = SamplePortfolio(NOW).projects()[0].id
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1", "Content-Type": "application/json"}
SECRET_NAME = "Qzvx" + "ar Plimbett"  # a made-up customer name, built here


class FakeCheck:
    """The routes' work, recorded, with an answer chosen per test."""

    def __init__(self) -> None:
        self.verdict = NameCheckVerdict.DONE
        self.broken = False
        self.calls: list[tuple[str, str]] = []
        self.texts: list[str] = []
        self.codes = 6
        self.no_names: NoNamesRow | None = None
        self.refuse_options: str | None = None

    async def status(self) -> NameCheckStatus:
        if self.broken:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        shop = WorkspaceRow(uuid4(), SLUG, "Shop")
        fills = (SourceFill("paddle", SOURCE_READ, 3, 2), SourceFill("stripe", "source.auth", 0, 0))
        projects = (ProjectNames(shop, self.codes, NOW, fills, None, NOW),)
        return NameCheckStatus(True, projects, codes=self.codes, no_names=self.no_names)

    async def no_names_options(self, principal: Principal) -> dict[str, object]:
        self.calls.append(("no_names_options", principal.actor))
        if self.refuse_options is not None:
            raise PasskeyError(self.refuse_options)
        return {"challenge": "abc"}

    async def confirm_no_names(
        self, credential: dict[str, object] | None, principal: Principal
    ) -> NameCheckVerdict:
        self.calls.append(("confirm_no_names", principal.actor))
        return self.verdict

    async def withdraw_no_names(self, principal: Principal) -> NameCheckVerdict:
        self.calls.append(("withdraw_no_names", principal.actor))
        return self.verdict

    async def turn_on(self, principal: Principal) -> NameCheckVerdict:
        self.calls.append(("turn_on", principal.actor))
        return self.verdict

    async def refresh(self, workspace: WorkspaceRow, principal: Principal) -> NameCheckVerdict:
        self.calls.append(("refresh", workspace.slug))
        return self.verdict

    async def add_typed(
        self, workspace: WorkspaceRow, text: str, principal: Principal
    ) -> tuple[NameCheckVerdict, TypedCount]:
        self.calls.append(("typed", workspace.slug))
        self.texts.append(text)
        return self.verdict, TypedCount(2, 3, 1)


def client(check: FakeCheck | None) -> TestClient:
    async def owner() -> Principal:
        return ADMIN

    return TestClient(
        create_app(SamplePortfolio(NOW), name_check=check, owner=owner), base_url="http://127.0.0.1"
    )


def post(c: TestClient, path: str, *, json: object = None, content: bytes | None = None) -> httpx.Response:
    response: httpx.Response = c.post(path, headers=OURS, json=json, content=content)
    return response


def test_without_a_database_the_panel_says_so_and_nothing_changes() -> None:
    c = client(None)
    assert c.get("/api/name-check").json() == {
        "switches": False,
        "on": False,
        "explains": EXPLAINS,
        "projects": [],
        "codes": 0,
        "replies_held": False,
        "no_names_at": None,
    }
    assert post(c, "/api/name-check/turn-on").json() == {"detail": "name_check.read_only"}
    assert post(c, f"/api/workspaces/{SLUG}/name-check/refresh").status_code == 503


def test_the_panel_shows_counts_sources_in_plain_english_and_times() -> None:
    page = client(FakeCheck()).get("/api/name-check").json()
    assert page["switches"]
    assert page["on"]
    assert page["explains"] == EXPLAINS
    (shop,) = page["projects"]
    assert (shop["slug"], shop["prints"], shop["email_at"]) == (SLUG, 6, None)
    paddle, stripe = shop["sources"]
    assert paddle == {
        "source": "paddle",
        "label": "Paddle",
        "ok": True,
        "outcome": SOURCE_READ,
        "said": "3 names read, 2 new.",
        "names": 3,
        "new": 2,
    }
    assert not stripe["ok"]
    assert stripe["said"].startswith("Stripe refused")


def test_turn_on_and_refresh_answer_the_panel_or_a_code() -> None:
    check = FakeCheck()
    c = client(check)
    assert post(c, "/api/name-check/turn-on").json()["on"]
    assert post(c, f"/api/workspaces/{SLUG}/name-check/refresh").status_code == 200
    assert check.calls == [("turn_on", ADMIN.actor), ("refresh", SLUG)]
    for verdict, status in [
        (NameCheckVerdict.NOT_ALLOWED, 403),
        (NameCheckVerdict.OFF, 409),
        (NameCheckVerdict.KEY_UNUSABLE, 409),
    ]:
        check.verdict = verdict
        answer = post(c, "/api/name-check/turn-on")
        assert (answer.status_code, answer.json()) == (status, {"detail": verdict.value})


def test_a_store_that_fails_answers_a_code() -> None:
    check = FakeCheck()
    check.broken = True
    answer = client(check).get("/api/name-check")
    assert (answer.status_code, answer.json()) == (503, {"detail": "name_check.store_unavailable"})


def test_another_site_cannot_turn_it_on() -> None:
    check = FakeCheck()
    answer = client(check).post("/api/name-check/turn-on", headers={"Origin": "https://evil.example"})
    assert answer.status_code == 403
    assert check.calls == []


def test_typed_names_answer_counts_only() -> None:
    check = FakeCheck()
    answer = post(client(check), f"/api/workspaces/{SLUG}/name-check/names", json={"names": SECRET_NAME})
    assert answer.status_code == 200
    body = answer.json()
    assert (body["names"], body["prints"], body["new"]) == (2, 3, 1)
    assert body["page"]["on"]
    assert check.texts == [SECRET_NAME]
    assert SECRET_NAME not in answer.text


@pytest.mark.parametrize(
    "raw",
    [
        b"not json " + SECRET_NAME.encode(),
        b'{"names": ["' + SECRET_NAME.encode() + b'"]}',
        b'{"names": "' + SECRET_NAME.encode() + b'", "more": 1}',
        b'["' + SECRET_NAME.encode() + b'"]',
    ],
    ids=["not-json", "a-list", "another-field", "not-an-object"],
)
def test_a_body_that_is_not_one_text_is_refused_without_echoing_it(raw: bytes) -> None:
    check = FakeCheck()
    answer = post(
        client(check),
        f"/api/workspaces/{SLUG}/name-check/names",
        content=raw,
    )
    assert (answer.status_code, answer.json()) == (422, {"detail": "name_check.bad_names"})
    assert SECRET_NAME not in answer.text
    assert check.texts == []


def test_a_body_too_big_is_refused_before_it_is_read() -> None:
    check = FakeCheck()
    raw = b'{"names": "' + b"a" * MAX_BODY_BYTES + b'"}'
    answer = post(
        client(check),
        f"/api/workspaces/{SLUG}/name-check/names",
        content=raw,
    )
    assert (answer.status_code, answer.json()) == (413, {"detail": "name_check.too_many"})


def test_typed_names_refused_by_the_policy_answer_its_code() -> None:
    check = FakeCheck()
    check.verdict = NameCheckVerdict.NO_NAMES
    answer = post(client(check), f"/api/workspaces/{SLUG}/name-check/names", json={"names": " "})
    assert (answer.status_code, answer.json()) == (422, {"detail": "name_check.no_names"})


def test_a_source_is_named_as_people_know_it() -> None:
    assert (label_of("paddle"), label_of("stripe"), label_of("email")) == ("Paddle", "Stripe", "Email")


def test_an_empty_list_says_replies_are_held_until_the_owner_confirms_there_are_no_names() -> None:
    check = FakeCheck()
    check.codes = 0
    page = client(check).get("/api/name-check").json()
    assert (page["codes"], page["replies_held"], page["no_names_at"]) == (0, True, None)
    check.no_names = NoNamesRow("names-test", f"user:{uuid4()}", NOW)
    page = client(check).get("/api/name-check").json()
    assert page["replies_held"] is False
    assert page["no_names_at"] == NOW.isoformat().replace("+00:00", "Z")


def test_the_owners_word_is_shown_only_while_the_list_is_empty() -> None:
    check = FakeCheck()
    check.no_names = NoNamesRow("names-test", f"user:{uuid4()}", NOW)  # given, then names came
    page = client(check).get("/api/name-check").json()
    assert (page["codes"], page["replies_held"], page["no_names_at"]) == (6, False, None)


def test_confirming_and_withdrawing_answer_the_panel_or_a_code() -> None:
    check = FakeCheck()
    c = client(check)
    assert post(c, "/api/name-check/no-names/options").json() == {"options": {"challenge": "abc"}}
    assert post(c, "/api/name-check/no-names/confirm", json={"credential": {"id": "x"}}).json()["on"]
    assert post(c, "/api/name-check/no-names/withdraw").json()["on"]
    assert [call for call, _ in check.calls] == ["no_names_options", "confirm_no_names", "withdraw_no_names"]
    check.refuse_options = NameCheckVerdict.HAS_NAMES.value
    refused = post(c, "/api/name-check/no-names/options")
    assert (refused.status_code, refused.json()) == (409, {"detail": "name_check.has_names"})
    for verdict, status in (
        (NameCheckVerdict.NOT_ALLOWED, 403),
        (NameCheckVerdict.NEEDS_PASSKEY, 409),
        (NameCheckVerdict.PASSKEY_FAILED, 403),
        (NameCheckVerdict.HAS_NAMES, 409),
        (NameCheckVerdict.NO_VAULT, 503),
    ):
        check.verdict = verdict
        answer = post(c, "/api/name-check/no-names/confirm", json={"credential": None})
        assert (answer.status_code, answer.json()) == (status, {"detail": verdict.value})


def test_the_owners_word_needs_our_own_page() -> None:
    c = client(FakeCheck())
    for path in ("/api/name-check/no-names/confirm", "/api/name-check/no-names/withdraw"):
        assert c.post(path, json={}).status_code == 403
