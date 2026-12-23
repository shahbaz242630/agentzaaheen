"""Publishing as the dashboard wires it (ADR-SEC-024): the real vault, manifest and switch on Customize.

The key is sealed by one part and opened by the other from its own slot only; the ``github-publish`` item
switched off under Customize stops publishing. GitHub is pretend (``tests.fixtures.publish_world``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import httpx
import pytest

from agentzaaheen.core.llm_gateway import FixedNames, KnownNames, NameSource
from agentzaaheen.core.net.github_publish import ROUTES
from agentzaaheen.core.policy import Channel, RegistryControl
from agentzaaheen.core.policy.publisher import PublisherCode, key_slot
from agentzaaheen.core.registry import Kind, load_registry
from agentzaaheen.core.sdk.publish import CONNECTOR
from agentzaaheen.core.store import Database
from agentzaaheen.core.vault import Keyring, MasterKey
from tests.fixtures.principals import OWNER
from tests.fixtures.publish_world import KEY, REPO, GitHubWorld, public_address
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tools.dashboard_publishing import LaptopPublishing
from tools.dashboard_switches import LAPTOP_TENANT

SHOP = UUID("00000000-0000-4000-8000-0000000080b1")
NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
RING = Keyring([MasterKey.generate("laptop-test")], "laptop-test")
REGISTRY = load_registry(Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins")


class _Switches:
    """What the wiring asks of ``LaptopSwitches``: the database, the passkeys, the owner's word on names."""

    no_names = None

    def __init__(self, db: Database) -> None:
        self._db = db

    async def database(self) -> Database:
        return self._db

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        return {"purpose": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: object) -> datetime:
        return NOW


async def _names() -> NameSource:
    return FixedNames(KnownNames.of(["Zorblax Quentaro"], lambda text: text.encode()))


def _wired(db: Database, ring: Keyring | None = RING) -> tuple[LaptopPublishing, GitHubWorld]:
    world = GitHubWorld()
    wired = LaptopPublishing(
        _Switches(db),  # type: ignore[arg-type]  # only the parts it uses
        REGISTRY,
        tuple(ROUTES),
        ring,
        names=_names,
        standby=lambda: False,
        clock=lambda: NOW,
        transport=httpx.MockTransport(world.handle),
        resolver=public_address,
    )
    return wired, world


def test_the_key_is_sealed_by_the_set_up_and_opened_for_publishing_only(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, LAPTOP_TENANT, SHOP))

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            wired, world = _wired(db)
            control = await wired.publisher()
            assert await wired.publisher() is control  # one, so its count of tries holds
            assert await wired.publishing() is await wired.publishing()
            assert await wired._open_key(key_slot(LAPTOP_TENANT, SHOP)) is None
            done = await control.connect(
                SHOP, repo=REPO, folder="posts", key=KEY, credential={"id": "x"}, principal=OWNER
            )
            assert done.code is PublisherCode.DONE
            opened = await wired._open_key(key_slot(LAPTOP_TENANT, SHOP))
            assert opened is not None
            assert opened.get_secret_value() == KEY.get_secret_value()
            async with db.scoped(LAPTOP_TENANT, SHOP).connection() as conn:
                [row] = await conn.fetch(
                    "SELECT connector, name, access, ciphertext FROM agentzaaheen.sealed_secrets"
                )
            assert (row["connector"], row["name"], row["access"]) == (CONNECTOR, "token", "read_write")
            assert KEY.get_secret_value().encode() not in row["ciphertext"]
            assert world.wrote() == []
            # Another master key, or none: it never opens.
            other = Keyring([MasterKey.generate("laptop-test")], "laptop-test")
            for ring in (other, None):
                stranger, _ = _wired(db, ring)
                assert await stranger._open_key(key_slot(LAPTOP_TENANT, SHOP)) is None

    run(body())


@pytest.mark.parametrize("off", [False, True])
def test_the_items_switch_under_customize_switches_publishing_off(test_db: ScratchDb, off: bool) -> None:
    run(add_workspaces(test_db.app_url, LAPTOP_TENANT, SHOP))

    async def body() -> bool:
        async with open_db(test_db.app_url) as db:
            wired, _ = _wired(db)
            if off:
                await RegistryControl(db, LAPTOP_TENANT, REGISTRY).switch_off(
                    Kind.CONNECTOR, CONNECTOR, principal=OWNER, channel=Channel.DASHBOARD, now=NOW
                )
            return await wired._switched_on()

    assert run(body()) is not off
