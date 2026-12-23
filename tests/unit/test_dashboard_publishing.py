"""Publishing on the dashboard: held in standby, looked at every two minutes, wired by the manifest."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.net.github_publish import ROUTES
from agentzaaheen.core.policy.publishing import NotNow
from agentzaaheen.core.registry import Registry, load_registry
from agentzaaheen.core.store import StoreError, StoreErrorCode, WorkspaceRow
from tests.fixtures.principals import ADMIN
from tests.unit.test_api_publishing import Desk
from tools.dashboard_publishing import PublishLooks, StandbyPublishing, publish_endpoints
from tools.dashboard_standby import Standby

PLUGINS = Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins"
HERE, REVIEW = uuid4(), uuid4()


def test_the_manifest_gives_the_closed_list_and_without_it_there_is_none() -> None:
    assert frozenset(publish_endpoints(load_registry(PLUGINS)) or ()) == ROUTES
    assert publish_endpoints(Registry()) is None


@pytest.mark.parametrize("held", [True, False])
def test_in_standby_nothing_is_signed_published_or_looked_for(tmp_path: Path, held: bool) -> None:
    file = tmp_path / "standby"
    if held:
        file.write_text("", encoding="utf-8")
    desk = Desk()

    async def body() -> tuple[Any, ...]:
        both = StandbyPublishing(desk, Standby(file))
        assert await both.publisher() is desk.control  # the set-up is never held: it publishes nothing
        publishing = await both.publishing()
        assert publishing.may_publish(ADMIN)
        assert len(await publishing.listed(HERE)) == 1
        assert not isinstance(await publishing.preview(HERE, REVIEW, ADMIN), NotNow)
        return (
            await publishing.options(HERE, REVIEW, "d", ADMIN),
            (await publishing.publish(HERE, REVIEW, "d", {}, principal=ADMIN)).code,
            await publishing.settle(HERE),
        )

    options, code, settled = asyncio.run(body())
    if held:
        assert isinstance(options, NotNow)
        assert (options.code, code, settled) == ("publish.standby", "publish.standby", 0)
        assert desk.results.calls == []
    else:
        assert (options, code, settled) == ({"challenge": "x"}, "publish.opened", 1)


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
