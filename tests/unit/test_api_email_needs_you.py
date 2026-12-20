"""The Email tab's "Needs you" list and a person's mark, on the dashboard (0059): behind the door, POSTs.

A stand-in for the desk: no database (the rules on a real one: ``tests/integration/test_email_marks.py``).
The plain words for why an email was flagged and the links to open it are checked here. Every address is
example.com and made up here.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.email_mark_all import (
    BAD_TIME,
    MARKED_ALL,
    NEEDS_PASSKEY,
    NOTHING_WAITING,
    ONLY_NOT_IMPORTANT,
    PASSKEY_FAILED,
    UNDONE_ALL,
    AllWaitingOut,
    MarkAllResult,
    mark_all_purpose,
)
from agentzaaheen.core.api.email_needs_you import (
    MARKED,
    NOT_ALLOWED,
    RULE_WORDS,
    UNMARKED,
    MarkedOut,
    MarkedRowOut,
    MarkResult,
    NeedsYouOut,
    NeedsYouRowOut,
    RecentOut,
    RecentRowOut,
    open_link,
    personal_microsoft,
    why_flagged,
)
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.auth.passkeys import Challenges
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.sdk.email_triage import CATEGORY_WORDS, KEYWORDS
from agentzaaheen.core.store import StoreError, StoreErrorCode
from agentzaaheen.core.store.email_marks import EmailMark
from tests.fixtures.principals import OWNER

NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
READ = "/api/workspaces/eva/emails/needs-you/read"
EMAIL = UUID("00000000-0000-4000-8000-00000000e001")


def test_why_an_email_was_flagged_in_plain_words() -> None:
    assert why_flagged("L4", ("severe.money",), "triage.model_answered") == ("mentions a payment or money",)
    assert why_flagged("L4", ("severe.security", "high.urgent"), "triage.rules_only") == (
        "security alert",
        "says it is urgent",
    )
    assert why_flagged("L3", ("high.language",), "triage.model_answered") == ("not in English",)
    # No rule asks for the class: the model (or its absence) does.
    assert why_flagged("L3", (), "triage.model_answered") == ("the model thought it important",)
    assert why_flagged("L4", ("high.vip",), "triage.model_answered") == (
        "from one of your VIPs",
        "the model thought it important",
    )
    assert why_flagged("L3", (), "triage.rules_only") == (
        "no private model could read it, so it waits for you",
    )
    # Rules that sort mail down never flag it; an unknown code is never shown as words.
    assert why_flagged("L3", ("loop.list_id", "severe.someday"), "triage.model_unsure") == (
        "the model was not sure, so it waits for you",
    )


def test_every_severe_keyword_category_has_its_words() -> None:
    for category in (*KEYWORDS, *CATEGORY_WORDS):
        if category in {"urgent", "spoofing", "instructions", "attachment"}:
            continue  # their rules are named otherwise (high.urgent, severe.auth_failed, ...), checked below
        assert f"severe.{category}" in RULE_WORDS
    for rule in ("high.urgent", "severe.auth_failed", "severe.instructions", "severe.attachment"):
        assert rule in RULE_WORDS


def test_a_link_opens_the_email_only_where_its_id_makes_one() -> None:
    assert open_link("gmail", "18c2f0a1b2c3d4e5", "support@example.com") == (
        "https://mail.google.com/mail/?authuser=support%40example.com#all/18c2f0a1b2c3d4e5"
    )
    assert (
        open_link("gmail", "18c2f0a1b2c3d4e5", None) == "https://mail.google.com/mail/#all/18c2f0a1b2c3d4e5"
    )
    outlook = open_link("outlook", "AAMkAGI2-_x=", "support@example.com")
    assert outlook == (
        "https://outlook.office365.com/owa/?ItemID=AAMkAGI2-_x%3D&exvsurl=1&viewmodel=ReadMessageItem"
    )
    for personal in ("someone@hotmail.co.uk", "someone@Outlook.com", "someone@live.com", "someone@MSN.com"):
        assert open_link("outlook", "AAMkAGI2-_x=", personal) == (
            "https://outlook.live.com/owa/?ItemID=AAMkAGI2-_x%3D&exvsurl=1&viewmodel=ReadMessageItem"
        )
    assert open_link("outlook", "AAMkAGI2-_x=", None) == outlook  # no address known: the work or school door
    assert open_link("gmail", "not-hex", None) is None  # a made-up or test id: no link
    assert open_link("imap", "18c2f0a1", None) is None  # no web route known


def test_a_personal_microsoft_account_is_known_by_its_domain_label() -> None:
    personal = ("a@hotmail.com", "a@hotmail.co.uk", "a@OUTLOOK.com", "a@outlook.fr", "a@live.ie", "a@msn.com")
    for address in personal:
        assert personal_microsoft(address)
    other = (None, "", "no-at-sign", "a@example.com", "a@outlook-team.example.com", "a@mail.live.example")
    for not_personal in other:
        assert not personal_microsoft(not_personal)  # a work or school domain, or no address at all


def _page(*, marked: int = 0) -> NeedsYouOut:
    row = NeedsYouRowOut(
        id=EMAIL, mail_class="L4", received_at=NOW, sender="billing@example.com", subject="Refund please",
        why=("mentions a payment or money",), repeats=1, provider=None, open_url=None,
    )  # fmt: skip
    return NeedsYouOut(
        may_read=True, may_mark=True, window_days=7, waiting_today=1, severe_today=1, total=1, rows=(row,),
        marked=marked,
    )  # fmt: skip


class FakeDesk:
    def __init__(self) -> None:
        self.marks: list[tuple[UUID, EmailMark]] = []
        self.lessons_used: list[UUID | None] = []
        self.verdict = MARKED
        self.unmarks: list[tuple[UUID, datetime | None]] = []
        self.unverdict = UNMARKED
        self.fail: Exception | None = None
        self.all_verdict = MARKED_ALL
        self.refuse_options: str | None = None
        self.options_fail: Exception | None = None
        self.presses: list[tuple[EmailMark, datetime, dict[str, object] | None]] = []
        self.undone: list[datetime] = []
        self.undo_verdict = UNDONE_ALL

    async def page(self, workspace_id: UUID, principal: Principal) -> NeedsYouOut:
        if self.fail is not None:
            raise self.fail
        return _page()

    async def mark(
        self,
        workspace_id: UUID,
        principal: Principal,
        message_id: UUID,
        mark: EmailMark,
        *,
        lesson_id: UUID | None = None,
    ) -> MarkResult:
        self.marks.append((message_id, mark))
        self.lessons_used.append(lesson_id)
        return MarkResult(
            self.verdict, 3 if self.verdict == MARKED else 0, NOW if self.verdict == MARKED else None
        )

    async def unmark(
        self, workspace_id: UUID, principal: Principal, message_id: UUID, marked_at: datetime | None
    ) -> MarkResult:
        self.unmarks.append((message_id, marked_at))
        return MarkResult(self.unverdict, 3 if self.unverdict == UNMARKED else 0)

    async def mark_all_options(
        self, workspace_id: UUID, principal: Principal, mark: EmailMark, before: datetime
    ) -> tuple[str | None, dict[str, object]]:
        if self.options_fail is not None:
            raise self.options_fail
        return self.refuse_options, {} if self.refuse_options else {"challenge": "c"}

    async def mark_all(
        self,
        workspace_id: UUID,
        principal: Principal,
        mark: EmailMark,
        before: datetime,
        credential: dict[str, object] | None,
    ) -> MarkAllResult:
        self.presses.append((mark, before, credential))
        if self.all_verdict == MARKED_ALL:
            return MarkAllResult(MARKED_ALL, 813, 2, NOW)
        return MarkAllResult(self.all_verdict)

    async def undo_mark_all(
        self, workspace_id: UUID, principal: Principal, marked_at: datetime
    ) -> MarkAllResult:
        self.undone.append(marked_at)
        return MarkAllResult(self.undo_verdict, 813 if self.undo_verdict == UNDONE_ALL else 0)

    async def marked(self, workspace_id: UUID, principal: Principal) -> MarkedOut:
        row = MarkedRowOut(
            id=EMAIL, mail_class="L3", received_at=NOW, sender="alerts@example.com", subject="Alert",
            mark=EmailMark.DEALT_WITH, marked_by="user:owner", marked_at=NOW, repeats=3,
        )  # fmt: skip
        return MarkedOut(may_read=True, may_mark=True, window_days=7, total=1, rows=(row,))

    async def recent(self, workspace_id: UUID, principal: Principal) -> RecentOut:
        if self.fail is not None:
            raise self.fail
        row = RecentRowOut(
            id=EMAIL, mail_class=None, received_at=NOW, sender="someone@example.com", subject="Hello",
            provider=None, open_url=None, reply_ready=True,
        )  # fmt: skip
        return RecentOut(may_read=True, may_write=True, window_days=7, total=1, rows=(row,))


def client(desk: FakeDesk | None) -> TestClient:
    async def owner() -> Principal:
        return OWNER

    app = create_app(SamplePortfolio(NOW), email_needs_you=desk, owner=owner)
    return TestClient(app, base_url="http://127.0.0.1")


def post(
    c: TestClient, path: str, body: dict[str, object] | None = None, *, ours: bool = True
) -> httpx.Response:
    response: httpx.Response = c.post(path, json=body or {}, headers=OURS if ours else {})
    return response


def test_the_list_and_a_mark_with_how_many_it_took() -> None:
    desk = FakeDesk()
    c = client(desk)
    listed = post(c, READ).json()
    assert listed["rows"][0]["why"] == ["mentions a payment or money"]
    marked = post(c, f"/api/workspaces/eva/emails/{EMAIL}/mark", {"mark": "dealt_with"})
    assert (marked.status_code, marked.json()["marked"]) == (200, 3)
    assert marked.json()["marked_at"] == "2026-12-12T09:00:00Z"
    assert desk.marks == [(EMAIL, EmailMark.DEALT_WITH)]
    # "Mark it" on a lesson's suggestion (ADR-050): the same mark, naming the lesson.
    lesson = uuid4()
    took = post(
        c, f"/api/workspaces/eva/emails/{EMAIL}/mark", {"mark": "not_important", "lesson_id": str(lesson)}
    )
    assert took.status_code == 200
    assert desk.lessons_used == [None, lesson]
    assert listed["rows"][0]["suggestion"] is None


def test_a_refused_or_unknown_mark_and_a_store_that_does_not_answer() -> None:
    desk = FakeDesk()
    c = client(desk)
    assert post(c, f"/api/workspaces/eva/emails/{uuid4()}/mark", {"mark": "forget"}).status_code == 422
    desk.verdict = NOT_ALLOWED
    refused = post(c, f"/api/workspaces/eva/emails/{EMAIL}/mark", {"mark": "not_important"})
    assert (refused.status_code, refused.json()["detail"]) == (403, NOT_ALLOWED)
    desk.fail = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    down = post(c, READ)
    assert (down.status_code, down.json()["detail"]) == (503, "email_marks.store_unavailable")


@pytest.mark.parametrize("desk", [FakeDesk(), None])
def test_only_from_our_own_page_and_without_a_store_it_says_so(desk: FakeDesk | None) -> None:
    assert post(client(desk), READ, ours=False).status_code == 403
    if desk is None:
        got = post(client(None), READ)
        assert (got.status_code, got.json()["detail"]) == (503, "email_marks.read_only")


def test_the_marked_list_and_an_undo_with_how_many_came_back() -> None:
    desk = FakeDesk()
    c = client(desk)
    listed = post(c, "/api/workspaces/eva/emails/marked/read").json()
    assert (listed["total"], listed["rows"][0]["mark"], listed["rows"][0]["repeats"]) == (1, "dealt_with", 3)
    undone = post(c, f"/api/workspaces/eva/emails/{EMAIL}/unmark")
    assert (undone.status_code, undone.json()["unmarked"], undone.json()["marked"]) == (200, 3, 0)
    click = c.post(
        f"/api/workspaces/eva/emails/{EMAIL}/unmark", json={"marked_at": "2026-12-12T09:00:00Z"}, headers=OURS
    )
    assert click.status_code == 200
    assert desk.unmarks == [(EMAIL, None), (EMAIL, NOW)]
    desk.unverdict = NOT_ALLOWED
    refused = post(c, f"/api/workspaces/eva/emails/{EMAIL}/unmark")
    assert (refused.status_code, refused.json()["detail"]) == (403, NOT_ALLOWED)
    assert post(c, f"/api/workspaces/eva/emails/{EMAIL}/unmark", ours=False).status_code == 403


MARK_ALL = "/api/workspaces/eva/emails/mark-all"
PRESS: dict[str, object] = {"mark": "not_important", "before": "2026-12-12T08:59:00.123456Z"}


def test_a_mark_all_press_is_signed_for_exactly_its_workspace_mark_and_moment() -> None:
    before = datetime(2026, 12, 12, 12, 59, 0, 123456, tzinfo=UTC).astimezone()
    purpose = mark_all_purpose(EMAIL, EmailMark.NOT_IMPORTANT, before)
    assert purpose == f"step:email:mark_all:{EMAIL}:not_important:2026-12-12t12:59:00.123456z"
    assert purpose != mark_all_purpose(EMAIL, EmailMark.DEALT_WITH, before)
    assert purpose != mark_all_purpose(uuid4(), EmailMark.NOT_IMPORTANT, before)


def test_a_mark_all_purpose_is_one_the_real_passkey_challenges_accept() -> None:
    # The fake signer took any text; the real one refused "+00:00" and capitals: the press failed live.
    challenges = Challenges(lambda: datetime(2026, 12, 20, 2, 0, tzinfo=UTC))
    before = datetime(2026, 12, 20, 1, 59, 59, 999999, tzinfo=UTC)
    purpose = mark_all_purpose(uuid4(), EmailMark.NOT_IMPORTANT, before)
    assert len(challenges.issue(purpose)) == 32


def test_mark_all_signs_then_marks_and_says_how_many_with_the_list_after() -> None:
    desk = FakeDesk()
    c = client(desk)
    options = post(c, f"{MARK_ALL}/options", PRESS)
    assert (options.status_code, options.json()) == (200, {"options": {"challenge": "c"}})
    done = post(c, MARK_ALL, {**PRESS, "credential": {"id": "signed"}})
    assert done.status_code == 200
    body = done.json()
    assert (body["marked"], body["remaining"], body["marked_at"]) == (813, 2, "2026-12-12T09:00:00Z")
    assert body["page"]["rows"][0]["why"] == ["mentions a payment or money"]
    before = datetime(2026, 12, 12, 8, 59, 0, 123456, tzinfo=UTC)
    assert desk.presses == [(EmailMark.NOT_IMPORTANT, before, {"id": "signed"})]


@pytest.mark.parametrize(
    ("verdict", "status"),
    [
        (NEEDS_PASSKEY, 409),
        (PASSKEY_FAILED, 409),
        (NOT_ALLOWED, 403),
        (ONLY_NOT_IMPORTANT, 400),
        (BAD_TIME, 400),
    ],
)
def test_a_refused_mark_all_press_says_why(verdict: str, status: int) -> None:
    desk = FakeDesk()
    desk.all_verdict = verdict
    desk.refuse_options = verdict
    c = client(desk)
    refused = post(c, MARK_ALL, PRESS)
    assert (refused.status_code, refused.json()["detail"]) == (status, verdict)
    options = post(c, f"{MARK_ALL}/options", PRESS)
    assert (options.status_code, options.json()["detail"]) == (status, verdict)


def test_nothing_to_mark_is_an_answer_not_a_refusal() -> None:
    desk = FakeDesk()
    desk.all_verdict = NOTHING_WAITING
    done = post(client(desk), MARK_ALL, {**PRESS, "credential": {"id": "signed"}})
    assert (done.status_code, done.json()["marked"], done.json()["marked_at"]) == (200, 0, None)


def test_a_mark_all_press_must_name_an_aware_moment_and_come_from_our_page() -> None:
    desk = FakeDesk()
    c = client(desk)
    assert post(c, MARK_ALL, {"mark": "not_important", "before": "2026-12-12T08:59:00"}).status_code == 422
    assert post(c, MARK_ALL, {"mark": "not_important"}).status_code == 422
    assert post(c, MARK_ALL, {"mark": "forget", "before": PRESS["before"]}).status_code == 422
    assert post(c, MARK_ALL, PRESS, ours=False).status_code == 403
    assert post(c, f"{MARK_ALL}/options", PRESS, ours=False).status_code == 403
    assert post(c, f"{MARK_ALL}/undo", {"marked_at": PRESS["before"]}, ours=False).status_code == 403
    assert desk.presses == []


def test_mark_all_options_without_a_passkey_set_up_says_so() -> None:
    desk = FakeDesk()
    desk.options_fail = PasskeyError("passkey.no_passkey")
    got = post(client(desk), f"{MARK_ALL}/options", PRESS)
    assert (got.status_code, got.json()["detail"]) == (409, "passkey.no_passkey")


def test_undo_takes_the_whole_press_back() -> None:
    desk = FakeDesk()
    c = client(desk)
    undone = post(c, f"{MARK_ALL}/undo", {"marked_at": "2026-12-12T09:00:00Z"})
    assert (undone.status_code, undone.json()["unmarked"]) == (200, 813)
    assert desk.undone == [NOW]
    desk.undo_verdict = NOT_ALLOWED
    refused = post(c, f"{MARK_ALL}/undo", {"marked_at": "2026-12-12T09:00:00Z"})
    assert (refused.status_code, refused.json()["detail"]) == (403, NOT_ALLOWED)
    assert post(c, f"{MARK_ALL}/undo", {}).status_code == 422


def test_the_confirm_numbers_ride_on_the_list() -> None:
    waiting = AllWaitingOut(as_of=NOW, total=813, recent=241, older=572, severe=595, limit=5000)
    page = _page().model_copy(update={"may_mark_all": True, "all_waiting": waiting})
    shown = page.model_dump(mode="json")
    assert shown["all_waiting"] == {
        "as_of": "2026-12-12T09:00:00Z", "total": 813, "recent": 241, "older": 572, "severe": 595,
        "limit": 5000,
    }  # fmt: skip


def test_recent_emails_from_our_own_page_only_and_a_store_that_does_not_answer() -> None:
    desk = FakeDesk()
    c = client(desk)
    recent = "/api/workspaces/eva/emails/recent/read"
    listed = post(c, recent).json()
    assert (listed["may_write"], listed["total"], listed["window_days"]) == (True, 1, 7)
    assert (listed["rows"][0]["mail_class"], listed["rows"][0]["reply_ready"]) == (None, True)
    assert post(c, recent, ours=False).status_code == 403
    desk.fail = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    down = post(c, recent)
    assert (down.status_code, down.json()["detail"]) == (503, "email_marks.store_unavailable")
