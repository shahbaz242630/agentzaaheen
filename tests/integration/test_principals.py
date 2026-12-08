"""Who acts, read from users and memberships, and the four checks widened by migration 0036 (ADR-042 slice 2).

- A person's role is their active tenant-wide membership; a disabled user, a revoked membership or an
  unknown id is nobody. Workspace memberships do not give a tenant role (slice 4).
- The owner from before users existed is found first; an old ``user:chairman`` row shows under the
  owner's name, as ``user:<uuid>`` rows do.
- New rows may name ``user:<uuid>``; rows kept as ``user:chairman`` stay valid; anything else is refused.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, time
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.policy import Principal, Role, display_names, owner_of, principal_of
from agentzaaheen.core.store import (
    LEGACY_OWNER_ID,
    Board,
    BoardChannel,
    BoardKind,
    BoardMessage,
    Database,
    LeftLaptop,
    SettingsRow,
    StoreError,
    TenantSettingsRows,
    UserRows,
    WorkspaceRows,
)
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_store_users import _legacy_owner

TENANT = uuid4()
EVA = uuid4()
NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
ADMIN_ID = uuid4()


async def _person(url: str, user_id: UUID, name: str, *grants: tuple[UUID | None, str]) -> None:
    """A user with the given memberships (scope, role), written as the app would."""
    conn = await connect_as(url, TENANT)
    try:
        async with conn.transaction():
            await conn.execute(
                "INSERT INTO agentzaaheen.users (tenant_id, user_id, display_name, created_by, created_at)"
                " VALUES ($1, $2, $3, 'system:identity', $4)",
                TENANT,
                user_id,
                name,
                NOW,
            )
            for scope, role in grants:
                await conn.execute(
                    "INSERT INTO agentzaaheen.memberships (tenant_id, user_id, project_id, role, granted_by,"
                    " granted_at) VALUES ($1, $2, $3, $4, 'system:identity', $5)",
                    TENANT,
                    user_id,
                    scope,
                    role,
                    NOW,
                )
    finally:
        await conn.close()


def _with_people[T](test_db: ScratchDb, check: Callable[[Database], Awaitable[T]]) -> T:
    async def body() -> T:
        async with open_db(test_db.app_url) as db:
            await WorkspaceRows(db.scoped(TENANT)).add_tenant("Test tenant")
            await add_workspaces(test_db.app_url, TENANT, EVA)
            await _legacy_owner(test_db.app_url, TENANT)
            await _person(test_db.app_url, ADMIN_ID, "Admin", (None, "admin"), (EVA, "member"))
            return await check(db)

    return run(body())


def test_a_persons_role_is_their_active_tenant_wide_membership(test_db: ScratchDb) -> None:
    async def check(db: Database) -> list[Principal | None]:
        return [
            await principal_of(db, TENANT, LEGACY_OWNER_ID),
            await principal_of(db, TENANT, ADMIN_ID),
            await principal_of(db, TENANT, uuid4()),
        ]

    assert _with_people(test_db, check) == [
        Principal(role=Role.OWNER, user_id=LEGACY_OWNER_ID),
        # The workspace membership gives no tenant role; it is carried as a workspace role (ADR-042 slice 4).
        Principal(role=Role.ADMIN, user_id=ADMIN_ID, workspace_roles=((EVA, Role.MEMBER),)),
        None,
    ]


def test_a_disabled_person_is_nobody_and_one_with_only_a_workspace_role_sees_only_that_workspace(
    test_db: ScratchDb,
) -> None:
    worker, gone = uuid4(), uuid4()

    async def check(db: Database) -> list[Principal | None]:
        await _person(test_db.app_url, worker, "Worker", (EVA, "member"))
        await _person(test_db.app_url, gone, "Gone", (None, "member"))
        users = UserRows(db.scoped(TENANT))
        member = await principal_of(db, TENANT, gone)
        await users.disable(gone, at=NOW)
        await users.revoke(ADMIN_ID, None, at=NOW)
        return [
            member,
            await principal_of(db, TENANT, gone),
            await principal_of(db, TENANT, worker),
            await principal_of(db, TENANT, ADMIN_ID),
        ]

    # Slice 4: someone with only a workspace role is somebody there (and a viewer of nothing else).
    only_eva = ((EVA, Role.MEMBER),)
    assert _with_people(test_db, check) == [
        Principal(role=Role.MEMBER, user_id=gone),
        None,
        Principal(role=Role.VIEWER, user_id=worker, tenant_role=None, workspace_roles=only_eva),
        Principal(role=Role.VIEWER, user_id=ADMIN_ID, tenant_role=None, workspace_roles=only_eva),
    ]


def test_the_owner_from_before_is_found_first_and_old_rows_show_under_their_name(test_db: ScratchDb) -> None:
    async def check(db: Database) -> tuple[Principal | None, dict[str, str], Principal | None]:
        empty = uuid4()
        await WorkspaceRows(db.scoped(empty)).add_tenant("Empty tenant")
        return await owner_of(db, TENANT), await display_names(db, TENANT), await owner_of(db, empty)

    owner, names, nobody = _with_people(test_db, check)
    assert owner == Principal(role=Role.OWNER, user_id=LEGACY_OWNER_ID)
    assert names == {
        f"user:{LEGACY_OWNER_ID}": "Chairman",
        "user:chairman": "Chairman",  # an old row: never rewritten, shown as the owner
        f"user:{ADMIN_ID}": "Admin",
    }
    assert nobody is None  # a fresh install before its first passkey has no owner


def _settings(changed_by: str) -> SettingsRow:
    return SettingsRow("Asia/Dubai", time(5), time(7), "monday", "Founder", "Agent Zaaheen", changed_by, NOW)


@pytest.mark.parametrize(
    ("actor", "kept"),
    [
        (f"user:{uuid4()}", True),
        ("user:chairman", True),
        ("system:identity", True),
        ("user:viewer", False),
        ("user:" + "A" * 36, False),
    ],
)
def test_the_widened_checks_take_a_person_by_id_or_the_old_name_and_nothing_else(
    test_db: ScratchDb, actor: str, kept: bool
) -> None:
    async def body() -> list[bool]:
        async with open_db(test_db.app_url) as db:
            await WorkspaceRows(db.scoped(TENANT)).add_tenant("Test tenant")
            await add_workspaces(test_db.app_url, TENANT, EVA)

            async def settings() -> None:
                await TenantSettingsRows(db.scoped(TENANT)).put(_settings(actor), step_up_at=NOW)

            async def left() -> None:
                await LeftLaptop(db.scoped(TENANT, EVA)).record(
                    [("0a1b2c3d", "clean")],
                    kind="passage",
                    destination="our_server",
                    why="chat.question",
                    approved_by=actor,
                    at=NOW,
                )

            results = []
            for write in (settings, left):
                try:
                    await write()
                    results.append(True)
                except StoreError:
                    results.append(False)
            return results

    assert run(body()) == [kept, kept]


@pytest.mark.parametrize(
    ("author", "kept"),
    [(f"user:{uuid4()}", True), ("user:chairman", True), ("user:viewer", False)],
)
def test_the_board_takes_a_person_by_id_and_keeps_old_messages_valid(
    test_db: ScratchDb, author: str, kept: bool
) -> None:
    async def body() -> bool:
        async with open_db(test_db.app_url) as db:
            await WorkspaceRows(db.scoped(TENANT)).add_tenant("Test tenant")
            await add_workspaces(test_db.app_url, TENANT, EVA)
        conn = await connect_as(test_db.app_url, TENANT, EVA)
        try:
            await conn.execute(
                "INSERT INTO agentzaaheen.board_messages (id, tenant_id, project_id, author, role, run_id,"
                " kind, body, posted_at, channel, thread_id) VALUES ($1, $2, $3, $4, NULL, NULL,"
                " 'discussion', 'Hello.', $5, 'project', $1)",
                uuid4(),
                TENANT,
                EVA,
                author,
                NOW,
            )
        except asyncpg.CheckViolationError:  # the database's own check refused it
            return False
        finally:
            await conn.close()
        return True

    assert run(body()) is kept


def test_an_old_user_chairman_message_is_read_but_never_written_again(test_db: ScratchDb) -> None:
    old = BoardMessage(
        id=uuid4(), tenant_id=TENANT, project_id=EVA, author="user:chairman", kind=BoardKind.DISCUSSION,
        body="From before.", posted_at=NOW, channel=BoardChannel.PROJECT,
    )  # fmt: skip

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await WorkspaceRows(db.scoped(TENANT)).add_tenant("Test tenant")
            await add_workspaces(test_db.app_url, TENANT, EVA)
            with pytest.raises(ValueError, match="person's own"):
                await Board(db.scoped(TENANT, EVA)).add(old)

    run(body())
