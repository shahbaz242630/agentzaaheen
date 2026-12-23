"""Which GitHub key each read uses (G25): the workspace's vaulted connection first, then the start key.

A customer who connects GitHub only on the page gets product documents, "Built with"
and the repository list from that connection; our own server's start key still serves
projects with no connection. The key is never written to a log line. Every name and
key here is made up.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.profile import NotConnectedError
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.broker import BrokerError, BrokerErrorCode
from agentzaaheen.core.policy import Added, LifecycleVerdict, Standing
from agentzaaheen.core.registry import Kind, State, load_registry
from agentzaaheen.core.sdk import SourceError
from agentzaaheen.core.store import StoreError, StoreErrorCode, WorkspaceRow
from tests.fixtures import github_log_world as log_world
from tests.unit.test_github_profile import REPO, Clock, World
from tests.unit.test_llm_tools import Script, block
from tools import chat_tools, dashboard
from tools.dashboard_adding import LaptopAdding
from tools.dashboard_github_keys import GitHubKeys
from tools.dashboard_knowledge import KnowledgeSync
from tools.dashboard_profile import LaptopProfiles

SHOP = WorkspaceRow(uuid4(), "shop", "Shop")
CAFE = WorkspaceRow(uuid4(), "cafe", "Cafe")
PLUGINS = Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins"
VAULT_KEY = SecretStr("github_pat_" + "v" * 70)
START_KEY = SecretStr("github_pat_" + "s" * 70)


class FakeVault:
    """GitHub connections by workspace: a repository and key, or the error opening it raises."""

    def __init__(self, found: dict[UUID, tuple[str, SecretStr] | Exception] | None = None) -> None:
        self.found = found or {}
        self.listed: list[WorkspaceRow] | StoreError = [SHOP, CAFE]
        self.end_dates: dict[UUID, datetime] = {}
        self.opened: list[UUID] = []

    async def connection(self, workspace_id: UUID) -> tuple[str, SecretStr] | None:
        self.opened.append(workspace_id)
        got = self.found.get(workspace_id)
        if isinstance(got, Exception):
            raise got
        return got

    async def ends(self, workspace_id: UUID) -> datetime | None:
        return self.end_dates.get(workspace_id)

    async def workspaces(self) -> list[WorkspaceRow]:
        if isinstance(self.listed, StoreError):
            raise self.listed
        return self.listed


def _events(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    err = capsys.readouterr().err
    assert VAULT_KEY.get_secret_value() not in err  # never the key itself
    assert START_KEY.get_secret_value() not in err
    return [json.loads(raw) for raw in err.splitlines() if raw.startswith("{")]


def _github(events: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(e["event"], e["workspace"]) for e in events if e["event"].startswith("github_")]


# ---- the rule


def test_the_vaulted_connection_wins_with_its_own_repository(capsys: pytest.CaptureFixture[str]) -> None:
    keys = GitHubKeys(START_KEY, FakeVault({SHOP.workspace_id: ("acme/shop-site", VAULT_KEY)}))
    read = asyncio.run(keys.for_workspace(SHOP, "acme/old-repo", use="product documents"))
    asyncio.run(keys.for_workspace(SHOP, "acme/old-repo", use="product documents"))  # said once only
    assert read is not None
    assert (read.key, read.repo, read.source) == (VAULT_KEY, "acme/shop-site", "vault")
    events = _events(capsys)
    assert _github(events) == [("github_key_chosen", "shop")]
    assert events[-1]["what"] == (
        "GitHub is read for shop (product documents) with the key of its GitHub connection in the vault."
    )


def test_without_a_connection_the_start_key_reads_the_saved_repository(
    capsys: pytest.CaptureFixture[str],
) -> None:
    keys = GitHubKeys(START_KEY, FakeVault())
    read = asyncio.run(keys.for_workspace(SHOP, "acme/shop", use="Built with panel"))
    assert read is not None
    assert (read.key, read.repo, read.source) == (START_KEY, "acme/shop", "start")
    assert "--github-token-env" in _events(capsys)[-1]["what"]


def test_with_neither_it_is_not_connected_and_says_where_to_connect(
    capsys: pytest.CaptureFixture[str],
) -> None:
    keys = GitHubKeys(None, FakeVault())
    assert keys.possible  # a vault: GitHub can still be connected on the page
    assert asyncio.run(keys.for_workspace(SHOP, "acme/shop", use="product documents")) is None
    (line,) = [e for e in _events(capsys) if e["event"] == "github_not_connected"]
    assert line["next"].startswith("Connect GitHub for shop on Customize, Connectors to load its product")
    assert not GitHubKeys().possible


def test_a_change_of_key_is_said_again(capsys: pytest.CaptureFixture[str]) -> None:
    vault = FakeVault()
    keys = GitHubKeys(None, vault)
    asyncio.run(keys.for_workspace(SHOP, None, use="product documents"))
    vault.found[SHOP.workspace_id] = ("acme/shop", VAULT_KEY)  # connected on the page meanwhile
    asyncio.run(keys.for_workspace(SHOP, None, use="product documents"))
    assert _github(_events(capsys)) == [("github_not_connected", "shop"), ("github_key_chosen", "shop")]


@pytest.mark.parametrize(
    "error",
    [
        StoreError(StoreErrorCode.UNAVAILABLE, "down"),
        BrokerError(BrokerErrorCode.MISSING, "no github credential is saved"),
    ],
)
def test_a_vault_that_cannot_be_read_falls_back_to_the_start_key(
    error: Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    keys = GitHubKeys(START_KEY, FakeVault({SHOP.workspace_id: error}))
    read = asyncio.run(keys.for_workspace(SHOP, "acme/shop", use="product documents"))
    assert read is not None
    assert read.source == "start"
    events = _events(capsys)
    (warned,) = [e for e in events if e["event"] == "github_vault_unread"]
    assert warned["level"] == "warning"


def test_an_odd_repository_name_in_a_connection_is_never_sent_to_github() -> None:
    keys = GitHubKeys(None, FakeVault({SHOP.workspace_id: ("../../etc", VAULT_KEY)}))
    assert asyncio.run(keys.for_workspace(SHOP, None, use="product documents")) is None


def test_every_key_lists_repositories_and_a_vault_down_leaves_the_start_key(
    capsys: pytest.CaptureFixture[str],
) -> None:
    other = SecretStr("github_pat_" + "o" * 70)
    vault = FakeVault({SHOP.workspace_id: ("acme/shop", VAULT_KEY), CAFE.workspace_id: ("acme/cafe", other)})
    assert asyncio.run(GitHubKeys(START_KEY, vault).keys()) == [VAULT_KEY, other, START_KEY]
    vault.listed = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    assert asyncio.run(GitHubKeys(START_KEY, vault).keys()) == [START_KEY]
    assert ("github_vault_unread", "all") in _github(_events(capsys))
    assert asyncio.run(GitHubKeys().keys()) == []


# ---- "Built with" through the vault


def test_built_with_reads_the_connections_repository_with_its_key() -> None:
    world, seen = World(), []

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["Authorization"])
        return world.serve(request)

    async def saved() -> dict[str, str]:
        return {}  # added before GitHub was connected: no repository saved for it

    vault = FakeVault({SHOP.workspace_id: (REPO, VAULT_KEY)})
    laptop = LaptopProfiles(GitHubKeys(None, vault), saved, Clock(), httpx.MockTransport(serve))
    checked = asyncio.run(laptop.profile(SHOP))
    assert checked is not None
    assert checked.profile.repo == REPO
    assert set(seen) == {f"Bearer {VAULT_KEY.get_secret_value()}"}
    with pytest.raises(NotConnectedError):  # no connection, no start key
        asyncio.run(laptop.profile(CAFE))


def test_built_with_with_the_start_key_and_no_saved_repository_has_no_repository() -> None:
    async def saved() -> dict[str, str]:
        return {}

    laptop = LaptopProfiles(GitHubKeys(START_KEY), saved, Clock())
    assert asyncio.run(laptop.profile(SHOP)) is None


# ---- the repository list through every key


class FakeSwitches:
    """The laptop's workspaces, as ``LaptopAdding`` uses them."""

    def __init__(self) -> None:
        self.added: list[tuple[str, str | None]] = []

    async def repos_in_use(self) -> dict[str, str]:
        return {"cafe": "acme/cafe"}

    async def add_workspace(self, name: str, repo: str | None) -> Added:
        self.added.append((name, repo))
        return Added(LifecycleVerdict.DONE)

    async def active(self) -> list[WorkspaceRow]:
        return [SHOP, CAFE]


def _lister(by_key: dict[str, list[str] | int]) -> httpx.MockTransport:
    def serve(request: httpx.Request) -> httpx.Response:
        found = by_key[request.headers["Authorization"].removeprefix("Bearer ")]
        if isinstance(found, int):
            return httpx.Response(found)
        return httpx.Response(200, json=[{"full_name": name} for name in found])

    return httpx.MockTransport(serve)


def _adding(keys: GitHubKeys, transport: httpx.MockTransport) -> tuple[LaptopAdding, FakeSwitches]:
    switches = FakeSwitches()
    return LaptopAdding(switches, keys, transport), switches  # type: ignore[arg-type]  # the parts it uses


def test_the_list_joins_every_keys_repositories_and_skips_one_that_fails() -> None:
    vault = FakeVault({SHOP.workspace_id: ("acme/shop", VAULT_KEY)})
    transport = _lister(
        {VAULT_KEY.get_secret_value(): ["acme/shop", "acme/Cafe"], START_KEY.get_secret_value(): 401}
    )
    adding, switches = _adding(GitHubKeys(START_KEY, vault), transport)
    assert adding.connected
    listed = {o.repo: o.used_by for o in asyncio.run(adding.repos())}
    assert listed == {"acme/shop": None, "acme/Cafe": "cafe"}
    assert asyncio.run(adding.add("Shop two", "ACME/SHOP")).verdict is LifecycleVerdict.DONE
    assert switches.added == [("Shop two", "acme/shop")]  # spelled as GitHub spells it
    assert asyncio.run(adding.active()) == [SHOP, CAFE]


def test_the_list_fails_only_when_every_key_fails() -> None:
    transport = _lister({START_KEY.get_secret_value(): 401})
    adding, _ = _adding(GitHubKeys(START_KEY), transport)
    with pytest.raises(SourceError):
        asyncio.run(adding.repos())


def test_with_no_key_connected_the_list_is_not_connected_and_a_repository_is_refused() -> None:
    adding, switches = _adding(GitHubKeys(None, FakeVault()), _lister({}))
    with pytest.raises(NotConnectedError):
        asyncio.run(adding.repos())
    assert asyncio.run(adding.add("Shop", "acme/shop")).verdict is LifecycleVerdict.REPO_NOT_COVERED
    assert asyncio.run(adding.add("Shop", None)).verdict is LifecycleVerdict.DONE
    assert switches.added == [("Shop", None)]


# ---- the product documents' job at start


class _Wiring:
    """The connections' wiring, as the job is hooked to it."""

    def __init__(self) -> None:
        self.listeners: list[Any] = []

    def on_change(self, listener: Any) -> None:
        self.listeners.append(listener)


class _Shelves:
    """The laptop's parts the job is built with (not called here)."""

    async def repos_in_use(self) -> dict[str, str]:
        return {}

    async def knowledge(self, workspace: WorkspaceRow) -> Any:
        raise AssertionError("not read at start")


async def _open() -> bool:
    return True


def _docs(listed: dict[str, tuple[str, ...]], switches: Any, keys: GitHubKeys, wiring: Any) -> Any:
    return dashboard._product_docs(
        listed, WorkspaceDirectory([SHOP]), switches, keys, wiring,
        clock=Clock(), transport=None, meaning=None, allowed=_open,
    )  # fmt: skip


LISTED: dict[str, tuple[str, ...]] = {"shop": ("README.md",)}


def test_listed_documents_with_github_connectable_are_woken_by_every_connection_change() -> None:
    wiring = _Wiring()
    docs = _docs(LISTED, _Shelves(), GitHubKeys(None, FakeVault()), wiring)
    assert isinstance(docs, KnowledgeSync)
    assert wiring.listeners == [docs.wake]
    assert isinstance(_docs(LISTED, _Shelves(), GitHubKeys(START_KEY), None), KnowledgeSync)  # no wiring


def test_listed_documents_with_no_way_to_read_github_say_how_to_connect_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _docs(LISTED, None, GitHubKeys(START_KEY), _Wiring()) is None
    assert _docs(LISTED, _Shelves(), GitHubKeys(), _Wiring()) is None
    assert "Connect GitHub on Customize, Connectors" in capsys.readouterr().out
    assert _docs({}, _Shelves(), GitHubKeys(START_KEY), None) is None  # nothing listed: nothing said
    assert capsys.readouterr().out == ""


# ---- the chat's failed build log (G27): each workspace's own key, never another's

CAFE_KEY = SecretStr("github_pat_" + "c" * 70)


def _both() -> dict[UUID, tuple[str, SecretStr] | Exception]:
    return {SHOP.workspace_id: (log_world.REPO, VAULT_KEY), CAFE.workspace_id: (log_world.REPO, CAFE_KEY)}


async def _no_saved() -> dict[str, str]:
    return {}  # added before GitHub was connected: no repository saved


async def _saved_shop() -> dict[str, str]:
    return {"shop": log_world.REPO}


def _ran(text: Awaitable[str]) -> str:
    async def go() -> str:
        return await text

    return asyncio.run(go())


def _chat_with_logs(
    keys: GitHubKeys, model: Script, transport: httpx.MockTransport, looks: list[tuple[str, str, str]]
) -> chat_tools.SwitchedChat:
    logs = chat_tools.BuildLogs(keys, lambda: [SHOP, CAFE], _no_saved, transport)

    def build(found: Standing) -> chat_tools.ToolSet:
        return chat_tools.tools_for(
            load_registry(PLUGINS), PLUGINS, logs, {}, lambda: log_world.NOW, standing=found
        )

    async def standing() -> Standing:
        return Standing(states={(Kind.CONNECTOR, "github"): State.ON}, pending=())

    async def inspect(workspace: str, tool: str, choice: str) -> None:
        looks.append((workspace, tool, choice))

    return chat_tools.SwitchedChat(
        model, chat_tools.Switched(build=build, standing=standing), inspect, model_id="local-gemma"
    )


def _keys_sent(world: log_world.LogWorld) -> set[str]:
    return {r.headers["Authorization"] for r in world.seen if r.url.host != log_world.LOG_HOST}


def test_a_chat_in_one_workspace_never_uses_another_workspaces_key(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = log_world.LogWorld()
    model = Script(block("failed_build_log", "cafe"), block("failed_build_log", "shop"), "The sum test.")
    looks: list[tuple[str, str, str]] = []
    chat = _chat_with_logs(
        GitHubKeys(START_KEY, FakeVault(_both())), model, httpx.MockTransport(world.serve), looks
    )
    reply = asyncio.run(chat.ask("Why is the build red?", "facts", "shop"))
    assert reply.used == ("Build log: shop",)  # the cafe's log was refused in the shop's chat
    assert "'cafe' is not allowed. Allowed: shop." in model.sent[1][-1]["content"]
    assert _keys_sent(world) == {f"Bearer {VAULT_KEY.get_secret_value()}"}  # the shop's own key only
    assert looks == []
    chosen = [e for e in _events(capsys) if e["event"] == "github_key_chosen"]
    assert [(e["workspace"], e["use"]) for e in chosen] == [("shop", "failed build log")]


def test_the_boards_recorded_look_reads_each_workspace_with_its_own_key() -> None:
    world = log_world.LogWorld()
    model = Script(block("failed_build_log", "cafe"), "The cafe's test fails.")
    looks: list[tuple[str, str, str]] = []
    chat = _chat_with_logs(
        GitHubKeys(None, FakeVault(_both())), model, httpx.MockTransport(world.serve), looks
    )
    asyncio.run(chat.ask("Look inside the cafe's build.", "facts", None))
    assert looks == [("cafe", "failed_build_log", "cafe")]  # written down before it was read
    assert _keys_sent(world) == {f"Bearer {CAFE_KEY.get_secret_value()}"}


def test_a_workspace_with_github_not_connected_is_told_where_to_connect_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = log_world.LogWorld()
    model = Script(block("failed_build_log", "shop"), "Not connected.")
    chat = _chat_with_logs(GitHubKeys(None, FakeVault()), model, httpx.MockTransport(world.serve), [])
    asyncio.run(chat.ask("Why is the build red?", "facts", "shop"))
    assert chat_tools.NOT_CONNECTED.format(project="shop") in model.sent[1][-1]["content"]
    assert world.seen == []  # nothing read
    said = [(e["event"], e["use"]) for e in _events(capsys) if e["event"].startswith("github_")]
    assert said == [("github_not_connected", "failed build log")]


def test_a_vault_that_cannot_be_read_falls_back_to_the_start_key_for_the_log() -> None:
    vault = FakeVault({SHOP.workspace_id: StoreError(StoreErrorCode.UNAVAILABLE, "down")})
    world = log_world.LogWorld()
    logs = chat_tools.BuildLogs(
        GitHubKeys(START_KEY, vault), lambda: [SHOP], _saved_shop, httpx.MockTransport(world.serve)
    )
    tool = chat_tools.build_log_tool(logs, lambda: log_world.NOW)
    assert tool is not None
    assert _ran(tool.run("shop")).startswith(f"Project: shop ({log_world.REPO})")
    assert _keys_sent(world) == {f"Bearer {START_KEY.get_secret_value()}"}
