"""What a person approved for a project is what its agents and its knowledge use, before any file (0078)."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

import pytest

from agentzaaheen.core.store import StoreError, StoreErrorCode, WorkspaceRow
from tools import dashboard_setup
from tools.dashboard_ask import LaptopAsk
from tools.dashboard_knowledge import LaptopKnowledge, _wanted

EVA = WorkspaceRow(UUID(int=77), "eva", "Eva")
SAGE = WorkspaceRow(UUID(int=78), "sage", "Sage")


def ask(approved: dict[str, str] | None) -> LaptopAsk:
    async def brief(workspace: WorkspaceRow) -> str | None:
        return None if approved is None else approved.get(workspace.slug)

    nothing: Any = None
    return LaptopAsk(
        nothing, None, nothing, clock=nothing,
        briefs=lambda slug: f"the file of {slug}", approved_brief=brief,
    )  # fmt: skip


def test_an_agent_starts_from_its_own_projects_approved_brief() -> None:
    desk = ask({"eva": "Approved words."})
    assert asyncio.run(desk._brief(EVA)) == "Approved words."
    assert asyncio.run(desk._brief(SAGE)) == "the file of sage"  # nothing approved there: its file


def test_the_approved_documents_come_before_the_list() -> None:
    async def approved(workspace: WorkspaceRow) -> tuple[str, ...] | None:
        return {"eva": ("docs/about.md",), "none": ()}.get(workspace.slug)

    listed = {"eva": ("README.md",), "sage": ("README.md",), "none": ("README.md",)}
    none = WorkspaceRow(UUID(int=79), "none", "None")

    async def body() -> None:
        assert await _wanted(EVA, listed, approved) == ("docs/about.md",)
        assert await _wanted(SAGE, listed, approved) == ("README.md",)
        assert await _wanted(none, listed, approved) == ()  # approved with no documents: none are read
        assert await _wanted(SAGE, {}, approved) is None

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
