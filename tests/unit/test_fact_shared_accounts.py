"""A service read through an account the whole install shares stands truly on each sheet. All made up.

On 1 Jan 2027 a sheet said that no monitoring service was connected, while the project's own tool answered
from the shared account.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Mapping
from datetime import timedelta

import pytest

from agentzaaheen.core.api.fact_standing import Link, Service, Shared
from agentzaaheen.core.policy.data_sources import SourceFacts
from agentzaaheen.core.sdk import CheckStatus, HeartbeatCheck, HeartbeatReport
from agentzaaheen.core.sdk.fact_sheet import FactSheet, FactState
from agentzaaheen.core.store import WorkspaceRow
from tests.fixtures.fact_projects import GARDEN, HARBOUR, SERVICES, Kept, World, down
from tests.unit.test_dashboard_watch_reads import ACME, BOLT, CORD, NOW, Held
from tests.unit.test_dashboard_watch_reads import World as Watches
from tests.unit.test_fact_sections import card, fact, live, sheet
from tools.dashboard_watch_reads import shared_reads

BEATS = Service("healthchecks", "Healthchecks", "Monitoring", "heartbeats")
BASE = Service("basement", "Basement", "Backend", "basement")
AREA = "connected.area.monitoring"


def watches(*slugs: str, minutes: int = 0, unread: int = 0) -> Watches:
    """The shared account returned the checks ``slugs``, ``minutes`` ago."""
    world = Watches(NOW + timedelta(minutes=minutes))
    checks = tuple(HeartbeatCheck(slug=slug, status=CheckStatus.UP) for slug in slugs)
    report = HeartbeatReport(checks=checks, unread=unread, fetched_at=NOW)
    world.lists._heartbeats = Held(report)  # type: ignore[assignment]
    return world


def made(world: Watches, workspace: WorkspaceRow, links: Mapping[str, Link] | None = None) -> FactSheet:
    shared = world.reads.shared(workspace)
    return sheet((), links, services=(BEATS,), shared=shared, now=world.now, day=world.now.date())


def told(world: Watches, workspace: WorkspaceRow) -> str:
    linked = asyncio.run(world.reads.tools_for(workspace.workspace_id)).linked
    return SourceFacts(linked=linked)._services()


def test_a_project_with_a_check_in_the_shared_account_has_it_connected() -> None:
    world = watches("acme-backup", "acme-gone", "stranger-job")
    found = made(world, ACME)
    assert fact(found, "connected.healthchecks").says == "Healthchecks is connected and was read."
    assert found.get(AREA) is None
    assert fact(found, "numbers.heartbeats.checks-up").value == "2"  # never the stranger's
    assert fact(found, "health.all").says == "1 connected source was read, and each said all is well."
    assert "- connected: Healthchecks." in told(world, ACME)


def test_a_listed_check_the_account_did_not_return_is_never_fine() -> None:
    found = made(watches("acme-backup"), ACME)
    assert fact(found, "numbers.heartbeats.checks-up").value == "1"
    assert "needs a look" in fact(found, "health.all").says


@pytest.mark.parametrize("workspace", [ACME, CORD])  # its listed checks are gone; none was ever listed
def test_a_project_with_nothing_in_the_shared_account_is_told_so(workspace: WorkspaceRow) -> None:
    world = watches("stranger-job")
    found = made(world, workspace)
    one = fact(found, "connected.healthchecks")
    assert one.state is FactState.NOT_SET_UP
    assert one.says == (
        "Healthchecks is read through an account this whole app shares, but nothing in it is matched to this "
        "project, so nobody here watches it there. That is not the same as fine."
    )
    assert found.get(AREA) is None
    assert fact(found, "health.all").state is FactState.NOT_SET_UP
    assert "- NOT connected, so nothing new comes in from them: Healthchecks." in told(world, workspace)


def test_a_shared_read_that_failed_is_unread_and_never_not_connected() -> None:
    never, old = watches(), watches("acme-backup", minutes=16)
    never.lists._heartbeats = Held(None)  # type: ignore[assignment]
    broken = watches("stranger-job", unread=1)  # the one that could not be read may be this project's
    for world, state in ((never, FactState.UNKNOWN), (old, FactState.STALE)):
        one = fact(made(world, ACME), "connected.healthchecks")
        assert one.state is state
        assert one.says.startswith("Healthchecks is connected, ")
    for world in (never, old, broken):
        found = made(world, ACME)
        assert found.get(AREA) is None
        assert "nothing in it is matched" not in fact(found, "connected.healthchecks").says
        assert "- connected: Healthchecks." in told(world, ACME)


def test_the_projects_own_connection_counts_before_the_shared_account() -> None:
    world = watches("stranger-job")
    found = made(world, CORD, {"healthchecks": live(status="failing", code="net.auth")})
    assert fact(found, "connected.healthchecks").reason == "net.auth"
    gone = made(world, CORD, {"healthchecks": live(status="disconnected")})
    assert "nothing in it is matched" in fact(gone, "connected.healthchecks").says
    world.connect_bolt()
    assert "- connected: Healthchecks." in told(world, BOLT)


def test_a_service_read_from_the_start_is_waiting_until_its_card_is_there() -> None:
    shared = {"basement": Shared(has=True)}
    one = fact(sheet((), services=(BASE,), shared=shared), "connected.basement")
    assert (one.state, one.reason) == (FactState.UNKNOWN, "sheet.not_read_yet")
    read = sheet([card("basement")], services=(BASE,), shared=shared)
    assert fact(read, "connected.basement").state is FactState.KNOWN


def test_what_is_shared_could_not_be_looked_at_so_nothing_is_called_not_connected() -> None:
    found = sheet((), services=(BASE,), shared=None)
    assert "could not be checked now" in fact(found, "connected.area.backend").says


def test_every_shared_account_is_gathered_for_its_own_project() -> None:
    async def at_start(workspace: WorkspaceRow) -> Collection[str]:
        return {"basement"} if workspace == ACME else ()

    of = shared_reads(at_start, watches("acme-backup").reads)

    async def both() -> list[dict[str, Shared]]:
        return [await of(ACME), await of(CORD)]

    ours, theirs = asyncio.run(both())
    assert {one: found.has for one, found in ours.items()} == {"basement": True, "healthchecks": True}
    assert {one: found.has for one, found in theirs.items()} == {"healthchecks": False}


def test_the_job_asks_for_each_project_and_a_failed_look_is_not_checked() -> None:
    world, kept = World(), Kept()
    job = world.job(kept)

    async def shared(workspace: WorkspaceRow) -> Mapping[str, Shared]:
        if workspace == HARBOUR:
            raise down()
        return {"vault-box": Shared(has=workspace == GARDEN)}

    box = Service("vault-box", "VaultBox", "Storage", "vault-box")
    job._from = type(job._from)(**{**vars(job._from), "shared": shared, "services": (*SERVICES, box)})
    asyncio.run(job.tick())

    def says(slug: str, name: str) -> str:
        return fact(FactSheet.model_validate(kept.rows[slug][-1].sheet), name).says

    assert "VaultBox is connected, and its newest read" in says("garden", "connected.vault-box")
    assert "could not be checked" in says("harbour", "connected.area.storage")
    assert "nothing in it is matched" in says("library", "connected.vault-box")
