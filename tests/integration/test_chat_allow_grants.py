"""The chat's standing "Always allow" grants against a real Postgres (migration 0060, ADR-SEC-019).

A grant is kept with its audit entry behind its workspace's wall, for one chat
(a project's or the Board's), one person, one kind and one exact target; one
live at a time; at most 30 days; revoked once and then kept as a record; never
changed or deleted by the app; and another workspace or tenant sees none of it.
The asking itself is checked end to end through the policy here too.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.llm_gateway import ToolCall
from agentzaaheen.core.policy import Ledger, Principal
from agentzaaheen.core.policy.chat_allow import TEST_NOTE, AllowVerdict, Answer, ChatAllowControl
from agentzaaheen.core.store import WorkspaceRow
from agentzaaheen.core.store.chat_allow import EXPIRED_BY, AllowGrant, ChatAllowRows
from tests.fixtures.principals import ADMIN, MEMBER, OWNER
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_policy_ledger import draft

TENANT = UUID("00000000-0000-4000-8000-0000000060f1")
SHOP = UUID("00000000-0000-4000-8000-0000000060f2")
OWN = UUID("00000000-0000-4000-8000-0000000060f3")  # Agent Zaaheen's own workspace: the Board's grants
OTHER_TENANT = UUID("00000000-0000-4000-8000-0000000060f4")
NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
SIGNED: dict[str, object] = {"id": "signed"}


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, OWN))


def _grant(
    person: str = OWNER.actor, target: str = "first", at: datetime = NOW, days: int = 30
) -> AllowGrant:
    return AllowGrant(uuid4(), person, "test.note", target, uuid4(), at, at, at + timedelta(days=days))


async def _as_app(url: str, statement: str, *args: object, workspace: UUID = SHOP) -> object:
    conn = await connect_as(url, TENANT, workspace)
    try:
        return await conn.fetchval(statement, *args)
    finally:
        await conn.close()


def test_a_grant_is_kept_once_per_chat_person_kind_and_target_and_revoked_once(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ledger = Ledger(db, TENANT)
            shop = ChatAllowRows(db.scoped(TENANT, SHOP), board=False)
            board = ChatAllowRows(db.scoped(TENANT, SHOP), board=True)
            first = _grant()
            assert await shop.give(first, audit=ledger.chained(draft(1)))
            assert not await shop.give(_grant(), audit=ledger.chained(draft(2)))  # one live at a time
            assert await shop.give(_grant(target="second"), audit=ledger.chained(draft(3)))
            assert await shop.give(_grant(person=ADMIN.actor), audit=ledger.chained(draft(4)))
            assert await board.give(_grant(), audit=ledger.chained(draft(5)))  # the Board's chat is apart
            live = await shop.live(OWNER.actor, "test.note", "first", NOW)
            assert live == first
            assert await shop.live(OWNER.actor, "test.note", "first", first.expires_at) is None  # ran out
            assert len(await shop.listed(NOW)) == 3
            assert len(await board.listed(NOW)) == 1
            assert await shop.revoke(first.grant_id, by=MEMBER.actor, at=NOW, audit=ledger.chained(draft(6)))
            assert not await shop.revoke(
                first.grant_id, by=MEMBER.actor, at=NOW, audit=ledger.chained(draft(7))
            )
            assert await shop.live(OWNER.actor, "test.note", "first", NOW) is None
            # Given again after a revoke: a new row; the revoked one stays as a record.
            assert await shop.give(_grant(at=NOW + timedelta(minutes=1)), audit=ledger.chained(draft(8)))
            entries = await ledger.verify()
            assert entries.ok
        count = await _as_app(test_db.app_url, "SELECT count(*) FROM agentzaaheen.chat_allow_grants")
        assert count == 5  # the revoked one is kept beside the four live ones

    run(body())


def test_a_grant_that_ran_out_is_revoked_by_the_system_when_given_again(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ledger = Ledger(db, TENANT)
            shop = ChatAllowRows(db.scoped(TENANT, SHOP), board=False)
            old = _grant(at=NOW - timedelta(days=31))
            assert await shop.give(old, audit=ledger.chained(draft(1)))
            assert await shop.give(_grant(), audit=ledger.chained(draft(2)))
        by = await _as_app(
            test_db.app_url,
            "SELECT revoked_by FROM agentzaaheen.chat_allow_grants WHERE grant_id = $1",
            old.grant_id,
        )
        assert by == EXPIRED_BY

    run(body())


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("person", "agent:support"),  # only a person
        ("kind", "Not A Kind"),
        ("target", ""),
    ],
)
def test_the_database_keeps_a_grant_to_its_shape(test_db: ScratchDb, column: str, value: str) -> None:
    values = {"person": OWNER.actor, "kind": "test.note", "target": "first"} | {column: value}
    with pytest.raises(asyncpg.CheckViolationError):
        run(_insert(test_db.app_url, values["person"], values["kind"], values["target"], days=30))


def test_a_grant_never_lasts_more_than_30_days(test_db: ScratchDb) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        run(_insert(test_db.app_url, OWNER.actor, "test.note", "first", days=31))


async def _insert(url: str, person: str, kind: str, target: str, *, days: int) -> None:
    await _as_app(
        url,
        "INSERT INTO agentzaaheen.chat_allow_grants (tenant_id, project_id, grant_id, for_board, person,"
        " kind, target, ask_id, granted_at, step_up_at, expires_at)"
        " VALUES ($1, $2, gen_random_uuid(), false, $3, $4, $5, gen_random_uuid(), $6, $6, $7)",
        TENANT,
        SHOP,
        person,
        kind,
        target,
        NOW,
        NOW + timedelta(days=days),
    )


def test_the_app_never_changes_deletes_or_unrevokes_a_grant(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = ChatAllowRows(db.scoped(TENANT, SHOP), board=False)
            grant = _grant()
            await shop.give(grant, audit=Ledger(db, TENANT).chained(draft(1)))
            await shop.revoke(
                grant.grant_id, by=OWNER.actor, at=NOW, audit=Ledger(db, TENANT).chained(draft(2))
            )

    run(body())
    for statement in (
        "UPDATE agentzaaheen.chat_allow_grants SET target = 'second'",
        "UPDATE agentzaaheen.chat_allow_grants SET person = 'user:someone'",
        "UPDATE agentzaaheen.chat_allow_grants SET expires_at = expires_at + interval '1 day'",
        "DELETE FROM agentzaaheen.chat_allow_grants",
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            run(_as_app(test_db.app_url, statement))
    with pytest.raises(asyncpg.CheckViolationError):
        run(
            _as_app(
                test_db.app_url,
                "UPDATE agentzaaheen.chat_allow_grants SET revoked_at = NULL, revoked_by = NULL",
            )
        )


def test_another_workspace_or_tenant_sees_none_of_it(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await ChatAllowRows(db.scoped(TENANT, SHOP), board=False).give(
                _grant(), audit=Ledger(db, TENANT).chained(draft(1))
            )
        assert (
            await _as_app(
                test_db.app_url, "SELECT count(*) FROM agentzaaheen.chat_allow_grants", workspace=OWN
            )
            == 0
        )
        other = await connect_as(test_db.app_url, OTHER_TENANT, SHOP)
        try:
            assert await other.fetchval("SELECT count(*) FROM agentzaaheen.chat_allow_grants") == 0
        finally:
            await other.close()

    run(body())


def test_always_allow_then_runs_without_asking_and_revoke_asks_again(test_db: ScratchDb) -> None:
    """End to end through the policy: the grant is kept, used, listed and revoked on the real table."""

    class _Passkeys:
        async def step_up_options(self, purpose: str) -> dict[str, object]:
            return {"challenge": purpose}

        async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
            return NOW

    shop = WorkspaceRow(workspace_id=SHOP, slug="shop", name="Shop")

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            allow = ChatAllowControl(
                db, TENANT, OWN, kinds=(TEST_NOTE,), passkeys=_Passkeys(), clock=lambda: NOW
            )
            [asked] = await allow.wanted(ADMIN, shop, [ToolCall("test_note", "first")])
            assert asked.ask is not None
            done = await allow.answer(asked.ask.ask_id, Answer.ALWAYS, SIGNED, principal=ADMIN)
            assert done.verdict is AllowVerdict.ALWAYS_ALLOWED
            [ran] = await allow.wanted(ADMIN, shop, [ToolCall("test_note", "first")])
            assert ran.ran is not None
            [shown] = await allow.grants(ADMIN, [shop])
            assert (shown.place.name, shown.grant.person) == ("shop", ADMIN.actor)
            assert await allow.revoke(MEMBER, shop, shown.grant.grant_id) is AllowVerdict.REVOKED
            [again] = await allow.wanted(ADMIN, shop, [ToolCall("test_note", "first")])
            assert again.ask is not None
            report = await Ledger(db, TENANT).verify()
            assert report.ok

    run(body())
