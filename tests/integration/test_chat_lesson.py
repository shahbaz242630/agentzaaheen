"""The chat keeps a correction as a lesson, on a real database (ADR-050, Chairman 21 Dec 2026).

- The chat's door lists who a lesson can be for exactly as the Lessons card's Teach form does: the
  project's agent roles, then the chat's email replies.
- Allow once keeps it through the card's own Teach: ``person.taught``, trusted, active at once, with the
  exact words shown; audited ``lesson.taught`` with ``via: chat``. A member is refused, a customer's name
  (G24) refuses the sentence, and an unreadable name list fails closed.

The projects, roles and names are made up here.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.llm_gateway import FixedNames, KnownNames, NameSource
from agentzaaheen.core.policy.chat_allow import ActFailed
from agentzaaheen.core.policy.chat_lesson import ChatLesson
from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.store import AuditRows, Database, WorkspaceRow
from tests.fixtures.principals import ADMIN, MEMBER, OWNER
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tests.integration.test_lesson_work import DAY1, OTHER, SHOP, TENANT, _lessons, _shop
from tools import laptop_db
from tools.dashboard_chat_setup import LaptopSetupDoors

NAMES = FixedNames(KnownNames.of(["Zorblax Quentaro"], lambda text: text.encode()))
SHOP_ROW = WorkspaceRow(workspace_id=SHOP, slug="shop", name="Shop")


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, OTHER))


class _Switches:
    """The laptop's switches as the chat's lesson door uses them: the database and the name list."""

    def __init__(self, db: Database, names: NameSource | None) -> None:
        self._db = db
        self._names = names

    async def database(self) -> Database:
        return self._db

    async def name_source(self) -> NameSource:
        if self._names is None:
            raise RuntimeError("the name list could not be read")
        return self._names


def _doors(db: Database, tmp_path: Path, names: NameSource | None, now: datetime) -> LaptopSetupDoors:
    doors = LaptopSetupDoors(load_roles(tmp_path), lambda: now)
    doors.bind_switches(_Switches(db, names))  # type: ignore[arg-type]  # a stand-in for the laptop's
    doors.bind(WorkspaceDirectory([SHOP_ROW]), None)
    return doors


def test_allow_once_teaches_the_exact_words_as_the_persons_own_lesson(
    test_db: ScratchDb, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(laptop_db, "LAPTOP_TENANT", TENANT)

    async def body() -> tuple[Any, ...]:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)  # agents: drafter and checker
            doors = _doors(db, tmp_path, NAMES, DAY1)
            kind: Any = ChatLesson(doors, lambda: DAY1).kinds()[0]
            offered = await kind.offer(OWNER, "shop")
            member = await doors.teach_lesson(SHOP, MEMBER, "role:drafter", "Be brief.")
            named = await doors.teach_lesson(SHOP, ADMIN, "role:drafter", "Always cc Zorblax Quentaro.")
            kept = await kind.act(
                OWNER, "shop", "shop/role:checker/Check the totals before anything else.", None
            )
            lessons = await _lessons(shop)
            audits = [r for r in await AuditRows(db.scoped(TENANT)).all_rows() if r.action == "lesson.taught"]
            return offered, member, named, kept, lessons, audits

    offered, member, named, kept, lessons, audits = run(body())
    assert offered == ("shop/role:checker", "shop/role:drafter", "shop/task:email_reply")
    assert member == "lesson.not_allowed"
    assert named == "lesson.text_refused"  # a customer's name: never a lesson
    assert kept.startswith("Kept as a lesson for Checker in Shop.")
    [lesson] = lessons
    assert (lesson.kind, lesson.status, lesson.trust, lesson.applies_to, lesson.text) == (
        "person.taught", "active", "trusted", "role:checker", "Check the totals before anything else.",
    )  # fmt: skip
    assert {(r.reason_code, r.details.get("via")) for r in audits} == {
        ("lesson.not_allowed", "chat"),
        ("lesson.text_refused", "chat"),
        ("lesson.done", "chat"),
    }
    for entry in audits:  # codes only: never the sentence or the name
        assert "Zorblax" not in str(entry.details)
        assert "totals" not in str(entry.details)


def test_without_the_name_list_nothing_is_kept(
    test_db: ScratchDb, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(laptop_db, "LAPTOP_TENANT", TENANT)

    async def body() -> tuple[str, int]:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            kind: Any = ChatLesson(_doors(db, tmp_path, None, DAY1), lambda: DAY1).kinds()[0]
            with pytest.raises(ActFailed) as raised:
                await kind.act(ADMIN, None, "shop/task:email_reply/Greet people by name.", None)
            return raised.value.says, len(await _lessons(shop))

    says, count = run(body())
    assert "nothing was kept" in says
    assert count == 0
