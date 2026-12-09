"""Model hosts and their jobs on a real database (ADR-046 slice 1, migration 0037).

- The one-time import writes today's ``--model-url`` as the tenant's first host, its jobs and one audit
  entry (``system:model-import``), together; a second start, or a tenant with any host, writes nothing.
- Over https it names today's two vault slots, saved yet or not (the dashboard opens both for every https
  call, as before), and never opens or copies them; over plain http it names none.
- The read view shows hosts that are not removed, with their jobs and last test; never an address.
- The database keeps its own rules: walls between tenants, shapes, one live host per label, a removed
  host never changes, nothing is deleted, and what a host is never changes in place.
- The dashboard imports at start and lists the host on the Customize page's route.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.policy import JobAddress, Ledger, ModelHosts, first_host, import_model_host
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.model_hosts import ACCESS_REF, IMPORTED, IMPORTER, KEY_REF
from agentzaaheen.core.store import Database, ModelHostRows, SealedRow, SealedSecrets, SlotKey
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_dashboard_switches import laptop_url, start, ui
from tools import laptop_db
from tools.dashboard_models import OUR_MODEL_HOST as SERVER_MODEL_HOST

__all__ = ["laptop_url", "ui"]  # fixtures used by name

TENANT = UUID("00000000-0000-4000-8000-0000000000e1")
OTHER = UUID("00000000-0000-4000-8000-0000000000e2")
WORKSPACE = UUID("00000000-0000-4000-8000-0000000000e3")
NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
OUR_SERVER = f"https://{SERVER_MODEL_HOST}"
LAPTOP = "http://127.0.0.1:8766"


@pytest.fixture(autouse=True)
def _tenants(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, WORKSPACE))
    run(add_workspaces(test_db.app_url, OTHER))


def within[T](test_db: ScratchDb, use: Callable[[Database], Awaitable[T]]) -> T:
    async def body() -> T:
        async with open_db(test_db.app_url) as db:
            return await use(db)

    return run(body())


async def _seal(db: Database, connector: str, name: str) -> None:
    """A sealed slot with made-up bytes: the importer only looks at whether it is there."""
    await SealedSecrets(db.scoped(TENANT, WORKSPACE)).put(
        SealedRow(
            slot=SlotKey(TENANT, WORKSPACE, connector, name, "production"),
            format_version=1,
            master_key_id="k1",
            wrapped_dek=b"d" * 60,
            ciphertext=b"c" * 29,
        )
    )


def _audit(test_db: ScratchDb, tenant: UUID = TENANT) -> list[asyncpg.Record]:
    async def body() -> list[asyncpg.Record]:
        conn = await connect_as(test_db.app_url, tenant)
        try:
            return await conn.fetch(
                "SELECT actor, action, outcome, target_ref, details FROM agentzaaheen.audit_log"
                " WHERE tenant_id = $1 AND action = $2",
                tenant,
                IMPORTED,
            )
        finally:
            await conn.close()

    return run(body())


def _import(test_db: ScratchDb, base: str = OUR_SERVER, *, private: bool = True, search: bool = True) -> bool:
    return within(
        test_db,
        lambda db: import_model_host(db, TENANT, base, private=private, search=search, now=NOW),
    )


def test_our_server_is_imported_once_with_its_jobs_slots_and_one_audit_entry(test_db: ScratchDb) -> None:
    async def seal_both(db: Database) -> None:
        await _seal(db, "server_model", "api_key")
        await _seal(db, "cloudflare_access", "service_token")

    within(test_db, seal_both)
    assert _import(test_db)
    assert not _import(test_db)  # the second start writes nothing
    (host,) = within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts())
    assert (host.label, host.kind, host.base_url, host.upstream_model) == (
        "local-gemma",
        "openai_compatible",
        OUR_SERVER,
        "local",
    )
    assert (host.trust, host.auth) == ("private", "bearer_access")
    assert (host.key_ref, host.access_ref) == (KEY_REF, ACCESS_REF)
    assert host.uses == {"chat", "embed", "search"}
    assert (host.changed_by, host.changed_at, host.created_at, host.step_up_at) == (IMPORTER, NOW, NOW, None)
    tested = (host.context_tokens, host.embed_dims, host.verdict, host.tested_at, host.removed_at)
    assert tested == (None,) * 5
    jobs = within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).assignments())
    assert jobs == dict.fromkeys(("embed", "level2", "level2b", "search"), host.host_id)
    (entry,) = _audit(test_db)
    assert (entry["actor"], entry["outcome"], entry["target_ref"]) == (
        IMPORTER,
        "info",
        f"model_host:{host.host_id}",
    )
    assert "api_key" not in str(entry["details"])  # the slots' names are not even audited
    report = within(test_db, lambda db: Ledger(db, TENANT).verify())
    assert report.ok


def test_over_https_both_slots_are_named_even_with_nothing_saved_yet(test_db: ScratchDb) -> None:
    """Before slice 2 every https call opened both slots, saved or not (net.auth until both were)."""
    assert _import(test_db)
    (host,) = within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts())
    assert (host.auth, host.key_ref, host.access_ref) == ("bearer_access", KEY_REF, ACCESS_REF)


def test_the_laptop_s_own_model_carries_no_key_even_when_one_is_saved(test_db: ScratchDb) -> None:
    within(test_db, lambda db: _seal(db, "server_model", "api_key"))
    assert _import(test_db, LAPTOP, private=True, search=False)
    (host,) = within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts())
    assert (host.base_url, host.trust, host.auth, host.key_ref) == (LAPTOP, "private", "none", None)
    assert host.uses == {"chat", "embed"}
    jobs = within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).assignments())
    assert set(jobs) == {"level2", "level2b", "embed"}


def test_meaning_and_search_at_their_own_ports_are_imported_together_once(test_db: ScratchDb) -> None:
    """Our server: chat, meaning and SearXNG on three loopback ports, three hosts, one audit entry."""
    embed = JobAddress("http://127.0.0.1:8767", private=True)
    searcher = JobAddress("http://127.0.0.1:8768", private=True)

    def bring(db: Database) -> Awaitable[bool]:
        return import_model_host(
            db, TENANT, LAPTOP, private=True, search=False, now=NOW, embed=embed, searcher=searcher
        )

    assert within(test_db, bring)
    assert not within(test_db, bring)  # the second start writes nothing
    hosts = within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts())
    by_label = {host.label: host for host in hosts}
    assert set(by_label) == {"local-gemma", "local-meaning", "local-search"}
    assert by_label["local-search"].kind == "searxng"
    assert all(h.trust == "private" and h.auth == "none" and h.changed_by == IMPORTER for h in hosts)
    jobs = within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).assignments())
    assert jobs == {
        "level2": by_label["local-gemma"].host_id,
        "level2b": by_label["local-gemma"].host_id,
        "embed": by_label["local-meaning"].host_id,
        "search": by_label["local-search"].host_id,
    }
    (entry,) = _audit(test_db)
    assert "local-meaning:private:embed" in str(entry["details"])
    assert within(test_db, lambda db: Ledger(db, TENANT).verify()).ok


def test_each_tenant_imports_once_for_itself_and_never_sees_the_other_s(test_db: ScratchDb) -> None:
    assert _import(test_db)

    async def other(db: Database) -> tuple[bool, list[str]]:
        written = await import_model_host(db, OTHER, LAPTOP, private=True, search=False, now=NOW)
        return written, [h.base_url for h in await ModelHostRows(db.scoped(OTHER)).hosts()]

    written, addresses = within(test_db, other)
    assert written
    assert addresses == [LAPTOP]
    assert len(_audit(test_db)) == len(_audit(test_db, OTHER)) == 1


def test_a_tenant_that_has_only_a_removed_host_is_never_imported_into_again(test_db: ScratchDb) -> None:
    assert _import(test_db)
    _raw(test_db, "UPDATE agentzaaheen.model_hosts SET removed_at = $1", NOW)
    assert not _import(test_db)
    assert within(test_db, lambda db: ModelHosts(db, TENANT).read()) == []


def test_the_view_shows_hosts_not_removed_with_jobs_and_last_test_but_never_an_address(
    test_db: ScratchDb,
) -> None:
    assert _import(test_db)
    _raw(
        test_db,
        "UPDATE agentzaaheen.model_hosts SET context_tokens = 16384, embed_dims = 768,"
        " verdict = 'model_host.passed', tested_at = $1",
        NOW,
    )
    (shown,) = within(test_db, lambda db: ModelHosts(db, TENANT).read())
    assert (shown.label, shown.kind, shown.host, shown.trust) == (
        "local-gemma",
        "openai_compatible",
        SERVER_MODEL_HOST,
        "private",
    )
    assert shown.uses == ("chat", "embed", "search")
    assert shown.jobs == ("level2", "level2b", "embed", "search")
    assert (shown.context_tokens, shown.embed_dims, shown.verdict, shown.tested_at) == (
        16384,
        768,
        "model_host.passed",
        NOW,
    )


# --- the database's own rules -------------------------------------------------------------------


def _raw(test_db: ScratchDb, sql: str, *args: object, tenant: UUID = TENANT) -> str:
    async def body() -> str:
        conn = await connect_as(test_db.app_url, tenant)
        try:
            return str(await conn.execute(sql, *args))
        finally:
            await conn.close()

    return run(body())


_INSERT = (
    "INSERT INTO agentzaaheen.model_hosts (tenant_id, host_id, label, kind, base_url, upstream_model,"
    " for_chat, for_embed, for_search, trust, auth, key_ref, access_ref, verdict, tested_at, changed_by,"
    " changed_at, created_at) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16,"
    " $17, $17)"
)
GOOD: dict[str, object] = {
    "label": "office-gpu",
    "kind": "openai_compatible",
    "base_url": "https://gpu.example.com",
    "upstream_model": "qwen3:8b",
    "for_chat": True,
    "for_embed": False,
    "for_search": False,
    "trust": "cloud",
    "auth": "none",
    "key_ref": None,
    "access_ref": None,
    "verdict": None,
    "tested_at": None,
    "changed_by": "user:chairman",
}


def _add(test_db: ScratchDb, *, tenant: UUID = TENANT, **over: object) -> UUID:
    values = {**GOOD, **over}
    host_id = uuid4()
    _raw(
        test_db,
        _INSERT,
        tenant,
        host_id,
        *(values[k] for k in GOOD),
        NOW,
        tenant=tenant,
    )
    return host_id


def test_a_good_host_with_any_upstream_name_is_kept(test_db: ScratchDb) -> None:
    _add(test_db, upstream_model="Qwen/Qwen3-8B")
    _add(
        test_db,
        label="search",
        kind="searxng",
        for_chat=False,
        for_search=True,
        base_url="http://searxng:8080",
    )
    _add(  # the Anthropic door is always its fixed address (0055)
        test_db,
        label="claude",
        kind="anthropic",
        base_url="https://api.anthropic.com",
        auth="bearer",
        key_ref="model:claude/api_key",
    )
    assert len(within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts())) == 3


@pytest.mark.parametrize(
    "bad",
    [
        {"label": "Office GPU"},  # not a slug: logs and records name it
        {"label": "qwen3:8b"},
        {"kind": "groq"},
        {"base_url": "https://gpu.example.com/v1"},  # a path
        {"base_url": "https://user:secret@gpu.example.com"},  # credentials
        {"base_url": "https://gpu.example.com?key=1"},
        {"base_url": "ftp://gpu.example.com"},
        {"upstream_model": ""},
        {"upstream_model": "x" * 201},
        {"upstream_model": "bad\nname"},
        {"for_chat": False},  # used for nothing
        {"trust": "trusted"},
        {"auth": "basic"},
        {"auth": "bearer"},  # a key with no slot named
        {"key_ref": "server_model/api_key"},  # a slot named for a call that carries no key
        {"auth": "bearer_access", "key_ref": "server_model/api_key"},  # no Access slot
        {"auth": "bearer", "key_ref": "server_model/api_key", "access_ref": "cloudflare_access/token"},
        {"auth": "bearer", "key_ref": "a secret value"},
        {"verdict": "model_host.passed"},  # a verdict with no time
        {"tested_at": NOW},
        {"verdict": "passed", "tested_at": NOW},
        {"kind": "searxng"},  # a search host only searches
        {"kind": "anthropic", "trust": "private"},  # the cloud doors are cloud
        {"kind": "openai_cloud", "for_search": True},
        {"changed_by": "chairman"},
    ],
)
def test_the_database_keeps_its_own_rules(test_db: ScratchDb, bad: dict[str, object]) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        _add(test_db, **bad)  # type: ignore[arg-type]  # the bad values never name the tenant


def test_one_live_host_per_label_and_a_removed_label_may_be_used_again(test_db: ScratchDb) -> None:
    first = _add(test_db)
    with pytest.raises(asyncpg.UniqueViolationError):
        _add(test_db)
    _raw(test_db, "UPDATE agentzaaheen.model_hosts SET removed_at = $2 WHERE host_id = $1", first, NOW)
    _add(test_db)
    _add(test_db, tenant=OTHER)  # another tenant's labels are its own


def test_a_removed_host_never_changes_again(test_db: ScratchDb) -> None:
    host_id = _add(test_db)
    _raw(test_db, "UPDATE agentzaaheen.model_hosts SET removed_at = $2 WHERE host_id = $1", host_id, NOW)
    with pytest.raises(asyncpg.CheckViolationError):
        _raw(
            test_db,
            "UPDATE agentzaaheen.model_hosts SET removed_at = $2 WHERE host_id = $1",
            host_id,
            NOW + timedelta(days=1),
        )


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE agentzaaheen.model_hosts SET base_url = 'https://elsewhere.example.com'",
        "UPDATE agentzaaheen.model_hosts SET trust = 'private'",
        "UPDATE agentzaaheen.model_hosts SET upstream_model = 'other'",
        "DELETE FROM agentzaaheen.model_hosts",
        "DELETE FROM agentzaaheen.model_assignments",
    ],
)
def test_what_a_host_is_never_changes_in_place_and_nothing_is_deleted(
    test_db: ScratchDb, change: str
) -> None:
    assert _import(test_db)
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        _raw(test_db, change)


def test_a_job_may_move_to_another_host_of_the_same_tenant_only(test_db: ScratchDb) -> None:
    assert _import(test_db)
    other = _add(test_db)
    moved = _raw(
        test_db,
        "UPDATE agentzaaheen.model_assignments SET host_id = $1, changed_by = 'user:chairman',"
        " changed_at = $2 WHERE job = 'level2'",
        other,
        NOW,
    )
    assert moved == "UPDATE 1"
    stranger = _add(test_db, tenant=OTHER)
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        _raw(test_db, "UPDATE agentzaaheen.model_assignments SET host_id = $1 WHERE job = 'embed'", stranger)
    with pytest.raises(asyncpg.CheckViolationError):
        _raw(
            test_db,
            "INSERT INTO agentzaaheen.model_assignments (tenant_id, job, host_id, changed_by, changed_at)"
            " VALUES ($1, 'level5', $2, 'user:chairman', $3)",
            TENANT,
            other,
            NOW,
        )


def test_a_row_cannot_be_written_for_another_tenant(test_db: ScratchDb) -> None:
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        _raw(test_db, _INSERT, OTHER, uuid4(), *GOOD.values(), NOW)


def test_the_import_and_its_audit_entry_land_together_or_not_at_all(test_db: ScratchDb) -> None:
    row, jobs = first_host(OUR_SERVER, private=True, search=True, now=NOW)
    draft = AuditDraft(
        at=NOW,
        actor=IMPORTER,
        action=IMPORTED,
        outcome=AuditOutcome.INFO,
        reason_code="model_host.from_model_url",
        correlation_id=uuid4(),
    )

    def broken(_head: object) -> object:
        raise ValueError("the chain step failed")

    async def body(db: Database) -> None:
        await ModelHostRows(db.scoped(TENANT)).import_first(row, jobs, broken)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="chain step"):
        within(test_db, body)
    assert within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts()) == []
    assert within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).assignments()) == {}

    async def again(db: Database) -> bool:
        step = Ledger(db, TENANT).chained(draft)
        return await ModelHostRows(db.scoped(TENANT)).import_first(row, jobs, step)

    assert within(test_db, again)


# --- the dashboard ------------------------------------------------------------------------------


def test_the_dashboard_imports_at_start_once_and_lists_the_host(ui: Path, laptop_url: SecretStr) -> None:
    for _ in range(2):  # the second start writes nothing
        app = start(ui, laptop_url, ["--model-url", LAPTOP])
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/model-hosts").json() == {
            "switches": True,
            "hosts": [
                {
                    "label": "local-gemma",
                    "kind": "openai_compatible",
                    "host": "127.0.0.1",
                    "trust": "private",
                    "uses": ["chat", "embed"],
                    "jobs": ["level2", "level2b", "embed"],
                    "context_tokens": None,
                    "embed_dims": None,
                    "verdict": None,
                    "tested_at": None,
                    "warnings": [],
                    "data_allowed": True,  # the imported host, untested: today's trust until its first test
                    "known_cloud": False,
                    "imported": True,
                    "price_in_usd": None,
                    "price_out_usd": None,
                }
            ],
            "rereading": None,
        }

    async def entries() -> int:
        conn = await connect_as(laptop_url.get_secret_value(), laptop_db.LAPTOP_TENANT)
        try:
            return int(
                await conn.fetchval("SELECT count(*) FROM agentzaaheen.audit_log WHERE action = $1", IMPORTED)
            )
        finally:
            await conn.close()

    assert run(entries()) == 1


def test_without_model_url_the_dashboard_imports_nothing(ui: Path, laptop_url: SecretStr) -> None:
    with TestClient(start(ui, laptop_url), base_url="http://127.0.0.1") as client:
        assert client.get("/api/model-hosts").json() == {"switches": True, "hosts": [], "rereading": None}


def _no_audit(_head: object) -> object:
    raise AssertionError("a write that changes nothing writes no audit entry")


def test_writes_that_change_nothing_say_so_and_audit_nothing(test_db: ScratchDb) -> None:
    live, gone = _add(test_db), uuid4()

    async def use(db: Database) -> tuple[object, ...]:
        rows = ModelHostRows(db.scoped(TENANT))
        (row,) = await rows.hosts()
        fresh = dataclasses.replace(row, host_id=uuid4())
        moved = await rows.assign(
            "level2", live, by="system:test", at=NOW, audit=Ledger(db, TENANT).chained(_draft())
        )
        return (
            moved,
            await rows.replace(gone, fresh, _no_audit),  # type: ignore[arg-type]
            await rows.remove(gone, at=NOW, audit=_no_audit),  # type: ignore[arg-type]
            await rows.assign("level2", gone, by="system:test", at=NOW, audit=_no_audit),  # type: ignore[arg-type]
            await rows.assign("level2", live, by="system:test", at=NOW, audit=_no_audit),  # type: ignore[arg-type]
        )

    assert within(test_db, use) == (True, False, "missing", False, False)


def _draft() -> AuditDraft:
    return AuditDraft(at=NOW, actor="system:test", action="model_assignment.moved", outcome=AuditOutcome.INFO,
                      reason_code="model_assignment.moved", correlation_id=uuid4(),
                      target_ref="model_job:level2")  # fmt: skip
