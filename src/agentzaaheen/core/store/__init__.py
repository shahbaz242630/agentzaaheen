"""The store: Postgres access for every other core module (schema, migrations, repositories).

What it does:
    Holds one connection pool (:class:`Database`), applies versioned migrations
    (:func:`migrate`, :func:`check_schema`) and saves/loads the SDK records,
    audit rows, sealed credentials, kill-switch state, registry switches
    and requests (ADR-030), the passkey (ADR-SEC-007), the revenue mirror
    (subscriptions, payments, refunds), each collector's sync state, the
    tenants and workspaces (archived, brought back or deleted for good, and the
    GitHub repository each reads, the scout's runs and checked advice, and each
    workspace's daily summaries, its fact sheets, the Board's morning briefings and its
    timeline of what changed and when, the tasks given to its agents (worked
    in the background), what each
    Claude call cost, and our customers' names as keyed fingerprints only),
    and each workspace's agents, switch and cap with
    the frozen role versions they run (ADR-039), and each agent run's start
    (F11), and the custom MCP servers the Chairman added with their last
    test (ADR-041), and each tenant's own settings (time zone, briefing
    times, meeting day, names; white label A3), and its users and their
    memberships (ADR-042) and the invites that bring people in (ADR-042
    slice 4). Every table has a ``tenant_id`` and sits
    behind a database wall (row-level security, forced): each transaction
    names its tenant, and for project-level tables its workspace, through
    :meth:`Database.scoped`; one that names none is refused. The app connects
    as a member of the ``agentzaaheen_app`` role, which may not update or delete
    audit rows and cannot get round the walls.

Public interface:
    Everything in ``__all__`` below. Errors leave as :class:`StoreError` with a
    reason code and never carry row values.

How to test:
    Start the throwaway dev database, then run the integration tests:
    ``uv run python -m tools.dev_db up`` and ``uv run pytest tests/integration``.

Must never:
    Format values into SQL; import the vault, the policy layer or any other
    core module except the SDK; store a plaintext secret; be bypassed (no other
    module reads tables directly); query a tenant table outside ``Database.scoped``.
"""

from agentzaaheen.core.store.agent_chains import AgentChain, AgentChains, ChainState
from agentzaaheen.core.store.agent_mcp_tools import (
    AgentMcpToolRows,
    FailureCount,
    GivenMcpTool,
    McpCallRecord,
    McpCallRows,
)
from agentzaaheen.core.store.agent_schedules import AgentSchedule, AgentSchedules
from agentzaaheen.core.store.agent_tasks import (
    TASK_DECLINED,
    TASK_INTERRUPTED,
    TASK_NOT_CONNECTED,
    Again,
    AgentTask,
    AgentTasks,
    ChainLink,
    TaskState,
    Waiting,
)
from agentzaaheen.core.store.agents import (
    AgentChange,
    AgentRow,
    AgentRows,
    NewAgent,
    Permission,
    RoleChange,
    RoleVersion,
    RoleVersionRows,
    WorkspaceSettings,
)
from agentzaaheen.core.store.assignments import AllAssignments, Assigned, Assignments
from agentzaaheen.core.store.audit import AuditRow, AuditRows
from agentzaaheen.core.store.board import (
    EMAIL_REPORT,
    LEGACY_PERSON,
    MAX_MESSAGE_CHARS,
    MAX_REPORT_CHARS,
    SECRETARY,
    THREAD_CLOSED,
    THREAD_TURNS,
    Board,
    BoardChannel,
    BoardKind,
    BoardMessage,
    BoardWeek,
    by_person,
)
from agentzaaheen.core.store.board_fixes import BoardFix, BoardFixes
from agentzaaheen.core.store.bookmarks import MAX_BOOKMARKS, Bookmarks
from agentzaaheen.core.store.chain_reviews import (
    MAX_SEND_BACKS,
    ChainReview,
    ChainReviews,
    ResultDecision,
    ReviewVerdict,
    SendBack,
)
from agentzaaheen.core.store.chats import MAX_TURNS, ChatRows, ChatThread, KeptTurn, SealedTurn, Sealer
from agentzaaheen.core.store.connections import AllConnections, ConnectionRow, Connections
from agentzaaheen.core.store.custom_mcp import (
    MAX_SERVERS,
    CustomMcpRow,
    CustomMcpRows,
    McpApproval,
    McpTest,
    McpToolRow,
)
from agentzaaheen.core.store.custom_plugins import (
    CustomPluginRow,
    CustomPluginRows,
    NewPlugin,
    PluginApproval,
)
from agentzaaheen.core.store.db import Database, DatabaseSettings, Scoped
from agentzaaheen.core.store.errors import StoreError, StoreErrorCode
from agentzaaheen.core.store.fact_sheets import FactSheetRows, NewSheet, SheetRow
from agentzaaheen.core.store.folders import FolderRow, HostTie, IndexedFile, LeftLaptop, LeftRow, LocalFolders
from agentzaaheen.core.store.invites import InviteRole, InviteRow, InviteRows, Joiner
from agentzaaheen.core.store.knowledge import (
    COMPANY,
    PRODUCTS,
    CompanyRows,
    Kept,
    KnowledgeRows,
    Passage,
    Shelf,
    Tally,
)
from agentzaaheen.core.store.migrations import LATEST_VERSION, MIGRATIONS, Migration, check_schema, migrate
from agentzaaheen.core.store.model_call_misses import MissRow, ModelCallMisses
from agentzaaheen.core.store.model_calls import CallRow, CallTokens, ModelCalls
from agentzaaheen.core.store.model_hosts import (
    HostAuth,
    HostFindings,
    HostKind,
    HostTrust,
    HostUse,
    ModelHostRow,
    ModelHostRows,
    ModelJob,
    RemoveOutcome,
)
from agentzaaheen.core.store.name_prints import AllNamePrints, NamePrints
from agentzaaheen.core.store.no_customer_names import NoNamesRow, NoNamesRows
from agentzaaheen.core.store.passkeys import MAX_ACTIVE as MAX_PASSKEYS
from agentzaaheen.core.store.passkeys import PasskeyRow, PasskeyRows, Recovered
from agentzaaheen.core.store.project_setups import ProjectSetup, ProjectSetups
from agentzaaheen.core.store.records import MAX_PAGE, AgentRun, Records
from agentzaaheen.core.store.registry_switches import (
    ItemKind,
    RegistrySwitchRows,
    RequestRow,
    RequestStatus,
    SwitchRow,
)
from agentzaaheen.core.store.revenue import MAX_ROWS, RevenueRows, SyncState
from agentzaaheen.core.store.run_starts import RUN_INTERRUPTED, MissedRun, RunCalls, RunStart, RunStarts
from agentzaaheen.core.store.scorecard import JobTask, JobTasks
from agentzaaheen.core.store.scout import INTERRUPTED, ScoutRun, ScoutRuns
from agentzaaheen.core.store.sealed import (
    Access,
    AllSealedSecrets,
    CredentialDates,
    SealedRow,
    SealedSecrets,
    SlotKey,
)
from agentzaaheen.core.store.summaries import (
    BriefingRow,
    Briefings,
    BriefingState,
    DailySummaries,
    SummaryRow,
)
from agentzaaheen.core.store.switches import EngagedSwitch, KillSwitchRows, SwitchScope
from agentzaaheen.core.store.team_findings import MAX_TEAM_FINDINGS, TeamFinding, TeamFindings
from agentzaaheen.core.store.tenant_settings import SettingsRow, TenantSettingsRows
from agentzaaheen.core.store.timeline import (
    BACKEND_CHANGED,
    HEALTH_CHANGED,
    SITE_DOWN,
    SITE_UP,
    Change,
    Timeline,
)
from agentzaaheen.core.store.users import (
    IDENTITY,
    LEGACY_ACTOR,
    LEGACY_OWNER_ID,
    OWNER_LINKED,
    MembershipRow,
    UserRow,
    UserRows,
)
from agentzaaheen.core.store.workspaces import (
    Archived,
    StateChange,
    WorkspaceLifecycle,
    WorkspaceRow,
    WorkspaceRows,
    WorkspaceSources,
)

__all__ = [
    "BACKEND_CHANGED",
    "COMPANY",
    "EMAIL_REPORT",
    "HEALTH_CHANGED",
    "IDENTITY",
    "INTERRUPTED",
    "LATEST_VERSION",
    "LEGACY_ACTOR",
    "LEGACY_OWNER_ID",
    "LEGACY_PERSON",
    "MAX_BOOKMARKS",
    "MAX_MESSAGE_CHARS",
    "MAX_PAGE",
    "MAX_PASSKEYS",
    "MAX_REPORT_CHARS",
    "MAX_ROWS",
    "MAX_SEND_BACKS",
    "MAX_SERVERS",
    "MAX_TEAM_FINDINGS",
    "MAX_TURNS",
    "MIGRATIONS",
    "OWNER_LINKED",
    "PRODUCTS",
    "RUN_INTERRUPTED",
    "SECRETARY",
    "SITE_DOWN",
    "SITE_UP",
    "TASK_DECLINED",
    "TASK_INTERRUPTED",
    "TASK_NOT_CONNECTED",
    "THREAD_CLOSED",
    "THREAD_TURNS",
    "Access",
    "Again",
    "AgentChain",
    "AgentChains",
    "AgentChange",
    "AgentMcpToolRows",
    "AgentRow",
    "AgentRows",
    "AgentRun",
    "AgentSchedule",
    "AgentSchedules",
    "AgentTask",
    "AgentTasks",
    "AllAssignments",
    "AllConnections",
    "AllNamePrints",
    "AllSealedSecrets",
    "Archived",
    "Assigned",
    "Assignments",
    "AuditRow",
    "AuditRows",
    "Board",
    "BoardChannel",
    "BoardFix",
    "BoardFixes",
    "BoardKind",
    "BoardMessage",
    "BoardWeek",
    "Bookmarks",
    "BriefingRow",
    "BriefingState",
    "Briefings",
    "CallRow",
    "CallTokens",
    "ChainLink",
    "ChainReview",
    "ChainReviews",
    "ChainState",
    "Change",
    "ChatRows",
    "ChatThread",
    "CompanyRows",
    "ConnectionRow",
    "Connections",
    "CredentialDates",
    "CustomMcpRow",
    "CustomMcpRows",
    "CustomPluginRow",
    "CustomPluginRows",
    "DailySummaries",
    "Database",
    "DatabaseSettings",
    "EngagedSwitch",
    "FactSheetRows",
    "FailureCount",
    "FolderRow",
    "GivenMcpTool",
    "HostAuth",
    "HostFindings",
    "HostKind",
    "HostTie",
    "HostTrust",
    "HostUse",
    "IndexedFile",
    "InviteRole",
    "InviteRow",
    "InviteRows",
    "ItemKind",
    "JobTask",
    "JobTasks",
    "Joiner",
    "Kept",
    "KeptTurn",
    "KillSwitchRows",
    "KnowledgeRows",
    "LeftLaptop",
    "LeftRow",
    "LocalFolders",
    "McpApproval",
    "McpCallRecord",
    "McpCallRows",
    "McpTest",
    "McpToolRow",
    "MembershipRow",
    "Migration",
    "MissRow",
    "MissedRun",
    "ModelCallMisses",
    "ModelCalls",
    "ModelHostRow",
    "ModelHostRows",
    "ModelJob",
    "NamePrints",
    "NewAgent",
    "NewPlugin",
    "NewSheet",
    "NoNamesRow",
    "NoNamesRows",
    "Passage",
    "PasskeyRow",
    "PasskeyRows",
    "Permission",
    "PluginApproval",
    "ProjectSetup",
    "ProjectSetups",
    "Records",
    "Recovered",
    "RegistrySwitchRows",
    "RemoveOutcome",
    "RequestRow",
    "RequestStatus",
    "ResultDecision",
    "RevenueRows",
    "ReviewVerdict",
    "RoleChange",
    "RoleVersion",
    "RoleVersionRows",
    "RunCalls",
    "RunStart",
    "RunStarts",
    "Scoped",
    "ScoutRun",
    "ScoutRuns",
    "SealedRow",
    "SealedSecrets",
    "SealedTurn",
    "Sealer",
    "SendBack",
    "SettingsRow",
    "SheetRow",
    "Shelf",
    "SlotKey",
    "StateChange",
    "StoreError",
    "StoreErrorCode",
    "SummaryRow",
    "SwitchRow",
    "SwitchScope",
    "SyncState",
    "Tally",
    "TaskState",
    "TeamFinding",
    "TeamFindings",
    "TenantSettingsRows",
    "Timeline",
    "UserRow",
    "UserRows",
    "Waiting",
    "WorkspaceLifecycle",
    "WorkspaceRow",
    "WorkspaceRows",
    "WorkspaceSettings",
    "WorkspaceSources",
    "by_person",
    "check_schema",
    "migrate",
]
