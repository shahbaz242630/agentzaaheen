"""What your agents learned: lessons from "Not important" marks, decided by a person (ADR-050 slice 1).

Every route sits behind the workspace door, is a POST from our own page (``refuse_foreign``) and acts as
the signed-in person. Owners and admins only; anyone else gets 403 ``lesson.not_allowed`` (the card shows
sender domains, and the evidence the emails' senders and subjects):

- ``.../lessons/read``: ``{may_decide, lessons}``, each lesson with its sentence, status, evidence (clicks,
  days, emails), counts and grouping keys (sender domain and List-Id are separate fields, never inside the
  sentence);
- ``.../lessons/{id}/evidence/read``: the marked emails behind it (senders and subjects are a customer's
  words: cleaned and shown as plain text; ``body_gone`` once the body was blanked after 30 days);
- ``.../lessons/{id}/accept`` (``{text}``: null keeps the sentence, a string is the edit), ``set-aside``,
  ``switch-off``, ``switch-on``: the lesson after it. 409 ``lesson.evidence_gone`` when the threshold no
  longer holds (accept, switch on), 409 ``lesson.wrong_status``, 404 ``lesson.unknown``, 422
  ``lesson.text_refused``;
- ``.../lessons/{id}/delete``: ``{deleted: true}``;
- ``.../lessons/export``: a file ``lessons-<slug>-<date>.json``: ``{exported_at, workspace, lessons}``;
- ``.../lessons/{id}/dismiss`` (``{message_id}``): "Not this one" on a suggestion: ``{dismissed: true}``.

The Email tab's "Needs you" rows carry the suggestion (``core.api.email_needs_you``), and its mark route
takes the optional ``lesson_id`` that records "Mark it".
"""

from __future__ import annotations

import unicodedata
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.email_report import clean
from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.lessons import Decided, LessonVerdict
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import StoreError
from agentzaaheen.core.store.lessons import EvidenceRow, Lesson

SUBJECT_CHARS = 200
SENDER_CHARS = 120
_STATUS: Mapping[LessonVerdict, int] = {
    LessonVerdict.NOT_ALLOWED: 403,
    LessonVerdict.UNKNOWN: 404,
    LessonVerdict.WRONG_STATUS: 409,
    LessonVerdict.EVIDENCE_GONE: 409,
    LessonVerdict.TEXT_REFUSED: 422,
}


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LessonOut(_View):
    """One lesson as the page shows it."""

    id: UUID
    kind: str
    text: str
    status: Literal["candidate", "active", "set_aside", "off"]
    trust: Literal["trusted", "untrusted"]
    evidence: int = Field(ge=0)  # separate clicks behind it
    days: int = Field(ge=0)
    emails: int = Field(ge=0)  # marked emails behind it
    used: int = Field(ge=0)
    helped: int = Field(ge=0)
    contradicted: int = Field(ge=0)
    retire_suggested: bool
    category: str
    rule_ids: tuple[str, ...]
    sender_domain: str | None
    list_id: str | None
    proposed_at: datetime
    decided_by: str | None
    decided_at: datetime | None


class LessonsOut(_View):
    """The workspace's lessons, and whether this person may decide on them."""

    may_decide: bool
    lessons: tuple[LessonOut, ...]


class EvidenceItemOut(_View):
    """One marked email behind a lesson."""

    message_id: UUID
    received_at: datetime
    sender: str = Field(max_length=SENDER_CHARS)  # a customer's words: plain text only
    subject: str = Field(max_length=SUBJECT_CHARS)  # a customer's words: plain text only
    marked_at: datetime
    body_gone: bool


class EvidenceOut(_View):
    """The marked emails behind a lesson, the latest marked first."""

    items: tuple[EvidenceItemOut, ...]


class AcceptIn(_View):
    """Accept: ``text`` null keeps the sentence; a string is the person's edit (checked, 300 at most)."""

    text: str | None = Field(default=None, max_length=2000)


class DismissIn(_View):
    """Not this one: the email the suggestion was on."""

    message_id: UUID


class LessonsApi(Protocol):
    """What the routes need (:class:`~agentzaaheen.core.policy.lessons.LessonDesk` in real use)."""

    def may_decide(self, principal: Principal) -> bool:
        """Whether this person may decide on lessons."""
        ...

    async def listed(self, workspace_id: UUID, principal: Principal) -> list[Lesson] | None:
        """The lessons, or ``None`` when this person may not read them."""
        ...

    async def evidence(
        self, workspace_id: UUID, principal: Principal, lesson_id: UUID
    ) -> tuple[LessonVerdict, list[EvidenceRow]]:
        """The marked emails behind a lesson."""
        ...

    async def accept(
        self, workspace_id: UUID, principal: Principal, lesson_id: UUID, text: str | None
    ) -> Decided:
        """Accept a candidate."""
        ...

    async def set_aside(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> Decided:
        """Set a lesson aside."""
        ...

    async def switch_off(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> Decided:
        """Switch an active lesson off."""
        ...

    async def switch_on(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> Decided:
        """Switch a lesson back on."""
        ...

    async def delete(self, workspace_id: UUID, principal: Principal, lesson_id: UUID) -> LessonVerdict:
        """Delete a lesson."""
        ...

    async def export(self, workspace_id: UUID, principal: Principal) -> list[Lesson] | None:
        """Every lesson to keep as a file, or ``None`` when this person may not."""
        ...

    async def dismiss(
        self, workspace_id: UUID, principal: Principal, lesson_id: UUID, message_id: UUID
    ) -> LessonVerdict:
        """Not this one: a suggestion turned down."""
        ...


def _plain(text: str, limit: int) -> str:
    """A header's words as one plain line: control and format characters become spaces.

    ``<...>`` stays: a List-Id is written that way, and the page shows it as text, never as markup.
    """
    kept = "".join(" " if unicodedata.category(ch).startswith("C") else ch for ch in text)
    return " ".join(kept.split())[:limit]


def lesson_out(lesson: Lesson) -> LessonOut:
    """A lesson as the page shows it. The grouping keys come from email headers: cleaned, plain text."""
    return LessonOut(
        id=lesson.id,
        kind=lesson.kind,
        text=lesson.text,
        status=lesson.status,
        trust="untrusted" if lesson.trust == "untrusted" else "trusted",
        evidence=lesson.clicks,
        days=lesson.days,
        emails=lesson.emails,
        used=lesson.used,
        helped=lesson.helped,
        contradicted=lesson.contradicted,
        retire_suggested=lesson.retire_suggested,
        category=lesson.category,
        rule_ids=lesson.rule_ids,
        sender_domain=None if lesson.sender_domain is None else _plain(lesson.sender_domain, 255),
        list_id=None if lesson.list_id is None else _plain(lesson.list_id, 200),
        proposed_at=lesson.proposed_at,
        decided_by=lesson.decided_by,
        decided_at=lesson.decided_at,
    )


def _evidence_out(row: EvidenceRow) -> EvidenceItemOut:
    return EvidenceItemOut(
        message_id=row.message_id,
        received_at=row.received_at,
        sender=clean(row.sender, SENDER_CHARS),
        subject=clean(row.subject, SUBJECT_CHARS) or "(no subject)",
        marked_at=row.marked_at,
        body_gone=row.body_gone,
    )


def lesson_routes(app: FastAPI, lessons: LessonsApi | None, refuse_foreign: Callable[..., Any]) -> None:
    """The lessons routes, every one behind the workspace door."""
    log = get_logger("agentzaaheen.api")
    base = "/api/workspaces/{slug}/lessons"
    door = [Depends(refuse_foreign)]

    def ready() -> LessonsApi:
        if lessons is None:
            raise HTTPException(status_code=503, detail="lesson.not_connected")
        return lessons

    async def stored[T](call: Awaitable[T], workspace: str) -> T:
        try:
            return await call
        except StoreError as exc:
            say(log, "lessons_not_read", workspace=workspace, code=exc.code.value)
            raise HTTPException(status_code=503, detail="lesson.store_unavailable") from None

    def refuse(verdict: LessonVerdict) -> None:
        if verdict is not LessonVerdict.DONE:
            raise HTTPException(status_code=_STATUS.get(verdict, 409), detail=verdict.value)

    def decided(done: Decided) -> LessonOut:
        refuse(done.verdict)
        if done.lesson is None:  # pragma: no cover  # a done decision always reads the lesson back
            raise HTTPException(status_code=404, detail=LessonVerdict.UNKNOWN.value)
        return lesson_out(done.lesson)

    @app.post(f"{base}/read", dependencies=door)
    async def read_lessons(workspace: InWorkspace) -> LessonsOut:
        desk, principal = ready(), acting()
        found = await stored(desk.listed(workspace.workspace_id, principal), workspace.slug)
        if found is None:
            raise HTTPException(status_code=403, detail=LessonVerdict.NOT_ALLOWED.value)
        return LessonsOut(may_decide=desk.may_decide(principal), lessons=tuple(lesson_out(x) for x in found))

    @app.post(f"{base}/export", dependencies=door)
    async def export_lessons(workspace: InWorkspace) -> Response:
        found = await stored(ready().export(workspace.workspace_id, acting()), workspace.slug)
        if found is None:
            raise HTTPException(status_code=403, detail=LessonVerdict.NOT_ALLOWED.value)
        now = datetime.now(UTC)
        body = _ExportOut(
            exported_at=now, workspace=workspace.slug, lessons=tuple(lesson_out(x) for x in found)
        )
        name = f"lessons-{workspace.slug}-{now.date().isoformat()}.json"
        return Response(
            content=body.model_dump_json(),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @app.post(f"{base}/{{lesson_id}}/evidence/read", dependencies=door)
    async def read_evidence(workspace: InWorkspace, lesson_id: UUID) -> EvidenceOut:
        verdict, rows = await stored(
            ready().evidence(workspace.workspace_id, acting(), lesson_id), workspace.slug
        )
        refuse(verdict)
        return EvidenceOut(items=tuple(_evidence_out(r) for r in rows))

    @app.post(f"{base}/{{lesson_id}}/accept", dependencies=door)
    async def accept_lesson(workspace: InWorkspace, lesson_id: UUID, asked: AcceptIn) -> LessonOut:
        call = ready().accept(workspace.workspace_id, acting(), lesson_id, asked.text)
        return decided(await stored(call, workspace.slug))

    @app.post(f"{base}/{{lesson_id}}/set-aside", dependencies=door)
    async def set_lesson_aside(workspace: InWorkspace, lesson_id: UUID) -> LessonOut:
        call = ready().set_aside(workspace.workspace_id, acting(), lesson_id)
        return decided(await stored(call, workspace.slug))

    @app.post(f"{base}/{{lesson_id}}/switch-off", dependencies=door)
    async def switch_lesson_off(workspace: InWorkspace, lesson_id: UUID) -> LessonOut:
        call = ready().switch_off(workspace.workspace_id, acting(), lesson_id)
        return decided(await stored(call, workspace.slug))

    @app.post(f"{base}/{{lesson_id}}/switch-on", dependencies=door)
    async def switch_lesson_on(workspace: InWorkspace, lesson_id: UUID) -> LessonOut:
        call = ready().switch_on(workspace.workspace_id, acting(), lesson_id)
        return decided(await stored(call, workspace.slug))

    @app.post(f"{base}/{{lesson_id}}/delete", dependencies=door)
    async def delete_lesson(workspace: InWorkspace, lesson_id: UUID) -> dict[str, bool]:
        refuse(await stored(ready().delete(workspace.workspace_id, acting(), lesson_id), workspace.slug))
        return {"deleted": True}

    @app.post(f"{base}/{{lesson_id}}/dismiss", dependencies=door)
    async def dismiss_suggestion(
        workspace: InWorkspace, lesson_id: UUID, asked: DismissIn
    ) -> dict[str, bool]:
        call = ready().dismiss(workspace.workspace_id, acting(), lesson_id, asked.message_id)
        refuse(await stored(call, workspace.slug))
        return {"dismissed": True}


class _ExportOut(_View):
    exported_at: datetime
    workspace: str
    lessons: tuple[LessonOut, ...]


__all__ = [
    "AcceptIn",
    "DismissIn",
    "EvidenceItemOut",
    "EvidenceOut",
    "LessonOut",
    "LessonsApi",
    "LessonsOut",
    "lesson_out",
    "lesson_routes",
]
