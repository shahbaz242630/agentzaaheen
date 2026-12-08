"""Invites, the Members page and workspace roles, on a real database (ADR-042 slice 4, migration 0049).

- An owner or admin invites with their own passkey; admins invite members and viewers in their own scope
  only, and only owners invite admins. Only the token's hash is kept; the token is in no audit entry.
- Accepting adds the person, their membership and their passkey in one transaction and marks the invite
  used; it works once. Used, revoked, lapsed and unknown invites, and one whose inviter was disabled, all
  get the same answer; 5 failures make it wait a minute. The new passkey signs the new person in.
- Roles change per scope with the access table's step-ups; the last owner is kept (the database refuses);
  a disabled person is nobody here.
- Migration 0049's rules hold in the database itself: one use, no owner invites, at most 72 hours, a
  settled invite never changes, the app cannot delete one.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.auth import PasskeyError, Site
from agentzaaheen.core.policy import (
    INVITE_LIFETIME,
    InviteCode,
    Members,
    MemberVerdict,
    PasskeyApprovals,
    Principal,
    RegistryControl,
    Role,
)
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.members import invite_purpose, token_hash
from agentzaaheen.core.policy.principal import principal_of
from agentzaaheen.core.registry import Registry
from agentzaaheen.core.store import AuditRow, Database, InviteRow, InviteRows, Joiner, PasskeyRow, UserRows
from tests.fixtures.principals import OWNER_ID
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run

TENANT = uuid4()
EVA = UUID("00000000-0000-4000-8000-00000000e0a1")
OTHER = UUID("00000000-0000-4000-8000-00000000e0a2")
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
CODE = "0a1b2c3d"
SITE = Site(origin="http://localhost:8765")
OWNER = Principal(role=Role.OWNER, user_id=OWNER_ID)


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class World:
    """One tenant with its owner (and their passkey), two workspaces, and the Members page over them."""

    def __init__(self, db: Database, clock: Clock) -> None:
        self.db, self.clock = db, clock
        self.passkeys = PasskeyApprovals(
            db, TENANT, RegistryControl(db, TENANT, Registry()), SITE, enrol_code=CODE, clock=clock
        )
        self.members = Members(db, TENANT, passkeys=self.passkeys, clock=clock)
        self.devices: dict[UUID, SoftAuthenticator] = {OWNER_ID: SoftAuthenticator()}

    async def start(self) -> None:
        await UserRows(self.db.scoped(TENANT)).add_owner(OWNER_ID, "Test Owner", by="system:identity", at=NOW)
        owner = self.devices[OWNER_ID]
        await self.passkeys.enrol(CODE, owner.register(await self.passkeys.enrol_options(CODE)))

    async def signed(self, by: Principal, purpose: str) -> dict[str, object]:
        """``by``'s own device signing exactly ``purpose``."""
        assert by.user_id is not None
        return self.devices[by.user_id].sign(await self.passkeys.step_up_options(purpose, by))

    async def invite(self, by: Principal, role: str, scope: UUID | None) -> str:
        made = await self.members.invite(by, role, scope, await self.signed(by, invite_purpose(role, scope)))
        assert made.verdict is MemberVerdict.DONE, made.verdict
        assert made.token is not None
        return made.token

    async def join(self, token: str, name: str = "New Person") -> Principal:
        """Accept ``token`` on a new device; the new person as the session gate would find them."""
        device = SoftAuthenticator()
        user_id = await self.members.accept(
            token, device.register(await self.members.accept_options(token, name))
        )
        self.devices[user_id] = device
        found = await principal_of(self.db, TENANT, user_id)
        assert found is not None
        return found


def within[T](test_db: ScratchDb, use: Callable[[World], Awaitable[T]]) -> T:
    async def body() -> T:
        await add_workspaces(test_db.app_url, TENANT, EVA, OTHER)
        async with open_db(test_db.app_url) as db:
            world = World(db, Clock())
            await world.start()
            return await use(world)

    return run(body())


def audit(test_db: ScratchDb) -> list[asyncpg.Record]:
    async def body() -> list[asyncpg.Record]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            return await conn.fetch(
                "SELECT actor, action, outcome, reason_code, target_ref, details::text AS details"
                " FROM agentzaaheen.audit_log WHERE tenant_id = $1 ORDER BY seq",
                TENANT,
            )
        finally:
            await conn.close()

    return run(body())


async def refused(call: Awaitable[object]) -> str:
    with pytest.raises(PasskeyError) as caught:
        await call
    return caught.value.code


# ---- inviting and joining


def test_an_owner_invites_a_member_of_one_workspace_who_joins_with_a_new_passkey(test_db: ScratchDb) -> None:
    tokens: list[str] = []

    async def use(w: World) -> tuple[Principal, list[str], int]:
        token = await w.invite(OWNER, "member", EVA)
        tokens.append(token)
        joiner = await w.join(token)
        assert joiner.user_id is not None
        # The new passkey signs the new person in.
        device = w.devices[joiner.user_id]
        signed_in = await w.passkeys.sign_in(device.sign(await w.passkeys.sign_in_options()))
        assert signed_in == joiner.user_id
        names = [p.display_name for p in (await w.members.listed(OWNER)).people]
        kept = await InviteRows(w.db.scoped(TENANT)).pending(w.clock())
        return joiner, names, len(kept)

    joiner, names, pending = within(test_db, use)
    assert (joiner.tenant_role, joiner.workspace_roles) == (None, ((EVA, Role.MEMBER),))
    assert (joiner.sees(EVA), joiner.sees(OTHER)) == (True, False)
    assert sorted(names) == ["New Person", "Test Owner"]  # both made at the test's frozen instant
    assert pending == 0  # used: no longer pending
    entries = audit(test_db)
    actions = [(r["action"], r["outcome"]) for r in entries]
    assert ("identity.invite_created", "allow") in actions
    assert ("identity.invite_accepted", "allow") in actions
    accepted = next(r for r in entries if r["action"] == "identity.invite_accepted")
    assert accepted["actor"] == f"user:{joiner.user_id}"
    assert all(tokens[0] not in str(dict(r)) for r in entries)  # never the token


def test_only_the_tokens_hash_is_kept(test_db: ScratchDb) -> None:
    async def use(w: World) -> tuple[str, InviteRow | None]:
        token = await w.invite(OWNER, "viewer", None)
        hashed = token_hash(token)
        assert hashed is not None
        return token, await InviteRows(w.db.scoped(TENANT)).by_token(hashed)

    token, row = within(test_db, use)
    assert row is not None
    assert row.token_sha256 != token.encode()
    assert (row.role, row.project_id, row.created_by) == ("viewer", None, f"user:{OWNER_ID}")
    assert row.expires_at - row.created_at == INVITE_LIFETIME


def test_an_invite_works_once_and_a_second_try_gets_the_same_plain_answer(test_db: ScratchDb) -> None:
    async def use(w: World) -> list[str]:
        token = await w.invite(OWNER, "viewer", None)
        await w.join(token)
        unknown = "B" * 43
        return [
            await refused(w.members.accept_options(token, "Again")),  # used
            await refused(w.members.accept_options(unknown, "Guess")),  # never made
            await refused(w.members.accept_options("short", "Guess")),  # not a token at all
        ]

    assert within(test_db, use) == [InviteCode.NOT_VALID.value] * 3


def test_two_accepts_of_one_invite_at_once_let_exactly_one_person_in(test_db: ScratchDb) -> None:
    async def use(w: World) -> tuple[list[object], int]:
        token = await w.invite(OWNER, "member", None)
        hashed = token_hash(token)
        assert hashed is not None
        rows = InviteRows(w.db.scoped(TENANT))

        def joiner(n: int) -> Joiner:
            passkey = PasskeyRow(bytes([n]) * 16, b"k" * 64, 0, "", NOW, rp_id="localhost")
            return Joiner(uuid4(), f"Racer {n}", passkey)

        async def go(n: int) -> object:
            return await rows.accept(hashed, joiner(n), at=NOW, audit=_entry(w, n))

        results = list(await asyncio.gather(go(1), go(2)))
        return results, len(await UserRows(w.db.scoped(TENANT)).users())

    results, users = within(test_db, use)
    assert sum(isinstance(r, InviteRow) for r in results) == 1
    assert results.count(None) == 1  # the other found it used, and wrote nothing
    assert users == 2  # the owner and exactly one new person


def _entry(w: World, n: int) -> Callable[[InviteRow], Callable[[AuditRow | None], AuditRow]]:
    """The accepted entry a racer would write (only the winner's goes in)."""

    def build(invite: InviteRow) -> Callable[[AuditRow | None], AuditRow]:
        return Ledger(w.db, TENANT).chained(
            AuditDraft(
                at=NOW,
                actor=f"user:{uuid4()}",
                action="identity.invite_accepted",
                outcome=AuditOutcome.ALLOW,
                reason_code="members.done",
                correlation_id=uuid4(),
                target_ref=f"invite:{invite.invite_id}",
                details={"racer": n},
            )
        )

    return build


def test_a_revoked_or_lapsed_invite_or_one_from_a_disabled_inviter_is_not_valid(test_db: ScratchDb) -> None:
    async def use(w: World) -> list[object]:
        revoked = await w.invite(OWNER, "viewer", None)
        lapsed = await w.invite(OWNER, "viewer", None)
        admin = await w.join(await w.invite(OWNER, "admin", None), "An Admin")
        from_admin = await w.invite(admin, "member", EVA)
        hashed = token_hash(revoked)
        assert hashed is not None
        found = await InviteRows(w.db.scoped(TENANT)).by_token(hashed)
        assert found is not None
        out: list[object] = [await w.members.revoke_invite(OWNER, found.invite_id)]
        out.append(await refused(w.members.accept_options(revoked, "X")))
        assert admin.user_id is not None
        out.append(
            await w.members.disable(
                OWNER, admin.user_id, await w.signed(OWNER, f"step:disable:{admin.user_id}")
            )
        )
        out.append(await refused(w.members.accept_options(from_admin, "X")))  # its inviter is disabled
        w.clock.now += timedelta(hours=72)
        out.append(await refused(w.members.accept_options(lapsed, "X")))
        return out

    assert within(test_db, use) == [
        MemberVerdict.DONE,
        InviteCode.NOT_VALID.value,
        MemberVerdict.DONE,
        InviteCode.NOT_VALID.value,
        InviteCode.NOT_VALID.value,
    ]


def test_five_failed_accepts_make_joining_wait_a_minute(test_db: ScratchDb) -> None:
    async def use(w: World) -> list[str]:
        token = await w.invite(OWNER, "viewer", None)
        out = [await refused(w.members.accept_options("C" * 43, "Guess")) for _ in range(5)]
        out.append(await refused(w.members.accept_options(token, "Real")))  # even a good invite waits
        w.clock.now += timedelta(minutes=1)
        await w.join(token)
        return out

    assert within(test_db, use) == [InviteCode.NOT_VALID.value] * 5 + [InviteCode.WAIT.value]


def test_a_bad_name_is_refused_before_the_token_is_looked_at(test_db: ScratchDb) -> None:
    async def use(w: World) -> list[str]:
        return [
            await refused(w.members.accept_options("D" * 43, "")),
            await refused(w.members.accept_options("D" * 43, "x" * 61)),
        ]

    assert within(test_db, use) == [InviteCode.BAD_NAME.value] * 2


def test_who_may_invite_whom_follows_the_access_table(test_db: ScratchDb) -> None:
    async def use(w: World) -> list[object]:
        admin = await w.join(await w.invite(OWNER, "admin", None), "Tenant Admin")
        eva_admin = await w.join(await w.invite(OWNER, "admin", EVA), "Eva Admin")
        member = await w.join(await w.invite(OWNER, "member", None), "A Member")

        async def verdict(by: Principal, role: str, scope: UUID | None) -> object:
            return (await w.members.invite(by, role, scope, None)).verdict

        return [
            await verdict(admin, "member", None),  # allowed: asks for the passkey
            await verdict(admin, "admin", None),  # only owners invite admins
            await verdict(eva_admin, "viewer", EVA),  # their own workspace
            await verdict(eva_admin, "viewer", OTHER),  # not theirs
            await verdict(eva_admin, "viewer", None),  # not the whole tenant
            await verdict(member, "viewer", None),  # members do not invite
            await verdict(OWNER, "owner", None),  # nobody is invited as owner
        ]

    assert within(test_db, use) == [
        MemberVerdict.NEEDS_PASSKEY,
        MemberVerdict.NOT_ALLOWED,
        MemberVerdict.NEEDS_PASSKEY,
        MemberVerdict.NOT_ALLOWED,
        MemberVerdict.NOT_ALLOWED,
        MemberVerdict.NOT_ALLOWED,
        MemberVerdict.BAD_ROLE,
    ]


def test_an_invite_signed_by_someone_else_is_refused(test_db: ScratchDb) -> None:
    async def use(w: World) -> object:
        admin = await w.join(await w.invite(OWNER, "admin", None), "Tenant Admin")
        purpose = invite_purpose("member", None)
        owners_signature = await w.signed(OWNER, purpose)
        return (await w.members.invite(admin, "member", None, owners_signature)).verdict

    assert within(test_db, use) is MemberVerdict.PASSKEY_FAILED


# ---- the Members page: what each person sees, roles, disabling


def test_a_workspace_admin_sees_only_their_workspaces_people_and_invites(test_db: ScratchDb) -> None:
    async def use(w: World) -> tuple[list[str], int, list[str]]:
        eva_admin = await w.join(await w.invite(OWNER, "admin", EVA), "Eva Admin")
        await w.join(await w.invite(OWNER, "member", OTHER), "Other Member")
        await w.invite(OWNER, "viewer", OTHER)
        await w.invite(eva_admin, "viewer", EVA)
        seen = await w.members.listed(eva_admin)
        everyone = await w.members.listed(OWNER)
        return (
            [p.display_name for p in seen.people],
            len(seen.invites),
            [p.display_name for p in everyone.people],
        )

    people, invites, everyone = within(test_db, use)
    assert people == ["Eva Admin"]
    assert invites == 1
    # The owner first; the two who joined share the test's frozen clock, so their order is the random id's.
    assert everyone[0] == "Test Owner"
    assert sorted(everyone[1:]) == ["Eva Admin", "Other Member"]


def test_roles_change_with_the_right_step_up_and_the_last_owner_is_kept(test_db: ScratchDb) -> None:
    async def use(w: World) -> list[object]:
        admin = await w.join(await w.invite(OWNER, "admin", None), "Tenant Admin")
        member = await w.join(await w.invite(OWNER, "member", EVA), "Eva Member")
        assert member.user_id is not None
        m = member.user_id

        async def signed(by: Principal, role: str | None, scope: UUID | None) -> object:
            purpose = f"step:role:{m}:{'tenant' if scope is None else scope}:{role or 'none'}"
            return await w.members.change_role(by, m, scope, role, await w.signed(by, purpose))

        out: list[object] = [
            await w.members.change_role(admin, m, EVA, "viewer", None),  # lower: no passkey
            await w.members.change_role(admin, m, EVA, "member", None),  # raise: asks for one
            await signed(admin, "member", EVA),
            await w.members.change_role(admin, m, EVA, "admin", None),  # admins are the owner's to make
            await signed(OWNER, "admin", EVA),
            await w.members.change_role(admin, m, EVA, None, None),  # nor to take away
            await w.members.change_role(
                OWNER, OWNER_ID, None, "admin", await w.signed(OWNER, f"step:role:{OWNER_ID}:tenant:admin")
            ),  # the only owner stays
            await w.members.change_role(OWNER, m, EVA, "owner", None),  # an owner is tenant-wide only
        ]
        now = await principal_of(w.db, TENANT, m)
        assert now is not None
        out.append(now.role_in(EVA))
        return out

    assert within(test_db, use) == [
        MemberVerdict.DONE,
        MemberVerdict.NEEDS_PASSKEY,
        MemberVerdict.DONE,
        MemberVerdict.NOT_ALLOWED,
        MemberVerdict.DONE,
        MemberVerdict.NOT_ALLOWED,
        MemberVerdict.LAST_OWNER,
        MemberVerdict.BAD_ROLE,
        Role.ADMIN,
    ]
    assert ("identity.role_changed", "deny", "members.last_owner") in [
        (r["action"], r["outcome"], r["reason_code"]) for r in audit(test_db)
    ]


def test_a_disabled_person_is_nobody_and_nobody_disables_themselves(test_db: ScratchDb) -> None:
    async def use(w: World) -> list[object]:
        member = await w.join(await w.invite(OWNER, "member", None), "A Member")
        assert member.user_id is not None
        mid = member.user_id
        return [
            await w.members.disable(OWNER, OWNER_ID, None),
            await w.members.disable(member, OWNER_ID, None),  # a member cannot disable anyone
            await w.members.disable(OWNER, mid, None),  # asks for the owner's passkey
            await w.members.disable(OWNER, mid, await w.signed(OWNER, f"step:disable:{mid}")),
            await principal_of(w.db, TENANT, mid),
            await w.members.disable(OWNER, mid, None),  # already disabled
        ]

    assert within(test_db, use) == [
        MemberVerdict.NOT_YOURSELF,
        MemberVerdict.NOT_ALLOWED,
        MemberVerdict.NEEDS_PASSKEY,
        MemberVerdict.DONE,
        None,
        MemberVerdict.UNKNOWN,
    ]


def test_options_are_given_only_for_a_change_the_person_may_make(test_db: ScratchDb) -> None:
    async def use(w: World) -> list[object]:
        member = await w.join(await w.invite(OWNER, "member", None), "A Member")
        assert member.user_id is not None
        mid = member.user_id
        offered = [
            await w.members.invite_options(OWNER, "admin", EVA),
            await w.members.role_options(OWNER, mid, None, "viewer"),
            await w.members.disable_options(OWNER, mid),
        ]
        assert all(o["allowCredentials"] for o in offered)  # the owner's own passkeys
        return [
            await refused(w.members.invite_options(OWNER, "owner", None)),
            await refused(w.members.invite_options(member, "viewer", None)),
            await refused(w.members.role_options(member, OWNER_ID, None, "admin")),
            await refused(w.members.disable_options(OWNER, OWNER_ID)),  # never yourself
            await refused(w.members.disable_options(member, OWNER_ID)),
        ]

    assert within(test_db, use) == [
        MemberVerdict.BAD_ROLE.value,
        MemberVerdict.NOT_ALLOWED.value,
        MemberVerdict.NOT_ALLOWED.value,
        MemberVerdict.NOT_ALLOWED.value,
        MemberVerdict.NOT_ALLOWED.value,
    ]


def test_unknown_unchanged_and_refused_changes_say_so(test_db: ScratchDb) -> None:
    async def use(w: World) -> list[object]:
        member = await w.join(await w.invite(OWNER, "member", None), "A Member")
        assert member.user_id is not None
        await w.invite(OWNER, "viewer", None)
        pending = (await w.members.listed(OWNER)).invites[0]
        return [
            await w.members.revoke_invite(OWNER, uuid4()),  # no such invite
            await w.members.revoke_invite(member, pending.invite_id),  # members do not revoke
            await w.members.change_role(OWNER, uuid4(), None, "viewer", None),  # no such person
            await w.members.change_role(OWNER, member.user_id, EVA, None, None),  # no role there to take
            await w.members.change_role(OWNER, member.user_id, None, "member", None),  # already that
            await w.members.change_role(OWNER, member.user_id, None, "boss", None),  # not a role
            await w.members.disable(OWNER, uuid4(), None),
            (await w.members.invite(OWNER, "nobody", None, None)).verdict,
            (await w.members.invite(OWNER, "viewer", None, {"id": "made-up"})).verdict,
            await w.members.change_role(OWNER, member.user_id, None, "admin", {"id": "made-up"}),
            await w.members.disable(OWNER, member.user_id, {"id": "made-up"}),
        ]

    assert within(test_db, use) == [
        MemberVerdict.UNKNOWN,
        MemberVerdict.NOT_ALLOWED,
        MemberVerdict.UNKNOWN,
        MemberVerdict.UNKNOWN,
        MemberVerdict.UNCHANGED,
        MemberVerdict.BAD_ROLE,
        MemberVerdict.UNKNOWN,
        MemberVerdict.BAD_ROLE,
        MemberVerdict.PASSKEY_FAILED,
        MemberVerdict.PASSKEY_FAILED,
        MemberVerdict.PASSKEY_FAILED,
    ]


def test_joining_fails_plainly_without_the_name_step_too_late_or_with_a_bad_passkey(
    test_db: ScratchDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agentzaaheen.core.policy.members._MAX_JOINING", 1)

    async def use(w: World) -> list[str]:
        device = SoftAuthenticator()
        first, second = await w.invite(OWNER, "viewer", None), await w.invite(OWNER, "viewer", None)
        out = [await refused(w.members.accept(first, device.register({"challenge": "AAAA"})))]  # no name step
        options = await w.members.accept_options(first, "Slow Person")
        w.clock.now += timedelta(minutes=6)
        out.append(await refused(w.members.accept(first, device.register(options))))  # too late
        options = await w.members.accept_options(first, "Person")
        out.append(await refused(w.members.accept(first, device.register(options, verified=False))))
        # Only one name step is kept at a time here: a second invite's pushes the first's out.
        await w.members.accept_options(first, "Person")
        await w.members.accept_options(second, "Other")
        out.append(await refused(w.members.accept(first, device.register({"challenge": "AAAA"}))))
        return out

    assert within(test_db, use) == [
        InviteCode.NOT_VALID.value,
        InviteCode.NOT_VALID.value,
        InviteCode.PASSKEY_FAILED.value,
        InviteCode.NOT_VALID.value,
    ]
    refusals = [r for r in audit(test_db) if r["action"] == "identity.invite_refused"]
    assert [r["actor"] for r in refusals] == ["system:identity"] * 4


def test_an_invite_into_a_workspace_since_archived_is_not_valid(test_db: ScratchDb) -> None:
    async def use(w: World) -> str:
        token = await w.invite(OWNER, "member", EVA)
        options = await w.members.accept_options(token, "Late Person")
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            await conn.execute(
                "UPDATE agentzaaheen.workspaces SET state = 'archived', state_changed_by = $2,"
                " state_changed_at = $3, step_up_at = $3 WHERE workspace_id = $1",
                EVA,
                f"user:{OWNER_ID}",
                NOW,
            )
        finally:
            await conn.close()
        return await refused(w.members.accept(token, SoftAuthenticator().register(options)))

    assert within(test_db, use) == InviteCode.NOT_VALID.value


# ---- migration 0049's own rules


def _sql(test_db: ScratchDb, statement: str, *args: object) -> object:
    async def body() -> object:
        await add_workspaces(test_db.app_url, TENANT)
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            return await conn.execute(statement, *args)
        finally:
            await conn.close()

    return run(body())


_INSERT = (
    "INSERT INTO agentzaaheen.invites (tenant_id, invite_id, role, project_id, token_sha256, created_by,"
    " created_at, expires_at) VALUES ($1, $2, $3, NULL, $4, $5, $6, $7)"
)


@pytest.mark.parametrize(
    ("role", "token", "lasts", "problem"),
    [
        ("owner", b"t" * 32, timedelta(hours=72), "no owner invites"),
        ("member", b"t" * 31, timedelta(hours=72), "a SHA-256, 32 bytes"),
        ("member", b"t" * 32, timedelta(hours=73), "72 hours at most"),
        ("member", b"t" * 32, timedelta(0), "lapses after it was made"),
    ],
)
def test_the_database_refuses_a_bad_invite(
    test_db: ScratchDb, role: str, token: bytes, lasts: timedelta, problem: str
) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        _sql(test_db, _INSERT, TENANT, uuid4(), role, token, f"user:{OWNER_ID}", NOW, NOW + lasts)
    assert problem


def test_a_settled_invite_never_changes_and_the_app_cannot_delete_one(test_db: ScratchDb) -> None:
    invite = uuid4()
    _sql(
        test_db,
        _INSERT,
        TENANT,
        invite,
        "member",
        b"s" * 32,
        f"user:{OWNER_ID}",
        NOW,
        NOW + timedelta(hours=1),
    )
    _sql(
        test_db,
        "UPDATE agentzaaheen.invites SET revoked_at = $2, revoked_by = $3 WHERE invite_id = $1",
        invite, NOW, f"user:{OWNER_ID}",
    )  # fmt: skip
    with pytest.raises(asyncpg.CheckViolationError):  # revoked, so it cannot be used now
        _sql(
            test_db,
            "UPDATE agentzaaheen.invites SET used_at = $2, used_by = $3, revoked_at = NULL, revoked_by = NULL"
            " WHERE invite_id = $1",
            invite, NOW, f"user:{OWNER_ID}",
        )  # fmt: skip
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        _sql(test_db, "DELETE FROM agentzaaheen.invites WHERE invite_id = $1", invite)
    with pytest.raises(asyncpg.InsufficientPrivilegeError):  # what an invite gives never changes
        _sql(test_db, "UPDATE agentzaaheen.invites SET role = 'admin' WHERE invite_id = $1", invite)
