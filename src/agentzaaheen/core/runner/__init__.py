"""The runner: the one way an agent run starts, through fixed checkpoints in code (ADR-036, F11).

What it does:
    :class:`Runner` starts every agent run: kill switches, the job's door
    (switches and caps), the agent's frozen role pack and its tools are
    checked before anything runs; the start is written down first; every
    model answer must have the role's shape (sent back with the reason at
    most twice, then "needs a look"); the end,
    its findings and its real cost are saved together; a run that died
    halfway is closed later as interrupted. Every step is logged in plain
    English and audited.

Public interface:
    Everything in ``__all__`` below. An agent is any :class:`AgentWork`; it can
    only be started with a :class:`RunTicket`, which only the runner makes.

Must never:
    Hold credentials or reach the network (agents reach tools through the
    policy gate and models through the model gateway); start an agent any
    other way than :meth:`Runner.run`; save a finding into another workspace.
"""

from agentzaaheen.core.runner.agent import (
    MAX_FINDINGS,
    AgentResult,
    AgentWork,
    FindingDraft,
    RunnerOnlyError,
    RunTicket,
    SystemWork,
)
from agentzaaheen.core.runner.leak import (
    CheckedFindings,
    LeakCheck,
    check_findings,
    checked_action,
    leak_check,
)
from agentzaaheen.core.runner.run import (
    CLOSE_GRACE,
    RunCode,
    Runner,
    RunReport,
    WorkspaceTools,
    system_agent_id,
)
from agentzaaheen.core.runner.shape import (
    MAX_RETRIES,
    NEEDS_A_LOOK,
    AgentFailedError,
    CheckedModel,
    NeedsALookError,
    Shape,
    ShapeRefusal,
)
from agentzaaheen.core.runner.work_posts import (
    TASK_ERROR,
    NotePosted,
    NoteVerdict,
    WorkBoard,
    WorkNote,
    WorkStep,
    blocked_text,
    finished_text,
    not_connected_text,
    skipped_text,
    started_text,
)

__all__ = [
    "CLOSE_GRACE",
    "MAX_FINDINGS",
    "MAX_RETRIES",
    "NEEDS_A_LOOK",
    "TASK_ERROR",
    "AgentFailedError",
    "AgentResult",
    "AgentWork",
    "CheckedFindings",
    "CheckedModel",
    "FindingDraft",
    "LeakCheck",
    "NeedsALookError",
    "NotePosted",
    "NoteVerdict",
    "RunCode",
    "RunReport",
    "RunTicket",
    "Runner",
    "RunnerOnlyError",
    "Shape",
    "ShapeRefusal",
    "SystemWork",
    "WorkBoard",
    "WorkNote",
    "WorkStep",
    "WorkspaceTools",
    "blocked_text",
    "check_findings",
    "checked_action",
    "finished_text",
    "leak_check",
    "not_connected_text",
    "skipped_text",
    "started_text",
    "system_agent_id",
]
