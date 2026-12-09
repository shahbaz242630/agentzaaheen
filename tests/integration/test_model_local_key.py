"""Our model's key given to the model servers on this machine, on a real database (ADR-046).

The server's one-time step (``tools.import_connector_keys --model-key``): the key is sealed in our model's
key slot and the imported model hosts at ``http://127.0.0.1`` (never SearXNG, never a host the owner
added) are replaced by copies that name it, their jobs moved over, with one audit entry
(``system:server-import``), all together. Running it again writes nothing. Every key here is made up.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest
from pydantic import SecretStr

from agentzaaheen.core.broker import KeySealer, SealedSlot
from agentzaaheen.core.policy import JobAddress, Ledger, import_model_host
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.model_hosts import IMPORTER, KEY_REF
from agentzaaheen.core.policy.model_key import CONNECTOR, NAME
from agentzaaheen.core.policy.model_local_key import (
    KEYED,
    SERVER_IMPORTER,
    LocalKeyResult,
    LocalKeyVerdict,
    key_local_hosts,
)
from agentzaaheen.core.sdk import SourceError
from agentzaaheen.core.store import (
    Database,
    HostFindings,
    ModelHostRows,
    SealedRow,
    SlotKey,
    StoreError,
    StoreErrorCode,
)
from agentzaaheen.core.vault import CredentialSlot, Keyring, MasterKey
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run

TENANT = UUID("00000000-0000-4000-8000-0000000000f1")
WORKSPACE = UUID("00000000-0000-4000-8000-0000000000f2")
ELSEWHERE = UUID("00000000-0000-4000-8000-0000000000f3")
NOW = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
RING = Keyring([MasterKey.generate("test-1")], current_id="test-1")
KEY = SecretStr("a1" * 32)  # built here, never the real one
NEW_KEY = SecretStr("b2" * 32)
CHAT = "http://127.0.0.1:8766"
MEANING = "http://127.0.0.1:8767"
SEARXNG = "http://127.0.0.1:8768"


@pytest.fixture(autouse=True)
def _tenant(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, WORKSPACE, ELSEWHERE))


def within[T](test_db: ScratchDb, use: Callable[[Database], Awaitable[T]]) -> T:
    async def body() -> T:
        async with open_db(test_db.app_url) as db:
            return await use(db)

    return run(body())


def _slot(db: Database) -> SealedSlot:
    where = CredentialSlot(
        tenant_id=TENANT, project_id=WORKSPACE, connector=CONNECTOR, name=NAME, environment="production"
    )
    return SealedSlot(db.scoped(TENANT, WORKSPACE), RING, where, access="read_write")


def _import(test_db: ScratchDb) -> None:
    """The first start on our server before the key: chat, meaning and SearXNG, none naming a key."""
    assert within(
        test_db,
        lambda db: import_model_host(
            db,
            TENANT,
            CHAT,
            private=True,
            search=False,
            now=NOW - timedelta(days=1),
            embed=JobAddress(MEANING, private=True),
            searcher=JobAddress(SEARXNG, private=True),
        ),
    )


def _key(test_db: ScratchDb, key: SecretStr = KEY, at: datetime = NOW) -> LocalKeyResult:
    return within(
        test_db,
        lambda db: key_local_hosts(
            db, TENANT, WORKSPACE, key, slot=_slot(db), sealer=KeySealer(RING), now=at
        ),
    )


def _audit(test_db: ScratchDb) -> list[asyncpg.Record]:
    async def body() -> list[asyncpg.Record]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            return await conn.fetch(
                "SELECT actor, outcome, project_id, target_ref, details FROM agentzaaheen.audit_log"
                " WHERE tenant_id = $1 AND action = $2 ORDER BY seq",
                TENANT,
                KEYED,
            )
        finally:
            await conn.close()

    return run(body())


def test_the_local_model_servers_get_the_key_once_with_their_jobs_and_one_audit_entry(
    test_db: ScratchDb,
) -> None:
    _import(test_db)
    before = within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts())
    gemma = next(row for row in before if row.label == "local-gemma")
    within(  # an old test, made without the key: it does not carry over
        test_db,
        lambda db: ModelHostRows(db.scoped(TENANT)).record_test(
            gemma.host_id, HostFindings(verdict="model_host.refused_auth", tested_at=NOW - timedelta(hours=1))
        ),
    )

    done = _key(test_db)
    assert done == LocalKeyResult(LocalKeyVerdict.DONE, sealed=True, hosts=("local-gemma", "local-meaning"))
    hosts = within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts())
    live = {row.label: row for row in hosts if row.removed_at is None}
    gone = [row for row in hosts if row.removed_at is not None]
    assert {row.host_id for row in gone} == {row.host_id for row in before if row.label != "local-search"}
    assert all(row.removed_at == NOW for row in gone)
    for label in ("local-gemma", "local-meaning"):
        row = live[label]
        assert (row.auth, row.key_ref, row.access_ref) == ("bearer", KEY_REF, None)
        assert (row.changed_by, row.step_up_at, row.changed_at) == (IMPORTER, None, NOW)  # still imported
        assert (row.verdict, row.tested_at, row.embed_dims) == (None, None, None)
        assert row.trust == "private"
    search = live["local-search"]
    assert (search.kind, search.auth, search.key_ref) == ("searxng", "none", None)  # SearXNG takes no key
    jobs = within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).assignments())
    assert jobs == {
        "level2": live["local-gemma"].host_id,
        "level2b": live["local-gemma"].host_id,
        "embed": live["local-meaning"].host_id,
        "search": search.host_id,
    }
    assert within(test_db, lambda db: _slot(db).open()).get_secret_value() == KEY.get_secret_value()
    (entry,) = _audit(test_db)
    assert (entry["actor"], entry["outcome"], entry["project_id"]) == (SERVER_IMPORTER, "info", WORKSPACE)
    assert entry["target_ref"] == f"credential:{CONNECTOR}:{NAME}"
    assert KEY.get_secret_value() not in str(entry["details"])
    assert "local-gemma,local-meaning" in str(entry["details"])
    assert within(test_db, lambda db: Ledger(db, TENANT).verify()).ok


def test_running_it_again_changes_nothing_and_says_so(test_db: ScratchDb) -> None:
    _import(test_db)
    assert _key(test_db).verdict is LocalKeyVerdict.DONE
    rows = within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts())
    assert _key(test_db, at=NOW + timedelta(minutes=5)) == LocalKeyResult(LocalKeyVerdict.NOTHING_TO_DO)
    assert within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts()) == rows
    assert len(_audit(test_db)) == 1


def test_a_new_key_is_sealed_again_and_the_hosts_are_left_as_they_are(test_db: ScratchDb) -> None:
    _import(test_db)
    _key(test_db)
    rows = within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts())
    later = _key(test_db, NEW_KEY, NOW + timedelta(days=1))
    assert later == LocalKeyResult(LocalKeyVerdict.DONE, sealed=True, hosts=())
    assert within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts()) == rows
    assert within(test_db, lambda db: _slot(db).open()).get_secret_value() == NEW_KEY.get_secret_value()
    assert len(_audit(test_db)) == 2


def test_a_key_already_sealed_is_kept_and_only_the_hosts_change(test_db: ScratchDb) -> None:
    _import(test_db)
    within(test_db, lambda db: _slot(db).save(KEY))
    assert _key(test_db) == LocalKeyResult(
        LocalKeyVerdict.DONE, sealed=False, hosts=("local-gemma", "local-meaning")
    )


def test_a_credential_that_is_not_a_key_changes_nothing(test_db: ScratchDb) -> None:
    _import(test_db)
    rows = within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts())
    assert _key(test_db, SecretStr("short")).verdict is LocalKeyVerdict.BAD_KEY
    assert within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts()) == rows
    assert _audit(test_db) == []


def test_a_host_the_owner_added_on_this_machine_is_theirs_to_change(test_db: ScratchDb) -> None:
    async def add(db: Database) -> None:
        (chat,) = [
            row for row in await ModelHostRows(db.scoped(TENANT)).hosts() if row.label == "local-gemma"
        ]
        owned = dataclasses.replace(
            chat, host_id=uuid4(), label="office-llama", base_url="http://127.0.0.1:9000",
            changed_by="user:owner", step_up_at=NOW,
        )  # fmt: skip
        assert await ModelHostRows(db.scoped(TENANT)).add(owned, Ledger(db, TENANT).chained(_draft()))

    _import(test_db)
    within(test_db, add)
    assert _key(test_db).hosts == ("local-gemma", "local-meaning")
    live = [
        row
        for row in within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts())
        if not row.removed_at
    ]
    (owned,) = [row for row in live if row.label == "office-llama"]
    assert (owned.auth, owned.key_ref) == ("none", None)


def test_a_host_removed_meanwhile_stops_it_all(test_db: ScratchDb) -> None:
    _import(test_db)

    async def use(db: Database) -> bool:
        rows = ModelHostRows(db.scoped(TENANT, WORKSPACE))
        (chat,) = [row for row in await rows.hosts() if row.label == "local-gemma"]
        fresh = dataclasses.replace(chat, host_id=uuid4(), auth="bearer", key_ref=KEY_REF)
        sealed = KeySealer(RING).seal(
            SlotKey(TENANT, WORKSPACE, CONNECTOR, NAME, "production"),
            KEY,
            expires_at=None,
            access="read_write",
        )
        return await rows.key_in_place([(uuid4(), fresh)], sealed, _no_audit)  # type: ignore[arg-type]

    assert within(test_db, use) is False
    with pytest.raises(SourceError):  # nothing was sealed: the slot fails closed
        within(test_db, lambda db: _slot(db).open())


def test_a_key_of_another_workspace_is_refused(test_db: ScratchDb) -> None:
    sealed = KeySealer(RING).seal(
        SlotKey(TENANT, ELSEWHERE, CONNECTOR, NAME, "production"), KEY, expires_at=None, access="read_write"
    )

    async def use(db: Database) -> bool:
        return await ModelHostRows(db.scoped(TENANT, WORKSPACE)).key_in_place([], sealed, _no_audit)  # type: ignore[arg-type]

    with pytest.raises(StoreError) as caught:
        within(test_db, use)
    assert caught.value.code is StoreErrorCode.DENIED


def _no_audit(_head: object) -> SealedRow:
    raise AssertionError("a write that changes nothing writes no audit entry")


def _draft() -> AuditDraft:
    return AuditDraft(at=NOW, actor="user:owner", action="model_host.added", outcome=AuditOutcome.ALLOW,
                      reason_code="model_host.added", correlation_id=uuid4(),
                      target_ref="model_host:office-llama")  # fmt: skip
