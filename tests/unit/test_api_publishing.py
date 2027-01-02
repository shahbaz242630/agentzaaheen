"""The publishing routes (ADR-SEC-024): behind the workspace door, plain words back, the key never echoed.

Stand-ins for the two policy parts (their rules are tested in ``tests/integration/test_publishing.py``): no
database, no network, everything made up.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.publisher import (
    PUBLISHER_SAYS,
    PublisherCode,
    PublisherOutcome,
    PublisherView,
)
from agentzaaheen.core.policy.publishing import (
    SAYS,
    NotNow,
    Preview,
    PublicationView,
    PublishCode,
    PublishOutcome,
)
from agentzaaheen.core.sdk.publish import FilePlan, Protection
from agentzaaheen.core.store import StoreError, StoreErrorCode
from agentzaaheen.core.store.publications import PublisherRow
from tests.fixtures.principals import OWNER, as_owner

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
HERE = "/api/workspaces/eva/publishing"
REVIEW = UUID("11111111-2222-4333-8444-555555555555")
RESULT = f"{HERE}/results/{REVIEW}"
READ = f"{HERE}/read"
KEY = "github_pat_" + "K" * 70
CONNECT = {"repo": "corner-shop/website", "folder": "posts", "key": KEY}
ROW = PublisherRow(
    "corner-shop/website",
    "posts",
    "live",
    "main",
    True,
    Protection.UNKNOWN,
    NOW,
    OWNER.actor,
    NOW,
    OWNER.actor,
    NOW,
)
PLAN = FilePlan(
    REVIEW, "corner-shop/website", True, "main", "posts/2026-12-23-tips.md", "---\n---\n\nTips.\n"
)
VIEW = PublicationView(
    UUID(int=9), REVIEW, "opened", "publish.opened", SAYS[PublishCode.OPENED], PLAN.repo, True, PLAN.path,
    "https://github.com/corner-shop/website/pull/7", NOW, NOW, "agentzaaheen/publish-x", False,
)  # fmt: skip


class FakeControl:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.code = PublisherCode.DONE
        self.refuse: str | None = None
        self.seen = PublisherView(ROW, NOW, True, True)
        self.fail = False

    async def view(self, workspace_id: UUID, principal: Principal) -> PublisherView:
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "made up")
        return self.seen

    async def connect_options(
        self, workspace_id: UUID, *, repo: str, folder: str, key: SecretStr, principal: Principal
    ) -> dict[str, object]:
        self.calls.append(("options", (repo, folder, key.get_secret_value())))
        if self.refuse is not None:
            raise PasskeyError(self.refuse)
        return {"challenge": "x"}

    async def connect(self, workspace_id: UUID, **given: Any) -> PublisherOutcome:
        self.calls.append(("connect", given["credential"]))
        return PublisherOutcome(self.code)

    async def folder_options(
        self, workspace_id: UUID, *, folder: str, principal: Principal
    ) -> dict[str, object]:
        return {"challenge": folder}

    async def set_folder(self, workspace_id: UUID, **given: Any) -> PublisherOutcome:
        self.calls.append(("folder", given["folder"]))
        return PublisherOutcome(self.code)

    async def disconnect(self, workspace_id: UUID, *, principal: Principal) -> PublisherOutcome:
        return PublisherOutcome(self.code)


class FakePublishing:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.not_now: NotNow | None = None
        self.may = True

    def may_publish(self, principal: Principal) -> bool:
        return self.may

    async def listed(self, workspace_id: UUID) -> tuple[PublicationView, ...]:
        return (VIEW,)

    async def preview(self, workspace_id: UUID, review_id: UUID, principal: Principal) -> Preview | NotNow:
        return self.not_now or Preview(
            PLAN,
            "Tips",
            ("https://example.com/a",),
            ("a.com",),
            True,
            Protection.NONE,
            ("The notes.",),
            ("See [1] now",),
        )

    async def options(
        self, workspace_id: UUID, review_id: UUID, digest: str, principal: Principal
    ) -> dict[str, object] | NotNow:
        self.calls.append(("options", digest))
        return self.not_now or {"challenge": "x"}

    async def publish(
        self,
        workspace_id: UUID,
        review_id: UUID,
        digest: str,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> PublishOutcome:
        self.calls.append(("publish", (review_id, digest, credential)))
        return PublishOutcome("publish.opened", SAYS[PublishCode.OPENED], VIEW.pull_url)

    async def settle(self, workspace_id: UUID) -> int:
        self.calls.append(("settle", None))
        return 1

    async def check(self, workspace_id: UUID) -> str:
        self.calls.append(("check", None))
        return "It is too early to tell."

    async def close_options(
        self, workspace_id: UUID, publication_id: UUID, principal: Principal
    ) -> dict[str, object] | NotNow:
        return self.not_now or {"challenge": str(publication_id)}

    async def close(
        self,
        workspace_id: UUID,
        publication_id: UUID,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> PublishOutcome:
        self.calls.append(("close", (publication_id, credential)))
        return PublishOutcome("publish.closed_by_a_person", SAYS[PublishCode.CLOSED])


class Desk:
    def __init__(self) -> None:
        self.control, self.results = FakeControl(), FakePublishing()

    async def publisher(self) -> FakeControl:
        return self.control

    async def publishing(self) -> FakePublishing:
        return self.results


def client(desk: Desk | None) -> TestClient:
    return TestClient(
        create_app(SamplePortfolio(NOW), publishing=desk, owner=as_owner), base_url="http://127.0.0.1"
    )


def post(c: TestClient, path: str, body: object | None = None) -> httpx.Response:
    response: httpx.Response = c.post(path, json=body or {}, headers=OURS)
    return response


def test_the_page_shows_the_publisher_what_one_may_do_and_what_was_published() -> None:
    page = post(client(Desk()), READ).json()
    assert page["publisher"] == {
        "connected": True, "repo": "corner-shop/website", "folder": "posts", "public": True, "base": "main",
        "protection": "unknown", "checked_at": "2026-12-23T09:00:00Z", "connected_at": "2026-12-23T09:00:00Z",
        "key_ends": "2026-12-23T09:00:00Z",
    }  # fmt: skip
    assert (page["available"], page["may_connect"], page["may_disconnect"], page["may_publish"]) == (
        True,
    ) * 4
    [one] = page["publications"]
    assert (one["state"], one["pull_url"], one["review_id"]) == ("opened", VIEW.pull_url, str(REVIEW))


def test_a_project_never_connected_and_a_server_without_a_database() -> None:
    desk = Desk()
    desk.control.seen = replace(desk.control.seen, row=None)
    assert post(client(desk), READ).json()["publisher"] is None
    bare = client(None)
    assert post(bare, READ).json() == {
        "available": False, "publisher": None, "may_connect": False, "may_disconnect": False,
        "may_publish": False, "publications": [],
    }  # fmt: skip
    answered = post(bare, f"{RESULT}/preview")
    assert (answered.status_code, answered.json()["detail"]) == (503, "publishing.not_available")
    assert post(bare, f"{HERE}/disconnect").status_code == 503


def test_connecting_asks_for_the_passkey_and_never_sends_the_key_back() -> None:
    desk = Desk()
    c = client(desk)
    assert post(c, f"{HERE}/connect/options", CONNECT).json() == {"options": {"challenge": "x"}}
    assert desk.control.calls == [("options", ("corner-shop/website", "posts", KEY))]
    done = post(c, f"{HERE}/connect", {**CONNECT, "credential": {"id": "c"}})
    assert (done.status_code, done.json()["publisher"]["repo"]) == (200, "corner-shop/website")
    assert desk.control.calls[-1] == ("connect", {"id": "c"})
    desk.control.code = PublisherCode.NEEDS_PASSKEY
    asked = post(c, f"{HERE}/connect", CONNECT)
    assert (asked.status_code, asked.json()) == (409, {"detail": "publisher.needs_passkey"})
    desk.control.code = PublisherCode.KEY_TOO_WIDE
    refused = post(c, f"{HERE}/connect", CONNECT)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "publisher.key_too_wide"
    assert refused.json()["detail"]["why"] == PUBLISHER_SAYS[PublisherCode.KEY_TOO_WIDE][:200]
    desk.control.refuse = "publisher.bad_folder"
    why = post(c, f"{HERE}/connect/options", CONNECT).json()["detail"]
    assert (why["code"], why["why"]) == (
        "publisher.bad_folder",
        PUBLISHER_SAYS[PublisherCode.BAD_FOLDER][:200],
    )
    assert not any(KEY in r.text for r in (done, asked, refused))


def test_every_reason_fits_the_pages_answer() -> None:
    assert max(len(words) for words in PUBLISHER_SAYS.values()) <= 200
    assert set(PUBLISHER_SAYS) == set(PublisherCode)
    assert set(SAYS) == set(PublishCode)


def test_the_folder_and_disconnecting() -> None:
    desk = Desk()
    c = client(desk)
    assert post(c, f"{HERE}/folder/options", {"folder": "a"}).json() == {"options": {"challenge": "a"}}
    assert post(c, f"{HERE}/folder", {"folder": "a", "credential": {"id": "c"}}).status_code == 200
    assert desk.control.calls == [("folder", "a")]
    assert post(c, f"{HERE}/disconnect").status_code == 200
    desk.control.code = PublisherCode.NOT_CONNECTED
    assert post(c, f"{HERE}/disconnect").status_code == 409


def test_a_preview_is_the_exact_file_with_its_digest_or_why_not() -> None:
    desk = Desk()
    c = client(desk)
    shown = post(c, f"{RESULT}/preview").json()
    assert (shown["ready"], shown["code"]) == (True, None)
    assert shown["file"] == {
        "title": "Tips", "text": PLAN.text, "path": PLAN.path, "repo": PLAN.repo, "public": True,
        "base": "main", "protection": "none", "links": ["https://example.com/a"], "names": ["a.com"],
        "outside_text": True, "left_out": ["The notes."], "still_in": ["See [1] now"],
        "digest": PLAN.digest,
    }  # fmt: skip
    desk.results.not_now = NotNow("publish.html", "No tags.")
    assert post(c, f"{RESULT}/preview").json() == {
        "ready": False, "file": None, "code": "publish.html", "says": "No tags.",
    }  # fmt: skip


def test_publishing_hands_on_the_digest_and_the_signature_and_says_how_it_ended() -> None:
    desk = Desk()
    c = client(desk)
    ready = post(c, f"{RESULT}/options", {"digest": PLAN.digest}).json()
    assert ready == {"ready": True, "options": {"challenge": "x"}, "code": None, "says": None}
    done = post(c, f"{RESULT}/publish", {"digest": PLAN.digest, "credential": {"id": "c"}}).json()
    assert (done["code"], done["pull_url"]) == ("publish.opened", VIEW.pull_url)
    assert len(done["publishing"]["publications"]) == 1
    signed = (REVIEW, PLAN.digest, {"id": "c"})
    assert desk.results.calls == [("options", PLAN.digest), ("publish", signed)]
    desk.results.not_now = NotNow("publish.changed", "Look again.")
    refused = post(c, f"{RESULT}/options", {"digest": PLAN.digest}).json()
    assert (refused["ready"], refused["options"], refused["says"]) == (False, None, "Look again.")


def test_looking_now_says_what_came_of_it_to_those_who_may_publish() -> None:
    desk = Desk()
    c = client(desk)
    looked = post(c, f"{HERE}/check").json()
    assert (looked["says"], looked["publishing"]["available"]) == ("It is too early to tell.", True)
    desk.results.may = False
    refused = post(c, f"{HERE}/check")
    assert (refused.status_code, refused.json()["detail"]) == (403, "publishing.not_allowed")
    assert desk.results.calls == [("check", None)]


def test_closing_one_that_stayed_unclear_hands_on_the_signature() -> None:
    desk = Desk()
    c = client(desk)
    one = f"{HERE}/publications/{REVIEW}/close"
    assert post(c, f"{one}/options").json()["options"] == {"challenge": str(REVIEW)}
    done = post(c, one, {"credential": {"id": "c"}}).json()
    assert (done["code"], done["pull_url"]) == ("publish.closed_by_a_person", None)
    assert desk.results.calls == [("close", (REVIEW, {"id": "c"}))]
    desk.results.not_now = NotNow("publish.too_soon_to_close", "Wait.")
    assert post(c, f"{one}/options").json()["says"] == "Wait."


def test_a_database_that_does_not_answer_is_said() -> None:
    desk = Desk()
    desk.control.fail = True
    answered = post(client(desk), READ)
    assert (answered.status_code, answered.json()["detail"]) == (503, "publishing.store_unavailable")


@pytest.mark.parametrize(
    "path",
    [
        "connect",
        "connect/options",
        "folder",
        "folder/options",
        "disconnect",
        "read",
        "check",
        f"publications/{REVIEW}/close",
        f"results/{REVIEW}/publish",
    ],
)
def test_another_sites_request_is_refused(path: str) -> None:
    body = {**CONNECT, "digest": "a"}
    answered = client(Desk()).post(f"{HERE}/{path}", json=body, headers={"Origin": "https://evil.example"})
    assert answered.status_code == 403


def test_an_unknown_project_has_no_publishing() -> None:
    assert post(client(Desk()), "/api/workspaces/nowhere/publishing/read").status_code == 404
