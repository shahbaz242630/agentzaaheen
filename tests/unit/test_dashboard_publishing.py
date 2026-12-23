"""Publishing on the dashboard: looked at every two minutes, wired by the manifest."""

from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.net.github_publish import ROUTES
from agentzaaheen.core.registry import Registry, load_registry
from agentzaaheen.core.store import StoreError, StoreErrorCode, WorkspaceRow
from tests.unit.test_api_publishing import Desk
from tools.dashboard_publishing import PublishLooks, publish_endpoints

PLUGINS = Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins"


def test_the_manifest_gives_the_closed_list_and_without_it_there_is_none() -> None:
    assert frozenset(publish_endpoints(load_registry(PLUGINS)) or ()) == ROUTES
    assert publish_endpoints(Registry()) is None


class _Directory:
    def __init__(self, *names: str) -> None:
        self.rows = [WorkspaceRow(workspace_id=uuid4(), slug=n, name=n) for n in names]

    def all(self) -> list[WorkspaceRow]:
        return self.rows


def test_one_project_that_fails_never_stops_the_look_at_the_others(
    capsys: pytest.CaptureFixture[str],
) -> None:
    directory, desk = _Directory("one", "two", "three"), Desk()
    failures = {
        directory.rows[0].workspace_id: StoreError(StoreErrorCode.UNAVAILABLE, "made up"),
        directory.rows[1].workspace_id: RuntimeError("made up"),
    }

    async def settle(workspace_id: UUID) -> int:
        if workspace_id in failures:
            raise failures[workspace_id]
        return 2

    desk.results.settle = settle  # type: ignore[method-assign]
    assert asyncio.run(PublishLooks(desk.publishing, directory).tick()) == 2
    said = capsys.readouterr().err
    assert said.count("publish_look_failed") == 2
    assert "store.unavailable" in said


def test_it_looks_again_and_again_until_the_dashboard_stops() -> None:
    desk = Desk()

    async def body() -> int:
        looks = PublishLooks(desk.publishing, _Directory("one"), every_s=0)
        await looks.close()  # never started: nothing to stop
        await looks.start()
        while len(desk.results.calls) < 3:
            await asyncio.sleep(0)
        await looks.close()
        done = len(desk.results.calls)
        await asyncio.sleep(0)
        return len(desk.results.calls) - done

    assert asyncio.run(body()) == 0
