"""The Board approvals switch's rules over fakes (ADR-051 slice 1): the direction of risk, and the race.

The database itself is held by ``tests/integration/test_board_approvals.py``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import AuditDraft, Operation, Principal
from agentzaaheen.core.policy.board_approvals import BoardApprovals, BoardVerdict, board_purpose, riskier_ops
from agentzaaheen.core.store.board_settings import BoardChange, BoardSettings, BoardSettingsRows
from tests.fixtures.principals import ADMIN, OWNER

NOW = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
SPACE = UUID(int=7)


class Rows:
    def __init__(self, settings: BoardSettings | None, *, taken: bool = True) -> None:
        self.settings = settings
        self.taken = taken
        self.changes: list[BoardChange] = []

    async def get(self) -> BoardSettings | None:
        return self.settings

    async def change(self, change: BoardChange, *, before: BoardSettings, audit: Any) -> bool:
        self.changes.append(change)
        return self.taken


class Hello:
    async def step_up_options(self, purpose: str) -> dict[str, object]:
        return {"challenge": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        return NOW if answer == {"signed": purpose} else None


class _Scope:
    tenant_id = SPACE


class _Db:
    def scoped(self, tenant: UUID, workspace: UUID | None = None) -> _Scope:
        return _Scope()


class Control(BoardApprovals):
    """The rules with fake rows and a fake audit log."""

    def __init__(self, rows: Rows, *, passkeys: Hello | None = None) -> None:
        async def saved() -> bool:
            return True

        super().__init__(_Db(), SPACE, passkeys=passkeys, key_saved=saved, clock=lambda: NOW)  # type: ignore[arg-type]
        self.rows = rows
        self.audited: list[AuditDraft] = []

        class Ledger:
            async def record(inner, draft: AuditDraft) -> None:  # noqa: N805  # a fake's own self
                self.audited.append(draft)

            def chained(inner, draft: AuditDraft) -> Any:  # noqa: N805
                return draft

        self._ledger = Ledger()  # type: ignore[assignment]

    def _rows(self, workspace_id: UUID) -> BoardSettingsRows:
        return self.rows  # type: ignore[return-value]


def test_each_change_names_its_operations_the_riskier_first() -> None:
    off = BoardSettings(on=False, daily_cap=25)
    on = BoardSettings(on=True, daily_cap=25)
    assert riskier_ops(off, True, 30) == (Operation.BOARD_ON, Operation.RAISE_BOARD_CAP)
    assert riskier_ops(on, False, 10) == (Operation.BOARD_OFF, Operation.LOWER_BOARD_CAP)
    assert riskier_ops(on, True, 25) == ()


def test_options_sign_exactly_this_switch_and_refuse_a_cap_out_of_range() -> None:
    signed = asyncio.run(Control(Rows(None), passkeys=Hello()).options(SPACE, on=True, daily_cap=25))
    assert signed == {"challenge": board_purpose(SPACE, on=True, daily_cap=25)}
    assert asyncio.run(Control(Rows(None)).options(SPACE, on=True, daily_cap=25)) == {}
    with pytest.raises(PasskeyError, match=r"board\.bad_cap"):
        asyncio.run(Control(Rows(None)).options(SPACE, on=True, daily_cap=201))


def test_a_higher_cap_is_the_owners_with_a_passkey() -> None:
    rows = Rows(BoardSettings(on=True, daily_cap=25, step_up_at=NOW))
    control = Control(rows, passkeys=Hello())
    assert (
        asyncio.run(control.change(SPACE, on=True, daily_cap=40, credential=None, principal=ADMIN))
        is BoardVerdict.NOT_ALLOWED
    )
    purpose = board_purpose(SPACE, on=True, daily_cap=40)
    assert (
        asyncio.run(
            control.change(SPACE, on=True, daily_cap=40, credential={"signed": purpose}, principal=OWNER)
        )
        is BoardVerdict.SAVED
    )
    (kept,) = rows.changes
    assert (kept.daily_cap, kept.step_up_at, kept.by) == (40, NOW, OWNER.actor)


def test_a_change_beaten_by_another_is_refused_and_audited() -> None:
    control = Control(Rows(BoardSettings(on=True, daily_cap=25), taken=False))
    verdict = asyncio.run(control.change(SPACE, on=False, daily_cap=None, credential=None, principal=ADMIN))
    assert verdict is BoardVerdict.CHANGED_MEANWHILE
    assert [d.reason_code for d in control.audited] == ["board.changed_meanwhile"]
