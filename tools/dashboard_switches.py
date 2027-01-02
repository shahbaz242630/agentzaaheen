"""The dashboard's registry switches on this laptop, kept in the laptop database (ADR-030, F06 slice 2b).

``tools.dashboard --switches`` uses :func:`connect` before anything is read: it
sets up the laptop database (``tools.laptop_db``) and says how every item
stands, so a connector that is switched off is not read at all. While the
dashboard runs, :class:`LaptopSwitches` serves the Customize page's switches
and the passkey approvals (ADR-SEC-007), and tells the chat, before every
question, what it may use. Its connection pool opens on first use, inside the
web server's own event loop; the passkey's open challenges live with it, in
memory, for the life of the dashboard.

There is one tenant on the laptop: :data:`LAPTOP_TENANT`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import SecretStr

from agentzaaheen.core.api.agents import (
    DashboardAgents,
    GiveToolIn,
    RoleChoice,
    SwitchIn,
    ToolChoiceOut,
    ToolIn,
    WorkspaceAgentsOut,
)
from agentzaaheen.core.api.board import PostIn
from agentzaaheen.core.api.custom_mcp import DashboardCustomMcp
from agentzaaheen.core.api.custom_plugins import DashboardCustomPlugins
from agentzaaheen.core.api.email_drafts import DraftStep, EmailDraftDesk, EmailDraftsOut
from agentzaaheen.core.api.principal import acting, current
from agentzaaheen.core.api.registry import DashboardSwitches, PasskeyStatus, RegistryPage, Use
from agentzaaheen.core.api.removal import DashboardRemoval
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.auth import Site
from agentzaaheen.core.broker import ChatSeal
from agentzaaheen.core.llm_gateway import (
    ChatModel,
    HeldNames,
    Inspect,
    KeyedPrinter,
    NameKey,
    NameSource,
    SpendLedger,
    StoreBook,
    ToolCall,
    claude_lines,
)
from agentzaaheen.core.net import call_tool, check_mcp_url, list_tools
from agentzaaheen.core.policy import (
    Added,
    AgentControl,
    AgentMcpTools,
    AgentVerdict,
    AuditDraft,
    AuditOutcome,
    Channel,
    ChatControl,
    ClaudeKeyControl,
    ClaudeKeyStatus,
    ClaudeKeyVerdict,
    Conversation,
    CustomMcpControl,
    CustomPluginControl,
    Decided,
    DecideVerdict,
    GiveVerdict,
    HostSummary,
    Ledger,
    LifecycleVerdict,
    McpCaller,
    McpVerdict,
    Members,
    ModelHost,
    ModelHostControl,
    ModelKeyControl,
    ModelKeyStatus,
    ModelKeyVerdict,
    OwnPasskeys,
    PasskeyApprovals,
    PluginSkill,
    PluginVerdict,
    Principal,
    Proposals,
    ProposalView,
    Refusal,
    RegistryControl,
    Removal,
    RunsReport,
    ScoutControl,
    ServerTokenControl,
    ServerTokenStatus,
    ServerTokenVerdict,
    ServiceToken,
    Standing,
    SummaryControl,
    Verdict,
    WorkspaceAgents,
    WorkspaceControl,
    owner_made,
    owner_of,
)
from agentzaaheen.core.policy.agent_schedules import AgentScheduleControl
from agentzaaheen.core.policy.chain_results import ChainResults
from agentzaaheen.core.policy.chains import ChainControl
from agentzaaheen.core.policy.chat_allow import (
    ActionKind,
    AllowVerdict,
    Answer,
    Answered,
    ChatAllowControl,
    GrantView,
    Outcome,
)
from agentzaaheen.core.policy.email_settings import ChangeVerdict, EmailSettingsControl, SettingsView
from agentzaaheen.core.policy.folders import FolderControl, PrivateHost
from agentzaaheen.core.policy.model_host_control import HostOpener, HostSecrets
from agentzaaheen.core.policy.model_test import HostTestLimit, Probe
from agentzaaheen.core.policy.reply_names import NoNamesRead
from agentzaaheen.core.policy.site_address import SiteAddressControl
from agentzaaheen.core.policy.tenant_settings import TenantSettingsControl
from agentzaaheen.core.policy.tool_grants import GrantVerdict, ToolGrants
from agentzaaheen.core.registry import Kind, PluginUpload, Registry
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.runner import Runner, WorkspaceTools
from agentzaaheen.core.runner.chairman_board import ChairmanBoard, ChairmanPost
from agentzaaheen.core.runner.door import ToolRun
from agentzaaheen.core.runner.team_shown import MAX_TEAM
from agentzaaheen.core.scheduler import Schedule, read_schedule
from agentzaaheen.core.sdk import SourceError, SourceErrorCode, ToolSpec
from agentzaaheen.core.sdk.email_triage import TriageSettings
from agentzaaheen.core.store import (
    AgentChains,
    AgentRow,
    AgentRun,
    AgentSchedules,
    AgentTasks,
    AllNamePrints,
    Board,
    BoardMessage,
    ChainReviews,
    CompanyRows,
    CustomMcpRow,
    CustomPluginRow,
    Database,
    DatabaseSettings,
    EngagedSwitch,
    KeptTurn,
    KillSwitchRows,
    KnowledgeRows,
    ModelCallMisses,
    ModelCalls,
    Records,
    StoreError,
    TeamFinding,
    TeamFindings,
    WorkspaceRow,
    WorkspaceRows,
)
from agentzaaheen.core.store.tool_grants import ToolGrant
from agentzaaheen.core.vault import Keyring
from tools import laptop_db
from tools.vault_key import (
    CLAUDE_WORKSPACE,
    claude_slot,
    mcp_key_slot,
    model_host_slot,
    model_key_slot,
    server_token_slot,
)

LAPTOP_TENANT = laptop_db.LAPTOP_TENANT
INSPECTOR = "system:board-inspection"  # who looked when no person is known (a fresh install with no owner)
START_LAPTOP_DB = "uv run python -m tools.laptop_db up"

Prepare = Callable[[], Awaitable[SecretStr | None]]


@dataclass(frozen=True)
class Connected:
    """The laptop database as the dashboard starts: where it is, how every item stands, its workspaces.

    ``slugs`` is every project address the install has used (archived ones too), which the local
    lists given at start may name; ``repos`` is the GitHub repository each active project reads.
    A fresh install has only its own workspace, so both start empty of projects (white label, G4).
    """

    url: SecretStr
    standing: Standing
    workspaces: tuple[WorkspaceRow, ...]
    slugs: frozenset[str] = field(default_factory=frozenset)
    repos: Mapping[str, str] = field(default_factory=dict)


def connect(registry: Registry, prepare: Prepare = laptop_db.prepare) -> Connected | None:
    """The laptop database, how every item stands now, and its workspaces; ``None`` (after saying why)."""

    async def read() -> Connected | None:
        url = await prepare()
        if url is None:
            return None
        db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=1))
        try:
            standing = await RegistryControl(db, LAPTOP_TENANT, registry).standing()
            rows = WorkspaceRows(db.scoped(LAPTOP_TENANT))
            workspaces = await rows.workspaces()
            active = {w.slug for w in workspaces}
            saved = await WorkspaceControl(db, LAPTOP_TENANT, datetime.now).repos()  # archived ones too
            repos = {slug: repo for slug, repo in saved.items() if slug in active}
            return Connected(url, standing, tuple(workspaces), frozenset(await rows.slugs()), repos)
        finally:
            await db.close()

    try:
        found = asyncio.run(read())
    except StoreError as exc:
        print(f"dashboard: the laptop database could not be used ({exc.code.value}).")
        return None
    if found is None:
        print(f"dashboard: the laptop database is not running. Start it with: {START_LAPTOP_DB}")
    return found


async def _no_probe(host: ModelHost, secrets: HostSecrets | None) -> Probe:
    """Until the dashboard says how the Test reaches a host, nothing is sent (refused as an address)."""
    del host, secrets
    raise SourceError(
        SourceErrorCode.REFUSED, "the model host Test is not wired here", detail_code="net.blocked"
    )


def off_connectors(standing: Standing, registry: Registry) -> frozenset[str]:
    """The connectors that are not on, so they are not read."""
    return frozenset(c.id for c in registry.connectors) - standing.on(Kind.CONNECTOR)


class _LaptopPrints:
    """Every workspace's name prints, read from the laptop database only when asked (opening it then)."""

    def __init__(self, database: Callable[[], Awaitable[Database]]) -> None:
        self._database = database

    async def made_with(self, key_id: str) -> set[tuple[str, bytes]]:
        """Every ``(kind, print)`` made with ``key_id``, across the tenant's workspaces."""
        return await AllNamePrints((await self._database()).scoped(LAPTOP_TENANT)).made_with(key_id)


class LaptopSwitches:
    """The Customize page's switches and the chat's view of them, over one lazily opened pool."""

    def __init__(  # noqa: PLR0913  # the database, what exists, where it is used, the time, the passkey site
        self,
        url: SecretStr,
        registry: Registry,
        uses: Callable[[], Mapping[str, Mapping[str, Use]]],  # asked on each read of the Customize page
        clock: Callable[[], datetime],
        *,
        site: Site,
        enrol_code: str | None = None,
        recover_user: UUID | None = None,
        keep_others: bool = False,
        first_run: bool = False,
        library: RoleLibrary | None = None,
        keyring: Keyring | None = None,
        tools: Mapping[str, ToolSpec] | None = None,
        tool_runs: Mapping[str, ToolRun] | None = None,
        names: NameKey | KeyedPrinter | None = None,
        chat_kinds: Sequence[ActionKind] = (),
    ) -> None:
        self._chat_kinds = tuple(chat_kinds)  # what the chat may ask to do (ADR-SEC-019; none by default)
        self._chat_allow: ChatAllowControl | None = None
        self._tools = dict(tools or {})  # every tool an agent run may name (F11)
        self._tool_runs = dict(tool_runs or {})  # how the read tools an asked agent may use run (F15)
        # The customer-name key in use now (G24): every leak check reads through it, so a key made from the
        # Customize page counts at once, with no restart. A bare printer (tests, tools) is held the same way.
        self.name_key = names if isinstance(names, NameKey) else NameKey(names)
        # The owner's word that there are no customer names (8 Dec 2026), read fresh for each email reply.
        self.no_names = NoNamesRead(self.database, LAPTOP_TENANT, self.name_key)
        self._settings = DatabaseSettings(dsn=url, min_size=1, max_size=4)
        self._library = library or RoleLibrary((), ())
        self._agents: DashboardAgents | None = None
        self._agent_control: AgentControl | None = None
        self._removal: DashboardRemoval | None = None
        self._workspaces: WorkspaceControl | None = None
        self._scout: ScoutControl | None = None
        self._summaries: SummaryControl | None = None
        self._chats: ChatControl | None = None
        self._claude_key: ClaudeKeyControl | None = None
        self._server_token: ServerTokenControl | None = None
        self._model_key: ModelKeyControl | None = None
        self._tenant_settings: TenantSettingsControl | None = None
        self._site_address: SiteAddressControl | None = None
        self._own_passkeys: OwnPasskeys | None = None
        self._members: Members | None = None
        self._custom_mcp: DashboardCustomMcp | None = None
        self._mcp_control: CustomMcpControl | None = None
        self._custom_plugins: DashboardCustomPlugins | None = None
        self._plugin_control: CustomPluginControl | None = None
        self._mcp_tools: AgentMcpTools | None = None
        self._proposals: Proposals | None = None
        self._tool_grants: ToolGrants | None = None
        self._email_settings: EmailSettingsControl | None = None
        self._email_drafts: EmailDraftDesk | None = None
        self._keyring = keyring
        self._site = site
        self._enrol_code = enrol_code
        self._recover_user = recover_user  # --recover-owner USER_ID: whose account the code recovers
        self._keep_others = keep_others  # --keep-other-passkeys: recovery revokes none of theirs
        self._first_run = first_run  # the first passkey with no code while none exists (ADR-SEC-015)
        self._registry = registry
        self._uses = uses
        self._clock = clock
        self._switches: DashboardSwitches | None = None
        self._passkeys: PasskeyApprovals | None = None
        self._ledger: Ledger | None = None
        self._opening: asyncio.Lock | None = None
        self._db: Database | None = None
        self._folders: FolderControl | None = None
        self._model_hosts: ModelHostControl | None = None
        self._host_opener: HostOpener | None = None
        self._folder_host: PrivateHost | None = None
        self._test_limit = HostTestLimit()  # 5 tests per 10 minutes, for the life of the dashboard

    async def _open(self) -> DashboardSwitches:
        if self._opening is None:
            self._opening = asyncio.Lock()
        async with self._opening:
            if self._switches is None:
                db = self._db = await Database.open(self._settings)
                self._ledger = Ledger(db, LAPTOP_TENANT)
                control = RegistryControl(db, LAPTOP_TENANT, self._registry)
                passkeys = self._passkeys = PasskeyApprovals(
                    db,
                    LAPTOP_TENANT,
                    control,
                    self._site,
                    enrol_code=self._enrol_code,
                    clock=self._clock,
                    first_run=self._first_run,
                    recover_user=self._recover_user,
                    keep_others=self._keep_others,
                )
                self._switches = DashboardSwitches(control, passkeys, self._registry, self._uses, self._clock)
                agents = self._agent_control = AgentControl(db, LAPTOP_TENANT, self._library, self._clock)
                self._workspaces = WorkspaceControl(db, LAPTOP_TENANT, self._clock)
                self._removal = DashboardRemoval(self._workspaces, passkeys)
                self._scout = ScoutControl(db, LAPTOP_TENANT, self._clock)
                self._summaries = SummaryControl(db, LAPTOP_TENANT, self._clock)
                # The Board's chat is kept in Agent Zaaheen's own workspace, apart from its project chat.
                self._chats = ChatControl(
                    db, LAPTOP_TENANT, CLAUDE_WORKSPACE, ChatSeal(LAPTOP_TENANT, self._keyring), self._clock
                )
                self._claude_key = ClaudeKeyControl(
                    db,
                    LAPTOP_TENANT,
                    CLAUDE_WORKSPACE,
                    slot=claude_slot(db, self._keyring),
                    passkeys=passkeys,
                    clock=self._clock,
                )
                self._server_token = ServerTokenControl(
                    db,
                    LAPTOP_TENANT,
                    CLAUDE_WORKSPACE,
                    slot=server_token_slot(db, self._keyring),
                    passkeys=passkeys,
                    clock=self._clock,
                )
                self._model_key = ModelKeyControl(
                    db,
                    LAPTOP_TENANT,
                    CLAUDE_WORKSPACE,
                    slot=model_key_slot(db, self._keyring),
                    passkeys=passkeys,
                    clock=self._clock,
                )
                # A custom MCP server may not take the id of anything the registry already has (ADR-041).
                taken = [
                    item.id for group in (self._registry.connectors, self._registry.skills) for item in group
                ]
                taken += [plugin.id for plugin in self._registry.plugins]
                keyring = self._keyring
                mcp = self._mcp_control = CustomMcpControl(
                    db,
                    LAPTOP_TENANT,
                    taken=taken,
                    check_address=check_mcp_url,
                    tester=list_tools,
                    keys=lambda server_id: mcp_key_slot(db, keyring, server_id),
                    key_workspace=CLAUDE_WORKSPACE,
                    passkeys=passkeys,
                )
                self._custom_mcp = DashboardCustomMcp(mcp, self._clock)
                # An uploaded plugin is kept for review only; it may not take a plugin's name we have.
                plugins = self._plugin_control = CustomPluginControl(
                    db, LAPTOP_TENANT, taken=[p.id for p in self._registry.plugins], passkeys=passkeys
                )
                self._custom_plugins = DashboardCustomPlugins(plugins, self._clock)
                # The custom MCP tools the Chairman gives agents, called only through a run's door.
                held = HeldNames(AllNamePrints(db.scoped(LAPTOP_TENANT)), self.name_key)
                caller = McpCaller(
                    db,
                    LAPTOP_TENANT,
                    keys=lambda server_id: mcp_key_slot(db, keyring, server_id),
                    names=held,
                    lister=list_tools,
                    calling=call_tool,
                    clock=self._clock,
                )
                self._mcp_tools = AgentMcpTools(
                    db, LAPTOP_TENANT, passkeys=passkeys, caller=caller, clock=self._clock
                )
                self._agents = DashboardAgents(agents, passkeys, self._library, self._mcp_tools)
                # The Chairman's decision on what agents proposed; an approved one is sent once (F20 3b-2a).
                self._proposals = Proposals(
                    db,
                    LAPTOP_TENANT,
                    passkeys=passkeys,
                    tools=self._mcp_tools,
                    caller=caller,
                    clock=self._clock,
                )
                # Email drafts (ADR-045 E4): an agent drafts only once a person gave it email.draft with a
                # passkey; owners and admins read, edit, reject or copy the drafts. Nothing is sent.
                self._tool_grants = ToolGrants(db, LAPTOP_TENANT, passkeys=passkeys, clock=self._clock)
                self._email_settings = EmailSettingsControl(
                    db, LAPTOP_TENANT, passkeys=passkeys, clock=self._clock
                )
                # The chat asks before it acts (ADR-SEC-019): the Board's grants live in Agent Zaaheen's own
                # workspace, like its chat records.
                self._chat_allow = ChatAllowControl(
                    db,
                    LAPTOP_TENANT,
                    CLAUDE_WORKSPACE,
                    kinds=self._chat_kinds,
                    passkeys=passkeys,
                    clock=self._clock,
                )
                self._email_drafts = EmailDraftDesk(
                    self.database,
                    LAPTOP_TENANT,
                    names=held,
                    clock=self._clock,
                    name_check=lambda: self.name_key.on,
                    no_names=self.no_names,  # an empty list holds every draft unless the owner confirmed
                )
        return self._switches

    async def _agents_now(self) -> DashboardAgents:
        await self._open()
        if self._agents is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._agents

    # ---- the Agents tab (ADR-039, F17 slice 3): the same passkey and challenges as Customize

    def roles(self) -> tuple[RoleChoice, ...]:
        """The role library."""
        return DashboardAgents.roles_of(self._library)

    async def view(self, workspace: WorkspaceRow) -> WorkspaceAgentsOut:
        """A workspace's agents, switch and cap."""
        return await (await self._agents_now()).view(workspace)

    async def runs_report(self, workspace: WorkspaceRow, since: datetime) -> RunsReport:
        """A workspace's agent runs since ``since`` that did not run or were skipped (its daily summary)."""
        return await (await self._agents_now()).runs_report(workspace, since)

    async def runner(
        self, model: ChatModel | None, *, workspace_tools: WorkspaceTools | None = None
    ) -> Runner:
        """The runner every agent run and built-in job starts through (F11), with ``model``.

        ``workspace_tools`` adds a workspace's own tools to asked agents' runs (its folders, F18 slice 3b).
        """
        await self._open()
        if self._db is None or self._agent_control is None:  # pragma: no cover  # _open always sets them
            raise RuntimeError("the laptop database is not open")
        names = HeldNames(AllNamePrints(self._db.scoped(LAPTOP_TENANT)), self.name_key)
        return Runner(
            self._db,
            LAPTOP_TENANT,
            self._agent_control,
            self._tools,
            self._clock,
            model=model,
            names=names,
            tool_runs=self._tool_runs,
            mcp_tools=self._mcp_tools,
            workspace_tools=workspace_tools,
            grants=self._granted,
        )

    async def _granted(self, workspace_id: UUID, agent_id: UUID) -> frozenset[str]:
        """The built-in tools a person gave this agent (email.draft), asked before each run."""
        return await (await self.tool_grants()).granted(workspace_id, agent_id)

    async def chain_control(self) -> ChainControl:
        """Agent chains (ADR-049 slice b): made, changed, resumed and removed with a passkey."""
        await self._open()
        if self._db is None or self._passkeys is None:  # pragma: no cover  # _open always sets them
            raise RuntimeError("the laptop database is not open")
        return ChainControl(self._db, LAPTOP_TENANT, passkeys=self._passkeys, clock=self._clock)

    async def agent_schedule_control(self) -> AgentScheduleControl:
        """When single agents start by themselves (0077): set with a passkey."""
        await self._open()
        if self._db is None or self._passkeys is None:  # pragma: no cover  # _open always sets them
            raise RuntimeError("the laptop database is not open")
        return AgentScheduleControl(self._db, LAPTOP_TENANT, passkeys=self._passkeys, clock=self._clock)

    async def chain_results(self) -> ChainResults:
        """Chain results and their Board reviews (ADR-049 slice d): listed, and accepted or set aside."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return ChainResults(self._db, LAPTOP_TENANT, clock=self._clock)

    async def tool_grants(self) -> ToolGrants:
        """Built-in tool grants (opens the database on first use)."""
        await self._open()
        if self._tool_grants is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._tool_grants

    async def email_settings(self) -> EmailSettingsControl:
        """A project's email triage lists (opens the database on first use)."""
        await self._open()
        if self._email_settings is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._email_settings

    async def chat_allow(self) -> ChatAllowControl:
        """The chat's Deny / Allow once / Always allow (opens the database on first use)."""
        await self._open()
        if self._chat_allow is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._chat_allow

    async def email_drafts(self) -> EmailDraftDesk:
        """The email drafts page (opens the database on first use)."""
        await self._open()
        if self._email_drafts is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._email_drafts

    async def name_source(self) -> NameSource:
        """Our customers' names for an approved reply's leak check (ADR-SEC-002), read fresh at each send.

        The key is asked at each read, not now: a key turned on after the sender was made counts at once
        (G24), and with none the list is ``None``, so nothing is sent. The database opens only when read.
        """
        return HeldNames(_LaptopPrints(self.database), self.name_key)

    async def passkey_signer(self) -> PasskeyApprovals:
        """The passkeys that sign one exact change, a person's own (opens the database on first use)."""
        return await self._passkeys_now()

    async def agent_control(self) -> AgentControl:
        """The agents' rules (opens the database on first use): asking an agent checks may_run first."""
        await self._open()
        if self._agent_control is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._agent_control

    async def agent_runs(self, workspace_id: UUID, agent_id: UUID) -> list[AgentRun]:
        """An agent's newest runs with their findings, behind its workspace's wall (the Agents tab)."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return await Records(self._db.scoped(LAPTOP_TENANT, workspace_id)).agent_runs(str(agent_id))

    async def runs_by_id(self, workspace_id: UUID, run_ids: Sequence[UUID]) -> list[AgentRun]:
        """These runs with their findings (a task's answers), behind its workspace's wall."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return await Records(self._db.scoped(LAPTOP_TENANT, workspace_id)).runs_by_id(run_ids)

    async def agent_tasks(self, workspace_id: UUID) -> AgentTasks:
        """A workspace's tasks given to its agents (0058), behind its wall; the workspace from a door."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return AgentTasks(self._db.scoped(LAPTOP_TENANT, workspace_id))

    async def agent_chains(self, workspace_id: UUID) -> AgentChains:
        """A workspace's agent chains (0064), behind its wall; the workspace from a door."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return AgentChains(self._db.scoped(LAPTOP_TENANT, workspace_id))

    async def agent_schedules(self, workspace_id: UUID) -> AgentSchedules:
        """A workspace's agents' own schedules (0077), behind its wall; the workspace from a door."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return AgentSchedules(self._db.scoped(LAPTOP_TENANT, workspace_id))

    async def chain_reviews(self, workspace_id: UUID) -> ChainReviews:
        """A workspace's chain results' Board reviews (0067), behind its wall; the workspace from a task."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return ChainReviews(self._db.scoped(LAPTOP_TENANT, workspace_id))

    async def run_customer_side(self, workspace_id: UUID, run_id: UUID) -> bool:
        """Whether what a task's run wrote may hold customer words, by its notes (a chain's hand-over)."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return await Board(self._db.scoped(LAPTOP_TENANT, workspace_id)).run_customer_side(run_id)

    async def team_found(self, workspace: WorkspaceRow, ids: Sequence[UUID]) -> list[TeamFinding]:
        """The findings a reviewed run was shown, by their ids, behind its workspace's wall (the reviewer)."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        rows = TeamFindings(self._db.scoped(LAPTOP_TENANT, workspace.workspace_id))
        return await rows.by_ids(ids, limit=MAX_TEAM)

    async def record(self, draft: AuditDraft) -> None:
        """Append one decision to the audit log (a task given to an agent)."""
        await self._open()
        if self._ledger is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        await self._ledger.record(draft)

    async def agents_doing(self, workspace: WorkspaceRow, role_id: str) -> list[AgentRow]:
        """A workspace's agents of ``role_id`` that are switched on (the ones a schedule wakes)."""
        await self._open()
        if self._agent_control is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return await self._agent_control.doing(workspace.workspace_id, role_id)

    async def stop_switches(self) -> list[EngagedSwitch]:
        """Every stop switch that is on (the briefing names each one, F11)."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return await KillSwitchRows(self._db.scoped(LAPTOP_TENANT)).engaged()

    async def give(self, workspace: WorkspaceRow, role_id: str) -> AgentVerdict:
        """Give a workspace an agent."""
        return await (await self._agents_now()).give(workspace, role_id)

    async def set_agent(
        self, workspace: WorkspaceRow, agent_id: UUID, change: SwitchIn, credential: dict[str, Any] | None
    ) -> AgentVerdict:
        """Change one agent."""
        return await (await self._agents_now()).set_agent(workspace, agent_id, change, credential)

    async def update_role(
        self, workspace: WorkspaceRow, agent_id: UUID, version: str, credential: dict[str, Any] | None
    ) -> AgentVerdict:
        """Move an agent to the newer copy of its role."""
        return await (await self._agents_now()).update_role(workspace, agent_id, version, credential)

    async def set_workspace(
        self, workspace: WorkspaceRow, change: SwitchIn, credential: dict[str, Any] | None
    ) -> AgentVerdict:
        """Change a workspace's switch and cap."""
        return await (await self._agents_now()).set_workspace(workspace, change, credential)

    async def options(self, step: str) -> dict[str, Any]:
        """Options to sign one exact change."""
        return await (await self._agents_now()).options(step)

    async def tool_choices(self) -> tuple[ToolChoiceOut, ...]:
        """The tools of approved custom MCP servers that could be given."""
        return await (await self._agents_now()).tool_choices()

    async def tool_options(self, agent_id: UUID, giving: GiveToolIn) -> dict[str, Any]:
        """Options to sign giving one tool to one agent."""
        return await (await self._agents_now()).tool_options(agent_id, giving)

    async def give_tool(
        self, workspace: WorkspaceRow, agent_id: UUID, giving: GiveToolIn, credential: dict[str, Any] | None
    ) -> GiveVerdict:
        """Give an agent one custom tool, once signed."""
        return await (await self._agents_now()).give_tool(workspace, agent_id, giving, credential)

    async def take_tool(self, workspace: WorkspaceRow, agent_id: UUID, tool: ToolIn) -> GiveVerdict:
        """Take a custom tool away from an agent."""
        return await (await self._agents_now()).take_tool(workspace, agent_id, tool)

    # ---- removing a project (ADR-039, F17 slice 4): the same passkey

    async def _removal_now(self) -> DashboardRemoval:
        await self._open()
        if self._removal is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._removal

    async def active(self) -> list[WorkspaceRow]:
        """The workspaces the dashboard serves."""
        return await (await self._removal_now()).active()

    # ---- the scout (ADR-039, F17 slice 5b-2): its runs, behind each workspace's wall

    async def scout_control(self) -> ScoutControl:
        """The scout's runs (opens the database on first use)."""
        await self._open()
        if self._scout is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._scout

    # ---- folders on this laptop (ADR-040, ADR-SEC-012, F18 slice 1b)

    async def folder_control(self) -> FolderControl:
        """The workspaces' laptop folders (opens the database on first use)."""
        await self._open()
        if self._db is None or self._passkeys is None:  # pragma: no cover  # _open always sets them
            raise RuntimeError("the laptop database is not open")
        if self._folders is None:
            self._folders = FolderControl(
                self._db, LAPTOP_TENANT, self._passkeys, self._clock, private_host=self._folder_host
            )
        return self._folders

    # ---- daily summaries and the Board's briefings (ADR-039, F17 slice 6)

    async def summary_control(self) -> SummaryControl:
        """The daily summaries and briefings (opens the database on first use)."""
        await self._open()
        if self._summaries is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._summaries

    # ---- chat records (F19 slice 1): every question and answer kept, 12 months

    async def _chats_now(self) -> ChatControl:
        await self._open()
        if self._chats is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._chats

    async def keep(
        self, workspace: WorkspaceRow | None, question: str, answer: str, *, model_id: str, from_sample: bool
    ) -> KeptTurn | None:
        """Keep one chat question and its answer, sealed (``workspace`` ``None``: the Board's chat)."""
        return await (await self._chats_now()).keep(
            workspace, question, answer, model_id=model_id, from_sample=from_sample
        )

    async def going_on(self, workspace: WorkspaceRow | None) -> Conversation | None:
        """The conversation the next question in this chat would join, opened (F19 slice 3)."""
        return await (await self._chats_now()).going_on(workspace)

    async def end(self, workspace: WorkspaceRow | None, why: str) -> int:
        """End the conversation going on in one chat (New chat); its record stays."""
        return await (await self._chats_now()).end(workspace, why)

    async def end_all_chats(self, workspaces: Sequence[WorkspaceRow]) -> int:
        """End every chat's conversation, the Board's too: a sign-in started or ended."""
        return await (await self._chats_now()).end_all(workspaces, "signed_out")

    async def forget_old_chats(self, workspaces: Sequence[WorkspaceRow]) -> int:
        """Remove chats not used for 12 months, in every workspace and the Board's."""
        return await (await self._chats_now()).forget_old(workspaces)

    # ---- the Claude key (ADR-033, F10 slice 2c): sealed after the same passkey

    async def claude_key_control(self) -> ClaudeKeyControl:
        """Saving and opening the Claude key (opens the database on first use)."""
        await self._open()
        if self._claude_key is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._claude_key

    # ---- the server access token (F10 slice 4): the same passkey, opened for each call to our server

    async def server_token_control(self) -> ServerTokenControl:
        """Saving and opening the Cloudflare service token (opens the database on first use)."""
        await self._open()
        if self._server_token is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._server_token

    async def server_token(self) -> ServiceToken:
        """The token for one call to our server's model; raises ``SourceError`` when it cannot be opened."""
        return await (await self.server_token_control()).token_source()()

    # ---- our server model's own key (F10 slice 6): the same passkey, opened for each call to our server

    async def model_key_control(self) -> ModelKeyControl:
        """Saving and opening the server model's key (opens the database on first use)."""
        await self._open()
        if self._model_key is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._model_key

    async def model_key(self) -> SecretStr:
        """The key for one call to our server's model; raises ``SourceError`` when it cannot be opened."""
        return await (await self.model_key_control()).key_source()()

    # ---- the tenant's own settings (white label A3): zone, briefing times, meeting day, names

    async def settings_control(self) -> TenantSettingsControl:
        """Reading and changing the settings, with the same passkey (opens the database on first use)."""
        passkeys = await self._passkeys_now()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        if self._tenant_settings is None:
            self._tenant_settings = TenantSettingsControl(
                self._db, LAPTOP_TENANT, passkeys=passkeys, clock=self._clock
            )
        return self._tenant_settings

    async def site_address_control(
        self, on_change: Callable[[str | None], Awaitable[object] | None]
    ) -> SiteAddressControl:
        """The owner's site address (ADR-042 §8), with the same passkeys; ``on_change`` hears each save."""
        passkeys = await self._passkeys_now()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        if self._site_address is None:
            self._site_address = SiteAddressControl(
                self._db, LAPTOP_TENANT, passkeys=passkeys, clock=self._clock, on_change=on_change
            )
        return self._site_address

    # ---- the signed-in person's own passkeys (ADR-042 slice 3, "Your passkeys")

    async def own_passkeys(self) -> OwnPasskeys:
        """Listing, adding, renaming and removing one's own passkeys (opens the database on first use)."""
        passkeys = await self._passkeys_now()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        if self._own_passkeys is None:
            self._own_passkeys = OwnPasskeys(self._db, LAPTOP_TENANT, passkeys=passkeys, clock=self._clock)
        return self._own_passkeys

    # ---- the Members page and the invite door (ADR-042 slice 4)

    @property
    def site(self) -> Site:
        """Where passkeys work, and so where an invite's link opens."""
        return self._site

    async def members(self) -> Members:
        """People, invites, roles and accepting an invite (opens the database on first use)."""
        passkeys = await self._passkeys_now()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        if self._members is None:
            self._members = Members(self._db, LAPTOP_TENANT, passkeys=passkeys, clock=self._clock)
        return self._members

    async def schedule(self, zone: ZoneInfo | None = None) -> Schedule:
        """The morning schedule from the saved settings; ``zone`` (given at start) wins over the saved one."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return await read_schedule(self._db.scoped(LAPTOP_TENANT), zone=zone)

    # ---- the tenant's model hosts (ADR-046): Customize → Models, and each host's own sealed slots

    def connect_models(self, *, opener: HostOpener, folder_host: PrivateHost) -> None:
        """How the Test reaches a host, and which host an Our server approval is for (set once at start)."""
        self._host_opener = opener
        self._folder_host = folder_host

    async def model_host_control(self) -> ModelHostControl:
        """Adding, testing, trusting, moving jobs and removing hosts (opens the database on first use)."""
        passkeys = await self._passkeys_now()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        if self._model_hosts is None:
            db, keyring = self._db, self._keyring
            self._model_hosts = ModelHostControl(
                db,
                LAPTOP_TENANT,
                passkeys=passkeys,
                slots=lambda host_id, name: model_host_slot(db, keyring, host_id, name),
                opener=self._host_opener or _no_probe,
                limit=self._test_limit,
                clock=self._clock,
            )
        return self._model_hosts

    async def model_hosts(self) -> list[HostSummary]:
        """The model hosts that are not removed, for the Customize page (opens the database on first use)."""
        return await (await self.model_host_control()).hosts()

    async def model_host_secret(self, host_id: UUID, name: str) -> SecretStr:
        """One host's own sealed secret, opened for one call; raises ``SourceError`` when it cannot be."""
        db = await self.database()
        return await model_host_slot(db, self._keyring, host_id, name).open()

    # ---- custom MCP servers (ADR-041): added as requests, tested, keyed and approved; given to no agent yet

    async def custom_mcp(self) -> DashboardCustomMcp:
        """The MCP tab's actions (opens the database on first use)."""
        await self._open()
        if self._custom_mcp is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._custom_mcp

    async def plugin_skills(self) -> list[PluginSkill]:
        """The skills approved from uploaded plugins, for the chat (opens the database on first use)."""
        await self._open()
        if self._plugin_control is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return await self._plugin_control.skills_on()

    async def custom_plugins(self) -> DashboardCustomPlugins:
        """The Plugins tab's uploads (opens the database on first use)."""
        await self._open()
        if self._custom_plugins is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._custom_plugins

    async def proposals(self) -> Proposals:
        """Proposals and their decisions (opens the database on first use)."""
        await self._open()
        if self._proposals is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._proposals

    async def board(self, workspace_id: UUID, limit: int) -> list[BoardMessage]:
        """A project's message-board channel, newest first (opens the database on first use)."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return await Board(self._db.scoped(LAPTOP_TENANT, workspace_id)).newest(limit)

    async def email_reports(self, workspace_id: UUID, limit: int) -> list[BoardMessage]:
        """A project's morning email reports only, newest first (opens the database on first use)."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return await Board(self._db.scoped(LAPTOP_TENANT, workspace_id)).email_reports(limit)

    async def post_to_board(self, workspace_id: UUID, posted: PostIn) -> ChairmanPost:
        """Keep the acting person's own message on a project's board, after the leak check (F14 slice 2b)."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        names = HeldNames(AllNamePrints(self._db.scoped(LAPTOP_TENANT)), self.name_key)
        chairman = ChairmanBoard(self._db, LAPTOP_TENANT, self._clock, names=names)
        return await chairman.post(
            workspace_id,
            channel=posted.channel,
            kind=posted.kind,
            body=posted.body,
            principal=acting(),
            reply_to=posted.reply_to,
        )

    async def check_mcp_drift(self) -> int:
        """Re-test every approved custom MCP server; how many changed and were switched off."""
        await self._open()
        if self._mcp_control is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return await self._mcp_control.check_drift(self._clock())

    async def claude_lines(self, now: datetime) -> tuple[str, ...]:
        """The briefing's Claude lines: runs that did not run in the day before ``now``, caps at 80%."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        board = self._db.scoped(LAPTOP_TENANT)
        misses = await ModelCallMisses(board).between(now - timedelta(days=1), now)
        notices = await SpendLedger(StoreBook(ModelCalls(board)), clock=lambda: now).notices()
        return claude_lines(misses, notices)

    # ---- adding a project (ADR-039, F17 slice 5a): as the person this request acts for (ADR-042)

    async def _workspaces_now(self) -> WorkspaceControl:
        await self._open()
        if self._workspaces is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._workspaces

    async def workspace_control(self) -> WorkspaceControl:
        """The projects' rules (opens the database on first use): the chat's setup helper adds through it."""
        return await self._workspaces_now()

    async def add_workspace(self, name: str, repo: str | None) -> Added:
        """Add a project, reading ``repo`` if given (no step-up: nothing in it runs or spends)."""
        return await (await self._workspaces_now()).add(
            name, github=repo, principal=acting(), channel=Channel.DASHBOARD
        )

    async def knowledge(self, workspace: WorkspaceRow) -> KnowledgeRows:
        """A workspace's product documents, behind its walls (F12)."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return KnowledgeRows(self._db.scoped(LAPTOP_TENANT, workspace.workspace_id))

    async def company_knowledge(self) -> CompanyRows:
        """Our own documents, for the Board only: a tenant-level handle (F12 slice 2)."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return CompanyRows(self._db.scoped(LAPTOP_TENANT))

    async def repos_in_use(self) -> dict[str, str]:
        """The repository each active or archived workspace reads, by its address."""
        return await (await self._workspaces_now()).repos()

    async def archived(self) -> list[WorkspaceRow]:
        """The archived workspaces."""
        return await (await self._removal_now()).archived()

    async def archive(self, workspace: WorkspaceRow, credential: dict[str, Any] | None) -> Removal:
        """Archive a workspace."""
        return await (await self._removal_now()).archive(workspace, credential)

    async def restore(self, workspace: WorkspaceRow, credential: dict[str, Any] | None) -> LifecycleVerdict:
        """Bring an archived workspace back."""
        return await (await self._removal_now()).restore(workspace, credential)

    async def erase(self, workspace: WorkspaceRow, credential: dict[str, Any] | None) -> LifecycleVerdict:
        """Delete an archived workspace for good."""
        return await (await self._removal_now()).erase(workspace, credential)

    def recorder(self, workspaces: WorkspaceDirectory) -> Inspect:
        """Board inspections (ADR-039), each written to the audit log before anything is read.

        An unknown or archived workspace (the directory is kept current), or an audit log that
        cannot be written, raises: the look is then not made.
        """

        async def record(workspace: str, tool: str, choice: str) -> None:
            found = workspaces.find(workspace)
            if found is None:  # raised before anything is opened
                raise KeyError(workspace)
            workspace_id = found.workspace_id
            await self._open()
            if self._ledger is None:  # pragma: no cover  # _open always sets it
                raise RuntimeError("the laptop database is not open")
            who = current() or await owner_of(await self.database(), LAPTOP_TENANT)
            await self._ledger.record(
                AuditDraft(
                    at=self._clock(),
                    actor=INSPECTOR if who is None else who.actor,
                    action="board.inspection",
                    outcome=AuditOutcome.INFO,
                    reason_code="board.inspection",
                    correlation_id=uuid4(),
                    project_id=workspace_id,
                    target_ref=f"{tool}:{choice}",
                    details={"workspace": workspace, "tool": tool},
                )
            )

        return record

    async def close(self) -> None:
        """Close the laptop database, if it was opened."""
        if self._db is not None:
            await self._db.close()
            self._db = None

    # ---- shared with parts kept in their own modules (connected services, F21: tools.dashboard_connections)

    async def database(self) -> Database:
        """The laptop database's pool (opens it on first use)."""
        await self._open()
        if self._db is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._db

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        """Windows Hello options to sign exactly ``purpose`` (``step:...``)."""
        return await (await self._passkeys_now()).step_up_options(purpose)

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        """When a good signature by ``by`` for exactly ``purpose`` was checked (audited), or ``None``."""
        return await (await self._passkeys_now()).step_up(purpose, answer, by=by)

    async def standing(self) -> Standing:
        """How every item stands now (the chat asks before every question)."""
        return await (await self._open()).standing()

    async def page(self) -> RegistryPage:
        """The Customize page as stored now."""
        return await (await self._open()).page()

    async def switch_off(self, kind: Kind, item_id: str) -> Verdict:
        """Switch one item off."""
        return await (await self._open()).switch_off(kind, item_id)

    async def request_on(self, kind: Kind, item_id: str) -> Verdict:
        """Ask for one item to be switched on."""
        return await (await self._open()).request_on(kind, item_id)

    async def withdraw(self, request_id: UUID) -> Verdict:
        """Withdraw a waiting request."""
        return await (await self._open()).withdraw(request_id)

    async def refuse(self, request_id: UUID) -> Verdict:
        """Refuse a waiting request."""
        return await (await self._open()).refuse(request_id)

    async def approve(self, request_id: UUID, credential: dict[str, Any]) -> Verdict:
        """Approve with a Windows Hello signature for this one request."""
        return await (await self._open()).approve(request_id, credential)  # as the person acting

    async def approve_options(self, request_id: UUID) -> dict[str, Any]:
        """Options for Windows Hello to sign for this one request."""
        return await (await self._open()).approve_options(request_id)

    async def passkey(self) -> PasskeyStatus:
        """Whether the passkey exists and may be set up now."""
        return await (await self._open()).passkey()

    async def enrol_options(self, code: str) -> dict[str, Any]:
        """Options to make the passkey (needs the start-up code)."""
        return await (await self._open()).enrol_options(code)

    # ---- signing in to the dashboard (ADR-SEC-010): the same passkey

    async def _passkeys_now(self) -> PasskeyApprovals:
        await self._open()
        if self._passkeys is None:  # pragma: no cover  # _open always sets it
            raise RuntimeError("the laptop database is not open")
        return self._passkeys

    async def sign_in_options(self) -> dict[str, Any]:
        """Options for Windows Hello to sign in."""
        return await (await self._passkeys_now()).sign_in_options()

    async def sign_in(self, credential: dict[str, Any]) -> UUID | None:
        """Who signed the sign-in answer (their user id), or None if it does not hold (audited)."""
        return await (await self._passkeys_now()).sign_in(credential)

    async def signed_out(self, reason: str, user_id: UUID | None = None) -> None:
        """Audit a session's end."""
        await (await self._passkeys_now()).signed_out(reason, user_id)

    async def principal(self, user_id: UUID) -> Principal | None:
        """The signed-in person with their role now, or None if they have none here (ADR-042)."""
        return await (await self._passkeys_now()).principal(user_id)

    async def owner(self) -> Principal | None:
        """The tenant's owner (made if none yet): who the dashboard acts for when started without sign-in."""
        return await owner_made(await self.database(), LAPTOP_TENANT, at=self._clock())

    async def enrol(self, code: str, credential: dict[str, Any]) -> UUID:
        """Keep the new passkey's public half; whose it is."""
        return await (await self._open()).enrol(code, credential)

    async def first_run_options(self) -> dict[str, Any]:
        """Options to make the first passkey with no code (only while none exists)."""
        return await (await self._open()).first_run_options()

    async def first_run(self, credential: dict[str, Any]) -> UUID:
        """Keep the first passkey made with no code (refused once any passkey exists); the owner it made."""
        return await (await self._open()).first_run(credential)


class LaptopClaudeKeys:
    """The Claude key routes' view of the laptop database (its own object: names clash with the switches')."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def status(self) -> ClaudeKeyStatus:
        """Whether the vault is ready and a key is saved."""
        return await (await self._switches.claude_key_control()).status()

    async def options(self, key: SecretStr) -> dict[str, Any]:
        """Options for Windows Hello to sign saving exactly ``key``."""
        return await (await self._switches.claude_key_control()).options(key)

    async def save(self, key: SecretStr, credential: dict[str, Any] | None) -> ClaudeKeyVerdict:
        """Seal the key once this exact save is signed."""
        return await (await self._switches.claude_key_control()).save(key, credential, principal=acting())


class LaptopServerTokens:
    """The server token routes' view of the laptop database (its own object, like the Claude key's)."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def status(self) -> ServerTokenStatus:
        """Whether the vault is ready and a token is saved."""
        return await (await self._switches.server_token_control()).status()

    async def options(self, client_id: str, client_secret: SecretStr) -> dict[str, Any]:
        """Options for Windows Hello to sign saving exactly this token."""
        return await (await self._switches.server_token_control()).options(client_id, client_secret)

    async def save(
        self, client_id: str, client_secret: SecretStr, credential: dict[str, Any] | None
    ) -> ServerTokenVerdict:
        """Seal the token once this exact save is signed."""
        return await (await self._switches.server_token_control()).save(
            client_id, client_secret, credential, principal=acting()
        )


class LaptopModelKeys:
    """The model key routes' view of the laptop database (its own object, like the server token's)."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def status(self) -> ModelKeyStatus:
        """Whether the vault is ready and a key is saved."""
        return await (await self._switches.model_key_control()).status()

    async def options(self, key: SecretStr) -> dict[str, Any]:
        """Options for Windows Hello to sign saving exactly ``key``."""
        return await (await self._switches.model_key_control()).options(key)

    async def save(self, key: SecretStr, credential: dict[str, Any] | None) -> ModelKeyVerdict:
        """Seal the key once this exact save is signed."""
        return await (await self._switches.model_key_control()).save(key, credential, principal=acting())


class LaptopBoard:
    """The message board page's view of the laptop database (opens it on first use)."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def newest(self, workspace_id: UUID, *, limit: int = 50) -> list[BoardMessage]:
        """The channel's newest messages, newest first."""
        return await self._switches.board(workspace_id, limit)

    async def email_reports(self, workspace_id: UUID, *, limit: int = 50) -> list[BoardMessage]:
        """The morning email reports only, newest first."""
        return await self._switches.email_reports(workspace_id, limit)

    async def post(self, workspace_id: UUID, posted: PostIn) -> tuple[str, BoardMessage | None]:
        """Keep the acting person's message: its verdict, and the message when kept."""
        done = await self._switches.post_to_board(workspace_id, posted)
        return done.verdict.value, done.message


class LaptopAgentStates:
    """Each project's agents and switch for the chat's facts (opens the laptop database on first use)."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def view(self, workspace_id: UUID) -> WorkspaceAgents:
        """The workspace's switch and cap, and each agent."""
        return await (await self._switches.agent_control()).view(workspace_id)


class LaptopProposals:
    """The proposals page's view of the laptop database (opens it on first use)."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def listed(self, workspace_id: UUID, *, limit: int = 50) -> list[ProposalView]:
        """The workspace's proposals, newest first."""
        return await (await self._switches.proposals()).listed(workspace_id, limit=limit)

    async def approvable(self, workspace_id: UUID, action_id: UUID) -> DecideVerdict | None:
        """Why it cannot be approved now, or None."""
        return await (await self._switches.proposals()).approvable(workspace_id, action_id)

    async def options(self, action_id: UUID) -> dict[str, object]:
        """Windows Hello options for exactly this proposal."""
        return await (await self._switches.proposals()).options(action_id)

    async def approve(
        self, workspace_id: UUID, action_id: UUID, credential: dict[str, object] | None
    ) -> Decided:
        """Approve once signed, then send once."""
        return await (await self._switches.proposals()).approve(
            workspace_id, action_id, credential, principal=acting()
        )

    async def reject(self, workspace_id: UUID, action_id: UUID) -> Decided:
        """Reject at once."""
        return await (await self._switches.proposals()).reject(workspace_id, action_id, principal=acting())

    async def again(self, workspace_id: UUID, action_id: UUID) -> Decided:
        """Propose a failed one again, once."""
        return await (await self._switches.proposals()).again(workspace_id, action_id, principal=acting())


class LaptopEmailDrafts:
    """The email drafts page's view of the laptop database (ADR-045 E4; opens it on first use)."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def page(self, workspace_id: UUID, principal: Principal | None) -> EmailDraftsOut:
        """The count, and the drafts for owners and admins."""
        return await (await self._switches.email_drafts()).page(workspace_id, principal)

    async def edit(self, workspace_id: UUID, action_id: UUID, body: str, principal: Principal) -> DraftStep:
        """A new proposal with this person's text."""
        return await (await self._switches.email_drafts()).edit(workspace_id, action_id, body, principal)

    async def reject(self, workspace_id: UUID, action_id: UUID, principal: Principal) -> DraftStep:
        """Reject at once."""
        return await (await self._switches.email_drafts()).reject(workspace_id, action_id, principal)

    async def copied(self, workspace_id: UUID, action_id: UUID, principal: Principal) -> DraftStep:
        """Count one copy."""
        return await (await self._switches.email_drafts()).copied(workspace_id, action_id, principal)

    async def write(self, workspace_id: UUID, email_id: UUID, body: str, principal: Principal) -> DraftStep:
        """A person's own reply to one stored email, kept as a draft (ADR-SEC-002 amendment d)."""
        return await (await self._switches.email_drafts()).write(workspace_id, email_id, body, principal)


class LaptopToolGrants:
    """The Agents tab's email-draft grant in the laptop database (ADR-045 E4; opens it on first use)."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def listed(self, workspace_id: UUID) -> list[ToolGrant]:
        """Every grant in the workspace."""
        return await (await self._switches.tool_grants()).listed(workspace_id)

    async def options(self, agent_id: UUID, tool: str) -> dict[str, object]:
        """Windows Hello options for exactly this grant."""
        return await (await self._switches.tool_grants()).options(agent_id, tool)

    async def give(
        self,
        workspace_id: UUID,
        agent_id: UUID,
        tool: str,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> GrantVerdict:
        """Give it once signed."""
        grants = await self._switches.tool_grants()
        return await grants.give(workspace_id, agent_id, tool, credential, principal=principal)

    async def take(
        self, workspace_id: UUID, agent_id: UUID, tool: str, *, principal: Principal
    ) -> GrantVerdict:
        """Take it away."""
        return await (await self._switches.tool_grants()).take(
            workspace_id, agent_id, tool, principal=principal
        )


class LaptopEmailSettings:
    """A project's email triage lists in the laptop database (ADR-045 E3; opens it on first use)."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def read(self, workspace_id: UUID, principal: Principal) -> SettingsView:
        """The lists, if this person may read them."""
        return await (await self._switches.email_settings()).read(workspace_id, principal)

    async def options(self, workspace_id: UUID, wanted: TriageSettings) -> dict[str, object]:
        """Windows Hello options for exactly these lists."""
        return await (await self._switches.email_settings()).options(workspace_id, wanted)

    async def change(
        self,
        workspace_id: UUID,
        wanted: TriageSettings,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> ChangeVerdict:
        """Keep these lists, if this person may."""
        control = await self._switches.email_settings()
        return await control.change(workspace_id, wanted, credential, principal=principal)


class LaptopChatAllow:
    """The chat's asking before it acts, in the laptop database (ADR-SEC-019; opens it on first use)."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def wanted(
        self, principal: Principal, workspace: WorkspaceRow | None, wants: Sequence[ToolCall]
    ) -> list[Outcome]:
        """Ask about each wanted action, or run it under a standing grant."""
        return await (await self._switches.chat_allow()).wanted(principal, workspace, wants)

    async def options(self, ask_id: UUID, answer: Answer, principal: Principal) -> dict[str, object]:
        """Windows Hello options for exactly this answer."""
        return await (await self._switches.chat_allow()).options(ask_id, answer, principal)

    async def answer(
        self, ask_id: UUID, answer: Answer, credential: dict[str, object] | None, *, principal: Principal
    ) -> Answered:
        """The person's own answer to one ask."""
        control = await self._switches.chat_allow()
        return await control.answer(ask_id, answer, credential, principal=principal)

    async def grants(self, principal: Principal, workspaces: Sequence[WorkspaceRow]) -> list[GrantView]:
        """The live grants in the chats this person can see."""
        return await (await self._switches.chat_allow()).grants(principal, workspaces)

    async def revoke(
        self, principal: Principal, workspace: WorkspaceRow | None, grant_id: UUID
    ) -> AllowVerdict:
        """Revoke one live grant."""
        return await (await self._switches.chat_allow()).revoke(principal, workspace, grant_id)


class LaptopCustomMcp:
    """The MCP tab's view of the laptop database (its own object, like the keys')."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def servers(self) -> list[CustomMcpRow]:
        """Every server added and not removed."""
        return await (await self._switches.custom_mcp()).servers()

    async def add(self, name: str, url: str) -> tuple[McpVerdict, str | None]:
        """Add a server as a request (nothing calls it)."""
        return await (await self._switches.custom_mcp()).add(name, url)

    async def test(self, name: str) -> McpVerdict:
        """List one server's tools and keep what was found."""
        return await (await self._switches.custom_mcp()).test(name)

    async def remove(self, name: str) -> McpVerdict:
        """Remove one server and delete its key."""
        return await (await self._switches.custom_mcp()).remove(name)

    async def keys_saved(self) -> dict[UUID, datetime]:
        """When each server's key was saved, by server id."""
        return await (await self._switches.custom_mcp()).keys_saved()

    async def key_options(self, name: str, key: SecretStr) -> dict[str, Any]:
        """Options for Windows Hello to sign saving exactly ``key``."""
        return await (await self._switches.custom_mcp()).key_options(name, key)

    async def save_key(self, name: str, key: SecretStr, credential: dict[str, Any] | None) -> McpVerdict:
        """Seal the key once this exact save is signed."""
        return await (await self._switches.custom_mcp()).save_key(name, key, credential)

    async def approve_options(
        self, name: str, fingerprint: str, read_only: tuple[str, ...]
    ) -> dict[str, Any]:
        """Options for Windows Hello to sign approving exactly this list with these ticks."""
        return await (await self._switches.custom_mcp()).approve_options(name, fingerprint, read_only)

    async def approve(
        self, name: str, fingerprint: str, read_only: tuple[str, ...], credential: dict[str, Any] | None
    ) -> McpVerdict:
        """Approve once this exact approval is signed."""
        return await (await self._switches.custom_mcp()).approve(name, fingerprint, read_only, credential)

    async def switch_off(self, name: str) -> McpVerdict:
        """Switch a server off at once."""
        return await (await self._switches.custom_mcp()).switch_off(name)


class LaptopCustomPlugins:
    """The Plugins tab's uploads in the laptop database (ADR-041 slice 4a)."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def plugins(self) -> list[CustomPluginRow]:
        """Every plugin uploaded and not removed."""
        return await (await self._switches.custom_plugins()).plugins()

    async def review(self, name: str) -> PluginUpload | None:
        """One plugin's whole review."""
        return await (await self._switches.custom_plugins()).review(name)

    async def upload(self, data: bytes) -> tuple[PluginVerdict, Refusal | None]:
        """Keep an uploaded zip for review (nothing in it runs)."""
        return await (await self._switches.custom_plugins()).upload(data)

    async def remove(self, name: str) -> PluginVerdict:
        """Remove one plugin."""
        return await (await self._switches.custom_plugins()).remove(name)

    async def approve_options(self, name: str, fingerprint: str, skills: tuple[str, ...]) -> dict[str, Any]:
        """Options for Windows Hello to sign approving exactly these skills."""
        return await (await self._switches.custom_plugins()).approve_options(name, fingerprint, skills)

    async def approve(
        self, name: str, fingerprint: str, skills: tuple[str, ...], credential: dict[str, Any] | None
    ) -> PluginVerdict:
        """Approve once this exact approval is signed."""
        return await (await self._switches.custom_plugins()).approve(name, fingerprint, skills, credential)

    async def switch_off(self, name: str) -> PluginVerdict:
        """Switch a plugin off at once."""
        return await (await self._switches.custom_plugins()).switch_off(name)
