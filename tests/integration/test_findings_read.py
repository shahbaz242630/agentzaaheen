"""``findings.read`` on the real database (agent quality #4): its own workspace's findings only, by role."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.api.findings_reads import FINDINGS_READ, FindingsReads
from agentzaaheen.core.policy import AgentControl, AgentVerdict
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.sdk import DataClass, WrongRequestError
from agentzaaheen.core.store import Database, Records, TeamFindings, WorkspaceRow
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tests.integration.test_policy_agents import ME
from tests.integration.test_store_records import PROJECT, TENANT, finding, run_record
from tests.unit.test_registry_roles import pack

OTHER = UUID("00000000-0000-4000-8000-0000000000ab")
SHOP = WorkspaceRow(PROJECT, "shop", "Shop")


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, PROJECT, OTHER))


@pytest.fixture
def library(tmp_path: Path) -> RoleLibrary:
    pack(tmp_path, "monitoring")
    pack(tmp_path, "analytics")
    return load_roles(tmp_path)


async def _seed(db: Database, library: RoleLibrary) -> None:
    """Two agents' findings, one with no run, one with customer details, and another workspace's."""
    rules = AgentControl(db, TENANT, library, lambda: datetime.now(UTC))
    for role in ("monitoring", "analytics"):
        assert await rules.give(PROJECT, role, **ME) is AgentVerdict.DONE
    agents = {v.agent.role_id: v.agent.agent_id for v in (await rules.view(PROJECT)).agents}
    records = Records(db.scoped(TENANT, PROJECT))
    watch, count = run_record(agent=str(agents["monitoring"])), run_record(agent=str(agents["analytics"]))
    for record in (watch, count):
        await records.add_run(record)
    await records.add_finding(finding(watch.id, title="Site down", body="Down since 08:00 [1].\nMore."))
    await records.add_finding(finding(count.id, title="Signups up", body="Up a fifth this week."))
    await records.add_finding(finding(None, title="Added by hand", body=""))
    await records.add_finding(
        finding(watch.id, title="Customer complaint", data_class=DataClass.CUSTOMER_PII)
    )
    elsewhere = Records(db.scoped(TENANT, OTHER))
    await elsewhere.add_finding(finding(None, project_id=OTHER, title="Another project's finding"))


def _with_db(test_db: ScratchDb, library: RoleLibrary, use: Callable[[Database], Awaitable[Any]]) -> Any:
    async def body() -> Any:
        async with open_db(test_db.app_url) as db:
            await _seed(db, library)
            return await use(db)

    return run(body())


def test_an_agent_reads_its_own_workspaces_findings_with_their_roles(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(db: Database) -> tuple[str, str, str]:
        async def opened() -> Database:
            return db

        reads = FindingsReads(
            opened, TENANT, lambda wid: SHOP if wid == PROJECT else None, lambda: datetime.now(UTC)
        )
        tool = (await reads.tools_for(PROJECT)).runs[FINDINGS_READ]
        with pytest.raises(WrongRequestError) as wrong:
            await tool({"days": 31}, None)
        return await tool({}, None), await tool({"role": "monitoring"}, None), wrong.value.advice

    everything, monitoring, refused = _with_db(test_db, library, use)
    assert "| monitoring | risk P2 | open | Site down\n  rests on: " in everything
    assert "1 more not shown to you, because they may hold customer details" in everything
    assert "| analytics | risk P2 | open | Signups up" in everything
    assert "| no role (not an agent's run) | risk P2 | open | Added by hand" in everything
    assert "Customer complaint" not in everything  # may hold customer details: never shown
    assert "Another project's finding" not in everything
    assert "3 shown" in everything
    assert "Signups up" not in monitoring
    assert "the monitoring role's findings" in monitoring
    assert refused.startswith("Not read: days must be")


def test_the_store_reads_since_a_time_and_caps_what_it_lists(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(db: Database) -> tuple[int, int, int]:
        rows = TeamFindings(db.scoped(TENANT, PROJECT))
        now = datetime.now(UTC)
        later = await rows.since(now + timedelta(hours=1))
        capped = await rows.since(now - timedelta(days=1), limit=2)
        by_role = await rows.since(now - timedelta(days=1), role="analytics")
        with pytest.raises(ValueError, match="role"):
            await rows.since(now, role="Not A Role")
        with pytest.raises(ValueError, match="1 to"):
            await rows.since(now, limit=0)
        return len(later), len(capped), len(by_role)

    assert _with_db(test_db, library, use) == (0, 2, 1)


def test_what_a_run_shown_customer_words_found_is_counted_and_never_shown(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    """Its finding may say again what a customer wrote, and the reader's own result goes to a cloud model."""

    async def use(db: Database) -> tuple[list[str], int, int]:
        scope = db.scoped(TENANT, PROJECT)
        agents = {
            v.agent.role_id: v.agent.agent_id
            for v in (await AgentControl(db, TENANT, library, lambda: datetime.now(UTC)).view(PROJECT)).agents
        }
        told = run_record(agent=str(agents["analytics"]))
        await Records(scope).add_run(told)
        await Records(scope).add_finding(finding(told.id, title="People are upset"))
        note = uuid4()
        async with scope.write("a marked note") as conn:
            await conn.execute(
                "INSERT INTO agentzaaheen.board_messages (id, tenant_id, project_id, author, role,"
                " run_id, kind, body, posted_at, channel, thread_id, customer_side)"
                " VALUES ($1, $2, $3, $4, 'analytics', $5, 'discussion', 'x', now(), 'help', $1, true)",
                note, TENANT, PROJECT, f"agent:{agents['analytics']}", told.id,
            )  # fmt: skip
        rows, day = TeamFindings(scope), datetime.now(UTC) - timedelta(days=1)
        titles = [f.title for f in await rows.since(day)]
        return titles, await rows.held_back(day), await rows.held_back(day, role="analytics")

    titles, held_back, of_analytics = _with_db(test_db, library, use)
    assert "People are upset" not in titles
    assert "Signups up" in titles
    assert (held_back, of_analytics) == (2, 1)
