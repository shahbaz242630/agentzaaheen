"""The importer's own model hosts follow the start-up settings, on a real database (ADR-047 slice 5d).

Our server's first start wrote ``local-gemma``, ``local-meaning`` (both with our model's key) and
``local-search`` on ``127.0.0.1``. Inside the bundle the same model servers are
``host.docker.internal``: the next start replaces each by a copy there (a new id, its jobs moved over,
the same trust and key, its last test cleared), one audit entry each by ``system:model-import``, and the
chain still checks. The same settings again write nothing; a host the owner added, a job the owner
moved, and a move that would change the key are left as they are.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.policy import JobAddress, Ledger, import_model_host, repoint_model_hosts
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.model_hosts import IMPORTER, KEY_REF, REPOINTED
from agentzaaheen.core.store import Database, HostFindings, ModelHostRow, ModelHostRows
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run

TENANT = UUID("00000000-0000-4000-8000-0000000000e1")
NOW = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
FIRST = NOW - timedelta(days=30)
CHAT = "http://127.0.0.1:8766"
MEANING = "http://127.0.0.1:8767"
SEARXNG = "http://127.0.0.1:8768"
DOCKER = "http://host.docker.internal"


@pytest.fixture(autouse=True)
def _tenant(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT))


def within[T](test_db: ScratchDb, use: Callable[[Database], Awaitable[T]]) -> T:
    async def body() -> T:
        async with open_db(test_db.app_url) as db:
            return await use(db)

    return run(body())


def _start(  # what one start hands the importer, then the repoint
    test_db: ScratchDb, chat: str, meaning: str, search: str, *, at: datetime, key: bool = True
) -> tuple[bool, tuple[str, ...]]:
    async def use(db: Database) -> tuple[bool, tuple[str, ...]]:
        flags = {
            "private": True,
            "search": False,
            "now": at,
            "embed": JobAddress(meaning, private=True),
            "searcher": JobAddress(search, private=True),
            "local_key": key,
        }
        if await import_model_host(db, TENANT, chat, **flags):  # type: ignore[arg-type]
            return True, ()
        return False, await repoint_model_hosts(db, TENANT, chat, **flags)  # type: ignore[arg-type]

    return within(test_db, use)


def _first(test_db: ScratchDb) -> None:
    assert _start(test_db, CHAT, MEANING, SEARXNG, at=FIRST) == (True, ())


def _bundle(test_db: ScratchDb, *, at: datetime = NOW, key: bool = True) -> tuple[str, ...]:
    written, moved = _start(test_db, f"{DOCKER}:8766", f"{DOCKER}:8767", f"{DOCKER}:8768", at=at, key=key)
    assert not written
    return moved


def _rows(test_db: ScratchDb) -> list[ModelHostRow]:
    return within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts())


def _live(test_db: ScratchDb) -> dict[str, ModelHostRow]:
    return {row.label: row for row in _rows(test_db) if row.removed_at is None}


def _audit(test_db: ScratchDb) -> list[asyncpg.Record]:
    async def body() -> list[asyncpg.Record]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            return await conn.fetch(
                "SELECT actor, outcome, target_ref, details FROM agentzaaheen.audit_log"
                " WHERE tenant_id = $1 AND action = $2 ORDER BY seq",
                TENANT,
                REPOINTED,
            )
        finally:
            await conn.close()

    return run(body())


def test_the_importer_s_hosts_follow_the_bundle_with_their_jobs_one_entry_each(test_db: ScratchDb) -> None:
    _first(test_db)
    before = _live(test_db)
    within(  # a test of the old address: it does not carry over
        test_db,
        lambda db: ModelHostRows(db.scoped(TENANT)).record_test(
            before["local-gemma"].host_id, HostFindings(verdict="model_host.passed", tested_at=NOW)
        ),
    )

    assert _bundle(test_db) == ("local-gemma", "local-meaning", "local-search")

    live = _live(test_db)
    gone = [row for row in _rows(test_db) if row.removed_at is not None]
    assert {row.host_id for row in gone} == {row.host_id for row in before.values()}
    assert all(row.removed_at == NOW for row in gone)
    for label, port in (("local-gemma", 8766), ("local-meaning", 8767), ("local-search", 8768)):
        old, new = before[label], live[label]
        assert new.base_url == f"{DOCKER}:{port}"
        assert new.host_id != old.host_id
        same = ("kind", "upstream_model", "uses", "trust", "auth", "key_ref", "access_ref")
        assert all(getattr(new, name) == getattr(old, name) for name in same)
        assert (new.changed_by, new.step_up_at, new.changed_at) == (IMPORTER, None, NOW)
        assert (new.verdict, new.tested_at) == (None, None)
    assert (live["local-gemma"].auth, live["local-gemma"].key_ref) == ("bearer", KEY_REF)
    jobs = within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).assignments())
    assert jobs == {
        "level2": live["local-gemma"].host_id,
        "level2b": live["local-gemma"].host_id,
        "embed": live["local-meaning"].host_id,
        "search": live["local-search"].host_id,
    }
    entries = _audit(test_db)
    assert [(e["actor"], e["outcome"]) for e in entries] == [(IMPORTER, "info")] * 3
    assert entries[0]["target_ref"] == f"model_host:{live['local-gemma'].host_id}"
    assert all(
        "127.0.0.1" in str(e["details"]) and "host.docker.internal" in str(e["details"]) for e in entries
    )
    assert all("8766" not in str(e["details"]) and KEY_REF not in str(e["details"]) for e in entries)
    assert within(test_db, lambda db: Ledger(db, TENANT).verify()).ok


def test_the_same_settings_again_write_nothing(test_db: ScratchDb) -> None:
    _first(test_db)
    assert _start(test_db, CHAT, MEANING, SEARXNG, at=NOW) == (False, ())  # the server as it is today
    assert _audit(test_db) == []
    _bundle(test_db)
    rows = _rows(test_db)
    assert _bundle(test_db, at=NOW + timedelta(minutes=5)) == ()
    assert _rows(test_db) == rows
    assert len(_audit(test_db)) == 3


def test_a_move_that_would_drop_the_key_is_refused_and_the_old_rows_stay(test_db: ScratchDb) -> None:
    _first(test_db)
    before = _live(test_db)
    assert _bundle(test_db, key=False) == ("local-search",)  # SearXNG had no key to lose
    live = _live(test_db)
    assert (live["local-gemma"], live["local-meaning"]) == (before["local-gemma"], before["local-meaning"])
    assert live["local-search"].base_url == f"{DOCKER}:8768"


def test_a_host_the_owner_added_and_a_job_they_moved_are_theirs(test_db: ScratchDb) -> None:
    _first(test_db)

    async def owner(db: Database) -> None:
        rows = ModelHostRows(db.scoped(TENANT))
        chat = next(row for row in await rows.hosts() if row.label == "local-gemma")
        owned = dataclasses.replace(
            chat, host_id=uuid4(), label="office-llama", base_url="http://127.0.0.1:9000",
            changed_by="user:owner", step_up_at=NOW,
        )  # fmt: skip
        assert await rows.add(owned, Ledger(db, TENANT).chained(_draft("model_host.added")))
        for job in ("level2", "level2b"):
            moved = Ledger(db, TENANT).chained(_draft("model_assignment.move"))
            assert await rows.assign(job, owned.host_id, by="user:owner", at=NOW, audit=moved)

    within(test_db, owner)
    before = _live(test_db)
    assert _bundle(test_db) == ("local-meaning", "local-search")  # the chat's job is the owner's now
    live = _live(test_db)
    assert live["office-llama"] == before["office-llama"]
    assert live["local-gemma"] == before["local-gemma"]  # does no job the settings name: left alone


def test_a_job_whose_imported_host_the_owner_removed_is_left_alone(test_db: ScratchDb) -> None:
    _first(test_db)

    async def owner(db: Database) -> None:
        rows = ModelHostRows(db.scoped(TENANT))
        live = {row.label: row for row in await rows.hosts()}
        owned = dataclasses.replace(
            live["local-search"], host_id=uuid4(), label="office-search", base_url="http://127.0.0.1:9100",
            changed_by="user:owner", step_up_at=NOW,
        )  # fmt: skip
        assert await rows.add(owned, Ledger(db, TENANT).chained(_draft("model_host.added")))
        mover = Ledger(db, TENANT).chained(_draft("model_assignment.move"))
        assert await rows.assign("search", owned.host_id, by="user:owner", at=NOW, audit=mover)
        remover = Ledger(db, TENANT).chained(_draft("model_host.removed"))
        assert await rows.remove(live["local-search"].host_id, at=NOW, audit=remover) == "removed"

    within(test_db, owner)
    assert _bundle(test_db) == ("local-gemma", "local-meaning")
    live = _live(test_db)
    assert "local-search" not in live
    assert live["office-search"].base_url == "http://127.0.0.1:9100"  # the owner's: never moved


def _draft(action: str) -> AuditDraft:
    return AuditDraft(at=NOW, actor="user:owner", action=action, outcome=AuditOutcome.ALLOW,
                      reason_code=action, correlation_id=uuid4(), target_ref="model_host:owner")  # fmt: skip
