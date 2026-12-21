"""Lessons given to runs and to the chat, on a real database (ADR-050 slice 2).

- A run reads the active lessons for its role (a person's own first), each recorded with the run
  (``lesson_runs``, ``used``) and audited; about 1 run in 10 is held out; a lesson of another project or
  role is never given; lessons that cannot be read never stop the run.
- The chat reads its project's lessons for email replies the same way, with no run recorded.

Projects, roles and words are made up.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger
from agentzaaheen.core.policy.lesson_advice import HEADING, ChatAdvice, LessonLine, held_out
from agentzaaheen.core.policy.lessons import LessonDesk, LessonVerdict
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.store import AuditRows, Database, StoreError, StoreErrorCode, WorkspaceRow
from agentzaaheen.core.store.connections import AuditBuild
from agentzaaheen.core.store.lesson_work import LessonWork
from tests.fixtures.principals import ADMIN, OWNER
from tests.integration.conftest import ScratchDb, open_db, run
from tests.integration.test_runner import (  # noqa: F401  # the fixture: the workspaces
    EVA,
    NOW,
    TENANT,
    ZAAHEEN,
    Clock,
    FakeAgent,
    _ready,
    _workspaces,
    runner,
)
from tests.unit.test_registry_roles import pack


@pytest.fixture
def library(tmp_path: Path) -> RoleLibrary:
    pack(tmp_path, "monitoring")
    return load_roles(tmp_path)


def _opened(db: Database) -> Callable[[], Awaitable[Database]]:
    async def opened() -> Database:
        return db

    return opened


def _run_id(*, out: bool) -> UUID:
    """A run id that is (or is not) in the holdout."""
    while True:
        found = uuid4()
        if held_out(found) is out:
            return found


def test_a_run_reads_its_roles_lessons_and_each_is_recorded_with_it(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            agent = await _ready(db, library)
            desk = LessonDesk(_opened(db), TENANT, clock=Clock())
            taught = await desk.teach(EVA, ADMIN, "role:monitoring", "Say which address you checked.")
            assert taught.lesson is not None
            assert (
                await desk.teach(EVA, ADMIN, "task:email_reply", "Greet people.")
            ).verdict is LessonVerdict.DONE
            await LessonWork(db.scoped(TENANT, ZAAHEEN)).teach(  # another project's lesson for the same role
                uuid4(), "e" * 64, "role:monitoring", "Never given to Eva.", by="user:someone", at=NOW,
                audit=_audit(db),
            )  # fmt: skip
            code = FakeAgent()
            given = await runner(db, library).run(EVA, agent, code, run_id=_run_id(out=False))
            held = await runner(db, library).run(EVA, agent, code, run_id=_run_id(out=True))
            assert given.run_id is not None
            assert held.run_id is not None
            first, second = code.tickets
            assert first.lessons == (LessonLine("Say which address you checked.", "trusted"),)
            assert second.lessons == ()  # the holdout
            listed = await desk.listed(EVA, OWNER)
            assert listed is not None
            mine = next(x for x in listed if x.id == taught.lesson.id)
            assert (mine.used, mine.runs) == (1, 1)
            async with db.scoped(TENANT, EVA).connection() as conn:
                runs = await conn.fetch("SELECT lesson_id, run_id FROM agentzaaheen.lesson_runs")
            assert [(r["lesson_id"], r["run_id"]) for r in runs] == [(taught.lesson.id, given.run_id)]
            audited = [r.action for r in await AuditRows(db.scoped(TENANT)).all_rows()]
            assert audited.count("lesson.given") == 1

    run(body())


def _audit(db: Database) -> AuditBuild:
    """The audit entry of a lesson taught in Zaaheen by hand."""
    return Ledger(db, TENANT).chained(
        AuditDraft(
            at=NOW, actor="user:someone", action="lesson.taught", outcome=AuditOutcome.ALLOW,
            reason_code="lesson.done", correlation_id=uuid4(), project_id=ZAAHEEN,
        )
    )  # fmt: skip


def test_lessons_that_cannot_be_read_never_stop_the_run(
    test_db: ScratchDb, library: RoleLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(self: LessonWork, applies_to: str, *, limit: int = 50) -> list[object]:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    monkeypatch.setattr(LessonWork, "active_for", broken)

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            agent = await _ready(db, library)
            code = FakeAgent()
            report = await runner(db, library).run(EVA, agent, code, run_id=_run_id(out=False))
            assert report.outcome is not None
            assert code.tickets[0].lessons == ()

    run(body())


def test_the_chat_reads_its_projects_lessons_for_email_replies(test_db: ScratchDb) -> None:
    rows = {"eva": WorkspaceRow(EVA, "eva", "Eva")}

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            desk = LessonDesk(_opened(db), TENANT, clock=Clock())
            nothing_yet = ChatAdvice(_opened(db), TENANT, rows.get)
            assert await nothing_yet.section("eva", _run_id(out=False)) == ""  # no lessons: no section
            assert (
                await desk.teach(EVA, ADMIN, "task:email_reply", "Greet people by name.")
            ).lesson is not None
            advice = ChatAdvice(_opened(db), TENANT, rows.get)
            section = await advice.section("eva", _run_id(out=False))
            assert section.startswith(HEADING)
            assert '<lessons trust="trusted">\n1. Greet people by name.\n</lessons>' in section
            assert await advice.section("eva", _run_id(out=True)) == ""  # the holdout
            assert await advice.section("nowhere") == ""
            assert (await advice.section("eva")) in {"", section}  # a fresh turn id: given, or held out
            listed = await desk.listed(EVA, OWNER)
            assert listed is not None
            assert listed[0].runs == 0  # chat questions are not runs: nothing is kept

            async def down() -> Database:
                raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

            assert await ChatAdvice(down, TENANT, rows.get).section("eva", _run_id(out=False)) == ""

    run(body())
