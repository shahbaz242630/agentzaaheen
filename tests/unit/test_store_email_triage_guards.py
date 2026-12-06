"""The email class store's own guards (ADR-045 E3), and its reads over a stand-in connection.

No database: a class with a bad field is refused before any call, and the queries' answers
are shaped as the store hands them on. The real tables are in ``tests/integration``.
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
from agentzaaheen.core.store import AuditRow, Database, StoreError
from agentzaaheen.core.store.db import Scoped
from agentzaaheen.core.store.email_triage import (
    MAX_NEWEST,
    MAX_WAITING,
    Classification,
    EmailTriageRows,
)

AT = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
GOOD = Classification(
    uuid4(), "L4", "money", ("severe.money",), "local-gemma", "triage.model_answered", 0.9, AT
)


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"mail_class": "L5"}, "L0 to L4"),
        ({"category": "Money!"}, "category"),
        ({"rule_ids": ("severe",)}, "rule ids"),
        ({"rule_ids": tuple(f"a.b{chr(97 + i % 26)}" for i in range(33))}, "rule ids"),
        ({"model": "bad label"}, "model"),
        ({"model_outcome": "triage.guessed"}, "model"),
        ({"model": "rules-only"}, "rules-only"),
        ({"model_outcome": "triage.rules_only", "confidence": None}, "rules-only"),
        ({"confidence": 1.5}, "confidence"),
    ],
)
def test_a_class_with_a_bad_field_is_refused(changes: dict[str, Any], said: str) -> None:
    with pytest.raises(ValueError, match=said):
        replace(GOOD, **changes)


def test_a_class_needs_an_aware_time() -> None:
    with pytest.raises(StoreError, match="timezone"):
        replace(GOOD, classified_at=datetime(2026, 12, 7, 9, 0))  # noqa: DTZ001  # naive on purpose


def test_a_rules_only_class_has_no_confidence_and_no_model() -> None:
    plain = replace(GOOD, model="rules-only", model_outcome="triage.rules_only", confidence=None, rule_ids=())
    assert plain.rule_ids == ()


@dataclass
class _Conn:
    rows: list[dict[str, object]] = field(default_factory=list)
    value: object = None
    calls: list[tuple[str, tuple[object, ...]]] = field(default_factory=list)

    async def fetch(self, sql: str, *args: object) -> list[dict[str, object]]:
        self.calls.append((sql, args))
        return self.rows

    async def fetchval(self, sql: str, *args: object) -> object:
        self.calls.append((sql, args))
        return self.value

    async def execute(self, sql: str, *args: object) -> str:
        self.calls.append((sql, args))
        return "INSERT 0 1"

    async def fetchrow(self, sql: str, *args: object) -> None:
        self.calls.append((sql, args))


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


def rows(conn: _Conn) -> EmailTriageRows:
    return EmailTriageRows(cast(Scoped, _Scope(conn)))


def test_counts_name_every_class() -> None:
    conn = _Conn(rows=[{"class": "L3", "n": 2}])
    assert run(rows(conn).counts(AT)) == {"L0": 0, "L1": 0, "L2": 0, "L3": 2, "L4": 0}
    assert conn.calls[0][1][-1] is None
    run(rows(conn).counts(AT, "outlook"))
    assert conn.calls[1][1][-1] == "outlook"
    with pytest.raises(StoreError, match="timezone"):
        run(rows(conn).counts(datetime(2026, 12, 7)))  # noqa: DTZ001  # naive on purpose
    with pytest.raises(ValueError, match="connector"):
        run(rows(conn).counts(AT, "Bad Name"))


def test_waiting_and_newest_are_bounded_before_any_call() -> None:
    conn = _Conn()
    for bad in (0, MAX_WAITING + 1):
        with pytest.raises(ValueError, match="emails"):
            run(rows(conn).waiting("gmail", bad))
    for bad in (0, MAX_NEWEST + 1):
        with pytest.raises(ValueError, match="emails"):
            run(rows(conn).newest(bad))
    assert conn.calls == []


def test_waiting_and_newest_hand_on_their_rows() -> None:
    item = {"id": uuid4(), "connector": "gmail", "sender": "a@example.com", "subject": "s", "body": None,
            "attachments": 0, "spf": "pass", "dkim": "pass", "dmarc": "pass", "auto_submitted": None,
            "list_id": None, "precedence": None, "thread_position": 2}  # fmt: skip
    [found] = run(rows(_Conn(rows=[item])).waiting("gmail"))
    assert found.thread_position == 2
    stored = {
        "id": uuid4(), "connector": "gmail", "received_at": AT, "sender": "a@example.com", "subject": "s",
        "body": "b", "attachments": 1, "mail_class": None,
    }  # fmt: skip
    [email] = run(rows(_Conn(rows=[stored])).newest())
    assert email.mail_class is None


class _Db:
    def scoped(self, tenant_id: UUID) -> _Scope:
        return _Scope(_Conn(), tenant_id)


def test_a_kept_class_writes_its_audits_in_the_same_transaction() -> None:
    conn = _Conn(value=uuid4())
    scope = _Scope(conn)
    draft = AuditDraft(
        at=AT, actor="system:email-triage", action="email.classified", outcome=AuditOutcome.INFO,
        reason_code="triage.model_answered", correlation_id=uuid4(), project_id=scope.workspace,
        target_ref=f"email:{GOOD.message_id}", details={"mail_class": "L4"},
    )  # fmt: skip
    build = Ledger(cast(Database, _Db()), scope.tenant_id).chained(draft)
    assert run(EmailTriageRows(cast(Scoped, scope)).save(GOOD, [build]))
    assert any("INSERT INTO agentzaaheen.audit_log" in sql for sql, _ in conn.calls)


def test_a_second_class_for_one_email_writes_nothing_more() -> None:
    conn = _Conn(value=None)
    called: list[object] = []

    def build(head: AuditRow | None) -> AuditRow:  # pragma: no cover  # must not be called
        called.append(head)
        raise AssertionError("audited a class that was not kept")

    assert not run(rows(conn).save(GOOD, [build]))
    assert called == []  # no audit for a class that was not kept
    sql, args = conn.calls[0]
    assert "ON CONFLICT" in sql
    expected = (
        GOOD.message_id,
        "L4",
        "money",
        ["severe.money"],
        "local-gemma",
        "triage.model_answered",
        0.9,
        AT,
    )
    assert args[3:] == expected
