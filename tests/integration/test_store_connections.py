"""Workspace connections against the real database (migration 0033, F21 slice 2, ADR-SEC-015 draft).

The walls keep a connection in its workspace and tenant; the database refuses a
status it does not know, settings that are too big or not an object, a probe or
read result that is not a short code, a second connection to the same
connector, and any change to a removed one; the app may never delete a row or
change whom it belongs to. Connect, rotate, disconnect and connect again keep
the facts each step promises; deleting a workspace for good removes its rows.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.store import (
    AllConnections,
    ConnectionRow,
    Connections,
    Database,
    StateChange,
    StoreError,
    StoreErrorCode,
    WorkspaceLifecycle,
)
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tools.dashboard_connector_changes import connections_in_use

TENANT = UUID("00000000-0000-4000-8000-0000000021a1")
OTHER_TENANT = UUID("00000000-0000-4000-8000-0000000021a2")
PROJECT = UUID("00000000-0000-4000-8000-0000000021b1")
OTHER_WORKSPACE = UUID("00000000-0000-4000-8000-0000000021b2")
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
LATER = NOW + timedelta(hours=1)
CHAIRMAN = "user:chairman"
MANAGER = "system:connector-manager"
CODES = ("probe.read_ok", "probe.write_refused")


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, PROJECT, OTHER_WORKSPACE))
    run(add_workspaces(test_db.app_url, OTHER_TENANT, PROJECT))


async def _connect(
    db: Database,
    connector: str = "stripe",
    *,
    tenant: UUID = TENANT,
    workspace: UUID = PROJECT,
    at: datetime = NOW,
    settings: dict[str, object] | None = None,
) -> str:
    return await Connections(db.scoped(tenant, workspace)).upsert(
        connector,
        settings={"account": "acct_1"} if settings is None else settings,
        probe_codes=CODES,
        probed_at=at,
        by=CHAIRMAN,
        at=at,
    )


_INSERT = (
    "INSERT INTO agentzaaheen.workspace_connectors (id, tenant_id, project_id, connector, status, settings,"
    " connected_by, connected_at, status_by, status_at, last_probe_at, last_probe_codes)"
    " VALUES ($1, $2, $3, $4, $5, $6::jsonb, 'user:chairman', $7, 'user:chairman', $7, $7, $8)"
)


async def _raw_insert(  # each column a test may break, named
    url: str,
    *,
    tenant: UUID = TENANT,
    workspace: UUID = PROJECT,
    scope_tenant: UUID = TENANT,
    scope_workspace: UUID = PROJECT,
    connector: str = "stripe",
    status: str = "live",
    settings: str = '{"account": "acct_1"}',
    codes: list[str] | None = None,
) -> None:
    conn = await connect_as(url, scope_tenant, scope_workspace)
    try:
        await conn.execute(
            _INSERT,
            uuid4(),
            tenant,
            workspace,
            connector,
            status,
            settings,
            NOW,
            list(CODES) if codes is None else codes,
        )
    finally:
        await conn.close()


async def _raw(url: str, statement: str, *args: object, workspace: UUID = PROJECT) -> str:
    conn = await connect_as(url, TENANT, workspace)
    try:
        return str(await conn.execute(statement, *args))
    finally:
        await conn.close()


# ---- connect, rotate, disconnect, connect again


def test_connect_then_rotate_keeps_the_first_connect(test_db: ScratchDb) -> None:
    async def body() -> tuple[str, str, ConnectionRow | None, ConnectionRow | None]:
        async with open_db(test_db.app_url) as db:
            first = await _connect(db)
            before = await Connections(db.scoped(TENANT, PROJECT)).get("stripe")
            repo = Connections(db.scoped(TENANT, PROJECT))
            assert await repo.record_read("stripe", "read.ok", at=NOW)
            second = await _connect(db, at=LATER, settings={"account": "acct_2"})
            return first, second, before, await repo.get("stripe")

    first, second, before, after = run(body())
    assert (first, second) == ("connected", "rotated")
    assert before is not None
    assert after is not None
    assert after.id == before.id  # the same connection
    assert after.status == "live"
    assert after.connected_at == NOW
    assert after.rotated_at == LATER
    assert after.settings == {"account": "acct_2"}
    assert after.last_probe_codes == CODES
    assert (after.last_read_at, after.last_read_code) == (NOW, "read.ok")  # reads stay through a rotation


def test_a_disconnected_connection_connects_again_as_new(test_db: ScratchDb) -> None:
    async def body() -> tuple[bool, str, ConnectionRow | None]:
        async with open_db(test_db.app_url) as db:
            repo = Connections(db.scoped(TENANT, PROJECT))
            await _connect(db)
            await repo.record_read("stripe", "read.ok", at=NOW)
            moved = await repo.set_status("stripe", "disconnected", by=CHAIRMAN, at=NOW)
            again = await _connect(db, at=LATER)
            return moved, again, await repo.get("stripe")

    moved, again, row = run(body())
    assert moved is True
    assert again == "connected"
    assert row is not None
    assert (row.status, row.connected_at, row.rotated_at) == ("live", LATER, None)
    assert (row.last_read_at, row.last_read_code) == (None, None)


def test_live_again_only_from_failing(test_db: ScratchDb) -> None:
    async def body() -> list[bool]:
        async with open_db(test_db.app_url) as db:
            repo = Connections(db.scoped(TENANT, PROJECT))
            await _connect(db)
            return [
                await repo.set_status("stripe", "live", by=MANAGER, at=NOW),  # already live
                await repo.set_status("stripe", "failing", by=MANAGER, at=NOW),
                await repo.set_status("stripe", "live", by=MANAGER, at=NOW),  # reads work again
                await repo.set_status("stripe", "refused_now_writes", by=MANAGER, at=NOW),
                await repo.set_status("stripe", "live", by=MANAGER, at=NOW),  # needs a new key and probes
                await repo.set_status("github", "failing", by=MANAGER, at=NOW),  # no such connection
            ]

    assert run(body()) == [False, True, True, True, False, False]


def test_probe_results_are_written_down(test_db: ScratchDb) -> None:
    async def body() -> ConnectionRow | None:
        async with open_db(test_db.app_url) as db:
            repo = Connections(db.scoped(TENANT, PROJECT))
            await _connect(db)
            assert await repo.record_probe("stripe", ["probe.write_allowed"], at=LATER)
            return await repo.get("stripe")

    row = run(body())
    assert row is not None
    assert (row.last_probe_at, row.last_probe_codes) == (LATER, ("probe.write_allowed",))


# ---- removed connections are kept


def test_a_removed_connection_is_kept_and_a_new_one_starts_beside_it(test_db: ScratchDb) -> None:
    async def body() -> tuple[ConnectionRow | None, list[str], list[str], bool, bool]:
        async with open_db(test_db.app_url) as db:
            repo = Connections(db.scoped(TENANT, PROJECT))
            await _connect(db)
            assert await repo.set_status("stripe", "removed", by=CHAIRMAN, at=NOW)
            gone = await repo.get("stripe")
            kept: list[str] = [r.status for r in await repo.list_for_workspace(include_removed=True)]
            assert await repo.list_for_workspace() == []
            assert await _connect(db, at=LATER) == "connected"
            both: list[str] = sorted(r.status for r in await repo.list_for_workspace(include_removed=True))
            probe = await repo.record_probe("github", ["probe.read_ok"], at=LATER)
            read = await repo.record_read("github", "read.ok", at=LATER)
            return gone, kept, both, probe, read

    gone, kept, both, probe, read = run(body())
    assert gone is None
    assert kept == ["removed"]
    assert both == ["live", "removed"]
    assert (probe, read) == (False, False)


def test_a_removed_connection_never_changes(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await Connections(db.scoped(TENANT, PROJECT)).set_status("stripe", "removed", by=CHAIRMAN, at=NOW)
        await _raw(test_db.app_url, "UPDATE agentzaaheen.workspace_connectors SET status = 'live'")

    with pytest.raises(asyncpg.CheckViolationError):
        run(body())


def test_only_one_connection_per_connector_that_is_not_removed(test_db: ScratchDb) -> None:
    run(_raw_insert(test_db.app_url))
    with pytest.raises(asyncpg.UniqueViolationError):
        run(_raw_insert(test_db.app_url, status="disconnected"))
    run(_raw_insert(test_db.app_url, status="removed"))  # history beside it is fine
    run(_raw_insert(test_db.app_url, connector="github"))


# ---- the walls


def test_another_workspace_and_another_tenant_see_nothing(test_db: ScratchDb) -> None:
    async def body() -> list[object]:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            next_door = Connections(db.scoped(TENANT, OTHER_WORKSPACE))
            stranger = Connections(db.scoped(OTHER_TENANT, PROJECT))
            return [
                await next_door.get("stripe"),
                await next_door.list_for_workspace(include_removed=True),
                await next_door.set_status("stripe", "removed", by=CHAIRMAN, at=NOW),
                await next_door.record_read("stripe", "read.ok", at=NOW),
                await stranger.get("stripe"),
                await stranger.list_for_workspace(include_removed=True),
                await stranger.record_probe("stripe", ["probe.read_ok"], at=NOW),
                await AllConnections(db.scoped(OTHER_TENANT)).list_live_all(),
                (await Connections(db.scoped(TENANT, PROJECT)).get("stripe")) is not None,
            ]

    assert run(body()) == [None, [], False, False, None, [], False, [], True]


@pytest.mark.parametrize(
    ("tenant", "workspace"),
    [(TENANT, OTHER_WORKSPACE), (OTHER_TENANT, PROJECT)],
    ids=["another-workspace", "another-tenant"],
)
def test_a_row_cannot_be_written_outside_the_scope(test_db: ScratchDb, tenant: UUID, workspace: UUID) -> None:
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        run(_raw_insert(test_db.app_url, tenant=tenant, workspace=workspace))


def test_a_query_with_no_filter_sees_only_its_own_workspace(test_db: ScratchDb) -> None:
    async def count(tenant: UUID, workspace: UUID) -> int:
        conn = await connect_as(test_db.app_url, tenant, workspace)
        try:
            return int(await conn.fetchval("SELECT count(*) FROM agentzaaheen.workspace_connectors"))
        finally:
            await conn.close()

    async def body() -> tuple[int, int, int]:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _connect(db, "github")
        return (
            await count(TENANT, PROJECT),
            await count(TENANT, OTHER_WORKSPACE),
            await count(OTHER_TENANT, PROJECT),
        )

    assert run(body()) == (2, 0, 0)


def test_the_workspaces_that_use_each_connector_are_read_for_this_tenant_only(test_db: ScratchDb) -> None:
    async def body() -> Mapping[str, frozenset[UUID]]:
        async with open_db(test_db.app_url) as db:

            async def database() -> Database:
                return db

            assert await connections_in_use(database, TENANT)() == {}
            await _connect(db)
            await _connect(db, "github")
            await Connections(db.scoped(TENANT, PROJECT)).set_status("github", "failing", by=MANAGER, at=NOW)
            await _connect(db, workspace=OTHER_WORKSPACE)
            await _connect(db, tenant=OTHER_TENANT)
            return await connections_in_use(database, TENANT)()

    assert run(body()) == {"stripe": {PROJECT, OTHER_WORKSPACE}, "github": {PROJECT}}


def test_live_connections_cover_every_active_workspace_of_this_tenant_only(test_db: ScratchDb) -> None:
    async def body() -> tuple[list[tuple[UUID, UUID, str]], list[tuple[UUID, UUID, str]]]:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _connect(db, "github")
            await Connections(db.scoped(TENANT, PROJECT)).set_status("github", "failing", by=MANAGER, at=NOW)
            await _connect(db, workspace=OTHER_WORKSPACE)
            await _connect(db, tenant=OTHER_TENANT)
            live = await AllConnections(db.scoped(TENANT)).list_live_all()
            to_read = await AllConnections(db.scoped(TENANT)).list_read_all()
        return (
            sorted((r.tenant_id, r.project_id, r.connector) for r in live),
            sorted((r.tenant_id, r.project_id, r.connector) for r in to_read),
        )

    live, to_read = run(body())
    assert live == sorted([(TENANT, PROJECT, "stripe"), (TENANT, OTHER_WORKSPACE, "stripe")])
    assert to_read == sorted([*live, (TENANT, PROJECT, "github")])  # a failing one is still tried


def test_an_archived_workspace_has_no_live_connections_and_erasing_removes_them(test_db: ScratchDb) -> None:
    def change(n: int) -> StateChange:
        return StateChange(by=CHAIRMAN, at=NOW + timedelta(minutes=n), step_up_at=NOW + timedelta(minutes=n))

    async def remaining() -> int:
        conn = await asyncpg.connect(test_db.admin_url)
        try:
            return int(
                await conn.fetchval(
                    "SELECT count(*) FROM agentzaaheen.workspace_connectors WHERE project_id = $1",
                    OTHER_WORKSPACE,
                )
            )
        finally:
            await conn.close()

    async def body() -> tuple[list[UUID], int, int]:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _connect(db, workspace=OTHER_WORKSPACE)
            life = WorkspaceLifecycle(db.scoped(TENANT, OTHER_WORKSPACE))
            assert await life.archive(change(1)) is not None
            live = [r.project_id for r in await AllConnections(db.scoped(TENANT)).list_live_all()]
            kept = await remaining()
            await life.erase(change(2))
            return live, kept, await remaining()

    live, kept, after = run(body())
    assert live == [PROJECT]
    assert (kept, after) == (1, 0)


def test_archiving_disconnects_every_connection_in_the_same_transaction(test_db: ScratchDb) -> None:
    """Archiving deletes the keys, so each connection that held one says disconnected (F21 slice 4)."""
    at = NOW + timedelta(minutes=5)

    async def statuses() -> list[tuple[str, str, str, datetime]]:
        conn = await asyncpg.connect(test_db.admin_url)
        try:
            rows = await conn.fetch(
                "SELECT connector, status, status_by, status_at FROM agentzaaheen.workspace_connectors"
                " WHERE project_id = $1 ORDER BY connector, created_at",
                OTHER_WORKSPACE,
            )
            return [(r["connector"], r["status"], r["status_by"], r["status_at"]) for r in rows]
        finally:
            await conn.close()

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db, "stripe", workspace=OTHER_WORKSPACE)
            await _connect(db, "paddle", workspace=OTHER_WORKSPACE)
            await _connect(db, "github", workspace=OTHER_WORKSPACE)
            await _connect(db, "supabase", workspace=OTHER_WORKSPACE)
            repo = Connections(db.scoped(TENANT, OTHER_WORKSPACE))
            assert await repo.set_status("paddle", "failing", by=MANAGER, at=NOW)
            assert await repo.set_status("github", "removed", by=CHAIRMAN, at=NOW)
            assert await repo.set_status("supabase", "disconnected", by=CHAIRMAN, at=NOW)
            await _connect(db, "stripe")  # another workspace: left alone
            gone = await WorkspaceLifecycle(db.scoped(TENANT, OTHER_WORKSPACE)).archive(
                StateChange(by=CHAIRMAN, at=at, step_up_at=at)
            )
            assert gone is not None
            assert gone.connections_disconnected == 2
            mine = await Connections(db.scoped(TENANT, PROJECT)).get("stripe")
            assert mine is not None
            assert mine.status == "live"

        assert await statuses() == [
            ("github", "removed", CHAIRMAN, NOW),
            ("paddle", "disconnected", CHAIRMAN, at),
            ("stripe", "disconnected", CHAIRMAN, at),
            ("supabase", "disconnected", CHAIRMAN, NOW),
        ]

    run(body())


def test_a_workspace_that_is_not_active_is_not_archived_and_its_connections_stay(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db, workspace=OTHER_WORKSPACE)
            life = WorkspaceLifecycle(db.scoped(TENANT, OTHER_WORKSPACE))
            assert await life.archive(StateChange(by=CHAIRMAN, at=LATER, step_up_at=LATER)) is not None
            assert await life.archive(StateChange(by=CHAIRMAN, at=LATER, step_up_at=LATER)) is None
            later_still = LATER + timedelta(minutes=5)  # each move needs a fresh step-up (m0008)
            restored = await life.restore(StateChange(by=CHAIRMAN, at=later_still, step_up_at=later_still))
            assert restored
            row = await Connections(db.scoped(TENANT, OTHER_WORKSPACE)).get("stripe")
            assert row is not None
            assert row.status == "disconnected"  # brought back with no keys: Connect again

    run(body())


# ---- the database's rules


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "deleted"},
        {"status": "LIVE"},
        {"settings": '"just text"'},
        {"settings": '["a"]'},
        {"settings": '{"blob": "' + "x" * 4100 + '"}'},
        {"codes": []},
        {"codes": ["Forbidden: this key can write"]},
        {"codes": ["probe.ok"] * 9},
        {"connector": "Stripe"},
    ],
    ids=[
        "unknown-status",
        "upper-case-status",
        "settings-not-object",
        "settings-array",
        "settings-too-big",
        "no-probe-codes",
        "vendor-words",
        "too-many-codes",
        "bad-connector",
    ],
)
def test_the_database_refuses_a_bad_row(test_db: ScratchDb, changes: dict[str, object]) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        run(_raw_insert(test_db.app_url, **changes))  # type: ignore[arg-type]


def test_a_read_is_written_with_its_result_or_not_at_all(test_db: ScratchDb) -> None:
    run(_raw_insert(test_db.app_url))
    with pytest.raises(asyncpg.CheckViolationError):
        run(_raw(test_db.app_url, "UPDATE agentzaaheen.workspace_connectors SET last_read_at = now()"))


def test_the_store_says_rejected_for_settings_the_database_refuses(test_db: ScratchDb) -> None:
    """Settings the code lets through are still refused by the database, as a store error."""

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            async with db.scoped(TENANT, PROJECT).connection() as conn:
                await conn.execute(
                    "UPDATE agentzaaheen.workspace_connectors SET settings = $1", {"blob": "x" * 4100}
                )

    with pytest.raises(StoreError) as caught:
        run(body())
    assert caught.value.code is StoreErrorCode.REJECTED


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM agentzaaheen.workspace_connectors",
        "UPDATE agentzaaheen.workspace_connectors SET connector = 'github'",
        "UPDATE agentzaaheen.workspace_connectors SET tenant_id = tenant_id",
        "UPDATE agentzaaheen.workspace_connectors SET project_id = project_id",
        "UPDATE agentzaaheen.workspace_connectors SET created_at = now()",
        "TRUNCATE agentzaaheen.workspace_connectors",
    ],
)
def test_the_app_may_not_delete_a_connection_or_change_whose_it_is(
    test_db: ScratchDb, statement: str
) -> None:
    run(_raw_insert(test_db.app_url))
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        run(_raw(test_db.app_url, statement))


def test_the_table_has_no_place_for_a_key(test_db: ScratchDb) -> None:
    async def body() -> set[str]:
        conn = await asyncpg.connect(test_db.admin_url)
        try:
            rows = await conn.fetch(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_schema = 'agentzaaheen' AND table_name = 'workspace_connectors'"
            )
            return {row["column_name"] for row in rows}
        finally:
            await conn.close()

    assert run(body()) == {
        "id", "tenant_id", "project_id", "connector", "status", "settings", "connected_by", "connected_at",
        "rotated_at", "status_by", "status_at", "last_probe_at", "last_probe_codes", "last_read_at",
        "last_read_code", "created_at", "updated_at",
    }  # fmt: skip
