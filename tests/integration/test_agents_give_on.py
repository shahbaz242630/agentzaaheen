"""The chat's agent.add against a real Postgres: added and switched on together, or not at all (ADR-SEC-021).

One passkey covers giving the agent and switching it on; the insert and the
switch-on are one transaction, so a switch-on the database refuses leaves no
half-added (switched-off) agent behind.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.policy import AgentControl, AgentVerdict, Channel
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.store import AgentChange, AgentRows, NewAgent, RoleVersion, RoleVersionRows, StoreError
from tests.fixtures.principals import MEMBER, OWNER
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tests.unit.test_registry_roles import pack

TENANT = UUID("00000000-0000-4000-8000-0000000064a1")
SHOP = UUID("00000000-0000-4000-8000-0000000064a2")
BLOG = UUID("00000000-0000-4000-8000-0000000064a3")
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
SIGNED = NOW - timedelta(seconds=5)


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, BLOG))


@pytest.fixture
def library(tmp_path: Path) -> RoleLibrary:
    pack(tmp_path, "monitoring")
    return load_roles(tmp_path)


def control(db: object, library: RoleLibrary) -> AgentControl:
    return AgentControl(db, TENANT, library, lambda: NOW)  # type: ignore[arg-type]


def test_one_passkey_adds_the_agent_switched_on(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def body() -> tuple[AgentVerdict, AgentVerdict, list[tuple[str, bool, object]], frozenset[str]]:
        async with open_db(test_db.app_url) as db:
            rules = control(db, library)
            done = await rules.give_on(
                SHOP, "monitoring", principal=OWNER, channel=Channel.DASHBOARD, step_up_at=SIGNED
            )
            again = await rules.give_on(
                SHOP, "monitoring", principal=OWNER, channel=Channel.DASHBOARD, step_up_at=SIGNED
            )
            rows = await AgentRows(db.scoped(TENANT, SHOP)).agents()
            return done, again, [(a.role_id, a.enabled, a.cap_minor) for a in rows], await rules.given(BLOG)

    done, again, rows, other = run(body())
    assert (done, again) == (AgentVerdict.DONE, AgentVerdict.ALREADY_GIVEN)
    assert rows == [("monitoring", True, None)]  # on, with no cap of its own: it spends nothing yet
    assert other == frozenset()  # the other project's wall: nothing there


def test_without_a_passkey_or_the_role_nothing_is_added(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def body() -> tuple[list[AgentVerdict], int]:
        async with open_db(test_db.app_url) as db:
            rules = control(db, library)
            on = Channel.DASHBOARD
            verdicts = [
                await rules.give_on(SHOP, "monitoring", principal=OWNER, channel=on, step_up_at=None),
                await rules.give_on(SHOP, "monitoring", principal=MEMBER, channel=on, step_up_at=SIGNED),
                await rules.give_on(SHOP, "ceo", principal=OWNER, channel=on, step_up_at=SIGNED),
            ]
            return verdicts, len(await AgentRows(db.scoped(TENANT, SHOP)).agents())

    verdicts, count = run(body())
    assert verdicts == [AgentVerdict.NEEDS_PASSKEY, AgentVerdict.NOT_ALLOWED, AgentVerdict.UNKNOWN_ROLE]
    assert count == 0


def test_a_refused_switch_on_leaves_no_half_added_agent(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def body() -> int:
        role = library.get("monitoring")
        assert role is not None
        async with open_db(test_db.app_url) as db:
            await RoleVersionRows(db.scoped(TENANT)).put(
                RoleVersion(role.id, role.version, role.files, role.permission, NOW)
            )
            rows = AgentRows(db.scoped(TENANT, SHOP))
            new = NewAgent(uuid4(), role.id, role.version, "local-gemma", by=OWNER.actor, at=NOW)
            # No step-up: the database itself refuses the switch-on, after the insert in the same transaction.
            unsigned = AgentChange(enabled=True, cap_minor=None, by=OWNER.actor, at=NOW, step_up_at=None)
            with pytest.raises(StoreError):
                await rows.add_on(new, unsigned)
            return len(await rows.agents())

    assert run(body()) == 0  # all or nothing: the insert was rolled back with the refused switch-on
