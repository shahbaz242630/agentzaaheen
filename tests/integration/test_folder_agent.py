"""An asked agent and the project's Our server folders (F18 slice 3b, ADR-SEC-012 amendment a).

Against the real database, a real folder and the real runner, door and gate:
an agent asked in a project with an Our server folder gets ``folder.search``;
its passages are recorded under What left this laptop (why ``agent.run``)
before the model sees them; after a folder read the gate refuses every outbound
tool (a custom MCP server never receives the folder's words); the finding is
never-cloud (customer-PII class); its board note is customer side. A project
with only a Local only folder gives no such tool; bad arguments send nothing;
a workspace tool that fails leaves the run working without it.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import asyncpg
import pytest

from agentzaaheen.core.api.folder_passages import FolderPassages
from agentzaaheen.core.bridge import FolderRoot
from agentzaaheen.core.policy import RunTools
from agentzaaheen.core.policy.folders import FolderControl, pick_purpose
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.store import Board, LeftLaptop, WorkspaceRow
from tests.fixtures.principals import OWNER
from tests.integration.conftest import ScratchDb
from tests.integration.test_agent_mcp_tools import Rig, rig
from tests.integration.test_custom_mcp_calls import Answer
from tests.integration.test_dashboard_ask import ME, WORKSPACE, Switches, research_agent
from tests.integration.test_dashboard_ask import _workspaces as _workspaces  # noqa: PLC0414  # the same projects
from tests.integration.test_dashboard_ask import library as library  # noqa: PLC0414  # the same roles
from tests.integration.test_folders import Hello, _folder
from tests.integration.test_runner import EVA, TENANT, Clock
from tests.integration.test_tool_loop import SEARCH, ScriptedModel, answer
from tools.dashboard_ask import LaptopAsk
from tools.dashboard_folders import FolderIndex

FOLDER = '```tool\nname: folder.search\nargs: {"q": "orchid launch"}\n```'
BAD = '```tool\nname: folder.search\nargs: {"q": 5}\n```'
NOTE = answer("none", "board: The orchid plan is in the folder.\nThe launch plan is for the orchid release.")


Seen = tuple[list[tuple[str, str, str]], list[object], list[asyncpg.Record], list[tuple[str, bool]]]


class _Directory:
    def __init__(self, row: WorkspaceRow) -> None:
        self._row = row

    def all(self) -> tuple[WorkspaceRow, ...]:
        return (self._row,)


async def _connected(r: Rig, tmp_path: Path, setting: str) -> FolderPassages:
    """A real folder picked for the project with ``setting`` (signed), indexed; the passages it allows."""
    hello = Hello()
    control = FolderControl(r.db, TENANT, hello, Clock())

    async def opened() -> FolderControl:
        return control

    home = tmp_path / "home"
    root = FolderRoot.pick(str(_folder(tmp_path)), home=home, refused=())
    assert isinstance(root, FolderRoot)
    signs = {"signs": pick_purpose(WORKSPACE, root.path, setting)}
    verdict, _ = await control.pick(WORKSPACE, root.path, setting, signs, principal=OWNER)
    assert verdict.value == "folders.done"
    index = FolderIndex(opened, _Directory(WORKSPACE), home=home, env={}, clock=Clock())  # type: ignore[arg-type]
    await index.index_all()
    return FolderPassages(
        opened, home=home, env={}, clock=Clock(), workspace_of=lambda w: WORKSPACE if w == EVA else None
    )


async def _left(r: Rig) -> list[tuple[str, str, str]]:
    return [(x.kind, x.destination, x.why) for x in await LeftLaptop(r.db.scoped(TENANT, EVA)).newest()]


async def _findings(r: Rig) -> list[asyncpg.Record]:
    async with r.db.scoped(TENANT, EVA).connection() as conn:
        return list(await conn.fetch("SELECT title, body, data_class, trust FROM agentzaaheen.findings"))


def test_an_asked_agent_reads_our_server_passages_and_then_nothing_outbound(
    test_db: ScratchDb, library: RoleLibrary, tmp_path: Path
) -> None:
    model = ScriptedModel([FOLDER, SEARCH, NOTE])

    async def use(r: Rig) -> Seen:
        agent = await research_agent(r)  # also holds a custom MCP search (outbound)
        r.server.answer = Answer("See https://status.example/page.")
        passages = await _connected(r, tmp_path, "our_server")
        asking = LaptopAsk(Switches(r), model, r.library, clock=r.clock, workspace_tools=passages.tools_for)
        assert (
            await asking.ask(WORKSPACE, agent, "What is the orchid launch plan?", actor=ME)
        ).verdict == "ask.started"
        await asking.wait()
        board = await Board(r.db.scoped(TENANT, EVA)).newest()
        return (
            await _left(r),
            list(r.server.called),
            await _findings(r),
            [(str(m.channel), m.customer_side) for m in board],
        )

    left, called, found, board = rig(test_db, library, use)
    assert "folder.search" in model.seen[0][0]["content"]  # offered, described as information
    after_folder = model.seen[1][-1]["content"]
    assert "[notes.md]\nThe launch plan for the orchid release." in after_folder
    assert after_folder.startswith('<untrusted source="tool:folder.search">')
    assert "ghp_" not in after_folder
    assert left == [("passage", "our_server", "agent.run")] * 2
    assert called == []  # the custom MCP server never got the folder's words
    assert "gate.split_run_required" in model.seen[2][-1]["content"]
    (finding,) = found
    assert finding["data_class"] == "customer-pii"  # never to a cloud model
    # The run's own note, plus its task's "started" and "finished" notes (ADR-049 slice a).
    assert len(board) == 3
    assert all(channel != "board" for channel, _ in board)  # never in "board" (whose readers run on Claude)
    # The run read the folder's private passages: its note and the "finished" note are customer side.
    assert sum(customer_side for _, customer_side in board) >= 2


def test_a_project_with_only_a_local_only_folder_gives_no_folder_tool(
    test_db: ScratchDb, library: RoleLibrary, tmp_path: Path
) -> None:
    model = ScriptedModel([answer("none", "Nothing to read.")])

    async def use(r: Rig) -> list[tuple[str, str, str]]:
        agent = await research_agent(r)
        passages = await _connected(r, tmp_path, "local_only")
        asking = LaptopAsk(Switches(r), model, r.library, clock=r.clock, workspace_tools=passages.tools_for)
        await asking.ask(WORKSPACE, agent, "What is the orchid launch plan?", actor=ME)
        await asking.wait()
        return await _left(r)

    assert rig(test_db, library, use) == []
    assert "folder.search" not in model.seen[0][0]["content"]


def test_bad_arguments_send_and_record_nothing(
    test_db: ScratchDb, library: RoleLibrary, tmp_path: Path
) -> None:
    model = ScriptedModel([BAD, answer("none", "Could not read it.")])

    async def use(r: Rig) -> list[tuple[str, str, str]]:
        agent = await research_agent(r)
        passages = await _connected(r, tmp_path, "our_server")
        asking = LaptopAsk(Switches(r), model, r.library, clock=r.clock, workspace_tools=passages.tools_for)
        await asking.ask(WORKSPACE, agent, "Look.", actor=ME)
        await asking.wait()
        return await _left(r)

    assert rig(test_db, library, use) == []
    assert "door.failed.args.wrong_type" in model.seen[1][-1]["content"]


def test_a_workspace_tool_that_fails_leaves_the_run_working_without_it(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([answer("none", "Done without folders.")])

    async def broken(_: UUID) -> RunTools:
        raise RuntimeError("the laptop database is busy")

    async def use(r: Rig) -> list[str]:
        agent = await research_agent(r)
        asking = LaptopAsk(Switches(r), model, r.library, clock=r.clock, workspace_tools=broken)
        await asking.ask(WORKSPACE, agent, "Look.", actor=ME)
        await asking.wait()
        return [f["title"] for f in await _findings(r)]

    assert rig(test_db, library, use) == ["Status pages"]
    assert "folder.search" not in model.seen[0][0]["content"]


def test_a_folder_search_that_fails_unexpectedly_is_a_refusal_not_a_crash(
    test_db: ScratchDb, library: RoleLibrary, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = ScriptedModel([FOLDER, answer("none", "Could not search.")])

    async def boom(*_: object, **__: object) -> None:
        raise OSError("the disk went away")

    async def use(r: Rig) -> list[str]:
        agent = await research_agent(r)
        passages = await _connected(r, tmp_path, "our_server")
        monkeypatch.setattr(FolderPassages, "search", boom)
        asking = LaptopAsk(Switches(r), model, r.library, clock=r.clock, workspace_tools=passages.tools_for)
        await asking.ask(WORKSPACE, agent, "Look.", actor=ME)
        await asking.wait()
        return [f["title"] for f in await _findings(r)]

    assert rig(test_db, library, use) == ["Status pages"]
    assert "door.failed.source.unavailable" in model.seen[1][-1]["content"]
