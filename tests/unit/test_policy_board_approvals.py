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
from tests.fixtures.principals import ADMIN, MEMBER, OWNER, VIEWER

NOW = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
SPACE = UUID(int=7)
KIND = "chain_result"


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
    assert riskier_ops(off, BoardSettings(on=True, daily_cap=30)) == (
        Operation.BOARD_ON,
        Operation.RAISE_BOARD_CAP,
    )
    assert riskier_ops(on, BoardSettings(on=False, daily_cap=10)) == (
        Operation.BOARD_OFF,
        Operation.LOWER_BOARD_CAP,
    )
    assert riskier_ops(on, on) == ()
    without = BoardSettings(on=True, daily_cap=25, kinds_off=(KIND,))
    assert riskier_ops(on, without) == (Operation.TAKE_BOARD_KIND_OFF,)
    assert riskier_ops(without, BoardSettings(on=False, daily_cap=25)) == (
        Operation.PUT_BOARD_KIND_BACK, Operation.BOARD_OFF,
    )  # fmt: skip


def test_options_sign_exactly_this_switch_and_refuse_a_cap_out_of_range() -> None:
    signed = asyncio.run(Control(Rows(None), passkeys=Hello()).options(SPACE, on=True, daily_cap=25))
    assert signed == {"challenge": board_purpose(SPACE, on=True, daily_cap=25, kinds_off=())}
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
    purpose = board_purpose(SPACE, on=True, daily_cap=40, kinds_off=())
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


def change(control: Control, principal: Principal, **more: Any) -> BoardVerdict:
    more.setdefault("credential", None)
    return asyncio.run(control.change(SPACE, principal=principal, **more))


def test_a_kind_is_taken_off_by_an_admin_at_once_and_nothing_else_changes() -> None:
    rows = Rows(BoardSettings(on=True, daily_cap=7, step_up_at=NOW))
    for person in (MEMBER, VIEWER):
        control = Control(rows, passkeys=Hello())
        assert change(control, person, kinds={KIND: False}) is BoardVerdict.NOT_ALLOWED
        assert [d.reason_code for d in control.audited] == ["board.not_allowed"]
    assert rows.changes == []
    assert change(Control(rows, passkeys=Hello()), ADMIN, kinds={KIND: False}) is BoardVerdict.SAVED
    (kept,) = rows.changes
    assert (kept.on, kept.daily_cap, kept.kinds_off, kept.step_up_at) == (True, 7, (KIND,), None)


def test_a_kind_is_put_back_only_by_the_owner_with_a_signature_for_exactly_that() -> None:
    rows = Rows(BoardSettings(on=True, daily_cap=7, kinds_off=(KIND,), step_up_at=NOW))
    control = Control(rows, passkeys=Hello())
    back = {KIND: True}
    purpose = board_purpose(SPACE, on=True, daily_cap=7, kinds_off=())
    signed = {"signed": purpose}
    for person in (MEMBER, VIEWER, ADMIN):  # a signature does not help them
        assert change(control, person, kinds=back, credential=signed) is BoardVerdict.NOT_ALLOWED
    assert change(control, OWNER, kinds=back) is BoardVerdict.NEEDS_PASSKEY
    for other in (
        board_purpose(SPACE, on=True, daily_cap=7, kinds_off=(KIND,)),  # signed for the kind still off
        board_purpose(UUID(int=8), on=True, daily_cap=7, kinds_off=()),  # another workspace's
        board_purpose(SPACE, on=True, daily_cap=8, kinds_off=()),  # another cap
    ):
        wrong = {"signed": other}
        assert change(control, OWNER, kinds=back, credential=wrong) is BoardVerdict.PASSKEY_FAILED
    assert change(Control(rows), OWNER, kinds=back, credential=signed) is BoardVerdict.NOT_ALLOWED
    assert rows.changes == []
    assert asyncio.run(control.options(SPACE, kinds=back)) == {"challenge": purpose}
    assert change(control, OWNER, kinds=back, credential=signed) is BoardVerdict.SAVED
    assert (rows.changes[0].kinds_off, rows.changes[0].step_up_at) == ((), NOW)


def test_a_kind_not_in_the_codes_list_is_refused_on_or_off_and_never_kept() -> None:
    rows = Rows(BoardSettings(on=True, daily_cap=7))
    control = Control(rows, passkeys=Hello())
    for may in (True, False):
        for kinds in ({"email_thread": may}, {KIND: may, "custom_mcp": may}):
            assert change(control, OWNER, kinds=kinds, credential={}) is BoardVerdict.UNKNOWN_KIND
            with pytest.raises(PasskeyError, match=r"board\.unknown_kind"):
                asyncio.run(control.options(SPACE, kinds=kinds))
    assert rows.changes == []
    assert "email_thread" not in str(control.audited)  # what was asked is not copied into the log


def test_a_kind_already_as_wanted_and_a_change_of_nothing_write_nothing() -> None:
    rows = Rows(None)
    control = Control(rows, passkeys=Hello())
    assert change(control, OWNER, kinds={KIND: True}) is BoardVerdict.UNCHANGED
    assert change(control, OWNER) is BoardVerdict.UNCHANGED
    assert (rows.changes, control.audited) == ([], [])


def test_a_lower_cap_beside_a_kind_put_back_still_needs_the_owner() -> None:
    rows = Rows(BoardSettings(on=True, daily_cap=7, kinds_off=(KIND,), step_up_at=NOW))
    control = Control(rows, passkeys=Hello())
    assert change(control, ADMIN, daily_cap=1, kinds={KIND: True}) is BoardVerdict.NOT_ALLOWED
    assert change(control, OWNER, daily_cap=1, kinds={KIND: True}) is BoardVerdict.NEEDS_PASSKEY
