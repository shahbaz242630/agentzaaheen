"""Several passkeys per person, recovery, and "Your passkeys", on a real database (ADR-042 slice 3).

- Each of a person's passkeys signs in and steps up; a passkey is found by its credential id, and only
  at the host it was made for. Sign-in offers no list (discoverable passkeys).
- Adding needs a step-up with an existing passkey; removing needs a *different* one, and never the last.
- Recovery with the start-up code adds a passkey for an owner and, by default, revokes their others, in
  one transaction with ``identity.recovered`` (actor ``system:identity``, target ``user:<uuid>``).
- Migration 0038's rules hold in the database itself: at most 10 active per person, the last one stays
  (checked at commit), names follow the rules, a revoked passkey cannot be renamed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.auth import PasskeyError, Site, credential_ref
from agentzaaheen.core.policy import (
    OwnPasskeys,
    PasskeyApprovals,
    PasskeyVerdict,
    Principal,
    RegistryControl,
    Role,
)
from agentzaaheen.core.policy.own_passkeys import remove_purpose
from agentzaaheen.core.registry import Registry
from agentzaaheen.core.store import (
    Database,
    PasskeyRow,
    PasskeyRows,
    Recovered,
    StoreError,
    UserRows,
    WorkspaceRows,
)
from tests.fixtures.principals import ADMIN, AI_OPERATOR, OWNER_ID
from tests.fixtures.recovery import recover
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import ScratchDb, connect_as, open_db, run
from tests.unit.test_log_door_lines import lines

TENANT = uuid4()
NOW = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
CODE = "0a1b2c3d"
SITE = Site(origin="http://localhost:8765")
ME = Principal(role=Role.OWNER, user_id=OWNER_ID)


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


def approvals(  # each test varies one of these
    db: Database,
    clock: Clock,
    *,
    code: str | None = CODE,
    site: Site = SITE,
    recover_user: UUID | None = None,
    keep_others: bool = False,
) -> PasskeyApprovals:
    return PasskeyApprovals(
        db, TENANT, RegistryControl(db, TENANT, Registry()), site,
        enrol_code=code, clock=clock, recover_user=recover_user, keep_others=keep_others,
    )  # fmt: skip


def within[T](test_db: ScratchDb, use: Callable[[Database], Awaitable[T]]) -> T:
    async def body() -> T:
        async with open_db(test_db.app_url) as db:
            return await use(db)

    return run(body())


async def owner_with(db: Database, passkeys: PasskeyApprovals, device: SoftAuthenticator) -> None:
    """The made-up owner, with ``device`` as their first passkey (set up with the start-up code)."""
    users = UserRows(db.scoped(TENANT))
    if not await users.owners():
        await WorkspaceRows(db.scoped(TENANT)).add_tenant("Test tenant")
        await users.add_owner(OWNER_ID, "Test Owner", by="system:identity", at=NOW)
    await passkeys.enrol(CODE, device.register(await passkeys.enrol_options(CODE)))


async def added(own: OwnPasskeys, by: Principal, signer: SoftAuthenticator, new: SoftAuthenticator) -> object:
    """Add ``new`` for ``by``: a step-up signed by ``signer``, then the new passkey made and named."""
    signed = signer.sign(await own.add_step_up_options(by))
    made = await own.add_options(by, signed)
    return await own.add(by, "Phone", new.register(made))


def audit(test_db: ScratchDb) -> list[tuple[str, str, str, str, str | None]]:
    async def body() -> list[tuple[str, str, str, str, str | None]]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            rows = await conn.fetch(
                "SELECT actor, action, outcome, reason_code, target_ref FROM agentzaaheen.audit_log"
                " WHERE tenant_id = $1 ORDER BY seq",
                TENANT,
            )
        finally:
            await conn.close()
        return [(r["actor"], r["action"], r["outcome"], r["reason_code"], r["target_ref"]) for r in rows]

    return run(body())


# ---- several passkeys: each signs in, found by its credential id, only at its own host


def test_a_person_adds_a_second_passkey_and_either_signs_in(test_db: ScratchDb) -> None:
    laptop, phone = SoftAuthenticator(), SoftAuthenticator()

    async def use(db: Database) -> None:
        clock = Clock()
        passkeys = approvals(db, clock)
        await owner_with(db, passkeys, laptop)
        own = OwnPasskeys(db, TENANT, passkeys=passkeys, clock=clock)
        assert (await own.listed(ME)).add_a_second  # a sole owner with one passkey is nagged
        # Later than the first: the list is in the order they were added (same instant = credential order).
        clock.now += timedelta(minutes=1)
        assert await added(own, ME, laptop, phone) is PasskeyVerdict.DONE
        sign_in = await passkeys.sign_in_options()
        assert sign_in["allowCredentials"] == []  # discoverable: the device offers its own passkeys
        assert await passkeys.sign_in(phone.sign(sign_in)) == OWNER_ID
        assert await passkeys.sign_in(laptop.sign(await passkeys.sign_in_options())) == OWNER_ID
        step = await passkeys.step_up_options("step:x", ME)
        offered = step["allowCredentials"]
        assert isinstance(offered, list)
        assert len(offered) == 2  # a step-up lists the person's own
        after = await own.listed(ME)
        assert [p.name for p in after.passkeys] == ["Passkey", "Phone"]
        assert all(p.here for p in after.passkeys)
        assert not after.add_a_second
        assert after.passkeys[1].ref == credential_ref(phone.credential_id)

    within(test_db, use)
    assert ("user:" + str(OWNER_ID), "passkey.add", "allow", "passkeys.done", f"user:{OWNER_ID}") in audit(
        test_db
    )


def test_a_passkey_made_for_another_host_is_refused_here(test_db: ScratchDb) -> None:
    laptop = SoftAuthenticator()
    team = Site(rp_id="team.example.com", origin="https://team.example.com")

    async def use(db: Database) -> object:
        await owner_with(db, approvals(db, Clock()), laptop)  # made at localhost
        elsewhere = approvals(db, Clock(), site=team)
        options = await elsewhere.sign_in_options()
        same_key_there = SoftAuthenticator(
            origin=team.origin, rp_id=team.rp_id, key=laptop.key, credential_id=laptop.credential_id
        )
        return await elsewhere.sign_in(same_key_there.sign(options))

    assert within(test_db, use) is None
    assert audit(test_db)[-1][1:4] == ("session.sign_in", "deny", "passkey.other_host")


def test_an_unknown_or_unreadable_credential_signs_nobody_in(test_db: ScratchDb) -> None:
    laptop = SoftAuthenticator()

    async def use(db: Database) -> list[object]:
        passkeys = approvals(db, Clock())
        await owner_with(db, passkeys, laptop)
        unknown = await passkeys.sign_in(SoftAuthenticator().sign(await passkeys.sign_in_options()))
        unreadable = {**laptop.sign(await passkeys.sign_in_options()), "rawId": "!", "id": "!"}
        return [unknown, await passkeys.sign_in(unreadable)]

    assert within(test_db, use) == [None, None]
    assert [row[3] for row in audit(test_db)[-2:]] == ["passkey.unknown", "passkey.unknown"]


# ---- adding


def test_adding_needs_a_step_up_and_is_refused_without_one_or_after_15_minutes(test_db: ScratchDb) -> None:
    laptop, phone = SoftAuthenticator(), SoftAuthenticator()

    async def use(db: Database) -> list[object]:
        clock = Clock()
        passkeys = approvals(db, clock)
        await owner_with(db, passkeys, laptop)
        own = OwnPasskeys(db, TENANT, passkeys=passkeys, clock=clock)
        out: list[object] = []
        with pytest.raises(PasskeyError) as unsigned:
            await own.add_options(ME, None)
        out.append(unsigned.value.code)
        with pytest.raises(PasskeyError) as bad:  # a signature for something else
            await own.add_options(ME, laptop.sign(await passkeys.step_up_options("step:other", ME)))
        out.append(bad.value.code)
        out.append(await own.add(ME, "Phone", phone.register({"challenge": "AAAA"})))  # no step-up at all
        made = await own.add_options(ME, laptop.sign(await own.add_step_up_options(ME)))
        clock.now += timedelta(minutes=16)
        out.append(await own.add(ME, "Phone", phone.register(made)))  # the step-up is too old now
        return out

    assert within(test_db, use) == [
        "passkeys.needs_passkey",
        "passkeys.passkey_failed",
        PasskeyVerdict.NEEDS_PASSKEY,
        PasskeyVerdict.NEEDS_PASSKEY,
    ]


def test_someone_elses_signature_cannot_add_a_passkey_to_my_account(test_db: ScratchDb) -> None:
    laptop = SoftAuthenticator()

    async def use(db: Database) -> str:
        passkeys = approvals(db, Clock())
        await owner_with(db, passkeys, laptop)
        own = OwnPasskeys(db, TENANT, passkeys=passkeys, clock=Clock())
        options = await own.add_step_up_options(ADMIN)  # ADMIN has no passkey: the device offers its own
        with pytest.raises(PasskeyError) as refused:
            await own.add_options(ADMIN, laptop.sign(options))  # the owner's passkey, not ADMIN's
        return refused.value.code

    assert within(test_db, use) == "passkeys.passkey_failed"
    assert ("passkey.step_up", "deny", "step_up.other_user") in [row[1:4] for row in audit(test_db)]


def test_a_bad_name_a_bad_answer_or_the_same_passkey_again_adds_nothing(test_db: ScratchDb) -> None:
    laptop, phone = SoftAuthenticator(), SoftAuthenticator()

    async def use(db: Database) -> list[object]:
        clock = Clock()
        passkeys = approvals(db, clock)
        await owner_with(db, passkeys, laptop)
        own = OwnPasskeys(db, TENANT, passkeys=passkeys, clock=clock)

        async def made() -> dict[str, object]:
            return await own.add_options(ME, laptop.sign(await own.add_step_up_options(ME)))

        reversed_text = chr(0x202E) + "evil"  # a mark that turns the text around (spoofing)
        out: list[object] = [await own.add(ME, reversed_text, phone.register(await made()))]
        out.append(await own.add(ME, "Phone", phone.register(await made(), verified=False)))
        out.append(await own.add(ME, "Phone", laptop.register(await made())))  # the laptop's own again
        out.append(len((await own.listed(ME)).passkeys))
        return out

    assert within(test_db, use) == [
        PasskeyVerdict.BAD_NAME, PasskeyVerdict.PASSKEY_FAILED, PasskeyVerdict.NOT_SAVED, 1
    ]  # fmt: skip


def test_at_most_ten_passkeys_per_person(test_db: ScratchDb) -> None:
    laptop = SoftAuthenticator()

    async def use(db: Database) -> tuple[str, StoreError]:
        clock = Clock()
        passkeys = approvals(db, clock)
        await owner_with(db, passkeys, laptop)
        rows = PasskeyRows(db.scoped(TENANT))
        for n in range(9):
            assert await rows.add(PasskeyRow(bytes([n]) * 16, b"k" * 64, 0, "", NOW), OWNER_ID)
        own = OwnPasskeys(db, TENANT, passkeys=passkeys, clock=clock)
        with pytest.raises(PasskeyError) as full:
            await own.add_step_up_options(ME)
        with pytest.raises(StoreError) as refused:  # the database refuses an 11th by itself
            await rows.add(PasskeyRow(b"z" * 16, b"k" * 64, 0, "", NOW), OWNER_ID)
        return full.value.code, refused.value

    code, refused = within(test_db, use)
    assert code == "passkeys.too_many"
    assert refused.code.value == "store.rejected"


# ---- renaming


@pytest.mark.parametrize(("name", "kept"), [("  Desk  ", "Desk"), ("x" * 60, "x" * 60)])
def test_a_person_renames_their_own_passkey_without_a_step_up(
    test_db: ScratchDb, name: str, kept: str
) -> None:
    laptop = SoftAuthenticator()

    async def use(db: Database) -> tuple[object, str]:
        passkeys = approvals(db, Clock())
        await owner_with(db, passkeys, laptop)
        own = OwnPasskeys(db, TENANT, passkeys=passkeys, clock=Clock())
        verdict = await own.rename(ME, credential_ref(laptop.credential_id), name)
        return verdict, (await own.listed(ME)).passkeys[0].name

    assert within(test_db, use) == (PasskeyVerdict.DONE, kept)


def test_renaming_is_refused_for_a_bad_name_or_a_passkey_that_is_not_mine(test_db: ScratchDb) -> None:
    laptop = SoftAuthenticator()

    async def use(db: Database) -> list[object]:
        passkeys = approvals(db, Clock())
        await owner_with(db, passkeys, laptop)
        own = OwnPasskeys(db, TENANT, passkeys=passkeys, clock=Clock())
        mine = credential_ref(laptop.credential_id)
        return [
            await own.rename(ME, mine, ""),
            await own.rename(ME, mine, "x" * 61),
            await own.rename(ME, mine, "tab\there"),
            await own.rename(ADMIN, mine, "Taken"),  # not ADMIN's passkey
            await own.rename(ME, "!", "Desk"),
            await own.rename(ME, credential_ref(b"n" * 16), "Desk"),
        ]

    assert within(test_db, use) == [PasskeyVerdict.BAD_NAME] * 3 + [PasskeyVerdict.UNKNOWN] * 3


# ---- removing


def test_removing_needs_a_different_passkey_and_never_the_last(test_db: ScratchDb) -> None:
    laptop, phone = SoftAuthenticator(), SoftAuthenticator()

    async def use(db: Database) -> list[object]:
        clock = Clock()
        passkeys = approvals(db, clock)
        await owner_with(db, passkeys, laptop)
        own = OwnPasskeys(db, TENANT, passkeys=passkeys, clock=clock)
        laptop_ref = credential_ref(laptop.credential_id)
        out: list[object] = []
        with pytest.raises(PasskeyError) as last:
            await own.remove_options(ME, laptop_ref)
        out.append(last.value.code)
        out.append(await own.remove(ME, laptop_ref, None))  # still the last
        assert await added(own, ME, laptop, phone) is PasskeyVerdict.DONE
        out.append(await own.remove(ME, laptop_ref, None))  # now asks for a signature
        offered = (await own.remove_options(ME, laptop_ref))["allowCredentials"]
        assert isinstance(offered, list)
        out.append([c["id"] for c in offered])
        # The passkey being removed cannot sign for its own removal (as a stolen device would try).
        challenge = passkeys._challenges.issue(remove_purpose(laptop.credential_id))
        same = laptop.sign({"challenge": credential_ref(challenge)})
        out.append(await own.remove(ME, laptop_ref, same))
        out.append(await own.remove(ME, laptop_ref, phone.sign(await own.remove_options(ME, laptop_ref))))
        out.append([p.ref for p in (await own.listed(ME)).passkeys])
        out.append(await passkeys.sign_in(laptop.sign(await passkeys.sign_in_options())))  # revoked: nobody
        return out

    out = within(test_db, use)
    phone_ref = credential_ref(phone.credential_id)
    assert out == [
        "passkey.last_one",
        PasskeyVerdict.LAST_ONE,
        PasskeyVerdict.NEEDS_PASSKEY,
        [phone_ref],  # only the other passkey is offered
        PasskeyVerdict.SAME_KEY,
        PasskeyVerdict.DONE,
        [phone_ref],
        None,
    ]
    refusals = [row[3] for row in audit(test_db) if row[1] == "passkey.remove"]
    assert refusals == ["passkey.last_one", "passkey.same_key", "passkeys.done"]


def test_nobody_removes_another_persons_passkey_and_a_system_actor_has_none(test_db: ScratchDb) -> None:
    laptop = SoftAuthenticator()

    async def use(db: Database) -> list[object]:
        passkeys = approvals(db, Clock())
        await owner_with(db, passkeys, laptop)
        own = OwnPasskeys(db, TENANT, passkeys=passkeys, clock=Clock())
        ref = credential_ref(laptop.credential_id)
        out: list[object] = [await own.remove(ADMIN, ref, None)]
        with pytest.raises(PasskeyError) as system:
            await own.listed(AI_OPERATOR)
        out.append(system.value.code)
        out.append(await own.remove(ME, "!", None))
        return out

    assert within(test_db, use) == [PasskeyVerdict.UNKNOWN, "passkeys.not_allowed", PasskeyVerdict.UNKNOWN]


def test_a_failed_signature_for_a_removal_removes_nothing(test_db: ScratchDb) -> None:
    laptop, phone = SoftAuthenticator(), SoftAuthenticator()

    async def use(db: Database) -> tuple[object, int]:
        clock = Clock()
        passkeys = approvals(db, clock)
        await owner_with(db, passkeys, laptop)
        own = OwnPasskeys(db, TENANT, passkeys=passkeys, clock=clock)
        await added(own, ME, laptop, phone)
        ref = credential_ref(laptop.credential_id)
        verdict = await own.remove(ME, ref, phone.sign(await own.remove_options(ME, ref), tamper=True))
        return verdict, len((await own.listed(ME)).passkeys)

    assert within(test_db, use) == (PasskeyVerdict.PASSKEY_FAILED, 2)


# ---- recovery with the start-up code


def test_recovery_adds_a_passkey_revokes_the_owners_others_and_says_so_once(
    test_db: ScratchDb, capsys: pytest.CaptureFixture[str]
) -> None:
    laptop, phone, new = SoftAuthenticator(), SoftAuthenticator(), SoftAuthenticator()

    async def first(db: Database) -> None:
        clock = Clock()
        passkeys = approvals(db, clock)
        await owner_with(db, passkeys, laptop)
        await added(OwnPasskeys(db, TENANT, passkeys=passkeys, clock=clock), ME, laptop, phone)

    within(test_db, first)

    async def recover(db: Database) -> tuple[object, ...]:
        passkeys = approvals(db, Clock())  # the next start printed a new code
        overview = await passkeys.overview()
        owner = await passkeys.enrol(CODE, new.register(await passkeys.enrol_options(CODE)))
        left = await PasskeyRows(db.scoped(TENANT)).of_user(OWNER_ID)
        old = await passkeys.sign_in(laptop.sign(await passkeys.sign_in_options()))
        return overview.keeps_others, owner, [r.credential_id for r in left], old

    keeps, owner, left, old = within(test_db, recover)
    assert (keeps, owner, left, old) == (False, OWNER_ID, [new.credential_id], None)
    entries = [row for row in audit(test_db) if row[1] == "identity.recovered"]
    assert entries == [
        ("system:identity", "identity.recovered", "info", "identity.start_up_code", f"user:{OWNER_ID}")
    ]
    assert ("passkey.enrol", "allow", "passkey.replaced") in [row[1:4] for row in audit(test_db)]
    (line,) = lines(capsys, "identity_recovered")
    assert str(OWNER_ID) in line["what"]


def test_recovery_can_keep_the_owners_other_passkeys(test_db: ScratchDb) -> None:
    laptop, new = SoftAuthenticator(), SoftAuthenticator()

    async def use(db: Database) -> tuple[object, ...]:
        await owner_with(db, approvals(db, Clock()), laptop)
        passkeys = approvals(db, Clock(), keep_others=True)
        await passkeys.enrol(CODE, new.register(await passkeys.enrol_options(CODE)))
        left = await PasskeyRows(db.scoped(TENANT)).of_user(OWNER_ID)
        return (await passkeys.overview()).keeps_others, len(left)

    assert within(test_db, use) == (True, 2)
    assert ("passkey.enrol", "allow", "passkey.added") in [row[1:4] for row in audit(test_db)]


def test_recovery_for_someone_who_is_not_an_owner_is_refused(test_db: ScratchDb) -> None:
    laptop = SoftAuthenticator()

    async def use(db: Database) -> str:
        await owner_with(db, approvals(db, Clock()), laptop)
        passkeys = approvals(db, Clock(), recover_user=uuid4())
        with pytest.raises(PasskeyError) as refused:
            await passkeys.enrol_options(CODE)
        return refused.value.code

    assert within(test_db, use) == "passkey.not_an_owner"


def test_recovery_names_the_owner_it_was_asked_for(test_db: ScratchDb) -> None:
    laptop, new = SoftAuthenticator(), SoftAuthenticator()
    second = UUID("0f0f0f0f-0000-4000-8000-0000000000c2")

    async def use(db: Database) -> tuple[UUID, int]:
        await owner_with(db, approvals(db, Clock()), laptop)
        await UserRows(db.scoped(TENANT)).add_owner(second, "Second Owner", by="system:identity", at=NOW)
        passkeys = approvals(db, Clock(), recover_user=second)
        options = await passkeys.enrol_options(CODE)
        owner = await passkeys.enrol(CODE, new.register(options))
        return owner, len(await PasskeyRows(db.scoped(TENANT)).of_user(OWNER_ID))

    assert within(test_db, use) == (second, 1)  # the first owner's passkey is left alone


def test_the_store_recovers_only_an_owner_and_makes_one_on_a_tenant_with_none(test_db: ScratchDb) -> None:
    async def use(db: Database) -> tuple[Recovered | None, Recovered | None, list[UUID]]:
        made = await recover(db, TENANT, PasskeyRow(b"a" * 16, b"k" * 64, 0, "", NOW))  # no owner yet
        nobody = await recover(db, TENANT, PasskeyRow(b"b" * 16, b"k" * 64, 0, "", NOW), uuid4())
        return made, nobody, [u.user_id for u in await UserRows(db.scoped(TENANT)).owners()]

    made, nobody, owners = within(test_db, use)
    assert made is not None
    assert nobody is None  # not an owner: nothing added, nothing audited
    assert owners == [made.user_id]
    assert [row[1] for row in audit(test_db)] == ["identity.recovered"]


# ---- migration 0038's rules in the database itself


def test_a_persons_last_passkey_cannot_be_revoked_even_by_two_removals_at_once(test_db: ScratchDb) -> None:
    async def use(db: Database) -> tuple[StoreError, list[object], int]:
        await WorkspaceRows(db.scoped(TENANT)).add_tenant("Test tenant")
        await UserRows(db.scoped(TENANT)).add_owner(OWNER_ID, "Test Owner", by="system:identity", at=NOW)
        rows = PasskeyRows(db.scoped(TENANT))
        assert await rows.add(PasskeyRow(b"a" * 16, b"k" * 64, 0, "", NOW), OWNER_ID)
        with pytest.raises(StoreError) as only:
            await rows.revoke(b"a" * 16, OWNER_ID, NOW)
        assert await rows.add(PasskeyRow(b"b" * 16, b"k" * 64, 0, "", NOW), OWNER_ID)
        both = await asyncio.gather(
            rows.revoke(b"a" * 16, OWNER_ID, NOW),
            rows.revoke(b"b" * 16, OWNER_ID, NOW),
            return_exceptions=True,
        )
        return only.value, list(both), len(await rows.of_user(OWNER_ID))

    only, both, left = within(test_db, use)
    assert only.code.value == "store.rejected"
    assert sum(r is True for r in both) == 1
    assert sum(isinstance(r, StoreError) for r in both) == 1
    assert left == 1


@pytest.mark.parametrize("name", ["", " Desk", "x" * 61, "line\nbreak"])
def test_the_database_refuses_a_bad_passkey_name(test_db: ScratchDb, name: str) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await WorkspaceRows(db.scoped(TENANT)).add_tenant("Test tenant")
            await UserRows(db.scoped(TENANT)).add_owner(OWNER_ID, "Test Owner", by="system:identity", at=NOW)
            assert await PasskeyRows(db.scoped(TENANT)).add(
                PasskeyRow(b"a" * 16, b"k" * 64, 0, "", NOW), OWNER_ID
            )
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute("UPDATE agentzaaheen.passkeys SET name = $1", name)
        finally:
            await conn.close()

    run(body())


def test_a_revoked_passkey_cannot_be_renamed(test_db: ScratchDb) -> None:
    async def body() -> bool:
        async with open_db(test_db.app_url) as db:
            await WorkspaceRows(db.scoped(TENANT)).add_tenant("Test tenant")
            await UserRows(db.scoped(TENANT)).add_owner(OWNER_ID, "Test Owner", by="system:identity", at=NOW)
            rows = PasskeyRows(db.scoped(TENANT))
            for mark in (b"a", b"b"):
                assert await rows.add(PasskeyRow(mark * 16, b"k" * 64, 0, "", NOW), OWNER_ID)
            assert await rows.revoke(b"a" * 16, OWNER_ID, NOW)
            renamed = await rows.rename(b"a" * 16, OWNER_ID, "Back")
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(
                    "UPDATE agentzaaheen.passkeys SET name = 'Back' WHERE credential_id = $1", b"a" * 16
                )
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute("UPDATE agentzaaheen.passkeys SET user_id = $1", uuid4())
        finally:
            await conn.close()
        return renamed

    assert run(body()) is False
