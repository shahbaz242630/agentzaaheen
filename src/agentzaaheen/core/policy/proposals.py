"""A person decides a proposal; an approved one is sent once, as proposed (ADR-SEC-011, F20 3b-2a).

An agent never acts by itself: an acting tool only ever becomes a proposal
(the golden rule). This is where a person decides one (ADR-042: admins and owners approve, with
their own passkey; a member may reject).

**Approving** is signed with Windows Hello for that one proposal
(``step:action:<id>``). A proposal's tool, arguments and target can never
change (migration 0023), so the signature covers exactly what will be sent.
The rules, in order (the first that fails is the answer, written down):

- the proposal is in this workspace and still proposed;
- it passed the leak check when it was made (a held one can never be approved);
- we know how to send it: today only an acting custom MCP tool
  (``custom_mcp``), whose target is the tool itself;
- that tool is **still given, and still counts**, for the agent whose run
  proposed it (its server approved with the same list and the same tick);
- Windows Hello signed exactly this proposal, just now.

Then, in this order: the proposal moves proposed → approved in one statement
(a second approval finds nothing to move); its exact arguments are sent once
through :meth:`McpCaller.send_approved`, which runs every outbound rule again
(customer data, secrets, size, a fresh tool list against the approval, the
input shape); and it moves approved → sent, or → failed with the reason. It
is never retried: a failed send needs a new proposal. If the app stopped
between "approved" and the send's end, the proposal stays "approved" and is
never sent again by itself (at most once, never twice).

**Rejecting** needs no passkey: it only takes a possibility away.

**Proposing again** (F20 3c): a *failed* proposal can be copied, once, into a
new proposal with exactly the same tool, arguments and target. It is only a
proposal: an admin or the owner approves it with Windows Hello like any other, and
every rule runs again when it is sent. A failed send is never retried by
itself; this is a person's own, deliberate retry.

What the page says about a failed send: whether it **reached** the server
(``yes``: it answered, even with an error; ``maybe``: it went out and then
failed, e.g. a timeout, so it may have acted; ``no``: refused before it left).

Tainted proposals (from a run that read outside text) are approved the same
way, by the approver's own signature only; the page says they are tainted.
No rule ever approves anything by itself.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.agent_mcp_tools import TARGET_KIND, AgentMcpTools, gate_name
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.custom_mcp_calls import McpCaller, McpCallVerdict
from agentzaaheen.core.policy.email_drafts import EMAIL_THREAD
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.sdk import Action, ActionLevel, ActionStatus, RunRecord, get_logger, say
from agentzaaheen.core.store import Database, Records

SHOWN_STATUSES = (
    ActionStatus.PROPOSED,
    ActionStatus.APPROVED,
    ActionStatus.SENT,
    ActionStatus.FAILED,
    ActionStatus.REJECTED,
)


class DecideVerdict(StrEnum):
    """How a decision ended. Safe to log, audit and show."""

    SENT = "proposal.sent"
    SEND_FAILED = "proposal.send_failed"  # approved, but the send was refused or failed: ``outcome`` says why
    REJECTED = "proposal.rejected"
    NOT_ALLOWED = "proposal.not_allowed"
    NEEDS_PASSKEY = "proposal.needs_passkey"
    PASSKEY_FAILED = "proposal.passkey_failed"
    UNKNOWN = "proposal.unknown"
    ALREADY_DECIDED = "proposal.already_decided"
    HELD = "proposal.held"  # it failed the leak check when it was made: never approved
    CANNOT_SEND = "proposal.cannot_send"  # no way to send this kind yet
    NOT_GIVEN = "proposal.not_given"  # the tool is no longer given, or no longer counts, for that agent
    PROPOSED_AGAIN = "proposal.proposed_again"
    NOT_FAILED = "proposal.not_failed"  # only a failed proposal can be proposed again


@dataclass(frozen=True)
class Decided:
    """A decision's end, and for a send, the call's own verdict (``mcp_call.*``)."""

    verdict: DecideVerdict
    outcome: str | None = None


@dataclass(frozen=True)
class ProposalView:
    """One proposal as the page shows it. ``arguments`` were written by an agent: show as plain text."""

    id: UUID
    run_id: UUID
    tool: str
    server: str | None  # the custom server and its own tool name, when it still resolves
    server_tool: str | None
    arguments: dict[str, object]
    status: str
    held: bool  # it failed the leak check when it was made: never approved
    tainted: bool
    approved_at: datetime | None
    finished_at: datetime | None
    outcome: str | None
    created_at: datetime | None
    reached: str | None  # sent or failed: "yes", "maybe" or "no" (see the module text)
    # Who made it: the run's agent (an agent's id, or a built-in job's name); None if the run is not found.
    agent: str | None = None


MAYBE_SENT = "mcp_call.maybe_sent"  # it went out, then failed: it may have acted
ERROR_ANSWER = "mcp_call.error_answer"  # the server answered that it failed


def reached(action: Action) -> str | None:
    """Whether a finished send reached the server: "yes", "maybe" or "no"; None if it was never sent."""
    if action.status is ActionStatus.SENT or action.outcome == ERROR_ANSWER:
        return "yes"
    if action.status is not ActionStatus.FAILED:
        return None
    return "maybe" if action.outcome == MAYBE_SENT else "no"


def _tool_of(
    run: RunRecord | None, action: Action, tools: Mapping[tuple[UUID, str], tuple[str, str]]
) -> tuple[str, str] | None:
    """The server and tool of the agent whose run proposed this, if that tool still counts for it."""
    if run is None:  # pragma: no cover  # an action's run must exist (foreign key)
        return None
    try:
        agent_id = UUID(run.agent)
    except ValueError:  # a built-in job's run: it is given no custom tools
        return None
    return tools.get((agent_id, action.tool))


def action_purpose(action_id: UUID) -> str:
    """The challenge's purpose: its signature fits only this one proposal."""
    return f"step:action:{action_id}"


class Proposals:
    """One tenant's proposals: list them, approve one (Windows Hello) and send it once, or reject it."""

    def __init__(  # noqa: PLR0913  # the store, whose, the passkey, the given tools, the sender, the time
        self,
        db: Database,
        tenant_id: UUID,
        *,
        passkeys: StepUp | None,
        tools: AgentMcpTools,
        caller: McpCaller | None,
        clock: Callable[[], datetime],
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._passkeys = passkeys
        self._tools = tools
        self._caller = caller
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.proposals")

    def _records(self, workspace_id: UUID) -> Records:
        return Records(self._db.scoped(self._tenant, workspace_id))

    async def listed(self, workspace_id: UUID, *, limit: int = 50) -> list[ProposalView]:
        """The workspace's proposals, newest first, each with the server tool it would call.

        Never an email draft (ADR-045 E4): it holds a customer's address and a reply, so only owners and
        admins see it, on its own page (``core.api.email_drafts``); everyone else sees a count.
        """
        actions = await self._records(workspace_id).actions(
            SHOWN_STATUSES, limit=limit, not_kind=EMAIL_THREAD
        )
        tools = await self._sendable_tools(workspace_id)
        views = []
        records = self._records(workspace_id)
        for a in actions:
            if a.run_id is None:  # a person's own email reply: never on this page (and never another kind)
                continue
            run = await records.get_run(a.run_id)
            found = _tool_of(run, a, tools)
            views.append(
                ProposalView(
                    id=a.id,
                    run_id=a.run_id,
                    tool=a.tool,
                    server=None if found is None else found[0],
                    server_tool=None if found is None else found[1],
                    arguments=dict(a.payload),
                    status=a.status.value,
                    held=not a.leak_check_passed,
                    tainted=a.tainted,
                    approved_at=a.approved_at,
                    finished_at=a.finished_at,
                    outcome=a.outcome,
                    created_at=a.created_at,
                    reached=reached(a),
                    agent=None if run is None else run.agent,
                )
            )
        return views

    async def approvable(self, workspace_id: UUID, action_id: UUID) -> DecideVerdict | None:
        """Why this proposal cannot be approved now, or ``None`` if it can (before any signature)."""
        action = await self._records(workspace_id).get_action(action_id)
        problem, _found = await self._checked(workspace_id, action)
        return problem

    async def options(self, action_id: UUID) -> dict[str, object]:
        """Options for Windows Hello to sign exactly this proposal."""
        if self._passkeys is None:
            return {}
        return await self._passkeys.step_up_options(action_purpose(action_id))

    async def approve(
        self,
        workspace_id: UUID,
        action_id: UUID,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> Decided:
        """Approve once ``principal`` signed exactly this proposal with their own passkey; send it once.

        The actions table keeps who approved by their user id (``approved_by``).
        """
        now = self._clock()
        records = self._records(workspace_id)
        action = await records.get_action(action_id)
        problem, found = await self._checked(workspace_id, action)
        decided = Decided(problem) if problem is not None else None
        if decided is None and action is not None and found is not None:
            decided = await self._signed_and_sent(records, action, found, credential, principal)
        decided = decided or Decided(DecideVerdict.NOT_ALLOWED)
        await self._audit("proposal.approve", decided, workspace_id, action_id, action, principal, now=now)
        return decided

    async def reject(self, workspace_id: UUID, action_id: UUID, *, principal: Principal) -> Decided:
        """Reject a proposal at once (no passkey: it only takes a possibility away)."""
        now = self._clock()
        allowed = authorize(
            principal.role, Operation.REJECT_ACTION, Channel.DASHBOARD, step_up_at=None, now=now
        ).allowed
        records = self._records(workspace_id)
        action = await records.get_action(action_id)
        if not allowed:
            decided = Decided(DecideVerdict.NOT_ALLOWED)
        elif action is None:
            decided = Decided(DecideVerdict.UNKNOWN)
        elif await records.reject_action(action_id, at=now) is None:
            decided = Decided(DecideVerdict.ALREADY_DECIDED)
        else:
            decided = Decided(DecideVerdict.REJECTED)
        await self._audit("proposal.reject", decided, workspace_id, action_id, action, principal, now=now)
        return decided

    async def again(self, workspace_id: UUID, action_id: UUID, *, principal: Principal) -> Decided:
        """Copy a failed proposal, once, into a new one with the same arguments (still to be approved)."""
        now = self._clock()
        allowed = authorize(
            principal.role, Operation.PROPOSE_AGAIN, Channel.DASHBOARD, step_up_at=None, now=now
        ).allowed
        records = self._records(workspace_id)
        action = await records.get_action(action_id)
        if not allowed:
            decided = Decided(DecideVerdict.NOT_ALLOWED)
        elif action is None:
            decided = Decided(DecideVerdict.UNKNOWN)
        elif action.status is not ActionStatus.FAILED:
            decided = Decided(DecideVerdict.NOT_FAILED)
        else:
            copy = action.model_copy(  # the same tool, arguments, target, leak check and taint
                update={
                    "id": uuid4(),
                    "idempotency_key": f"again:{action.id}",
                    "status": ActionStatus.PROPOSED,
                    "approved_by": None,
                    "approved_at": None,
                    "finished_at": None,
                    "outcome": None,
                    "created_at": None,
                }
            )
            kept = await records.add_action(Action.model_validate(copy.model_dump()))
            decided = Decided(DecideVerdict.PROPOSED_AGAIN if kept else DecideVerdict.ALREADY_DECIDED)
        await self._audit("proposal.again", decided, workspace_id, action_id, action, principal, now=now)
        return decided

    async def _checked(
        self, workspace_id: UUID, action: Action | None
    ) -> tuple[DecideVerdict | None, tuple[str, str] | None]:
        """(why not, or None; the server and tool it would call)."""
        if action is None:
            return DecideVerdict.UNKNOWN, None
        if action.status is not ActionStatus.PROPOSED:
            return DecideVerdict.ALREADY_DECIDED, None
        if not action.leak_check_passed:
            return DecideVerdict.HELD, None
        if (
            action.target_kind != TARGET_KIND
            or action.level is not ActionLevel.ACT
            or action.target_ref != action.tool
            or self._caller is None
        ):
            return DecideVerdict.CANNOT_SEND, None
        found = await self._resolved(workspace_id, action, await self._sendable_tools(workspace_id))
        if found is None:
            return DecideVerdict.NOT_GIVEN, None
        return None, found

    async def _sendable_tools(self, workspace_id: UUID) -> Mapping[tuple[UUID, str], tuple[str, str]]:
        """(agent, gate name) -> (server, tool) for every acting tool that still counts in the workspace."""
        found: dict[tuple[UUID, str], tuple[str, str]] = {}
        for g in await self._tools.given(workspace_id):
            name = None if g.server is None else gate_name(g.server, g.tool)
            if g.live and g.level == "act" and g.server is not None and name is not None:
                found[(g.agent_id, name)] = (g.server, g.tool)
        return found

    async def _resolved(
        self, workspace_id: UUID, action: Action, tools: Mapping[tuple[UUID, str], tuple[str, str]]
    ) -> tuple[str, str] | None:
        """The server and tool of the agent whose run proposed this, if that tool still counts for it."""
        return _tool_of(await self._records(workspace_id).get_run(action.run_id), action, tools)

    async def _signed_and_sent(  # noqa: PLR0911  # one return per reason; the decision
        self,
        records: Records,
        action: Action,
        found: tuple[str, str],
        credential: dict[str, object] | None,
        principal: Principal,
    ) -> Decided:
        # Would a fresh signature let this person approve from the dashboard? If not, nothing is signed.
        if self._passkeys is None or self._caller is None or principal.user_id is None:
            return Decided(DecideVerdict.NOT_ALLOWED)
        if not _may_approve(principal, self._clock()):
            return Decided(DecideVerdict.NOT_ALLOWED)
        if credential is None:
            return Decided(DecideVerdict.NEEDS_PASSKEY)
        signed = await self._passkeys.step_up(action_purpose(action.id), credential, by=principal)
        if signed is None:
            return Decided(DecideVerdict.PASSKEY_FAILED)
        if not _may_approve(principal, signed):  # pragma: no cover  # judged again when signed: same role
            return Decided(DecideVerdict.NOT_ALLOWED)
        if await records.approve_action(action.id, by=principal.user_id, at=signed) is None:
            return Decided(DecideVerdict.ALREADY_DECIDED)  # decided by someone else in the meantime
        server, tool = found
        result = await self._caller.send_approved(server, tool, action.payload, action_id=action.id)
        sent = result.verdict is McpCallVerdict.DONE and not result.is_error
        outcome = result.verdict.value
        if result.is_error:
            outcome = ERROR_ANSWER
        elif result.verdict is McpCallVerdict.FAILED and result.went_out:
            outcome = MAYBE_SENT
        await records.finish_action(action.id, sent=sent, outcome=outcome, at=self._clock())
        if sent:
            say(self._log, "proposal_sent", tool=action.tool)
        else:
            say(self._log, "proposal_send_failed", tool=action.tool, outcome=outcome)
        return Decided(DecideVerdict.SENT if sent else DecideVerdict.SEND_FAILED, outcome)

    async def _audit(  # noqa: PLR0913, PLR0917  # each is a separate audit field
        self,
        what: str,
        decided: Decided,
        workspace_id: UUID,
        action_id: UUID,
        action: Action | None,
        principal: Principal,
        *,
        now: datetime,
    ) -> None:
        verdict = decided.verdict.value
        say(self._log, "proposal_decided", action=what, verdict=verdict, outcome=decided.outcome)
        good = decided.verdict in {DecideVerdict.SENT, DecideVerdict.REJECTED, DecideVerdict.PROPOSED_AGAIN}
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=principal.actor,
                action=what,
                outcome=AuditOutcome.ALLOW if good else AuditOutcome.DENY,
                reason_code=decided.verdict.value,
                correlation_id=uuid4(),
                project_id=workspace_id,
                target_ref=f"action:{action_id}",
                details={
                    "verdict": decided.verdict.value,
                    "outcome": decided.outcome,
                    "tool": None if action is None else action.tool,
                    "tainted": None if action is None else action.tainted,
                },
            )
        )


def _may_approve(principal: Principal, signed_at: datetime) -> bool:
    """Whether ``principal`` may approve a proposal on the dashboard with a passkey signed then."""
    return authorize(
        principal.role, Operation.APPROVE_ACTION, Channel.DASHBOARD, step_up_at=signed_at, now=signed_at
    ).allowed
