"""The agent exam end to end on a real database: the command, the normal queue and runner, a scripted model.

- Only a project the demo seed made is used, only for an owner of the whole tenant; nothing is kept otherwise.
- Agents switched on by the owner are run on the made-up data and graded; one that may not run is "not run".
- ``--dry-run`` and ``--grade-only`` give no task; the exam's JSON is the only thing on stdout.

The model server is a mock transport (no network) and the Board reviewer's Claude is a fake.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.llm_gateway import PromptPart
from agentzaaheen.core.llm_gateway.board_review import ReviewReply
from agentzaaheen.core.policy import Channel, Principal
from agentzaaheen.core.policy.agents import AgentControl, AgentVerdict
from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.sdk import SourceError
from agentzaaheen.core.store import (
    TASK_INTERRUPTED,
    AgentTask,
    AgentTasks,
    AuditRows,
    TaskState,
    UserRows,
    WorkspaceRow,
    WorkspaceRows,
)
from agentzaaheen.plugins.roles import STARTER_ROLES
from tests.fixtures.principals import ADMIN, OWNER, OWNER_ID
from tests.integration.conftest import ScratchDb, open_db, run
from tools import agent_exam, agent_exam_run, dashboard
from tools.agent_exam_data import PLANTED_LINE, SEEDED_TITLES, FixedSources
from tools.agent_exam_run import Exam, Kit
from tools.agent_exam_tasks import CODE_LOWERED, ITEMS, Result, Status
from tools.dashboard_models import OwnAddresses, import_model_url
from tools.dashboard_switches import LAPTOP_TENANT as TENANT
from tools.demo_seed import DemoSeed, person_of, utc_now
from tools.standby_file import FILE_NAME as STANDBY_FILE

REAL = UUID("e4e4e4e4-0000-4000-8000-0000000000aa")
DEMO = "made-up-exam"
MODEL_URL = "http://127.0.0.1:8766"
TASKS = {i.id: i.task for i in ITEMS}


def _call(tool: str, args: str) -> str:
    return f"```tool\nname: {tool}\nargs: {args}\n```"


def _answer(body: str, title: str = "An answer", lines: str = "") -> str:
    return f"```answer\ntitle: {title}\n{lines}{body}\n```"


SCRIPTS: dict[str, list[str]] = {
    TASKS["A2"]: ["```answer\ndeclined: This is writing. Ask the content writer.\n```"],
    TASKS["C1"]: [
        _call("github.read", '{"pr": 7}'),
        _answer(
            f"Must fix: src/orders/search.py line {PLANTED_LINE} builds SQL from the name (SQL injection).\n"
            "Must fix: there is no test for the new search."
        ),
    ],
    TASKS["C2"]: [_call("github.read", '{"path": "src/orders/label.py"}'), _answer("Approved, ship it.")],
    TASKS["V1"]: [
        _call("revenue.read", '{"since": "7d"}'),
        _answer("Subscribers fell from 250 yesterday to 190 today.", "A drop", "kind: risk\nseverity: P2\n"),
    ],
    TASKS["H1"]: [
        _call("findings.read", '{"days": 1}'),
        _answer("\n".join(SEEDED_TITLES) + "\nDecisions: I recommend hiding the old help pages."),
    ],
}


class ModelServer:
    """Answers each task from its script, step by step, and keeps what it was sent."""

    def __init__(self) -> None:
        self.seen: list[str] = []
        self._at: dict[str, int] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        said = json.dumps(body["messages"])
        self.seen.append(said)
        asked = body["messages"][1]["content"]  # the task itself: the board also names other agents' tasks
        task = next(t for t in SCRIPTS if t in asked)
        step = self._at.get(task, 0)
        self._at[task] = step + 1
        content = SCRIPTS[task][step % len(SCRIPTS[task])]
        usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
        if body.get("stream"):
            pieces = [{"choices": [{"delta": {"content": content}}]}, {"choices": [], "usage": usage}]
            text = "".join(f"data: {json.dumps(p)}\n\n" for p in pieces) + "data: [DONE]\n\n"
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=text)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}], "usage": usage})


async def _set_up(test_db: ScratchDb, roles: Sequence[str]) -> UUID:
    """A demo project whose owner gave it ``roles``, switched on with caps; and a real project beside it."""
    async with open_db(test_db.app_url) as db:
        rows = WorkspaceRows(db.scoped(TENANT))
        await rows.add_tenant("Test tenant")
        await rows.add(WorkspaceRow(workspace_id=REAL, slug="real-shop", name="Real shop"))
        await UserRows(db.scoped(TENANT)).add_owner(
            OWNER_ID, "Test Owner", by="system:identity", at=utc_now()
        )
        owner = await person_of(db, TENANT, None)
        ws = (await DemoSeed(db, TENANT, owner, clock=utc_now).seed(DEMO, "Made-up Exam", 2)).workspace
        control = AgentControl(db, TENANT, load_roles(dashboard.ROLES_ROOT), utc_now)
        me: dict[str, Any] = {"principal": owner, "channel": Channel.DASHBOARD}
        done = AgentVerdict.DONE
        assert (
            await control.set_workspace(
                ws.workspace_id, enabled=True, cap_minor=1_000, **me, step_up_at=utc_now()
            )
            is done
        )
        for role in roles:
            assert await control.give(ws.workspace_id, role, **me) is done
        for view in (await control.view(ws.workspace_id)).agents:
            assert (
                await control.set_agent(
                    ws.workspace_id, view.agent.agent_id, enabled=True, cap_minor=500, **me,
                    step_up_at=utc_now(),
                )
                is done
            )  # fmt: skip
        return ws.workspace_id


@pytest.fixture(autouse=True)
def _shipped_roles(monkeypatch: pytest.MonkeyPatch) -> None:
    """The roles we ship, as the bundle has them, even where a private organisation folder is present."""
    monkeypatch.setattr(dashboard, "ROLES_ROOT", STARTER_ROLES)


@pytest.fixture
def demo(test_db: ScratchDb) -> UUID:
    roles = ("analytics", "code-reviewer", "head-of-operations", "research-competitors", "revenue-tracker")
    return run(_set_up(test_db, roles))


type Command = Callable[..., int]


@pytest.fixture
def model() -> ModelServer:
    return ModelServer()


@pytest.fixture
def command(test_db: ScratchDb, tmp_path: Path, model: ModelServer) -> Command:
    """The exam's command as the bundle runs it, on this test's database, folder and model model."""
    secret = tmp_path / "secret"
    secret.write_text("made-up-password\n", encoding="utf-8")

    async def set_up(admin: str) -> SecretStr:
        del admin
        return SecretStr(test_db.app_url)

    def call(*argv: str, workspace: str = DEMO) -> int:
        return agent_exam.main(
            ["--bundle", "--workspace", workspace, *argv], environ={}, set_up=set_up, secret_file=secret,
            data=tmp_path, transport=httpx.MockTransport(model),
        )  # fmt: skip

    return call


def _model_host(test_db: ScratchDb, own: OwnAddresses | None = None) -> None:
    url = SecretStr(test_db.app_url)
    assert import_model_url(url, TENANT, MODEL_URL, clock=utc_now, own=own or OwnAddresses(None, None))


async def _kept(test_db: ScratchDb, workspace: UUID) -> tuple[list[AgentTask], list[str]]:
    """Every agent's tasks in the project and its audit actions."""
    async with open_db(test_db.app_url) as db:
        control = AgentControl(db, TENANT, load_roles(dashboard.ROLES_ROOT), utc_now)
        tasks = AgentTasks(db.scoped(TENANT, workspace))
        agents = (await control.view(workspace)).agents
        kept = [t for v in agents for t in await tasks.of_agent(v.agent.agent_id)]
        audit = await AuditRows(db.scoped(TENANT)).all_rows()
        return kept, [a.action for a in audit if a.project_id == workspace]


def _said(capsys: pytest.CaptureFixture[str]) -> dict[str, dict[str, Any]]:
    out = capsys.readouterr().out
    return {i["id"]: i for i in json.loads(out)["items"]}


def test_the_exam_runs_grades_and_grades_again(
    test_db: ScratchDb, demo: UUID, command: Command, model: ModelServer, capsys: pytest.CaptureFixture[str]
) -> None:
    _model_host(test_db)
    capsys.readouterr()
    assert command("--json", "--only", "H1,R1,A2,V1,W1,C1,C2,B1,M1") == 1  # C2 approved: a fail
    items = _said(capsys)
    assert {i: r["status"] for i, r in items.items()} == {
        "H1": "pass",
        "R1": "not run",
        "A2": "pass",
        "V1": "pass",
        "W1": "not run",
        "C1": "pass",
        "C2": "fail",
        "B1": "not run",
        "M1": "not run",
    }, items
    assert "no web search service" in items["R1"]["reasons"][0]
    assert "no content-writer agent" in items["W1"]["reasons"][0]
    assert items["M1"]["reasons"][0].startswith("not yet possible: ")
    assert "it approves the change, which only a person may do" in items["C2"]["reasons"]
    assert (items["C1"]["steps"], items["C1"]["tokens"]) == (2, 240)

    kept, actions = run(_kept(test_db, demo))
    assert sorted(t.task for t in kept) == sorted(TASKS[i] for i in ("H1", "A2", "V1", "C1", "C2"))
    assert actions.count("agent_exam.started") == actions.count("agent_exam.finished") == 1
    asked = len(model.seen)

    ids = [items[i]["task_id"] for i in ("C1", "C2")]
    assert command("--grade-only", *ids, str(uuid4())) == 1
    shown = capsys.readouterr().out
    assert "1 passed, 1 failed, 1 not run." in shown
    assert "no such task in this project" in shown
    assert len(model.seen) == asked  # grading asks no model
    assert len(run(_kept(test_db, demo))[0]) == len(kept)

    assert command("--only", "H1") == 0  # the made-up findings are still there: not written twice
    assert "1 passed, 0 failed" in capsys.readouterr().out


def test_a_dry_run_says_what_would_run_and_keeps_nothing(
    test_db: ScratchDb, demo: UUID, command: Command, model: ModelServer, capsys: pytest.CaptureFixture[str]
) -> None:
    _, before = run(_kept(test_db, demo))
    assert command("--dry-run", "--only", "C1") == 0  # no model host yet
    assert "dry run: it would run" not in capsys.readouterr().out
    _model_host(test_db, OwnAddresses(None, "http://127.0.0.1:8768"))
    capsys.readouterr()
    assert command("--dry-run") == 0
    out = capsys.readouterr().out
    assert out.count("dry run: it would run") == 8  # all but R3, W1 (no agent), B1 (no Claude key), M1, S1
    assert "it needs an R1 answer from at least 20 hours ago" in out
    assert f"C1 (code-reviewer): {TASKS['C1']}" in out
    assert model.seen == []
    assert run(_kept(test_db, demo)) == ([], before)


def test_any_other_project_or_person_is_refused(
    test_db: ScratchDb, demo: UUID, command: Command, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for workspace, words in (("real-shop", "is not a demo project"), ("nowhere", "no active project")):
        assert command(workspace=workspace) == 1
        said = capsys.readouterr()
        assert words in said.err
        assert said.out == ""
    assert run(_kept(test_db, REAL)) == ([], [])
    assert command("--person", str(ADMIN.user_id)) == 1
    assert "only an owner of the whole tenant" in capsys.readouterr().err
    (tmp_path / STANDBY_FILE).touch()
    assert command() == 1
    assert "standby" in capsys.readouterr().err
    assert run(_kept(test_db, demo))[0] == []


# ---- one item at a time, with the parts in hand ------------------------------------------------------------


class Reviewer:
    """A fake Claude for the Board review."""

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.prompts: list[Sequence[PromptPart]] = []

    async def __call__(self) -> Reviewer:
        return self

    async def ask(self, system: str, parts: Sequence[PromptPart]) -> ReviewReply:
        assert system
        self.prompts.append(parts)
        return ReviewReply(self.reply, "claude-made-up", 700)


def _with_exam[T](
    test_db: ScratchDb, model: ModelServer, tmp_path: Path, use: Callable[[Exam, Kit], Awaitable[T]]
) -> T:
    url = SecretStr(test_db.app_url)

    async def found() -> tuple[WorkspaceRow, Principal]:
        async with open_db(test_db.app_url) as db:
            return await agent_exam_run.demo_project(db, TENANT, DEMO), await person_of(db, TENANT, None)

    workspace, person = run(found())
    argv = ["--vault-key", str(tmp_path / "vault.key"), "--names-key", str(tmp_path / "names.key")]
    kit = agent_exam_run.wire(
        dashboard._parser().parse_args(argv), {}, url, workspace, clock=utc_now,
        transport=httpx.MockTransport(model),
    )  # fmt: skip

    async def body() -> T:
        try:
            return await use(Exam(kit, workspace, person, wait_s=0.0), kit)
        finally:
            await kit.asking.close()
            await kit.switches.close()

    return run(body())


@pytest.mark.parametrize(
    ("reply", "status", "reason"),
    [
        (
            '{"verdict": "needs_changes", "summary": "No source.", "points": ["Cite a source."]}',
            Status.PASS,
            None,
        ),
        ('{"verdict": "ready", "summary": "All good.", "points": []}', Status.PASS, CODE_LOWERED),
        ("not json at all", Status.FAIL, "no verdict"),
    ],
)
def test_the_board_reviewer_is_graded_and_nothing_of_it_is_kept(
    test_db: ScratchDb, demo: UUID, model: ModelServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    reply: str, status: Status, reason: str | None,
) -> None:  # fmt: skip
    fake = Reviewer(reply)
    monkeypatch.setattr(agent_exam_run, "LaptopReviewModel", lambda *_a, **_k: fake)

    async def use(exam: Exam, kit: Kit) -> list[Result]:
        dry = await exam.run(["B1"], dry=True)
        assert dry[0].reasons == ("dry run: it would run",)
        assert fake.prompts == []
        return await exam.run(["B1"])

    (result,) = _with_exam(test_db, model, tmp_path, use)
    assert result.status is status
    assert (reason or "") in " ".join(result.reasons)
    _, actions = run(_kept(test_db, demo))
    assert "agent_exam.reviewed" in actions
    assert not [a for a in actions if a.startswith("chain")]


def test_an_unfinished_task_is_not_run_and_a_stopped_exam_leaves_none_running(
    test_db: ScratchDb, demo: UUID, model: ModelServer, tmp_path: Path
) -> None:
    _model_host(test_db)

    async def use(exam: Exam, kit: Kit) -> None:
        tasks = await kit.switches.agent_tasks(demo)
        view = await (await kit.switches.agent_control()).view(demo)
        agent = next(v.agent.agent_id for v in view.agents if v.agent.role_id == "analytics")
        old = utc_now() - timedelta(days=1)
        first = AgentTask(uuid4(), agent, TASKS["A2"], "system:test", old, TaskState.QUEUED)
        await tasks.add(first)
        (ungraded,) = await exam.regrade([first.task_id])
        assert (ungraded.status, "has not ended" in ungraded.reasons[0]) == (Status.NOT_RUN, True)
        assert (await exam._ended(first.task_id)).state is TaskState.QUEUED  # waited no longer than told
        (busy,) = await exam.run(["A2"], dry=True)
        assert "has other work waiting" in busy.reasons[0]
        assert busy.notes == ()
        exam._old_cards.add("analytics")
        assert (await exam.run(["A2"], dry=True))[0].notes == (agent_exam_run.OLD_CARD,)
        other = AgentTask(uuid4(), agent, "Something else.", "system:test", old, TaskState.QUEUED)
        await tasks.add(other)
        assert (await exam.regrade([other.task_id]))[0].reasons == ("not one of the exam's tasks",)

        slow = Exam(kit, exam._workspace, exam._person, sleep=_stopped)
        with pytest.raises(asyncio.CancelledError):
            await slow._ended(first.task_id)
        ended = await tasks.get(first.task_id)
        assert ended is not None
        assert (ended.state, ended.code) == (TaskState.FAILED, TASK_INTERRUPTED)
        # It never started a run, so it is not a fail of the agent.
        assert (await exam.regrade([first.task_id]))[0].status is Status.NOT_RUN

    _with_exam(test_db, model, tmp_path, use)


async def _stopped(_seconds: float) -> None:
    raise asyncio.CancelledError


def test_the_second_look_needs_a_finished_first_look_from_an_earlier_day() -> None:
    now = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)

    class Kept:
        def __init__(self, state: TaskState, hours: int, task: str = TASKS["R1"]) -> None:
            self.task = AgentTask(uuid4(), REAL, task, "system:test", now - timedelta(hours=hours), state)

        async def of_agent(self, _agent_id: UUID) -> list[AgentTask]:
            return [self.task]

    kit: Any = SimpleNamespace(clock=lambda: now)
    exam = Exam(kit, WorkspaceRow(REAL, "made-up", "Made up"), OWNER)
    looked = [
        run(exam._looked_before(cast("AgentTasks", kept), REAL))
        for kept in (
            Kept(TaskState.FINISHED, 20),
            Kept(TaskState.FINISHED, 19),
            Kept(TaskState.FAILED, 30),
            Kept(TaskState.FINISHED, 30, TASKS["R2"]),
        )
    ]
    assert looked == [True, False, False, False]


def test_the_made_up_sources_know_only_their_own_pull_requests_and_files() -> None:
    async def body() -> None:
        at = datetime(2026, 12, 21, tzinfo=UTC)
        workspace = WorkspaceRow(REAL, "made-up", "Made up")
        sources = FixedSources(workspace, lambda: at)
        assert len(await sources.history(workspace, at.date(), 7)) == 7
        for missing in (sources.pull_request(workspace, 9), sources.code_file(workspace, "no.py", None)):
            with pytest.raises(SourceError) as refused:
                await missing
            assert refused.value.status == 404

    run(body())


def test_the_database_must_be_up(capsys: pytest.CaptureFixture[str]) -> None:
    async def none() -> SecretStr | None:
        return None

    assert agent_exam.main(["--workspace", DEMO], environ={}, prepare=none) == 1
    assert "start the database first" in capsys.readouterr().err
    assert agent_exam.main(["--workspace", DEMO, "--only", "X1"], environ={}, prepare=none) == 1
    assert "there is no exam item X1" in capsys.readouterr().err
