"""The scout on the laptop: a run in the background, its stages, and every way it can end (F17 slice 5b-2).

Since F11 slice 2 every run goes through the real runner (a built-in job), so these tests use the test
database for the runner's own records; the scout's store stays a stand-in. A refused answer is sent back
with the reason at most twice; then the run needs a look.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.scout import Asked, scout_view
from agentzaaheen.core.policy import AgentControl, Budget, ScoutControl, ScoutVerdict
from agentzaaheen.core.registry.roles import RoleLibrary, RolePack
from agentzaaheen.core.runner import AgentFailedError, Runner, system_agent_id
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.store import (
    KillSwitchRows,
    ScoutRun,
    StoreError,
    StoreErrorCode,
    SwitchScope,
    WorkspaceRow,
)
from tests.fixtures.principals import VIEWER, acting_as, as_owner
from tests.integration.conftest import ScratchDb, add_workspaces, open_db
from tests.unit.test_dashboard_github_keys import FakeVault
from tools.dashboard_github_keys import GitHubKeys
from tools.dashboard_profile import LaptopProfiles
from tools.dashboard_scout import CRASHED, NOT_CONNECTED, REPO_CHANGED, LaptopScout

pytestmark = pytest.mark.usefixtures("acting_owner")  # dashboard parts called outside a request

NOW = datetime(2026, 10, 24, 9, 0, tzinfo=UTC)
REPO = "owner/shop"
SHOP = WorkspaceRow(uuid4(), "shop", "Shop")
CAFE = WorkspaceRow(uuid4(), "cafe", "Cafe")
TENANT = UUID("00000000-0000-4000-8000-0000000000d1")
TOKEN = SecretStr("github_pat_" + "w" * 30)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
LIBRARY = RoleLibrary(
    packs=(
        RolePack("monitoring", "Monitoring", "Watches uptime.", "read", {}, "a" * 64),
        RolePack("marketing", "Marketing", "Finds buyers.", "draft", {}, "b" * 64),
    ),
    problems=(),
)
GOOD = json.dumps(
    {
        "brief": {"what": [{"quote": "Shop", "text": "A shop."}]},
        "roles": [
            {"role": "monitoring", "sign": "code", "reason": "It has CI."},
            {"role": "marketing", "sign": "used", "reason": "README says so."},
        ],
    }
)


def github(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    files = {"README.md": "# Shop", ".github/workflows/ci.yml": "on: push"}
    if path == f"/repos/{REPO}":
        return httpx.Response(200, json={"default_branch": "main", "pushed_at": "2026-10-24T08:00:00Z"})
    if path == f"/repos/{REPO}/languages":
        return httpx.Response(200, json={"TypeScript": 10})
    if path == f"/repos/{REPO}/git/trees/main":
        tree = [{"path": p, "type": "blob", "size": len(t)} for p, t in files.items()]
        return httpx.Response(200, json={"tree": tree, "truncated": False})
    if path.startswith(f"/repos/{REPO}/contents/"):
        text = files[path.rsplit("/contents/", 1)[1]]
        return httpx.Response(
            200, json={"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}
        )
    return httpx.Response(404)


class Model:
    """A pretend model: answers ``reply`` (or raises it; a list in turn), keeping what it was sent."""

    def __init__(self, reply: str | Exception | list[str] = GOOD) -> None:
        self.reply = reply
        self.sent: list[Sequence[Mapping[str, str]]] = []
        self.busy = 0
        self.most_at_once = 0

    async def chat(
        self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
    ) -> str:
        self.sent.append(messages)
        self.busy += 1
        self.most_at_once = max(self.most_at_once, self.busy)
        await asyncio.sleep(0)
        self.busy -= 1
        if isinstance(self.reply, Exception):
            raise self.reply
        if isinstance(self.reply, list):
            return self.reply[min(len(self.sent), len(self.reply)) - 1]
        return self.reply


class Control:
    """A pretend scout store with the real rules that matter here: one running run per workspace."""

    def __init__(self) -> None:
        self.runs: dict[UUID, dict[str, Any]] = {}
        self.stages: list[str] = []
        self.verdict: ScoutVerdict | None = None
        self.fail_store = False

    async def start(
        self, workspace: WorkspaceRow, *, repo: str, model: str, principal: object, channel: object
    ) -> Any:
        if self.verdict is not None:
            return self.verdict, None
        if any(r["state"] == "running" and r["ws"] == workspace.slug for r in self.runs.values()):
            return ScoutVerdict.BUSY, None
        run_id = uuid4()
        self.runs[run_id] = {
            "ws": workspace.slug,
            "repo": repo,
            "model": model,
            "state": "running",
            "stage": "reading",
        }
        return ScoutVerdict.STARTED, run_id

    async def stage(
        self, workspace: WorkspaceRow, run_id: UUID, stage: str, *, branch: str | None = None
    ) -> None:
        self.stages.append(stage)
        self.runs[run_id]["stage"] = stage

    async def finish(self, workspace: WorkspaceRow, run_id: UUID, report: dict[str, Any]) -> bool:
        self.runs[run_id] |= {"state": "done", "stage": "finished", "result": report}
        return True

    async def fail(self, workspace: WorkspaceRow, run_id: UUID, reason: str) -> bool:
        if self.fail_store:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        self.runs[run_id] |= {"state": "failed", "stage": "finished", "reason": reason}
        return True

    async def latest(self, workspace: WorkspaceRow) -> ScoutRun | None:
        for run_id, r in reversed(self.runs.items()):
            if r["ws"] == workspace.slug:
                return ScoutRun(
                    run_id=run_id, repo=r["repo"], branch="main", model=r["model"], state=r["state"],
                    stage=r["stage"], started_by="user:chairman", started_at=NOW,
                    finished_at=None if r["state"] == "running" else NOW, reason=r.get("reason"),
                    result=r.get("result"),
                )  # fmt: skip
        return None


_DB: dict[str, str] = {}


@pytest.fixture(autouse=True)
def _database(test_db: ScratchDb) -> None:
    _DB["url"] = test_db.app_url
    asyncio.run(add_workspaces(test_db.app_url, TENANT, SHOP.workspace_id, CAFE.workspace_id))


class Lab:
    """A scout whose runs go through a real runner over the test database (opened by :meth:`open`)."""

    def __init__(self, laptop: LaptopScout, model: Model | None) -> None:
        self.laptop = laptop
        self.model = model
        self.runner: Runner | None = None

    @asynccontextmanager
    async def open(self, model: Model | None) -> AsyncIterator[LaptopScout]:
        async with open_db(_DB["url"]) as db:
            self.runner = Runner(
                db, TENANT, AgentControl(db, TENANT, LIBRARY, lambda: NOW), {}, lambda: NOW, model=model
            )
            yield self.laptop


def scout(
    control: Control,
    model: Model | None,
    repos: dict[str, str] | None = None,
    profiles: LaptopProfiles | None = None,
    keys: GitHubKeys | None = None,
    transport: httpx.MockTransport | None = None,
) -> Lab:
    async def get() -> ScoutControl:
        return cast("ScoutControl", control)

    async def known() -> dict[str, str]:
        return {"shop": REPO, "zaaheen": REPO} if repos is None else repos

    async def runner() -> Runner:
        if lab.runner is None:  # the routes' tests never open a database: the run fails at once
            raise StoreError(StoreErrorCode.UNAVAILABLE, "no test database for this one")
        return lab.runner

    lab = Lab(
        LaptopScout(
            control=get, runner=runner, repos=known, keys=keys or GitHubKeys(TOKEN), model=model,
            model_id="local-gemma", library=LIBRARY, clock=lambda: NOW,
            transport=transport or httpx.MockTransport(github), profiles=profiles,
        ),
        model,
    )  # fmt: skip
    return lab


def ask_and_wait(lab: Lab) -> Asked:
    async def body() -> Asked:
        async with lab.open(lab.model) as laptop:
            asked = await laptop.ask(SHOP)
            await laptop.wait()
            return asked

    return asyncio.run(body())


def only(control: Control) -> dict[str, Any]:
    (run,) = control.runs.values()
    return run


def test_a_run_reads_thinks_checks_and_saves_the_checked_advice() -> None:
    control, model = Control(), Model()
    assert ask_and_wait(scout(control, model)) == "scout.started"
    run = only(control)
    assert control.stages == ["thinking", "checking"]
    assert run["state"] == "done"
    roles = {r["role_id"]: r for r in run["result"]["roles"]}
    assert roles["monitoring"]["recommend"] is True
    assert roles["marketing"]["recommend"] is False  # no such sign in its files: downgraded by code
    assert "<untrusted>" in model.sent[0][1]["content"]


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        ("Sure! You need marketing.", "scout.not_json"),
        (SourceError(SourceErrorCode.UNAVAILABLE, "down"), "source.unavailable"),
        (RuntimeError("boom"), CRASHED),
    ],
)
def test_every_failure_closes_the_run_with_a_reason(reply: str | Exception, reason: str) -> None:
    control = Control()
    ask_and_wait(scout(control, Model(reply)))
    assert only(control) | {"result": None} == only(control) | {"result": None}
    assert (only(control)["state"], only(control)["reason"]) == ("failed", reason)


def test_a_github_failure_is_saved_at_the_reading_stage() -> None:
    control = Control()
    ask_and_wait(scout(control, Model(), repos={"shop": "owner/gone"}))
    assert (only(control)["state"], only(control)["reason"]) == ("failed", "source.refused")
    assert control.stages == []


def test_a_database_that_is_down_at_the_end_still_ends_quietly() -> None:
    control = Control()
    control.fail_store = True
    ask_and_wait(scout(control, Model("not json")))  # no exception escapes the background task
    assert only(control)["state"] == "running"  # the next ask closes it as interrupted


def test_no_repository_means_no_run() -> None:
    control = Control()
    assert ask_and_wait(scout(control, Model(), repos={})) == "scout.no_repo"
    assert control.runs == {}


@pytest.mark.parametrize(
    ("verdict", "said"), [(ScoutVerdict.BUSY, "scout.busy"), (ScoutVerdict.NOT_ALLOWED, "scout.not_allowed")]
)
def test_a_refused_ask_starts_nothing(verdict: ScoutVerdict, said: Asked) -> None:
    control = Control()
    control.verdict = verdict
    assert ask_and_wait(scout(control, Model())) == said
    assert control.runs == {}


def test_the_page_can_say_which_try_the_model_is_on() -> None:
    control = Control()
    seen: list[int | None] = []

    class Watched(Model):
        """Notes which try the scout says it is on, each time it is asked."""

        async def chat(
            self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
        ) -> str:
            (run_id,) = control.runs
            seen.extend([lab.laptop.attempt(run_id), lab.laptop.attempt(uuid4())])
            return await super().chat(messages, max_tokens=max_tokens, temperature=temperature)

    lab = scout(control, Watched(["not json", GOOD]))
    ask_and_wait(lab)
    assert only(control)["state"] == "done"
    assert seen == [1, None, 2, None]
    (run_id,) = control.runs
    assert lab.laptop.attempt(run_id) is None  # finished: nothing to say


def test_runs_in_two_workspaces_take_turns_on_the_model() -> None:
    control, model = Control(), Model()
    lab = scout(control, model, repos={"shop": REPO, "cafe": REPO})

    async def body() -> None:
        async with lab.open(model) as laptop:
            await laptop.ask(SHOP)
            await laptop.ask(CAFE)
            await laptop.wait()

    asyncio.run(body())
    assert [r["state"] for r in control.runs.values()] == ["done", "done"]
    assert model.most_at_once == 1


def test_stopping_the_dashboard_cancels_a_run_half_way() -> None:
    control = Control()

    class Slow(Model):
        """Thinks for a minute; ``thinking`` is set once the run is waiting on it (no query in flight)."""

        def __init__(self) -> None:
            super().__init__()
            self.thinking = asyncio.Event()

        async def chat(
            self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
        ) -> str:
            self.sent.append(messages)
            self.thinking.set()
            await asyncio.sleep(60)
            return GOOD

    slow = Slow()
    lab = scout(control, slow)

    async def body() -> None:
        async with lab.open(slow) as laptop:
            await laptop.ask(SHOP)
            # Stop exactly while the model thinks, never at a fixed time: a fixed 0.5 s could land in the
            # middle of a database query, and asyncpg's cancel request then leaves a socket behind whose
            # ResourceWarning (an error here) fails whichever later test the garbage collector runs in.
            await asyncio.wait_for(slow.thinking.wait(), timeout=60)
            await laptop.close()

    asyncio.run(body())
    assert len(slow.sent) == 1
    assert control.stages == ["thinking"]
    assert only(control)["state"] == "running"


def test_it_is_connected_only_with_a_token_a_model_and_roles() -> None:
    assert scout(Control(), Model()).laptop.connected
    assert not scout(Control(), None).laptop.connected


# ---- the routes


def client(lab: Lab | None) -> TestClient:
    laptop = lab.laptop if lab is not None else None
    return TestClient(
        create_app(SamplePortfolio(NOW), scout=laptop, owner=as_owner), base_url="http://127.0.0.1"
    )


def test_ask_answers_at_once_and_get_shows_the_advice_later() -> None:
    control = Control()
    c = client(scout(control, Model()))
    asked = c.post("/api/workspaces/zaaheen/scout", json={}, headers=OURS)
    assert asked.status_code == 202
    assert asked.json()["state"] in {"running", "done"}
    later = c.get("/api/workspaces/zaaheen/scout").json()
    assert later["connected"] is True
    assert later["repo"] == REPO


def test_routes_refuse_in_words() -> None:
    assert client(None).post("/api/workspaces/zaaheen/scout", json={}, headers=OURS).json() == {
        "detail": "scout.not_connected"
    }
    assert client(None).get("/api/workspaces/zaaheen/scout").json()["state"] == "none"
    control = Control()
    control.verdict = ScoutVerdict.BUSY
    busy = client(scout(control, Model())).post("/api/workspaces/zaaheen/scout", json={}, headers=OURS)
    assert (busy.status_code, busy.json()) == (409, {"detail": "scout.busy"})
    no_repo = client(scout(Control(), Model(), repos={})).post(
        "/api/workspaces/zaaheen/scout", json={}, headers=OURS
    )
    assert (no_repo.status_code, no_repo.json()) == (409, {"detail": "scout.no_repo"})
    foreign = client(scout(Control(), Model())).post("/api/workspaces/zaaheen/scout", json={})
    assert foreign.status_code == 403
    assert (
        client(scout(Control(), Model()))
        .post("/api/workspaces/nope/scout", json={}, headers=OURS)
        .status_code
        == 404
    )


def test_a_database_that_is_down_is_said_in_words() -> None:
    class Down(Control):
        async def latest(self, workspace: WorkspaceRow) -> ScoutRun | None:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

        async def start(self, *args: object, **kwargs: object) -> Any:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    c = client(scout(Down(), Model()))
    assert c.get("/api/workspaces/zaaheen/scout").json() == {"detail": "scout.store_unavailable"}
    assert c.post("/api/workspaces/zaaheen/scout", json={}, headers=OURS).json() == {
        "detail": "scout.store_unavailable"
    }


def test_saved_advice_that_no_longer_reads_as_a_report_shows_as_failed() -> None:
    run = ScoutRun(
        run_id=uuid4(), repo=REPO, branch="main", model="local-gemma", state="done", stage="finished",
        started_by="user:chairman", started_at=NOW, finished_at=NOW, reason=None, result={"old": "shape"},
    )  # fmt: skip
    view = scout_view(run, connected=True)
    assert (view.state, view.reason, view.report) == ("failed", "scout.unreadable", None)


def test_a_workspace_never_scouted_shows_none() -> None:
    assert scout_view(None, connected=False).state == "none"


def test_what_the_project_is_built_with_reaches_the_model_as_facts() -> None:
    control, model = Control(), Model()

    async def known() -> dict[str, str]:
        return {"shop": REPO}

    profiles = LaptopProfiles(GitHubKeys(TOKEN), known, lambda: NOW, httpx.MockTransport(github))
    ask_and_wait(scout(control, model, profiles=profiles))
    assert "Languages (counted by GitHub): TypeScript 100.0%." in model.sent[0][1]["content"]
    assert only(control)["state"] == "done"


def test_the_scout_still_runs_when_the_profile_cannot_be_read() -> None:
    control, model = Control(), Model()

    async def known() -> dict[str, str]:
        return {"shop": "owner/gone"}  # the profile reader finds nothing there

    ask_and_wait(
        scout(
            control,
            model,
            profiles=LaptopProfiles(GitHubKeys(TOKEN), known, lambda: NOW, httpx.MockTransport(github)),
        )
    )
    assert "Languages" not in model.sent[0][1]["content"]
    assert only(control)["state"] == "done"


# ---- F11 slice 2: through the runner, answers checked, sent back with the reason at most twice


async def _run_rows(url: str) -> list[tuple[str, str | None, int]]:
    async with open_db(url) as db, db.scoped(TENANT, SHOP.workspace_id).connection() as conn:
        rows = await conn.fetch(
            "SELECT outcome, error_code, steps FROM agentzaaheen.runs WHERE agent = $1",
            str(system_agent_id("scout")),
        )
    return [(r["outcome"], r["error_code"], r["steps"]) for r in rows]


def test_a_refused_answer_goes_back_with_the_reason_and_the_next_one_is_kept(test_db: ScratchDb) -> None:
    control, model = Control(), Model(["Sure! You need marketing.", GOOD])
    ask_and_wait(scout(control, model))
    assert only(control)["state"] == "done"
    assert len(model.sent) == 2
    retry = model.sent[1]
    assert (retry[-2]["role"], retry[-2]["content"]) == ("assistant", "Sure! You need marketing.")
    assert retry[-1]["role"] == "user"
    assert "it was not one JSON object" in retry[-1]["content"]
    assert asyncio.run(_run_rows(test_db.app_url)) == [("ok", None, 2)]


def test_three_refused_answers_mean_needs_a_look_never_a_guess(test_db: ScratchDb) -> None:
    control, model = Control(), Model("Sure! You need marketing.")
    ask_and_wait(scout(control, model))
    assert len(model.sent) == 3  # the first answer and two more tries
    assert (only(control)["state"], only(control)["reason"]) == ("failed", "scout.not_json")
    assert "result" not in only(control)
    assert asyncio.run(_run_rows(test_db.app_url)) == [("could_not_run", "run.needs_a_look", 3)]


FAULTY = GOOD.replace('"brief": {', '"brief": {"who": [{"quote": "never said here", "text": "Everyone."}], ')


class SlowSecond(Model):
    """Answers at once, with a claim that has no source; when it is asked again it never answers."""

    def __init__(self) -> None:
        super().__init__(FAULTY)
        self.asked_again = asyncio.Event()

    async def chat(
        self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
    ) -> str:
        if self.sent:
            self.asked_again.set()
            await asyncio.sleep(3600)
        return await super().chat(messages, max_tokens=max_tokens, temperature=temperature)


def test_a_usable_answer_is_saved_when_the_time_ends_while_the_model_is_asked_again(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("tools.dashboard_scout._ScoutWork.budget", Budget(steps=3, tokens=9000, seconds=2))
    control = Control()
    ask_and_wait(scout(control, SlowSecond()))
    assert only(control)["state"] == "done"
    assert only(control)["result"]["summary"] == "A shop."
    assert "scout_kept_first_answer" in capsys.readouterr().err


def test_a_usable_answer_is_saved_when_the_dashboard_stops() -> None:
    control, model = Control(), SlowSecond()
    lab = scout(control, model)

    async def body() -> None:
        async with lab.open(model) as laptop:
            await laptop.ask(SHOP)
            await model.asked_again.wait()
            await laptop.close()

    asyncio.run(body())
    assert (only(control)["state"], only(control)["result"]["summary"]) == ("done", "A shop.")


def test_a_run_with_no_usable_answer_still_fails_when_its_time_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tools.dashboard_scout._ScoutWork.budget", Budget(steps=3, tokens=9000, seconds=1))

    class Never(Model):
        async def chat(self, *_: object, **__: object) -> str:
            await asyncio.sleep(3600)
            return ""

    control = Control()
    ask_and_wait(scout(control, Never()))
    assert (only(control)["state"], only(control)["reason"]) == ("failed", "run.time_budget")


def test_a_stop_switch_stops_the_scout_and_the_screen_says_why(test_db: ScratchDb) -> None:
    async def stop() -> None:
        async with open_db(test_db.app_url) as db:
            await KillSwitchRows(db.scoped(TENANT)).set(
                SwitchScope.ALL, "", engaged=True, changed_by="user:chairman", changed_at=NOW
            )

    asyncio.run(stop())
    control, model = Control(), Model()
    ask_and_wait(scout(control, model))
    assert (only(control)["state"], only(control)["reason"]) == ("failed", "run.stop_all")
    assert model.sent == []
    assert asyncio.run(_run_rows(test_db.app_url)) == []  # skipped: counted in the summary, no run row


# ---- G27: the scout reads with the workspace's own GitHub key (the vault's connection first)

SHOP_KEY = SecretStr("github_pat_" + "p" * 70)
CAFE_KEY = SecretStr("github_pat_" + "q" * 70)


class Keys:
    """A pretend GitHub that records which key each request was sent with."""

    def __init__(self) -> None:
        self.sent: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.add(request.headers.get("Authorization", ""))
        return github(request)


def test_a_github_connection_made_on_the_page_is_what_the_scout_reads_with_its_own_key() -> None:
    control, model, seen = Control(), Model(), Keys()
    vault = FakeVault({SHOP.workspace_id: (REPO, SHOP_KEY), CAFE.workspace_id: (REPO, CAFE_KEY)})
    lab = scout(control, model, repos={}, keys=GitHubKeys(None, vault), transport=httpx.MockTransport(seen))
    assert lab.laptop.connected  # a vault to connect GitHub in is enough to offer the scout
    assert ask_and_wait(lab) == "scout.started"
    assert (only(control)["state"], only(control)["repo"]) == ("done", REPO)
    assert seen.sent == {f"Bearer {SHOP_KEY.get_secret_value()}"}  # never the cafe's key


def test_without_github_connected_the_scout_says_where_to_connect_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    control = Control()
    lab = scout(control, Model(), keys=GitHubKeys(None, FakeVault()))
    assert ask_and_wait(lab) == NOT_CONNECTED
    assert control.runs == {}
    said = [json.loads(raw) for raw in capsys.readouterr().err.splitlines() if raw.startswith("{")]
    assert [(e["event"], e["use"]) for e in said if e["event"] == "github_not_connected"] == [
        ("github_not_connected", "scout")
    ]
    refused = client(scout(Control(), Model(), keys=GitHubKeys(None, FakeVault()))).post(
        "/api/workspaces/zaaheen/scout", json={}, headers=OURS
    )
    assert (refused.status_code, refused.json()) == (409, {"detail": NOT_CONNECTED})


class _Counting(FakeVault):
    """The shop's GitHub connection, counting each time its key is asked for."""

    def __init__(self) -> None:
        super().__init__({SHOP.workspace_id: (REPO, SHOP_KEY)})
        self.asked = 0

    async def connection(self, workspace_id: UUID) -> tuple[str, SecretStr] | None:
        self.asked += 1
        return await super().connection(workspace_id)


def test_someone_who_may_not_ask_the_scout_opens_nothing_from_the_vault(test_db: ScratchDb) -> None:
    vault = _Counting()

    async def body() -> Asked:
        async with open_db(test_db.app_url) as db:
            real = ScoutControl(db, TENANT, lambda: NOW)  # the real rule, which audits the refusal

            async def get() -> ScoutControl:
                return real

            async def known() -> dict[str, str]:
                return {}

            async def runner() -> Runner:
                raise AssertionError("never started")

            laptop = LaptopScout(
                control=get, runner=runner, repos=known, keys=GitHubKeys(None, vault), model=Model(),
                model_id="local-gemma", library=LIBRARY, clock=lambda: NOW,
            )  # fmt: skip
            return await acting_as(VIEWER, laptop.ask(SHOP))

    assert asyncio.run(body()) == "scout.not_allowed"
    assert vault.asked == 0


def test_the_key_is_looked_up_again_when_reading_starts() -> None:
    vault = FakeVault({SHOP.workspace_id: (REPO, SHOP_KEY)})
    laptop = scout(Control(), Model(), keys=GitHubKeys(None, vault)).laptop
    assert asyncio.run(laptop.bundle(SHOP, REPO)).repo == REPO
    with pytest.raises(AgentFailedError) as changed:  # the connection now reads another repository
        asyncio.run(laptop.bundle(SHOP, "owner/other"))
    assert changed.value.code == REPO_CHANGED
    vault.found.clear()  # disconnected while the run waited its turn
    with pytest.raises(AgentFailedError) as gone:
        asyncio.run(laptop.bundle(SHOP, REPO))
    assert gone.value.code == NOT_CONNECTED
