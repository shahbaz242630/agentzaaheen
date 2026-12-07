"""A workspace's email triage lists (ADR-045 E3, ADR-042 amendment a): who reads, who raises, who lowers.

Stand-in rows, ledger and passkeys: no database. The real table is held by
``tests/integration/test_email_triage_settings.py``. Every address is made up (example.com).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, cast
from uuid import UUID

import pytest

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Principal
from agentzaaheen.core.policy import email_settings as module
from agentzaaheen.core.policy.email_settings import (
    EmailSettingsControl,
    SettingsVerdict,
    settings_purpose,
)
from agentzaaheen.core.sdk.email_triage import ListsProblem, TriageSettings, clean_lists, lists_print
from agentzaaheen.core.store import Database
from agentzaaheen.core.store.email_settings import TriageListsRow
from tests.fixtures.principals import ADMIN, AI_OPERATOR, MEMBER, OWNER, VIEWER

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
WORKSPACE = UUID("00000000-0000-4000-8000-0000000047a1")
TENANT = UUID("00000000-0000-4000-8000-0000000047a0")
SIGNED: dict[str, object] = {"id": "signed"}


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def lists(
    vips: tuple[str, ...] = (), routine: tuple[str, ...] = (), languages: tuple[str, ...] = ("en",)
) -> TriageSettings:
    return clean_lists(vips, routine, languages)


class _Rows:
    kept: TriageListsRow | None = None
    lose_next = False  # someone else saves first
    saves: ClassVar[list[tuple[TriageListsRow, TriageListsRow | None, object]]] = []

    def __init__(self, scope: object) -> None:
        self.scope = scope

    async def get(self) -> TriageListsRow | None:
        return _Rows.kept

    async def save(self, row: TriageListsRow, *, before: TriageListsRow | None, audit: object = None) -> bool:
        _Rows.saves.append((row, before, audit))
        if _Rows.lose_next:
            return False
        _Rows.kept = row
        return True


class _Ledger:
    drafts: ClassVar[list[AuditDraft]] = []
    recorded: ClassVar[list[AuditDraft]] = []

    def __init__(self, db: object, tenant_id: UUID) -> None:
        pass

    def chained(self, draft: AuditDraft) -> Callable[[object], object]:
        _Ledger.drafts.append(draft)
        return lambda head: head

    async def record(self, draft: AuditDraft) -> None:
        _Ledger.recorded.append(draft)


@dataclass
class _Passkeys:
    good: bool = True
    asked: list[str] = field(default_factory=list)
    signed: list[tuple[str, Principal]] = field(default_factory=list)

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        self.asked.append(purpose)
        return {"challenge": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        self.signed.append((purpose, by))
        return NOW - timedelta(seconds=5) if self.good else None


class _Db:
    def scoped(self, tenant_id: UUID, workspace_id: UUID | None = None) -> tuple[UUID, UUID | None]:
        return tenant_id, workspace_id


@pytest.fixture(autouse=True)
def stand_ins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "EmailSettingsRows", _Rows)
    monkeypatch.setattr(module, "Ledger", _Ledger)
    _Rows.kept, _Rows.lose_next, _Rows.saves = None, False, []
    _Ledger.drafts, _Ledger.recorded = [], []


def control(passkeys: _Passkeys | None = None) -> EmailSettingsControl:
    keys = _Passkeys() if passkeys is None else passkeys
    return EmailSettingsControl(cast(Database, _Db()), TENANT, passkeys=keys, clock=lambda: NOW)


def keep(lists_now: TriageSettings) -> None:
    _Rows.kept = TriageListsRow(
        tuple(sorted(lists_now.vip_senders)), tuple(sorted(lists_now.routine_categories)),
        tuple(sorted(lists_now.languages)), "user:x", NOW - timedelta(days=1),
    )  # fmt: skip


# ---- reading --------------------------------------------------------------------------------------------


def test_a_member_reads_the_lists_and_only_an_admin_may_change_them() -> None:
    keep(lists(vips=("vip@example.com",)))
    seen = run(control().read(WORKSPACE, MEMBER))
    assert (seen.may_read, seen.may_change) == (True, False)
    assert seen.lists.vip_senders == frozenset({"vip@example.com"})
    assert seen.changed_at == NOW - timedelta(days=1)
    assert run(control().read(WORKSPACE, ADMIN)).may_change


def test_a_viewer_and_the_operator_see_no_lists() -> None:
    keep(lists(vips=("vip@example.com",)))
    for who in (VIEWER, AI_OPERATOR):
        seen = run(control().read(WORKSPACE, who))
        assert (seen.may_read, seen.may_change, seen.lists) == (False, False, TriageSettings())


def test_with_no_saved_lists_the_defaults_show() -> None:
    seen = run(control().read(WORKSPACE, OWNER))
    assert (seen.lists, seen.changed_at) == (TriageSettings(), None)


# ---- raising: an admin's, no passkey --------------------------------------------------------------------


def test_an_admin_adds_a_vip_at_once_and_the_audit_holds_counts_only() -> None:
    passkeys = _Passkeys()
    wanted = lists(vips=(" VIP@Example.com",))
    assert run(control(passkeys).change(WORKSPACE, wanted, None, principal=ADMIN)) is SettingsVerdict.SAVED
    assert passkeys.signed == []  # stricter: no passkey asked
    [(row, before, _)] = _Rows.saves
    assert (row.vip_senders, row.changed_by, row.step_up_at, before) == (
        ("vip@example.com",), ADMIN.actor, None, None,
    )  # fmt: skip
    [draft] = _Ledger.drafts
    assert (draft.action, draft.outcome, draft.project_id) == (
        "email_settings.change",
        AuditOutcome.ALLOW,
        WORKSPACE,
    )
    assert draft.details["vip_count"] == 1
    assert draft.details["vips_added"] == 1
    assert draft.details["lowers"] is False
    assert draft.details["lists_print"] == lists_print(wanted)[:16]
    assert "vip@example.com" not in str(draft.model_dump())
    assert _Ledger.recorded == []  # the save's entry goes in with the save


def test_removing_a_routine_category_or_a_language_only_raises() -> None:
    keep(lists(routine=("thanks",), languages=("en", "ar")))
    stricter = lists(languages=("en",))
    assert run(control().change(WORKSPACE, stricter, None, principal=ADMIN)) is SettingsVerdict.SAVED
    [draft] = _Ledger.drafts
    assert (draft.details["routine_removed"], draft.details["languages_removed"]) == ("thanks", "ar")


def test_a_member_may_not_raise_either_and_that_is_audited() -> None:
    verdict = run(control().change(WORKSPACE, lists(vips=("vip@example.com",)), None, principal=MEMBER))
    assert verdict is SettingsVerdict.NOT_ALLOWED
    assert _Rows.saves == []
    [draft] = _Ledger.recorded
    assert (draft.outcome, draft.reason_code) == (AuditOutcome.DENY, "email_settings.not_allowed")


def test_the_same_lists_change_nothing_and_write_nothing() -> None:
    keep(lists(vips=("vip@example.com",)))
    same = lists(vips=("VIP@example.com",))
    assert run(control().change(WORKSPACE, same, None, principal=VIEWER)) is SettingsVerdict.UNCHANGED
    assert (_Rows.saves, _Ledger.recorded) == ([], [])


# ---- lowering: an admin's, with their own passkey for exactly these lists -------------------------------


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (lists(), lists(routine=("how_to",))),  # a routine category added
        (lists(), lists(languages=("en", "ar"))),  # a language added
        (lists(vips=("vip@example.com",)), lists()),  # a VIP removed
    ],
)
def test_lowering_the_ladder_needs_the_admins_passkey_for_exactly_these_lists(
    before: TriageSettings, after: TriageSettings
) -> None:
    keep(before)
    passkeys = _Passkeys()
    asked = run(control(passkeys).change(WORKSPACE, after, None, principal=ADMIN))
    assert asked is SettingsVerdict.NEEDS_PASSKEY
    assert (_Rows.saves, _Ledger.recorded) == ([], [])  # a prompt, not a decision
    options = run(control(passkeys).options(WORKSPACE, after))
    assert options == {"challenge": settings_purpose(WORKSPACE, after)}
    done = run(control(passkeys).change(WORKSPACE, after, SIGNED, principal=ADMIN))
    assert done is SettingsVerdict.SAVED
    assert passkeys.signed == [(settings_purpose(WORKSPACE, after), ADMIN)]
    [(row, _, _)] = _Rows.saves
    assert row.step_up_at == NOW - timedelta(seconds=5)
    assert _Ledger.drafts[-1].details["lowers"] is True


def test_the_purpose_names_the_workspace_and_the_lists() -> None:
    one = settings_purpose(WORKSPACE, lists(routine=("how_to",)))
    assert one.startswith(f"step:email-settings:{WORKSPACE}:")
    assert one != settings_purpose(WORKSPACE, lists(routine=("thanks",)))
    assert one != settings_purpose(UUID("00000000-0000-4000-8000-0000000047a2"), lists(routine=("how_to",)))


def test_a_member_may_not_lower_and_is_never_asked_to_sign() -> None:
    passkeys = _Passkeys()
    verdict = run(control(passkeys).change(WORKSPACE, lists(routine=("how_to",)), SIGNED, principal=MEMBER))
    assert verdict is SettingsVerdict.NOT_ALLOWED
    assert passkeys.signed == []
    assert _Ledger.recorded[0].details["routine_added"] == "how_to"


def test_with_no_passkeys_nothing_lowers() -> None:
    keyless = EmailSettingsControl(cast(Database, _Db()), TENANT, passkeys=None, clock=lambda: NOW)
    verdict = run(keyless.change(WORKSPACE, lists(routine=("how_to",)), SIGNED, principal=OWNER))
    assert verdict is SettingsVerdict.NOT_ALLOWED
    assert run(keyless.options(WORKSPACE, lists(routine=("how_to",)))) == {}


def test_a_signature_that_fails_changes_nothing_and_is_audited() -> None:
    verdict = run(
        control(_Passkeys(good=False)).change(WORKSPACE, lists(routine=("how_to",)), SIGNED, principal=ADMIN)
    )
    assert verdict is SettingsVerdict.PASSKEY_FAILED
    assert _Rows.saves == []
    assert _Ledger.recorded[0].reason_code == "email_settings.passkey_failed"


# ---- bad lists and races ---------------------------------------------------------------------------------


def test_lists_that_break_a_rule_are_refused_and_audited_without_their_values() -> None:
    bad = replace(lists(), routine_categories=frozenset({"money"}), languages=frozenset({"<b>"}))
    verdict = run(control().change(WORKSPACE, bad, None, principal=OWNER))
    assert verdict is ListsProblem.BAD_CATEGORY
    [draft] = _Ledger.recorded
    assert (draft.details["routine"], draft.details["languages"], draft.details["lists_print"]) == (
        None,
        None,
        None,
    )
    with pytest.raises(PasskeyError, match="bad_category"):
        run(control().options(WORKSPACE, bad))


def test_a_change_that_lost_a_race_is_refused_and_audited() -> None:
    keep(lists())
    _Rows.lose_next = True
    verdict = run(control().change(WORKSPACE, lists(vips=("vip@example.com",)), None, principal=ADMIN))
    assert verdict is SettingsVerdict.CHANGED_MEANWHILE
    [(_, before, _)] = _Rows.saves
    assert before is not None
    assert before.languages == ("en",)  # judged against what was read
    assert _Ledger.recorded[0].reason_code == "email_settings.changed_meanwhile"


def test_the_decision_is_logged_in_counts_only(capsys: pytest.CaptureFixture[str]) -> None:
    run(
        control().change(WORKSPACE, lists(vips=("vip@example.com", "two@example.com")), None, principal=ADMIN)
    )
    said = capsys.readouterr().err
    assert '"event": "email_settings_decided"' in said
    assert '"changes": 2' in said
    assert "vip@example.com" not in said
