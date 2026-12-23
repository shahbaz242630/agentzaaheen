"""Who may make, change, pause, resume and remove an agent chain (ADR-049 slice b, F22).

A chain decides which agents start one another's work, so making one,
changing its words or steps, resuming a paused one and removing one are an
admin's or the owner's, each signed with their own passkey for exactly that
change (:data:`~agentzaaheen.core.policy.access.Operation.SET_CHAIN`). Its
purpose names the chain (or, for a new one, the workspace) and a fingerprint
of the exact name, task and steps, so a signature fits nothing else.
**Pausing** is the brake (the same rule as pausing an agent): a member's, no
passkey. Run now is giving a task (:mod:`agentzaaheen.core.runner.chains`).
Setting or clearing a chain's **schedule** (ADR-049 slice c) is ``SET_CHAIN``
too: its purpose names the chain and a fingerprint of the exact time and days
(or "clear"), so a signature for 06:00 fits nothing but 06:00 on those days.

The rules, in order (the first that fails is the answer, written down): the
words and steps are well formed, every step is an agent of this workspace
(the database checks it again), the person may do it, and for the riskier
changes, Windows Hello signed exactly this, just now. A chain is not changed
while a run of it is under way (``chain.busy``). Every decision is audited
and logged with its verdict and counts only, never a chain's name or task.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, time
from enum import StrEnum
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.scheduler.chain_schedule import EVERY_DAY, passed_today, time_text
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import (
    AgentChain,
    AgentChains,
    AgentRows,
    AgentTask,
    AgentTasks,
    ChainState,
    Database,
)
from agentzaaheen.core.store.agent_chains import MAX_NAME, MAX_STEPS, MAX_TASK, MIN_STEPS


class ChainVerdict(StrEnum):
    """How a change to a chain ended. Safe to log, audit and show."""

    DONE = "chain.done"
    NOT_ALLOWED = "chain.not_allowed"
    NEEDS_PASSKEY = "chain.needs_passkey"  # sign exactly this change with Windows Hello, then send it again
    PASSKEY_FAILED = "chain.passkey_failed"
    BAD_NAME = "chain.bad_name"  # 1 to 80 printable characters, no '/'
    BAD_TASK = "chain.bad_task"  # 1 to 2000 characters
    BAD_STEPS = "chain.bad_steps"  # 2 to 5 agents, each once
    UNKNOWN_AGENT = "chain.unknown_agent"  # a step is not an agent of this workspace
    UNKNOWN = "chain.unknown"
    REMOVED = "chain.removed"
    NOT_ON = "chain.not_on"  # only a chain that is on can be paused
    NOT_PAUSED = "chain.not_paused"  # only a paused chain can be resumed
    BUSY = "chain.busy"  # a run of it is under way: change it once the run ends
    CHANGED = "chain.changed"  # someone else changed its state meanwhile: look again, then send it again
    BAD_SCHEDULE = "chain.bad_schedule"  # a time of day (whole minutes) and 1 to 7 weekdays


class ChainChange(StrEnum):
    """Which riskier change a passkey signs."""

    CREATE = "create"
    EDIT = "edit"
    RESUME = "resume"
    REMOVE = "remove"
    SCHEDULE = "schedule"  # set or clear its schedule (ADR-049 slice c)


@dataclass(frozen=True)
class ChainSchedule:
    """When a chain (or a single agent) starts on its own: a local time and a weekday mask (Monday 1 ...)."""

    at: time
    days: int

    def exact(self) -> str:
        """The words a passkey signs for it, e.g. "06:00|31" (Monday to Friday)."""
        return f"{time_text(self.at)}|{self.days}"

    def well_formed(self) -> bool:
        """Whether it is a whole minute of a local day, on 1 to 7 weekdays."""
        at = self.at
        return at.tzinfo is None and not at.second and not at.microsecond and 1 <= self.days <= EVERY_DAY


def schedule_purpose(chain_id: UUID, schedule: ChainSchedule | None) -> str:
    """The challenge's purpose: this chain's schedule set to exactly this time and these days, or cleared."""
    exact = "clear" if schedule is None else schedule.exact()
    digest = hashlib.sha256(exact.encode("utf-8")).hexdigest()
    return f"step:chain:{ChainChange.SCHEDULE.value}:{chain_id}:{digest}"


def _bad_schedule(schedule: ChainSchedule | None) -> ChainVerdict | None:
    return None if schedule is None or schedule.well_formed() else ChainVerdict.BAD_SCHEDULE


@dataclass(frozen=True)
class ChainWords:
    """A chain's words and steps, as a person sent them."""

    name: str
    task: str
    steps: tuple[UUID, ...]

    def cleaned(self) -> ChainWords:
        """The same, with the space around the words taken off."""
        return ChainWords(self.name.strip(), self.task.strip(), tuple(self.steps))


def chain_purpose(change: ChainChange, target: UUID, words: ChainWords | None = None) -> str:
    """The challenge's purpose: this change, to this chain (or workspace, if new), these exact words."""
    purpose = f"step:chain:{change.value}:{target}"
    if words is None:
        return purpose
    cleaned = words.cleaned()
    exact = "\x1f".join([cleaned.name, cleaned.task, *(str(s) for s in cleaned.steps)])
    return f"{purpose}:{hashlib.sha256(exact.encode('utf-8')).hexdigest()}"


def _malformed(words: ChainWords) -> ChainVerdict | None:
    name, task, steps = words.name, words.task, words.steps
    if not 1 <= len(name) <= MAX_NAME or not name.isprintable() or "/" in name:
        return ChainVerdict.BAD_NAME
    if not 1 <= len(task) <= MAX_TASK:
        return ChainVerdict.BAD_TASK
    if not MIN_STEPS <= len(steps) <= MAX_STEPS or len(set(steps)) != len(steps):
        return ChainVerdict.BAD_STEPS
    return None


def _missing(chain: AgentChain | None) -> ChainVerdict | None:
    """Why a chain cannot be changed for being gone, or ``None``."""
    if chain is None:
        return ChainVerdict.UNKNOWN
    if chain.state is ChainState.REMOVED:
        return ChainVerdict.REMOVED
    return None


class ChainControl:
    """One tenant's agent chains: list, make, change, pause, resume and remove them."""

    def __init__(
        self, db: Database, tenant_id: UUID, *, passkeys: StepUp | None, clock: Callable[[], datetime]
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._passkeys = passkeys
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.chains")

    def _chains(self, workspace_id: UUID) -> AgentChains:
        return AgentChains(self._db.scoped(self._tenant, workspace_id))

    async def listed(self, workspace_id: UUID) -> list[AgentChain]:
        """The workspace's chains that are not removed, oldest first."""
        return await self._chains(workspace_id).listed()

    async def last_steps(self, workspace_id: UUID) -> dict[UUID, AgentTask]:
        """Each chain's newest step task: how far its last run got."""
        return await AgentTasks(self._db.scoped(self._tenant, workspace_id)).chains_latest()

    async def options(self, change: ChainChange, target: UUID, words: ChainWords | None) -> dict[str, object]:
        """Options for Windows Hello to sign exactly this change ({} without passkeys)."""
        if self._passkeys is None:
            return {}
        return await self._passkeys.step_up_options(chain_purpose(change, target, words))

    async def schedule_options(self, chain_id: UUID, schedule: ChainSchedule | None) -> dict[str, object]:
        """Options for Windows Hello to sign exactly this schedule (or clearing it) ({} without passkeys)."""
        if self._passkeys is None:
            return {}
        return await self._passkeys.step_up_options(schedule_purpose(chain_id, schedule))

    async def create(
        self,
        workspace_id: UUID,
        words: ChainWords,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> tuple[ChainVerdict, UUID | None]:
        """Make a chain, switched on, once signed; the verdict and the new chain's id."""
        words = words.cleaned()
        chain_id = uuid4()
        refused = _malformed(words) or await self._agents_missing(workspace_id, words.steps)
        outcome = refused or await self._signed(
            chain_purpose(ChainChange.CREATE, workspace_id, words), credential, principal
        )
        if isinstance(outcome, datetime):
            now = self._clock()
            made = AgentChain(
                chain_id, words.name, words.task, words.steps, ChainState.ON, principal.actor, now,
                principal.actor, now, outcome,
            )  # fmt: skip
            await self._chains(workspace_id).add(made)
            verdict = ChainVerdict.DONE
        else:
            verdict = outcome
        await self._audit("chain.create", verdict, workspace_id, chain_id, principal, steps=len(words.steps))
        return verdict, chain_id if verdict is ChainVerdict.DONE else None

    async def edit(
        self,
        workspace_id: UUID,
        chain_id: UUID,
        words: ChainWords,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> ChainVerdict:
        """Change a chain's name, task and steps, once signed (not while a run of it is under way)."""
        words = words.cleaned()
        refused = _malformed(words) or await self._changeable(workspace_id, chain_id)
        refused = refused or await self._agents_missing(workspace_id, words.steps)
        outcome = refused or await self._signed(
            chain_purpose(ChainChange.EDIT, chain_id, words), credential, principal
        )
        if isinstance(outcome, datetime):
            edited = await self._chains(workspace_id).edit(
                chain_id, name=words.name, task=words.task, steps=words.steps, step_up_at=outcome
            )
            verdict = ChainVerdict.DONE if edited else ChainVerdict.REMOVED
        else:
            verdict = outcome
        await self._audit("chain.edit", verdict, workspace_id, chain_id, principal, steps=len(words.steps))
        return verdict

    async def pause(self, workspace_id: UUID, chain_id: UUID, *, principal: Principal) -> ChainVerdict:
        """Pause a chain at once (the brake): nothing new starts; a run under way stops at its next step."""
        now = self._clock()
        brake = authorize(principal.role, Operation.PAUSE_AGENT, Channel.DASHBOARD, step_up_at=None, now=now)
        verdict = (
            ChainVerdict.NOT_ALLOWED if not brake.allowed else await self._exists(workspace_id, chain_id)
        )
        if verdict is None:
            moved = await self._chains(workspace_id).move(
                chain_id, ChainState.ON, ChainState.PAUSED, by=principal.actor, now=now
            )
            verdict = ChainVerdict.DONE if moved else ChainVerdict.NOT_ON
        await self._audit("chain.pause", verdict, workspace_id, chain_id, principal)
        return verdict

    async def resume(
        self,
        workspace_id: UUID,
        chain_id: UUID,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> ChainVerdict:
        """Switch a paused chain on again, once signed."""
        outcome = await self._exists(workspace_id, chain_id) or await self._signed(
            chain_purpose(ChainChange.RESUME, chain_id), credential, principal
        )
        if isinstance(outcome, datetime):
            moved = await self._chains(workspace_id).move(
                chain_id, ChainState.PAUSED, ChainState.ON, by=principal.actor, now=self._clock(),
                step_up_at=outcome,
            )  # fmt: skip
            verdict = ChainVerdict.DONE if moved else ChainVerdict.NOT_PAUSED
        else:
            verdict = outcome
        await self._audit("chain.resume", verdict, workspace_id, chain_id, principal)
        return verdict

    async def remove(
        self,
        workspace_id: UUID,
        chain_id: UUID,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> ChainVerdict:
        """Remove a chain for good, once signed; a run under way stops at its next step."""
        chains = self._chains(workspace_id)
        chain = await chains.get(chain_id)
        verdict = _missing(chain)
        if chain is not None and verdict is None:
            outcome = await self._signed(chain_purpose(ChainChange.REMOVE, chain_id), credential, principal)
            if isinstance(outcome, datetime):
                moved = await chains.move(
                    chain_id, chain.state, ChainState.REMOVED, by=principal.actor, now=self._clock(),
                    step_up_at=outcome,
                )  # fmt: skip
                verdict = ChainVerdict.DONE if moved else ChainVerdict.CHANGED
            else:
                verdict = outcome
        verdict = verdict or ChainVerdict.UNKNOWN  # pragma: no branch  # set on every path above
        await self._audit("chain.remove", verdict, workspace_id, chain_id, principal)
        return verdict

    async def set_schedule(  # noqa: PLR0913  # which chain, its schedule, the signature, who, and the zone
        self,
        workspace_id: UUID,
        chain_id: UUID,
        schedule: ChainSchedule | None,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        zone: ZoneInfo,
    ) -> ChainVerdict:
        """Set (or, with ``None``, clear) when a chain starts on its own, once signed.

        ``zone`` is the tenant's time zone: a schedule saved after its time today first runs on its next day.
        """
        outcome = (
            _bad_schedule(schedule)
            or await self._exists(workspace_id, chain_id)
            or await self._signed(schedule_purpose(chain_id, schedule), credential, principal)
        )
        if isinstance(outcome, datetime):
            chains = self._chains(workspace_id)
            if schedule is None:
                saved = await chains.clear_schedule(chain_id, step_up_at=outcome)
            else:
                done_on = passed_today(self._clock(), zone, at=schedule.at)
                saved = await chains.set_schedule(
                    chain_id, at=schedule.at, days=schedule.days, done_on=done_on, step_up_at=outcome
                )
            verdict = ChainVerdict.DONE if saved else ChainVerdict.REMOVED
        else:
            verdict = outcome
        action = "chain.schedule_clear" if schedule is None else "chain.schedule_set"
        days = None if schedule is None else schedule.days
        await self._audit(action, verdict, workspace_id, chain_id, principal, days=days)
        return verdict

    # ---- the rules

    async def _exists(self, workspace_id: UUID, chain_id: UUID) -> ChainVerdict | None:
        return _missing(await self._chains(workspace_id).get(chain_id))

    async def _changeable(self, workspace_id: UUID, chain_id: UUID) -> ChainVerdict | None:
        verdict = await self._exists(workspace_id, chain_id)
        if verdict is None and await AgentTasks(self._db.scoped(self._tenant, workspace_id)).chain_busy(
            chain_id
        ):
            return ChainVerdict.BUSY
        return verdict

    async def _agents_missing(self, workspace_id: UUID, steps: Sequence[UUID]) -> ChainVerdict | None:
        known = {a.agent_id for a in await AgentRows(self._db.scoped(self._tenant, workspace_id)).agents()}
        return None if set(steps) <= known else ChainVerdict.UNKNOWN_AGENT

    async def _signed(
        self, purpose: str, credential: dict[str, object] | None, principal: Principal
    ) -> ChainVerdict | datetime:
        """When the person signed exactly ``purpose`` with their own passkey, or why not."""
        # Would a fresh signature let this person do it from the dashboard? If not, nothing is signed.
        if self._passkeys is None or not may_set_chain(principal, self._clock()):
            return ChainVerdict.NOT_ALLOWED
        if credential is None:
            return ChainVerdict.NEEDS_PASSKEY
        signed = await self._passkeys.step_up(purpose, credential, by=principal)
        if signed is None:
            return ChainVerdict.PASSKEY_FAILED
        if not may_set_chain(principal, signed):  # pragma: no cover  # judged again when signed: same role
            return ChainVerdict.NOT_ALLOWED
        return signed

    async def _audit(  # noqa: PLR0913  # each is a separate audit field
        self,
        action: str,
        verdict: ChainVerdict,
        workspace_id: UUID,
        chain_id: UUID,
        principal: Principal,
        *,
        steps: int | None = None,
        days: int | None = None,
    ) -> None:
        say(self._log, "chain_decided", workspace=str(workspace_id), action=action, verdict=verdict.value)
        details: dict[str, str | int] = {"verdict": verdict.value}
        if steps is not None:
            details["steps"] = steps  # how many, never which words
        if days is not None:
            details["days"] = days  # the weekday mask of a schedule set (its time is in the chain's row)
        await self._ledger.record(
            AuditDraft(
                at=self._clock(),
                actor=principal.actor,
                action=action,
                outcome=AuditOutcome.ALLOW if verdict is ChainVerdict.DONE else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                project_id=workspace_id,
                target_ref=f"chain:{chain_id}",
                details=details,
            )
        )


def may_set_chain(principal: Principal, now: datetime, signed_at: datetime | None = None) -> bool:
    """Whether ``principal`` may change a chain or a schedule on the dashboard with a passkey signed then.

    ``signed_at``: when it was signed, if not just ``now`` (a signature gone stale is refused).
    """
    return authorize(
        principal.role, Operation.SET_CHAIN, Channel.DASHBOARD, step_up_at=signed_at or now, now=now
    ).allowed


__all__ = [
    "ChainChange",
    "ChainControl",
    "ChainSchedule",
    "ChainVerdict",
    "ChainWords",
    "chain_purpose",
    "may_set_chain",
    "schedule_purpose",
]
