"""Runs the agent exam in one demo project: queues each task, waits for it, reads it back and grades it.

- **Only a demo project.** :func:`demo_project` takes only an active project that ``tools.demo_seed`` made
  (its append-only ``workspaces.add`` audit entry says so); any other is refused before anything is written.
- **The normal path.** Each task goes through :class:`~tools.dashboard_ask.LaptopAsk`, wired by the
  dashboard's own function: the ``agent_tasks`` queue, the runner, the agent's own switch and cap, the stop
  switches, the door, the gate and the audit log. The exam never switches an agent on, sets a cap or gives a
  tool: an agent that may not run is "not run", with what the owner should do.
- **In this process.** The dashboard learns of a new task only from its own pages, so a task kept by another
  process would wait there until a restart. The exam therefore works its own tasks with the same worker code.
  It never calls the worker's ``start`` (that would fail the live dashboard's running tasks), sends no phone
  alert, and reads made-up numbers and pull requests (:mod:`tools.agent_exam_data`) instead of a service.
- **The Board reviewer (B1)** is the real one on the tenant's Claude key, behind the model gate and its
  monthly cap, given one fixed result. Its note is graded, not kept, and it can accept nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api.connector_reads import ConnectorReads
from agentzaaheen.core.api.findings_reads import FindingsReads
from agentzaaheen.core.api.payment_reads import PaymentReads
from agentzaaheen.core.auth import Site
from agentzaaheen.core.llm_gateway.board_review import ReviewSkip
from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Principal, Role
from agentzaaheen.core.policy.principal import owner_of, principal_of
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.runner.chain_review import BoardReviewer
from agentzaaheen.core.sdk import RunOutcome, get_logger, say
from agentzaaheen.core.store import (
    TASK_INTERRUPTED,
    AgentRun,
    AgentTask,
    AgentTasks,
    ChainReview,
    ChainReviews,
    Database,
    Records,
    TaskState,
    TeamFindings,
    WorkspaceRow,
    WorkspaceRows,
)
from tools import dashboard, demo_seed, vault_key
from tools.agent_exam_data import SEEDED_TITLES, ChainResult, FixedSources, SeedFindings, sourceless_result
from tools.agent_exam_tasks import (
    ITEMS,
    NOT_YET,
    REVIEW_ID,
    REVIEW_ROLE,
    ExamItem,
    Result,
    Status,
    Work,
    grade,
    grade_review,
    item_of,
    why,
)
from tools.dashboard_ask import AskVerdict, LaptopAsk
from tools.dashboard_briefs import project_briefs
from tools.dashboard_models import LiveGate, OwnAddresses, resolve_model_hosts, rows_now
from tools.dashboard_review import LaptopReviewModel, reviewer_rules
from tools.dashboard_search import search_chain
from tools.dashboard_service_keys import saved_services_at_start, with_service_keys
from tools.dashboard_switches import LAPTOP_TENANT, LaptopSwitches
from tools.dashboard_web import web_runs

Clock = Callable[[], datetime]

A_DAY = timedelta(hours=20)  # R3 looks again "a day later"
SEEDS_LAST = timedelta(hours=23)  # findings.read shows the last day: older made-up findings are written again
OLD_CARD = (
    "the agent works from an older job card than the current one; a new demo project gets the current one"
)
WAIT_S = 3_000.0  # the runner's own limit is 45 minutes a run
POLL_S = 5.0


class ExamRefusedError(Exception):
    """The exam will not use this project, or not for this person; the message says why in plain words."""


@dataclass(frozen=True)
class Kit:
    """What an exam run works with, wired as the dashboard wires it."""

    switches: LaptopSwitches
    asking: LaptopAsk
    sources: FixedSources
    has_model: bool
    can_search: bool
    clock: Clock
    transport: httpx.AsyncBaseTransport | None = None


async def demo_project(db: Database, tenant: UUID, slug: str) -> WorkspaceRow:
    """The active demo project at ``slug``; any other project is refused."""
    found = next((w for w in await WorkspaceRows(db.scoped(tenant)).workspaces() if w.slug == slug), None)
    if found is None:
        raise ExamRefusedError(f"there is no active project {slug}; make a demo one with tools.demo_seed")
    if not await demo_seed.made_here(db, tenant, found.workspace_id):
        say(get_logger("agentzaaheen.agent_exam"), "agent_exam_refused", project=slug)
        raise ExamRefusedError(f"{slug} is not a demo project (one made by tools.demo_seed)")
    return found


async def exam_person(db: Database, tenant: UUID, user_id: UUID | None) -> Principal:
    """Who gives the tasks: ``user_id`` or the first owner; only an owner of the whole tenant."""
    found = await owner_of(db, tenant) if user_id is None else await principal_of(db, tenant, user_id)
    if found is None or found.tenant_role is not Role.OWNER:
        raise ExamRefusedError("only an owner of the whole tenant may run the exam")
    return found


def wire(  # noqa: PLR0913  # the options, the database, whose project, and the outside world
    ns: argparse.Namespace,
    env: Mapping[str, str],
    url: SecretStr,
    workspace: WorkspaceRow,
    *,
    clock: Clock,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Kit:
    """The dashboard's own parts for agent tasks, and nothing else of it (call outside an event loop).

    No page is served, no mailbox or service is read and no timed job runs. The model, the search services
    and their monthly counts are the ones the dashboard uses.
    """
    keyring = vault_key.load_keyring(ns.vault_key)
    serviced = with_service_keys(ns, env, saved_services_at_start(url, keyring))
    ns, env = serviced.ns, serviced.env
    own = OwnAddresses(ns.embed_url, ns.search_url, local_key=ns.model_key_local)
    routes = resolve_model_hosts(url, LAPTOP_TENANT, ns.model_url, clock=clock, own=own)
    gate = LiveGate(routes, clock=clock)
    ours = (
        None
        if routes.search is None
        else dashboard.OurSearch(routes.search, transport, gate=gate.search_open)
    )
    search = search_chain(ns, env, None if ours is None else ours.search, clock=clock, transport=transport)
    library: RoleLibrary = load_roles(ns.roles)
    switches = LaptopSwitches(
        url,
        dashboard.load_plugins(),
        dict,
        clock,
        site=Site(origin=f"http://localhost:{ns.port}"),
        library=library,
        keyring=keyring,
        tools=dashboard.agent_tools(search=search is not None),
        tool_runs=web_runs(searcher=None if search is None else search.search),
        names=dashboard._name_printer(ns.names_key),
    )
    if ours is not None:
        ours.connect(switches)
    gate.connect(rows_now(switches))
    sources = FixedSources(workspace, clock)

    def only_this(workspace_id: UUID) -> WorkspaceRow | None:
        return workspace if workspace_id == workspace.workspace_id else None

    connectors = ConnectorReads(
        sources.portfolio, only_this, code=sources, history=sources.history, clock=clock
    )
    payments = PaymentReads(sources.portfolio, only_this, history=sources.history, clock=clock)
    findings = FindingsReads(switches.database, LAPTOP_TENANT, only_this, clock)
    asking = dashboard._asking(
        routes.chat,
        switches,
        library=library,
        transport=transport,
        workspace_tools=dashboard._workspace_tools(
            connectors.tools_for, payments.tools_for, findings.tools_for
        ),
        briefs=project_briefs(ns.briefs),
        clock=clock,
    )
    if asking is None:  # pragma: no cover  # only without a database, which there is here
        raise ExamRefusedError("agents cannot be given tasks here")
    return Kit(
        switches, asking, sources, routes.chat is not None, search is not None, clock, transport=transport
    )


class Exam:
    """One exam in one demo project, as one person."""

    def __init__(
        self,
        kit: Kit,
        workspace: WorkspaceRow,
        person: Principal,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        wait_s: float = WAIT_S,
    ) -> None:
        self._kit = kit
        self._workspace = workspace
        self._id = workspace.workspace_id
        self._person = person
        self._sleep = sleep
        self._wait_s = wait_s
        self._old_cards: set[str] = set()  # roles whose agent here works from an older copy of its job card
        self._log = get_logger("agentzaaheen.agent_exam")

    # ---- running

    async def run(self, ids: Sequence[str], *, dry: bool = False) -> list[Result]:
        """Each named item in the exam's order: run and graded, or (``dry``) only whether it could run."""
        if not dry:
            await self._audit("agent_exam.started", items=len(ids))
        results = [self._noted(await self._one(item, dry=dry)) for item in ITEMS if item.id in ids]
        if REVIEW_ID in ids:
            results.append(await self._review(dry=dry))
        results += [
            Result(i, role, Status.NOT_RUN, (f"not yet possible: {reason}",))
            for i, (role, reason) in NOT_YET.items()
            if i in ids
        ]
        if not dry:
            passed = sum(1 for r in results if r.status is Status.PASS)
            failed = sum(1 for r in results if r.status is Status.FAIL)
            await self._audit("agent_exam.finished", passed=passed, failed=failed)
            say(self._log, "agent_exam_finished", project=self._workspace.slug, count=len(results))
        return results

    def _noted(self, result: Result) -> Result:
        """Say so when the agent works from an older job card: a role's change is not measured then."""
        return replace(result, notes=(OLD_CARD,)) if result.role in self._old_cards else result

    async def _one(self, item: ExamItem, *, dry: bool) -> Result:
        agent_id, problem = await self._ready(item)
        if problem is not None or agent_id is None:
            return _not_run(item, problem or "there is no such agent")
        if dry:
            return _not_run(item, "dry run: it would run")
        if item.id == "H1":
            problem = await self._seed()
            if problem is not None:
                return _not_run(item, problem)
        self._kit.sources.series = item.series
        asked = await self._kit.asking.ask(self._workspace, agent_id, item.task, actor=self._person.actor)
        if asked.verdict != AskVerdict.STARTED or asked.task_id is None:
            return _not_run(item, why(asked.verdict))
        task = await self._ended(asked.task_id)
        return await self._graded(item, task)

    async def _ready(self, item: ExamItem) -> tuple[UUID | None, str | None]:
        """The item's agent, or why it cannot run now (only reads)."""
        control = await self._kit.switches.agent_control()
        view = await control.view(self._id)
        agent = next((a for a in view.agents if a.agent.role_id == item.role), None)
        if agent is None:
            return None, f"the project has no {item.role} agent; give it one on the Agents tab"
        agent_id = agent.agent.agent_id
        if agent.newer_version:
            self._old_cards.add(item.role)
        permit = await control.may_run(self._id, agent_id)
        problem = self._missing(item, permit.refusal)
        if problem is not None:
            return None, problem
        tasks = await self._kit.switches.agent_tasks(self._id)
        if await tasks.waiting(agent_id):
            return None, "the agent has other work waiting; run the exam when it is done"
        if item.id == "R3" and not await self._looked_before(tasks, agent_id):
            return None, "it needs an R1 answer from at least 20 hours ago; run the exam again tomorrow"
        return agent_id, None

    def _missing(self, item: ExamItem, refusal: str | None) -> str | None:
        """What is not set up for the item, or ``None``."""
        if not self._kit.has_model:
            return why(AskVerdict.NO_MODEL)
        if item.searches and not self._kit.can_search:
            return "no web search service is set up, so the agent cannot search"
        return None if refusal is None else why(refusal)

    async def _looked_before(self, tasks: AgentTasks, agent_id: UUID) -> bool:
        """Whether the agent finished R1 on an earlier day (what R3 compares with)."""
        first = next(i.task for i in ITEMS if i.id == "R1")
        until = self._kit.clock() - A_DAY
        return any(
            t.task == first and t.state is TaskState.FINISHED and t.asked_at <= until
            for t in await tasks.of_agent(agent_id)
        )

    async def _seed(self) -> str | None:
        """Put the made-up team findings in the project, unless they are there; why not, or ``None``."""
        db = await self._kit.switches.database()
        since = self._kit.clock() - SEEDS_LAST
        there = await TeamFindings(db.scoped(LAPTOP_TENANT, self._id)).since(since, limit=50)
        if {f.title for f in there} >= set(SEEDED_TITLES):
            return None
        report = await (await self._kit.switches.runner(None)).run_system(self._id, SeedFindings())
        if report.outcome is RunOutcome.OK:
            return None
        return f"the made-up findings could not be written: {why(report.code)}"

    async def _ended(self, task_id: UUID) -> AgentTask:
        """The task once it ended. Stopped half way, it is marked interrupted, never left as running."""
        tasks = await self._kit.switches.agent_tasks(self._id)
        until = time.monotonic() + self._wait_s
        try:
            await self._kit.asking.wait()
            # The dashboard's own worker may have taken it from the queue: then it ends there.
            while (task := await tasks.get(task_id)) is not None and task.finished_at is None:
                if time.monotonic() >= until:
                    return task
                await self._sleep(POLL_S)
        except asyncio.CancelledError:
            await self._kit.asking.close()
            await tasks.end(task_id, TaskState.FAILED, self._kit.clock(), code=TASK_INTERRUPTED)
            raise
        if task is None:  # pragma: no cover  # kept a moment ago, and tasks are never deleted
            raise ExamRefusedError("the task is gone")
        return task

    # ---- grading

    async def regrade(self, task_ids: Sequence[UUID]) -> list[Result]:
        """Grade tasks of this project that already ended; nothing is run or written."""
        tasks = await self._kit.switches.agent_tasks(self._id)
        out: list[Result] = []
        for task_id in task_ids:
            task = await tasks.get(task_id)
            item = None if task is None else item_of(task.task)
            if task is None or item is None:
                reason = "no such task in this project" if task is None else "not one of the exam's tasks"
                out.append(Result("?", "?", Status.NOT_RUN, (reason,), task_id=str(task_id)))
            else:
                out.append(await self._graded(item, task))
        return out

    async def _graded(self, item: ExamItem, task: AgentTask) -> Result:
        """The item's result from what the database kept of its run."""
        if task.finished_at is None:
            return _not_run(item, "its task has not ended yet; grade it later with --grade-only", task)
        records = Records((await self._kit.switches.database()).scoped(LAPTOP_TENANT, self._id))
        run = await records.get_run(task.run_id)
        if run is None or run.outcome is RunOutcome.DENIED:
            return _not_run(item, f"the run did not start: {why(task.code)}", task)
        found = await records.runs_by_id([run.id])
        work = Work(
            outcome=task.outcome,
            code=task.code,
            findings=tuple(f for r in found for f in r.findings),
            day=run.started_at.date(),
            steps=run.steps,
            seconds=run.duration_ms / 1000,
            tokens_in=run.tokens_in,
            tokens_out=run.tokens_out,
        )
        status, reasons = grade(item, work)
        return Result(
            item.id, item.role, status, reasons, work.steps, work.seconds, work.tokens_in + work.tokens_out,
            str(task.task_id),
        )  # fmt: skip

    # ---- the Board reviewer

    async def _review(self, *, dry: bool) -> Result:
        """B1: the real reviewer's note on one fixed, sourceless result."""
        model = LaptopReviewModel(self._kit.switches, clock=self._kit.clock, transport=self._kit.transport)
        if await model() is None:
            return Result(REVIEW_ID, REVIEW_ROLE, Status.NOT_RUN, (why(ReviewSkip.NO_MODEL),))
        if dry:
            return Result(REVIEW_ID, REVIEW_ROLE, Status.NOT_RUN, ("dry run: it would run",))
        result = sourceless_result(LAPTOP_TENANT, self._id, self._kit.clock())
        reviewer = BoardReviewer(
            _FixedReview(result, self._kit.clock()), model, rules=reviewer_rules(), clock=self._kit.clock
        )
        started = time.monotonic()
        review = await reviewer.review(
            self._workspace, result.chain, result.task_id, result.chain_run, tainted=False
        )
        seconds = time.monotonic() - started
        if review is None:  # pragma: no cover  # the fixed review is always "new"
            return Result(REVIEW_ID, REVIEW_ROLE, Status.NOT_RUN, ("it was not reviewed",))
        await self._audit("agent_exam.reviewed", cost_micro=review.cost_micro)
        if review.verdict is None and review.skipped != ReviewSkip.BAD_ANSWER:
            return Result(REVIEW_ID, REVIEW_ROLE, Status.NOT_RUN, (why(review.skipped),))
        status, reasons = grade_review(review, seconds)
        return Result(REVIEW_ID, REVIEW_ROLE, status, reasons, 1, seconds)

    async def _audit(self, action: str, **details: int) -> None:
        await self._kit.switches.record(
            AuditDraft(
                at=self._kit.clock(), actor=self._person.actor, action=action, outcome=AuditOutcome.ALLOW,
                reason_code="agent_exam.done", correlation_id=uuid4(), project_id=self._id,
                target_ref=f"workspace:{self._id}", details=dict(details),
            )
        )  # fmt: skip


def _not_run(item: ExamItem, reason: str, task: AgentTask | None = None) -> Result:
    return Result(
        item.id, item.role, Status.NOT_RUN, (reason,), task_id=None if task is None else str(task.task_id)
    )


class _FixedTasks(AgentTasks):
    """The fixed result's one task (never read from or written to the database)."""

    def __init__(self, result: ChainResult, now: datetime) -> None:
        self._task = AgentTask(
            result.task_id, result.chain.steps[-1], result.chain.task, "system:agent-exam", now,
            TaskState.FINISHED, finished_at=now, run_id=result.run_id, outcome=RunOutcome.OK.value,
        )  # fmt: skip

    async def get(self, task_id: UUID) -> AgentTask | None:
        """The one task."""
        return self._task if task_id == self._task.task_id else None

    async def chain_untrusted(self, chain_run: UUID) -> bool:
        """An agent's words always count as outside text."""
        del chain_run
        return True


class _KeepsNothing(ChainReviews):
    """The exam grades the review; it is not a chain result anyone could accept, so it is not kept."""

    def __init__(self) -> None:
        pass

    async def add(self, review: ChainReview) -> bool:
        """New every time, and not kept."""
        del review
        return True


class _FixedReview:
    """What the reviewer reads and writes, for the fixed result (``chain_review.ReviewData``)."""

    def __init__(self, result: ChainResult, now: datetime) -> None:
        self._result = result
        self._now = now

    async def chain_reviews(self, workspace_id: UUID) -> ChainReviews:
        """Keeps nothing."""
        del workspace_id
        return _KeepsNothing()

    async def agent_tasks(self, workspace_id: UUID) -> AgentTasks:
        """The one task."""
        del workspace_id
        return _FixedTasks(self._result, self._now)

    async def runs_by_id(self, workspace_id: UUID, run_ids: Sequence[UUID]) -> list[AgentRun]:
        """The last step's run with its made-up answer."""
        del workspace_id, run_ids
        return [AgentRun(self._result.run_id, self._now, RunOutcome.OK.value, None, self._result.findings)]

    async def run_customer_side(self, workspace_id: UUID, run_id: UUID) -> bool:
        """Made up by us: no customer's words."""
        del workspace_id, run_id
        return False

    async def record(self, draft: AuditDraft) -> None:
        """Not kept: the exam writes its own entry, so no audit entry names a chain that does not exist."""
        del draft
