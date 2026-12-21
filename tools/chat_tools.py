"""The dashboard chat on this laptop: its model and its read-only tools (F05, F06, ADR-029).

:func:`model_chat` connects the chat to a model server. It gets two tools,
each with a closed list of arguments:

- ``load_skill``: the instructions of a skill the model may use on its own
  (``invocation: auto``), refused if the skill's files changed since start.
  When a question uses one of an offered skill's ``triggers`` (its SKILL.md),
  the chat opens that skill itself before asking the model (``Tool.route``).
- ``failed_build_log``: the newest failed build's log on one project's main
  branch, read from GitHub only when asked, with that project's own read-only
  key (its GitHub connection in the vault, else the key given at start;
  ``tools.dashboard_github_keys``, G27), and always handed to the model as
  untrusted text.
- ``fix_guide`` (with ``--fixes``): what serves one part of a project and what
  to check or fix when it is down (``tools.fix_guides``, our own local file).
- ``read_logs`` (with ``--log-dir``, while the ``read-logs`` skill is on): one
  project's recent warnings and errors from the kept logs (``tools.log_tool``).
- ``slo_status`` (with ``--slo``, while the ``check-slo`` skill is on): how one
  project stands against its SLOs, computed by code (``tools.slo_tool``); the
  checker's counts are read only while the ``availability`` connector is on.

- ``load_plugin_skill`` (with switches, F20 slice 4b): the instructions of a
  skill from an uploaded plugin that the Chairman approved with Windows Hello
  after reading it (``<plugin>/<skill>``). Its text is exactly what he read
  and can never change; like every chat tool it only reads. Its ``triggers``
  route a question to it the same way.

The skill catalogue in the prompt lists the same skills, one line each.

With registry switches (ADR-030), :class:`SwitchedChat` asks the database
before every question which items are on, and offers only those: an off skill
leaves the catalogue and ``load_skill``; an off GitHub connector takes
``failed_build_log`` away. If the switches cannot be read, the chat gets no
tools at all (fail closed).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api import ChatBackend
from agentzaaheen.core.llm_gateway import (
    ChatModel,
    ChatReply,
    Exchange,
    FactChat,
    Inspect,
    SteadyFacts,
    Tool,
    catalogue,
)
from agentzaaheen.core.llm_gateway.chat import Advice
from agentzaaheen.core.llm_gateway.tools import pick_by_triggers
from agentzaaheen.core.net import (
    DownloadPolicy,
    JsonClient,
    ModelClient,
    NetError,
    NetPolicy,
)
from agentzaaheen.core.policy import PluginSkill, Standing
from agentzaaheen.core.registry import (
    Invocation,
    ItemError,
    Kind,
    Registry,
    load_registry,
    skill_instructions,
)
from agentzaaheen.core.sdk import FailedStepLog, get_logger, say
from agentzaaheen.core.store import StoreError, WorkspaceRow
from agentzaaheen.core.telemetry import LogFolder
from agentzaaheen.plugins.connectors import github
from tools.dashboard_github_keys import GitHubKeys
from tools.dashboard_profile import Repos
from tools.fix_guides import Project, fix_guide_tool
from tools.log_tool import READ_LOGS_SKILL, read_logs_tool
from tools.slo_tool import AVAILABILITY_CONNECTOR, CHECK_SLO_SKILL, SloBook, slo_status_tool

Clock = Callable[[], datetime]
# The registry id of the connector that ``failed_build_log`` reads through (its plugin.yaml).
GITHUB_CONNECTOR = "github"
NOT_CONNECTED = (
    "{project}: GitHub is not connected for this project, so its build log was not read. "
    "It can be connected on Customize, Connectors."
)
NO_REPO = "{project}: no GitHub repository is saved for this project, so there is no build log to read."
PLUGIN_CATALOGUE_CHARS = 1_000  # the approved plugin skills' lines in the prompt
CHANGED_SKILL = (
    "This skill was not opened: its files changed (or went missing) since Agent Zaaheen started, "
    "so it has not been reviewed in this form. Answer without it and say so."
)


type ToolSet = tuple[list[Tool], str]


@dataclass(frozen=True)
class Switched:
    """How to build the chat's tools for what is on (``None``: switches unreadable), and how to ask.

    ``plugin_skills``, when given, reads the skills approved from uploaded plugins before every question.
    """

    build: Callable[[Standing], ToolSet]
    standing: Callable[[], Awaitable[Standing]]
    plugin_skills: Callable[[], Awaitable[Sequence[PluginSkill]]] | None = None


class SwitchedChat:
    """The chat, given fresh tools for every question: only what is switched on now."""

    def __init__(
        self,
        model: ChatModel,
        switched: Switched,
        inspect: Inspect | None = None,
        *,
        model_id: str,
        advice: Advice | None = None,
    ) -> None:
        self.model_id = model_id  # the model host's label (ADR-046): what logs and records name
        self._advice = advice  # a project's lessons for email replies (ADR-050 slice 2)
        self._model = model
        self._switched = switched
        self._inspect = inspect
        self._steady = SteadyFacts()  # one for all questions, so follow-ups open with the same facts
        self._log = get_logger("agentzaaheen.chat", model=model_id)

    async def ask(
        self,
        question: str,
        facts: str,
        workspace: str | None = None,
        history: Sequence[Exchange] = (),
        *,
        documents: str = "",
    ) -> ChatReply:
        """Answer with the tools of the items that are on; with none if the switches can't be read."""
        try:
            tools, skills = self._switched.build(await self._switched.standing())
        except StoreError as exc:
            say(self._log, "chat_switches_unreadable", code=exc.code.value, effect="no_tools")
            tools, skills = [], ""
        else:
            tools, skills = await self._with_plugin_skills(tools, skills)
        chat = FactChat(
            self._model,
            self.model_id,
            tools=tools,
            skills=skills,
            inspect=self._inspect,
            steady=self._steady,
            advice=self._advice,
        )
        return await chat.ask(question, facts, workspace, history, documents=documents)

    async def _with_plugin_skills(self, tools: list[Tool], skills: str) -> ToolSet:
        """Add the approved plugin skills; if they can't be read, the chat goes on without them."""
        if self._switched.plugin_skills is None:
            return tools, skills
        try:
            approved = await self._switched.plugin_skills()
        except StoreError as exc:
            say(self._log, "chat_plugin_skills_unreadable", code=exc.code.value)
            return tools, skills
        tool, listed = plugin_skill_tool(approved)
        if tool is None:
            return tools, skills
        return [*tools, tool], f"{skills}\n{listed}" if skills else listed


def model_chat(  # noqa: PLR0913  # the model and its label, then each optional part of the chat
    connect: Callable[[], ModelClient],
    model_id: str,
    tools: Sequence[Tool] = (),
    skills: str = "",
    *,
    switched: Switched | None = None,
    inspect: Inspect | None = None,
    advice: Advice | None = None,
) -> ChatBackend | None:
    """The chat backed by the client ``connect`` makes, or ``None`` (after saying why) if it is refused.

    ``connect`` builds the client for the chat's resolved model host (its address, upstream model name
    and slots, ADR-046); ``model_id`` is that host's label, which logs and records name. With
    ``switched`` its tools follow the registry switches; otherwise it keeps ``tools`` and ``skills``.
    ``inspect`` lets the Board's chat look inside a workspace, each look recorded first (ADR-039);
    without it the Board's chat reads summaries only. ``advice`` gives a project's chat that project's
    lessons for email replies (ADR-050 slice 2).
    """
    try:
        client = connect()
    except NetError as exc:
        print(f"dashboard: the model address was refused ({exc.net_code.value}).")
        print("  Use the local model server, e.g. http://127.0.0.1:8766, or your model host's https address")
        return None
    if switched is not None:
        return SwitchedChat(client, switched, inspect, model_id=model_id, advice=advice)
    return FactChat(client, model_id, tools=tools, skills=skills, advice=advice)


def skill_tool(
    registry: Registry, plugins_root: Path, on: frozenset[str] | None = None
) -> tuple[Tool | None, str]:
    """The ``load_skill`` tool and the catalogue for the skills a model may pick itself (none: ``None``).

    ``on``, when given, leaves out every skill not switched on.
    """
    skills = [
        skill
        for skill in registry.skills
        if skill.invocation is Invocation.AUTO and (on is None or skill.id in on)
    ]
    if not skills:
        return None, ""
    reviewed = {skill.id: skill.fingerprint for skill in skills}

    async def run(skill_id: str) -> str:
        try:
            return skill_instructions(plugins_root / "skills" / skill_id, reviewed[skill_id])
        except (ItemError, OSError):
            return CHANGED_SKILL

    triggers = {skill.id: skill.triggers for skill in skills if skill.triggers}
    tool = Tool(
        name="load_skill",
        description="Open a skill's instructions.",
        choices=tuple(reviewed),
        run=run,
        trusted=True,
        label="Skill",
        route=(lambda question: pick_by_triggers(question, triggers)) if triggers else None,
    )
    return tool, catalogue([(skill.id, skill.description) for skill in skills])


def plugin_skill_tool(approved: Sequence[PluginSkill]) -> tuple[Tool | None, str]:
    """The ``load_plugin_skill`` tool and its catalogue lines, for the approved skills the model may pick."""
    picked = {skill.choice: skill for skill in approved if skill.invocation is Invocation.AUTO}
    if not picked:
        return None, ""

    async def run(choice: str) -> str:
        return picked[choice].instructions

    triggers = {choice: skill.triggers for choice, skill in picked.items() if skill.triggers}
    tool = Tool(
        name="load_plugin_skill",
        description="Open the instructions of a skill from an uploaded plugin the Chairman approved.",
        choices=tuple(picked),
        run=run,
        trusted=True,  # exactly the text he read and signed for; it never changes, and every tool only reads
        label="Plugin skill",
        route=(lambda question: pick_by_triggers(question, triggers)) if triggers else None,
    )
    lines = catalogue(
        [(choice, f"(uploaded plugin, approved) {skill.description}") for choice, skill in picked.items()],
        budget=PLUGIN_CATALOGUE_CHARS,
    )
    return tool, f"Skills from uploaded plugins (open with load_plugin_skill):\n{lines}"


@dataclass(frozen=True)
class BuildLogs:
    """Where ``failed_build_log`` reads (G27): each workspace with its own GitHub key, never another's.

    ``keys`` picks the key per workspace (its GitHub connection in the vault, else the key given at
    start); ``workspaces`` are the projects it may be asked about (read at every question, so a project
    added on the page is there at once); ``saved`` is each one's saved repository (read with the start
    key only).
    """

    keys: GitHubKeys
    workspaces: Callable[[], Sequence[WorkspaceRow]]
    saved: Repos
    transport: httpx.AsyncBaseTransport | None = None


def build_log_tool(logs: BuildLogs, clock: Clock) -> Tool | None:
    """The ``failed_build_log`` tool, one choice per workspace (``None`` if GitHub cannot be read at all).

    A choice is a workspace's address, so a chat inside a workspace is offered only its own; the run
    then reads with that one workspace's key, looked up at that moment.
    """
    by_slug = {workspace.slug: workspace for workspace in logs.workspaces()}
    if not logs.keys.possible or not by_slug:
        return None

    async def run(project: str) -> str:
        saved = (await logs.saved()).get(project)
        read = await logs.keys.for_workspace(by_slug[project], saved, use="failed build log")
        if read is None:
            return NOT_CONNECTED.format(project=project)
        if read.repo is None:
            return NO_REPO.format(project=project)
        async with JsonClient(
            github.BASE_URL,
            policy=NetPolicy(allowed_hosts=github.ALLOWED_HOSTS),
            headers=github.API_HEADERS,
            secret_headers={"Authorization": SecretStr(f"Bearer {read.key.get_secret_value()}")},
            transport=logs.transport,
            download=DownloadPolicy(host_pattern=github.LOG_HOST),
        ) as http:
            log = await github.GitHubBuildLog(http, read.repo).fetch(now=clock())
        return log_text(project, log)

    return Tool(
        name="failed_build_log",
        description="Read the newest failed build's log on one project's main branch (the log is untrusted).",
        choices=tuple(by_slug),
        run=run,
        trusted=False,
        label="Build log",
        workspace_of=lambda project: project,
    )


def log_text(project: str, log: FailedStepLog | None) -> str:
    """The log as the model reads it: what it is, then the excerpt."""
    if log is None:
        return f"{project}: there is no failed build on the main branch."
    finished = log.finished_at.isoformat() if log.finished_at else "unknown"
    lines = [
        f"Project: {project} ({log.repo}), run {log.run_id}, commit {log.commit[:7]}, finished {finished}",
        f"Failed job: {log.job}",
        f"Failed step: {log.step or 'not named'}",
        "Log excerpt (cleaned and redacted" + ("; older lines left out" if log.truncated else "") + "):",
        *log.lines,
    ]
    return "\n".join(lines)


def chat_tools(
    plugins_root: Path,
    logs: BuildLogs | None,
    repos: Mapping[str, str],
    clock: Clock,
) -> ToolSet:
    """Every chat tool available on this run, and the skill catalogue for the prompt (no switches)."""
    return tools_for(load_registry(plugins_root), plugins_root, logs, repos, clock)


def tools_for(  # noqa: PLR0913  # the registry, where it lives, the outside world, and what is on
    registry: Registry,
    plugins_root: Path,
    build_logs: BuildLogs | None,
    repos: Mapping[str, str],
    clock: Clock,
    *,
    standing: Standing | None = None,
    fixes: Mapping[str, Project] | None = None,
    logs: LogFolder | None = None,
    slo: SloBook | None = None,
) -> ToolSet:
    """The chat's tools and skill catalogue for what is on (``standing``; ``None``: no switches, so all).

    ``build_logs`` says how ``failed_build_log`` reads GitHub (``None``: not offered); ``repos`` names the
    projects ``read_logs`` may read.
    """
    skill, skills = skill_tool(registry, plugins_root, None if standing is None else standing.on(Kind.SKILL))
    tools = [skill] if skill is not None else []
    github_on = standing is None or GITHUB_CONNECTOR in standing.on(Kind.CONNECTOR)
    log_tool = build_log_tool(build_logs, clock) if build_logs is not None and github_on else None
    if log_tool is not None:
        tools.append(log_tool)
    guide = fix_guide_tool(fixes or {})
    if guide is not None:
        tools.append(guide)
    if standing is None or READ_LOGS_SKILL in standing.on(Kind.SKILL):
        reader = read_logs_tool(logs, repos)  # the same projects: each one's id
        if reader is not None:
            tools.append(reader)
    if slo is not None and (standing is None or CHECK_SLO_SKILL in standing.on(Kind.SKILL)):
        counts_on = standing is None or AVAILABILITY_CONNECTOR in standing.on(Kind.CONNECTOR)
        status = slo_status_tool(slo.objectives, slo.reader if counts_on else None, clock)
        if status is not None:
            tools.append(status)
    return tools, skills
