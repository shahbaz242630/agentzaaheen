"""Saying which project a shared account's item belongs to, on a real database (migration 0071).

Made-up workspaces only (``acme``, ``bright-lamp``): the rule works from each workspace's own data.

- An assignment is the owner's, signed with their passkey for exactly that item and project; an admin
  is refused before any signature, and every decision is audited (the item's key, never its name).
- One item belongs to one workspace at most: moving it clears the old row (an archived one's too).
- The reader's ledger sees every active workspace, each live connection's settings and the assignments.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import asyncpg
import pytest

from agentzaaheen.core.policy.assignments import AssignmentControl, AssignVerdict, purpose
from agentzaaheen.core.runner.connections import OwnerBook, StoreLedger
from agentzaaheen.core.store import (
    AllAssignments,
    Assigned,
    Assignments,
    Connections,
    StoreError,
    StoreErrorCode,
    WorkspaceRow,
    WorkspaceRows,
)
from tests.fixtures.principals import ADMIN, OWNER
from tests.integration.conftest import ScratchDb, connect_as, open_db, run

TENANT = UUID("00000000-0000-4000-8000-0000000007a1")
ACME = UUID("00000000-0000-4000-8000-0000000007a2")
LAMP = UUID("00000000-0000-4000-8000-0000000007a3")
NOW = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
HC = "healthchecks"
KEY = "f" * 40
BY = Assigned(by="user:chairman", at=NOW, step_up_at=NOW)


class Hello:
    """A stand-in Windows Hello: a signature is good when it names the purpose it was asked for."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        self.asked.append(purpose)
        return {"purpose": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: object) -> datetime | None:
        return NOW if answer.get("signed") == purpose else None


async def _world(url: str) -> None:
    async with open_db(url) as db:
        rows = WorkspaceRows(db.scoped(TENANT))
        await rows.add_tenant("Test tenant")
        await rows.add(WorkspaceRow(workspace_id=ACME, slug="acme", name="Acme Tools"))
        await rows.add(WorkspaceRow(workspace_id=LAMP, slug="bright-lamp", name="Bright Lamp"))


@pytest.fixture(autouse=True)
def _tenant(test_db: ScratchDb) -> None:
    run(_world(test_db.app_url))


def _audit(test_db: ScratchDb) -> list[tuple[str, str, str]]:
    async def body() -> list[tuple[str, str, str]]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            rows = await conn.fetch(
                "SELECT outcome, reason_code, target_ref FROM agentzaaheen.audit_log"
                " WHERE tenant_id = $1 AND action = 'settings.assignment' ORDER BY seq",
                TENANT,
            )
        finally:
            await conn.close()
        return [(r["outcome"], r["reason_code"], r["target_ref"]) for r in rows]

    return run(body())


def test_the_owner_assigns_moves_and_clears_an_item_with_a_signed_choice(test_db: ScratchDb) -> None:
    hello = Hello()
    changed: list[str] = []

    async def told(connector: str) -> None:
        changed.append(connector)

    async def body() -> tuple[list[object], dict[str, UUID]]:
        async with open_db(test_db.app_url) as db:
            control = AssignmentControl(
                db, TENANT, passkeys=hello, clock=lambda: NOW, known=lambda c: {KEY}, on_change=told
            )
            seen: list[object] = []
            to_acme = purpose(TENANT, HC, KEY, "acme")
            seen.append(await control.options(HC, KEY, "acme", principal=OWNER) == {"purpose": to_acme})
            seen.append(await control.save(HC, KEY, "acme", None, principal=OWNER))
            seen.append(await control.save(HC, KEY, "acme", {"signed": "other"}, principal=OWNER))
            seen.append(await control.save(HC, KEY, "acme", {"signed": to_acme}, principal=OWNER))
            seen.append(dict(await AllAssignments(db.scoped(TENANT)).of(HC)))
            to_lamp = purpose(TENANT, HC, KEY, "bright-lamp")
            seen.append(await control.save(HC, KEY, "bright-lamp", {"signed": to_lamp}, principal=OWNER))
            seen.append(dict(await AllAssignments(db.scoped(TENANT)).of(HC)))
            clear = purpose(TENANT, HC, KEY, None)
            seen.append(await control.save(HC, KEY, None, {"signed": clear}, principal=OWNER))
            return seen, await AllAssignments(db.scoped(TENANT)).of(HC)

    seen, left = run(body())
    assert seen == [
        True,
        AssignVerdict.NEEDS_PASSKEY,
        AssignVerdict.PASSKEY_FAILED,
        AssignVerdict.SAVED,
        {KEY: ACME},
        AssignVerdict.SAVED,
        {KEY: LAMP},
        AssignVerdict.SAVED,
    ]
    assert left == {}
    assert changed == [HC, HC, HC]
    assert _audit(test_db) == [
        ("deny", "assign.passkey_failed", f"assignment:{HC}:{KEY}"),
        ("allow", "assign.saved", f"assignment:{HC}:{KEY}"),
        ("allow", "assign.saved", f"assignment:{HC}:{KEY}"),
        ("allow", "assign.saved", f"assignment:{HC}:{KEY}"),
    ]


def test_an_admin_or_an_odd_choice_is_refused_before_any_signature(test_db: ScratchDb) -> None:
    hello = Hello()

    async def body() -> list[object]:
        async with open_db(test_db.app_url) as db:
            control = AssignmentControl(db, TENANT, passkeys=hello, clock=lambda: NOW, known=lambda c: {KEY})
            seen: list[object] = [
                await control.save(HC, KEY, "acme", {"signed": "x"}, principal=ADMIN),
                await control.save(HC, "k" * 40, "acme", None, principal=OWNER),  # not in the newest read
                await control.save(HC, KEY, "nowhere", None, principal=OWNER),
                await control.save("Bad", KEY, "acme", None, principal=OWNER),
            ]
            for principal, slug in ((ADMIN, "acme"), (OWNER, "nowhere")):
                try:
                    await control.options(HC, KEY, slug, principal=principal)
                except Exception as exc:  # noqa: BLE001  # the code is what is checked
                    seen.append(getattr(exc, "code", None))
            unknown_open = AssignmentControl(db, TENANT, passkeys=hello, clock=lambda: NOW)  # no known list
            seen.append(await unknown_open.save(HC, "k" * 40, "acme", None, principal=OWNER))
            return seen

    assert run(body()) == [
        AssignVerdict.NOT_ALLOWED,
        AssignVerdict.UNKNOWN_ITEM,
        AssignVerdict.UNKNOWN_PROJECT,
        AssignVerdict.BAD_ITEM,
        "assign.not_allowed",
        "assign.unknown_project",
        AssignVerdict.NEEDS_PASSKEY,
    ]
    assert hello.asked == []
    reasons = [reason for _, reason, _ in _audit(test_db)]
    assert reasons == [
        "assign.not_allowed",
        "assign.unknown_item",
        "assign.unknown_project",
        "assign.bad_item",
    ]
    assert ("deny", "assign.bad_item", "assignment:unknown") in _audit(test_db)


def test_one_item_belongs_to_one_workspace_at_most(test_db: ScratchDb) -> None:
    async def body() -> list[object]:
        async with open_db(test_db.app_url) as db:
            acme = Assignments(db.scoped(TENANT, ACME))
            seen: list[object] = [await acme.add(HC, KEY, BY), await acme.add(HC, KEY, BY)]
            try:
                await Assignments(db.scoped(TENANT, LAMP)).add(HC, KEY, BY)
            except StoreError as exc:
                seen.append(exc.code)
            seen.append(await acme.keys(HC))
            seen.append(await acme.keys("other"))
            seen.append(await acme.clear(HC, KEY))
            seen.append(await acme.clear(HC, KEY))
            return seen

    assert run(body()) == [True, False, StoreErrorCode.CONFLICT, [KEY], [], True, False]


def test_moving_clears_an_archived_workspaces_row_too(test_db: ScratchDb) -> None:
    async def body() -> dict[str, UUID]:
        async with open_db(test_db.app_url) as db:
            await Assignments(db.scoped(TENANT, ACME)).add(HC, KEY, BY)
            conn = await asyncpg.connect(test_db.admin_url)
            try:
                await conn.execute(
                    "UPDATE agentzaaheen.workspaces SET state = 'archived',"
                    " state_changed_by = 'user:chairman', step_up_at = now() WHERE workspace_id = $1",
                    ACME,
                )
            finally:
                await conn.close()
            everywhere = AllAssignments(db.scoped(TENANT))
            assert await everywhere.of(HC) == {}  # an archived workspace's row is not read
            assert await everywhere.move(HC, KEY, LAMP, BY)
            return await everywhere.of(HC)

    assert run(body()) == {KEY: LAMP}


def test_the_readers_ledger_sees_workspaces_settings_and_assignments(test_db: ScratchDb) -> None:
    async def body() -> OwnerBook:
        async with open_db(test_db.app_url) as db:
            await Connections(db.scoped(TENANT, ACME)).upsert(
                HC,
                settings={"tag": "writer"},
                probe_codes=("probe.read_ok", "probe.write_refused"),
                probed_at=NOW,
                by="user:chairman",
                at=NOW,
            )
            await Assignments(db.scoped(TENANT, LAMP)).add(HC, KEY, BY)
            return await StoreLedger(db.scoped(TENANT)).owner_book(HC)

    book = run(body())
    # In any order: it is that of creation, and a laptop's Docker clock can step back between the two.
    assert set(book.workspaces) == {(ACME, "acme", "Acme Tools"), (LAMP, "bright-lamp", "Bright Lamp")}
    assert len(book.workspaces) == 2
    assert book.settings == {ACME: {"tag": "writer"}}
    assert book.assigned == {KEY: LAMP}
