"""Giving an agent a custom MCP tool, and handing each run the tools it was given (ADR-SEC-011, F20 3b-1b).

**Giving** is tool by tool, to one agent, signed with Windows Hello. The
signature names that agent, that server, the approved list's fingerprint and
that tool, so it gives nothing else. The rules, in order (the first that fails
is the answer, written down):

- the agent belongs to this workspace;
- the server is approved, still with the list the Chairman was shown, and
  lists the tool;
- an acting tool (not ticked "only reads") needs an agent whose role may act;
- the agent has room (:data:`~agentzaaheen.core.policy.gate.MAX_TOOLS_PER_AGENT`
  given tools at most), and no other given tool takes the same gate name;
- Windows Hello signed exactly this, just now.

The database holds the same rules underneath (migration 0022). **Taking a
tool away** needs nothing more: it only takes power away.

**A run's tools** (:meth:`AgentMcpTools.for_run`): only tools whose server is
still approved with the same list and the same tick as when they were given,
at or under the role's permission, and only as many as the agent has room for
beside its own tools. Each becomes a gate tool named ``mcp.<server>.<tool>``
(lower case, anything else as ``_``; two that come out the same are both left
out). Every one is *outbound* and its answers *untrusted*. What a custom
server answers is treated as *public*: nothing private of ours may be sent to
it (the caller's customer-data check), so it cannot hand ours back; the
split-run rule then still stops it once a run holds private data. A read tool
runs through :class:`~agentzaaheen.core.policy.custom_mcp_calls.McpCaller`;
an acting tool only ever becomes a proposal, with the tool's own gate name as
its target.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.custom_mcp_calls import McpCaller, McpCallVerdict
from agentzaaheen.core.policy.data_sources import NO_OUTAGE, NothingRead, SourceState
from agentzaaheen.core.policy.gate import MAX_TOOLS_PER_AGENT, Target
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.sdk import (
    DataClass,
    SourceError,
    SourceErrorCode,
    ToolLevel,
    ToolSpec,
    Trust,
    get_logger,
    say,
)
from agentzaaheen.core.store import (
    AgentMcpToolRows,
    AgentRows,
    CustomMcpRow,
    CustomMcpRows,
    Database,
    GivenMcpTool,
    RoleVersionRows,
)

TARGET_KIND = "custom_mcp"  # an acting custom tool's target: the tool's own gate name
_GATE_NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_HASH_CHARS = 32

# Runs one read tool for one run: (its arguments, its target) -> its answer. Fails as ``SourceError``.
McpToolRun = Callable[[Mapping[str, object], Target | None], Awaitable[str]]


class GiveVerdict(StrEnum):
    """How giving or taking a tool ended. Safe to log, audit and show."""

    DONE = "agent_tools.done"
    NOT_ALLOWED = "agent_tools.not_allowed"
    NEEDS_PASSKEY = "agent_tools.needs_passkey"
    PASSKEY_FAILED = "agent_tools.passkey_failed"
    UNKNOWN_AGENT = "agent_tools.unknown_agent"
    UNKNOWN_SERVER = "agent_tools.unknown_server"
    NOT_APPROVED = "agent_tools.not_approved"  # not approved, or approved with another list since
    UNKNOWN_TOOL = "agent_tools.unknown_tool"
    ABOVE_PERMISSION = "agent_tools.above_permission"  # an acting tool for a role that may not act
    FULL = "agent_tools.full"
    NAME_CLASH = "agent_tools.name_clash"
    ALREADY_GIVEN = "agent_tools.already_given"
    NOT_GIVEN = "agent_tools.not_given"


def gate_name(server: str, tool: str) -> str | None:
    """The name the gate knows a custom tool by (``mcp.<server>.<tool>``), or ``None`` if none fits."""
    head = re.sub(r"[^a-z0-9_]", "_", server.lower())
    tail = re.sub(r"[^a-z0-9_]+", "_", tool.lower()).strip("_")
    if not tail[:1].isalpha():
        tail = f"t_{tail}".rstrip("_")
    name = f"mcp.{head}.{tail}"[:80]
    return name if _GATE_NAME.fullmatch(name) else None


def give_purpose(agent_id: UUID, server_id: UUID, fingerprint: str, tool: str) -> str:
    """The challenge's purpose for giving exactly this tool, of this approved list, to this agent."""
    what = hashlib.sha256(f"{server_id}\n{fingerprint}\n{tool}".encode()).hexdigest()[:_HASH_CHARS]
    return f"step:mcp-give:{agent_id}:{what}"


def _level(server: CustomMcpRow, tool: str) -> str | None:
    """``read`` or ``act`` under the server's current approval; ``None`` if not approved or not listed."""
    if server.status != "approved" or server.approval is None or server.test is None:
        return None
    if tool not in {t.name for t in server.test.tools or ()}:
        return None
    return "read" if tool in server.approval.read_only else "act"


def _live(given: GivenMcpTool, server: CustomMcpRow | None) -> bool:
    """Still usable: its server is approved with the same list, and the same tick, as when it was given."""
    return (
        server is not None
        and server.approval is not None
        and server.approval.fingerprint == given.fingerprint
        and _level(server, given.tool) == given.level
    )


@dataclass(frozen=True)
class Giving:
    """One tool of one approved list, for one agent: what Windows Hello signs and the store keeps."""

    agent_id: UUID
    server_id: UUID
    tool: str
    fingerprint: str

    @property
    def purpose(self) -> str:
        """The challenge's purpose: its signature fits only this giving."""
        return give_purpose(self.agent_id, self.server_id, self.fingerprint, self.tool)


@dataclass(frozen=True)
class McpToolChoice:
    """One tool of an approved server that could be given: the server's own words (untrusted)."""

    server_id: UUID
    server: str
    tool: str
    description: str
    level: str  # "read" or "act"
    fingerprint: str
    gate_name: str | None


@dataclass(frozen=True)
class GivenView:
    """One tool given to one agent, and whether it still counts (``live``)."""

    agent_id: UUID
    server_id: UUID
    server: str | None  # None when the server was removed
    tool: str
    level: str
    given_at: datetime
    live: bool


@dataclass(frozen=True)
class DraftPlan:
    """What a draft tool's proposal holds, built by code from its checked target and arguments (ADR-045 E4).

    ``payload`` is frozen into the proposal as it is (e.g. the body and the recipient read from the stored
    email). ``recipient``: the reply's own customer, for the customer-scoped leak check; ``recipient_name``:
    the name they gave in that email's From, read by code (``customer-pii``: never logged, not in the repr).
    """

    payload: dict[str, object]
    recipient: str | None = None
    recipient_name: str | None = field(default=None, repr=False)


# A target kind's owner check: whether this target exists and belongs to the workspace.
TargetOwner = Callable[[UUID, Target], bool]
# One tool's argument check: None if the arguments fit, else a short safe code.
ArgsCheck = Callable[[Mapping[str, object]], str | None]
# Builds one draft tool's proposal from its arguments and checked target, or says why not (a code).
Drafter = Callable[[Mapping[str, object], Target], DraftPlan | str]


@dataclass(frozen=True)
class RunTools:
    """The custom tools one run may ask for: gate specs, how read tools run, and the acting tools' targets.

    A workspace may also say who owns a target kind (``owners``), how its tools' arguments are checked
    (``args``) and how a draft tool's proposal is built (``drafters``): e.g. ``email.draft`` (ADR-045 E4).
    ``stands`` says how the source behind a tool stands there now, also for a tool it has nothing to run for;
    ``linked``: each outside service they read, by our name for it, and whether it is connected (``None``:
    could not be checked); ``unsure``: one of the workspace's sources failed, so a tool that is not here may
    only be out of sight.
    """

    specs: dict[str, ToolSpec] = field(default_factory=dict)
    runs: dict[str, McpToolRun] = field(default_factory=dict)
    targets: frozenset[str] = frozenset()  # gate names an acting tool's target may name
    owners: dict[str, TargetOwner] = field(default_factory=dict)
    args: dict[str, ArgsCheck] = field(default_factory=dict)
    drafters: dict[str, Drafter] = field(default_factory=dict)
    stands: dict[str, SourceState] = field(default_factory=dict)
    linked: dict[str, bool | None] = field(default_factory=dict)
    unsure: bool = False

    def owns(self, _project_id: UUID, target: Target) -> bool:
        """An acting custom tool's target is that tool itself, and only if this run was given it."""
        return target.kind == TARGET_KIND and target.ref in self.targets


class AgentMcpTools:
    """Custom MCP tools given to one tenant's agents: give, take, list, and hand a run its tools."""

    def __init__(  # the store, whose, the passkey, the caller, the time
        self,
        db: Database,
        tenant_id: UUID,
        *,
        passkeys: StepUp | None,
        caller: McpCaller | None,
        clock: Callable[[], datetime],
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._servers = CustomMcpRows(db.scoped(tenant_id))
        self._passkeys = passkeys
        self._caller = caller
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.agent_tools")

    def _rows(self, workspace_id: UUID) -> AgentMcpToolRows:
        return AgentMcpToolRows(self._db.scoped(self._tenant, workspace_id))

    async def choices(self) -> list[McpToolChoice]:
        """Every tool of every approved server, in the order they are listed."""
        found = []
        for server in await self._servers.live():
            if server.approval is None or server.status != "approved" or server.test is None:
                continue
            for tool in server.test.tools or ():
                found.append(
                    McpToolChoice(
                        server_id=server.id,
                        server=server.name,
                        tool=tool.name,
                        description=tool.description,
                        level=_level(server, tool.name) or "act",
                        fingerprint=server.approval.fingerprint,
                        gate_name=gate_name(server.name, tool.name),
                    )
                )
        return found

    async def given(self, workspace_id: UUID) -> list[GivenView]:
        """Every tool given to an agent of the workspace, oldest first, each marked live or not."""
        servers = {s.id: s for s in await self._servers.live()}
        return [
            GivenView(
                agent_id=g.agent_id,
                server_id=g.server_id,
                server=servers[g.server_id].name if g.server_id in servers else None,
                tool=g.tool,
                level=g.level,
                given_at=g.given_at,
                live=_live(g, servers.get(g.server_id)),
            )
            for g in await self._rows(workspace_id).given()
        ]

    async def give_options(self, giving: Giving) -> dict[str, object]:
        """Options for Windows Hello to sign exactly this giving."""
        if self._passkeys is None:
            return {}
        return await self._passkeys.step_up_options(giving.purpose)

    async def give(
        self,
        workspace_id: UUID,
        giving: Giving,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> GiveVerdict:
        """Give the agent one tool, once ``principal`` signed exactly this with their own passkey."""
        now = self._clock()
        server = next((s for s in await self._servers.live() if s.id == giving.server_id), None)
        verdict, level, replacing = await self._givable(workspace_id, giving, server)
        if verdict is None and level is not None:
            verdict = await self._signed(
                workspace_id, giving, level, credential, principal=principal, replacing=replacing
            )
        verdict = verdict or GiveVerdict.NOT_ALLOWED
        await self._audit(
            "agent_tools.give", verdict, workspace_id, giving, server, actor=principal.actor, now=now
        )
        return verdict

    async def take(self, workspace_id: UUID, giving: Giving, *, principal: Principal) -> GiveVerdict:
        """Take a tool away from an agent at once (no passkey: it only takes power away)."""
        now = self._clock()
        allowed = authorize(
            principal.role, Operation.TAKE_MCP_TOOL, Channel.DASHBOARD, step_up_at=None, now=now
        ).allowed
        verdict = GiveVerdict.NOT_GIVEN
        if not allowed:
            verdict = GiveVerdict.NOT_ALLOWED
        elif await self._rows(workspace_id).take(giving.agent_id, giving.server_id, giving.tool):
            verdict = GiveVerdict.DONE
        server = next((s for s in await self._servers.live() if s.id == giving.server_id), None)
        await self._audit(
            "agent_tools.take", verdict, workspace_id, giving, server, actor=principal.actor, now=now
        )
        return verdict

    async def for_run(
        self, workspace_id: UUID, agent_id: UUID, run_id: UUID, *, ceiling: ToolLevel, room: int
    ) -> RunTools:
        """The custom tools this run may ask for (see the module's rules). A store error leaves as such."""
        servers = {s.id: s for s in await self._servers.live()}
        mine = [g for g in await self._rows(workspace_id).given() if g.agent_id == agent_id]
        usable: list[tuple[str, GivenMcpTool, CustomMcpRow]] = []
        for given in mine:
            server = servers.get(given.server_id)
            name = None if server is None else gate_name(server.name, given.tool)
            level = ToolLevel.READ if given.level == "read" else ToolLevel.ACT
            if (
                server is not None
                and name is not None
                and _live(given, server)
                and level.rank <= ceiling.rank
            ):
                usable.append((name, given, server))
        names = [name for name, _, _ in usable]
        unique = [(n, g, s) for n, g, s in usable if names.count(n) == 1]
        kept = unique[: max(room, 0)]
        if len(kept) < len(mine):
            say(self._log, "agent_tools_left_out", agent_id=str(agent_id), given=len(mine), kept=len(kept))
        specs = {name: _spec(name, server.name, given) for name, given, server in kept}
        runs = {
            name: self._runner(self._caller, server.name, given.tool, run_id)
            for name, given, server in kept
            if given.level == "read" and self._caller is not None
        }
        return RunTools(specs, runs, frozenset(n for n, g, _ in kept if g.level == "act"))

    @staticmethod
    def _runner(caller: McpCaller, server: str, tool: str, run_id: UUID) -> McpToolRun:
        async def run(arguments: Mapping[str, object], _target: Target | None) -> str:
            result = await caller.call(server, tool, arguments, run_id=run_id)
            if result.verdict is not McpCallVerdict.DONE:
                raise SourceError(
                    SourceErrorCode.REFUSED,
                    "the custom MCP call did not go ahead",
                    detail_code=result.verdict.value,
                )
            if result.is_error:
                return NothingRead(f"[The server says this call failed.]\n{result.text}", NO_OUTAGE)
            return result.text

        return run

    async def _givable(
        self, workspace_id: UUID, giving: Giving, server: CustomMcpRow | None
    ) -> tuple[GiveVerdict | None, str | None, bool]:
        """(why not, the tool's level, whether an old giving of it is replaced)."""
        agent = await AgentRows(self._db.scoped(self._tenant, workspace_id)).get(giving.agent_id)
        level = None if server is None else _level(server, giving.tool)
        refused: GiveVerdict | None = None
        if agent is None:
            refused = GiveVerdict.UNKNOWN_AGENT
        elif server is None:
            refused = GiveVerdict.UNKNOWN_SERVER
        elif server.approval is None or server.approval.fingerprint != giving.fingerprint:
            refused = GiveVerdict.NOT_APPROVED
        elif level is None or gate_name(server.name, giving.tool) is None:
            refused = GiveVerdict.UNKNOWN_TOOL
        elif level == "act":
            pack = await RoleVersionRows(self._db.scoped(self._tenant)).get(agent.role_id, agent.version)
            if pack is None or pack.permission != "act":
                refused = GiveVerdict.ABOVE_PERMISSION
        if refused is not None or server is None:
            return refused, None, False
        return await self._room(workspace_id, giving, server, level)

    async def _room(
        self, workspace_id: UUID, giving: Giving, server: CustomMcpRow, level: str | None
    ) -> tuple[GiveVerdict | None, str | None, bool]:
        """Whether the agent has room for the tool, under a gate name of its own."""
        servers = {s.id: s for s in await self._servers.live()}
        mine = [g for g in await self._rows(workspace_id).given() if g.agent_id == giving.agent_id]
        same = next((g for g in mine if g.server_id == server.id and g.tool == giving.tool), None)
        if same is not None and _live(same, server):
            return GiveVerdict.ALREADY_GIVEN, None, False
        others = [g for g in mine if g is not same]
        if len(others) >= MAX_TOOLS_PER_AGENT:
            return GiveVerdict.FULL, None, False
        name = gate_name(server.name, giving.tool)
        for other in others:
            other_server = servers.get(other.server_id)
            if other_server is not None and gate_name(other_server.name, other.tool) == name:
                return GiveVerdict.NAME_CLASH, None, False
        return None, level, same is not None

    async def _signed(  # noqa: PLR0913  # where, what, its level, the signature, who, and if it replaces
        self,
        workspace_id: UUID,
        giving: Giving,
        level: str,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        replacing: bool,
    ) -> GiveVerdict:
        # Would a fresh signature let this person give it from the dashboard? If not, nothing is signed.
        now = self._clock()
        if self._passkeys is None or not _may_give(principal, now):
            return GiveVerdict.NOT_ALLOWED
        if credential is None:
            return GiveVerdict.NEEDS_PASSKEY
        signed = await self._passkeys.step_up(giving.purpose, credential, by=principal)
        if signed is None:
            return GiveVerdict.PASSKEY_FAILED
        if not _may_give(principal, signed):  # pragma: no cover  # judged again when signed: same role
            return GiveVerdict.NOT_ALLOWED
        row = GivenMcpTool(
            agent_id=giving.agent_id,
            server_id=giving.server_id,
            tool=giving.tool,
            level="read" if level == "read" else "act",
            fingerprint=giving.fingerprint,
            given_by=principal.actor,
            given_at=self._clock(),
            step_up_at=signed,
        )
        given = await self._rows(workspace_id).give(row, replacing=replacing)
        return GiveVerdict.DONE if given else GiveVerdict.ALREADY_GIVEN

    async def _audit(  # noqa: PLR0913  # each is a separate audit field
        self,
        action: str,
        verdict: GiveVerdict,
        workspace_id: UUID,
        giving: Giving,
        server: CustomMcpRow | None,
        *,
        actor: str,
        now: datetime,
    ) -> None:
        tool = giving.tool
        shown = tool if len(tool) <= 128 and tool.isprintable() else "(not a usable name)"
        say(self._log, "agent_tools_decided", action=action, verdict=verdict.value, tool=shown)
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=actor,
                action=action,
                outcome=AuditOutcome.ALLOW if verdict is GiveVerdict.DONE else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                project_id=workspace_id,
                target_ref=f"agent:{giving.agent_id}",
                details={
                    "verdict": verdict.value,
                    "server": None if server is None else server.name,
                    "tool": shown,
                },
            )
        )


def _may_give(principal: Principal, signed_at: datetime) -> bool:
    """Whether ``principal`` may give a tool on the dashboard with a passkey signed at ``signed_at``."""
    return authorize(
        principal.role, Operation.GIVE_MCP_TOOL, Channel.DASHBOARD, step_up_at=signed_at, now=signed_at
    ).allowed


def _spec(name: str, server: str, given: GivenMcpTool) -> ToolSpec:
    acts = given.level == "act"
    return ToolSpec(
        name=name,
        level=ToolLevel.ACT if acts else ToolLevel.READ,
        output_data_class=DataClass.PUBLIC,
        outbound=True,
        result_trust=Trust.UNTRUSTED,
        target_kind=TARGET_KIND if acts else None,
        description=f"The tool '{given.tool[:128]}' on the custom MCP server '{server}'.",
    )
