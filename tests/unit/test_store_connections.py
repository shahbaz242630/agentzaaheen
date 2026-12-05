"""The connections repository without a database (F21 slice 2): checks, parameters, results.

A stand-in pool records every statement, so these show what reaches the
database (and that a refused value never does). The database's own rules are
held by ``tests/integration/test_store_connections.py``.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.store import (
    AllConnections,
    AuditRow,
    ConnectionRow,
    Connections,
    Database,
    SealedRow,
    SlotKey,
    StoreError,
    StoreErrorCode,
)
from agentzaaheen.core.store import connections as module
from agentzaaheen.core.store.migrations import m0033_workspace_connectors as m0033

TENANT = UUID("00000000-0000-4000-8000-0000000000a1")
WORKSPACE = UUID("00000000-0000-4000-8000-0000000000b1")
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
CHAIRMAN = "user:chairman"

type Answer = Callable[[str, tuple[object, ...]], object]


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


class _Borrowed:
    def __init__(self, value: object) -> None:
        self._value = value

    async def __aenter__(self) -> object:
        return self._value

    async def __aexit__(self, *_exc: object) -> None:
        return None


class _Conn:
    """Records each statement and its values; answers with ``answer``."""

    def __init__(self, calls: list[tuple[str, tuple[object, ...]]], answer: Answer) -> None:
        self._calls, self._answer = calls, answer

    def transaction(self) -> _Borrowed:
        return _Borrowed(None)

    async def _record(self, sql: str, args: tuple[object, ...]) -> object:
        self._calls.append((sql, args))
        return self._answer(sql, args)

    async def execute(self, sql: str, *args: object) -> object:
        return await self._record(sql, args)

    async def fetchval(self, sql: str, *args: object) -> object:
        return await self._record(sql, args)

    async def fetchrow(self, sql: str, *args: object) -> object:
        return await self._record(sql, args)

    async def fetch(self, sql: str, *args: object) -> object:
        return await self._record(sql, args)


class _Pool:
    def __init__(self, answer: Answer) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self._answer = answer

    def acquire(self) -> _Borrowed:
        return _Borrowed(_Conn(self.calls, self._answer))

    def queries(self) -> list[tuple[str, tuple[object, ...]]]:
        """Every statement but the one naming the scope."""
        return [(sql, args) for sql, args in self.calls if "set_config" not in sql]


def _db(answer: Answer = lambda _sql, _args: None) -> tuple[Database, _Pool]:
    pool = _Pool(answer)
    return Database(pool), pool  # type: ignore[arg-type]  # a stand-in pool: no database needed


def _record(**changes: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "id": uuid4(),
        "tenant_id": TENANT,
        "project_id": WORKSPACE,
        "connector": "stripe",
        "status": "live",
        "settings": {"account": "acct_1"},
        "connected_by": CHAIRMAN,
        "connected_at": NOW,
        "rotated_at": None,
        "status_by": CHAIRMAN,
        "status_at": NOW,
        "last_probe_at": NOW,
        "last_probe_codes": ["probe.read_ok", "probe.write_refused"],
        "last_read_at": None,
        "last_read_code": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    fields.update(changes)
    return fields


async def _connect(repo: Connections, **changes: Any) -> str:
    values: dict[str, Any] = {
        "settings": {"account": "acct_1"},
        "probe_codes": ["probe.read_ok", "probe.write_refused"],
        "probed_at": NOW,
        "by": CHAIRMAN,
        "at": NOW,
    }
    values.update(changes)
    connector = values.pop("connector", "stripe")
    return await repo.upsert(connector, **values)


# ---- the handle


def test_a_handle_without_a_workspace_is_refused() -> None:
    db, _ = _db()
    with pytest.raises(StoreError) as caught:
        Connections(db.scoped(TENANT))
    assert caught.value.code is StoreErrorCode.DENIED


def test_every_query_names_the_handles_tenant_and_workspace() -> None:
    db, pool = _db()
    repo = Connections(db.scoped(TENANT, WORKSPACE))
    run(_connect(repo))
    run(repo.set_status("stripe", "failing", by="system:connector-manager", at=NOW))
    run(repo.record_probe("stripe", ["probe.read_ok"], at=NOW))
    run(repo.record_read("stripe", "read.ok", at=NOW))
    run(repo.get("stripe"))
    list_db, list_pool = _db(lambda _sql, _args: [])  # a list reads rows, so it is answered with none
    run(Connections(list_db.scoped(TENANT, WORKSPACE)).list_for_workspace())
    queries = [*pool.queries(), *list_pool.queries()]
    assert len(queries) == 6
    for _sql, args in queries:
        assert args[:2] == (TENANT, WORKSPACE)


# ---- connect and rotate


def test_a_new_connection_says_connected_and_sends_each_fact_in_place() -> None:
    db, pool = _db(lambda _sql, _args: False)
    outcome = run(_connect(Connections(db.scoped(TENANT, WORKSPACE))))
    assert outcome == "connected"
    [(sql, args)] = pool.queries()
    assert "INSERT INTO agentzaaheen.workspace_connectors" in sql
    assert "WHERE status <> 'removed' DO UPDATE" in sql
    assert args[0:2] == (TENANT, WORKSPACE)
    assert isinstance(args[2], UUID)  # a fresh id, used only if no connection is there
    assert args[3:] == (
        "stripe",
        {"account": "acct_1"},
        CHAIRMAN,
        NOW,
        NOW,
        ["probe.read_ok", "probe.write_refused"],
    )


def test_a_new_key_on_a_connection_says_rotated() -> None:
    db, _ = _db(lambda _sql, _args: True)
    assert run(_connect(Connections(db.scoped(TENANT, WORKSPACE)))) == "rotated"


def test_rotation_keeps_the_first_connect_and_a_disconnected_one_starts_again() -> None:
    sql = module._UPSERT
    assert (
        "connected_at = CASE WHEN c.status = 'disconnected' THEN EXCLUDED.connected_at ELSE c.connected_at"
        in sql
    )
    assert "rotated_at = CASE WHEN c.status = 'disconnected' THEN NULL ELSE EXCLUDED.connected_at" in sql
    assert "status = 'live'" in sql


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"connector": "Stripe"}, ValueError),
        ({"connector": "stripe; drop"}, ValueError),
        ({"connector": ""}, ValueError),
        ({"settings": {"blob": "x" * 5000}}, ValueError),
        ({"settings": {"n": float("nan")}}, ValueError),
        ({"settings": {"when": NOW}}, ValueError),
        ({"settings": {1: "a"}}, TypeError),
        ({"settings": ["a"]}, TypeError),
        ({"probe_codes": []}, ValueError),
        ({"probe_codes": ["probe.ok"] * 9}, ValueError),
        ({"probe_codes": "probe.read_ok"}, TypeError),
        ({"probe_codes": ["HTTP 403 Forbidden"]}, ValueError),
        ({"probe_codes": ["a" * 65]}, ValueError),
        ({"by": "chairman"}, ValueError),
        ({"by": "user:"}, ValueError),
    ],
)
def test_a_bad_value_is_refused_before_any_query(changes: dict[str, Any], error: type[Exception]) -> None:
    db, pool = _db()
    with pytest.raises(error):
        run(_connect(Connections(db.scoped(TENANT, WORKSPACE)), **changes))
    assert pool.queries() == []


@pytest.mark.parametrize("field", ["at", "probed_at"])
def test_a_time_without_a_zone_is_refused(field: str) -> None:
    db, pool = _db()
    with pytest.raises(StoreError) as caught:
        run(_connect(Connections(db.scoped(TENANT, WORKSPACE)), **{field: NOW.replace(tzinfo=None)}))
    assert caught.value.code is StoreErrorCode.NAIVE_TIME
    assert pool.queries() == []


def test_settings_just_under_the_cap_pass_and_are_measured_as_the_database_prints_them() -> None:
    fits = {"k": "x" * (module.MAX_SETTINGS_BYTES - len('{"k": ""}'))}
    assert module.check_settings(fits) == fits
    with pytest.raises(ValueError, match="at most"):
        module.check_settings({"k": "x" * (module.MAX_SETTINGS_BYTES - len('{"k": ""}') + 1)})
    with pytest.raises(ValueError, match="at most"):  # four bytes a character, not one
        module.check_settings({"k": "\U0001f600" * 1100})


# ---- status, probes, reads


def test_status_changes_say_whether_anything_changed() -> None:
    db, pool = _db(lambda _sql, _args: None)
    repo = Connections(db.scoped(TENANT, WORKSPACE))
    assert run(repo.set_status("stripe", "disconnected", by=CHAIRMAN, at=NOW)) is False
    changed_db, _ = _db(lambda _sql, _args: uuid4())
    assert run(
        Connections(changed_db.scoped(TENANT, WORKSPACE)).set_status("stripe", "removed", by=CHAIRMAN, at=NOW)
    )
    [(sql, args)] = pool.queries()
    assert args[2:] == ("stripe", "disconnected", CHAIRMAN, NOW)
    assert "status <> 'removed'" in sql  # a removed connection never changes
    assert "($4 <> 'live' OR status = 'failing')" in sql  # live again only from failing


@pytest.mark.parametrize("status", ["Live", "deleted", "", "connected"])
def test_an_unknown_status_is_refused(status: str) -> None:
    db, pool = _db()
    with pytest.raises(ValueError, match="status"):
        run(Connections(db.scoped(TENANT, WORKSPACE)).set_status("stripe", status, by=CHAIRMAN, at=NOW))
    assert pool.queries() == []


def test_probe_and_read_results_are_codes_only() -> None:
    db, pool = _db(lambda _sql, _args: uuid4())
    repo = Connections(db.scoped(TENANT, WORKSPACE))
    assert run(repo.record_probe("stripe", ("probe.read_ok", "probe.write_refused"), at=NOW))
    assert run(repo.record_read("stripe", "read.ok", at=NOW))
    probe, read = pool.queries()
    assert probe[1][2:] == ("stripe", NOW, ["probe.read_ok", "probe.write_refused"])
    assert read[1][2:] == ("stripe", NOW, "read.ok")
    with pytest.raises(ValueError, match="reason code"):
        run(repo.record_read("stripe", "Invalid API Key provided: rk_live_123", at=NOW))
    with pytest.raises(StoreError):
        run(repo.record_read("stripe", "read.ok", at=NOW.replace(tzinfo=None)))


def test_a_probe_or_read_on_no_connection_says_so() -> None:
    db, _ = _db(lambda _sql, _args: None)
    repo = Connections(db.scoped(TENANT, WORKSPACE))
    assert run(repo.record_probe("stripe", ["probe.read_ok"], at=NOW)) is False
    assert run(repo.record_read("stripe", "read.ok", at=NOW)) is False


# ---- reading


def test_get_gives_a_typed_row_or_none() -> None:
    record = _record()
    db, pool = _db(lambda _sql, _args: record)
    row = run(Connections(db.scoped(TENANT, WORKSPACE)).get("stripe"))
    assert isinstance(row, ConnectionRow)
    assert row.last_probe_codes == ("probe.read_ok", "probe.write_refused")
    assert row.settings == {"account": "acct_1"}
    [(sql, args)] = pool.queries()
    assert "status <> 'removed'" in sql
    assert args == (TENANT, WORKSPACE, "stripe")
    none_db, _ = _db(lambda _sql, _args: None)
    assert run(Connections(none_db.scoped(TENANT, WORKSPACE)).get("stripe")) is None


def test_the_workspace_list_hides_removed_ones_unless_asked() -> None:
    db, pool = _db(lambda _sql, _args: [_record(), _record(connector="github", status="removed")])
    repo = Connections(db.scoped(TENANT, WORKSPACE))
    rows = run(repo.list_for_workspace())
    run(repo.list_for_workspace(include_removed=True))
    assert [r.connector for r in rows] == ["stripe", "github"]
    assert [args[2] for _sql, args in pool.queries()] == [False, True]


def test_live_connections_are_listed_one_active_workspace_at_a_time_in_id_order() -> None:
    later, earlier = (
        UUID("00000000-0000-4000-8000-0000000000c2"),
        UUID("00000000-0000-4000-8000-0000000000c1"),
    )

    def answer(sql: str, args: tuple[object, ...]) -> object:
        if "FROM agentzaaheen.workspaces" in sql:
            assert args == (TENANT, "active")  # archived workspaces have no keys left
            return [
                {"workspace_id": later, "slug": "later", "name": "Later"},
                {"workspace_id": earlier, "slug": "earlier", "name": "Earlier"},
            ]
        return [_record(project_id=args[1])]

    db, pool = _db(answer)
    rows = run(AllConnections(db.scoped(TENANT)).list_live_all())
    assert [r.project_id for r in rows] == [earlier, later]
    reads = [(sql, args) for sql, args in pool.queries() if "workspace_connectors" in sql]
    assert [args for _sql, args in reads] == [(TENANT, earlier), (TENANT, later)]
    assert all("status = 'live'" in sql for sql, _ in reads)
    scopes = [args for sql, args in pool.calls if "set_config" in sql]
    assert (str(TENANT), str(earlier)) in scopes
    assert (str(TENANT), str(later)) in scopes


# ---- the key, the connection and the audit entry together (F21 slice 4)


def _sealed(connector: str = "stripe", workspace: UUID = WORKSPACE) -> SealedRow:
    slot = SlotKey(TENANT, workspace, connector, "api_key", "production")
    return SealedRow(slot, 1, "test-key", b"w" * 60, b"c" * 40, NOW, "read_only")


def _audit(head: AuditRow | None) -> AuditRow:
    assert head is None
    return AuditRow(TENANT, 1, NOW, CHAIRMAN, "connections.connect", "allow", "connections.done", uuid4(),
                    WORKSPACE, "connector:stripe", {}, "0" * 64, "1" * 64)  # fmt: skip


def test_the_sealed_key_connection_and_audit_entry_go_in_one_transaction_in_order() -> None:
    db, pool = _db(lambda sql, _args: False if "workspace_connectors" in sql else None)
    done = run(
        Connections(db.scoped(TENANT, WORKSPACE)).connect_sealed(
            "stripe", key=_sealed(), settings={"account": "acct_1"}, probe_codes=["probe.read.passed"],
            probed_at=NOW, by=CHAIRMAN, at=NOW, audit=_audit,
        )
    )  # fmt: skip
    assert done == "connected"
    tables = [
        next(t for t in ("sealed_secrets", "workspace_connectors", "advisory", "audit_log") if t in sql)
        for sql, _ in pool.queries()
    ]
    assert tables == ["sealed_secrets", "workspace_connectors", "advisory", "audit_log", "audit_log"]
    assert sum("set_config" in sql for sql, _ in pool.calls) == 1  # one scoped transaction


@pytest.mark.parametrize(
    "key", [_sealed(connector="paddle"), _sealed(workspace=UUID("00000000-0000-4000-8000-0000000000b2"))]
)
def test_a_key_for_another_slot_is_refused_before_any_query(key: SealedRow) -> None:
    db, pool = _db()
    repo = Connections(db.scoped(TENANT, WORKSPACE))
    with pytest.raises(StoreError) as caught:
        run(repo.connect_sealed("stripe", key=key, settings={}, probe_codes=["probe.read.passed"],
                                probed_at=NOW, by=CHAIRMAN, at=NOW, audit=_audit))  # fmt: skip
    assert caught.value.code is StoreErrorCode.DENIED
    with pytest.raises(StoreError):
        run(repo.take_away("stripe", "removed", slot=key.slot, by=CHAIRMAN, at=NOW, audit=_audit))
    assert pool.calls == []


def test_taking_away_deletes_the_key_and_audits_only_when_the_status_moved() -> None:
    moved = uuid4()
    db, pool = _db(lambda sql, _args: moved if "SET status" in sql else None)
    repo = Connections(db.scoped(TENANT, WORKSPACE))
    assert run(
        repo.take_away("stripe", "disconnected", slot=_sealed().slot, by=CHAIRMAN, at=NOW, audit=_audit)
    )
    sqls = [sql for sql, _ in pool.queries()]
    assert "SET status" in sqls[0]
    assert "DELETE FROM agentzaaheen.sealed_secrets" in sqls[1]
    assert "audit_log" in sqls[-1]
    db, pool = _db(lambda _sql, _args: None)
    repo = Connections(db.scoped(TENANT, WORKSPACE))
    assert not run(
        repo.take_away("stripe", "removed", slot=_sealed().slot, by=CHAIRMAN, at=NOW, audit=_audit)
    )
    assert [sql for sql, _ in pool.queries() if "sealed_secrets" in sql or "audit_log" in sql] == []


# ---- the code and the migration agree


def test_the_statuses_are_the_ones_the_database_allows() -> None:
    found = re.search(r"status IN \(([^)]*)\)", m0033.SQL)
    assert found is not None
    assert {s.strip().strip("'") for s in found.group(1).split(",")} == module.STATUSES


def test_the_settings_cap_is_the_one_the_database_holds() -> None:
    assert f"octet_length(settings::text) <= {module.MAX_SETTINGS_BYTES}" in m0033.SQL


def test_the_key_never_has_a_column() -> None:
    table = m0033.SQL.split("CREATE TABLE agentzaaheen.workspace_connectors", 1)[1].split(");", 1)[0]
    for word in ("key", "secret", "token", "ciphertext", "password"):
        assert not re.search(rf"^\s+\w*{word}\w*\s", table, re.MULTILINE | re.IGNORECASE)
