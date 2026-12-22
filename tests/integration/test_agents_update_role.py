"""An agent takes the newer copy of its role, on a real database: shown first, signed for exactly that copy.

An agent keeps the frozen copy of the role it was given (F17). A newer pack is
offered with what it changes; only a fresh passkey for exactly that copy moves
the agent, and its switch and cap stay as they were.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.api.agents import DashboardAgents, SwitchIn, purpose, role_purpose
from agentzaaheen.core.policy import AgentControl, AgentVerdict, Channel, PasskeyApprovals, RegistryControl
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.store import AgentRows, Database, RoleChange, StoreError, WorkspaceRow
from tests.fixtures.principals import MEMBER, OWNER
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tests.integration.test_passkey_approvals import CODE, SITE, Clock, enrol, registry
from tests.unit.test_registry_roles import pack

pytestmark = pytest.mark.usefixtures("acting_owner")  # dashboard parts called outside a request

TENANT = UUID("00000000-0000-4000-8000-0000000075a1")
SHOP = WorkspaceRow(UUID("00000000-0000-4000-8000-0000000075a2"), "shop", "Shop")
BLOG = UUID("00000000-0000-4000-8000-0000000075a3")
ON = SwitchIn(enabled=True, cap_minor=500)
CARD = "ROLE.md"


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP.workspace_id, BLOG))


def libraries(folder: Path) -> tuple[RoleLibrary, RoleLibrary]:
    """The library an agent was given its role from, and a later one where that role changed."""
    pack(folder, "monitoring")
    before = load_roles(folder)
    card = folder / "monitoring" / CARD
    card.write_text(card.read_text(encoding="utf-8") + "\nIt also says what it did.\n", encoding="utf-8")
    return before, load_roles(folder)


def test_a_signed_update_moves_the_agent_and_keeps_its_switch_and_cap(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    old, new = libraries(tmp_path)
    newest = new.packs[0].version

    async def body() -> None:
        clock, device = Clock(), SoftAuthenticator()
        async with open_db(test_db.app_url) as db:
            passkeys = PasskeyApprovals(
                db, TENANT, RegistryControl(db, TENANT, registry()), SITE, enrol_code=CODE, clock=clock
            )
            await enrol(passkeys, device)
            first = DashboardAgents(AgentControl(db, TENANT, old, clock), passkeys, old)
            assert await first.give(SHOP, "monitoring") is AgentVerdict.DONE
            (given,) = (await first.view(SHOP)).agents
            assert (given.newer_version, given.role_update) == (False, None)
            clock.now += timedelta(seconds=1)
            signed = device.sign(await first.options(purpose("agent", given.id, ON)))
            assert await first.set_agent(SHOP, given.id, ON, signed) is AgentVerdict.DONE

            later = DashboardAgents(AgentControl(db, TENANT, new, clock), passkeys, new)
            (seen,) = (await later.view(SHOP)).agents
            assert seen.role_update is not None
            assert (seen.newer_version, seen.role_update.version) == (True, newest)
            assert await later.update_role(SHOP, given.id, newest, None) is AgentVerdict.NEEDS_PASSKEY
            clock.now += timedelta(seconds=1)
            other = device.sign(await later.options(role_purpose(given.id, "0" * 64)))
            assert await later.update_role(SHOP, given.id, newest, other) is AgentVerdict.PASSKEY_FAILED
            clock.now += timedelta(seconds=1)
            signed = device.sign(await later.options(role_purpose(given.id, newest)))
            assert await later.update_role(SHOP, given.id, newest, signed) is AgentVerdict.DONE
            (after,) = (await later.view(SHOP)).agents
            assert (after.newer_version, after.role_update) == (False, None)
            assert (after.enabled, after.cap_minor) == (True, 500)

    run(body())


async def _given(db: Database, library: RoleLibrary, clock: Clock) -> tuple[AgentControl, UUID]:
    rules = AgentControl(db, TENANT, library, clock)
    await rules.give(SHOP.workspace_id, "monitoring", principal=OWNER, channel=Channel.DASHBOARD)
    (agent,) = await AgentRows(db.scoped(TENANT, SHOP.workspace_id)).agents()
    return rules, agent.agent_id


def test_every_other_update_is_refused_and_changes_nothing(test_db: ScratchDb, tmp_path: Path) -> None:
    old, new = libraries(tmp_path)
    before, newest = old.packs[0].version, new.packs[0].version

    async def body() -> None:
        clock = Clock()
        async with open_db(test_db.app_url) as db:
            same, agent = await _given(db, old, clock)
            newer = AgentControl(db, TENANT, new, clock)
            gone = AgentControl(db, TENANT, RoleLibrary((), ()), clock)

            async def ask(
                rules: AgentControl, version: str, *, who: UUID = agent, member: bool = False
            ) -> AgentVerdict:
                return await rules.update_role(
                    SHOP.workspace_id, who, version=version, principal=MEMBER if member else OWNER,
                    channel=Channel.DASHBOARD, step_up_at=clock.now,
                )  # fmt: skip

            assert await ask(newer, newest, who=uuid4()) is AgentVerdict.UNKNOWN_AGENT
            assert await ask(gone, newest) is AgentVerdict.UNKNOWN_ROLE
            assert await ask(same, before) is AgentVerdict.ROLE_CURRENT
            assert await ask(newer, "0" * 64) is AgentVerdict.ROLE_CHANGED  # not the copy it was shown
            assert await ask(newer, newest, member=True) is AgentVerdict.NOT_ALLOWED
            (view,) = (await gone.view(SHOP.workspace_id)).agents
            assert view.update is None  # a role no longer in the library: nothing to take
            elsewhere = await newer.update_role(
                BLOG, agent, version=newest, principal=OWNER, channel=Channel.DASHBOARD, step_up_at=clock.now
            )
            assert elsewhere is AgentVerdict.UNKNOWN_AGENT  # another project's wall
            row = await AgentRows(db.scoped(TENANT, SHOP.workspace_id)).get(agent)
            assert row is not None
            assert row.version == before

    run(body())


def test_the_database_itself_wants_a_fresh_step_up_and_the_copy_it_had(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    old, new = libraries(tmp_path)
    before, newest = old.packs[0].version, new.packs[0].version

    async def body() -> None:
        clock = Clock()
        async with open_db(test_db.app_url) as db:
            _, agent = await _given(db, old, clock)
            newer = AgentControl(db, TENANT, new, clock)
            done = await newer.update_role(
                SHOP.workspace_id, agent, version=newest, principal=OWNER, channel=Channel.DASHBOARD,
                step_up_at=clock.now,
            )  # fmt: skip
            assert done is AgentVerdict.DONE
            rows = AgentRows(db.scoped(TENANT, SHOP.workspace_id))
            reused = RoleChange(newest, before, OWNER.actor, clock.now, clock.now)
            with pytest.raises(StoreError):  # the same signature again
                await rows.update_role(agent, reused)
            late = RoleChange(before, newest, OWNER.actor, clock.now, clock.now + timedelta(seconds=1))
            assert await rows.update_role(agent, late) is False  # it no longer runs that copy

    run(body())
