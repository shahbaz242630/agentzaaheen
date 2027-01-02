"""Checkpoint 2: every tool call an agent makes goes through one door and the gate (ADR-036, F20 3b-1a).

The runner gives each run one :class:`ToolDoor` on its ticket. An agent that
wants a tool asks the door, never the tool itself:

1. The kill switches are read **now** (a stop pressed mid-run stops the next call).
2. :func:`policy.gate.decide` judges the call from server state only: the run,
   the agent's tools and permission, the split-run rule over the run's **live**
   trust and data class, the budget, the arguments, the target.
3. The decision is written to the audit chain, allowed or not.
4. An allowed **read** runs; its answer enters the run's state (trust and data
   class only ever go up) and, when untrusted, comes back wrapped in an
   ``<untrusted source=...>`` block that its own text cannot close.
5. An allowed **draft or act** never runs: it becomes a proposal (an Action)
   with the leak check done in :func:`~agentzaaheen.core.runner.leak.checked_action`;
   a proposal from a tainted run is marked so in the audit chain (ADR-SEC-006).
   The runner saves the run's proposals with its end (an action must name a run
   that exists), so a run that never ends leaves none. Nothing leaves until the
   Chairman approves.

Anything unknown or failing is a refusal with a code, never a crash. The words
of a call and its answer are never logged or audited: only the tool, the
decision and sizes.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID, uuid4

from pydantic import ValidationError

from agentzaaheen.core.llm_gateway import KnownNames
from agentzaaheen.core.policy import (
    AgentPolicy,
    DenyReason,
    Effect,
    ProjectPolicy,
    RunState,
    Target,
    ToolCall,
    audit_draft,
    decide,
    load_kill_switches,
)
from agentzaaheen.core.policy.agent_mcp_tools import Drafter
from agentzaaheen.core.policy.data_sources import NO_OUTAGE, NothingRead, PartlyRead, TeamRead, call_code
from agentzaaheen.core.policy.email_drafts import DRAFT_TAKES, EMAIL_THREAD, THREAD_ARG
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.runner.leak import CustomerScope, checked_action
from agentzaaheen.core.sdk import (
    Action,
    ActionLevel,
    DataClass,
    RequestRule,
    SourceError,
    ToolLevel,
    ToolSpec,
    Trust,
    WrongRequestError,
    get_logger,
    say,
)
from agentzaaheen.core.store import Database

MAX_ARGUMENT_BYTES = 8 * 1024
MAX_ANSWER_CHARS = 200_000  # an answer longer than this is cut before it enters the run
WRONG_CALLS_WARNED = 3  # this many wrong calls in one run are worth a warning
MAX_PROPOSALS = 20  # per run: more than this is not working

# Runs one read tool: (its arguments, its checked target) -> its answer as text. Fails as ``SourceError``.
ToolRun = Callable[[Mapping[str, object], Target | None], Awaitable[str]]
# Checks one tool's arguments: None if they fit, else a short safe reason (never the words). It raises
# ``WrongRequestError`` instead when the agent can put them right.
ArgsCheck = Callable[[Mapping[str, object]], str | None]
# Whether a target of one kind exists and belongs to the workspace.
TargetOwner = Callable[[UUID, Target], bool]


@dataclass(frozen=True)
class ToolAnswer:
    """What the door said. ``text`` is the answer (wrapped when untrusted); ``reason`` a code when refused."""

    allowed: bool
    text: str = ""
    reason: str | None = None
    proposal_id: UUID | None = None
    # Its source did not answer, or not all of it: the outage's code, also beside an answer that says so. A
    # call that was refused, or failed for another reason, is only :data:`NO_OUTAGE`. None: it went well.
    failed: str | None = None
    # When the call itself was wrong: what to put right, in our own words (never the model's or a source's).
    advice: str = ""
    # The source answered only that the call failed: shown to the model, but it read nothing to rest on.
    nothing_read: bool = False
    found: tuple[UUID, ...] = ()  # the team's findings it showed, by their ids


class DoorChecks:
    """The gate's server-side lookups for one run: argument checks per tool, owners per target kind."""

    def __init__(
        self,
        args: Mapping[str, ArgsCheck] | None = None,
        owners: Mapping[str, TargetOwner] | None = None,
    ) -> None:
        self._args = dict(args or {})
        self._owners = dict(owners or {})

    def with_owner(self, kind: str, owner: TargetOwner) -> DoorChecks:
        """The same checks, with ``owner`` deciding targets of ``kind`` (for one run's own tools)."""
        return DoorChecks(self._args, {**self._owners, kind: owner})

    def with_workspace(self, args: Mapping[str, ArgsCheck], owners: Mapping[str, TargetOwner]) -> DoorChecks:
        """The same checks, plus a workspace's own argument checks and target owners (ours win)."""
        return DoorChecks({**args, **self._args}, {**owners, **self._owners})

    def validate_args(self, spec: ToolSpec, args: Mapping[str, object]) -> str | None:
        """Plain data under the size cap, then the tool's own check if it has one."""
        try:
            return self._problem(spec, args)
        except WrongRequestError as exc:
            return exc.reason_code

    def wrong_request(self, spec: ToolSpec, args: Mapping[str, object]) -> WrongRequestError | None:
        """How to put right arguments the gate refused; ``None`` when that is not for the agent to know."""
        try:
            self._problem(spec, args)
        except WrongRequestError as exc:
            return exc
        return None

    def _problem(self, spec: ToolSpec, args: Mapping[str, object]) -> str | None:
        try:
            sent = json.dumps(dict(args), separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            return "the arguments are not plain data"
        check = self._args.get(spec.name)
        problem = None if check is None else check(args)
        if problem is None and len(sent.encode("utf-8")) > MAX_ARGUMENT_BYTES:
            raise WrongRequestError(
                RequestRule.TOO_LONG,
                f"The arguments are too long together: at most {MAX_ARGUMENT_BYTES:,} bytes, and you sent "
                f"{len(sent.encode('utf-8')):,} (a letter outside English takes 2 or more). Send less text.",
                sent=len(args),
                chars=len(sent),
            )
        return problem

    def owns_target(self, project_id: UUID, target: Target) -> bool:
        """Only a kind with a known owner check, and only when it says yes."""
        owner = self._owners.get(target.kind)
        return owner is not None and owner(project_id, target) is True


# What a tool takes whose target the agent names in an argument, by the target's kind.
_TARGET_TAKES: Mapping[str, str] = {
    EMAIL_THREAD: f"{THREAD_ARG} is missing or is not one text. {DRAFT_TAKES}"
}


def _no_target(spec: ToolSpec, args: Mapping[str, object]) -> WrongRequestError | None:
    """How to name the target the call left out; ``None`` when it is not the agent that names it."""
    takes = _TARGET_TAKES.get(spec.target_kind or "")
    return None if takes is None else WrongRequestError(RequestRule.MISSING, takes, sent=len(args))


def wrapped(source: str, text: str) -> str:
    """Someone else's text as a run may see it: inside a block its own words cannot close or open."""
    safe = text.replace("</untrusted", "<\\/untrusted").replace("<untrusted", "<\\untrusted")
    return f'<untrusted source="{source}">\n{safe}\n</untrusted>'


class ToolDoor:
    """One run's only way to a tool. Made by the runner; an agent only ever calls :meth:`use`."""

    def __init__(  # noqa: PLR0913  # each is a separate, independently sourced fact of the run
        self,
        db: Database,
        tenant_id: UUID,
        *,
        state: RunState,
        agent: AgentPolicy,
        project: ProjectPolicy,
        specs: Mapping[str, ToolSpec],
        runs: Mapping[str, ToolRun],
        checks: DoorChecks,
        names: KnownNames | None,
        clock: Callable[[], datetime],
        drafters: Mapping[str, Drafter] | None = None,
    ) -> None:
        self._drafters = dict(drafters or {})  # how a draft tool's proposal is built (e.g. email.draft)
        self._db = db
        self._tenant = tenant_id
        self._state = state
        self._agent = agent
        self._project = project
        self._specs = {name: specs[name] for name in agent.tools if name in specs}
        self._runs = {name: run for name, run in runs.items() if name in self._specs}
        # A run that starts with internal facts and people's words may send nothing out, from its first call
        # on: the gate refuses these, and the model is not even offered them.
        inside = state.trust is Trust.UNTRUSTED and state.data_class is not DataClass.PUBLIC
        self._closed = tuple(name for name, s in sorted(self._specs.items()) if inside and s.outbound)
        self._checks = checks
        self._names = names
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)
        self._proposals: list[Action] = []
        self._wrong_calls = 0  # calls in this run whose own arguments were wrong
        self._log = get_logger("agentzaaheen.runner")

    @property
    def proposals(self) -> tuple[Action, ...]:
        """The run's proposals so far, each leak-checked (the runner saves them with the run's end)."""
        return tuple(self._proposals)

    @property
    def state(self) -> RunState:
        """The run as the gate sees it now (trust and data class only ever go up)."""
        return self._state

    @property
    def tools(self) -> tuple[ToolSpec, ...]:
        """The tools a model is offered: this run's own, by name, less those that cannot run.

        A read with no function behind it can only be refused (30 Dec 2026: Monitoring's scheduled run was
        offered five). A draft or act tool never runs, it becomes a proposal, so it is always offered.
        """
        gone = {*self.cannot_run, *self._closed}
        return tuple(self._specs[name] for name in sorted(self._specs) if name not in gone)

    @property
    def closed(self) -> tuple[str, ...]:
        """This run's own tools that carry words out, closed from its start by what it was given."""
        return self._closed

    @property
    def cannot_run(self) -> tuple[str, ...]:
        """This run's own read tools with no function behind them here, by name."""
        return tuple(
            name
            for name, spec in sorted(self._specs.items())
            if spec.level is ToolLevel.READ and name not in self._runs and name not in self._closed
        )

    async def use(self, tool: str, args: Mapping[str, object], *, target: Target | None = None) -> ToolAnswer:
        """Ask for one tool call. Refused, run, or turned into a proposal: never raises."""
        now = self._clock()
        try:
            call = ToolCall(run_id=self._state.run_id, tool=tool[:80], args=dict(args), target=target)
        except ValidationError:
            return await self._said(tool, "door.bad_call")
        try:
            switches = await load_kill_switches(self._db, self._tenant)
        except Exception:  # noqa: BLE001  # cannot know the switches: never call blind
            return await self._said(tool, "door.switches_unreadable")
        spec = self._specs.get(call.tool)
        decision = decide(
            call,
            spec=spec,
            agent=self._agent,
            project=self._project,
            switches=switches,
            state=self._state,
            checks=self._checks,
            now=now,
        )
        await self._ledger.record(audit_draft(decision, call, self._state, now=now, correlation_id=uuid4()))
        if not decision.allowed or spec is None:
            reason = decision.reason.value if decision.reason is not None else "door.refused"
            wrong = None
            if decision.reason is DenyReason.BAD_ARGS and spec is not None:
                wrong = self._checks.wrong_request(spec, call.args)
            elif decision.reason is DenyReason.MISSING_TARGET and spec is not None:
                wrong = _no_target(spec, call.args)
            if wrong is not None:
                return self._wrong(call.tool, wrong, reason)
            say(self._log, "tool_call_refused", tool=call.tool, reason=reason)
            return ToolAnswer(allowed=False, reason=reason, failed=NO_OUTAGE)
        if decision.effect is Effect.EXECUTE:
            return await self._run(call, spec)
        return await self._propose(call, spec, tainted=decision.proposal_tainted)

    async def _run(self, call: ToolCall, spec: ToolSpec) -> ToolAnswer:
        run = self._runs.get(spec.name)
        if run is None:
            return await self._said(spec.name, "door.no_runner")
        try:
            said = await run(call.args, call.target)
        except WrongRequestError as exc:
            return self._wrong(spec.name, exc, f"door.failed.{exc.rule.value}")
        except SourceError as exc:
            refused = await self._said(spec.name, f"door.failed.{exc.reason_code}"[:64])
            return replace(refused, failed=call_code(spec.name, exc.reason_code))
        text = said[:MAX_ANSWER_CHARS]
        self._state = self._state.after_result(spec, tokens=len(text) // 4)
        say(self._log, "tool_call_answered", tool=spec.name, chars=len(text))
        shown = text if spec.result_trust is Trust.TRUSTED else wrapped(f"tool:{spec.name}", text)
        failed = call_code(spec.name, said.code) if isinstance(said, PartlyRead) else None
        found = said.found if isinstance(said, TeamRead) else ()
        return ToolAnswer(
            allowed=True, text=shown, failed=failed, nothing_read=isinstance(said, NothingRead), found=found
        )

    async def _propose(self, call: ToolCall, spec: ToolSpec, *, tainted: bool) -> ToolAnswer:
        target = call.target
        if target is None:  # pragma: no cover  # the gate refuses a draft or act call without a target
            return await self._said(spec.name, "gate.missing_target")
        if len(self._proposals) >= MAX_PROPOSALS:
            return await self._said(spec.name, "door.too_many_proposals")
        payload: dict[str, object] = dict(call.args)
        customer: CustomerScope | None = None
        drafter = self._drafters.get(spec.name)
        if drafter is not None:  # code builds what is proposed (e.g. the recipient from the stored email)
            try:
                plan = drafter(call.args, target)
            except Exception:  # noqa: BLE001  # a drafter that fails proposes nothing, never ends the run
                return await self._said(spec.name, "door.draft_failed")
            if isinstance(plan, str):
                return await self._said(spec.name, plan[:64])
            payload = dict(plan.payload)
            customer = None if plan.recipient is None else CustomerScope(plan.recipient, plan.recipient_name)
        sent = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        key = hashlib.sha256(f"{self._state.run_id}:{spec.name}:{target.ref}:{sent}".encode()).hexdigest()
        action, check = checked_action(
            tenant_id=self._tenant,
            project_id=self._state.project_id,
            run_id=self._state.run_id,
            tool=spec.name,
            level=ActionLevel.DRAFT if spec.level is ToolLevel.DRAFT else ActionLevel.ACT,
            payload=payload,
            target_kind=target.kind,
            target_ref=target.ref,
            data_classes=[self._state.data_class],
            idempotency_key=key,
            names=self._names,
            tainted=tainted,
            customer=customer,
        )
        same = next((p for p in self._proposals if p.idempotency_key == action.idempotency_key), None)
        if same is None:
            self._proposals.append(action)
        else:
            action = same  # the same proposal twice in one run is one proposal
        outcome = ("ready" if check.passed else "held") + ("_from_a_tainted_run" if tainted else "")
        say(self._log, "tool_call_proposed", tool=spec.name, outcome=outcome)
        note = "Proposed for the owner's approval (kept when the run ends); nothing was sent."
        if not check.passed:
            note = "Held: it would carry something that must not leave, so it can never be approved."
        return ToolAnswer(allowed=True, text=note, proposal_id=action.id)

    def _wrong(self, tool: str, wrong: WrongRequestError, reason: str) -> ToolAnswer:
        """The call itself was wrong, so nothing ran: the log gets the rule and sizes, never the words."""
        run_id = str(self._state.run_id)
        say(
            self._log,
            "tool_call_wrong_request",
            tool=tool,
            run_id=run_id,
            code=wrong.rule.value,
            count=wrong.sent,
            chars=wrong.chars,
            limit=wrong.limit,
        )
        self._wrong_calls += 1
        if self._wrong_calls == WRONG_CALLS_WARNED:  # once in a run
            say(self._log, "tool_calls_keep_going_wrong", run_id=run_id, tool=tool, count=self._wrong_calls)
        return ToolAnswer(allowed=False, reason=reason, failed=NO_OUTAGE, advice=wrong.advice)

    async def _said(self, tool: str, reason: str) -> ToolAnswer:
        say(self._log, "tool_call_refused", tool=tool[:80], reason=reason)
        return ToolAnswer(allowed=False, reason=reason, failed=NO_OUTAGE)
