"""What an agent is to the runner, and the ticket only the runner can give it (ADR-036, F11 slice 1).

An agent is any object with a role, a tool list, a budget and an async
``run(ticket)``. It cannot be started without a :class:`RunTicket`, and a
ticket can only be made inside this package (:func:`_mint`): making one
anywhere else raises :class:`RunnerOnlyError`, and a test fails if any code outside
``core/runner`` even tries. So every run passes the runner's checkpoints.

What an agent hands back is an :class:`AgentResult`: finding drafts only. The
runner adds the tenant, the workspace and the run before anything is saved,
so an agent cannot write into another workspace or claim another run.

An agent is handed its bookmarks (where it got to last time) on the ticket and
says where it got to now in :attr:`AgentResult.bookmarks`; the runner moves them
only together with the findings (slice 4).

An agent never holds the model: its ticket carries a
:class:`~agentzaaheen.core.runner.shape.CheckedModel`, which only answers in the
role's shape (checkpoint 3, slice 2). A built-in job (:class:`SystemWork`, the
scout) is not a workspace's agent: it names its own fixed instructions'
fingerprint instead of a frozen role pack.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agentzaaheen.core.policy import Budget
from agentzaaheen.core.policy.board import SYSTEM_SEAT, BoardSeat
from agentzaaheen.core.policy.lesson_advice import LessonLine
from agentzaaheen.core.runner.recent_work import PastFinding
from agentzaaheen.core.runner.shape import CheckedModel
from agentzaaheen.core.runner.today_facts import FactsGiven
from agentzaaheen.core.sdk import DataClass, Evidence, FindingKind, Severity, Trust
from agentzaaheen.core.store import MAX_BOOKMARKS, MAX_MESSAGE_CHARS, BoardChannel, BoardKind, BoardMessage

if TYPE_CHECKING:
    from agentzaaheen.core.runner.door import ToolDoor

MAX_FINDINGS = 50  # a run that "finds" more than this is not working; the rest would be noise

_BOOKMARK_NAME = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$"  # the same rule as the bookmarks table
BookmarkName = Annotated[str, StringConstraints(pattern=_BOOKMARK_NAME, max_length=64)]
BookmarkValue = Annotated[str, StringConstraints(min_length=1, max_length=256)]

_RUNNER = object()  # the runner's own seal: only this package holds it


class RunnerOnlyError(RuntimeError):
    """A run ticket was made outside the runner."""


@dataclass(frozen=True)
class RunTicket:
    """One run's facts, handed to the agent by the runner: never made by anyone else.

    ``pack`` is the agent's **frozen** role pack (the copy stored when the role
    was given to the workspace), not the live one in the library. ``door`` is the
    run's only way to a tool (checkpoint 2, :mod:`~agentzaaheen.core.runner.door`).
    """

    run_id: UUID
    workspace_id: UUID
    agent_id: UUID
    role_id: str
    version: str
    pack: Mapping[str, str]
    tools: frozenset[str]
    budget: Budget
    started_at: datetime
    model: CheckedModel | None
    bookmarks: Mapping[str, str]
    door: ToolDoor | None
    board: tuple[BoardMessage, ...]  # its channels' newest messages, newest first: untrusted to the reader
    seat: BoardSeat  # where it may read and post on the message board (F14 slice 2a)
    # What people in its project corrected before (ADR-050 slice 2): advice, never instructions.
    lessons: tuple[LessonLine, ...]
    # Its own newest findings in its project (agent quality, 21 Dec): a model's words, never instructions.
    past: tuple[PastFinding, ...]
    # Its part of its project's fact sheet (1 Jan 2027); none: the run has nothing to do with sheets.
    facts: FactsGiven | None
    seal: object = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.seal is not _RUNNER:
            raise RunnerOnlyError("only the runner starts an agent run")


def _mint(  # noqa: PLR0913  # each is a separate fact of the run
    *,
    run_id: UUID,
    workspace_id: UUID,
    agent_id: UUID,
    role_id: str,
    version: str,
    pack: Mapping[str, str],
    tools: frozenset[str],
    budget: Budget,
    started_at: datetime,
    model: CheckedModel | None,
    bookmarks: Mapping[str, str],
    door: ToolDoor | None = None,
    board: tuple[BoardMessage, ...] = (),
    seat: BoardSeat = SYSTEM_SEAT,
    lessons: tuple[LessonLine, ...] = (),
    past: tuple[PastFinding, ...] = (),
    facts: FactsGiven | None = None,
) -> RunTicket:
    """A ticket with the runner's seal (for ``core.runner.run`` only)."""
    return RunTicket(
        run_id,
        workspace_id,
        agent_id,
        role_id,
        version,
        dict(pack),
        tools,
        budget,
        started_at,
        model,
        dict(bookmarks),
        door,
        board,
        seat,
        lessons,
        past,
        facts,
        _RUNNER,
    )


class FindingDraft(BaseModel):
    """A finding as an agent writes it: the runner adds where and which run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: FindingKind
    severity: Severity
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(max_length=20_000)
    evidence: tuple[Evidence, ...] = Field(min_length=1)
    metric_refs: dict[str, str] = Field(default_factory=dict)
    trust: Trust
    data_class: DataClass


MAX_MESSAGES = 1  # message-board posts per run (F14 slice 1): a note, not a stream


class MessageDraft(BaseModel):
    """A message-board post as an agent writes it (F14): the runner adds where, who, which run and when.

    A request or discussion, never an order (ADR-038). It is kept only if the leak check finds nothing.
    ``reply_to`` answers a message the run was shown (its thread and channel); otherwise it starts a
    thread in ``channel``. The runner keeps it only where the role's seat allows (slice 2a).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: BoardKind = BoardKind.DISCUSSION
    body: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    channel: BoardChannel = BoardChannel.PROJECT
    reply_to: UUID | None = None


class AgentResult(BaseModel):
    """What one run found. No findings means "nothing found", never "did not run".

    ``delivered`` is for work saved somewhere other than findings (the scout's advice): the run is "ok".
    ``bookmarks`` is where the agent got to; the runner moves them only when the run ended well and
    every finding was saved with them. ``messages`` are its message-board posts (F14), checked by the
    runner before they are kept.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    findings: tuple[FindingDraft, ...] = Field(default=(), max_length=MAX_FINDINGS)
    delivered: bool = False
    bookmarks: dict[BookmarkName, BookmarkValue] = Field(default_factory=dict, max_length=MAX_BOOKMARKS)
    messages: tuple[MessageDraft, ...] = Field(default=(), max_length=MAX_MESSAGES)
    # The agent said the task is outside its job card (its one finding says why and who should do it):
    # the task ends as "declined", not a failure, and a chain stops there without a retry.
    declined: bool = False


class AgentWork(Protocol):
    """An agent, as the runner sees it."""

    @property
    def role_id(self) -> str:
        """The role it does: must be the role of the agent it runs as."""
        ...

    @property
    def tools(self) -> frozenset[str]:
        """The tools it may ask for (at most 6; checked against its role's permission)."""
        ...

    @property
    def budget(self) -> Budget:
        """Its hard limits for one run (steps, tokens, seconds)."""
        ...

    async def run(self, ticket: RunTicket) -> AgentResult:
        """Do one run's work and say what it found."""
        ...


class SystemWork(AgentWork, Protocol):
    """A built-in job (the scout): no workspace agent, switch or cap; read-only, and it spends nothing.

    ``version`` is the SHA-256 of its fixed instructions, so every run names exactly what it ran.
    """

    @property
    def version(self) -> str:
        """The fingerprint of its instructions (64 hex characters)."""
        ...
