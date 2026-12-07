"""A workspace's email triage lists in the store (migration 0047): its own guards, over a stand-in connection.

No database: a row with a bad field is refused before any call, and the compare-and-swap
sends what it read back as the condition. The real table is in ``tests/integration``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger
from agentzaaheen.core.sdk.email_triage import TriageSettings
from agentzaaheen.core.store import AuditRow, Database, StoreError
from agentzaaheen.core.store.db import Scoped
from agentzaaheen.core.store.email_settings import EmailSettingsRows, TriageListsRow, settings_of

AT = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
ROW = TriageListsRow(("a@example.com", "b@example.com"), ("thanks",), ("ar", "en"), "user:x", AT)


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


@pytest.mark.parametrize(
    "changes",
    [
        {"vip_senders": ("b@example.com", "a@example.com")},
        {"routine_categories": ("thanks", "thanks")},
        {"languages": ("en", "ar")},
    ],
)
def test_a_row_keeps_each_list_sorted_and_once(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="sorted"):
        replace(ROW, **changes)


def test_a_row_needs_aware_times() -> None:
    with pytest.raises(StoreError, match="timezone"):
        replace(ROW, changed_at=datetime(2026, 12, 7, 9, 0))  # noqa: DTZ001  # naive on purpose
    with pytest.raises(StoreError, match="timezone"):
        replace(ROW, step_up_at=datetime(2026, 12, 7, 9, 0))  # noqa: DTZ001  # naive on purpose


def test_the_lists_triage_reads_are_the_kept_ones_or_the_defaults() -> None:
    assert settings_of(None) == TriageSettings()
    assert settings_of(ROW) == TriageSettings(
        vip_senders=frozenset({"a@example.com", "b@example.com"}),
        routine_categories=frozenset({"thanks"}),
        languages=frozenset({"ar", "en"}),
    )


@dataclass
class _Conn:
    row: dict[str, object] | None = None
    value: object = None
    calls: list[tuple[str, tuple[object, ...]]] = field(default_factory=list)

    async def fetchrow(self, sql: str, *args: object) -> dict[str, object] | None:
        self.calls.append((sql, args))
        return self.row

    async def fetchval(self, sql: str, *args: object) -> object:
        self.calls.append((sql, args))
        return self.value

    async def execute(self, sql: str, *args: object) -> str:
        self.calls.append((sql, args))
        return "INSERT 0 1"


@dataclass
class _Scope:
    conn: _Conn
    tenant_id: UUID = field(default_factory=uuid4)
    workspace: UUID = field(default_factory=uuid4)

    def require_workspace(self) -> UUID:
        return self.workspace

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[_Conn]:
        yield self.conn

    @asynccontextmanager
    async def write(self, what: str) -> AsyncIterator[_Conn]:
        yield self.conn


class _Db:
    def scoped(self, tenant_id: UUID) -> _Scope:
        return _Scope(_Conn(), tenant_id)


def rows(conn: _Conn) -> EmailSettingsRows:
    return EmailSettingsRows(cast(Scoped, _Scope(conn)))


def test_get_hands_on_the_kept_row_or_nothing() -> None:
    assert run(rows(_Conn()).get()) is None
    kept = {"vip_senders": ["a@example.com"], "routine_categories": [], "languages": ["en"],
            "changed_by": "user:x", "changed_at": AT, "step_up_at": None}  # fmt: skip
    found = run(rows(_Conn(row=kept)).get())
    assert found == TriageListsRow(("a@example.com",), (), ("en",), "user:x", AT)


def test_the_first_lists_are_added_only_while_there_are_none() -> None:
    conn = _Conn(value=None)
    assert not run(rows(conn).save(ROW, before=None))  # someone else saved first
    sql, args = conn.calls[0]
    assert "ON CONFLICT (tenant_id, project_id) DO NOTHING" in sql
    assert args[2:] == (["a@example.com", "b@example.com"], ["thanks"], ["ar", "en"], "user:x", AT, None)


def test_a_change_lands_only_on_the_lists_it_was_judged_against() -> None:
    conn = _Conn(value=uuid4())
    before = replace(ROW, vip_senders=("a@example.com",))
    assert run(rows(conn).save(ROW, before=before))
    sql, args = conn.calls[0]
    assert "UPDATE agentzaaheen.email_triage_settings" in sql
    assert args[-3:] == (["a@example.com"], ["thanks"], ["ar", "en"])  # the condition: what was read


def test_a_kept_change_writes_its_audit_in_the_same_transaction_and_a_lost_one_none() -> None:
    conn = _Conn(value=uuid4())
    scope = _Scope(conn)
    draft = AuditDraft(
        at=AT, actor="user:x", action="email_settings.change", outcome=AuditOutcome.ALLOW,
        reason_code="email_settings.saved", correlation_id=uuid4(), project_id=scope.workspace,
        target_ref="settings:email-triage", details={"vip_count": 2},
    )  # fmt: skip
    build = Ledger(cast(Database, _Db()), scope.tenant_id).chained(draft)
    assert run(EmailSettingsRows(cast(Scoped, scope)).save(ROW, before=None, audit=build))
    assert any("INSERT INTO agentzaaheen.audit_log" in sql for sql, _ in conn.calls)
    called: list[object] = []

    def never(head: AuditRow | None) -> AuditRow:  # pragma: no cover  # must not be called
        called.append(head)
        raise AssertionError("audited a change that was not kept")

    assert not run(rows(_Conn(value=None)).save(ROW, before=ROW, audit=never))
    assert called == []
