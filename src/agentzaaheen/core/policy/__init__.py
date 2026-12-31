"""The policy layer: the only door agents have to tools, and who may do what.

What it does:
    ``decide`` judges every agent tool call from server state only: kill
    switches, allowlist, permission ladder, split-run rule, budgets, argument
    and ownership checks. ``authorize`` judges human and operator requests by
    role, channel and passkey freshness. ``append``/``verify_chain`` keep the
    hash-chained audit log that records every decision. ``Ledger`` stores that
    chain in Postgres and re-verifies it; ``load_kill_switches`` reads the
    switches and fails closed to "stop everything".

Public interface:
    Everything in ``__all__`` below. The MCP proxy that calls ``decide``
    arrives in Phase 2.

How to test:
    ``uv run pytest tests/unit/test_policy_gate.py tests/unit/test_policy_access.py
    tests/unit/test_policy_audit.py``; the ledger needs the dev database:
    ``uv run pytest tests/integration/test_policy_ledger.py``

Must never:
    Let an LLM authorise anything; trust a target, permission or amount that
    came from model output; let anything above ``read`` execute without a
    human approval; allow by default when a check fails or is unknown.
"""

from agentzaaheen.core.policy.access import (
    ACCESS,
    BOARD_OPS,
    INCREASES_RISK,
    MEMBER_OPS,
    OWN_ACCOUNT_OPS,
    PEOPLE,
    REDUCES_RISK,
    STEP_UP_MAX_AGE,
    AccessDecision,
    Channel,
    Operation,
    Role,
    Rule,
    authorize,
)
from agentzaaheen.core.policy.agent_mcp_tools import (
    AgentMcpTools,
    GivenView,
    GiveVerdict,
    Giving,
    McpToolChoice,
    RunTools,
    give_purpose,
)
from agentzaaheen.core.policy.agents import (
    SKIPPED_REASONS,
    AgentControl,
    AgentVerdict,
    RunPermit,
    RunRefusal,
    RunsReport,
    SkippedRun,
    WorkspaceAgents,
)
from agentzaaheen.core.policy.alert_keys import (
    AlertKeysControl,
    AlertKeysStatus,
    AlertKeyStatus,
    AlertSetting,
    AlertValue,
    AlertVerdict,
)
from agentzaaheen.core.policy.audit import (
    GENESIS_HASH,
    AuditDraft,
    AuditEntry,
    AuditOutcome,
    ChainAnchor,
    ChainReport,
    append,
    verify_chain,
)
from agentzaaheen.core.policy.chats import ChatControl, ChatTurn, Conversation
from agentzaaheen.core.policy.claude_key import (
    ClaudeKeyControl,
    ClaudeKeyStatus,
    ClaudeKeyVerdict,
    key_problem,
)
from agentzaaheen.core.policy.cloud_chat import CloudChatConsent, NoticeVerdict, Provider
from agentzaaheen.core.policy.connection_import import ImportItem, ImportLine, KeyImport, import_purpose
from agentzaaheen.core.policy.connections import (
    AttemptLimiter,
    ConnectorControl,
    ConnectOutcome,
    ConnectPlan,
    ConnectVerdict,
    connect_purpose,
)
from agentzaaheen.core.policy.custom_mcp import RESERVED_NAMES, CustomMcpControl, McpVerdict
from agentzaaheen.core.policy.custom_mcp_calls import McpCaller, McpCallResult, McpCallVerdict
from agentzaaheen.core.policy.custom_plugins import CustomPluginControl, PluginSkill, PluginVerdict, Refusal
from agentzaaheen.core.policy.gate import (
    MAX_TOOLS_PER_AGENT,
    AgentPolicy,
    Budget,
    Decision,
    DenyReason,
    Effect,
    GateChecks,
    KillSwitches,
    ProjectPolicy,
    RunState,
    Target,
    ToolCall,
    audit_draft,
    decide,
)
from agentzaaheen.core.policy.identity import link_owner
from agentzaaheen.core.policy.ledger import Ledger, load_kill_switches
from agentzaaheen.core.policy.members import (
    INVITE_LIFETIME,
    InviteCode,
    InviteMade,
    MemberList,
    MemberRole,
    Members,
    MemberVerdict,
    PendingInvite,
    Person,
)
from agentzaaheen.core.policy.model_host_control import (
    HostDraft,
    HostSecrets,
    HostVerdict,
    ModelHostControl,
)
from agentzaaheen.core.policy.model_hosts import (
    HostSummary,
    JobAddress,
    ModelHosts,
    first_host,
    first_hosts,
    import_model_host,
    repoint_model_hosts,
)
from agentzaaheen.core.policy.model_key import (
    ModelKeyControl,
    ModelKeyStatus,
    ModelKeyVerdict,
    model_key_problem,
)
from agentzaaheen.core.policy.model_routes import (
    HostData,
    ModelHost,
    ModelRoutes,
    data_allowed,
    from_model_url,
    read_routes,
    resolve,
)
from agentzaaheen.core.policy.own_passkeys import (
    OwnPasskey,
    OwnPasskeys,
    PasskeyList,
    PasskeyVerdict,
)
from agentzaaheen.core.policy.passkey_approvals import PasskeyApprovals, PasskeyOverview, SignedStepUp
from agentzaaheen.core.policy.principal import (
    OTHER_USER,
    Principal,
    display_names,
    is_person,
    may_on_dashboard,
    owner_made,
    owner_of,
    principal_of,
)
from agentzaaheen.core.policy.proposals import (
    Decided,
    DecideVerdict,
    Proposals,
    ProposalView,
    action_purpose,
)
from agentzaaheen.core.policy.registry_control import (
    OUTSIDE_KINDS,
    Pending,
    RegistryControl,
    Standing,
    Verdict,
)
from agentzaaheen.core.policy.scout import STALE_AFTER, ScoutControl, ScoutVerdict
from agentzaaheen.core.policy.server_token import (
    ServerTokenControl,
    ServerTokenStatus,
    ServerTokenVerdict,
    ServiceToken,
    token_problem,
)
from agentzaaheen.core.policy.service_keys import (
    ServiceKeysControl,
    ServiceKeysStatus,
    ServiceKeyStatus,
    ServiceSetting,
    ServiceVerdict,
)
from agentzaaheen.core.policy.site_address import SavedSite, SiteAddressControl, SiteVerdict
from agentzaaheen.core.policy.standby import StandbyControl, StandbyVerdict
from agentzaaheen.core.policy.summaries import SummaryControl
from agentzaaheen.core.policy.tenant_settings import (
    DEFAULT_SETTINGS,
    SavedSettings,
    SettingsVerdict,
    TenantSettings,
    TenantSettingsControl,
    settings_problem,
)
from agentzaaheen.core.policy.timeline import (
    HEALTH_WORDS,
    TimelineControl,
    backend_change,
    health_change,
    site_change,
)
from agentzaaheen.core.policy.workspaces import Added, LifecycleVerdict, Removal, WorkspaceControl, slug_of

__all__ = [
    "ACCESS",
    "BOARD_OPS",
    "DEFAULT_SETTINGS",
    "GENESIS_HASH",
    "HEALTH_WORDS",
    "INCREASES_RISK",
    "INVITE_LIFETIME",
    "MAX_TOOLS_PER_AGENT",
    "MEMBER_OPS",
    "OTHER_USER",
    "OUTSIDE_KINDS",
    "OWN_ACCOUNT_OPS",
    "PEOPLE",
    "REDUCES_RISK",
    "RESERVED_NAMES",
    "SKIPPED_REASONS",
    "STALE_AFTER",
    "STEP_UP_MAX_AGE",
    "AccessDecision",
    "Added",
    "AgentControl",
    "AgentMcpTools",
    "AgentPolicy",
    "AgentVerdict",
    "AlertKeyStatus",
    "AlertKeysControl",
    "AlertKeysStatus",
    "AlertSetting",
    "AlertValue",
    "AlertVerdict",
    "AttemptLimiter",
    "AuditDraft",
    "AuditEntry",
    "AuditOutcome",
    "Budget",
    "ChainAnchor",
    "ChainReport",
    "Channel",
    "ChatControl",
    "ChatTurn",
    "ClaudeKeyControl",
    "ClaudeKeyStatus",
    "ClaudeKeyVerdict",
    "CloudChatConsent",
    "ConnectOutcome",
    "ConnectPlan",
    "ConnectVerdict",
    "ConnectorControl",
    "Conversation",
    "CustomMcpControl",
    "CustomPluginControl",
    "DecideVerdict",
    "Decided",
    "Decision",
    "DenyReason",
    "Effect",
    "GateChecks",
    "GiveVerdict",
    "GivenView",
    "Giving",
    "HostData",
    "HostDraft",
    "HostSecrets",
    "HostSummary",
    "HostVerdict",
    "ImportItem",
    "ImportLine",
    "InviteCode",
    "InviteMade",
    "JobAddress",
    "KeyImport",
    "KillSwitches",
    "Ledger",
    "LifecycleVerdict",
    "McpCallResult",
    "McpCallVerdict",
    "McpCaller",
    "McpToolChoice",
    "McpVerdict",
    "MemberList",
    "MemberRole",
    "MemberVerdict",
    "Members",
    "ModelHost",
    "ModelHostControl",
    "ModelHosts",
    "ModelKeyControl",
    "ModelKeyStatus",
    "ModelKeyVerdict",
    "ModelRoutes",
    "NoticeVerdict",
    "Operation",
    "OwnPasskey",
    "OwnPasskeys",
    "PasskeyApprovals",
    "PasskeyList",
    "PasskeyOverview",
    "PasskeyVerdict",
    "Pending",
    "PendingInvite",
    "Person",
    "PluginSkill",
    "PluginVerdict",
    "Principal",
    "ProjectPolicy",
    "ProposalView",
    "Proposals",
    "Provider",
    "Refusal",
    "RegistryControl",
    "Removal",
    "Role",
    "Rule",
    "RunPermit",
    "RunRefusal",
    "RunState",
    "RunTools",
    "RunsReport",
    "SavedSettings",
    "SavedSite",
    "ScoutControl",
    "ScoutVerdict",
    "ServerTokenControl",
    "ServerTokenStatus",
    "ServerTokenVerdict",
    "ServiceKeyStatus",
    "ServiceKeysControl",
    "ServiceKeysStatus",
    "ServiceSetting",
    "ServiceToken",
    "ServiceVerdict",
    "SettingsVerdict",
    "SignedStepUp",
    "SiteAddressControl",
    "SiteVerdict",
    "SkippedRun",
    "StandbyControl",
    "StandbyVerdict",
    "Standing",
    "SummaryControl",
    "Target",
    "TenantSettings",
    "TenantSettingsControl",
    "TimelineControl",
    "ToolCall",
    "Verdict",
    "WorkspaceAgents",
    "WorkspaceControl",
    "action_purpose",
    "append",
    "audit_draft",
    "authorize",
    "backend_change",
    "connect_purpose",
    "data_allowed",
    "decide",
    "display_names",
    "first_host",
    "first_hosts",
    "from_model_url",
    "give_purpose",
    "health_change",
    "import_model_host",
    "import_purpose",
    "is_person",
    "key_problem",
    "link_owner",
    "load_kill_switches",
    "may_on_dashboard",
    "model_key_problem",
    "owner_made",
    "owner_of",
    "principal_of",
    "read_routes",
    "repoint_model_hosts",
    "resolve",
    "settings_problem",
    "site_change",
    "slug_of",
    "token_problem",
    "verify_chain",
]
