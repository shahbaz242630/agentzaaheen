"""The lessons routes (ADR-050 slices 1-2): behind the workspace door, from our own page, plain codes.

The desk is a fake here; the real one is tested on a database in ``tests/integration/test_lessons.py``.
Every domain, list and address is made up (example.com style).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.lessons import Decided, LessonVerdict, RoleChoice
from agentzaaheen.core.store import StoreError, StoreErrorCode
from agentzaaheen.core.store.chain_reviews import KEPT_POINT
from agentzaaheen.core.store.lesson_work import WorkItem
from agentzaaheen.core.store.lessons import EvidenceRow, Lesson
from tests.fixtures.principals import as_owner

NOW = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
BASE = "/api/workspaces/eva/lessons"
LONG_POINT = ("Say that the trend is not known. " * 20)[: KEPT_POINT - 1] + "."
LESSON, EMAIL = UUID(int=41), UUID(int=42)
KEPT = Lesson(
    id=LESSON, kind="email.not_important", group_hash="a" * 64, category="other", rule_ids=("low.bulk",),
    sender_domain="news.example.com", list_id="<weekly.example.com>",
    text="Emails sorted as Other, from the same sender domain and mailing list, were marked Not important "
    "3 times on 2 days.",
    trust="trusted", status="candidate", used=0, helped=0, contradicted=0, retire_suggested=False,
    proposed_at=NOW, decided_by=None, decided_at=None, clicks=3, days=2, emails=4,
)  # fmt: skip
WORK = Lesson(
    id=UUID(int=43), kind="chain.review", group_hash="b" * 64, category=None, rule_ids=None,
    sender_domain=None, list_id=None, text="Cite the pricing page for every price.", trust="untrusted",
    status="candidate", used=2, helped=1, contradicted=0, retire_suggested=False, proposed_at=NOW,
    decided_by=None, decided_at=None, clicks=3, days=2, emails=0, applies_to="role:market-research", runs=2,
)  # fmt: skip
GONE = Lesson(
    id=UUID(int=44), kind="draft.edited", group_hash="c" * 64, category=None, rule_ids=None,
    sender_domain=None, list_id=None, text="Keep replies short.", trust="trusted", status="active", used=0,
    helped=0, contradicted=0, retire_suggested=False, proposed_at=NOW, decided_by=None, decided_at=None,
    clicks=3, days=2, emails=0, applies_to="role:old-helper",
)  # fmt: skip
ROLES = [
    RoleChoice("role:market-research", "Market research"),
    RoleChoice("task:email_reply", "Email replies (chat)"),
]


class FakeLessons:
    def __init__(self) -> None:
        self.verdict = LessonVerdict.DONE
        self.allowed = True
        self.fail = False
        self.work = False  # the evidence is corrections of work
        self.passkey_broken = False
        self.calls: list[tuple[str, Any]] = []

    def may_decide(self, principal: Principal) -> bool:
        return self.allowed

    async def roles(self, workspace_id: UUID) -> list[RoleChoice]:
        return ROLES

    async def listed(self, workspace_id: UUID, principal: Principal) -> list[Lesson] | None:
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return [KEPT, WORK, GONE] if self.allowed else None

    async def evidence(
        self, workspace_id: UUID, principal: Principal, lesson_id: UUID
    ) -> tuple[LessonVerdict, Sequence[EvidenceRow | WorkItem]]:
        if self.work:
            return self.verdict, [
                WorkItem("edit", NOW, "user:someone", before="Hi\u202e,\nold words", after="Hello,\nnew"),
                WorkItem("reject", NOW, "unknown", before="Turned down."),
                WorkItem(
                    "review",
                    NOW,
                    "system:board_reviewer",
                    points=("No sources.", LONG_POINT),
                    verdict="do_not_use",
                ),
                WorkItem("review", NOW, "user:someone", verdict="ready"),
            ]
        row = EvidenceRow(
            EMAIL, NOW, "letters@news.example.com", "<b>Weekly</b>\u202e news", NOW, body_gone=True
        )
        return self.verdict, [row] if self.verdict is LessonVerdict.DONE else []

    async def accept_options(
        self, workspace_id: UUID, principal: Principal, lesson_id: UUID, text: str | None
    ) -> tuple[LessonVerdict, dict[str, object]]:
        if self.passkey_broken:
            raise PasskeyError("passkey.none")
        self.calls.append(("options", text))
        return self.verdict, {"challenge": "abc"} if self.verdict is LessonVerdict.DONE else {}

    async def teach(self, workspace_id: UUID, principal: Principal, applies_to: str, text: str) -> Decided:
        self.calls.append(("teach", (applies_to, text)))
        return Decided(self.verdict, WORK if self.verdict is LessonVerdict.DONE else None)

    async def _decided(self, name: str, lesson_id: UUID, extra: object = None) -> Decided:
        self.calls.append((name, extra))
        return Decided(self.verdict, KEPT if self.verdict is LessonVerdict.DONE else None)

    async def accept(
        self,
        workspace_id: UUID,
        principal: Principal,
        lesson_id: UUID,
        text: str | None,
        credential: dict[str, object] | None = None,
    ) -> Decided:
        if self.passkey_broken:
            raise PasskeyError("passkey.bad_answer")
        return await self._decided("accept", lesson_id, (text, credential))

    async def set_aside(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> Decided:
        return await self._decided("set_aside", lesson_id)

    async def switch_off(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> Decided:
        return await self._decided("switch_off", lesson_id)

    async def switch_on(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> Decided:
        return await self._decided("switch_on", lesson_id)

    async def delete(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> LessonVerdict:
        self.calls.append(("delete", None))
        return self.verdict

    async def export(self, workspace_id: UUID, principal: Principal) -> list[Lesson] | None:
        return [KEPT, WORK, GONE] if self.allowed else None

    async def dismiss(
        self, workspace_id: UUID, principal: Principal, lesson_id: UUID, message_id: UUID
    ) -> LessonVerdict:
        self.calls.append(("dismiss", message_id))
        return self.verdict


def client(lessons: FakeLessons | None) -> TestClient:
    app = create_app(SamplePortfolio(NOW), lessons=lessons, owner=as_owner)
    return TestClient(app, base_url="http://127.0.0.1")


def post(
    c: TestClient, path: str, body: dict[str, object] | None = None, *, ours: bool = True
) -> httpx.Response:
    response: httpx.Response = c.post(f"{BASE}{path}", json=body or {}, headers=OURS if ours else {})
    return response


def test_the_list_carries_every_field_of_the_contract() -> None:
    shown = post(client(FakeLessons()), "/read").json()
    assert (shown["may_decide"], shown["may_teach"]) == (True, True)
    assert shown["roles"] == [
        {"applies_to": "role:market-research", "label": "Market research"},
        {"applies_to": "task:email_reply", "label": "Email replies (chat)"},
    ]
    one, work, gone = shown["lessons"]
    assert set(one) == {
        "id", "kind", "text", "status", "trust", "evidence", "days", "emails", "used", "helped",
        "contradicted", "retire_suggested", "category", "rule_ids", "sender_domain", "list_id",
        "proposed_at", "decided_by", "decided_at", "applies_to", "applies_label", "runs",
    }  # fmt: skip
    assert (one["applies_to"], one["applies_label"], one["runs"]) == (None, None, 0)
    assert (work["category"], work["rule_ids"], work["trust"]) == (None, None, "untrusted")
    assert (work["applies_label"], work["runs"]) == ("Market research", 2)
    assert (gone["applies_to"], gone["applies_label"]) == ("role:old-helper", None)  # the role is gone
    assert (one["evidence"], one["days"], one["emails"]) == (3, 2, 4)
    assert (one["sender_domain"], one["list_id"]) == ("news.example.com", "<weekly.example.com>")
    assert "example.com" not in one["text"]  # the keys are fields, never in the sentence


def test_members_get_403_and_only_our_page_may_ask() -> None:
    lessons = FakeLessons()
    lessons.allowed = False
    c = client(lessons)
    refused = post(c, "/read")
    assert (refused.status_code, refused.json()["detail"]) == (403, "lesson.not_allowed")
    assert post(c, "/export").status_code == 403
    assert post(client(FakeLessons()), "/read", ours=False).status_code == 403


def test_the_evidence_is_cleaned_plain_text() -> None:
    lessons = FakeLessons()
    (item,) = post(client(lessons), f"/{LESSON}/evidence/read").json()["items"]
    assert item["subject"] == "Weekly news"  # markup and a direction override gone
    assert (item["sender"], item["body_gone"]) == ("letters@news.example.com", True)
    assert item["work"] is None
    lessons.verdict = LessonVerdict.UNKNOWN
    assert post(client(lessons), f"/{LESSON}/evidence/read").status_code == 404


def test_work_evidence_fills_work_and_leaves_the_email_fields_empty() -> None:
    lessons = FakeLessons()
    lessons.work = True
    edit, reject, review, ready = post(client(lessons), f"/{LESSON}/evidence/read").json()["items"]
    for item in (edit, reject, review, ready):
        assert [item[k] for k in ("message_id", "received_at", "sender", "subject", "marked_at")] == [
            None
        ] * 5
        assert item["body_gone"] is False
    assert edit["work"]["kind"] == "edit"
    assert (edit["work"]["before"], edit["work"]["after"]) == ("Hi ,\nold words", "Hello,\nnew")
    assert (reject["work"]["kind"], reject["work"]["before"], reject["work"]["after"]) == (
        "reject",
        "Turned down.",
        None,
    )
    assert (review["work"]["points"], review["work"]["verdict"]) == (
        ["No sources.", LONG_POINT],
        "do_not_use",
    )
    assert (ready["work"]["points"], ready["work"]["verdict"]) == ([], None)  # only the three verdicts


def test_an_untrusted_accept_is_signed_first() -> None:
    lessons = FakeLessons()
    c = client(lessons)
    asked = post(c, f"/{LESSON}/accept/options", {"text": "Cite sources."})
    assert asked.json() == {"options": {"challenge": "abc"}}
    signed = post(c, f"/{LESSON}/accept", {"text": "Cite sources.", "credential": {"id": "x"}})
    assert signed.status_code == 200
    assert lessons.calls[-2:] == [("options", "Cite sources."), ("accept", ("Cite sources.", {"id": "x"}))]
    for verdict in (LessonVerdict.OWNER_PASSKEY, LessonVerdict.NEEDS_PASSKEY):
        lessons.verdict = verdict
        refused = post(c, f"/{LESSON}/accept/options", {"text": None})
        assert (refused.status_code, refused.json()["detail"]) == (403, verdict.value)
        refused = post(c, f"/{LESSON}/accept", {"text": None})
        assert (refused.status_code, refused.json()["detail"]) == (403, verdict.value)
    lessons.passkey_broken = True
    broken = post(c, f"/{LESSON}/accept/options", {"text": None})
    assert (broken.status_code, broken.json()["detail"]) == (409, "passkey.none")
    broken = post(c, f"/{LESSON}/accept", {"text": None, "credential": {"id": "x"}})
    assert (broken.status_code, broken.json()["detail"]) == (403, "lesson.needs_passkey")


def test_teach_trims_and_answers_the_lesson() -> None:
    lessons = FakeLessons()
    c = client(lessons)
    taught = post(c, "/teach", {"applies_to": "role:market-research", "text": "  Cite sources.  "})
    assert taught.json()["applies_label"] == "Market research"
    assert lessons.calls[-1] == ("teach", ("role:market-research", "Cite sources."))
    for verdict in (LessonVerdict.UNKNOWN_ROLE, LessonVerdict.TEXT_REFUSED):
        lessons.verdict = verdict
        refused = post(c, "/teach", {"applies_to": "role:nobody", "text": "x"})
        assert (refused.status_code, refused.json()["detail"]) == (422, verdict.value)
    assert post(c, "/teach", {"text": "x"}).status_code == 422  # who it is for is required


def test_each_decision_answers_the_lesson_and_refusals_are_plain_codes() -> None:
    lessons = FakeLessons()
    c = client(lessons)
    assert post(c, f"/{LESSON}/accept", {"text": None}).json()["id"] == str(LESSON)
    assert post(c, f"/{LESSON}/accept", {"text": "Newsletters rarely need you."}).status_code == 200
    for path in ("set-aside", "switch-off", "switch-on"):
        assert post(c, f"/{LESSON}/{path}").status_code == 200
    assert post(c, f"/{LESSON}/delete").json() == {"deleted": True}
    assert post(c, f"/{LESSON}/dismiss", {"message_id": str(EMAIL)}).json() == {"dismissed": True}
    assert [name for name, _ in lessons.calls] == [
        "accept", "accept", "set_aside", "switch_off", "switch_on", "delete", "dismiss",
    ]  # fmt: skip
    assert lessons.calls[1][1] == ("Newsletters rarely need you.", None)
    for verdict, status in (
        (LessonVerdict.EVIDENCE_GONE, 409), (LessonVerdict.WRONG_STATUS, 409), (LessonVerdict.UNKNOWN, 404),
        (LessonVerdict.TEXT_REFUSED, 422), (LessonVerdict.NOT_ALLOWED, 403),
    ):  # fmt: skip
        lessons.verdict = verdict
        for path in ("accept", "switch-on", "delete"):
            refused = post(c, f"/{LESSON}/{path}")
            assert (refused.status_code, refused.json()["detail"]) == (status, verdict.value)
    assert post(c, f"/{LESSON}/dismiss", {}).status_code == 422  # which email it was on is required


def test_export_is_a_file_named_for_the_workspace_and_the_day() -> None:
    answer = post(client(FakeLessons()), "/export")
    assert answer.status_code == 200
    assert answer.headers["content-disposition"].startswith('attachment; filename="lessons-eva-')
    body = answer.json()
    assert body["workspace"] == "eva"
    assert [x["id"] for x in body["lessons"]] == [str(LESSON), str(WORK.id), str(GONE.id)]
    assert body["lessons"][1]["applies_label"] == "Market research"
    assert "exported_at" in body


def test_without_a_database_or_with_one_that_does_not_answer() -> None:
    none = post(client(None), "/read")
    assert (none.status_code, none.json()["detail"]) == (503, "lesson.not_connected")
    lessons = FakeLessons()
    lessons.fail = True
    down = post(client(lessons), "/read")
    assert (down.status_code, down.json()["detail"]) == (503, "lesson.store_unavailable")
