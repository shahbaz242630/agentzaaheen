"""The lessons routes (ADR-050 slice 1): behind the workspace door, from our own page, plain codes.

The desk is a fake here; the real one is tested on a database in ``tests/integration/test_lessons.py``.
Every domain, list and address is made up (example.com style).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.lessons import Decided, LessonVerdict
from agentzaaheen.core.store import StoreError, StoreErrorCode
from agentzaaheen.core.store.lessons import EvidenceRow, Lesson
from tests.fixtures.principals import as_owner

NOW = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
BASE = "/api/workspaces/eva/lessons"
LESSON, EMAIL = UUID(int=41), UUID(int=42)
KEPT = Lesson(
    id=LESSON, kind="email.not_important", group_hash="a" * 64, category="other", rule_ids=("low.bulk",),
    sender_domain="news.example.com", list_id="<weekly.example.com>",
    text="Emails sorted as Other, from the same sender domain and mailing list, were marked Not important "
    "3 times on 2 days.",
    trust="trusted", status="candidate", used=0, helped=0, contradicted=0, retire_suggested=False,
    proposed_at=NOW, decided_by=None, decided_at=None, clicks=3, days=2, emails=4,
)  # fmt: skip


class FakeLessons:
    def __init__(self) -> None:
        self.verdict = LessonVerdict.DONE
        self.allowed = True
        self.fail = False
        self.calls: list[tuple[str, Any]] = []

    def may_decide(self, principal: Principal) -> bool:
        return self.allowed

    async def listed(self, workspace_id: UUID, principal: Principal) -> list[Lesson] | None:
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return [KEPT] if self.allowed else None

    async def evidence(
        self, workspace_id: UUID, principal: Principal, lesson_id: UUID
    ) -> tuple[LessonVerdict, list[EvidenceRow]]:
        row = EvidenceRow(
            EMAIL, NOW, "letters@news.example.com", "<b>Weekly</b>\u202e news", NOW, body_gone=True
        )
        return self.verdict, [row] if self.verdict is LessonVerdict.DONE else []

    async def _decided(self, name: str, lesson_id: UUID, extra: object = None) -> Decided:
        self.calls.append((name, extra))
        return Decided(self.verdict, KEPT if self.verdict is LessonVerdict.DONE else None)

    async def accept(
        self, workspace_id: UUID, principal: Principal, lesson_id: UUID, text: str | None
    ) -> Decided:
        return await self._decided("accept", lesson_id, text)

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
        return [KEPT] if self.allowed else None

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
    assert shown["may_decide"] is True
    (one,) = shown["lessons"]
    assert set(one) == {
        "id", "kind", "text", "status", "trust", "evidence", "days", "emails", "used", "helped",
        "contradicted", "retire_suggested", "category", "rule_ids", "sender_domain", "list_id",
        "proposed_at", "decided_by", "decided_at",
    }  # fmt: skip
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
    lessons.verdict = LessonVerdict.UNKNOWN
    assert post(client(lessons), f"/{LESSON}/evidence/read").status_code == 404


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
    assert lessons.calls[1][1] == "Newsletters rarely need you."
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
    assert [x["id"] for x in body["lessons"]] == [str(LESSON)]
    assert "exported_at" in body


def test_without_a_database_or_with_one_that_does_not_answer() -> None:
    none = post(client(None), "/read")
    assert (none.status_code, none.json()["detail"]) == (503, "lesson.not_connected")
    lessons = FakeLessons()
    lessons.fail = True
    down = post(client(lessons), "/read")
    assert (down.status_code, down.json()["detail"]) == (503, "lesson.store_unavailable")
