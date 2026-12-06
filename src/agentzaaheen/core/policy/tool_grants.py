"""Built-in tools an agent may use only after a person's explicit yes (ADR-045 slice E4).

``email.draft`` is the first: a job card that names it (the Support starter
role does) only makes an agent **eligible**. An owner or admin of the
workspace must also say yes on the Agents tab, signed with their own passkey
for that agent and that tool (``step:tool-grant:<agent>:<tool>``). The
rules, in order (the first that fails is the answer, written down):

- the tool is one that needs a grant (:data:`GRANTED_ONLY`);
- the agent belongs to this workspace;
- its frozen job card names the tool, and its role's permission reaches the
  tool's level (``draft``);
- it does not have it already;
- the person may give it (owner or admin), and Windows Hello signed exactly
  this, just now.

The database holds the same rules underneath (migration 0044): only these
tools, an agent of the same workspace, a person and a step-up time.
**Taking it away** needs no passkey: it only takes power away. The runner
asks :meth:`ToolGrants.granted` before every run (a grant taken away counts
at the next run).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.registry.roles import tools_of
from agentzaaheen.core.sdk import ToolLevel, get_logger, say
from agentzaaheen.core.store import AgentRows, Database, RoleVersionRows
from agentzaaheen.core.store.tool_grants import GRANTABLE_TOOLS, ToolGrant, ToolGrantRows

GRANTED_ONLY: frozenset[str] = GRANTABLE_TOOLS  # tools no job card alone can hand an agent
_LEVELS: dict[str, ToolLevel] = {"email.draft": ToolLevel.DRAFT}


class GrantVerdict(StrEnum):
    """How giving or taking a built-in tool ended. Safe to log, audit and show."""

    DONE = "tool_grant.done"
    NOT_ALLOWED = "tool_grant.not_allowed"
    NEEDS_PASSKEY = "tool_grant.needs_passkey"
    PASSKEY_FAILED = "tool_grant.passkey_failed"
    UNKNOWN_TOOL = "tool_grant.unknown_tool"
    UNKNOWN_AGENT = "tool_grant.unknown_agent"
    NOT_ON_CARD = "tool_grant.not_on_card"  # its frozen job card does not name the tool
    ABOVE_PERMISSION = "tool_grant.above_permission"  # its role may not reach the tool's level
    ALREADY_GIVEN = "tool_grant.already_given"
    NOT_GIVEN = "tool_grant.not_given"


def grant_purpose(agent_id: UUID, tool: str) -> str:
    """The challenge's purpose: its signature gives only this tool to only this agent."""
    return f"step:tool-grant:{agent_id}:{tool}"


class ToolGrants:
    """One tenant's built-in tool grants: give (a passkey), take, and what each agent was given."""

    def __init__(
        self, db: Database, tenant_id: UUID, *, passkeys: StepUp | None, clock: Callable[[], datetime]
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._passkeys = passkeys
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.tool_grants")

    def _rows(self, workspace_id: UUID) -> ToolGrantRows:
        return ToolGrantRows(self._db.scoped(self._tenant, workspace_id))

    async def listed(self, workspace_id: UUID) -> list[ToolGrant]:
        """Every grant in the workspace, oldest first."""
        return await self._rows(workspace_id).granted()

    async def granted(self, workspace_id: UUID, agent_id: UUID) -> frozenset[str]:
        """The built-in tools this agent was given (the runner asks before each run)."""
        return frozenset(g.tool for g in await self.listed(workspace_id) if g.agent_id == agent_id)

    async def options(self, agent_id: UUID, tool: str) -> dict[str, object]:
        """Options for Windows Hello to sign giving exactly this tool to this agent."""
        if self._passkeys is None or tool not in GRANTED_ONLY:
            return {}
        return await self._passkeys.step_up_options(grant_purpose(agent_id, tool))

    async def give(
        self,
        workspace_id: UUID,
        agent_id: UUID,
        tool: str,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> GrantVerdict:
        """Give the agent ``tool`` once ``principal`` signed exactly this with their own passkey."""
        now = self._clock()
        verdict = await self._givable(workspace_id, agent_id, tool)
        if verdict is None:
            verdict = await self._signed(workspace_id, agent_id, tool, credential, principal)
        await self._audit("tool_grant.give", verdict, workspace_id, agent_id, tool, principal, now)
        return verdict

    async def take(
        self, workspace_id: UUID, agent_id: UUID, tool: str, *, principal: Principal
    ) -> GrantVerdict:
        """Take the tool away at once (no passkey: it only takes power away)."""
        now = self._clock()
        allowed = authorize(
            principal.role, Operation.TAKE_EMAIL_DRAFT, Channel.DASHBOARD, step_up_at=None, now=now
        ).allowed
        if not allowed:
            verdict = GrantVerdict.NOT_ALLOWED
        elif tool not in GRANTED_ONLY:
            verdict = GrantVerdict.UNKNOWN_TOOL
        elif await self._rows(workspace_id).take(agent_id, tool):
            verdict = GrantVerdict.DONE
        else:
            verdict = GrantVerdict.NOT_GIVEN
        await self._audit("tool_grant.take", verdict, workspace_id, agent_id, tool, principal, now)
        return verdict

    async def _givable(self, workspace_id: UUID, agent_id: UUID, tool: str) -> GrantVerdict | None:
        """Why this tool cannot be given to this agent, or ``None``."""
        if tool not in GRANTED_ONLY:
            return GrantVerdict.UNKNOWN_TOOL
        agent = await AgentRows(self._db.scoped(self._tenant, workspace_id)).get(agent_id)
        if agent is None:
            return GrantVerdict.UNKNOWN_AGENT
        pack = await RoleVersionRows(self._db.scoped(self._tenant)).get(agent.role_id, agent.version)
        if pack is None or tool not in tools_of(pack.files.get("ROLE.md", "")):
            return GrantVerdict.NOT_ON_CARD
        if ToolLevel(pack.permission).rank < _LEVELS[tool].rank:
            return GrantVerdict.ABOVE_PERMISSION
        if tool in await self.granted(workspace_id, agent_id):
            return GrantVerdict.ALREADY_GIVEN
        return None

    async def _signed(  # one return per reason
        self,
        workspace_id: UUID,
        agent_id: UUID,
        tool: str,
        credential: dict[str, object] | None,
        principal: Principal,
    ) -> GrantVerdict:
        # Would a fresh signature let this person give it from the dashboard? If not, nothing is signed.
        if self._passkeys is None or not _may_give(principal, self._clock()):
            return GrantVerdict.NOT_ALLOWED
        if credential is None:
            return GrantVerdict.NEEDS_PASSKEY
        signed = await self._passkeys.step_up(grant_purpose(agent_id, tool), credential, by=principal)
        if signed is None:
            return GrantVerdict.PASSKEY_FAILED
        if not _may_give(principal, signed):  # pragma: no cover  # judged again when signed: same role
            return GrantVerdict.NOT_ALLOWED
        grant = ToolGrant(agent_id, tool, principal.actor, self._clock(), signed)
        given = await self._rows(workspace_id).give(grant)
        return GrantVerdict.DONE if given else GrantVerdict.ALREADY_GIVEN

    async def _audit(  # noqa: PLR0913, PLR0917  # each is a separate audit field
        self,
        action: str,
        verdict: GrantVerdict,
        workspace_id: UUID,
        agent_id: UUID,
        tool: str,
        principal: Principal,
        now: datetime,
    ) -> None:
        shown = tool if tool in GRANTED_ONLY else "(not a grantable tool)"
        say(self._log, "tool_grant_decided", action=action, verdict=verdict.value, tool=shown)
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=principal.actor,
                action=action,
                outcome=AuditOutcome.ALLOW if verdict is GrantVerdict.DONE else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                project_id=workspace_id,
                target_ref=f"agent:{agent_id}",
                details={"verdict": verdict.value, "tool": shown},
            )
        )


def _may_give(principal: Principal, signed_at: datetime) -> bool:
    """Whether ``principal`` may give a built-in tool on the dashboard with a passkey signed then."""
    return authorize(
        principal.role, Operation.GIVE_EMAIL_DRAFT, Channel.DASHBOARD, step_up_at=signed_at, now=signed_at
    ).allowed


__all__ = ["GRANTED_ONLY", "GrantVerdict", "ToolGrants", "grant_purpose"]
