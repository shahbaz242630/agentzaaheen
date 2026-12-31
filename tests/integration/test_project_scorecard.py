"""The project scorecard against a real Postgres: made-up projects with different set-ups, only read.

The shop has GitHub connected and its agents' results were reviewed; the cafe has the same team, no GitHub,
and only a person's own task. Whatever the scorecard says, it writes nothing and reads each project behind
its own wall.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.policy import AgentControl, AgentVerdict
from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.runner.chain_review import agent_schedule_actor
from agentzaaheen.core.sdk import Evidence
from agentzaaheen.core.store import (
    Again,
    AgentChains,
    AgentRows,
    AgentTask,
    AgentTasks,
    ChainLink,
    ChainReview,
    ChainReviews,
    Connections,
    Database,
    DatabaseSettings,
    JobTasks,
    Records,
    ReviewVerdict,
    StoreError,
    TaskState,
    WorkspaceRow,
    WorkspaceRows,
)
from agentzaaheen.core.store.board_settings import BOARD_ACTOR
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tests.integration.test_agent_chains import CAFE, NOW, SHOP, TENANT, WHO, _chain
from tests.integration.test_policy_agents import ME
from tests.integration.test_store_records import finding, run_record
from tests.unit.test_registry_roles import pack
from tools import dev_db, laptop_db, project_scorecard
from tools.project_scorecard import read_all
from tools.project_scorecard_cells import Cell
from tools.project_scorecard_count import Result

SECRET_WORDS = "Ask Mrs Example about her order"
NEW = UUID("00000000-0000-4000-8000-0000000000e9")  # a project added a moment ago: no agents yet
READY, NEEDS = ReviewVerdict.READY, ReviewVerdict.NEEDS_CHANGES
WINDOW = (NOW - timedelta(days=1), NOW + timedelta(days=1))


class Project:
    """One made-up project with a writer (needs nothing) and a coder (needs GitHub)."""

    def __init__(self, db: Database, workspace: UUID, folder: Path) -> None:
        self.db, self.workspace, self.folder = db, workspace, folder
        self.scope = db.scoped(TENANT, workspace)
        self.tasks, self.reviews = AgentTasks(self.scope), ChainReviews(self.scope)
        self.agents: dict[str, UUID] = {}

    async def staffed(self) -> Project:
        rules = AgentControl(self.db, TENANT, load_roles(self.folder), lambda: NOW)
        for role in ("coder", "writer"):
            assert await rules.give(self.workspace, role, **ME) is AgentVerdict.DONE
        view = await rules.view(self.workspace)
        self.agents = {v.agent.role_id: v.agent.agent_id for v in view.agents}
        return self

    async def add(self, role: str, *, by: str | None = None, **how: Any) -> AgentTask:
        agent = self.agents[role]
        who = by or agent_schedule_actor(agent)
        task = replace(AgentTask(uuid4(), agent, SECRET_WORDS, who, NOW, TaskState.QUEUED), **how)
        await self.tasks.add(task)
        return task

    async def end(self, task: AgentTask, *, ok: bool = True, tool: str | None = None, **how: Any) -> None:
        assert await self.tasks.claim(task.agent_id, NOW) is not None
        if tool is not None:
            ran = run_record(
                id=task.task_id, tenant_id=TENANT, project_id=self.workspace, agent=str(task.agent_id)
            )
            seen = (Evidence(url="https://shop.example.com"), Evidence(metric_id=f"tool:{tool}"))
            await Records(self.scope).end_run(
                ran,
                [
                    finding(
                        ran.id, tenant_id=TENANT, project_id=self.workspace, title=SECRET_WORDS, evidence=seen
                    )
                ],
            )
            how["run_id"] = ran.id
        state = TaskState.FINISHED if ok else TaskState.FAILED
        await self.tasks.end(task.task_id, state, NOW, **{"outcome": "ok", **how})

    async def review(self, first: AgentTask, last: AgentTask, verdict: ReviewVerdict | None,
                     round_no: int = 1, **how: Any) -> ChainReview:  # fmt: skip
        words = (
            {"summary": SECRET_WORDS, "model": "claude-sonnet-5-5", "cost_micro": 2_000} if verdict else {}
        )
        kept = ChainReview(
            uuid4(), None, first.task_id, last.task_id, NOW, verdict, round=round_no,
            agent_id=first.agent_id, **{**words, **how},
        )  # fmt: skip
        assert await self.reviews.add(kept)
        return kept

    async def ready_after_a_fix(self, role: str) -> None:
        first = await self.add(role)
        await self.end(first, tool="web.read")
        sent = await self.review(first, first, NEEDS, points=("Cite the page.",))
        link = Again(first.task_id, 2)
        again = replace(first, task_id=uuid4(), asked_by=BOARD_ACTOR, again=link,
                        asked_at=NOW + timedelta(days=2))  # fmt: skip  # after the window: it still counts
        await self.reviews.send_back(sent.review_id, again, by=BOARD_ACTOR, at=NOW)
        await self.end(again, tool="web.read")
        await self.review(first, again, READY, 2)


@pytest.fixture
def team(tmp_path: Path) -> Path:
    pack(tmp_path, "writer", tools="web.search, web.read")
    pack(tmp_path, "coder", tools="github.read")
    return tmp_path


@pytest.fixture(autouse=True)
def _projects(test_db: ScratchDb, team: Path) -> None:
    async def body() -> None:
        await add_workspaces(test_db.app_url, TENANT)
        async with open_db(test_db.app_url) as db:
            rows = WorkspaceRows(db.scoped(TENANT))
            for workspace, slug in ((SHOP, "shop"), (CAFE, "cafe"), (NEW, "new")):
                await rows.add(WorkspaceRow(workspace, slug, slug))
            shop = await Project(db, SHOP, team).staffed()
            await Connections(shop.scope).upsert(
                "github", settings={}, probe_codes=["probe.read_ok"], probed_at=NOW, by=WHO, at=NOW
            )
            await shop.ready_after_a_fix("writer")
            good = await shop.add("coder")
            await shop.end(good, tool="github.read")
            await shop.review(good, good, READY)
            broken = await shop.add("coder", by=WHO)
            await shop.end(broken, ok=False, outcome="could_not_run", code="model.unreachable")
            old = await shop.add("coder", asked_at=NOW - timedelta(days=9))
            await shop.end(old, ok=False, outcome="could_not_run", code="too.old")
            cafe = await Project(db, CAFE, team).staffed()
            await cafe.end(await cafe.add("writer", by=WHO), tool="mcp.mrs-example.stock")

    run(body())


def _read(test_db: ScratchDb, *slugs: str) -> dict[str, project_scorecard.Cards]:
    return run(read_all(SecretStr(test_db.app_url), TENANT, slugs or None, *WINDOW))


def test_each_project_shows_its_own_jobs_only(test_db: ScratchDb) -> None:
    found = _read(test_db)
    assert set(found) == {"shop", "cafe", "new"}
    assert found["new"] == {}
    writer, coder = found["shop"]["writer"], found["shop"]["coder"]
    assert (writer.cell, writer.passed, writer.tested) == (Cell.PASS, 1, 1)
    assert (
        writer.by_itself.results[Result.AFTER_FIX] == 1
    )  # the fix came after the window, its job began in it
    assert writer.verdicts == {(1, "needs_changes"): 1, (2, "ready"): 1}
    assert (writer.board_cost_micro, writer.tools) == (4_000, {"web.read": 1})
    assert (coder.cell, coder.passed, coder.tested, coder.missing) == (Cell.FAIL, 1, 2, ())
    assert coder.by_person.codes == {
        Result.FAILED: {"model.unreachable": 1}
    }  # and not the one before the window
    assert (coder.by_itself.finished, coder.by_itself.failed) == (1, 0)
    assert (found["cafe"]["writer"].cell, found["cafe"]["coder"].cell) == (Cell.NOT_TESTED, Cell.CANNOT_RUN)
    assert found["cafe"]["writer"].by_person.codes == {Result.NOT_JUDGED: {"persons_own_task": 1}}
    assert found["cafe"]["writer"].tools == {"an added tool": 1}


def test_a_chain_is_read_as_its_steps(test_db: ScratchDb, team: Path) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            cafe = Project(db, CAFE, team)
            rules = AgentControl(db, TENANT, load_roles(team), lambda: NOW)
            view = await rules.view(CAFE)
            cafe.agents = {v.agent.role_id: v.agent.agent_id for v in view.agents}
            chain = _chain((cafe.agents["coder"], cafe.agents["writer"]))
            await AgentChains(cafe.scope).add(chain)
            link = ChainLink(chain.chain_id, uuid4(), 0)
            begun = await cafe.add("coder", by=WHO, chain=link)
            await cafe.end(begun)
            then = f"system:chain-{chain.chain_id}"
            step = await cafe.add("writer", by=then, chain=replace(link, step=1, after_task=begun.task_id))
            await cafe.end(step)
            assert await cafe.reviews.add(
                ChainReview(uuid4(), chain.chain_id, link.chain_run, step.task_id, NOW, READY, "Good.")
            )
            tasks = await JobTasks(cafe.scope).between(*WINDOW)
            assert [t.by_person for t in tasks if t.in_chain] == [True, True]

    run(body())
    cafe = _read(test_db, "cafe")["cafe"]
    assert cafe["writer"].by_person.results[Result.FIRST_TRY] == 1
    assert cafe["coder"].by_person.codes == {Result.NOT_JUDGED: {"earlier_chain_step": 1}}


def test_a_chain_that_never_reached_its_last_step_says_so(test_db: ScratchDb, team: Path) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            cafe = Project(db, CAFE, team)
            view = await AgentControl(db, TENANT, load_roles(team), lambda: NOW).view(CAFE)
            cafe.agents = {v.agent.role_id: v.agent.agent_id for v in view.agents}
            chain = _chain((cafe.agents["coder"], cafe.agents["writer"]))
            await AgentChains(cafe.scope).add(chain)
            begun = await cafe.add("coder", by=WHO, chain=ChainLink(chain.chain_id, uuid4(), 0))
            await cafe.end(begun)
            (step,) = [t for t in await JobTasks(cafe.scope).between(*WINDOW) if t.in_chain]
            assert step.chain_steps == 2

    run(body())
    coder = _read(test_db, "cafe")["cafe"]["coder"]
    assert coder.by_person.codes == {Result.NOT_JUDGED: {"chain_stopped_early": 1}}


def test_runs_no_task_asked_for_are_counted_apart(
    test_db: ScratchDb, team: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            scope = db.scoped(TENANT, SHOP)
            writer = next(a.agent_id for a in await AgentRows(scope).agents() if a.role_id == "writer")
            mine = {"tenant_id": TENANT, "project_id": SHOP}
            for n, outcome in enumerate(("nothing_found", "nothing_found", "ok")):
                at = NOW + timedelta(minutes=5 * n)
                await Records(scope).add_run(
                    run_record(**mine, id=uuid4(), agent=str(writer), outcome=outcome, started_at=at)
                )
            early = NOW - timedelta(days=9)  # before the window
            await Records(scope).add_run(run_record(**mine, id=uuid4(), agent=str(writer), started_at=early))
            await Records(scope).add_run(
                run_record(**mine, id=uuid4(), agent="scout", started_at=NOW)
            )  # no agent of theirs

    before = _read(test_db, "shop")["shop"]
    assert not before["writer"].watch_runs  # its tasks' own runs are no watch runs
    run(body())
    after = _read(test_db, "shop")["shop"]
    assert set(after) == set(before)
    assert after["writer"].watch_runs == {"nothing_found": 2, "ok": 1}
    assert (after["writer"].passed, after["writer"].tested) == (1, 1)
    assert _main(test_db, "--workspace", "shop", "--since", "2026-12-17") == 0
    assert (
        "its own watch runs (no task, nobody judges them): nothing_found x2, ok x1" in capsys.readouterr().out
    )


def test_a_step_tried_again_is_shown(
    test_db: ScratchDb, team: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            cafe = Project(db, CAFE, team)
            view = await AgentControl(db, TENANT, load_roles(team), lambda: NOW).view(CAFE)
            cafe.agents = {v.agent.role_id: v.agent.agent_id for v in view.agents}
            chain = _chain((cafe.agents["coder"], cafe.agents["writer"]))
            await AgentChains(cafe.scope).add(chain)
            link = ChainLink(chain.chain_id, uuid4(), 0)
            begun = await cafe.add("coder", by=WHO, chain=link)
            await cafe.end(begun)
            last, by = replace(link, step=1, after_task=begun.task_id), f"system:chain-{chain.chain_id}"
            bad = await cafe.add("writer", by=by, chain=last)
            await cafe.end(bad, ok=False, outcome="could_not_run", code="run.needs_a_look")
            good = await cafe.add("writer", by=by, chain=last, asked_at=NOW + timedelta(minutes=1))
            await cafe.end(good)
            assert await cafe.reviews.add(
                ChainReview(uuid4(), chain.chain_id, link.chain_run, good.task_id, NOW, READY, "Good.")
            )

    run(body())
    assert _main(test_db, "--workspace", "cafe") == 0
    text = capsys.readouterr().out
    assert "chain steps tried again: 1 (passed only then: 1)" in text
    assert "writer: pass 1/1, 1 on a retry, 1 not judged (small sample)" in text


def test_the_help_says_what_it_does_not_cover(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        project_scorecard.main(["--help"])
    text = capsys.readouterr().out
    assert "Known limits:" in text
    assert "leaves only an audit entry" in text
    assert "Usage:\n" not in text


def test_a_read_only_database_refuses_every_write(test_db: ScratchDb) -> None:
    async def body() -> None:
        settings = DatabaseSettings(dsn=SecretStr(test_db.app_url), max_size=1, read_only=True)
        db = await Database.open(settings)
        try:
            for _ in range(2):  # and still after the connection went back to the pool
                with pytest.raises(StoreError, match="sqlstate 25006"):
                    await WorkspaceRows(db.scoped(TENANT)).rename(SHOP, "Changed")
            assert len(await WorkspaceRows(db.scoped(TENANT)).workspaces()) == 3
        finally:
            await db.close()

    run(body())


def test_the_scorecard_itself_reads_over_connections_that_cannot_write(
    test_db: ScratchDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[bool] = []
    real = Database.open

    async def watched(settings: DatabaseSettings) -> Database:
        opened.append(settings.read_only)
        return await real(settings)

    monkeypatch.setattr(Database, "open", watched)
    assert _read(test_db, "shop")
    assert opened == [True]


# ---- the command


def _main(test_db: ScratchDb, *argv: str, admin: Callable[[], str | None] = lambda: "db", **how: Any) -> int:
    given: dict[str, Any] = {"login": lambda _: SecretStr(test_db.app_url), "clock": lambda: WINDOW[1], **how}
    return project_scorecard.main(argv, admin=admin, tenant=TENANT, **given)


def test_the_table_and_the_json_say_the_same_and_no_words(
    test_db: ScratchDb, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _main(test_db, "--workspace", "shop", "--workspace", "cafe", "--since", "2026-12-17") == 0
    text = capsys.readouterr().out
    assert "  coder: fails in shop (small sample); cannot run in cafe (github not connected)" in text
    assert "  writer: passes only in shop (small sample); not tested in cafe" in text
    assert "failure codes: model.unreachable x1" in text
    assert "Board, round 2: ready x1" in text
    assert "Board cost: USD 0.0040" in text
    assert "not connected here: github" in text
    assert _main(test_db, "--all", "--json") == 0
    raw = capsys.readouterr().out
    said = json.loads(raw)
    assert said["projects"] == ["shop", "cafe", "new"]
    writer = said["roles"]["writer"]
    assert writer["verdict"] == "passes only in shop (small sample); not tested in cafe, new"
    assert writer["projects"]["shop"]["board_rounds"] == {"1": {"needs_changes": 1}, "2": {"ready": 1}}
    assert writer["projects"]["shop"]["small_sample"] is True
    for words in (SECRET_WORDS, "example", "Cite", "Good."):
        assert words not in text + raw
    assert _main(test_db, "--workspace", "new") == 0
    assert "no agents" in capsys.readouterr().out


def test_in_the_bundle_it_logs_in_with_the_compose_secret(
    test_db: ScratchDb, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret, asked = tmp_path / "db_password", []

    def login(address: str) -> SecretStr:
        asked.append(address)
        return SecretStr(test_db.app_url)

    argv = ("--all", "--bundle")
    assert _main(test_db, *argv, secret_file=secret, environ={}, login=login) == 1
    assert "missing or empty" in capsys.readouterr().err
    secret.write_text("made-up", encoding="utf-8")
    assert _main(test_db, *argv, secret_file=secret, environ={}, login=login) == 0
    assert asked == ["postgresql://postgres:made-up@db:5432/postgres"]


def test_it_says_why_it_cannot(
    test_db: ScratchDb, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def why(*argv: str, **how: Any) -> str:
        assert _main(test_db, *argv, **how) == 1
        got = capsys.readouterr()
        assert got.out == ""
        return got.err

    assert "no active project nowhere" in why("--workspace", "nowhere", "--workspace", "shop")
    assert "start the database first" in why("--all", admin=lambda: None)
    assert "--since must be before" in why(
        "--all", "--since", "2027-01-02T00:00+04:00", "--until", "2027-01-01"
    )
    gone = SecretStr("postgresql://nobody:x@127.0.0.1:1/none")
    assert "could not be read (store.unavailable)" in why("--all", login=lambda _: gone)
    with pytest.raises(project_scorecard.NoScorecardError, match="no active projects"):
        project_scorecard.chosen([], None)
    monkeypatch.setattr(dev_db, "admin_url", lambda **how: how["name"])
    assert project_scorecard.laptop_admin() == laptop_db.NAME
    assert project_scorecard._utc_now().tzinfo is not None
