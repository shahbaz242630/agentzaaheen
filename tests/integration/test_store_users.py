"""Users and memberships on a real database (ADR-042 slice 1, migration 0035).

- The migration gives every tenant exactly one owner, under the id past approvals already hold
  and the old actor ``user:chairman``; every passkey, revoked ones too, now names that owner and
  ``localhost``, and nothing else about a passkey changes.
- The audit log says once that ``user:chairman`` is now ``user:<uuid>``; the chain still verifies,
  and running the set-up again writes nothing more.
- A fresh install's first passkey makes the owner, the membership and the passkey together, or none.
- The database keeps its own rules: walls between tenants, no deleting, revoked and disabled stay so,
  an owner owns the whole tenant, and a tenant that had an owner always keeps one (checked at commit).
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, time, timedelta
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import asyncpg
import pytest
from pydantic import SecretStr

from agentzaaheen.core.policy import Ledger, link_owner
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.store import (
    IDENTITY,
    LEGACY_ACTOR,
    LEGACY_OWNER_ID,
    MIGRATIONS,
    OWNER_LINKED,
    Database,
    MembershipRow,
    PasskeyRow,
    PasskeyRows,
    SettingsRow,
    StoreError,
    StoreErrorCode,
    TenantSettingsRows,
    UserRows,
    migrate,
)
from agentzaaheen.core.store.migrations import m0035_users
from tests.fixtures.recovery import recover
from tests.integration.conftest import (
    OWNER,
    ScratchDb,
    add_workspaces,
    connect_as,
    drop_database,
    empty_database,
    open_db,
    run,
)
from tests.unit.test_log_door_lines import lines
from tools import laptop_db

TENANT = uuid4()
OTHER = uuid4()
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
CHAIRMAN = "user:chairman"


def _passkey(mark: bytes, **extra: object) -> PasskeyRow:
    return PasskeyRow(mark * 16, b"k" * 64, 0, CHAIRMAN, NOW, **extra)  # type: ignore[arg-type]


def within[T](test_db: ScratchDb, use: Callable[[Database], Awaitable[T]]) -> T:
    async def body() -> T:
        async with open_db(test_db.app_url) as db:
            return await use(db)

    return run(body())


async def _tenant(db: Database, tenant: UUID = TENANT) -> UserRows:
    from agentzaaheen.core.store import WorkspaceRows  # noqa: PLC0415  # only this helper needs it

    await WorkspaceRows(db.scoped(tenant)).add_tenant("Test tenant")
    return UserRows(db.scoped(tenant))


async def _legacy_owner(url: str, tenant: UUID) -> None:
    """The owner as migration 0035 makes it, written by hand for a tenant made after the migration."""
    conn = await connect_as(url, tenant)
    try:
        async with conn.transaction():
            await conn.execute(
                "INSERT INTO agentzaaheen.users (tenant_id, user_id, display_name, created_by, created_at,"
                " legacy_actor) VALUES ($1, $2, 'Chairman', 'system:identity', $3, 'user:chairman')",
                tenant,
                LEGACY_OWNER_ID,
                NOW,
            )
            await conn.execute(
                "INSERT INTO agentzaaheen.memberships (tenant_id, user_id, project_id, role, granted_by,"
                " granted_at) VALUES ($1, $2, NULL, 'owner', 'system:identity', $3)",
                tenant,
                LEGACY_OWNER_ID,
                NOW,
            )
    finally:
        await conn.close()


def test_the_legacy_owner_id_is_the_one_past_approvals_hold() -> None:
    assert uuid5(NAMESPACE_URL, "agentzaaheen:user:chairman") == LEGACY_OWNER_ID
    assert str(LEGACY_OWNER_ID) in m0035_users.SQL  # the literal in the migration is the same id


# ---------------------------------------------------------------------------------------- the migration


async def _as_owner(conn: asyncpg.Connection[asyncpg.Record], tenant: UUID, sql: str, *args: object) -> None:
    async with conn.transaction():  # the walls hold for the owner too
        await conn.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant))
        await conn.execute(sql, *args)


_ADD_PASSKEY = (
    "INSERT INTO agentzaaheen.passkeys (tenant_id, credential_id, public_key, sign_count, created_by,"
    " created_at, last_used_at, revoked_at) VALUES ($1, $2, $3, $4, 'user:chairman', $5, $6, $7)"
)
_PASSKEY_COLUMNS = (
    "SELECT tenant_id, credential_id, public_key, sign_count, created_by, created_at, last_used_at,"
    " revoked_at"
    " FROM agentzaaheen.passkeys ORDER BY tenant_id, credential_id"
)


def test_the_migration_makes_one_owner_per_tenant_and_gives_them_every_passkey(test_db: ScratchDb) -> None:
    name = empty_database(test_db.server)
    owner_url = test_db.server.url(OWNER, test_db.server.owner_password, name)
    named, plain, passkey_only = uuid4(), uuid4(), uuid4()

    async def body() -> None:
        async with open_db(owner_url) as db:
            await migrate(db, MIGRATIONS[:34])
        conn = await asyncpg.connect(owner_url)
        try:
            for tenant in (named, plain):
                await _as_owner(
                    conn,
                    tenant,
                    "INSERT INTO agentzaaheen.tenants (tenant_id, name) VALUES ($1, 'T')",
                    tenant,
                )
            await _as_owner(
                conn,
                named,
                "INSERT INTO agentzaaheen.tenant_settings (tenant_id, owner_display_name, changed_by,"
                " changed_at, step_up_at) VALUES ($1, 'Founder', 'user:chairman', $2, $2)",
                named,
                NOW,
            )
            # One revoked passkey (used once) and the active one; a tenant whose only row is a passkey.
            earlier = NOW - timedelta(days=30)
            await _as_owner(conn, named, _ADD_PASSKEY, named, b"r" * 16, b"k" * 64, 7, earlier, earlier, NOW)
            await _as_owner(conn, named, _ADD_PASSKEY, named, b"a" * 16, b"k" * 64, 2, NOW, None, None)
            await _as_owner(
                conn, passkey_only, _ADD_PASSKEY, passkey_only, b"p" * 16, b"k" * 64, 0, NOW, None, None
            )
            await conn.execute("SELECT set_config('app.tenant_id', $1, false)", str(named))
            await conn.execute("ALTER TABLE agentzaaheen.passkeys NO FORCE ROW LEVEL SECURITY")
            before = [dict(r) for r in await conn.fetch(_PASSKEY_COLUMNS)]
            await conn.execute("ALTER TABLE agentzaaheen.passkeys FORCE ROW LEVEL SECURITY")
        finally:
            await conn.close()

        async with open_db(owner_url) as db:
            assert await migrate(db, MIGRATIONS[:35]) == [35]

        conn = await asyncpg.connect(owner_url)
        try:
            for table in ("users", "memberships", "passkeys", "tenants"):
                await conn.execute(f"ALTER TABLE agentzaaheen.{table} NO FORCE ROW LEVEL SECURITY")
            users = await conn.fetch(
                "SELECT tenant_id, user_id, display_name, created_by, legacy_actor, disabled_at"
                " FROM agentzaaheen.users"
            )
            memberships = await conn.fetch(
                "SELECT tenant_id, user_id, project_id, role, granted_by, revoked_at"
                " FROM agentzaaheen.memberships"
            )
            passkeys = await conn.fetch("SELECT tenant_id, user_id, rp_id FROM agentzaaheen.passkeys")
            after = [dict(r) for r in await conn.fetch(_PASSKEY_COLUMNS)]
            made = await conn.fetchval(
                "SELECT name FROM agentzaaheen.tenants WHERE tenant_id = $1", passkey_only
            )
            defaults = await conn.fetch(
                "SELECT column_name, column_default, is_nullable FROM information_schema.columns"
                " WHERE table_schema = 'agentzaaheen' AND table_name = 'passkeys'"
                " AND column_name IN ('user_id', 'rp_id')"
            )
        finally:
            await conn.close()

        names = {r["tenant_id"]: r["display_name"] for r in users}
        assert names == {named: "Founder", plain: "Chairman", passkey_only: "Chairman"}
        assert {(r["user_id"], r["created_by"], r["legacy_actor"], r["disabled_at"]) for r in users} == {
            (LEGACY_OWNER_ID, IDENTITY, LEGACY_ACTOR, None)
        }
        assert sorted(
            (r["tenant_id"], r["user_id"], r["project_id"], r["role"]) for r in memberships
        ) == sorted((t, LEGACY_OWNER_ID, None, "owner") for t in (named, plain, passkey_only))
        assert {r["granted_by"] for r in memberships} == {IDENTITY}
        assert {(r["user_id"], r["rp_id"]) for r in passkeys} == {(LEGACY_OWNER_ID, "localhost")}
        assert len(passkeys) == 3
        assert after == before  # the revoked passkey, and every other, is exactly as it was
        assert made == "Tenant"
        assert {r["column_name"]: (r["column_default"], r["is_nullable"]) for r in defaults} == {
            "user_id": (None, "NO"),
            "rp_id": (None, "NO"),
        }

    try:
        run(body())
    finally:
        drop_database(test_db.server, name)


def test_a_replaced_passkey_still_cannot_be_brought_back(test_db: ScratchDb) -> None:
    """The revoked passkey's trigger is still on after the migration: it cannot be changed or brought back."""

    async def use(db: Database) -> None:
        rows = PasskeyRows(db.scoped(TENANT))
        await _tenant(db)
        assert await rows.add_first(_passkey(b"a"))
        assert await recover(db, TENANT, _passkey(b"b"))

    within(test_db, use)

    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(
                    "UPDATE agentzaaheen.passkeys SET revoked_at = NULL WHERE credential_id = $1", b"a" * 16
                )
        finally:
            await conn.close()

    run(body())


# ------------------------------------------------------------------------------------- the bridging entry


def test_the_owner_is_linked_once_and_the_chain_still_verifies(test_db: ScratchDb) -> None:
    async def use(db: Database) -> tuple[bool, bool, bool, bool]:
        await _tenant(db)
        await _tenant(db, OTHER)
        ledger = Ledger(db, TENANT)
        await ledger.record(  # an old entry under the old actor, hashed for good
            AuditDraft(
                at=NOW,
                actor=CHAIRMAN,
                action="passkey.enrol",
                outcome=AuditOutcome.ALLOW,
                reason_code="passkey.enrolled",
                correlation_id=uuid4(),
            )
        )
        await _legacy_owner(test_db.app_url, TENANT)
        first = await link_owner(db, TENANT, now=NOW)
        again = await link_owner(db, TENANT, now=NOW)
        fresh = await link_owner(db, OTHER, now=NOW)  # a fresh install's tenant has no old owner
        return first, again, fresh, (await ledger.verify()).ok

    assert within(test_db, use) == (True, False, False, True)

    async def entries() -> list[asyncpg.Record]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            return await conn.fetch(
                "SELECT actor, action, outcome, target_ref, details FROM agentzaaheen.audit_log ORDER BY seq"
            )
        finally:
            await conn.close()

    rows = run(entries())
    assert [r["action"] for r in rows] == ["passkey.enrol", OWNER_LINKED]
    linked = rows[-1]
    owner = f"user:{LEGACY_OWNER_ID}"
    assert (linked["actor"], linked["outcome"], linked["target_ref"]) == (IDENTITY, "info", owner)
    assert json.loads(linked["details"]) == {"was": "user:chairman", "now": owner}  # ids only, never a name


def test_the_set_up_writes_the_link_once_however_often_it_runs(
    test_db: ScratchDb, capsys: pytest.CaptureFixture[str]
) -> None:
    server = test_db.server
    name = f"e_{uuid4().hex}"

    async def admin(*statements: str) -> None:
        conn = await asyncpg.connect(server.admin_url)
        try:
            for statement in statements:
                await conn.execute(statement)
        finally:
            await conn.close()

    async def linked(url: SecretStr) -> tuple[int, bool]:
        async with open_db(url.get_secret_value()) as db:
            ok = (await Ledger(db, laptop_db.LAPTOP_TENANT).verify()).ok
        conn = await connect_as(url.get_secret_value(), laptop_db.LAPTOP_TENANT)
        try:
            count = await conn.fetchval(
                "SELECT count(*) FROM agentzaaheen.audit_log WHERE action = $1", OWNER_LINKED
            )
        finally:
            await conn.close()
        return int(count), ok

    try:
        url = run(laptop_db.set_up(server.admin_url, name))  # a fresh install: no owner from before
        assert run(linked(url)) == (0, True)
        run(_legacy_owner(url.get_secret_value(), laptop_db.LAPTOP_TENANT))  # as the migration makes it
        run(laptop_db.set_up(server.admin_url, name))
        run(laptop_db.set_up(server.admin_url, name))
        assert run(linked(url)) == (1, True)
        (line,) = lines(capsys, "identity_owner_linked")  # once, in plain English, with ids only
        assert line["what"] == (
            f"The owner who was called user:chairman is now user:{LEGACY_OWNER_ID};"
            " the audit log says so once."
        )
    finally:
        run(
            admin(
                f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)',
                f"DROP ROLE IF EXISTS {laptop_db.APP}, {laptop_db.OWNER}",
            )
        )


# ------------------------------------------------------------------------------------ the fresh install


def test_a_fresh_installs_first_passkey_makes_the_owner_and_their_membership(test_db: ScratchDb) -> None:
    async def use(db: Database) -> None:
        users = await _tenant(db)
        await TenantSettingsRows(db.scoped(TENANT)).put(
            SettingsRow("Asia/Dubai", time(5), time(7), "monday", "Founder", "Agent Zaaheen", CHAIRMAN, NOW),
            step_up_at=NOW,
        )
        rows = PasskeyRows(db.scoped(TENANT))
        assert await users.owners() == []
        assert await rows.add_first(_passkey(b"a", rp_id="localhost"))
        (owner,) = await users.owners()
        assert owner.user_id != LEGACY_OWNER_ID
        assert (owner.display_name, owner.created_by, owner.legacy_actor) == ("Founder", IDENTITY, None)
        assert await users.memberships(owner.user_id) == [
            MembershipRow(owner.user_id, None, "owner", IDENTITY, NOW)
        ]
        active = await rows.active()
        assert active is not None
        assert (active.user_id, active.rp_id) == (owner.user_id, "localhost")
        assert not await rows.add_first(_passkey(b"b"))  # not the first any more, and no second owner made
        assert [u.user_id for u in await users.users()] == [owner.user_id]
        assert await users.get(owner.user_id) == owner
        assert await users.get(uuid4()) is None
        # Recovery keeps the passkey on the same person.
        assert await recover(db, TENANT, _passkey(b"c"))
        replaced = await rows.active()
        assert replaced is not None
        assert replaced.user_id == owner.user_id

    within(test_db, use)


def test_a_first_passkey_without_a_tenant_row_or_settings_makes_both_owner_and_tenant(
    test_db: ScratchDb,
) -> None:
    async def use(db: Database) -> None:
        assert await PasskeyRows(db.scoped(TENANT)).add_first(_passkey(b"a"))
        (owner,) = await UserRows(db.scoped(TENANT)).owners()
        assert owner.display_name == "Chairman"

    within(test_db, use)


def test_a_first_passkey_the_database_refuses_leaves_no_owner_behind(test_db: ScratchDb) -> None:
    async def use(db: Database) -> None:
        users = await _tenant(db)
        rows = PasskeyRows(db.scoped(TENANT))
        with pytest.raises(StoreError) as caught:  # a host name the database refuses
            await rows.add_first(_passkey(b"a", rp_id="Not A Host"))
        assert caught.value.code is StoreErrorCode.REJECTED
        assert await users.users() == []
        assert await rows.active() is None

    within(test_db, use)


def test_two_first_passkeys_at_once_make_one_owner(test_db: ScratchDb) -> None:
    import asyncio  # noqa: PLC0415  # only this test races

    async def use(db: Database) -> None:
        users = await _tenant(db)
        rows = PasskeyRows(db.scoped(TENANT))
        done = await asyncio.gather(rows.add_first(_passkey(b"a")), rows.add_first(_passkey(b"b")))
        assert sorted(done) == [False, True]
        assert len(await users.users()) == 1

    within(test_db, use)


# --------------------------------------------------------------------------------- the database's rules


def test_another_tenant_sees_no_user_and_no_membership(test_db: ScratchDb) -> None:
    async def use(db: Database) -> tuple[int, int]:
        await (await _tenant(db)).add_owner(uuid4(), "Owner", by=IDENTITY, at=NOW)
        other = await _tenant(db, OTHER)
        return len(await other.users()), len(await other.owners())

    assert within(test_db, use) == (0, 0)

    async def raw() -> tuple[int, int]:
        conn = await connect_as(test_db.app_url, OTHER)
        try:  # no WHERE clause: the wall alone decides
            users = await conn.fetchval("SELECT count(*) FROM agentzaaheen.users")
            members = await conn.fetchval("SELECT count(*) FROM agentzaaheen.memberships")
        finally:
            await conn.close()
        return int(users), int(members)

    assert run(raw()) == (0, 0)


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM agentzaaheen.users",
        "DELETE FROM agentzaaheen.memberships",
        "UPDATE agentzaaheen.users SET legacy_actor = 'user:chairman'",
        "UPDATE agentzaaheen.users SET user_id = gen_random_uuid()",
        "UPDATE agentzaaheen.users SET created_by = 'system:other'",
        "UPDATE agentzaaheen.memberships SET role = 'viewer'",
        "UPDATE agentzaaheen.memberships SET project_id = NULL",
        "UPDATE agentzaaheen.memberships SET granted_by = 'system:other'",
        "UPDATE agentzaaheen.passkeys SET user_id = gen_random_uuid()",
        "UPDATE agentzaaheen.passkeys SET rp_id = 'example.com'",
    ],
)
def test_the_app_cannot_delete_or_rewrite_who_someone_is(test_db: ScratchDb, statement: str) -> None:
    within(test_db, lambda db: PasskeyRows(db.scoped(TENANT)).add_first(_passkey(b"a")))

    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute(statement)
        finally:
            await conn.close()

    run(body())


def test_revoked_stays_revoked_and_disabled_stays_disabled(test_db: ScratchDb) -> None:
    keeper, leaver = uuid4(), uuid4()

    async def use(db: Database) -> None:
        users = await _tenant(db)
        await users.add_owner(keeper, "Keeper", by=IDENTITY, at=NOW)
        await users.add_owner(leaver, "Leaver", by=IDENTITY, at=NOW)
        assert await users.revoke(leaver, None, at=NOW)
        assert not await users.revoke(leaver, None, at=NOW)  # nothing active left to revoke
        assert await users.disable(leaver, at=NOW)
        assert not await users.disable(leaver, at=NOW)
        assert [u.user_id for u in await users.owners()] == [keeper]

    within(test_db, use)

    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            for statement in (
                "UPDATE agentzaaheen.memberships SET revoked_at = NULL WHERE user_id = $1",
                "UPDATE agentzaaheen.users SET disabled_at = NULL WHERE user_id = $1",
                "UPDATE agentzaaheen.users SET display_name = 'Back' WHERE user_id = $1",
            ):
                with pytest.raises(asyncpg.CheckViolationError):
                    await conn.execute(statement, leaver)
        finally:
            await conn.close()

    run(body())


def test_the_last_owner_cannot_be_revoked_or_disabled_but_one_of_two_can(test_db: ScratchDb) -> None:
    first, second = uuid4(), uuid4()

    async def use(db: Database) -> None:
        users = await _tenant(db)
        await users.add_owner(first, "First", by=IDENTITY, at=NOW)
        for take_away in (users.revoke(first, None, at=NOW), users.disable(first, at=NOW)):
            with pytest.raises(StoreError) as caught:  # refused when the change commits
                await take_away
            assert caught.value.code is StoreErrorCode.REJECTED
        assert [u.user_id for u in await users.owners()] == [first]
        await users.add_owner(second, "Second", by=IDENTITY, at=NOW)
        assert await users.revoke(first, None, at=NOW)
        with pytest.raises(StoreError):
            await users.disable(second, at=NOW)  # now the only owner
        assert [u.user_id for u in await users.owners()] == [second]

    within(test_db, use)


def test_a_hand_over_in_one_transaction_is_allowed(test_db: ScratchDb) -> None:
    """The owner check runs at commit: a new owner added and the old one revoked together is fine."""
    first, second = uuid4(), uuid4()
    within(test_db, _tenant)
    within(test_db, lambda db: UserRows(db.scoped(TENANT)).add_owner(first, "First", by=IDENTITY, at=NOW))

    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            async with conn.transaction():
                await conn.execute(
                    "UPDATE agentzaaheen.memberships SET revoked_at = $2 WHERE user_id = $1", first, NOW
                )
                await conn.execute(
                    "INSERT INTO agentzaaheen.users (tenant_id, user_id, display_name, created_by,"
                    " created_at) VALUES ($1, $2, 'Second', 'system:identity', $3)",
                    TENANT,
                    second,
                    NOW,
                )
                await conn.execute(
                    "INSERT INTO agentzaaheen.memberships (tenant_id, user_id, role, granted_by, granted_at)"
                    " VALUES ($1, $2, 'owner', 'system:identity', $3)",
                    TENANT,
                    second,
                    NOW,
                )
        finally:
            await conn.close()

    run(body())
    owners = within(test_db, lambda db: UserRows(db.scoped(TENANT)).owners())
    assert [u.user_id for u in owners] == [second]


def test_a_tenant_that_never_had_an_owner_is_not_made_to_have_one(test_db: ScratchDb) -> None:
    viewer, project = uuid4(), uuid4()
    run(add_workspaces(test_db.app_url, TENANT, project))

    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO agentzaaheen.users (tenant_id, user_id, display_name, created_by,"
                    " created_at) VALUES ($1, $2, 'Viewer', 'system:identity', $3)",
                    TENANT,
                    viewer,
                    NOW,
                )
                await conn.execute(
                    "INSERT INTO agentzaaheen.memberships (tenant_id, user_id, project_id, role, granted_by,"
                    " granted_at) VALUES ($1, $2, $3, 'viewer', 'system:identity', $4)",
                    TENANT,
                    viewer,
                    project,
                    NOW,
                )
        finally:
            await conn.close()

    run(body())

    async def use(db: Database) -> list[MembershipRow]:
        users = UserRows(db.scoped(TENANT))
        assert await users.revoke(viewer, project, at=NOW)
        assert await users.disable(viewer, at=NOW)
        return await users.memberships(viewer)

    (kept,) = within(test_db, use)
    assert (kept.project_id, kept.role, kept.revoked_at) == (project, "viewer", NOW)


@pytest.mark.parametrize(
    ("role", "scoped", "error"),
    [
        ("owner", True, asyncpg.CheckViolationError),  # an owner owns the whole tenant, never one workspace
        ("boss", False, asyncpg.CheckViolationError),  # only the four roles
        ("admin", False, asyncpg.UniqueViolationError),  # one active tenant-wide membership already
    ],
)
def test_memberships_keep_their_rules(
    test_db: ScratchDb, role: str, scoped: bool, error: type[Exception]
) -> None:
    user, project = uuid4(), uuid4()
    run(add_workspaces(test_db.app_url, TENANT, project))
    within(test_db, lambda db: UserRows(db.scoped(TENANT)).add_owner(user, "Owner", by=IDENTITY, at=NOW))

    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            with pytest.raises(error):
                await conn.execute(
                    "INSERT INTO agentzaaheen.memberships (tenant_id, user_id, project_id, role, granted_by,"
                    " granted_at) VALUES ($1, $2, $3, $4, 'system:identity', $5)",
                    TENANT,
                    user,
                    project if scoped else None,
                    role,
                    NOW,
                )
            # One active membership per workspace, too; a different workspace is another scope.
            add = (
                "INSERT INTO agentzaaheen.memberships (tenant_id, user_id, project_id, role, granted_by,"
                " granted_at) VALUES ($1, $2, $3, 'member', 'system:identity', $4)"
            )
            await conn.execute(add, TENANT, user, project, NOW)
            with pytest.raises(asyncpg.UniqueViolationError):
                await conn.execute(add, TENANT, user, project, NOW)
        finally:
            await conn.close()

    run(body())


@pytest.mark.parametrize("display_name", ["", " Padded", "Two\nlines", "x" * 61])
def test_a_display_name_follows_the_owner_name_rules(test_db: ScratchDb, display_name: str) -> None:
    async def use(db: Database) -> None:
        users = await _tenant(db)
        with pytest.raises(StoreError) as caught:
            await users.add_owner(uuid4(), display_name, by=IDENTITY, at=NOW)
        assert caught.value.code is StoreErrorCode.REJECTED
        assert await users.users() == []  # the user and the membership, both or neither

    within(test_db, use)


def test_only_the_old_owner_can_carry_the_old_actor(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT))
    run(_legacy_owner(test_db.app_url, TENANT))

    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            add = (
                "INSERT INTO agentzaaheen.users (tenant_id, user_id, display_name, created_by, created_at,"
                " legacy_actor) VALUES ($1, $2, 'Someone', 'system:identity', $3, $4)"
            )
            with pytest.raises(asyncpg.CheckViolationError):  # another id under the old actor
                await conn.execute(add, TENANT, uuid4(), NOW, "user:chairman")
            with pytest.raises(asyncpg.CheckViolationError):  # an old actor that never existed
                await conn.execute(add, TENANT, LEGACY_OWNER_ID, NOW, "user:someone")
        finally:
            await conn.close()

    run(body())
