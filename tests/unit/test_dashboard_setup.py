"""What a person approved for a project is what its agents and its knowledge use, before any file (0078)."""

from __future__ import annotations

import asyncio
from datetime import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.runner.brief import ProjectBrief
from agentzaaheen.core.scheduler.start_times import Start
from agentzaaheen.core.store import StoreError, StoreErrorCode, WorkspaceRow
from agentzaaheen.plugins import roles
from tools import dashboard_setup
from tools.dashboard_ask import LaptopAsk
from tools.dashboard_knowledge import LaptopKnowledge, wanted_documents

EVA = WorkspaceRow(UUID(int=77), "eva", "Eva")
SAGE = WorkspaceRow(UUID(int=78), "sage", "Sage")


def ask(approved: dict[str, ProjectBrief] | None) -> LaptopAsk:
    async def brief(workspace: WorkspaceRow) -> ProjectBrief | None:
        return None if approved is None else approved.get(workspace.slug)

    nothing: Any = None
    return LaptopAsk(
        nothing, None, nothing, clock=nothing,
        briefs=lambda slug: f"the file of {slug}", approved_brief=brief,
    )  # fmt: skip


def test_an_agent_starts_from_its_own_projects_approved_brief() -> None:
    approved = ProjectBrief("Approved words.", ("Maps",), ("Walls",))
    desk = ask({"eva": approved})
    assert asyncio.run(desk._brief(EVA)) == approved
    assert asyncio.run(desk._brief(SAGE)) == "the file of sage"  # nothing approved there: its file


def test_the_approved_documents_come_before_the_list() -> None:
    async def approved(workspace: WorkspaceRow) -> tuple[str, ...] | None:
        return {"eva": ("docs/about.md",), "none": ()}.get(workspace.slug)

    listed = {"eva": ("README.md",), "sage": ("README.md",), "none": ("README.md",)}
    none = WorkspaceRow(UUID(int=79), "none", "None")

    async def body() -> None:
        assert await wanted_documents(EVA, listed, approved) == ("docs/about.md",)
        assert await wanted_documents(SAGE, listed, approved) == ("README.md",)
        assert await wanted_documents(none, listed, approved) == ()  # approved with none: none are read
        assert await wanted_documents(SAGE, {}, approved) is None

    asyncio.run(body())


@pytest.mark.parametrize(("slug", "overview"), [("eva", "docs/about.md"), ("sage", None)])
def test_the_first_approved_document_is_the_overview(slug: str, overview: str | None) -> None:
    seen: list[Any] = []

    class Rows:
        async def search(self, question: str, **how: Any) -> list[Any]:
            seen.append(how["overview"])
            return []

    async def rows(workspace: WorkspaceRow) -> Any:
        return Rows()

    async def approved(workspace: WorkspaceRow) -> tuple[str, ...] | None:
        return ("docs/about.md",) if workspace.slug == "eva" else None

    workspace = EVA if slug == "eva" else SAGE
    asyncio.run(LaptopKnowledge(rows, approved=approved).search(workspace, "What is it?"))
    assert seen == [overview]


def test_a_setup_that_cannot_be_read_is_said_and_never_taken_for_none(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Down:
        def __init__(self, scope: object) -> None: ...

        async def get(self) -> None:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    class Db:
        def scoped(self, *_: object) -> None: ...

    class Switches:
        async def database(self) -> Db:
            return Db()

    monkeypatch.setattr(dashboard_setup, "ProjectSetups", Down)
    nothing: Any = None
    switches: Any = Switches()
    setups = dashboard_setup.LaptopSetups(switches, nothing, clock=nothing)
    with pytest.raises(StoreError):
        asyncio.run(setups.brief(EVA))
    with pytest.raises(StoreError):
        asyncio.run(setups.documents(EVA))
    assert "project_setup_unread" in capsys.readouterr().err


ON, OFF = uuid4(), uuid4()


class Install:
    """Each project's own rows, read only through a handle for that project."""

    def __init__(self) -> None:
        self.on = {EVA.workspace_id: False, SAGE.workspace_id: True, SHUT.workspace_id: False}

    async def database(self) -> Any:
        return self

    def scoped(self, _tenant: UUID, workspace_id: UUID) -> UUID:
        return workspace_id


SHUT = WorkspaceRow(UUID(int=80), "shut", "Shut")
STARTS = {EVA.workspace_id: time(19, 0), SAGE.workspace_id: time(20, 0), SHUT.workspace_id: time(5, 0)}


def installed(monkeypatch: pytest.MonkeyPatch, **more: Any) -> dashboard_setup.LaptopSetups:
    install = Install()

    class Agents:
        def __init__(self, scope: UUID) -> None:
            self.scope = scope

        async def settings(self) -> Any:
            return SimpleNamespace(enabled=install.on[self.scope])

        async def agents(self) -> list[Any]:
            return [SimpleNamespace(agent_id=ON, enabled=True), SimpleNamespace(agent_id=OFF, enabled=False)]

    class Schedules:
        def __init__(self, scope: UUID) -> None:
            self.at = STARTS[scope]

        async def scheduled(self) -> list[Any]:
            off = SimpleNamespace(agent_id=OFF, schedule_time=time(3, 0), schedule_days=127)
            return [SimpleNamespace(agent_id=ON, schedule_time=self.at, schedule_days=127), off]

    class Chains:
        def __init__(self, scope: UUID) -> None:
            self.scope = scope

        async def scheduled(self) -> list[Any]:
            one = SimpleNamespace(schedule_time=time(6, 0), schedule_days=1, steps=(ON, OFF))
            return [one] if self.scope == SAGE.workspace_id else []

    monkeypatch.setattr(dashboard_setup, "AgentRows", Agents)
    monkeypatch.setattr(dashboard_setup, "AgentSchedules", Schedules)
    monkeypatch.setattr(dashboard_setup, "AgentChains", Chains)
    switches: Any = install
    library = load_roles(Path(roles.__file__).parent)
    nothing: Any = None
    return dashboard_setup.LaptopSetups(
        switches, library, clock=nothing, workspaces=lambda: [EVA, SAGE, SHUT], **more
    )


def test_a_setup_sees_what_really_starts_in_every_project(monkeypatch: pytest.MonkeyPatch) -> None:
    around = asyncio.run(installed(monkeypatch).around(EVA))
    # Its own agents count though it is still off; agents that are off and other projects that are off do not.
    assert around.starts == {
        EVA.workspace_id: [Start(time(19, 0), 127)],
        SAGE.workspace_id: [Start(time(20, 0), 127), Start(time(6, 0), 1), Start(time(6, 20), 1)],
    }
    assert around.unserved == {}  # nothing said about connections that were not looked at


@pytest.mark.parametrize(
    ("status", "paid", "unserved"),
    [
        ({}, False, {"support-triage": "mailbox", "revenue-tracker": "payments"}),
        ({"gmail": "disconnected"}, True, {"support-triage": "mailbox"}),
        ({"outlook": "live"}, None, {}),  # None: payments could not be checked, so it is not said
        ({"gmail": "failing"}, True, {}),
    ],
)
def test_the_real_roles_with_nothing_to_work_on_are_named(
    monkeypatch: pytest.MonkeyPatch, status: dict[str, str], paid: bool | None, unserved: dict[str, str]
) -> None:
    async def statuses(workspace: WorkspaceRow) -> dict[str, str]:
        return (
            status if workspace == EVA else {"gmail": "live"}
        )  # another project's mailbox is not this one's

    async def payments(_: WorkspaceRow) -> bool | None:
        return paid

    around = asyncio.run(installed(monkeypatch, statuses=statuses, payments=payments).around(EVA))
    assert around.unserved == unserved
