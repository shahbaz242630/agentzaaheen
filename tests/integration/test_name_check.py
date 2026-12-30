"""The customer-name check set up and filled from the dashboard, in the real database (white label G24).

- Turning it on makes the key once and swaps it in: the leak checks reading through the same holder see
  the names at once, with no restart.
- Each project's sources fill only that project's prints (behind its wall); a failing source is written
  down as a code and the others still count; the fill is read back from its audit entry.
- Typed names and senders' names leave as counts only: no name is in any audit entry.
- The status counts prints per project, and only those made with the key in use.

Every name is made up and built at run time. No network: the sources are stand-ins.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from agentzaaheen.core.llm_gateway import HeldNames, KeyedPrinter, NameKey
from agentzaaheen.core.policy import Principal, Role
from agentzaaheen.core.policy.name_check import (
    EMAIL_NAMES,
    FILLED,
    SOURCE_READ,
    TYPED,
    NameCheck,
    NameCheckVerdict,
    NameFeed,
    SourceFill,
)
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.store import AllNamePrints, AuditRows, Database, NamePrints, WorkspaceRows
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tools.dashboard_names import KeyFileOnDisk

TENANT = UUID("00000000-0000-4000-8000-0000000052a1")
SHOP = UUID("00000000-0000-4000-8000-0000000052b1")
CLUB = UUID("00000000-0000-4000-8000-0000000052b2")
NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
ADMIN = Principal(role=Role.ADMIN, user_id=UUID("0f0f0f0f-0000-4000-8000-0000000052c1"))


def made_up(n: int) -> str:
    """A made-up two-word name, built at run time (never a real person)."""
    first = "".join(chr(ord("a") + (n * 7 + i) % 26) for i in range(6)).capitalize()
    last = "".join(chr(ord("a") + (n * 11 + i * 3) % 26) for i in range(7)).capitalize()
    return f"{first} {last}"


class Feed:
    def __init__(self, source: str, names: Sequence[str] = (), fails: bool = False) -> None:
        self._source, self._names, self._fails = source, list(names), fails

    @property
    def source(self) -> str:
        return self._source

    async def customer_names(self) -> list[str]:
        if self._fails:
            raise SourceError(SourceErrorCode.AUTH, "refused")
        return list(self._names)


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, CLUB))


def check_for(db: Database, key: NameKey, key_file: Path) -> NameCheck:
    async def database() -> Database:
        return db

    async def feeds(workspace_id: UUID) -> Sequence[NameFeed]:
        if workspace_id == SHOP:
            return [Feed("paddle", [made_up(1), made_up(2)]), Feed("stripe", fails=True)]
        return [Feed("stripe", [made_up(3)])]

    return NameCheck(
        database, TENANT, key=key, key_file=KeyFileOnDisk(key_file), feeds=feeds, clock=lambda: NOW
    )


def test_turning_on_fills_each_project_behind_its_wall_and_the_leak_check_sees_it_at_once(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            key = NameKey()
            held = HeldNames(AllNamePrints(db.scoped(TENANT)), key)
            assert await held.known_names() is None  # off: every draft is held
            check = check_for(db, key, tmp_path / "names.key")
            assert await check.turn_on(ADMIN) is NameCheckVerdict.DONE
            printer: KeyedPrinter | None = key.printer
            assert printer is not None
            names = await held.known_names()
            assert names is not None
            assert names.found_in(f"Dear {made_up(1)},")
            shop = NamePrints(db.scoped(TENANT, SHOP))
            club = NamePrints(db.scoped(TENANT, CLUB))
            assert (await shop.count(printer.key_id), await club.count(printer.key_id)) == (4, 2)
            assert await shop.count("another-key") == 0
            status = await check.status()
            by_id = {p.workspace.workspace_id: p for p in status.projects}
            assert by_id[SHOP].sources == (
                SourceFill("paddle", SOURCE_READ, 2, 4),
                SourceFill("stripe", "source.auth", 0, 0),
            )
            assert by_id[SHOP].refreshed_at == NOW
            assert by_id[CLUB].prints == 2

    run(body())


def test_typed_and_senders_names_leave_only_counts_in_the_audit_log(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            key = NameKey()
            check = check_for(db, key, tmp_path / "names.key")
            await check.turn_on(ADMIN)
            shop = (await WorkspaceRows(db.scoped(TENANT)).workspaces())[0]
            verdict, counted = await check.add_typed(shop, f"{made_up(5)}\n{made_up(6)}", ADMIN)
            assert verdict is NameCheckVerdict.DONE
            assert counted.names == 2
            assert await check.seen(shop.workspace_id, [made_up(7)]) == 2
            assert await check.seen(shop.workspace_id, ["Supabase"]) == 0  # a service is no customer
            audit = AuditRows(db.scoped(TENANT))
            typed = await audit.newest(shop.workspace_id, TYPED)
            email = await audit.newest(shop.workspace_id, EMAIL_NAMES)
            filled = await audit.newest(shop.workspace_id, FILLED)
            assert typed is not None
            assert email is not None
            assert filled is not None
            assert typed.details == {"verdict": "name_check.done", "names": 2, "prints": 4, "new": 4}
            every = repr(await audit.all_rows())
            for n in (1, 2, 3, 5, 6, 7):
                assert made_up(n) not in every

    run(body())
