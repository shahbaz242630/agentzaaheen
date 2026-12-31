"""The database walls between tenants and workspaces (ADR-039, F17 slice 1).

Research 10a: four open-source AI apps leaked between users or tenants, almost
always through one query that forgot its filter. These tests hold Postgres
itself to the rule, whatever the query says:

- every table (but the migrations list) has a wall, enabled and forced;
- a query that names no tenant, or no workspace for a project-level table, is refused;
- a row written in workspace A is invisible from workspace B and from another
  tenant, in **every** table, even to a query with no filter at all;
- a row cannot be written into a workspace other than the one named.

A new table without a wall, or one this file forgot to fill, fails here.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import time, timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.policy import Ledger, first_host, health_change
from agentzaaheen.core.runner.chain_review import agent_schedule_actor
from agentzaaheen.core.sdk.publish import branch_name
from agentzaaheen.core.store import (
    Again,
    AgentChain,
    AgentChains,
    AgentMcpToolRows,
    AgentRows,
    AgentSchedule,
    AgentSchedules,
    AgentTask,
    AgentTasks,
    AllSealedSecrets,
    Assigned,
    Assignments,
    BoardFixes,
    Briefings,
    ChainLink,
    ChainReview,
    ChainReviews,
    ChainState,
    ChatRows,
    CompanyRows,
    Connections,
    CustomMcpRows,
    CustomPluginRows,
    DailySummaries,
    FactSheetRows,
    GivenMcpTool,
    IndexedFile,
    InviteRow,
    InviteRows,
    KillSwitchRows,
    KnowledgeRows,
    LocalFolders,
    McpCallRecord,
    McpCallRows,
    McpTest,
    McpToolRow,
    MissRow,
    ModelCallMisses,
    ModelCalls,
    ModelHostRows,
    NamePrints,
    NewAgent,
    NewPlugin,
    NewSheet,
    NoNamesRow,
    NoNamesRows,
    PasskeyRow,
    PasskeyRows,
    ProjectSetup,
    ProjectSetups,
    Records,
    RegistrySwitchRows,
    ResultDecision,
    RevenueRows,
    ReviewVerdict,
    RoleVersion,
    RoleVersionRows,
    RunStart,
    RunStarts,
    Scoped,
    ScoutRuns,
    SealedRow,
    SealedSecrets,
    SettingsRow,
    SlotKey,
    StoreError,
    StoreErrorCode,
    SwitchScope,
    TaskState,
    TenantSettingsRows,
    Timeline,
    WorkspaceRows,
    WorkspaceSettings,
    WorkspaceSources,
)
from agentzaaheen.core.store.board_settings import BOARD_ACTOR
from agentzaaheen.core.store.chat_allow import AllowGrant, ChatAllowRows
from agentzaaheen.core.store.db import _SET_SCOPE as SET_SCOPE  # the exact statement the store runs
from agentzaaheen.core.store.email import EmailMessages, start_in
from agentzaaheen.core.store.email_settings import EmailSettingsRows, TriageListsRow
from agentzaaheen.core.store.email_triage import Classification, EmailTriageRows
from agentzaaheen.core.store.tool_grants import ToolGrant, ToolGrantRows
from tests.fixtures.principals import OWNER
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_email_store import message as walled_email
from tests.integration.test_policy_ledger import draft
from tests.integration.test_store_board import board_post
from tests.integration.test_store_records import NOW, PROJECT, TENANT, action, event, finding, run_record
from tests.integration.test_store_registry_switches import CHAIRMAN, request
from tests.integration.test_store_revenue import AT, full_batch

OTHER_WORKSPACE = UUID("00000000-0000-4000-8000-0000000000bb")
OTHER_TENANT = UUID("00000000-0000-4000-8000-000000000002")

_TABLES = """
SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
    (SELECT count(*) FROM pg_policies p
        WHERE p.schemaname = 'agentzaaheen' AND p.tablename = c.relname) AS policies,
    EXISTS (SELECT 1 FROM information_schema.columns k WHERE k.table_schema = 'agentzaaheen'
        AND k.table_name = c.relname AND k.column_name = 'project_id'
        AND k.is_nullable = 'NO') AS per_workspace
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'agentzaaheen' AND c.relkind = 'r' AND c.relname <> 'schema_migrations'
ORDER BY c.relname
"""


def _tables(test_db: ScratchDb) -> list[asyncpg.Record]:
    async def body() -> list[asyncpg.Record]:
        conn = await asyncpg.connect(test_db.admin_url)
        try:
            return await conn.fetch(_TABLES)
        finally:
            await conn.close()

    return run(body())


async def _fill_board_fix(here: Scoped, agent_id: UUID) -> None:
    """The Board's own version (0079) of a scheduled result that both fixes left not right."""
    first = AgentTask(uuid4(), agent_id, "Daily.", agent_schedule_actor(agent_id), NOW, TaskState.QUEUED)
    await AgentTasks(here).add(first)
    reviews, last = ChainReviews(here), uuid4()
    for round_no in (1, 2, 3):
        last = uuid4()
        await reviews.add(
            ChainReview(
                last, None, first.task_id, first.task_id, NOW, ReviewVerdict.NEEDS_CHANGES, "Walled.",
                ("Walled.",), round=round_no, agent_id=agent_id,
            )
        )  # fmt: skip
        if round_no < 3:
            again = Again(first.task_id, round_no + 1)
            task = replace(first, task_id=uuid4(), asked_by=BOARD_ACTOR, again=again)
            await reviews.send_back(last, task, by=BOARD_ACTOR, at=NOW)
    await BoardFixes(here).start(last, read_outside=False, at=NOW)


async def _fill_publishing(here: Scoped, review_id: UUID) -> None:
    """A GitHub publisher and one publication of an accepted result (0080, ADR-SEC-024)."""
    await ChainReviews(here).decide(review_id, ResultDecision.ACCEPTED, by=CHAIRMAN, at=NOW)
    async with here.connection() as inside:
        await inside.execute(
            "INSERT INTO agentzaaheen.publishers (tenant_id, project_id, repo, folder, status, base, public,"
            " protection, checked_at, connected_by, connected_at, changed_by, changed_at, step_up_at)"
            " VALUES ($1, $2, 'owner/walled', 'posts', 'live', 'main', false, 'unknown', $3, $4, $3, $4, $3,"
            " $3)",
            TENANT, PROJECT, NOW, CHAIRMAN,
        )  # fmt: skip
        one = uuid4()
        await inside.execute(
            "INSERT INTO agentzaaheen.publications (tenant_id, project_id, publication_id, review_id, repo,"
            " public, base, branch, path, file_hash, untrusted, approved_by, approved_at, state)"
            " VALUES ($1, $2, $3, $4, 'owner/walled', false, 'main', $5, 'posts/a.md', $6, true, $7, $8,"
            " 'approved')",
            TENANT, PROJECT, one, review_id, branch_name(one), "a" * 64, uuid4(), NOW,
        )  # fmt: skip


async def _fill_every_table(url: str) -> None:  # noqa: PLR0915  # one row in every table, one after another
    """At least one row in every table, all in tenant ``TENANT``, workspace ``PROJECT``."""
    await add_workspaces(url, TENANT, PROJECT, OTHER_WORKSPACE)
    async with open_db(url) as db:
        here = db.scoped(TENANT, PROJECT)
        records = Records(here)
        await records.add_event(event())
        parent = run_record()
        await records.add_run(parent)
        await records.add_finding(finding(parent.id))
        proposal = action(parent.id)
        await records.add_action(proposal)
        await SealedSecrets(here).put(
            SealedRow(
                slot=SlotKey(TENANT, PROJECT, "paddle", "api_key", "production"),
                format_version=1,
                master_key_id="k1",
                wrapped_dek=b"d" * 60,
                ciphertext=b"c" * 29,
            )
        )
        await RevenueRows(here).save_batch(full_batch(), at=AT)
        await KillSwitchRows(db.scoped(TENANT)).set(
            SwitchScope.ALL, "", engaged=False, changed_by=CHAIRMAN, changed_at=NOW
        )
        await TenantSettingsRows(db.scoped(TENANT)).put(  # the tenant's own settings (white label A3)
            SettingsRow("Asia/Dubai", time(5), time(7), "monday", "Chairman", "Agent Zaaheen", CHAIRMAN, NOW),
            step_up_at=NOW,
        )
        await NoNamesRows(db.scoped(TENANT)).put(  # the owner's word that there are no customer names (0051)
            NoNamesRow("k1", f"user:{UUID(int=7)}", NOW), step_up_at=NOW
        )
        await Ledger(db, TENANT).record(draft(0))
        registry = RegistrySwitchRows(db.scoped(TENANT))
        asked = request()
        await registry.add_request(asked)
        await registry.approve(asked.id, by=CHAIRMAN, at=NOW, step_up_at=NOW)
        await PasskeyRows(db.scoped(TENANT)).add_first(
            PasskeyRow(
                credential_id=b"i" * 16,
                public_key=b"k" * 64,
                sign_count=0,
                created_by=CHAIRMAN,
                created_at=NOW,
            ),
        )
        # An invite into this workspace (0049): only its token's hash, behind the tenant wall.
        await InviteRows(db.scoped(TENANT)).add(
            InviteRow(
                invite_id=uuid4(),
                role="member",
                project_id=PROJECT,
                token_sha256=b"h" * 32,
                created_by="user:0f0f0f0f-0000-4000-8000-000000000001",
                created_at=NOW,
                expires_at=NOW + timedelta(hours=72),
            )
        )
        await RoleVersionRows(db.scoped(TENANT)).put(
            RoleVersion("monitoring", "f" * 64, {"ROLE.md": "# Monitoring"}, "read", NOW)
        )
        agents = AgentRows(here)
        agent_id = uuid4()
        await agents.add(NewAgent(agent_id, "monitoring", "f" * 64, "local-gemma", by=CHAIRMAN, at=NOW))
        await agents.put_settings(WorkspaceSettings(False, None, CHAIRMAN, NOW, None))
        await AgentTasks(here).add(  # a task given to that agent (0058)
            AgentTask(uuid4(), agent_id, "Find status pages.", CHAIRMAN, NOW, TaskState.QUEUED)
        )
        # A chain of two agents (ADR-049 slice b, 0064), and one run of it under way.
        await RoleVersionRows(db.scoped(TENANT)).put(
            RoleVersion("research", "e" * 64, {"ROLE.md": "# Research"}, "read", NOW)
        )
        second = uuid4()
        await agents.add(NewAgent(second, "research", "e" * 64, "local-gemma", by=CHAIRMAN, at=NOW))
        chain = AgentChain(
            uuid4(),
            "Walled chain",
            "Walled.",
            (agent_id, second),
            ChainState.ON,
            CHAIRMAN,
            NOW,
            CHAIRMAN,
            NOW,
            NOW,
        )
        await AgentChains(here).add(chain)
        # When a single agent starts by itself (0077): goes with its agent when the workspace is erased.
        await ProjectSetups(here).put(
            ProjectSetup(
                brief="A shop.", documents=("README.md",), set_by=CHAIRMAN, set_at=NOW, step_up_at=NOW
            )
        )
        await AgentSchedules(here).put(
            AgentSchedule(agent_id, "A standing task.", time(20, 0), 127, True, CHAIRMAN, NOW, NOW)
        )
        step = ChainLink(chain.chain_id, uuid4(), 0)
        first_step = AgentTask(uuid4(), agent_id, "Step 1.", CHAIRMAN, NOW, TaskState.QUEUED, chain=step)
        await AgentTasks(here).add_step(first_step)
        # The Board reviewer's note on a run of it (ADR-049 slice d, 0067).
        reviewed = ChainReview(
            uuid4(), chain.chain_id, uuid4(), first_step.task_id, NOW, ReviewVerdict.READY, "Walled."
        )
        await ChainReviews(here).add(reviewed)
        await _fill_board_fix(here, agent_id)
        await _fill_publishing(here, reviewed.review_id)
        await WorkspaceSources(here).connect_github("owner/walled", by=CHAIRMAN, at=NOW)
        # Which project a shared account's item belongs to, as the owner said (0071).
        await Assignments(here).add("healthchecks", "f" * 40, Assigned(by=CHAIRMAN, at=NOW, step_up_at=NOW))
        await ScoutRuns(here).start(
            uuid4(), repo="owner/walled", model="local-gemma", by=CHAIRMAN, at=NOW, stale_before=NOW
        )
        await DailySummaries(here).put(NOW.date(), {"walled": True}, made_at=NOW)
        await FactSheetRows(here).put(  # 0081
            NewSheet(uuid4(), NOW.date(), NOW, {"walled": True}, None, {"walled": True})
        )
        await Timeline(here).add(health_change(NOW, None, "ok"))
        await Briefings(db.scoped(TENANT)).open(NOW.date(), title="Briefing", message="Walled.", made_at=NOW)
        await ModelCalls(db.scoped(TENANT)).add("heads", "claude-opus-5-5", 1, at=NOW)
        await ModelCallMisses(db.scoped(TENANT)).add(
            MissRow(NOW, "heads", "heads", "claude-opus-5-5", "model.declined", None, "run-1")
        )
        await NamePrints(here).add({("single", bytes(32))}, key_id="names-1", at=NOW)
        started = RunStart(uuid4(), uuid4(), "monitoring", "f" * 64, NOW, NOW + timedelta(minutes=1))
        await RunStarts(here).open(started)
        moved = run_record(agent=str(uuid4()))  # an agent run moves a bookmark (F11 slice 4)
        await records.end_run(  # with a message-board post (F14)
            moved, [], {"uptime.state": "up"}, moved_at=NOW, messages=[board_post(moved.id)]
        )
        await ChatRows(here).add(  # a chat turn and its conversation (F19)
            lambda _conversation, _turn: (b"sealed question", b"sealed answer"),
            model_id="gemma-local",
            from_sample=False,
            at=NOW,
            idle_after=timedelta(hours=3),
        )
        servers, server_id = CustomMcpRows(db.scoped(TENANT)), uuid4()
        await servers.add(  # a custom MCP server (ADR-041), approved, one tool given, one call kept (F20)
            server_id, "walled", "https://mcp.example.com/", added_by=CHAIRMAN, added_at=NOW
        )
        await servers.record_test(
            server_id,
            McpTest(NOW, "mcp.listed", "Walled", (McpToolRow("search", "Search."),), 0, "a" * 64),
        )
        await servers.approve(server_id, fingerprint="a" * 64, read_only=("search",), by=CHAIRMAN, at=NOW)
        given = GivenMcpTool(agent_id, server_id, "search", "read", "a" * 64, CHAIRMAN, NOW, NOW)
        await AgentMcpToolRows(here).give(given)
        # A built-in tool a person gave the agent with a passkey (ADR-045 E4).
        await ToolGrantRows(here).give(ToolGrant(agent_id, "email.draft", CHAIRMAN, NOW, NOW))
        # A chat action a person always allowed, with their passkey (ADR-SEC-019, 0060).
        await ChatAllowRows(here, board=False).give(
            AllowGrant(
                uuid4(), OWNER.actor, "test.note", "first", uuid4(), NOW, NOW, NOW + timedelta(days=30)
            ),
            audit=Ledger(db, TENANT).chained(draft(0)),
        )
        await McpCallRows(db.scoped(TENANT)).add(
            McpCallRecord(
                uuid4(), server_id, uuid4(), "search", NOW, "mcp_call.done", None, True, False, 2, None, 5
            )
        )
        await KnowledgeRows(here).replace("README.md", "a" * 40, [("Walled", "A passage.")], at=NOW)  # F12
        await CompanyRows(db.scoped(TENANT)).replace(  # our own documents, the Board only (F12 slice 2)
            "docs/a.md", "a" * 40, [("Walled", "A passage.")], at=NOW
        )
        review = {"name": "walled-tools", "fingerprint": "b" * 64, "layout": "claude", "files": []}
        await CustomPluginRows(db.scoped(TENANT)).add(  # an uploaded plugin, for review only (ADR-041 4a)
            NewPlugin(uuid4(), "walled-tools", "claude", "b" * 64, 0, review), added_by=CHAIRMAN, added_at=NOW
        )
        folders, folder_id = (
            LocalFolders(here),
            uuid4(),
        )  # a laptop folder, its words, one unblocked file (F18)
        await folders.add(folder_id, short_id=folder_id.hex[:8], path=r"C:\Walled", setting="local_only",
                          at=NOW, signed_at=NOW)  # fmt: skip
        await folders.replace_index(
            folder_id, [IndexedFile("a.md", "walled words", 12)], {"state": "ready"}, at=NOW
        )
        await folders.unblock(folder_id, ".env", signed_at=NOW)
        await Connections(here).upsert(  # a connector the workspace connected itself (F21)
            "stripe", settings={}, probe_codes=["probe.read_ok"], probed_at=NOW, by=CHAIRMAN, at=NOW
        )
        async with here.connection() as inside:  # a connected mailbox (ADR-045 E1), reading shared ones too
            await start_in(inside, here, "gmail", address="support@example.com", since=NOW, history_id="1",
                           shared_read=True)  # fmt: skip
            await inside.execute(  # and one shared mailbox listed on it (0063, ADR-SEC-020)
                "INSERT INTO agentzaaheen.email_shared_mailboxes (tenant_id, project_id, connector, address,"
                " since, added_by, added_at) VALUES ($1, $2, 'gmail', 'help@example.com', $3, $4, $3)",
                TENANT, PROJECT, NOW, CHAIRMAN,
            )  # fmt: skip
        await EmailMessages(here).save_poll(  # and one email read from it
            "gmail", [walled_email()], history_id="2", code="email.read_ok", at=NOW, audit=None
        )
        [waiting] = await EmailTriageRows(here).waiting("gmail")  # and its class on the ladder (E3)
        walled_class = Classification(
            waiting.id,
            "L4",
            "attachment",
            ("severe.attachment",),
            "rules-only",
            "triage.rules_only",
            None,
            NOW,
        )
        await EmailTriageRows(here).save(walled_class)
        await EmailSettingsRows(here).save(  # and the workspace's triage lists (0047)
            TriageListsRow(("vip@example.com",), ("thanks",), ("en",), CHAIRMAN, NOW), before=None
        )
        async with here.connection() as inside:  # a sender beside the mailbox and one send (0048)
            await inside.execute(
                "INSERT INTO agentzaaheen.email_senders (tenant_id, project_id, connector, address, status,"
                " connected_by, connected_at, changed_by, changed_at)"
                " VALUES ($1, $2, 'gmail', 'support@example.com', 'live', $3, $4, $3, $4)",
                TENANT, PROJECT, CHAIRMAN, NOW,
            )  # fmt: skip
            await inside.execute(
                "INSERT INTO agentzaaheen.email_sends (tenant_id, project_id, action_id, connector, email_id,"
                " thread_ref, recipient_hash, content_hash, approved_by, approved_at, state)"
                " VALUES ($1, $2, $3, 'gmail', $4, 't1', $5, $5, $6, $7, 'approved')",
                TENANT, PROJECT, proposal.id, waiting.id, "a" * 64, uuid4(), NOW,
            )  # fmt: skip
            await inside.execute(  # and a person's mark on that email (0059)
                "INSERT INTO agentzaaheen.email_marks (tenant_id, project_id, message_id, mark, marked_by,"
                " marked_at) VALUES ($1, $2, $3, 'dealt_with', $4, $5)",
                TENANT, PROJECT, waiting.id, CHAIRMAN, NOW,
            )  # fmt: skip
            lesson = uuid4()  # and a lesson learned from it, its evidence and one use (0072, ADR-050)
            await inside.execute(
                "INSERT INTO agentzaaheen.lessons (tenant_id, project_id, id, kind, group_hash, category,"
                " rule_ids, text, trust, status, proposed_at, updated_at) VALUES ($1, $2, $3,"
                " 'email.not_important', $4, 'other', '{}', 'Emails like this were marked Not important.',"
                " 'trusted', 'candidate', $5, $5)",
                TENANT, PROJECT, lesson, "b" * 64, NOW,
            )  # fmt: skip
            await inside.execute(
                "INSERT INTO agentzaaheen.lesson_evidence (tenant_id, project_id, lesson_id, message_id,"
                " marked_by, marked_at) VALUES ($1, $2, $3, $4, $5, $6)",
                TENANT, PROJECT, lesson, waiting.id, CHAIRMAN, NOW,
            )  # fmt: skip
            await inside.execute(
                "INSERT INTO agentzaaheen.lesson_uses (tenant_id, project_id, lesson_id, message_id, outcome,"
                " by, at) VALUES ($1, $2, $3, $4, 'dismissed', $5, $6)",
                TENANT, PROJECT, lesson, waiting.id, CHAIRMAN, NOW,
            )  # fmt: skip
            work = uuid4()  # a lesson from corrected work, its evidence and a run it was given to (0073)
            await inside.execute(
                "INSERT INTO agentzaaheen.lessons (tenant_id, project_id, id, kind, group_hash, applies_to,"
                " text, trust, status, proposed_at, updated_at) VALUES ($1, $2, $3, 'draft.rejected', $4,"
                " 'role:monitoring', 'Drafts like this were turned down.', 'trusted', 'active', $5, $5)",
                TENANT, PROJECT, work, "c" * 64, NOW,
            )  # fmt: skip
            await inside.execute(
                "INSERT INTO agentzaaheen.lesson_work_evidence (tenant_id, project_id, lesson_id, action_id,"
                " by, at) VALUES ($1, $2, $3, $4, $5, $6)",
                TENANT, PROJECT, work, proposal.id, CHAIRMAN, NOW,
            )  # fmt: skip
            await inside.execute(
                "INSERT INTO agentzaaheen.lesson_work_evidence (tenant_id, project_id, lesson_id, review_id,"
                " by, at) VALUES ($1, $2, $3, $4, $5, $6)",
                TENANT, PROJECT, work, reviewed.review_id, CHAIRMAN, NOW,
            )  # fmt: skip
            await inside.execute(
                "INSERT INTO agentzaaheen.lesson_runs (tenant_id, project_id, lesson_id, run_id, at)"
                " VALUES ($1, $2, $3, $4, $5)",
                TENANT, PROJECT, work, started.run_id, NOW,
            )  # fmt: skip
        host, jobs = first_host(  # the tenant's first model host and its jobs (ADR-046)
            "http://127.0.0.1:8766", private=True, search=False, now=NOW
        )
        await ModelHostRows(db.scoped(TENANT)).import_first(host, jobs, Ledger(db, TENANT).chained(draft(1)))
    conn = await connect_as(url, TENANT, PROJECT)  # what left the laptop: no app writer yet (slices 2-3)
    try:
        await conn.execute(
            "INSERT INTO agentzaaheen.left_laptop (id, tenant_id, project_id, folder_short_id, kind,"
            " destination, why, approved_by, scan, at) VALUES ($1, $2, $3, 'abcdef12', 'folder_status',"
            " 'our_server', 'folder.status', 'user:chairman', 'clean', $4)",
            uuid4(),
            TENANT,
            PROJECT,
            NOW,
        )
    finally:
        await conn.close()


async def _count(url: str, table: str, tenant: UUID, workspace: UUID | None) -> int:
    conn = await connect_as(url, tenant, workspace)
    try:
        # No WHERE clause on purpose: the wall alone decides what is seen. Names come from the catalog.
        return int(await conn.fetchval(f"SELECT count(*) FROM agentzaaheen.{table}"))  # noqa: S608
    finally:
        await conn.close()


def test_every_table_has_a_wall_that_is_on_and_forced(test_db: ScratchDb) -> None:
    tables = _tables(test_db)
    assert len(tables) >= 16  # the check below would pass vacuously if this found nothing
    missing = [
        row["relname"]
        for row in tables
        if not (row["relrowsecurity"] and row["relforcerowsecurity"] and row["policies"] >= 1)
    ]
    assert missing == []


def test_a_row_in_one_workspace_is_invisible_everywhere_else(test_db: ScratchDb) -> None:
    run(_fill_every_table(test_db.app_url))
    seen: dict[str, tuple[int, int, int]] = {}
    for row in _tables(test_db):
        table = row["relname"]
        own = run(_count(test_db.app_url, table, TENANT, PROJECT if row["per_workspace"] else None))
        next_door = (
            run(_count(test_db.app_url, table, TENANT, OTHER_WORKSPACE)) if row["per_workspace"] else 0
        )
        stranger = run(_count(test_db.app_url, table, OTHER_TENANT, PROJECT))
        seen[table] = (own, next_door, stranger)
    empty = sorted(t for t, (own, _, _) in seen.items() if own == 0)
    assert empty == []  # every table was filled, so the zeros below mean something
    leaks = {t: counts for t, counts in seen.items() if counts[1] or counts[2]}
    assert leaks == {}


def test_a_query_that_names_no_tenant_is_refused(test_db: ScratchDb) -> None:
    run(_fill_every_table(test_db.app_url))

    async def count_without_a_tenant(table: str) -> None:
        conn = await asyncpg.connect(test_db.app_url)
        try:
            await conn.fetchval(f"SELECT count(*) FROM agentzaaheen.{table}")  # noqa: S608  # name from the catalog
        finally:
            await conn.close()

    allowed = []
    for row in _tables(test_db):
        try:
            run(count_without_a_tenant(row["relname"]))
            allowed.append(row["relname"])
        except asyncpg.InsufficientPrivilegeError:
            pass
    assert allowed == []


def test_a_project_table_needs_a_workspace_too(test_db: ScratchDb) -> None:
    run(_fill_every_table(test_db.app_url))
    per_workspace = [row["relname"] for row in _tables(test_db) if row["per_workspace"]]
    assert len(per_workspace) >= 9
    allowed = []
    for table in per_workspace:
        try:
            run(_count(test_db.app_url, table, TENANT, None))
            allowed.append(table)
        except asyncpg.InsufficientPrivilegeError:
            pass
    assert allowed == []


def test_a_row_cannot_be_written_into_another_workspace(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, PROJECT, OTHER_WORKSPACE))

    async def body() -> None:
        async with open_db(test_db.app_url) as db, db.scoped(PROJECT).connection() as conn:
            await conn.execute(
                "INSERT INTO agentzaaheen.source_syncs (tenant_id, project_id, source, last_attempt_at)"
                " VALUES ($1, $2, 'paddle', now())",
                TENANT,
                OTHER_WORKSPACE,
            )

    with pytest.raises(StoreError) as caught:
        run(body())
    assert caught.value.code is StoreErrorCode.DENIED


def test_a_row_cannot_be_written_for_another_tenant(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db, db.scoped(TENANT).connection() as conn:
            await conn.execute(
                "INSERT INTO agentzaaheen.kill_switches (tenant_id, scope, ref, engaged, changed_by,"
                " changed_at)"
                " VALUES ($1, 'all', '', true, 'user:chairman', now())",
                OTHER_TENANT,
            )

    with pytest.raises(StoreError) as caught:
        run(body())
    assert caught.value.code is StoreErrorCode.DENIED


def test_a_row_needs_a_workspace_that_exists(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT))
    unknown = uuid4()

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await RevenueRows(db.scoped(TENANT, unknown)).mark_attempt("paddle", at=NOW)

    with pytest.raises(StoreError) as caught:
        run(body())
    assert caught.value.code is StoreErrorCode.REJECTED


def test_the_scope_setting_itself_ends_with_its_transaction(test_db: ScratchDb) -> None:
    """The first of two layers: the setting is transaction-local (the pool's reset is the second)."""

    async def body() -> tuple[str | None, str | None]:
        conn = await asyncpg.connect(test_db.app_url)
        try:
            async with conn.transaction():
                await conn.execute(SET_SCOPE, str(TENANT), str(PROJECT))
            return (
                await conn.fetchval("SELECT current_setting('app.tenant_id', true)"),
                await conn.fetchval("SELECT current_setting('app.workspace_id', true)"),
            )
        finally:
            await conn.close()

    assert run(body()) == ("", "")


def test_the_scope_ends_with_its_transaction(test_db: ScratchDb) -> None:
    """A pooled connection handed back must not keep the last borrower's tenant."""
    run(_fill_every_table(test_db.app_url))

    async def body() -> int:
        async with open_db(test_db.app_url, max_size=1) as db:
            async with db.scoped(PROJECT).connection() as conn:
                await conn.fetchval("SELECT count(*) FROM agentzaaheen.events")
            async with db.connection() as conn:  # the very same connection, no scope named
                return int(await conn.fetchval("SELECT count(*) FROM agentzaaheen.events"))

    with pytest.raises(StoreError) as caught:
        run(body())
    assert caught.value.code is StoreErrorCode.DENIED


def test_tenant_wide_key_reads_cover_every_workspace_and_only_this_tenant(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, PROJECT, OTHER_WORKSPACE))
    run(add_workspaces(test_db.app_url, OTHER_TENANT, PROJECT))

    def sealed(tenant: UUID, workspace: UUID) -> SealedRow:
        return SealedRow(
            slot=SlotKey(tenant, workspace, "paddle", "api_key", "production"),
            format_version=1,
            master_key_id="old",
            wrapped_dek=b"d" * 60,
            ciphertext=b"c" * 29,
            expires_at=NOW + timedelta(days=30),
        )

    async def body() -> tuple[set[tuple[UUID, UUID]], set[tuple[UUID, UUID]]]:
        async with open_db(test_db.app_url) as db:
            for tenant, workspace in ((TENANT, PROJECT), (TENANT, OTHER_WORKSPACE), (OTHER_TENANT, PROJECT)):
                await SealedSecrets(db.scoped(tenant, workspace)).put(sealed(tenant, workspace))
            keys = AllSealedSecrets(db.scoped(TENANT))
            dated = {(d.slot.tenant_id, d.slot.project_id) for d in await keys.dates()}
            stale = {(r.slot.tenant_id, r.slot.project_id) for r in await keys.not_under_key("new")}
            return dated, stale

    dated, stale = run(body())
    assert dated == stale == {(TENANT, PROJECT), (TENANT, OTHER_WORKSPACE)}


def test_workspaces_list_only_their_own_tenant(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, PROJECT, OTHER_WORKSPACE))
    run(add_workspaces(test_db.app_url, OTHER_TENANT, uuid4()))

    async def body() -> set[UUID]:
        async with open_db(test_db.app_url) as db:
            return {w.workspace_id for w in await WorkspaceRows(db.scoped(TENANT)).workspaces()}

    assert run(body()) == {PROJECT, OTHER_WORKSPACE}


def test_workspaces_are_listed_in_the_order_they_were_added(test_db: ScratchDb) -> None:
    first, second, third = (UUID(f"00000000-0000-4000-8000-0000000000{n}") for n in ("c3", "a1", "b2"))
    run(add_workspaces(test_db.app_url, TENANT, first, second, third))

    async def body() -> list[UUID]:
        async with open_db(test_db.app_url) as db:
            return [w.workspace_id for w in await WorkspaceRows(db.scoped(TENANT)).workspaces()]

    assert run(body()) == [first, second, third]


_ARCHIVE = """
UPDATE agentzaaheen.workspaces SET state = 'archived', state_changed_by = 'user:chairman',
    step_up_at = now() - interval '1 minute' WHERE workspace_id = $1
"""


def test_deleting_a_workspace_for_good_empties_every_workspace_table(test_db: ScratchDb) -> None:
    # Every table with a workspace column, read from the catalog: a new table that the erase function
    # forgets fails here (agent_mcp_tools was forgotten from migration 0022 until 0028).
    per_workspace = [r["relname"] for r in _tables(test_db) if r["per_workspace"]]
    run(_fill_every_table(test_db.admin_url))

    async def body() -> dict[str, int]:
        conn = await connect_as(test_db.app_url, TENANT, PROJECT)
        try:
            async with conn.transaction():
                await conn.execute(_ARCHIVE, PROJECT)
                await conn.execute(
                    "SELECT agentzaaheen.erase_workspace($1, 'user:chairman', now(), now())", PROJECT
                )
        finally:
            await conn.close()
        admin = await asyncpg.connect(test_db.admin_url)
        try:
            left: dict[str, int] = {}
            for t in per_workspace:  # names come from the catalog, never from outside
                sql = f"SELECT count(*) FROM agentzaaheen.{t} WHERE project_id = $1"  # noqa: S608
                left[t] = int(await admin.fetchval(sql, PROJECT))
            return left
        finally:
            await admin.close()

    left = run(body())
    assert "board_messages" in left
    assert "agent_mcp_tools" in left
    assert "agent_tool_grants" in left
    assert "agent_chains" in left
    assert "agent_schedules" in left
    assert "project_setups" in left
    assert "chain_reviews" in left
    assert "board_fixes" in left
    assert "publishers" in left
    assert "publications" in left
    assert "connector_assignments" in left
    assert "lessons" in left
    assert "lesson_evidence" in left
    assert "lesson_uses" in left
    assert "lesson_work_evidence" in left
    assert "lesson_runs" in left
    assert "chat_allow_grants" in left
    assert "email_shared_mailboxes" in left
    assert "email_triage_settings" in left
    assert "email_senders" in left
    assert "email_sends" in left
    assert {t: n for t, n in left.items() if n} == {}
