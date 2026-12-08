"""The owner's word that there are no customer names, in the real database (migration 0051, 8 Dec 2026).

- The row is the tenant's own (behind the tenant wall), names a person ``user:<uuid>`` and the key it was
  given for; taking it back deletes it.
- The owner confirms with their own passkey only while the name list is empty; then an empty list lets
  email replies through (:func:`reply_names`), read fresh. A name added later makes the word moot: the list
  is used. An admin takes it back at once and replies are held again. Both steps are audited.

Every name is made up and built at run time. No network: the passkey is a stand-in.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import asyncpg
import pytest

from agentzaaheen.core.llm_gateway import HeldNames, NameKey
from agentzaaheen.core.policy import Principal, Role
from agentzaaheen.core.policy.name_check import (
    NO_NAMES_CONFIRMED,
    NO_NAMES_WITHDRAWN,
    NameCheck,
    NameCheckVerdict,
    no_names_purpose,
)
from agentzaaheen.core.policy.reply_names import NoNamesRead, ReplyNamesState, reply_names
from agentzaaheen.core.store import AllNamePrints, AuditRows, Database, NoNamesRow, NoNamesRows, WorkspaceRows
from agentzaaheen.core.vault import MasterKey, NamePrinter
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tools.dashboard_names import KeyFileOnDisk

TENANT = UUID("00000000-0000-4000-8000-0000000051d1")
OTHER = UUID("00000000-0000-4000-8000-0000000051d2")
SHOP = UUID("00000000-0000-4000-8000-0000000051e1")
NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
OWNER = Principal(role=Role.OWNER, user_id=UUID("0f0f0f0f-0000-4000-8000-0000000051f1"))
ADMIN = Principal(role=Role.ADMIN, user_id=UUID("0f0f0f0f-0000-4000-8000-0000000051f2"))
PRINTER = NamePrinter(MasterKey("names-test", bytes(range(32))))


def made_up() -> str:
    """A made-up two-word name, built at run time (never a real person)."""
    return "Qzv" + "ix Brannoque"


class Hello:
    """The owner's own passkey: signs exactly the purpose it was asked for."""

    async def step_up_options(self, purpose: str, by: Principal | None = None) -> dict[str, object]:
        return {"purpose": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        return NOW if answer.get("purpose") == purpose and by == OWNER else None


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP))
    run(add_workspaces(test_db.app_url, OTHER))


def test_the_row_is_the_tenants_own_names_a_person_and_can_be_taken_back(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            rows = NoNamesRows(db.scoped(TENANT))
            assert await rows.get() is None
            row = NoNamesRow(PRINTER.key_id, OWNER.actor, NOW)
            await rows.put(row, step_up_at=NOW)
            assert await rows.get() == row
            assert await NoNamesRows(db.scoped(OTHER)).get() is None  # behind the tenant wall
            again = NoNamesRow("another-key", OWNER.actor, NOW)
            await rows.put(again, step_up_at=NOW)  # confirmed again for a new key: one row
            assert await rows.get() == again
            assert await rows.clear()
            assert not await rows.clear()
            assert await rows.get() is None
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            with pytest.raises(asyncpg.CheckViolationError):  # a system actor never gives the owner's word
                await conn.execute(
                    "INSERT INTO agentzaaheen.no_customer_names VALUES ($1, $2, $3, $4, $4)",
                    TENANT,
                    PRINTER.key_id,
                    "system:name-check",
                    NOW,
                )
        finally:
            await conn.close()

    run(body())


def _check(db: Database, key: NameKey, tmp_path: Path) -> NameCheck:
    async def database() -> Database:
        return db

    async def signer() -> Hello:
        return Hello()

    return NameCheck(
        database,
        TENANT,
        key=key,
        key_file=KeyFileOnDisk(tmp_path / "names.key"),
        clock=lambda: NOW,
        passkeys=signer,
    )


def test_an_empty_list_holds_replies_until_the_owner_confirms_and_a_name_makes_the_word_moot(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:

            async def database() -> Database:
                return db

            key = NameKey(PRINTER)
            source = HeldNames(AllNamePrints(db.scoped(TENANT)), key)
            word = NoNamesRead(database, TENANT, key)
            check = _check(db, key, tmp_path)

            held = await reply_names(source, word)
            assert (held.state, held.held) == (ReplyNamesState.EMPTY, True)
            assert await check.confirm_no_names({"purpose": "step:other"}, OWNER) is (
                NameCheckVerdict.PASSKEY_FAILED
            )
            assert await check.confirm_no_names({}, ADMIN) is NameCheckVerdict.NOT_ALLOWED
            assert await NoNamesRows(db.scoped(TENANT)).get() is None
            signed: dict[str, object] = {"purpose": no_names_purpose(TENANT, PRINTER.key_id)}
            assert await check.confirm_no_names(signed, OWNER) is NameCheckVerdict.DONE

            through = await reply_names(source, word)  # read fresh: the word counts at once
            assert (through.state, through.held, through.confirmed_at) == (
                ReplyNamesState.CONFIRMED_NONE,
                False,
                NOW,
            )
            status = await check.status()
            assert (status.codes, status.no_names) == (0, NoNamesRow(PRINTER.key_id, OWNER.actor, NOW))

            shop = (await WorkspaceRows(db.scoped(TENANT)).workspaces())[0]
            assert (await check.add_typed(shop, made_up(), ADMIN))[0] is NameCheckVerdict.DONE
            used = await reply_names(source, word)  # the list holds a name: it is used
            assert used.state is ReplyNamesState.READY
            assert used.names is not None
            assert used.names.found_in(f"Dear {made_up()},")
            assert await check.confirm_no_names(signed, OWNER) is NameCheckVerdict.HAS_NAMES

            assert await check.withdraw_no_names(ADMIN) is NameCheckVerdict.DONE
            assert await NoNamesRows(db.scoped(TENANT)).get() is None
            audit = [
                (r.action, r.reason_code, r.actor) for r in await AuditRows(db.scoped(TENANT)).all_rows()
            ]
            assert (NO_NAMES_CONFIRMED, NameCheckVerdict.DONE.value, OWNER.actor) in audit
            assert (NO_NAMES_CONFIRMED, NameCheckVerdict.NOT_ALLOWED.value, ADMIN.actor) in audit
            assert (NO_NAMES_WITHDRAWN, NameCheckVerdict.DONE.value, ADMIN.actor) in audit
            assert made_up() not in repr(audit)

    run(body())


def test_a_word_given_for_another_key_holds_replies_again(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:

            async def database() -> Database:
                return db

            await NoNamesRows(db.scoped(TENANT)).put(
                NoNamesRow("an-older-key", OWNER.actor, NOW), step_up_at=NOW
            )
            key = NameKey(PRINTER)
            found = await reply_names(
                HeldNames(AllNamePrints(db.scoped(TENANT)), key), NoNamesRead(database, TENANT, key)
            )
            assert (found.state, found.held) == (ReplyNamesState.EMPTY, True)

    run(body())
