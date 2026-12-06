"""Approving with a passkey, end to end on a real database (ADR-SEC-007), with a software authenticator.

Set-up needs the start-up code and works once; an approval needs a signature
for that very request; a stale request, a wrong signature, a replay or a
second use of a challenge are all refused and audited; only a good one
switches the item on.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.auth import FIRST_RUN, PasskeyError, Site, enrol_options
from agentzaaheen.core.policy import (
    Channel,
    PasskeyApprovals,
    PasskeyOverview,
    Principal,
    RegistryControl,
    Role,
    Verdict,
)
from agentzaaheen.core.registry import Invocation, Kind, Registry, Skill, State
from agentzaaheen.core.store import PasskeyRow, PasskeyRows, UserRows, WorkspaceRows
from tests.fixtures.principals import ADMIN, AI_OPERATOR, OWNER, OWNER_ID
from tests.fixtures.recovery import recover
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import ScratchDb, connect_as, open_db, run
from tests.unit.test_log_door_lines import lines

TENANT = uuid4()
NOW = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
CODE = "0a1b2c3d"
SITE = Site(origin="http://localhost:8765")
FILES = "a" * 64
ME = {"principal": OWNER, "channel": Channel.DASHBOARD}
SKILL = "triage-failing-build"


def registry(files: str = FILES) -> Registry:
    skill = Skill(id=SKILL, description="x", invocation=Invocation.AUTO, requires=(), fingerprint=files)
    return Registry(skills=(skill,))


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


def session[T](
    test_db: ScratchDb,
    use: Callable[[PasskeyApprovals, RegistryControl], Awaitable[T]],
    *,
    code: str | None = CODE,
    files: str = FILES,
    clock: Clock | None = None,
    first_run: bool = False,
) -> T:
    async def body() -> T:
        async with open_db(test_db.app_url) as db:
            control = RegistryControl(db, TENANT, registry(files))
            passkeys = PasskeyApprovals(
                db, TENANT, control, SITE, enrol_code=code, clock=clock or Clock(), first_run=first_run
            )
            return await use(passkeys, control)

    return run(body())


async def enrol(passkeys: PasskeyApprovals, device: SoftAuthenticator) -> Principal:
    """Set up ``device`` as the passkey of the tenant's owner; that owner, as the person who acts.

    A tenant with no owner yet gets the made-up ``OWNER`` first, so the passkey is ``OWNER``'s and the
    tests that sign with it act as ``OWNER`` (a fresh install's own random owner is tested on its own).
    """
    db, tenant = passkeys._db, passkeys._tenant
    if not await UserRows(db.scoped(tenant)).owners():
        await WorkspaceRows(db.scoped(tenant)).add_tenant("Test tenant")
        await UserRows(db.scoped(tenant)).add_owner(OWNER_ID, "Chairman", by="system:identity", at=NOW)
    owner = await passkeys.enrol(CODE, device.register(await passkeys.enrol_options(CODE)))
    return Principal(role=Role.OWNER, user_id=owner)


async def asked(control: RegistryControl) -> UUID:
    await control.switch_off(Kind.SKILL, SKILL, now=NOW, **ME)  # type: ignore[arg-type]
    await control.request_on(Kind.SKILL, SKILL, now=NOW, **ME)  # type: ignore[arg-type]
    (pending,) = (await control.standing()).pending
    return pending.id


def audit(test_db: ScratchDb) -> list[tuple[str, str, str]]:
    async def body() -> list[tuple[str, str, str]]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            rows = await conn.fetch(
                "SELECT action, outcome, reason_code FROM agentzaaheen.audit_log WHERE tenant_id ="
                " $1 ORDER BY seq",
                TENANT,
            )
        finally:
            await conn.close()
        return [(r["action"], r["outcome"], r["reason_code"]) for r in rows]

    return run(body())


def test_set_up_needs_the_code_and_works_once(test_db: ScratchDb) -> None:
    device = SoftAuthenticator()

    async def use(passkeys: PasskeyApprovals, _c: RegistryControl) -> tuple[object, ...]:
        before = await passkeys.status()
        with pytest.raises(PasskeyError) as wrong:
            await passkeys.enrol_options("ffffffff")
        await enrol(passkeys, device)
        after = await passkeys.status()
        with pytest.raises(PasskeyError) as again:
            await passkeys.enrol_options(CODE)
        return before, wrong.value.code, after, again.value.code

    before, wrong, after, again = session(test_db, use)
    assert before == (False, True)
    assert wrong == "passkey.wrong_code"
    assert after == (True, False)
    assert again == "passkey.enrol_closed"
    assert ("passkey.enrol", "allow", "passkey.enrolled") in audit(test_db)


def test_without_the_start_up_code_there_is_no_set_up(test_db: ScratchDb) -> None:
    async def use(passkeys: PasskeyApprovals, _c: RegistryControl) -> tuple[object, str]:
        with pytest.raises(PasskeyError) as closed:
            await passkeys.enrol_options(CODE)
        return await passkeys.status(), closed.value.code

    assert session(test_db, use, code=None) == ((False, False), "passkey.enrol_closed")


def test_five_wrong_codes_close_set_up(test_db: ScratchDb) -> None:
    async def use(passkeys: PasskeyApprovals, _c: RegistryControl) -> str:
        for _ in range(5):
            with pytest.raises(PasskeyError):
                await passkeys.enrol_options("ffffffff")
        with pytest.raises(PasskeyError) as closed:
            await passkeys.enrol_options(CODE)  # even the right code now
        return closed.value.code

    assert session(test_db, use) == "passkey.enrol_closed"


def test_a_good_signature_approves_and_switches_on(test_db: ScratchDb) -> None:
    device = SoftAuthenticator()

    async def use(passkeys: PasskeyApprovals, control: RegistryControl) -> tuple[Verdict, State]:
        me = await enrol(passkeys, device)
        request_id = await asked(control)
        options = await passkeys.approve_options(request_id)
        verdict = await passkeys.approve(request_id, device.sign(options), by=me)
        return verdict, (await control.standing()).states[(Kind.SKILL, SKILL)]

    async def counter() -> int:
        async with open_db(test_db.app_url) as db:
            row = await PasskeyRows(db.scoped(TENANT)).active()
            assert row is not None
            return row.sign_count

    assert session(test_db, use) == (Verdict.DONE, State.ON)
    assert run(counter()) == 1
    assert ("registry.approve", "allow", "registry.done") in audit(test_db)


def test_a_signature_for_one_request_cannot_approve_another_or_be_replayed(test_db: ScratchDb) -> None:
    device = SoftAuthenticator()

    async def use(passkeys: PasskeyApprovals, control: RegistryControl) -> tuple[Verdict, Verdict, State]:
        me = await enrol(passkeys, device)
        request_id = await asked(control)
        signed = device.sign(await passkeys.approve_options(request_id))
        other = await passkeys.approve(uuid4(), signed, by=me)  # no challenge was issued for it
        await passkeys.approve(request_id, signed, by=me)
        replay = await passkeys.approve(request_id, signed, by=me)  # the challenge is used up
        return other, replay, (await control.standing()).states[(Kind.SKILL, SKILL)]

    other, replay, state = session(test_db, use)
    assert (other, replay) == (Verdict.PASSKEY_FAILED, Verdict.PASSKEY_FAILED)
    assert state is State.ON  # from the one good approval only


@pytest.mark.parametrize(
    "answer",
    [
        lambda d, o: d.sign(o, tamper=True),
        lambda d, o: d.sign(o, verified=False),
        lambda d, o: d.sign(o, origin="http://127.0.0.1:8765"),
        lambda d, o: SoftAuthenticator().sign(o),  # someone else's passkey
    ],
)
def test_a_bad_signature_switches_nothing_on_and_is_audited(test_db: ScratchDb, answer: object) -> None:
    device = SoftAuthenticator()

    async def use(passkeys: PasskeyApprovals, control: RegistryControl) -> tuple[Verdict, State, int]:
        me = await enrol(passkeys, device)
        request_id = await asked(control)
        options = await passkeys.approve_options(request_id)
        verdict = await passkeys.approve(request_id, answer(device, options), by=me)  # type: ignore[operator]
        standing = await control.standing()
        return verdict, standing.states[(Kind.SKILL, SKILL)], len(standing.pending)

    assert session(test_db, use) == (Verdict.PASSKEY_FAILED, State.OFF, 1)
    assert audit(test_db)[-1][:2] == ("registry.approve", "deny")


def test_an_expired_challenge_is_refused(test_db: ScratchDb) -> None:
    device = SoftAuthenticator()
    clock = Clock()

    async def use(passkeys: PasskeyApprovals, control: RegistryControl) -> Verdict:
        me = await enrol(passkeys, device)
        request_id = await asked(control)
        options = await passkeys.approve_options(request_id)
        clock.now = NOW + timedelta(minutes=3)
        return await passkeys.approve(request_id, device.sign(options), by=me)

    assert session(test_db, use, clock=clock) is Verdict.PASSKEY_FAILED
    assert audit(test_db)[-1] == ("registry.approve", "deny", "passkey.challenge_expired")


def test_a_stale_request_is_refused_before_any_passkey_is_asked(test_db: ScratchDb) -> None:
    device = SoftAuthenticator()

    async def first(passkeys: PasskeyApprovals, control: RegistryControl) -> UUID:
        await enrol(passkeys, device)
        return await asked(control)

    request_id = session(test_db, first)

    async def later(passkeys: PasskeyApprovals, _c: RegistryControl) -> str:
        with pytest.raises(PasskeyError) as caught:
            await passkeys.approve_options(request_id)
        return caught.value.code

    assert session(test_db, later, files="b" * 64) == "registry.stale"


def test_no_passkey_means_nothing_can_be_approved(test_db: ScratchDb) -> None:
    async def use(passkeys: PasskeyApprovals, control: RegistryControl) -> str:
        request_id = await asked(control)
        with pytest.raises(PasskeyError) as caught:
            await passkeys.approve_options(request_id)
        return caught.value.code

    assert session(test_db, use) == "registry.no_passkey"


def test_approve_itself_needs_a_fresh_step_up_and_a_person(test_db: ScratchDb) -> None:
    async def use(_p: PasskeyApprovals, control: RegistryControl) -> list[Verdict]:
        request_id = await asked(control)
        old = NOW - timedelta(minutes=16)
        return [
            await control.approve(request_id, step_up_at=None, now=NOW, **ME),  # type: ignore[arg-type]
            await control.approve(request_id, step_up_at=old, now=NOW, **ME),  # type: ignore[arg-type]
            await control.approve(
                request_id, principal=AI_OPERATOR, channel=Channel.MCP, step_up_at=NOW, now=NOW
            ),
            await control.approve(request_id, step_up_at=NOW, now=NOW, **ME),  # type: ignore[arg-type]
        ]

    assert session(test_db, use) == [Verdict.NOT_ALLOWED] * 3 + [Verdict.DONE]


def test_refuse_closes_a_request_without_a_passkey(test_db: ScratchDb) -> None:
    async def use(_p: PasskeyApprovals, control: RegistryControl) -> tuple[Verdict, Verdict, Verdict, int]:
        request_id = await asked(control)
        done = await control.refuse(request_id, now=NOW, **ME)  # type: ignore[arg-type]
        again = await control.refuse(request_id, now=NOW, **ME)  # type: ignore[arg-type]
        late = await control.approve(request_id, step_up_at=NOW, now=NOW, **ME)  # type: ignore[arg-type]
        return done, again, late, len((await control.standing()).pending)

    assert session(test_db, use) == (Verdict.DONE, Verdict.UNKNOWN_REQUEST, Verdict.UNKNOWN_REQUEST, 0)


def test_the_app_cannot_swap_a_stored_public_key(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            row = PasskeyRow(b"i" * 16, b"k" * 64, 0, "user:chairman", NOW)
            rows = PasskeyRows(db.scoped(TENANT))
            assert await rows.add_first(row)
            assert not await rows.add_first(row)  # only the first
            assert await rows.record_use(b"i" * 16, 3, NOW)  # the counter moves forward
            assert not await rows.record_use(b"i" * 16, 2, NOW)  # never backwards
            assert not await rows.record_use(b"x" * 16, 9, NOW)  # an unknown passkey
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute("UPDATE agentzaaheen.passkeys SET public_key = $1", b"z" * 64)
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute("DELETE FROM agentzaaheen.passkeys")
        finally:
            await conn.close()

    run(body())


def test_a_lost_passkey_is_replaced_with_a_new_start_up_code(test_db: ScratchDb) -> None:
    lost, new = SoftAuthenticator(), SoftAuthenticator()

    async def first(passkeys: PasskeyApprovals, control: RegistryControl) -> UUID:
        await enrol(passkeys, lost)
        return await asked(control)

    request_id = session(test_db, first)

    async def recover(passkeys: PasskeyApprovals, control: RegistryControl) -> tuple[object, ...]:
        before = await passkeys.status()
        me = await enrol(passkeys, new)  # the next start printed a new code: the same owner, a new passkey
        old_sig = lost.sign(await passkeys.approve_options(request_id))
        old = await passkeys.approve(request_id, old_sig, by=me)
        good = await passkeys.approve(request_id, new.sign(await passkeys.approve_options(request_id)), by=me)
        return before, old, good, (await control.standing()).states[(Kind.SKILL, SKILL)]

    before, old, good, state = session(test_db, recover)
    assert before == (True, True)  # a passkey exists, and replacing it is open on this run
    assert (old, good, state) == (Verdict.PASSKEY_FAILED, Verdict.DONE, State.ON)
    assert ("passkey.enrol", "allow", "passkey.replaced") in audit(test_db)


def test_replacing_needs_the_code_like_the_first_set_up(test_db: ScratchDb) -> None:
    async def first(passkeys: PasskeyApprovals, _c: RegistryControl) -> None:
        await enrol(passkeys, SoftAuthenticator())

    session(test_db, first)

    async def without_code(passkeys: PasskeyApprovals, _c: RegistryControl) -> tuple[object, str]:
        with pytest.raises(PasskeyError) as closed:
            await passkeys.enrol_options(CODE)
        return await passkeys.status(), closed.value.code

    assert session(test_db, without_code, code=None) == ((True, False), "passkey.enrol_closed")


def test_recovery_replaces_the_owners_passkeys_and_revoked_ones_stay_revoked(test_db: ScratchDb) -> None:
    first = PasskeyRow(b"a" * 16, b"k" * 64, 0, "user:chairman", NOW)
    second = PasskeyRow(b"b" * 16, b"k" * 64, 0, "user:chairman", NOW)

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            rows = PasskeyRows(db.scoped(TENANT))
            assert await rows.add_first(first)
            assert not await rows.add_first(second)  # only ever the first
            assert await recover(db, TENANT, second)
            active = await rows.active()
            assert active is not None
            assert active.credential_id == b"b" * 16
            assert not await rows.record_use(b"a" * 16, 5, NOW)  # the revoked one is dead
            assert await recover(db, TENANT, second) is None  # the same credential again: nothing changes
            assert (await rows.active()) == active
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            with pytest.raises(asyncpg.UniqueViolationError):  # one row per credential, revoked or not
                await conn.execute(
                    "INSERT INTO agentzaaheen.passkeys (tenant_id, credential_id, public_key, sign_count,"
                    " created_by, created_at, rp_id, user_id) VALUES ($1, $2, $3, 0, 'user:chairman', now(),"
                    " 'localhost', $4)",
                    TENANT, b"a" * 16, b"k" * 64, active.user_id,
                )  # fmt: skip
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(
                    "UPDATE agentzaaheen.passkeys SET revoked_at = NULL WHERE credential_id = $1", b"a" * 16
                )
        finally:
            await conn.close()

    run(body())


def test_a_bad_set_up_answer_is_refused_and_audited(test_db: ScratchDb) -> None:
    device = SoftAuthenticator()

    async def use(passkeys: PasskeyApprovals, _c: RegistryControl) -> tuple[str, str, object]:
        options = await passkeys.enrol_options(CODE)
        with pytest.raises(PasskeyError) as unverified:
            await passkeys.enrol(CODE, device.register(options, verified=False))
        with pytest.raises(PasskeyError) as wrong:
            await passkeys.enrol("ffffffff", device.register(await passkeys.enrol_options(CODE)))
        return unverified.value.code, wrong.value.code, await passkeys.status()

    assert session(test_db, use) == ("passkey.not_verified", "passkey.wrong_code", (False, True))
    assert [row[1:] for row in audit(test_db)] == [
        ("deny", "passkey.not_verified"),
        ("deny", "passkey.wrong_code"),
    ]


def test_the_same_passkey_cannot_be_set_up_twice(test_db: ScratchDb) -> None:
    device = SoftAuthenticator()

    async def first(passkeys: PasskeyApprovals, _c: RegistryControl) -> None:
        await enrol(passkeys, device)

    session(test_db, first)

    async def again(passkeys: PasskeyApprovals, _c: RegistryControl) -> str:
        with pytest.raises(PasskeyError) as caught:
            await enrol(passkeys, device)  # the very same credential as the active one
        return caught.value.code

    assert session(test_db, again) == "passkey.not_saved"


def test_a_counter_that_cannot_move_forward_fails_the_approval(test_db: ScratchDb) -> None:
    device = SoftAuthenticator()

    async def use(passkeys: PasskeyApprovals, control: RegistryControl) -> tuple[Verdict, State]:
        me = await enrol(passkeys, device)
        request_id = await asked(control)
        options = await passkeys.approve_options(request_id)

        async def raced(*_args: object) -> bool:  # another approval moved the counter past us
            return False

        passkeys._rows.record_use = raced  # type: ignore[method-assign,assignment]
        verdict = await passkeys.approve(request_id, device.sign(options), by=me)
        return verdict, (await control.standing()).states[(Kind.SKILL, SKILL)]

    assert session(test_db, use) == (Verdict.PASSKEY_FAILED, State.OFF)
    assert audit(test_db)[-1] == ("registry.approve", "deny", "passkey.counter_went_back")


def test_a_request_decided_in_between_is_not_approved(test_db: ScratchDb) -> None:
    async def use(_p: PasskeyApprovals, control: RegistryControl) -> Verdict:
        request_id = await asked(control)
        real = control.approvable

        async def then_withdrawn(rid: UUID) -> Verdict:
            verdict = await real(rid)
            await control.withdraw(rid, now=NOW, **ME)  # type: ignore[arg-type]
            return verdict

        control.approvable = then_withdrawn  # type: ignore[method-assign,assignment]
        return await control.approve(request_id, step_up_at=NOW, now=NOW, **ME)  # type: ignore[arg-type]

    assert session(test_db, use) is Verdict.UNKNOWN_REQUEST


def test_only_the_chairman_may_refuse(test_db: ScratchDb) -> None:
    async def use(_p: PasskeyApprovals, control: RegistryControl) -> tuple[Verdict, int]:
        request_id = await asked(control)
        verdict = await control.refuse(request_id, principal=AI_OPERATOR, channel=Channel.MCP, now=NOW)
        return verdict, len((await control.standing()).pending)

    assert session(test_db, use) == (Verdict.NOT_ALLOWED, 1)


def test_a_request_for_an_outside_bundle_can_never_be_approved(test_db: ScratchDb) -> None:
    """Asking for one is refused already; this guards a row put there some other way."""
    request_id = uuid4()

    async def plant() -> None:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            await conn.execute(
                "INSERT INTO agentzaaheen.registry_requests (id, tenant_id, kind, item_id,"
                " fingerprint, status,"
                " requested_by, requested_at) VALUES ($1, $2, 'plugin', 'outside', $3, 'pending',"
                " 'user:chairman', now())",
                request_id, TENANT, FILES,
            )  # fmt: skip
        finally:
            await conn.close()

    run(plant())

    async def use(_p: PasskeyApprovals, control: RegistryControl) -> Verdict:
        return await control.approvable(request_id)

    assert session(test_db, use) is Verdict.VIEW_ONLY


def test_the_store_does_not_approve_a_request_that_is_not_pending(test_db: ScratchDb) -> None:
    async def use(_p: PasskeyApprovals, control: RegistryControl) -> bool:
        request_id = await asked(control)
        await control.withdraw(request_id, now=NOW, **ME)  # type: ignore[arg-type]
        return await control._rows.approve(request_id, by="user:chairman", at=NOW, step_up_at=NOW)

    assert session(test_db, use) is False


# ---- signing in to the dashboard (ADR-SEC-010)


def test_signing_in_needs_a_good_signature_for_the_sign_in_challenge_and_is_audited(
    test_db: ScratchDb,
) -> None:
    device = SoftAuthenticator()

    async def use(passkeys: PasskeyApprovals, _c: RegistryControl) -> list[bool]:
        me = await enrol(passkeys, device)
        options = await passkeys.sign_in_options()
        good = device.sign(options)
        first = await passkeys.sign_in(good)  # says who signed in: the passkey's owner
        replayed = await passkeys.sign_in(good)  # the challenge was used: never twice
        stranger = await passkeys.sign_in(SoftAuthenticator().sign(await passkeys.sign_in_options()))
        await passkeys.signed_out("session.by_button", first)
        return [first == me.user_id, replayed is None, stranger is None]

    assert session(test_db, use) == [True, True, True]
    assert audit(test_db)[-4:] == [
        ("session.sign_in", "allow", "session.signed_in"),
        ("session.sign_in", "deny", "passkey.no_challenge"),
        ("session.sign_in", "deny", "passkey.unknown"),
        ("session.sign_out", "allow", "session.by_button"),
    ]


def test_without_a_passkey_no_sign_in_is_offered(test_db: ScratchDb) -> None:
    async def use(passkeys: PasskeyApprovals, _c: RegistryControl) -> str:
        with pytest.raises(PasskeyError) as caught:
            await passkeys.sign_in_options()
        return caught.value.code

    assert session(test_db, use) == "registry.no_passkey"


def test_a_counter_that_cannot_move_forward_fails_the_sign_in(test_db: ScratchDb) -> None:
    device = SoftAuthenticator()

    async def use(passkeys: PasskeyApprovals, _c: RegistryControl) -> bool:
        await enrol(passkeys, device)
        options = await passkeys.sign_in_options()

        async def raced(*_args: object) -> bool:  # another signature moved the counter past us
            return False

        passkeys._rows.record_use = raced  # type: ignore[method-assign,assignment]
        return await passkeys.sign_in(device.sign(options)) is not None

    assert session(test_db, use) is False
    assert audit(test_db)[-1] == ("session.sign_in", "deny", "passkey.counter_went_back")


# ---- the first passkey with no code (ADR-SEC-015)


async def first_run(passkeys: PasskeyApprovals, device: SoftAuthenticator) -> None:
    await passkeys.first_run(device.register(await passkeys.first_run_options()))


def test_with_no_passkey_the_first_is_set_up_with_no_code_then_the_window_closes(
    test_db: ScratchDb, capsys: pytest.CaptureFixture[str]
) -> None:
    device = SoftAuthenticator()

    async def use(
        passkeys: PasskeyApprovals, _c: RegistryControl
    ) -> tuple[PasskeyOverview, PasskeyOverview, str, PasskeyRow | None]:
        before = await passkeys.overview()
        await first_run(passkeys, device)
        after = await passkeys.overview()
        with pytest.raises(PasskeyError) as closed:
            await passkeys.first_run_options()
        active = await passkeys._rows.active()  # the stored row itself
        return before, after, closed.value.code, active

    before, after, closed, active = session(test_db, use, code=None, first_run=True)
    assert (before.enrolled, before.first_run_open, before.enrolment_open, before.set_up_at) == (
        False, True, False, None
    )  # fmt: skip
    assert (after.enrolled, after.first_run_open, after.set_up_at) == (True, False, NOW)
    assert closed == "passkey.first_run_closed"
    assert active is not None
    assert active.created_by == f"user:{active.user_id}"  # added by the owner it belongs to (ADR-042)
    assert audit(test_db) == [
        ("passkey.first_run", "allow", "passkey.enrolled_first_run"),
        ("passkey.first_run", "deny", "passkey.first_run_closed"),
    ]
    (line,) = lines(capsys, "passkey_first_run_set_up")  # the plain-English line, as well as the audit row
    assert "with no code" in line["what"]


def test_two_first_run_set_ups_at_once_cannot_both_win(test_db: ScratchDb) -> None:
    """Two dashboards (each with its own challenges and lock) race: the database lets exactly one in."""
    first, second = SoftAuthenticator(), SoftAuthenticator()

    async def body() -> tuple[list[object], int]:
        async with open_db(test_db.app_url) as db_a, open_db(test_db.app_url) as db_b:
            a = PasskeyApprovals(
                db_a, TENANT, RegistryControl(db_a, TENANT, registry()), SITE,
                enrol_code=None, clock=Clock(), first_run=True,
            )  # fmt: skip
            b = PasskeyApprovals(
                db_b, TENANT, RegistryControl(db_b, TENANT, registry()), SITE,
                enrol_code=None, clock=Clock(), first_run=True,
            )  # fmt: skip
            answer_a = first.register(await a.first_run_options())
            answer_b = second.register(await b.first_run_options())  # both asked while none existed
            results = await asyncio.gather(
                a.first_run(answer_a), b.first_run(answer_b), return_exceptions=True
            )
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            count = await conn.fetchval(
                "SELECT count(*) FROM agentzaaheen.passkeys WHERE tenant_id = $1", TENANT
            )
        finally:
            await conn.close()
        return list(results), int(count)

    results, count = run(body())
    assert sum(isinstance(r, UUID) for r in results) == 1  # the one that won says whose passkey it is
    (refused,) = [r for r in results if not isinstance(r, UUID)]
    assert isinstance(refused, PasskeyError)
    assert refused.code == "passkey.first_run_closed"
    assert count == 1
    assert sorted(row[1:] for row in audit(test_db) if row[0] == "passkey.first_run") == [
        ("allow", "passkey.enrolled_first_run"),
        ("deny", "passkey.first_run_closed"),
    ]


def test_once_a_passkey_exists_the_first_run_path_is_refused_and_never_replaces_it(
    test_db: ScratchDb,
) -> None:
    owner, intruder = SoftAuthenticator(), SoftAuthenticator()

    async def set_up(passkeys: PasskeyApprovals, _c: RegistryControl) -> None:
        await enrol(passkeys, owner)  # the owner, with the start-up code

    session(test_db, set_up)

    async def later(passkeys: PasskeyApprovals, _c: RegistryControl) -> tuple[object, ...]:
        before = await passkeys._rows.active()  # the stored row itself
        with pytest.raises(PasskeyError) as options:
            await passkeys.first_run_options()
        # Even a well-made answer to a first-run challenge is refused now.
        challenge = passkeys._challenges.issue(FIRST_RUN)
        with pytest.raises(PasskeyError) as answer:
            await passkeys.first_run(intruder.register(enrol_options(SITE, challenge, [])))
        return before, options.value.code, answer.value.code, await passkeys._rows.active()

    before, options, answer, after = session(test_db, later, code=None, first_run=True)
    assert options == answer == "passkey.first_run_closed"
    assert before == after  # the owner's passkey is untouched
    assert ("passkey.first_run", "deny", "passkey.first_run_closed") in audit(test_db)


def test_the_first_run_path_is_shut_where_it_is_not_turned_on(test_db: ScratchDb) -> None:
    device = SoftAuthenticator()

    async def use(passkeys: PasskeyApprovals, _c: RegistryControl) -> tuple[object, str]:
        with pytest.raises(PasskeyError) as closed:
            await first_run(passkeys, device)
        return (await passkeys.overview()).first_run_open, closed.value.code

    assert session(test_db, use, code=None) == (False, "passkey.first_run_closed")


def test_a_bad_first_run_answer_is_refused_audited_and_leaves_the_window_open(test_db: ScratchDb) -> None:
    device = SoftAuthenticator()

    async def use(passkeys: PasskeyApprovals, _c: RegistryControl) -> tuple[str, bool]:
        options = await passkeys.first_run_options()
        with pytest.raises(PasskeyError) as unverified:
            await passkeys.first_run(device.register(options, verified=False))
        return unverified.value.code, (await passkeys.overview()).first_run_open

    assert session(test_db, use, code=None, first_run=True) == ("passkey.not_verified", True)
    assert audit(test_db) == [("passkey.first_run", "deny", "passkey.not_verified")]


def test_refused_first_run_tries_are_audited_at_most_five_before_a_minutes_wait(
    test_db: ScratchDb, capsys: pytest.CaptureFixture[str]
) -> None:
    """A local process hammering the closed door cannot flood the audit log."""
    owner, intruder = SoftAuthenticator(), SoftAuthenticator()
    clock = Clock()

    async def use(passkeys: PasskeyApprovals, _c: RegistryControl) -> list[str]:
        await enrol(passkeys, owner)  # a passkey exists, so the first-run door is closed
        codes = []
        for _ in range(8):
            with pytest.raises(PasskeyError) as refused:
                await passkeys.first_run_options()
            codes.append(refused.value.code)
        with pytest.raises(PasskeyError) as answer:  # the answer route waits too
            await passkeys.first_run(intruder.register(enrol_options(SITE, b"c" * 32, [])))
        codes.append(answer.value.code)
        clock.now += timedelta(minutes=1, seconds=1)
        with pytest.raises(PasskeyError) as later:
            await passkeys.first_run_options()
        codes.append(later.value.code)
        return codes

    codes = session(test_db, use, first_run=True, clock=clock)
    closed, wait = "passkey.first_run_closed", "passkey.first_run_wait"
    assert codes == [closed] * 5 + [wait] * 4 + [closed]
    assert [row for row in audit(test_db) if row[0] == "passkey.first_run"] == [
        ("passkey.first_run", "deny", closed)
    ] * 6  # five, the wait (nothing written), then one more after the minute
    assert len(lines(capsys, "passkey_first_run_waiting")) == 1


# ---- who signed (ADR-042 slice 2): a step-up counts only when the person acting signed it


def test_a_step_up_signed_by_someone_other_than_the_person_acting_is_refused(test_db: ScratchDb) -> None:
    device = SoftAuthenticator()

    async def use(passkeys: PasskeyApprovals, _c: RegistryControl) -> tuple[object, object]:
        me = await enrol(passkeys, device)
        other = await passkeys.step_up(
            "step:x", device.sign(await passkeys.step_up_options("step:x")), by=ADMIN
        )
        mine = await passkeys.step_up("step:x", device.sign(await passkeys.step_up_options("step:x")), by=me)
        return other, mine

    other, mine = session(test_db, use)
    assert (other, mine) == (None, NOW)
    assert audit(test_db)[-2:] == [
        ("passkey.step_up", "deny", "step_up.other_user"),
        ("passkey.step_up", "allow", "passkey.step_up_ok"),
    ]


def test_an_approval_signed_by_someone_else_switches_nothing_on(test_db: ScratchDb) -> None:
    device = SoftAuthenticator()

    async def use(passkeys: PasskeyApprovals, control: RegistryControl) -> tuple[Verdict, State]:
        await enrol(passkeys, device)
        request_id = await asked(control)
        signed = device.sign(await passkeys.approve_options(request_id))
        verdict = await passkeys.approve(request_id, signed, by=ADMIN)
        return verdict, (await control.standing()).states[(Kind.SKILL, SKILL)]

    assert session(test_db, use) == (Verdict.PASSKEY_FAILED, State.OFF)
    assert audit(test_db)[-1] == ("registry.approve", "deny", "step_up.other_user")


def test_the_passkeys_owner_is_found_with_their_role_and_nobody_else_is(test_db: ScratchDb) -> None:
    device = SoftAuthenticator()

    async def use(passkeys: PasskeyApprovals, _c: RegistryControl) -> tuple[object, object, object]:
        owner = await passkeys.first_run(device.register(await passkeys.first_run_options()))
        return owner, await passkeys.principal(owner), await passkeys.principal(uuid4())

    owner, found, nobody = session(test_db, use, code=None, first_run=True)
    assert found == Principal(role=Role.OWNER, user_id=owner)
    assert nobody is None
