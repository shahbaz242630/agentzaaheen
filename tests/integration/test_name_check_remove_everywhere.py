"""The owner takes names that are not customers off every project's list, in the real database (15 Dec 2026).

- The owner's own passkey signs exactly those names; then their whole-name prints go from every project
  (behind each workspace's wall), a customer's name stays, and the leak check no longer finds them.
- An admin, or a signature for other names, removes nothing; each project's removal is audited with
  counts only, and nothing audited holds a name.

Every name is made up and built at run time. No network: the passkey is a stand-in.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from agentzaaheen.core.llm_gateway import HeldNames, NameKey
from agentzaaheen.core.policy import Principal, Role
from agentzaaheen.core.policy.name_check import REMOVED, NameCheck, NameCheckVerdict
from agentzaaheen.core.store import AllNamePrints, AuditRows, Database, NamePrints
from agentzaaheen.core.vault import MasterKey, NamePrinter
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tools.dashboard_names import KeyFileOnDisk

TENANT = UUID("00000000-0000-4000-8000-0000000062a1")
SHOP = UUID("00000000-0000-4000-8000-0000000062b1")
CLUB = UUID("00000000-0000-4000-8000-0000000062b2")
NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
OWNER = Principal(role=Role.OWNER, user_id=UUID("0f0f0f0f-0000-4000-8000-0000000062c1"))
ADMIN = Principal(role=Role.ADMIN, user_id=UUID("0f0f0f0f-0000-4000-8000-0000000062c2"))
PRINTER = NamePrinter(MasterKey("names-test", bytes(range(32))))
VENDOR = "Example " + "Vendor"  # a company that emailed us: never a customer
CUSTOMER = "Qzv" + "ix Brannoque"  # a made-up customer


class Hello:
    """The owner's own passkey: signs exactly the purpose it was last asked for."""

    def __init__(self) -> None:
        self.asked = ""

    async def step_up_options(self, purpose: str, by: Principal | None = None) -> dict[str, object]:
        self.asked = purpose
        return {"purpose": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        return NOW if answer.get("purpose") == purpose and by == OWNER else None


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, CLUB))


def _check(db: Database, hello: Hello, tmp_path: Path) -> NameCheck:
    async def database() -> Database:
        return db

    async def signer() -> Hello:
        return hello

    return NameCheck(
        database,
        TENANT,
        key=NameKey(PRINTER),
        key_file=KeyFileOnDisk(tmp_path / "names.key"),
        clock=lambda: NOW,
        passkeys=signer,
    )


def test_the_owner_takes_a_name_off_every_project_with_their_own_passkey(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            hello = Hello()
            check = _check(db, hello, tmp_path)
            for where in (SHOP, CLUB):
                await check.seen(where, [VENDOR, CUSTOMER])
            names = HeldNames(AllNamePrints(db.scoped(TENANT)), NameKey(PRINTER))
            listed = await names.known_names()
            assert listed is not None
            assert listed.found_in(f"A notice from {VENDOR}.")

            await check.removal_options(VENDOR, OWNER)
            signed: dict[str, object] = {"purpose": hello.asked}
            assert (await check.remove_everywhere(VENDOR, signed, ADMIN))[0] is NameCheckVerdict.NOT_ALLOWED
            other = await check.remove_everywhere(CUSTOMER, signed, OWNER)
            assert other[0] is NameCheckVerdict.PASSKEY_FAILED  # signed for other names
            before = await NamePrints(db.scoped(TENANT, SHOP)).count(PRINTER.key_id)

            verdict, counted = await check.remove_everywhere(VENDOR, signed, OWNER)
            assert (verdict, counted.names, counted.removed) == (NameCheckVerdict.DONE, 1, 2)
            for where in (SHOP, CLUB):
                assert await NamePrints(db.scoped(TENANT, where)).count(PRINTER.key_id) == before - 1
            listed = await names.known_names()
            assert listed is not None
            assert not listed.found_in(f"A notice from {VENDOR}.")
            assert listed.found_in(f"Dear {CUSTOMER},")  # the customer stays

            audit = AuditRows(db.scoped(TENANT))
            for where in (SHOP, CLUB):
                entry = await audit.newest(where, REMOVED)
                assert entry is not None
                assert entry.details == {"verdict": "name_check.done", "names": 1, "prints": 1, "removed": 1}
                assert VENDOR not in repr(entry)

    run(body())
