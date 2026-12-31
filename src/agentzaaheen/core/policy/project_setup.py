"""One approval that sets a project up: its brief, documents, agents, schedules, cap and the Board (0078).

The scout drafts, a person corrects, and one passkey signs exactly what they
saw: the purpose is a fingerprint of the whole setup, so a signature fits
nothing else. Until then nothing of the draft is used (repository text is
untrusted).

Nothing here is a new power. Each part goes through the control that already
owns it, with its own rule, audit and database checks: giving and switching on
agents and caps (:class:`~agentzaaheen.core.policy.agents.AgentControl`), when
they start (:class:`~agentzaaheen.core.policy.agent_schedules.AgentScheduleControl`)
and the Board's switch (:class:`~agentzaaheen.core.policy.board_approvals.BoardApprovals`,
the owner's alone).

Everything is checked before anything is signed. The parts are then kept in an
order that is safe to stop at: the project's own switch comes last, so a new
project whose setup broke half way runs nothing. Approving again carries on:
a part already done stays as it is.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from agentzaaheen.core.llm_gateway.scout_text import plain_text, visible
from agentzaaheen.core.policy.access import Channel, Operation, Role
from agentzaaheen.core.policy.agent_schedules import (
    AgentScheduleControl,
    ScheduleVerdict,
    WantedSchedule,
    malformed,
)
from agentzaaheen.core.policy.agents import AgentControl, AgentVerdict
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.board_approvals import BoardApprovals, BoardVerdict
from agentzaaheen.core.policy.board_list import BoardKind
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard
from agentzaaheen.core.sdk import (
    MAX_DOCUMENTS,
    contains_secret,
    get_logger,
    is_doc,
    is_plain_path,
    is_secret_path,
    say,
)
from agentzaaheen.core.store import Database, ProjectSetup, ProjectSetups

MAX_BRIEF = 4_000  # as an agent reads it (core.runner.brief)
MAX_THINGS = 12  # in each list of things that may not work
MAX_THING = 200  # characters of one
MAX_AGENTS = 40
MAX_PATH = 200
MAX_CAP_MINOR = 100_000_00  # a typing mistake, not a real monthly cap


class SetupVerdict(StrEnum):
    """How approving a setup ended. Safe to log, audit and show."""

    DONE = "setup.done"
    NOT_ALLOWED = "setup.not_allowed"
    NEEDS_PASSKEY = "setup.needs_passkey"  # sign exactly this with Windows Hello, then send it again
    PASSKEY_FAILED = "setup.passkey_failed"
    BAD_BRIEF = "setup.bad_brief"  # 1 to 4,000 characters
    BRIEF_HOLDS_SECRET = "setup.brief_holds_secret"  # noqa: S105  # nosec B105  # a verdict, not a password
    BAD_LISTS = "setup.bad_lists"  # more than 12 things planned, or not clear
    BAD_DOCUMENTS = "setup.bad_documents"
    BAD_AGENTS = "setup.bad_agents"  # too many, a role twice, or one not in the library
    BAD_SCHEDULE = "setup.bad_schedule"
    BAD_CAP = "setup.bad_cap"
    NO_CLAUDE_KEY = "setup.no_claude_key"  # the Board needs one
    PART_DONE = "setup.part_done"  # a part was refused after others were kept: approve again to finish


@dataclass(frozen=True)
class WantedAgent:
    """One agent to have working, and when it starts by itself (``None``: only when asked)."""

    role_id: str
    schedule: WantedSchedule | None


@dataclass(frozen=True)
class WantedSetup:
    """A project's setup as a person approves it. ``cap_minor``: the monthly cap of it and of each agent."""

    brief: str
    documents: tuple[str, ...]
    agents: tuple[WantedAgent, ...]
    cap_minor: int
    board: bool
    planned: tuple[str, ...] = ()  # the repository's words, as the person left them: one thing each
    unclear: tuple[str, ...] = ()

    def cleaned(self) -> WantedSetup:
        """The same, without characters nobody sees, the space around the brief and empty things."""
        return replace(
            self,
            brief=visible(self.brief).strip(),
            planned=_things(self.planned),
            unclear=_things(self.unclear),
        )


def setup_purpose(workspace_id: UUID, wanted: WantedSetup) -> str:
    """The challenge's purpose: this workspace set up as exactly this."""
    wanted = wanted.cleaned()
    exact = json.dumps(
        [
            wanted.brief,
            list(wanted.documents),
            [[a.role_id, _exact(a.schedule)] for a in wanted.agents],
            wanted.cap_minor,
            wanted.board,
            [list(wanted.planned), list(wanted.unclear)],
        ],
        separators=(",", ":"),
    )
    return f"step:project-setup:{workspace_id}:{hashlib.sha256(exact.encode('utf-8')).hexdigest()}"


def _exact(schedule: WantedSchedule | None) -> list[object] | None:
    if schedule is None:
        return None
    return [schedule.when.exact(), schedule.on, schedule.cleaned().task]


class SetupControl:
    """Approve a project's setup with one signature, through the controls that own each part."""

    def __init__(  # noqa: PLR0913  # the database, whose, each part's own control, the passkeys and the time
        self,
        db: Database,
        tenant_id: UUID,
        *,
        agents: AgentControl,
        schedules: AgentScheduleControl,
        board: BoardApprovals,
        role_ids: frozenset[str],
        passkeys: StepUp | None,
        clock: Callable[[], datetime],
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._agents = agents
        self._schedules = schedules
        self._board = board
        self._role_ids = role_ids  # the roles a project may be given
        self._passkeys = passkeys
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.setup")

    def _rows(self, workspace_id: UUID) -> ProjectSetups:
        return ProjectSetups(self._db.scoped(self._tenant, workspace_id))

    async def approved(self, workspace_id: UUID) -> ProjectSetup | None:
        """The setup a person approved for the workspace, if one is."""
        return await self._rows(workspace_id).get()

    def may(self, role: Role, *, board: bool) -> bool:
        """Whether ``role`` may approve a setup (``board``: one that switches the Board on)."""
        ops = [Operation.ASSIGN_AGENT, Operation.RESUME, Operation.SET_CHAIN]
        if board:
            ops.append(Operation.BOARD_ON)
        return all(may_on_dashboard(role, op, self._clock()) for op in ops)

    async def claude_key(self) -> bool:
        """Whether the Board could work: a Claude key is saved."""
        return await self._board.key_saved()

    async def options(self, workspace_id: UUID, wanted: WantedSetup) -> dict[str, object]:
        """Options for Windows Hello to sign exactly this setup ({} without passkeys)."""
        if self._passkeys is None:
            return {}
        return await self._passkeys.step_up_options(setup_purpose(workspace_id, wanted))

    async def approve(
        self,
        workspace_id: UUID,
        wanted: WantedSetup,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        zone: ZoneInfo,
    ) -> SetupVerdict:
        """Set the project up as ``wanted``, once signed. ``zone``: the tenant's, for the schedules."""
        wanted = wanted.cleaned()
        judged = await self._judged(workspace_id, wanted, credential, principal)
        if judged is SetupVerdict.NEEDS_PASSKEY:
            return judged  # a prompt for Windows Hello, not a decision
        if isinstance(judged, SetupVerdict):
            verdict = judged
        else:
            done = await self._keep(workspace_id, wanted, judged, principal, zone)
            verdict = SetupVerdict.DONE if done else SetupVerdict.PART_DONE
        await self._audit(verdict, workspace_id, wanted, principal)
        return verdict

    async def _judged(
        self,
        workspace_id: UUID,
        wanted: WantedSetup,
        credential: dict[str, object] | None,
        principal: Principal,
    ) -> SetupVerdict | datetime:
        """When the person signed exactly this setup, or why it is refused (nothing is kept yet)."""
        if self._passkeys is None or not self.may(principal.role, board=wanted.board):
            return SetupVerdict.NOT_ALLOWED
        wrong = _wrong(wanted, self._role_ids)
        if wrong is not None:
            return wrong
        if wanted.board and not await self._board.key_saved():
            return SetupVerdict.NO_CLAUDE_KEY
        if credential is None:
            return SetupVerdict.NEEDS_PASSKEY
        signed = await self._passkeys.step_up(setup_purpose(workspace_id, wanted), credential, by=principal)
        return SetupVerdict.PASSKEY_FAILED if signed is None else signed

    async def _keep(
        self, workspace_id: UUID, wanted: WantedSetup, signed: datetime, principal: Principal, zone: ZoneInfo
    ) -> bool:
        """Keep each part, the project's own switch last; ``False`` at the first one refused."""
        await self._rows(workspace_id).put(
            ProjectSetup(
                wanted.brief,
                wanted.documents,
                principal.actor,
                self._clock(),
                signed,
                wanted.planned,
                wanted.unclear,
            )
        )
        for agent in wanted.agents:
            if not await self._agent(workspace_id, agent, wanted.cap_minor, signed, principal, zone):
                return False
        if wanted.board:
            # The agents' scheduled results too: where the Board was on before 0079, that kind is still off.
            board = await self._board.change(
                workspace_id, on=True, kinds={BoardKind.AGENT_RESULT.value: True},
                credential=None, principal=principal, signed_at=signed,
            )  # fmt: skip
            if board not in {BoardVerdict.SAVED, BoardVerdict.UNCHANGED}:
                return False
        on = await self._agents.set_workspace(
            workspace_id,
            enabled=True,
            cap_minor=wanted.cap_minor,
            principal=principal,
            channel=Channel.DASHBOARD,
            step_up_at=signed,
        )
        return on is AgentVerdict.DONE

    async def _agent(  # noqa: PLR0913, PLR0917  # where, which agent, its cap, the signature, who and the zone
        self,
        workspace_id: UUID,
        wanted: WantedAgent,
        cap_minor: int,
        signed: datetime,
        principal: Principal,
        zone: ZoneInfo,
    ) -> bool:
        """Give the agent if the project lacks it, set when it starts, then switch it on with its cap."""
        given = await self._agents.give(
            workspace_id, wanted.role_id, principal=principal, channel=Channel.DASHBOARD
        )
        if given not in {AgentVerdict.DONE, AgentVerdict.ALREADY_GIVEN}:
            return False
        agent_id = await self._agents.agent_of(workspace_id, wanted.role_id)
        if agent_id is None:  # pragma: no cover  # it was given just above, and the app deletes no agent
            return False
        if wanted.schedule is not None:
            kept = await self._schedules.save(
                workspace_id, agent_id, wanted.schedule, None,
                principal=principal, zone=zone, signed_at=signed,
            )  # fmt: skip
            if kept is not ScheduleVerdict.DONE:
                return False
        on = await self._agents.set_agent(
            workspace_id,
            agent_id,
            enabled=True,
            cap_minor=cap_minor,
            principal=principal,
            channel=Channel.DASHBOARD,
            step_up_at=signed,
        )
        return on is AgentVerdict.DONE

    async def _audit(
        self, verdict: SetupVerdict, workspace_id: UUID, wanted: WantedSetup, principal: Principal
    ) -> None:
        say(self._log, "project_setup_decided", workspace=str(workspace_id), verdict=verdict.value,
            count=len(wanted.agents))  # fmt: skip
        await self._ledger.record(
            AuditDraft(
                at=self._clock(),
                actor=principal.actor,
                action="project.setup",
                outcome=AuditOutcome.ALLOW if verdict is SetupVerdict.DONE else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                project_id=workspace_id,
                target_ref=f"workspace:{workspace_id}",
                # Sizes only: the brief's words and the paths are in its row.
                details={
                    "verdict": verdict.value,
                    "agents": len(wanted.agents),
                    "scheduled": sum(a.schedule is not None for a in wanted.agents),
                    "documents": len(wanted.documents),
                    "planned": len(wanted.planned),
                    "unclear": len(wanted.unclear),
                    "chars": len(wanted.brief),
                    "cap_minor": wanted.cap_minor,
                    "board": wanted.board,
                },
            )
        )


def _things(given: tuple[str, ...]) -> tuple[str, ...]:
    """The things, each on one line without its bullet; empty ones go."""
    lines = (plain_text(thing, MAX_THING).removeprefix("- ").strip() for thing in given)
    return tuple(line for line in lines if line)


def _wrong(wanted: WantedSetup, role_ids: frozenset[str]) -> SetupVerdict | None:
    """What is not usable in this setup, or ``None``."""
    roles = [a.role_id for a in wanted.agents]
    checks = (
        (SetupVerdict.BAD_BRIEF, not 1 <= len(wanted.brief) <= MAX_BRIEF),
        (SetupVerdict.BAD_LISTS, max(len(wanted.planned), len(wanted.unclear)) > MAX_THINGS),
        (
            SetupVerdict.BRIEF_HOLDS_SECRET,
            contains_secret("\n".join([wanted.brief, *wanted.planned, *wanted.unclear])),
        ),
        (SetupVerdict.BAD_DOCUMENTS, not _usable(wanted.documents)),
        (
            SetupVerdict.BAD_AGENTS,
            len(roles) > MAX_AGENTS or len(set(roles)) != len(roles) or not role_ids >= set(roles),
        ),
        (
            SetupVerdict.BAD_SCHEDULE,
            any(a.schedule is not None and malformed(a.schedule.cleaned()) for a in wanted.agents),
        ),
        (SetupVerdict.BAD_CAP, not 1 <= wanted.cap_minor <= MAX_CAP_MINOR),  # 0 would let nothing run
    )
    return next((verdict for verdict, bad in checks if bad), None)


def _usable(documents: tuple[str, ...]) -> bool:
    """Plain paths to documents of the repository, each once, none that could hold a secret."""
    return (
        len(documents) <= MAX_DOCUMENTS
        and len(set(documents)) == len(documents)
        and all(
            len(p) <= MAX_PATH and is_plain_path(p) and is_doc(p) and not is_secret_path(p) for p in documents
        )
    )


__all__ = [
    "MAX_AGENTS",
    "MAX_BRIEF",
    "MAX_THING",
    "MAX_THINGS",
    "SetupControl",
    "SetupVerdict",
    "WantedAgent",
    "WantedSetup",
    "setup_purpose",
]
