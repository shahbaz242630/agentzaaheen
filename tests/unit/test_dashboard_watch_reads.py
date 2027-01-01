"""Monitoring's tools for an asked or scheduled run: its own project's newest reads, never a false "fine".

Two made-up projects with different set-ups: ``acme`` is on the start's lists (uptime, Healthchecks,
domains, a target); ``bolt`` connected its services on the Customize page. ``cord`` has nothing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from agentzaaheen.core.api.connector_reads import Statuses
from agentzaaheen.core.api.live import LivePortfolio
from agentzaaheen.core.api.sample import SamplePortfolio
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.policy import RunTools
from agentzaaheen.core.runner import Runner
from agentzaaheen.core.sdk import (
    CardRecipe,
    CheckStatus,
    Expect,
    ExpiryCheck,
    ExpiryKind,
    ExpiryReport,
    HeartbeatCheck,
    HeartbeatReport,
    SiteCheck,
    TargetStanding,
    ToolLevel,
    UptimeReport,
    WrongRequestError,
)
from agentzaaheen.core.store import AgentRow, StoreError, StoreErrorCode, WorkspaceRow
from tools.dashboard import _held_by, _workspace_tools, agent_tools
from tools.dashboard_monitoring import MONITORING_TOOLS, DatesWatch, LaptopMonitoring
from tools.dashboard_watch_reads import WatchReads

NOW = datetime(2026, 12, 30, 5, 0, tzinfo=UTC)
ACME = WorkspaceRow(UUID(int=1), "acme", "Acme")
BOLT = WorkspaceRow(UUID(int=2), "bolt", "Bolt")
CORD = WorkspaceRow(UUID(int=3), "cord", "Cord")
UPTIME_CARD = CardRecipe(card_id="uptime", title="Uptime", source_label="Uptime (live)")
BEATS_CARD = CardRecipe(card_id="heartbeats", title="Heartbeats", source_label="Healthchecks")


def site(host: str, *, up: bool = True) -> SiteCheck:
    return SiteCheck(
        url=f"https://{host}/", expect=Expect.OK, up=up, status=200 if up else 503, latency_ms=80,
        reason="uptime.ok" if up else "uptime.server_error", checked_at=NOW,
    )  # fmt: skip


class Held:
    """A reader that already read once; asking it to read again fails the test (the tools never fetch)."""

    def __init__(self, latest: object, kind: ExpiryKind = ExpiryKind.CERT) -> None:
        self.latest = latest
        self.kind = kind
        self.listed = frozenset({"acme"})

    async def refresh(self) -> None:
        raise AssertionError("a tool must never read the outside world")

    def standing(self, _project: str) -> TargetStanding | None:
        return self.latest  # type: ignore[return-value]


class World:
    """What the app holds for the three projects at ``now``."""

    def __init__(self, now: datetime = NOW, *, statuses: Statuses | None = None) -> None:
        self.now = now
        self.uptime: dict[str, UptimeReport] = {
            "acme": UptimeReport(
                sites=(site("acme.example"), site("api.acme.example", up=False)), fetched_at=NOW
            )
        }
        beats = HeartbeatReport(
            checks=(
                HeartbeatCheck(slug="acme-backup", status=CheckStatus.PAUSED, last_ping=NOW),
                HeartbeatCheck(slug="stranger-job", status=CheckStatus.DOWN),
            ),
            fetched_at=NOW,
        )
        ends = ExpiryReport(
            kind=ExpiryKind.DOMAIN,
            checks=(
                ExpiryCheck(kind=ExpiryKind.DOMAIN, name="acme.example", reason="domain.ok",
                            expires_at=NOW + timedelta(days=20, hours=1)),
                ExpiryCheck(kind=ExpiryKind.DOMAIN, name="stranger.example", reason="domain.no_answer"),
            ),
            fetched_at=NOW,
        )  # fmt: skip
        standing = TargetStanding(
            objective="acme-availability", target_bp=9950, up_bp=9900, budget_left_bp=-100, checks=4000,
            read_at=NOW,
        )  # fmt: skip

        async def runner() -> Runner:
            raise AssertionError("no run is started here")

        async def agents(_workspace: WorkspaceRow, _role: str) -> Sequence[AgentRow]:
            return ()

        directory = WorkspaceDirectory((ACME, BOLT, CORD))
        self.lists = LaptopMonitoring(
            runner=runner,
            agents=agents,
            directory=directory,
            latest=lambda: self.uptime,
            listed=frozenset({"acme"}),
            clock=lambda: self.now,
            heartbeats=Held(beats),  # type: ignore[arg-type]
            checks={"acme": ("acme-backup", "acme-gone")},
            dates=[DatesWatch(Held(ends, ExpiryKind.DOMAIN), {"acme": ("acme.example",)})],  # type: ignore[arg-type]
            targets=Held(standing),
        )
        self.page = LivePortfolio(
            SamplePortfolio(NOW), names=lambda: {"bolt": "Bolt"}, clock=lambda: self.now
        )
        self.reads = WatchReads(
            self.lists.watched, _held_by(self.page), directory.by_id, lambda: self.now, statuses=statuses
        )

    def connect_bolt(self) -> None:
        up = UptimeReport(sites=(site("bolt.example"),), fetched_at=NOW)
        self.page.show("bolt", "uptime", UPTIME_CARD, up, read_at=NOW, schedule=timedelta(minutes=5))
        beats = HeartbeatReport(
            checks=(HeartbeatCheck(slug="bolt-sync", status=CheckStatus.UP),), fetched_at=NOW
        )
        self.page.show("bolt", "healthchecks", BEATS_CARD, beats, read_at=NOW, schedule=timedelta(hours=1))

    def ask(self, workspace: WorkspaceRow, tool: str, args: Mapping[str, object] | None = None) -> str:
        async def go() -> str:
            found = await _workspace_tools(self.reads.tools_for)(workspace.workspace_id)
            return await found.runs[tool](args or {}, None)

        return asyncio.run(go())


def test_every_monitoring_tool_has_a_function_for_every_project() -> None:
    world = World()
    for workspace in (ACME, BOLT, CORD):
        found = asyncio.run(world.reads.tools_for(workspace.workspace_id))
        assert set(found.runs) == set(MONITORING_TOOLS)
    assert asyncio.run(world.reads.tools_for(UUID(int=99))) == RunTools()  # not an active workspace


def test_a_project_on_the_lists_is_answered_from_the_watches() -> None:
    world = World()
    up = world.ask(ACME, "uptime.read")
    assert "checked 2026-12-30 05:00 UTC: 1 of 2 addresses up" in up
    assert "api.acme.example: DOWN: server error, http 503" in up
    beats = world.ask(ACME, "healthchecks.read")
    assert "0 of 2 checks up" in beats
    assert "acme-backup: PAUSED" in beats
    assert "acme-gone: MISSING" in beats
    assert "acme.example: ends 2027-01-19 (20 days left)" in world.ask(ACME, "domains.read")
    target = world.ask(ACME, "targets.read")
    assert (
        "99.00% of 4,000 outside checks; the target of 99.50% is MISSED; the error budget is SPENT" in target
    )


def test_a_project_that_connected_its_services_on_the_page_is_answered_the_same() -> None:
    world = World()
    world.connect_bolt()
    assert "1 of 1 addresses up." in world.ask(BOLT, "uptime.read")
    assert "- bolt-sync: up" in world.ask(BOLT, "healthchecks.read")


def test_no_project_reads_anothers_data_and_no_argument_can_name_one() -> None:
    world = World()
    world.connect_bolt()
    for tool in MONITORING_TOOLS:
        ours, theirs, nobody = (world.ask(w, tool).lower() for w in (ACME, BOLT, CORD))
        assert "bolt" not in ours
        assert "acme" not in theirs
        assert "stranger" not in ours + theirs + nobody
        assert "acme" not in nobody
        assert "bolt" not in nobody
        with pytest.raises(WrongRequestError, match=f"{tool} takes no arguments") as caught:
            world.ask(BOLT, tool, {"acme": "acme"})
        assert "acme" not in caught.value.advice


@pytest.mark.parametrize("tool", sorted(MONITORING_TOOLS))
def test_nothing_set_up_is_said_and_never_as_fine(tool: str) -> None:
    said = World().ask(CORD, tool)
    assert "nothing is set up for this project" in said
    assert "not the same as fine" in said


@pytest.mark.parametrize("tool", sorted(set(MONITORING_TOOLS) - {"certs.read"}))
def test_an_old_read_is_called_stale_and_its_results_are_not_shown(tool: str) -> None:
    said = World(NOW + timedelta(days=3)).ask(ACME, tool)
    assert "STALE: the newest read is from 2026-12-30 05:00 UTC" in said
    assert "never that it is fine" in said
    assert "acme" not in said.replace("Acme", "")  # no address, check or name from the old read


def test_a_connected_service_that_was_never_read_says_why() -> None:
    world = World()
    world.page.fail("bolt", "healthchecks", "source.auth")
    said = world.ask(BOLT, "healthchecks.read")
    assert "no read has worked yet" in said
    assert "nothing is set up" not in said
    world.page.hide("bolt", "healthchecks")  # disconnected
    assert "nothing is set up" in world.ask(BOLT, "healthchecks.read")


@pytest.mark.parametrize("tool", ["uptime.read", "healthchecks.read"])
def test_not_read_yet_stopped_not_checked_and_not_connected_are_four_answers(tool: str) -> None:
    connector = tool.removesuffix(".read")
    said = {}
    for status in ("live", "failing", "refused_now_writes", "disconnected", None):

        async def statuses(workspace: WorkspaceRow, now: str | None = status) -> dict[str, str]:
            assert workspace == CORD  # only the run's own project is looked at
            return {} if now is None else {connector: now}

        said[status] = World(statuses=statuses).ask(CORD, tool)
    assert "connected, but not read yet" in said["live"]
    assert "connected, but it could not be read" in said["failing"]
    assert "reading it was STOPPED" in said["refused_now_writes"]
    for known in ("live", "failing", "refused_now_writes"):
        assert "nothing is set up" not in said[known]
        assert "never that it is fine" in said[known]
    assert "nothing is set up for this project" in said["disconnected"]
    assert said[None] == said["disconnected"]

    async def broken(_workspace: WorkspaceRow) -> dict[str, str]:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    unchecked = World(statuses=broken).ask(CORD, tool)
    assert "could not be checked just now" in unchecked
    assert "nothing is set up" not in unchecked


def test_the_specs_say_they_take_no_arguments_and_stay_internal_reads() -> None:
    offered = agent_tools(search=False)
    for name, spec in MONITORING_TOOLS.items():
        assert offered[name] is spec
        assert spec.level is ToolLevel.READ
        assert "Args: {}" in spec.description
