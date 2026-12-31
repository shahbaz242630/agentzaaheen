"""Least privilege: what the app role and even the owner can NOT do (SECURITY SP-9, CR-1)."""

from __future__ import annotations

import secrets
from uuid import uuid4

import asyncpg
import pytest
from pydantic import SecretStr

from agentzaaheen.core.policy import Ledger
from agentzaaheen.core.store import Database, DatabaseSettings, StoreError, StoreErrorCode, migrate
from tests.integration.conftest import OWNER, ScratchDb, drop_database, empty_database, open_db, run
from tests.integration.test_policy_ledger import TENANT, draft


async def _app_executes(url: str, statement: str) -> None:
    async with open_db(url) as db:
        await Ledger(db, TENANT).record(draft(0))
        async with db.connection() as conn:
            await conn.execute(statement)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE agentzaaheen.audit_log SET reason_code = 'x.y'",
        "DELETE FROM agentzaaheen.audit_log",
        "TRUNCATE agentzaaheen.audit_log",
        "UPDATE agentzaaheen.events SET trust = 'trusted'",
        "DELETE FROM agentzaaheen.runs",
        "UPDATE agentzaaheen.actions SET payload = '{}'",  # a proposal's words never change (0023)
        "UPDATE agentzaaheen.actions SET leak_check_passed = true",
        "UPDATE agentzaaheen.actions SET tainted = false",
        "DELETE FROM agentzaaheen.actions",
        "UPDATE agentzaaheen.actions SET replaces_action_id = NULL",  # what an edit replaced: fixed (0073)
        "UPDATE agentzaaheen.lesson_runs SET at = now()",  # only its counted outcome is set (0073)
        "UPDATE agentzaaheen.chain_reviews SET untrusted = false",  # a chain's taint is kept as judged (0074)
        "UPDATE agentzaaheen.chain_reviews SET round = 1",  # which round a result is: fixed (0075)
        "UPDATE agentzaaheen.agent_tasks SET chain_round = 1",  # and which round a task works for (0075)
        "UPDATE agentzaaheen.agent_tasks SET again_round = 2",  # nor which fix it is (0079)
        "UPDATE agentzaaheen.chain_reviews SET agent_id = NULL",  # nor whose result a review is of
        "UPDATE agentzaaheen.board_fixes SET read_outside = false",  # what the Board's version was made from
        "DELETE FROM agentzaaheen.board_fixes",  # or it could write another
        "DELETE FROM agentzaaheen.agent_schedules",  # switched off, never deleted (0077)
        "UPDATE agentzaaheen.agent_schedules SET agent_id = gen_random_uuid()",  # nor moved to another agent
        "DELETE FROM agentzaaheen.project_setups",  # replaced by a newer approval, never deleted (0078)
        "DELETE FROM agentzaaheen.publications",  # what was published stays written down (0080)
        "UPDATE agentzaaheen.publications SET file_hash = repeat('a', 64)",  # nor changes afterwards
        "UPDATE agentzaaheen.publications SET untrusted = false",
        "DELETE FROM agentzaaheen.publishers",  # disconnected, never deleted
        "DELETE FROM agentzaaheen.kill_switches",
        "DELETE FROM agentzaaheen.revenue_subscriptions",
        "DELETE FROM agentzaaheen.revenue_payments",
        "DELETE FROM agentzaaheen.revenue_refunds",
        "DELETE FROM agentzaaheen.source_syncs",
        "TRUNCATE agentzaaheen.revenue_payments",
        "INSERT INTO agentzaaheen.schema_migrations (version, name, checksum) VALUES (99, 'x', 'y')",
        "CREATE TABLE agentzaaheen.sneaky (id int)",
        "ALTER TABLE agentzaaheen.audit_log DISABLE TRIGGER ALL",
        "SET session_replication_role = replica",
    ],
)
def test_app_role_is_refused(test_db: ScratchDb, statement: str) -> None:
    with pytest.raises(StoreError) as caught:
        run(_app_executes(test_db.app_url, statement))
    assert caught.value.code is StoreErrorCode.DENIED


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE agentzaaheen.audit_log SET reason_code = 'x.y'",
        "DELETE FROM agentzaaheen.audit_log",
        "TRUNCATE agentzaaheen.audit_log",
    ],
)
def test_even_the_owner_cannot_change_audit_rows(test_db: ScratchDb, statement: str) -> None:
    run(_app_executes(test_db.app_url, "SELECT 1"))
    with pytest.raises(StoreError) as caught:
        run(_app_executes(test_db.owner_url, statement))
    assert caught.value.code is StoreErrorCode.DENIED


def test_runtime_role_has_no_dangerous_attributes(test_db: ScratchDb) -> None:
    async def body() -> asyncpg.Record | None:
        conn = await asyncpg.connect(test_db.admin_url)
        try:
            return await conn.fetchrow(
                "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication, rolcanlogin"
                " FROM pg_roles WHERE rolname = 'agentzaaheen_app'"
            )
        finally:
            await conn.close()

    attributes = run(body())
    assert attributes is not None
    assert not any(attributes.values())


def test_app_privileges_are_exactly_what_it_needs(test_db: ScratchDb) -> None:
    """Checked from the grants themselves, not via a refused query a trigger might also refuse."""

    async def body() -> dict[str, set[str]]:
        conn = await asyncpg.connect(test_db.admin_url)
        try:
            rows = await conn.fetch(
                "SELECT table_name, privilege_type FROM information_schema.role_table_grants"
                " WHERE grantee = 'agentzaaheen_app' AND table_schema = 'agentzaaheen'"
            )
        finally:
            await conn.close()
        granted: dict[str, set[str]] = {}
        for row in rows:
            granted.setdefault(row["table_name"], set()).add(row["privilege_type"])
        return granted

    read_add = {"SELECT", "INSERT"}
    mirror = {"SELECT", "INSERT", "UPDATE"}  # vendor state changes; history is never deleted
    assert run(body()) == {
        "schema_migrations": {"SELECT"},
        "events": read_add,
        "runs": read_add,
        "findings": read_add,
        "actions": read_add,
        "audit_log": read_add,
        "sealed_secrets": {"SELECT", "INSERT", "UPDATE", "DELETE"},
        "kill_switches": {"SELECT", "INSERT", "UPDATE"},
        "revenue_subscriptions": mirror,
        "revenue_payments": mirror,
        "revenue_refunds": mirror,
        "source_syncs": mirror,
        "registry_requests": mirror,  # a request is decided, never deleted
        "registry_switches": mirror,
        "passkeys": read_add,  # plus UPDATE on sign_count and last_used_at only (a column grant)
        "tenants": read_add,  # plus UPDATE on name only (a column grant)
        "workspaces": read_add,  # plus UPDATE on name and the archive state only (column grants)
        "role_versions": read_add,  # a frozen copy never changes
        "workspace_settings": mirror,
        "agents": mirror,  # an agent is switched off, never deleted
        "workspace_sources": read_add,  # removed only with the workspace, by the owner function
        "scout_runs": read_add,  # plus UPDATE on how a run moves and ends (column grants)
        "daily_summaries": read_add,  # plus UPDATE on made_at and facts: a day made again replaces it
        # Fact sheets (0081): plus UPDATE on everything but whose and which day (column grants; a trigger
        # refuses it once the sheet was used); old ones are deleted after 90 days.
        "fact_sheets": {"SELECT", "INSERT", "DELETE"},
        "briefings": read_add,  # plus UPDATE on whether it was sent (column grants)
        "timeline": read_add,  # what changed and when: a record, kept for good, never changed (0057)
        "agent_tasks": read_add,  # plus UPDATE on how it moves, ends and is seen only (column grants, 0058)
        # Agent chains (0064, ADR-049 slice b): plus UPDATE on their words, steps and state, and (0065, slice
        # c) their schedule and the day it last started on it, only (column grants); never deleted by the
        # app, a removed one stays as history.
        "agent_chains": read_add,
        # When a single agent starts by itself (0077): plus UPDATE on everything but whose it is (column
        # grants); never deleted by the app, one switched off stays.
        "agent_schedules": read_add,
        # A project's approved setup (0078): plus UPDATE on everything but whose it is (column grants).
        "project_setups": read_add,
        # The Board reviewer's notes on chain results (0067, ADR-049 slice d): added and read; only the
        # decision is set, once (column grants and a trigger); never deleted by the app.
        "chain_reviews": read_add,
        # The Board's own version of a result (0079): begun once, finished once (column grants and a trigger).
        "board_fixes": read_add,
        # A project's GitHub publisher and each publication (0080, ADR-SEC-024): plus UPDATE on everything but
        # whose it is (the publisher) and on how it moves only (a publication); never deleted by the app.
        "publishers": read_add,
        "publications": read_add,
        # Which project a shared account's item belongs to (0071): set and cleared by the owner
        # (audited by the code), never changed in place.
        "connector_assignments": {"SELECT", "INSERT", "DELETE"},
        # What agents learned (0072, ADR-050): a lesson moves and can be deleted by a person; its evidence
        # and uses are added and removed (with the lesson, or the mark an Undo takes back), never changed.
        "lessons": {"SELECT", "INSERT", "UPDATE", "DELETE"},
        "lesson_evidence": {"SELECT", "INSERT", "DELETE"},
        "lesson_uses": {"SELECT", "INSERT", "DELETE"},
        # Lessons from corrected work (0073, ADR-050 slice 2): the corrections behind one, and which runs were
        # given one, are added and removed (with the lesson), never changed; plus UPDATE on a run's counted
        # outcome only (a column grant, set once: a trigger).
        "lesson_work_evidence": {"SELECT", "INSERT", "DELETE"},
        "lesson_runs": {"SELECT", "INSERT", "DELETE"},
        "model_calls": read_add,  # a cost is added, never changed: a cap can only fill up
        "model_call_misses": read_add,  # a run that did not run stays written down
        # Fingerprints only; removed with the workspace, or one by one when never a customer's (0062).
        "customer_name_prints": {"SELECT", "INSERT", "DELETE"},
        "run_starts": read_add,  # a run's start, written before it works, never changed (F11)
        "bookmarks": mirror,  # moved with a run's end; removed only with the workspace (F11 slice 4)
        "chat_conversations": read_add,  # plus UPDATE on last use and how it ended (column grants, F19)
        "chat_turns": read_add,  # a question and its answer, never changed; old ones go by the owner function
        "custom_mcp_servers": read_add,  # plus UPDATE on status and the test columns only (ADR-041)
        # Copies of documents kept in git: a changed or unlisted file's passages are replaced (F12).
        "knowledge_pieces": {"SELECT", "INSERT", "DELETE"},
        "company_pieces": {"SELECT", "INSERT", "DELETE"},  # our own documents, for the Board (F12 slice 2)
        "board_messages": {"SELECT", "INSERT"},  # the message board: append-only (F14 slice 1)
        # Custom MCP tools given to agents: given and taken away, never changed (F20 3b-1b).
        "agent_mcp_tools": {"SELECT", "INSERT", "DELETE"},
        # Built-in tools a person gave an agent with a passkey (ADR-045 E4): given and taken, never changed.
        "agent_tool_grants": {"SELECT", "INSERT", "DELETE"},
        # The chat's standing "Always allow" (ADR-SEC-019): added and read; only revoked, once (a column
        # grant on revoked_at and revoked_by), never deleted (0060).
        "chat_allow_grants": read_add,
        "custom_mcp_calls": read_add,  # one record per call, never changed
        "custom_plugins": read_add,  # plus UPDATE on removal only: what was uploaded never changes (ADR-041)
        # Laptop folders (F18 1b): picked and removed (plus UPDATE on setting and status columns, and the
        # private model host an Our server approval names (0045), only); their words replaced on each pass;
        # unblocked files added and removed; what left: append-only.
        "local_folders": {"SELECT", "INSERT", "DELETE"},
        "folder_index": {"SELECT", "INSERT", "DELETE"},
        "folder_unblocks": {"SELECT", "INSERT", "DELETE"},
        "left_laptop": {"SELECT", "INSERT"},
        # Connectors a workspace connected (F21): plus UPDATE on status and results only (column
        # grants); never deleted by the app, a removed one stays as history.
        "workspace_connectors": read_add,
        "tenant_settings": mirror,  # the tenant's own settings: saved and changed, never deleted (A3)
        # People and their roles (ADR-042): disabled and revoked, never deleted; plus UPDATE on the name and
        # disabled_at of a user, and revoked_at of a membership, only (column grants).
        "users": read_add,
        "memberships": read_add,
        "invites": read_add,  # plus UPDATE on the used and revoked columns only (0049): settled once, kept
        # Model hosts (ADR-046): added and removed, never deleted; plus UPDATE on the test columns and
        # removed_at only (column grants). A job moves to another host, never deleted.
        "model_hosts": read_add,
        "model_assignments": mirror,
        # Connected mailboxes (ADR-045 E1): a mailbox's poll state moves (column grants), never deleted; an
        # email is added and later its body blanked (column grants on body and body_blanked_at only).
        "email_mailboxes": read_add,
        "email_messages": read_add,
        # A class is added once and never deleted; only another look may raise it (0056: column grants).
        "email_classifications": read_add,
        # A workspace's triage lists (0047): added once, then its lists change (column grants), never deleted.
        "email_triage_settings": read_add,
        # A person's mark on a waiting email (0059): kept once, never changed; taken back (deleted, 0061, the
        # Undo); the audit log keeps the history.
        "email_marks": {"SELECT", "INSERT", "DELETE"},
        # An Outlook connection's shared mailboxes (0063, ADR-SEC-020): listed and removed by the owner
        # (audited by the code), plus UPDATE on their poll state only (column grants).
        "email_shared_mailboxes": {"SELECT", "INSERT", "DELETE"},
        # A sender and each send (0048): added, then only their status moves (column grants), never deleted.
        "email_senders": read_add,
        "email_sends": read_add,
        # The owner's word that there are no customer names (0051): given, given again for a new key, and
        # taken back (deleted); the audit log keeps the history.
        "no_customer_names": {"SELECT", "INSERT", "UPDATE", "DELETE"},
    }


def test_existing_unsafe_app_role_is_refused(test_db: ScratchDb) -> None:
    name = empty_database(test_db.server)

    async def admin(statement: str) -> None:
        conn = await asyncpg.connect(test_db.server.admin_url)
        try:
            await conn.execute(statement)
        finally:
            await conn.close()

    async def body() -> None:
        async with open_db(test_db.server.url(OWNER, test_db.server.owner_password, name)) as db:
            await migrate(db)

    run(admin("ALTER ROLE agentzaaheen_app BYPASSRLS"))
    try:
        with pytest.raises(StoreError) as caught:
            run(body())
        assert caught.value.code is StoreErrorCode.FAILED
    finally:
        run(admin("ALTER ROLE agentzaaheen_app NOBYPASSRLS"))
        drop_database(test_db.server, name)


def test_sealed_secrets_table_has_no_place_for_plaintext(test_db: ScratchDb) -> None:
    async def body() -> dict[str, str]:
        conn = await asyncpg.connect(test_db.admin_url)
        try:
            rows = await conn.fetch(
                "SELECT column_name, data_type FROM information_schema.columns"
                " WHERE table_schema = 'agentzaaheen' AND table_name = 'sealed_secrets'"
            )
            return {row["column_name"]: row["data_type"] for row in rows}
        finally:
            await conn.close()

    assert run(body()) == {
        "tenant_id": "uuid",
        "project_id": "uuid",
        "connector": "text",
        "name": "text",
        "environment": "text",
        "format_version": "smallint",
        "master_key_id": "text",
        "wrapped_dek": "bytea",
        "ciphertext": "bytea",
        "updated_at": "timestamp with time zone",
        "expires_at": "timestamp with time zone",
        "access": "text",  # a fixed choice (CHECK), not free text
    }


def test_every_table_carries_a_tenant(test_db: ScratchDb) -> None:
    async def body() -> list[str]:
        conn = await asyncpg.connect(test_db.admin_url)
        try:
            rows = await conn.fetch(
                "SELECT t.table_name FROM information_schema.tables t"
                " WHERE t.table_schema = 'agentzaaheen' AND t.table_name <> 'schema_migrations'"
                " AND NOT EXISTS (SELECT 1 FROM information_schema.columns c WHERE c.table_schema ="
                " 'agentzaaheen'"
                " AND c.table_name = t.table_name AND c.column_name = 'tenant_id')"
            )
            return [row["table_name"] for row in rows]
        finally:
            await conn.close()

    assert run(body()) == []


def test_wrong_password_is_unavailable_and_leaks_nothing(test_db: ScratchDb) -> None:
    wrong = secrets.token_hex(8)
    bad = test_db.server.url("agentzaaheen_app_test", wrong, test_db.name)

    async def body() -> None:
        await Database.open(DatabaseSettings(dsn=SecretStr(bad), connect_timeout_s=5))

    with pytest.raises(StoreError) as caught:
        run(body())
    assert caught.value.code is StoreErrorCode.UNAVAILABLE
    assert wrong not in str(caught.value)


def test_nothing_listening_is_unavailable() -> None:
    url = f"postgresql://nobody:{secrets.token_hex(4)}@127.0.0.1:1/{uuid4().hex}"

    async def body() -> None:
        await Database.open(DatabaseSettings(dsn=SecretStr(url), connect_timeout_s=2))

    with pytest.raises(StoreError) as caught:
        run(body())
    assert caught.value.code is StoreErrorCode.UNAVAILABLE
