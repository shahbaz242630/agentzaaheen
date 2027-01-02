"""Versioned schema migrations, applied in order, all-or-nothing, by the owner role.

Each migration is a Python file holding SQL text (the repo is code only, ADR-014).
The runner records every applied migration with a SHA-256 checksum. If a past
migration's text has changed, or the database is ahead of this code, it refuses.

The product was called Yaqzan until 25 Oct 2026. A database made before then
has its schema and app role under that name, and its migrations recorded with
the old text. :func:`migrate` upgrades it once (:data:`_UPGRADE`): it renames
the schema and the role, rewrites the functions (their bodies are stored as
text), and records each migration's new checksum where the old one matches the
same migration under the old name. Nothing else about the history may differ.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from agentzaaheen.core.store.db import Connection, Database
from agentzaaheen.core.store.errors import StoreError, StoreErrorCode
from agentzaaheen.core.store.migrations import (
    m0001_initial,
    m0002_revenue,
    m0003_key_expiry,
    m0004_registry_switches,
    m0005_passkeys,
    m0006_workspaces,
    m0007_agents,
    m0008_workspace_archive,
    m0009_workspace_sources,
    m0010_scout_runs,
    m0011_daily_summaries,
    m0012_model_calls,
    m0013_customer_name_prints,
    m0014_model_call_misses,
    m0015_model_call_tokens,
    m0016_run_starts,
    m0017_bookmarks,
    m0018_chat_records,
    m0019_custom_mcp,
    m0020_knowledge,
    m0021_custom_mcp_approval,
    m0022_agent_mcp_tools,
    m0023_action_decisions,
    m0024_custom_plugins,
    m0025_custom_plugin_approval,
    m0026_company_knowledge,
    m0027_knowledge_meaning,
    m0028_board_messages,
    m0029_board_channels,
    m0030_board_minutes,
    m0031_local_folders,
    m0032_folders_our_server,
    m0033_workspace_connectors,
    m0034_tenant_settings,
    m0035_users,
    m0036_people_by_id,
    m0037_model_hosts,
    m0038_several_passkeys,
    m0039_email_messages,
    m0041_outlook_mail,
    m0042_email_classifications,
    m0043_model_host_answered,
    m0044_agent_tool_grants,
    m0045_folder_host_tie,
    m0047_email_triage_settings,
    m0048_email_sends,
    m0049_invites,
    m0050_embedding_size,
    m0051_no_customer_names,
    m0052_email_report,
    m0053_site_address,
    m0054_email_sender_name,
    m0055_model_host_prices,
    m0056_email_retriage,
    m0057_timeline,
    m0058_agent_tasks,
    m0059_email_marks,
    m0060_chat_allow_grants,
    m0061_email_mark_undo,
    m0062_name_prints_remove,
    m0063_shared_mailboxes,
    m0064_agent_chains,
    m0065_chain_schedules,
    m0066_shared_mailbox_replies,
    m0067_chain_reviews,
    m0068_sender_own_app,
    m0069_person_reply_drafts,
    m0070_shared_mailbox_names,
    m0071_connector_assignments,
    m0072_lessons,
    m0073_lesson_advice,
    m0074_board_approvals,
    m0075_board_send_back,
    m0077_agent_schedules,
    m0078_project_setups,
    m0079_board_loop,
    m0080_publications,
    m0081_setup_lists,
    m0082_fact_sheets,
    m0083_task_sheets,
    m0084_longer_points,
)


@dataclass(frozen=True)
class Migration:
    """One schema step."""

    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        """SHA-256 of the SQL text, stored when the migration is applied."""
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, m0001_initial.NAME, m0001_initial.SQL),
    Migration(2, m0002_revenue.NAME, m0002_revenue.SQL),
    Migration(3, m0003_key_expiry.NAME, m0003_key_expiry.SQL),
    Migration(4, m0004_registry_switches.NAME, m0004_registry_switches.SQL),
    Migration(5, m0005_passkeys.NAME, m0005_passkeys.SQL),
    Migration(6, m0006_workspaces.NAME, m0006_workspaces.SQL),
    Migration(7, m0007_agents.NAME, m0007_agents.SQL),
    Migration(8, m0008_workspace_archive.NAME, m0008_workspace_archive.SQL),
    Migration(9, m0009_workspace_sources.NAME, m0009_workspace_sources.SQL),
    Migration(10, m0010_scout_runs.NAME, m0010_scout_runs.SQL),
    Migration(11, m0011_daily_summaries.NAME, m0011_daily_summaries.SQL),
    Migration(12, m0012_model_calls.NAME, m0012_model_calls.SQL),
    Migration(13, m0013_customer_name_prints.NAME, m0013_customer_name_prints.SQL),
    Migration(14, m0014_model_call_misses.NAME, m0014_model_call_misses.SQL),
    Migration(15, m0015_model_call_tokens.NAME, m0015_model_call_tokens.SQL),
    Migration(16, m0016_run_starts.NAME, m0016_run_starts.SQL),
    Migration(17, m0017_bookmarks.NAME, m0017_bookmarks.SQL),
    Migration(18, m0018_chat_records.NAME, m0018_chat_records.SQL),
    Migration(19, m0019_custom_mcp.NAME, m0019_custom_mcp.SQL),
    Migration(20, m0020_knowledge.NAME, m0020_knowledge.SQL),
    Migration(21, m0021_custom_mcp_approval.NAME, m0021_custom_mcp_approval.SQL),
    Migration(22, m0022_agent_mcp_tools.NAME, m0022_agent_mcp_tools.SQL),
    Migration(23, m0023_action_decisions.NAME, m0023_action_decisions.SQL),
    Migration(24, m0024_custom_plugins.NAME, m0024_custom_plugins.SQL),
    Migration(25, m0025_custom_plugin_approval.NAME, m0025_custom_plugin_approval.SQL),
    Migration(26, m0026_company_knowledge.NAME, m0026_company_knowledge.SQL),
    Migration(27, m0027_knowledge_meaning.NAME, m0027_knowledge_meaning.SQL),
    Migration(28, m0028_board_messages.NAME, m0028_board_messages.SQL),
    Migration(29, m0029_board_channels.NAME, m0029_board_channels.SQL),
    Migration(30, m0030_board_minutes.NAME, m0030_board_minutes.SQL),
    Migration(31, m0031_local_folders.NAME, m0031_local_folders.SQL),
    Migration(32, m0032_folders_our_server.NAME, m0032_folders_our_server.SQL),
    Migration(33, m0033_workspace_connectors.NAME, m0033_workspace_connectors.SQL),
    Migration(34, m0034_tenant_settings.NAME, m0034_tenant_settings.SQL),
    Migration(35, m0035_users.NAME, m0035_users.SQL),
    Migration(36, m0036_people_by_id.NAME, m0036_people_by_id.SQL),
    Migration(37, m0037_model_hosts.NAME, m0037_model_hosts.SQL),
    Migration(38, m0038_several_passkeys.NAME, m0038_several_passkeys.SQL),
    Migration(39, m0039_email_messages.NAME, m0039_email_messages.SQL),
    # 40 is taken by a slice built at the same time; versions only need to rise.
    Migration(41, m0041_outlook_mail.NAME, m0041_outlook_mail.SQL),
    Migration(42, m0042_email_classifications.NAME, m0042_email_classifications.SQL),
    Migration(43, m0043_model_host_answered.NAME, m0043_model_host_answered.SQL),
    Migration(44, m0044_agent_tool_grants.NAME, m0044_agent_tool_grants.SQL),
    Migration(45, m0045_folder_host_tie.NAME, m0045_folder_host_tie.SQL),
    # 46 is taken by a slice built at the same time; versions only need to rise.
    Migration(47, m0047_email_triage_settings.NAME, m0047_email_triage_settings.SQL),
    Migration(48, m0048_email_sends.NAME, m0048_email_sends.SQL),
    Migration(49, m0049_invites.NAME, m0049_invites.SQL),
    Migration(50, m0050_embedding_size.NAME, m0050_embedding_size.SQL),
    # 49 is taken by a slice built at the same time; versions only need to rise.
    Migration(51, m0051_no_customer_names.NAME, m0051_no_customer_names.SQL),
    Migration(52, m0052_email_report.NAME, m0052_email_report.SQL),
    Migration(53, m0053_site_address.NAME, m0053_site_address.SQL),
    Migration(54, m0054_email_sender_name.NAME, m0054_email_sender_name.SQL),
    Migration(55, m0055_model_host_prices.NAME, m0055_model_host_prices.SQL),
    Migration(56, m0056_email_retriage.NAME, m0056_email_retriage.SQL),
    Migration(57, m0057_timeline.NAME, m0057_timeline.SQL),
    Migration(58, m0058_agent_tasks.NAME, m0058_agent_tasks.SQL),
    Migration(59, m0059_email_marks.NAME, m0059_email_marks.SQL),
    Migration(60, m0060_chat_allow_grants.NAME, m0060_chat_allow_grants.SQL),
    Migration(61, m0061_email_mark_undo.NAME, m0061_email_mark_undo.SQL),
    Migration(62, m0062_name_prints_remove.NAME, m0062_name_prints_remove.SQL),
    Migration(63, m0063_shared_mailboxes.NAME, m0063_shared_mailboxes.SQL),
    Migration(64, m0064_agent_chains.NAME, m0064_agent_chains.SQL),
    Migration(65, m0065_chain_schedules.NAME, m0065_chain_schedules.SQL),
    Migration(66, m0066_shared_mailbox_replies.NAME, m0066_shared_mailbox_replies.SQL),
    Migration(67, m0067_chain_reviews.NAME, m0067_chain_reviews.SQL),
    Migration(68, m0068_sender_own_app.NAME, m0068_sender_own_app.SQL),
    Migration(69, m0069_person_reply_drafts.NAME, m0069_person_reply_drafts.SQL),
    Migration(70, m0070_shared_mailbox_names.NAME, m0070_shared_mailbox_names.SQL),
    Migration(71, m0071_connector_assignments.NAME, m0071_connector_assignments.SQL),
    Migration(72, m0072_lessons.NAME, m0072_lessons.SQL),
    Migration(73, m0073_lesson_advice.NAME, m0073_lesson_advice.SQL),
    Migration(74, m0074_board_approvals.NAME, m0074_board_approvals.SQL),
    Migration(75, m0075_board_send_back.NAME, m0075_board_send_back.SQL),
    # 76 was never used; versions only need to rise.
    Migration(77, m0077_agent_schedules.NAME, m0077_agent_schedules.SQL),
    Migration(78, m0078_project_setups.NAME, m0078_project_setups.SQL),
    Migration(79, m0079_board_loop.NAME, m0079_board_loop.SQL),
    Migration(80, m0080_publications.NAME, m0080_publications.SQL),
    Migration(81, m0081_setup_lists.NAME, m0081_setup_lists.SQL),
    Migration(82, m0082_fact_sheets.NAME, m0082_fact_sheets.SQL),
    Migration(83, m0083_task_sheets.NAME, m0083_task_sheets.SQL),
    Migration(84, m0084_longer_points.NAME, m0084_longer_points.SQL),
)
LATEST_VERSION = MIGRATIONS[-1].version

LEGACY_NAME = "yaqzan"  # the name before 25 Oct 2026
NAME = "agentzaaheen"

_UPGRADE = """
DO $upgrade$
DECLARE
    fn oid;
    definition text;
BEGIN
    IF to_regnamespace('yaqzan') IS NULL OR to_regnamespace('agentzaaheen') IS NOT NULL THEN
        RETURN;
    END IF;
    ALTER SCHEMA yaqzan RENAME TO agentzaaheen;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yaqzan_app')
        AND NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agentzaaheen_app') THEN
        ALTER ROLE yaqzan_app RENAME TO agentzaaheen_app;
    END IF;
    FOR fn IN
        SELECT p.oid FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'agentzaaheen' AND p.prokind IN ('f', 'p')
    LOOP
        definition := pg_get_functiondef(fn);
        IF position('yaqzan' IN definition) > 0 THEN
            EXECUTE replace(definition, 'yaqzan', 'agentzaaheen');
        END IF;
    END LOOP;
END
$upgrade$;
"""
_RECHECKSUM = "UPDATE agentzaaheen.schema_migrations SET checksum = $2 WHERE version = $1 AND checksum = $3"


def legacy_checksum(migration: Migration) -> str:
    """The checksum ``migration`` was recorded with when its text still said ``yaqzan``."""
    return hashlib.sha256(migration.sql.replace(NAME, LEGACY_NAME).encode("utf-8")).hexdigest()


_BOOTSTRAP = """
CREATE SCHEMA IF NOT EXISTS agentzaaheen;
CREATE TABLE IF NOT EXISTS agentzaaheen.schema_migrations (
    version    integer PRIMARY KEY,
    name       text NOT NULL,
    checksum   text NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
);
"""
_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended('agentzaaheen.migrate', 0))"
_APPLIED = "SELECT version, checksum FROM agentzaaheen.schema_migrations ORDER BY version"
_RECORD = "INSERT INTO agentzaaheen.schema_migrations (version, name, checksum) VALUES ($1, $2, $3)"


async def _applied(conn: Connection) -> dict[int, str]:
    return {row["version"]: row["checksum"] for row in await conn.fetch(_APPLIED)}


def check_history(applied: dict[int, str], migrations: tuple[Migration, ...] = MIGRATIONS) -> None:
    """Refuse if the database is ahead of this code or a past migration was edited."""
    known = {m.version: m for m in migrations}
    unknown = sorted(set(applied) - set(known))
    if unknown:
        raise StoreError(
            StoreErrorCode.SCHEMA_MISMATCH, f"database has migrations this code lacks: {unknown}"
        )
    for version, checksum in applied.items():
        if known[version].checksum != checksum:
            raise StoreError(
                StoreErrorCode.MIGRATION_CHANGED, f"migration {version} changed after it was applied"
            )


async def migrate(db: Database, migrations: tuple[Migration, ...] = MIGRATIONS) -> list[int]:
    """Apply every missing migration in one transaction; return the versions applied."""
    async with db.transaction() as conn:
        await conn.execute(_LOCK)
        await conn.execute(_UPGRADE)
        await conn.execute(_BOOTSTRAP)
        for migration in migrations:  # a database recorded under the old name: the same history, new text
            await conn.execute(_RECHECKSUM, migration.version, migration.checksum, legacy_checksum(migration))
        applied = await _applied(conn)
        check_history(applied, migrations)
        done: list[int] = []
        for migration in migrations:
            if migration.version in applied:
                continue
            await conn.execute(migration.sql)
            await conn.execute(_RECORD, migration.version, migration.name, migration.checksum)
            done.append(migration.version)
        return done


async def check_schema(db: Database, migrations: tuple[Migration, ...] = MIGRATIONS) -> None:
    """At start-up: refuse to run unless the database is exactly at this code's schema."""
    async with db.connection() as conn:
        exists = await conn.fetchval("SELECT to_regclass('agentzaaheen.schema_migrations') IS NOT NULL")
        applied = await _applied(conn) if exists else {}
    check_history(applied, migrations)
    missing = sorted({m.version for m in migrations} - set(applied))
    if missing:
        raise StoreError(StoreErrorCode.SCHEMA_MISMATCH, f"database is missing migrations {missing}")
