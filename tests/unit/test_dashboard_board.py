"""The Board's approvals wired on the laptop (ADR-051 slice 1): each part reaches the laptop's own store."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from agentzaaheen.core.policy import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.board_approvals import BoardApprovals, BoardVerdict
from agentzaaheen.core.store.board_settings import BoardSettingsRows
from tests.fixtures.principals import ADMIN
from tools.dashboard_board import LaptopBoardApprovals, LaptopBoardData

NOW = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
SPACE = UUID(int=7)


class Scoped:
    tenant_id = UUID(int=1)

    def require_workspace(self) -> UUID:
        return SPACE


class Db:
    def scoped(self, tenant: UUID, workspace: UUID | None = None) -> Scoped:
        return Scoped()


class Status:
    saved = True


class Keys:
    async def status(self) -> Status:
        return Status()


class Switches:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def database(self) -> Db:
        return Db()

    async def chain_reviews(self, workspace_id: UUID) -> str:
        self.calls.append("reviews")
        return "reviews"

    async def name_source(self) -> str:
        return "names"

    async def stop_switches(self) -> list[Any]:
        return []

    async def record(self, draft: AuditDraft) -> None:
        self.calls.append(draft.action)

    async def claude_key_control(self) -> Keys:
        return Keys()


def test_the_boards_data_is_the_laptops_own() -> None:
    switches = Switches()
    data = LaptopBoardData(switches)  # type: ignore[arg-type]

    async def go() -> None:
        assert isinstance(await data.board_settings(SPACE), BoardSettingsRows)
        assert await data.chain_reviews(SPACE) == "reviews"  # type: ignore[comparison-overlap]
        assert await data.name_source() == "names"  # type: ignore[comparison-overlap]
        assert await data.stop_switches() == []
        await data.record(
            AuditDraft(at=NOW, actor="system:board", action="board.skipped", outcome=AuditOutcome.DENY,
                       reason_code="board.not_ready", correlation_id=SPACE, project_id=SPACE)
        )  # fmt: skip

    asyncio.run(go())
    assert switches.calls == ["reviews", "board.skipped"]


def test_the_switch_goes_to_the_rules_with_the_key_check(monkeypatch: Any) -> None:
    seen: list[Any] = []

    async def read(self: BoardApprovals, workspace_id: UUID, principal: Any) -> str:
        seen.append(await self._key_saved())
        return "view"

    async def options(
        self: BoardApprovals, workspace_id: UUID, *, on: bool, daily_cap: int, kinds: Any
    ) -> dict[str, object]:
        return {"on": on, "cap": daily_cap, "kinds": kinds}

    async def change(self: BoardApprovals, workspace_id: UUID, **kw: Any) -> BoardVerdict:
        seen.append((kw["daily_cap"], kw["kinds"]))
        return BoardVerdict.SAVED

    monkeypatch.setattr(BoardApprovals, "read", read)
    monkeypatch.setattr(BoardApprovals, "options", options)
    monkeypatch.setattr(BoardApprovals, "change", change)
    board = LaptopBoardApprovals(Switches(), clock=lambda: NOW)  # type: ignore[arg-type]

    async def go() -> None:
        assert await board.read(SPACE, ADMIN) == "view"  # type: ignore[comparison-overlap]
        kinds = {"chain_result": False}
        signs = await board.options(SPACE, on=True, daily_cap=25, kinds=None)
        assert signs == {"on": True, "cap": 25, "kinds": None}
        verdict = await board.change(
            SPACE, on=False, daily_cap=10, kinds=kinds, credential=None, principal=ADMIN
        )
        assert verdict is BoardVerdict.SAVED

    asyncio.run(go())
    assert seen == [True, (10, {"chain_result": False})]
