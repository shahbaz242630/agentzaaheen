"""A folder's "Your model host (private)" approval names its host, on a real database (ADR-046 slice 4, 0045).

- Setting a folder to Our server records the chat's private host at that moment (its id and address
  hash); any other setting clears it; approving again records the host of the new moment.
- The database keeps its own rules: both columns or neither, only on an Our server folder, and only a
  host the tenant has.
- The one-time backfill links folders approved before this slice to the tenant's imported host, and
  nothing else, so nothing pauses on upgrade.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.policy import Ledger, import_model_host
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.folders import FolderControl, FolderVerdict, pick_purpose, setting_purpose
from agentzaaheen.core.policy.model_trust import url_hash
from agentzaaheen.core.store import Database, HostTie, LocalFolders, ModelHostRow, ModelHostRows
from agentzaaheen.core.store.folders import FolderSettingName
from agentzaaheen.core.store.migrations import m0045_folder_host_tie
from tests.fixtures.principals import OWNER
from tests.integration.conftest import ScratchDb, connect_as, open_db, run
from tests.integration.test_folders import EVA_ROW, Hello
from tests.integration.test_runner import EVA, NOW, TENANT, Clock
from tests.integration.test_runner import _workspaces as _workspaces  # noqa: PLC0414  # the same projects

OUR_SERVER = "https://llm.agentzaaheen.com"


async def _imported(db: Database) -> ModelHostRow:
    await import_model_host(db, TENANT, OUR_SERVER, private=True, search=True, now=NOW)
    (row,) = await ModelHostRows(db.scoped(TENANT)).hosts()
    return row


async def _another_host(db: Database) -> ModelHostRow:
    """A second host someone added (not the import): a new id, its own address."""
    row = ModelHostRow(
        host_id=uuid4(),
        label="office-gpu",
        kind="openai_compatible",
        base_url="https://gpu.example.com",
        upstream_model="qwen3:8b",
        uses=frozenset({"chat"}),
        trust="private",
        auth="none",
        changed_by=OWNER.actor,
        changed_at=NOW,
        created_at=NOW,
        verdict="model_host.passed",
        tested_at=NOW,
        step_up_at=NOW,
    )
    draft = AuditDraft(
        at=NOW,
        actor=OWNER.actor,
        action="model_host.added",
        outcome=AuditOutcome.ALLOW,
        reason_code="model_hosts.done",
        correlation_id=uuid4(),
    )
    assert await ModelHostRows(db.scoped(TENANT)).add(row, Ledger(db, TENANT).chained(draft))
    return row


def with_db[T](test_db: ScratchDb, use: Callable[[Database], Awaitable[T]]) -> T:
    async def body() -> T:
        async with open_db(test_db.app_url) as db:
            return await use(db)

    return run(body())


def test_our_server_records_the_private_host_of_that_moment_and_other_settings_clear_it(
    test_db: ScratchDb,
) -> None:
    async def use(db: Database) -> None:
        ours = await _imported(db)
        other = await _another_host(db)
        now_tie: list[HostTie | None] = [HostTie(ours.host_id, url_hash(ours.base_url))]

        async def private_host() -> HostTie | None:
            return now_tie[0]

        hello = Hello()
        control = FolderControl(db, TENANT, hello, Clock(), private_host=private_host)
        path = "C:\\Work\\Acme"
        signed = {"signs": pick_purpose(EVA_ROW, path, "our_server")}
        verdict, row = await control.pick(EVA_ROW, path, "our_server", signed, principal=OWNER)
        assert verdict is FolderVerdict.DONE
        assert row is not None
        assert row.tie == HostTie(ours.host_id, url_hash(OUR_SERVER))
        local = {"signs": setting_purpose(row.id, "local_only")}
        assert await control.set_setting(EVA_ROW, row.id, "local_only", local, principal=OWNER) is (
            FolderVerdict.DONE
        )
        cleared = await control.folder(EVA_ROW, row.id)
        assert cleared is not None
        assert cleared.tie is None
        now_tie[0] = HostTie(other.host_id, url_hash(other.base_url))  # the owner moved the chat's host
        again = {"signs": setting_purpose(row.id, "our_server")}
        assert await control.set_setting(EVA_ROW, row.id, "our_server", again, principal=OWNER) is (
            FolderVerdict.DONE
        )
        moved = await control.folder(EVA_ROW, row.id)
        assert moved is not None
        assert moved.tie == HostTie(other.host_id, url_hash("https://gpu.example.com"))
        now_tie[0] = None  # no private host right now: approved, but paused until there is one
        assert await control.set_setting(EVA_ROW, row.id, "our_server", again, principal=OWNER) is (
            FolderVerdict.DONE
        )
        paused = await control.folder(EVA_ROW, row.id)
        assert paused is not None
        assert paused.tie is None

    with_db(test_db, use)


_TIE_ON_LOCAL_ONLY = (
    "UPDATE agentzaaheen.local_folders SET approved_host = $2, approved_host_hash = $3,"
    " setting = 'local_only' WHERE id = $1"
)
_HALF_A_TIE = (
    "UPDATE agentzaaheen.local_folders SET approved_host = $2, approved_host_hash = NULL,"
    " setting = 'our_server' WHERE id = $1 AND $3::text IS NOT NULL"
)
_NOT_A_HASH = (
    "UPDATE agentzaaheen.local_folders SET approved_host = $2, approved_host_hash = 'not-a-hash',"
    " setting = 'our_server' WHERE id = $1 AND $3::text IS NOT NULL"
)
_TIE = "UPDATE agentzaaheen.local_folders SET approved_host = $2, approved_host_hash = $3 WHERE id = $1"


async def _set(url: str, sql: str, folder_id: UUID, host_id: UUID, digest: str) -> None:
    conn = await connect_as(url, TENANT, EVA)
    try:
        await conn.execute(sql, folder_id, host_id, digest)
    finally:
        await conn.close()


@pytest.mark.parametrize("sql", [_TIE_ON_LOCAL_ONLY, _HALF_A_TIE, _NOT_A_HASH])
def test_the_database_keeps_the_tie_to_an_our_server_folder(test_db: ScratchDb, sql: str) -> None:
    async def make(db: Database) -> tuple[UUID, UUID]:
        ours = await _imported(db)
        folder_id = uuid4()
        rows = LocalFolders(db.scoped(TENANT, EVA))
        assert await rows.add(folder_id, short_id=folder_id.hex[:8], path="C:\\x", setting="local_only",
                              at=NOW, signed_at=NOW)  # fmt: skip
        return folder_id, ours.host_id

    folder_id, host_id = with_db(test_db, make)
    with pytest.raises(asyncpg.CheckViolationError):
        run(_set(test_db.app_url, sql, folder_id, host_id, url_hash(OUR_SERVER)))


def test_a_folder_can_only_name_a_host_of_its_own_tenant(test_db: ScratchDb) -> None:
    async def make(db: Database) -> UUID:
        folder_id = uuid4()
        rows = LocalFolders(db.scoped(TENANT, EVA))
        assert await rows.add(folder_id, short_id=folder_id.hex[:8], path="C:\\y", setting="our_server",
                              at=NOW, signed_at=NOW)  # fmt: skip
        return folder_id

    folder_id = with_db(test_db, make)
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        run(_set(test_db.app_url, _TIE, folder_id, uuid4(), "a" * 64))


def test_the_backfill_links_earlier_approvals_to_the_imported_host_and_nothing_else(
    test_db: ScratchDb,
) -> None:
    async def make(db: Database) -> tuple[UUID, UUID, UUID]:
        ours = await _imported(db)
        rows = LocalFolders(db.scoped(TENANT, EVA))
        before, local = uuid4(), uuid4()
        made: tuple[tuple[UUID, FolderSettingName], ...] = ((before, "our_server"), (local, "local_only"))
        for folder_id, setting in made:
            assert await rows.add(folder_id, short_id=folder_id.hex[:8], path=f"C:\\{folder_id}",
                                  setting=setting, at=NOW, signed_at=NOW)  # fmt: skip
        return ours.host_id, before, local

    host_id, before, local = with_db(test_db, make)

    async def backfill() -> None:
        conn = await asyncpg.connect(test_db.owner_url)
        try:
            await conn.execute(m0045_folder_host_tie.BACKFILL)
        finally:
            await conn.close()

    run(backfill())

    async def read(db: Database) -> tuple[HostTie | None, HostTie | None]:
        rows = LocalFolders(db.scoped(TENANT, EVA))
        first, second = await rows.get(before), await rows.get(local)
        assert first is not None
        assert second is not None
        return first.tie, second.tie

    assert with_db(test_db, read) == (HostTie(host_id, url_hash(OUR_SERVER)), None)
    run(backfill())  # once more: nothing changes, and the walls are back up
    assert with_db(test_db, read) == (HostTie(host_id, url_hash(OUR_SERVER)), None)


def test_the_backfill_never_links_to_a_host_someone_added(test_db: ScratchDb) -> None:
    async def make(db: Database) -> UUID:
        await _another_host(db)
        folder_id = uuid4()
        rows = LocalFolders(db.scoped(TENANT, EVA))
        assert await rows.add(folder_id, short_id=folder_id.hex[:8], path="C:\\z", setting="our_server",
                              at=NOW, signed_at=NOW)  # fmt: skip
        return folder_id

    folder_id = with_db(test_db, make)

    async def backfill() -> None:
        conn = await asyncpg.connect(test_db.owner_url)
        try:
            await conn.execute(m0045_folder_host_tie.BACKFILL)
        finally:
            await conn.close()

    run(backfill())

    async def read(db: Database) -> HostTie | None:
        found = await LocalFolders(db.scoped(TENANT, EVA)).get(folder_id)
        assert found is not None
        return found.tie

    assert with_db(test_db, read) is None  # stays paused until someone approves it again
