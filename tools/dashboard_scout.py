"""The scout on this laptop: reads a workspace's repository, asks the model, checks the answer, saves it.

Split from ``tools.dashboard`` (F17 slice 5b-2). ``LaptopScout.ask`` starts a
run (the database allows one per workspace) and returns at once; the work
runs in the background, **through the runner** as a built-in job (F11 slice 2):
stop switches, a start written down first, a time budget, and one run record
the morning briefing reads. Inside it:

1. **reading**: the repository bundle (slice 5a's reader) and what the
   project is built with (slice 5b-1), from GitHub, read-only, with the
   workspace's own GitHub key (``GitHubKeys``, G27): its GitHub connection in
   the vault and the repository it was made for, else the key given at start
   with the repository saved for it. The key is looked up again when reading
   starts, never kept while the run waits its turn;
2. **thinking**: the model's answer, through the runner's checked model: code
   checks it (``core.llm_gateway.scout``); a refused answer goes back with the
   reason, at most twice; then the run "needs a look". An answer with claims
   that have no source, or that go against what code found, goes back once
   (:class:`ScoutShape`); what is still wrong after that is left out;
3. the checked advice is saved.

Runs take turns (one model answer at a time on a CPU). A failure at any stage
is saved with its reason code and logged in plain English; nothing is guessed.
Stopping the dashboard cancels a run half way; the next ask closes it as
interrupted.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from datetime import datetime
from typing import Final
from uuid import UUID

import httpx

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.profile import NotConnectedError
from agentzaaheen.core.api.scout import Asked
from agentzaaheen.core.llm_gateway import ChatModel
from agentzaaheen.core.llm_gateway.scout import (
    INSTRUCTIONS_VERSION,
    REFUSAL_TELLS,
    SCOUT_TEMPERATURE,
    SCOUT_TOKENS,
    ReadAnswer,
    RoleBrief,
    ScoutError,
    ScoutReport,
    answer_schema,
    read_answer,
    scout_messages,
)
from agentzaaheen.core.policy import (
    Budget,
    Channel,
    Operation,
    Principal,
    ScoutControl,
    ScoutVerdict,
    authorize,
)
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.runner import (
    MAX_RETRIES,
    AgentFailedError,
    AgentResult,
    CheckedModel,
    RunCode,
    Runner,
    RunTicket,
    ShapeRefusal,
)
from agentzaaheen.core.sdk import RepoBundle, RepoProfile, RunOutcome, SourceError, get_logger, say
from agentzaaheen.core.store import ScoutRun, StoreError, WorkspaceRow
from agentzaaheen.plugins.connectors.github import GitHubFiles
from tools.dashboard_adding import with_github
from tools.dashboard_github_keys import GitHubKeys
from tools.dashboard_profile import LaptopProfiles, Repos

CRASHED = "scout.crashed"
# GitHub is not connected for the workspace: no connection in the vault and no key given at start.
NOT_CONNECTED: Final = "scout.github_not_connected"
# The workspace's GitHub connection now reads another repository than the one the run was started for.
REPO_CHANGED: Final = "scout.repo_changed"
# An answer sent back once for its claims. It never ends a run; the log says why there was a second try
FAULTY_CLAIMS: Final = "scout.faulty_claims"
# Reading and up to three answers on a server's CPU: the first takes 10 to 15 minutes, a retry less, as the
# model still holds the prompt (F11: retries).
SCOUT_BUDGET = Budget(steps=1 + MAX_RETRIES, tokens=(1 + MAX_RETRIES) * SCOUT_TOKENS, seconds=2700)


class LaptopScout:
    """The scout's backend: starts runs and does their work in the background, one at a time."""

    def __init__(  # noqa: PLR0913  # the rules, the runner, each repo, GitHub, the model, the roles, more facts
        self,
        *,
        control: Callable[[], Awaitable[ScoutControl]],
        runner: Callable[[], Awaitable[Runner]],
        repos: Repos,
        keys: GitHubKeys,
        model: ChatModel | None,
        model_id: str,
        library: RoleLibrary,
        clock: Callable[[], datetime],
        profiles: LaptopProfiles | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._control = control
        self._runner = runner
        self._clock = clock
        self._repos = repos
        self._keys = keys
        self._model = model
        self._model_id = model_id
        self._roles = tuple(RoleBrief(p.id, p.title, p.mission) for p in library.offered)
        self._profiles = profiles
        self._transport = transport
        self._turns = asyncio.Lock()  # one model answer at a time
        self._running: set[asyncio.Task[None]] = set()
        # The run the model is thinking about and its door, which counts the tries (one at a time).
        self._thinking: tuple[UUID, CheckedModel] | None = None
        self._log = get_logger("agentzaaheen.scout")

    @property
    def connected(self) -> bool:
        """True if the scout can run: GitHub can be read, a model and at least one role.

        GitHub can be read with a key given at start, or with a vault to connect it in; whether it is
        connected for one workspace is said when that workspace asks.
        """
        return self._keys.possible and self._model is not None and bool(self._roles)

    async def ask(self, workspace: WorkspaceRow) -> Asked:
        """Start a run in the background; say whether it started.

        The workspace's GitHub key is looked up only for someone who may ask the scout; anyone else is
        refused by the scout's rules (which audit the refusal) with nothing opened from the vault.
        """
        principal = acting()
        saved = (await self._repos()).get(workspace.slug)
        control = await self._control()
        if not self._may_ask(principal):
            refused, _ = await control.start(
                workspace,
                repo=saved or "",
                model=self._model_id,
                principal=principal,
                channel=Channel.DASHBOARD,
            )
            return _ASKED[refused]
        read = await self._keys.for_workspace(workspace, saved, use="scout")
        if read is None:
            return NOT_CONNECTED
        repo = read.repo
        if repo is None:
            return "scout.no_repo"
        verdict, run_id = await control.start(
            workspace, repo=repo, model=self._model_id, principal=principal, channel=Channel.DASHBOARD
        )
        if verdict is ScoutVerdict.STARTED and run_id is not None:
            task = asyncio.create_task(self._work(control, workspace, run_id, repo))
            self._running.add(task)
            task.add_done_callback(self._running.discard)
        return _ASKED[verdict]

    async def latest(self, workspace: WorkspaceRow) -> ScoutRun | None:
        """The workspace's newest run."""
        return await (await self._control()).latest(workspace)

    def attempt(self, run_id: UUID) -> int | None:
        """Which try the model is on in that run; ``None`` when it is not thinking about it."""
        if self._thinking is None or self._thinking[0] != run_id:
            return None
        return max(1, self._thinking[1].attempts)

    @contextlib.contextmanager
    def thinking(self, run_id: UUID, model: CheckedModel) -> Iterator[None]:
        """While the model thinks about one run, so the page can say which try it is on."""
        self._thinking = (run_id, model)
        try:
            yield
        finally:
            self._thinking = None

    async def wait(self) -> None:
        """Wait for every run started so far (tests, and a calm shutdown)."""
        await asyncio.gather(*self._running, return_exceptions=True)

    async def close(self) -> None:
        """Stop runs half way (the dashboard is stopping); one with a usable answer is saved with it.

        The next ask closes the others as interrupted.
        """
        for task in list(self._running):
            task.cancel()
        await self.wait()

    async def _work(self, control: ScoutControl, workspace: WorkspaceRow, run_id: UUID, repo: str) -> None:
        started = time.monotonic()
        work = _ScoutWork(self, control, workspace, run_id, repo)
        try:
            async with self._turns:
                runner = await self._runner()
                report = await runner.run_system(workspace.workspace_id, work, run_id=run_id)
        except asyncio.CancelledError:  # the dashboard stops: a usable answer is saved first
            await self._saved(control, workspace, run_id, work)
            raise
        except StoreError as exc:  # the runner's own reads (stop switches) could not be made
            await self._failed(control, workspace, run_id, work.stage, exc.code.value)
            return
        except Exception:  # noqa: BLE001  # anything else still closes the run, with a code, never a trace
            await self._failed(control, workspace, run_id, work.stage, CRASHED)
            return
        if report.outcome is RunOutcome.OK:
            say(
                self._log,
                "scout_finished",
                workspace=workspace.slug,
                duration_ms=round((time.monotonic() - started) * 1000),
                entries=work.entries,
            )
            return
        if await self._saved(control, workspace, run_id, work):  # its time ended while it was asked again
            return
        # Needs a look keeps the last refusal's code, so the screen says what was wrong with the answer.
        code = report.detail or report.code or CRASHED
        await self._failed(
            control, workspace, run_id, work.stage, CRASHED if code == RunCode.CRASHED else code
        )

    @property
    def roles(self) -> tuple[RoleBrief, ...]:
        """The role library as the scout is told it."""
        return self._roles

    def _may_ask(self, principal: Principal) -> bool:
        """The scout's own rule (``ScoutControl.start`` asks it again, and audits a refusal)."""
        now = self._clock()
        return authorize(
            principal.role, Operation.ASK_SCOUT, Channel.DASHBOARD, step_up_at=None, now=now
        ).allowed

    async def bundle(self, workspace: WorkspaceRow, repo: str) -> RepoBundle:
        """The repository's paths and the files the reader picked (GitHub, read-only).

        Read with ``workspace``'s own key, looked up now (never another workspace's). Raises
        ``AgentFailedError`` if GitHub is no longer connected for it, or now reads another repository.
        """
        saved = (await self._repos()).get(workspace.slug)
        read = await self._keys.for_workspace(workspace, saved, use="scout")
        if read is None:
            raise AgentFailedError(NOT_CONNECTED)
        if read.repo is None or read.repo.lower() != repo.lower():
            raise AgentFailedError(REPO_CHANGED)
        return await with_github(
            read.key, self._transport, lambda http: GitHubFiles(http, repo).bundle(now=self._clock())
        )

    async def _profile(self, workspace: WorkspaceRow) -> RepoProfile | None:
        """What the project is built with, as extra facts; the scout still runs without them."""
        if self._profiles is None:
            return None
        try:
            checked = await self._profiles.profile(workspace)
        except (SourceError, NotConnectedError):
            return None
        return None if checked is None else checked.profile

    async def _saved(
        self, control: ScoutControl, workspace: WorkspaceRow, run_id: UUID, work: _ScoutWork
    ) -> bool:
        """Save the best answer of a run that did not end by itself; whether there was one to save."""
        report = work.shape.best() if work.shape is not None else None
        if report is None:
            return False
        try:
            saved = await control.finish(workspace, run_id, report.model_dump(mode="json"))
        except StoreError:
            return False
        if saved:
            say(self._log, "scout_kept_first_answer", workspace=workspace.slug)
        return saved

    async def _failed(
        self, control: ScoutControl, workspace: WorkspaceRow, run_id: UUID, stage: str, code: str
    ) -> None:
        say(self._log, "scout_failed", workspace=workspace.slug, stage=stage, code=code)
        with contextlib.suppress(
            StoreError
        ):  # the database is down too: the next ask closes it as interrupted
            await control.fail(workspace, run_id, code)


_ASKED: dict[ScoutVerdict, Asked] = {
    ScoutVerdict.STARTED: "scout.started",
    ScoutVerdict.BUSY: "scout.busy",
    ScoutVerdict.NOT_ALLOWED: "scout.not_allowed",
}


class ScoutShape:
    """The scout's answer shape for one run: the checked report, or a refusal the model is told about.

    An answer with faulty claims is sent back once, with each fault named. It is kept: when the next
    answer is unusable, the first one stands, without its faulty claims; of two usable ones the better is
    filled in from the other (:meth:`best`). So asking again never makes a run worse: also not when its
    time ends or the dashboard stops meanwhile (``LaptopScout`` then saves the best answer). ``read``
    holds every usable answer, for the repeatability check (``tools.scout_repeat``).
    """

    def __init__(self, bundle: RepoBundle, profile: RepoProfile | None, roles: tuple[RoleBrief, ...]) -> None:
        self._bundle = bundle
        self._profile = profile
        self.roles = roles
        self._tries = 0
        self.read: list[ReadAnswer] = []

    @property
    def schema(self) -> Mapping[str, object]:
        """The answer's JSON Schema, for a model server that can be held to it."""
        return answer_schema(self.roles, self._bundle.paths, self._profile)

    def check(self, answer: str) -> ScoutReport:
        """The report, checked by code; a :class:`ShapeRefusal` that says what to correct."""
        self._tries += 1
        try:
            found = read_answer(answer, self._bundle, self._profile, self.roles)
        except ScoutError as exc:
            if (kept := self.best()) is not None:
                return kept
            raise ShapeRefusal(exc.code, REFUSAL_TELLS.get(exc.code, "it did not pass the checks.")) from None
        self.read.append(found)
        if found.tell is not None and len(self.read) == 1 and self._tries <= MAX_RETRIES:
            raise ShapeRefusal(FAULTY_CLAIMS, found.tell)
        return self.best() or found.report

    def best(self) -> ScoutReport | None:
        """The answer that says most of the project, the newest of equals; ``None`` if none was usable.

        What it lacks and the other answer found is filled in: every claim of both was checked.
        """
        if not self.read:
            return None
        chosen = max(reversed(self.read), key=lambda r: r.worth)
        return chosen.with_help_of(next((r for r in self.read if r is not chosen), chosen))


async def ask_scout(
    model: CheckedModel, bundle: RepoBundle, profile: RepoProfile | None, shape: ScoutShape
) -> ScoutReport:
    """The model's checked advice on one repository: the same call for a real run and for a dry one."""
    try:
        return await model.answer(
            scout_messages(bundle, profile, shape.roles),
            shape,
            max_tokens=SCOUT_TOKENS,
            temperature=SCOUT_TEMPERATURE,
        )
    except SourceError:
        if (kept := shape.best()) is not None:  # the model went away while it was asked again
            return kept
        raise


class _ScoutWork:
    """One scout run as the runner sees it: a built-in, read-only job with no tools."""

    role_id = "scout"
    tools: frozenset[str] = frozenset()
    budget = SCOUT_BUDGET
    version = INSTRUCTIONS_VERSION

    def __init__(  # the scout, its rules, where, which run, which repository
        self, scout: LaptopScout, control: ScoutControl, workspace: WorkspaceRow, run_id: UUID, repo: str
    ) -> None:
        self._scout = scout
        self._control = control
        self._workspace = workspace
        self._run_id = run_id
        self._repo = repo
        self.stage = "reading"
        self.entries = 0
        self.shape: ScoutShape | None = None  # once the model is asked: it holds every usable answer

    async def run(self, ticket: RunTicket) -> AgentResult:
        """Read, think (answers checked by the runner), save the checked advice."""
        if ticket.model is None:
            raise AgentFailedError("scout.not_connected")
        try:
            bundle = await self._scout.bundle(self._workspace, self._repo)
            profile = await self._scout._profile(self._workspace)  # the scout's own helper
            self.stage = "thinking"
            await self._control.stage(self._workspace, self._run_id, "thinking", branch=bundle.branch)
            roles = self._scout.roles
            self.shape = ScoutShape(bundle, profile, roles)
            with self._scout.thinking(self._run_id, ticket.model):
                report = await ask_scout(ticket.model, bundle, profile, self.shape)
            self.stage = "checking"
            await self._control.stage(self._workspace, self._run_id, "checking")
            await self._control.finish(self._workspace, self._run_id, report.model_dump(mode="json"))
        except (SourceError, StoreError) as exc:
            raise AgentFailedError(exc.code.value) from None
        self.entries = len(report.roles)
        return AgentResult(delivered=True)
