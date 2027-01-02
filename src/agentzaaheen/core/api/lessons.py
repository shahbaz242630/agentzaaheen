"""What your agents learned: lessons from people's corrections, decided by a person (ADR-050 slices 1-2).

Every route sits behind the workspace door, is a POST from our own page (``refuse_foreign``) and acts as
the signed-in person. Owners and admins only; anyone else gets 403 ``lesson.not_allowed`` (the card shows
sender domains, and the evidence the emails' senders and subjects):

- ``.../lessons/read``: ``{may_decide, may_teach, roles, lessons}``, each lesson with its sentence, status,
  evidence (clicks or corrections, days, emails), counts, who it is for (``applies_to``, ``applies_label``:
  null once the role is gone from the project), how many runs were given it, and the email grouping keys
  (sender domain and List-Id are separate fields, never inside the sentence). ``roles`` are who a lesson can
  be for: this project's agent roles, then ``task:email_reply`` ("Email replies (chat)");
- ``.../lessons/{id}/evidence/read``: the marked emails behind it (senders and subjects are a customer's
  words: cleaned and shown as plain text; ``body_gone`` once the body was blanked after 30 days), or the
  corrections of work (``work``: the draft before and after an edit, a rejected draft, a reviewer's points
  and verdict: plain text only; the email fields are null);
- ``.../lessons/{id}/accept/options`` (``{text}``): WebAuthn options for the owner's passkey to accept an
  untrusted lesson with exactly that sentence (``{}`` for a trusted one); anyone else 403
  ``lesson.owner_passkey``;
- ``.../lessons/{id}/accept`` (``{text, credential}``: null keeps the sentence, a string is the edit;
  ``credential`` only for an untrusted lesson: 403 ``lesson.needs_passkey`` without a good one),
  ``set-aside``, ``switch-off``, ``switch-on`` (an untrusted one: the owner): the lesson after it. 409
  ``lesson.evidence_gone`` when the threshold no longer holds (accept, switch on), 409
  ``lesson.wrong_status``, 404 ``lesson.unknown``, 422 ``lesson.text_refused``;
- ``.../lessons/teach`` (``{applies_to, text}``): a person's own lesson, active at once (422
  ``lesson.unknown_role``, 422 ``lesson.text_refused``);
- ``.../lessons/{id}/delete``: ``{deleted: true}``;
- ``.../lessons/export``: a file ``lessons-<slug>-<date>.json``: ``{exported_at, workspace, lessons}``;
- ``.../lessons/{id}/dismiss`` (``{message_id}``): "Not this one" on a suggestion: ``{dismissed: true}``.

The Email tab's "Needs you" rows carry the suggestion (``core.api.email_needs_you``), and its mark route
takes the optional ``lesson_id`` that records "Mark it".
"""

from __future__ import annotations

import unicodedata
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.email_report import clean
from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.lessons import Decided, LessonVerdict, RoleChoice
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import StoreError, WorkspaceRow
from agentzaaheen.core.store.chain_reviews import KEPT_POINT
from agentzaaheen.core.store.lesson_work import WorkItem
from agentzaaheen.core.store.lessons import EvidenceRow, Lesson

SUBJECT_CHARS = 200
SENDER_CHARS = 120
_STATUS: Mapping[LessonVerdict, int] = {
    LessonVerdict.NOT_ALLOWED: 403,
    LessonVerdict.UNKNOWN: 404,
    LessonVerdict.WRONG_STATUS: 409,
    LessonVerdict.EVIDENCE_GONE: 409,
    LessonVerdict.TEXT_REFUSED: 422,
    LessonVerdict.OWNER_PASSKEY: 403,
    LessonVerdict.NEEDS_PASSKEY: 403,
    LessonVerdict.UNKNOWN_ROLE: 422,
}
WORDS_CHARS = 1_000  # of a draft shown in the evidence
type WorkVerdict = Literal["needs_changes", "do_not_use", "set_aside"]
_VERDICTS: Mapping[str, WorkVerdict] = {
    "needs_changes": "needs_changes",
    "do_not_use": "do_not_use",
    "set_aside": "set_aside",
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
    evidence: int = Field(ge=0)  # separate clicks (or corrections) behind it
    days: int = Field(ge=0)
    emails: int = Field(ge=0)  # marked emails behind it
    used: int = Field(ge=0)
    helped: int = Field(ge=0)
    contradicted: int = Field(ge=0)
    retire_suggested: bool
    category: str | None  # an email lesson's keys (null for the other kinds)
    rule_ids: tuple[str, ...] | None
    sender_domain: str | None
    list_id: str | None
    proposed_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    applies_to: str | None = None  # role:<id> or task:email_reply (null: an email lesson)
    applies_label: str | None = None  # who it is for, in plain words (null once the role is gone)
    runs: int = Field(default=0, ge=0)  # runs it was given to


class RoleOut(_View):
    """Who a lesson can be for: an agent role of this project, or the chat's email replies."""

    applies_to: str
    label: str


class LessonsOut(_View):
    """The workspace's lessons, whether this person may decide on them and teach, and who they can be for."""

    may_decide: bool
    may_teach: bool = False
    roles: tuple[RoleOut, ...] = ()
    lessons: tuple[LessonOut, ...]


class WorkEvidenceOut(_View):
    """One correction of an agent's work: shown as plain text only (customer and model words)."""

    kind: Literal["edit", "reject", "review"]
    at: datetime
    by: str
    before: str | None = Field(default=None, max_length=WORDS_CHARS)
    after: str | None = Field(default=None, max_length=WORDS_CHARS)
    points: tuple[str, ...] = ()
    verdict: WorkVerdict | None = None


class EvidenceItemOut(_View):
    """One marked email behind a lesson, or one correction of work (``work``; the email fields null)."""

    message_id: UUID | None
    received_at: datetime | None
    sender: str | None = Field(max_length=SENDER_CHARS)  # a customer's words: plain text only
    subject: str | None = Field(max_length=SUBJECT_CHARS)  # a customer's words: plain text only
    marked_at: datetime | None
    body_gone: bool
    work: WorkEvidenceOut | None = None


class EvidenceOut(_View):
    """The marked emails behind a lesson, the latest marked first."""

    items: tuple[EvidenceItemOut, ...]


class AcceptOptionsIn(_View):
    """The acceptance to sign: ``text`` null keeps the sentence; a string is the person's edit."""

    text: str | None = Field(default=None, max_length=2000)


class AcceptIn(AcceptOptionsIn):
    """Accept, with the passkey's signed answer for an untrusted lesson (none for a trusted one)."""

    credential: dict[str, Any] | None = None


class OptionsOut(_View):
    """WebAuthn options for signing one exact acceptance (``{}``: none is needed)."""

    options: dict[str, Any]


class TeachIn(_View):
    """A person's own lesson: who it is for and the sentence (checked, 300 at most)."""

    applies_to: str = Field(max_length=80)
    text: str = Field(max_length=2000)


class DismissIn(_View):
    """Not this one: the email the suggestion was on."""

    message_id: UUID


class LessonsApi(Protocol):
    """What the routes need (:class:`~agentzaaheen.core.policy.lessons.LessonDesk` in real use)."""

    def may_decide(self, principal: Principal) -> bool:
        """Whether this person may decide on lessons (and teach)."""
        ...

    async def roles(self, workspace_id: UUID) -> list[RoleChoice]:
        """Who a lesson can be for in the workspace."""
        ...

    async def listed(self, workspace_id: UUID, principal: Principal) -> list[Lesson] | None:
        """The lessons, or ``None`` when this person may not read them."""
        ...

    async def evidence(
        self, workspace_id: UUID, principal: Principal, lesson_id: UUID
    ) -> tuple[LessonVerdict, Sequence[EvidenceRow | WorkItem]]:
        """The marked emails or corrections behind a lesson."""
        ...

    async def accept_options(
        self, workspace_id: UUID, principal: Principal, lesson_id: UUID, text: str | None
    ) -> tuple[LessonVerdict, dict[str, object]]:
        """Options for the owner's passkey to accept exactly this (``{}``: none needed)."""
        ...

    async def accept(
        self,
        workspace_id: UUID,
        principal: Principal,
        lesson_id: UUID,
        text: str | None,
        credential: dict[str, object] | None = None,
    ) -> Decided:
        """Accept a candidate."""
        ...

    async def teach(self, workspace_id: UUID, principal: Principal, applies_to: str, text: str) -> Decided:
        """A person's own lesson."""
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


def lesson_out(lesson: Lesson, labels: Mapping[str, str] | None = None) -> LessonOut:
    """A lesson as the page shows it. The grouping keys come from email headers: cleaned, plain text.

    ``labels`` names who each lesson can be for now (a role gone from the project has none).
    """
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
        applies_to=lesson.applies_to,
        applies_label=None if lesson.applies_to is None else (labels or {}).get(lesson.applies_to),
        runs=lesson.runs,
    )


def _words(text: str | None) -> str | None:
    """A draft's words as plain text: control characters (but new lines) become spaces, capped."""
    if text is None:
        return None
    kept = "".join(ch if ch == "\n" or not unicodedata.category(ch).startswith("C") else " " for ch in text)
    return kept[:WORDS_CHARS]


def _evidence_out(row: EvidenceRow | WorkItem) -> EvidenceItemOut:
    if isinstance(row, WorkItem):
        work = WorkEvidenceOut(
            kind=row.kind,
            at=row.at,
            by=_plain(row.by, 200),
            before=_words(row.before),
            after=_words(row.after),
            points=tuple(_plain(p, KEPT_POINT) for p in row.points),
            verdict=None if row.verdict is None else _VERDICTS.get(row.verdict),
        )
        return EvidenceItemOut(
            message_id=None, received_at=None, sender=None, subject=None, marked_at=None, body_gone=False,
            work=work,
        )  # fmt: skip
    return EvidenceItemOut(
        message_id=row.message_id,
        received_at=row.received_at,
        sender=clean(row.sender, SENDER_CHARS),
        subject=clean(row.subject, SUBJECT_CHARS) or "(no subject)",
        marked_at=row.marked_at,
        body_gone=row.body_gone,
    )


def lesson_routes(  # noqa: PLR0915  # one small function per route, all behind the same door
    app: FastAPI, lessons: LessonsApi | None, refuse_foreign: Callable[..., Any]
) -> None:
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

    async def labels(workspace: WorkspaceRow) -> dict[str, str]:
        found = await stored(ready().roles(workspace.workspace_id), workspace.slug)
        return {r.applies_to: r.label for r in found}

    async def decided(done: Decided, workspace: WorkspaceRow) -> LessonOut:
        refuse(done.verdict)
        if done.lesson is None:  # pragma: no cover  # a done decision always reads the lesson back
            raise HTTPException(status_code=404, detail=LessonVerdict.UNKNOWN.value)
        return lesson_out(done.lesson, await labels(workspace))

    @app.post(f"{base}/read", dependencies=door)
    async def read_lessons(workspace: InWorkspace) -> LessonsOut:
        desk, principal = ready(), acting()
        found = await stored(desk.listed(workspace.workspace_id, principal), workspace.slug)
        if found is None:
            raise HTTPException(status_code=403, detail=LessonVerdict.NOT_ALLOWED.value)
        roles = await stored(desk.roles(workspace.workspace_id), workspace.slug)
        named = {r.applies_to: r.label for r in roles}
        may = desk.may_decide(principal)
        return LessonsOut(
            may_decide=may,
            may_teach=may,
            roles=tuple(RoleOut(applies_to=r.applies_to, label=r.label) for r in roles),
            lessons=tuple(lesson_out(x, named) for x in found),
        )

    @app.post(f"{base}/export", dependencies=door)
    async def export_lessons(workspace: InWorkspace) -> Response:
        found = await stored(ready().export(workspace.workspace_id, acting()), workspace.slug)
        if found is None:
            raise HTTPException(status_code=403, detail=LessonVerdict.NOT_ALLOWED.value)
        now = datetime.now(UTC)
        named = await labels(workspace)
        body = _ExportOut(
            exported_at=now, workspace=workspace.slug, lessons=tuple(lesson_out(x, named) for x in found)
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

    @app.post(f"{base}/teach", dependencies=door)
    async def teach_lesson(workspace: InWorkspace, asked: TeachIn) -> LessonOut:
        call = ready().teach(workspace.workspace_id, acting(), asked.applies_to, asked.text.strip())
        return await decided(await stored(call, workspace.slug), workspace)

    @app.post(f"{base}/{{lesson_id}}/accept/options", dependencies=door)
    async def accept_options(workspace: InWorkspace, lesson_id: UUID, asked: AcceptOptionsIn) -> OptionsOut:
        call = ready().accept_options(workspace.workspace_id, acting(), lesson_id, asked.text)
        try:
            verdict, options = await stored(call, workspace.slug)
        except PasskeyError as exc:  # e.g. no passkey set up yet
            raise HTTPException(status_code=409, detail=exc.code) from None
        refuse(verdict)
        return OptionsOut(options=options)

    @app.post(f"{base}/{{lesson_id}}/accept", dependencies=door)
    async def accept_lesson(workspace: InWorkspace, lesson_id: UUID, asked: AcceptIn) -> LessonOut:
        call = ready().accept(workspace.workspace_id, acting(), lesson_id, asked.text, asked.credential)
        try:
            done = await stored(call, workspace.slug)
        except PasskeyError:  # the signed answer could not be checked
            raise HTTPException(status_code=403, detail=LessonVerdict.NEEDS_PASSKEY.value) from None
        return await decided(done, workspace)

    @app.post(f"{base}/{{lesson_id}}/set-aside", dependencies=door)
    async def set_lesson_aside(workspace: InWorkspace, lesson_id: UUID) -> LessonOut:
        call = ready().set_aside(workspace.workspace_id, acting(), lesson_id)
        return await decided(await stored(call, workspace.slug), workspace)

    @app.post(f"{base}/{{lesson_id}}/switch-off", dependencies=door)
    async def switch_lesson_off(workspace: InWorkspace, lesson_id: UUID) -> LessonOut:
        call = ready().switch_off(workspace.workspace_id, acting(), lesson_id)
        return await decided(await stored(call, workspace.slug), workspace)

    @app.post(f"{base}/{{lesson_id}}/switch-on", dependencies=door)
    async def switch_lesson_on(workspace: InWorkspace, lesson_id: UUID) -> LessonOut:
        call = ready().switch_on(workspace.workspace_id, acting(), lesson_id)
        return await decided(await stored(call, workspace.slug), workspace)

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
    "AcceptOptionsIn",
    "DismissIn",
    "EvidenceItemOut",
    "EvidenceOut",
    "LessonOut",
    "LessonsApi",
    "LessonsOut",
    "OptionsOut",
    "RoleOut",
    "TeachIn",
    "WorkEvidenceOut",
    "lesson_out",
    "lesson_routes",
]
