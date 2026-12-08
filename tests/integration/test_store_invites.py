"""Invites and role changes in the store itself, on a real database (ADR-042 slice 4, migration 0049).

- Revoking is once: a second revoke changes nothing and writes no audit entry.
- An accept whose passkey is already kept (the same device again) leaves nothing behind: no person, no
  membership, no audit entry, and the invite stays pending for a real accept.
- A role change in one scope revokes the old role and grants the new one with its audit entry, all at
  once; taking a role away where there is none changes nothing and writes nothing.
- Disabling twice: the second time changes nothing and writes nothing.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.store import (
    AuditRow,
    Database,
    InviteRow,
    InviteRows,
    Joiner,
    PasskeyRow,
    PasskeyRows,
    UserRows,
)
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run

TENANT = uuid4()
EVA = UUID("00000000-0000-4000-8000-00000000e0b1")
OWNER_ID = UUID("0f0f0f0f-0000-4000-8000-000000000001")
PERSON = UUID("0f0f0f0f-0000-4000-8000-0000000000aa")
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
OWNER_ACTOR = f"user:{OWNER_ID}"


def entry(db: Database, action: str) -> Callable[[AuditRow | None], AuditRow]:
    return Ledger(db, TENANT).chained(
        AuditDraft(
            at=NOW,
            actor=OWNER_ACTOR,
            action=action,
            outcome=AuditOutcome.ALLOW,
            reason_code="members.done",
            correlation_id=uuid4(),
        )
    )


def passkey(credential: bytes) -> PasskeyRow:
    return PasskeyRow(credential, b"k" * 64, 0, "", NOW, rp_id="localhost")


def within[T](test_db: ScratchDb, use: Callable[[Database], Awaitable[T]]) -> T:
    async def body() -> T:
        await add_workspaces(test_db.app_url, TENANT, EVA)
        async with open_db(test_db.app_url) as db:
            await UserRows(db.scoped(TENANT)).add_owner(OWNER_ID, "Test Owner", by="system:identity", at=NOW)
            await PasskeyRows(db.scoped(TENANT)).add(passkey(b"o" * 16), OWNER_ID)
            return await use(db)

    return run(body())


def actions(test_db: ScratchDb) -> list[str]:
    async def body() -> list[str]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            rows = await conn.fetch(
                "SELECT action FROM agentzaaheen.audit_log WHERE tenant_id = $1 ORDER BY seq", TENANT
            )
        finally:
            await conn.close()
        return [r["action"] for r in rows]

    return run(body())


async def an_invite(db: Database, role: str = "member", project: UUID | None = None) -> InviteRow:
    row = InviteRow(
        invite_id=uuid4(),
        role=role,  # type: ignore[arg-type]
        project_id=project,
        token_sha256=uuid4().bytes * 2,
        created_by=OWNER_ACTOR,
        created_at=NOW,
        expires_at=NOW + timedelta(hours=72),
    )
    await InviteRows(db.scoped(TENANT)).add(row)
    return row


def test_an_invite_is_revoked_once(test_db: ScratchDb) -> None:
    async def use(db: Database) -> list[object]:
        rows = InviteRows(db.scoped(TENANT))
        invite = await an_invite(db)
        first = await rows.revoke(
            invite.invite_id, by=OWNER_ACTOR, at=NOW, audit=entry(db, "identity.invite_revoked")
        )
        again = await rows.revoke(
            invite.invite_id, by=OWNER_ACTOR, at=NOW, audit=entry(db, "identity.invite_revoked")
        )
        kept = await rows.get(invite.invite_id)
        return [first, again, kept is not None and kept.revoked_by, await rows.pending(NOW)]

    assert within(test_db, use) == [True, False, OWNER_ACTOR, []]
    assert actions(test_db).count("identity.invite_revoked") == 1


def test_an_accept_with_a_passkey_already_kept_leaves_nothing_behind(test_db: ScratchDb) -> None:
    async def use(db: Database) -> list[object]:
        rows = InviteRows(db.scoped(TENANT))
        invite = await an_invite(db, "viewer", EVA)
        joiner = Joiner(PERSON, "New Person", passkey(b"o" * 16))  # the owner's own device again
        refused = await rows.accept(
            invite.token_sha256, joiner, at=NOW, audit=lambda _i: entry(db, "identity.invite_accepted")
        )
        users = UserRows(db.scoped(TENANT))
        still = [i.invite_id for i in await rows.pending(NOW)]
        # A real device afterwards still gets in: the refused try used nothing up.
        fresh = Joiner(PERSON, "New Person", passkey(b"n" * 16))
        accepted = await rows.accept(
            invite.token_sha256, fresh, at=NOW, audit=lambda _i: entry(db, "identity.invite_accepted")
        )
        memberships = [(m.project_id, m.role) for m in await users.memberships(PERSON)]
        return [refused, still == [invite.invite_id], accepted is not None, memberships]

    assert within(test_db, use) == [None, True, True, [(EVA, "viewer")]]
    assert actions(test_db).count("identity.invite_accepted") == 1


def test_a_role_change_swaps_the_role_in_one_scope_and_taking_none_away_writes_nothing(
    test_db: ScratchDb,
) -> None:
    async def use(db: Database) -> list[object]:
        users = UserRows(db.scoped(TENANT))
        await users.add_owner(PERSON, "Second Owner", by=OWNER_ACTOR, at=NOW)
        out: list[object] = [
            await users.change(
                PERSON, EVA, None, by=OWNER_ACTOR, at=NOW, audit=entry(db, "identity.role_changed")
            ),
            await users.change(
                PERSON, EVA, "member", by=OWNER_ACTOR, at=NOW, audit=entry(db, "identity.role_changed")
            ),
            await users.change(
                PERSON, None, "admin", by=OWNER_ACTOR, at=NOW, audit=entry(db, "identity.role_changed")
            ),
            await users.change(
                PERSON, EVA, None, by=OWNER_ACTOR, at=NOW, audit=entry(db, "identity.role_changed")
            ),
        ]
        active = sorted(
            ((m.project_id, m.role) for m in await users.memberships(PERSON) if m.revoked_at is None), key=str
        )
        out.append(active)
        return out

    assert within(test_db, use) == [False, True, True, True, [(None, "admin")]]
    assert actions(test_db).count("identity.role_changed") == 3  # the refused first change wrote nothing


def test_a_person_is_disabled_once(test_db: ScratchDb) -> None:
    async def use(db: Database) -> list[object]:
        users = UserRows(db.scoped(TENANT))
        await users.add_owner(PERSON, "Second Owner", by=OWNER_ACTOR, at=NOW)
        first = await users.disable_with(PERSON, at=NOW, audit=entry(db, "identity.user_disabled"))
        again = await users.disable_with(PERSON, at=NOW, audit=entry(db, "identity.user_disabled"))
        unknown = await users.disable_with(uuid4(), at=NOW, audit=entry(db, "identity.user_disabled"))
        return [first, again, unknown]

    assert within(test_db, use) == [True, False, False]
    assert actions(test_db).count("identity.user_disabled") == 1
