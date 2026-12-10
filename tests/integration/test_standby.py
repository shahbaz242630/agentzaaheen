"""Going live from standby on a real database (ADR-047 slice 1).

- Only the owner takes a copy out of standby, with their own passkey signed for exactly that; admins
  and members are refused before anything is signed.
- A signature for another change does not fit; a copy already live refuses.
- Going live runs this copy's own ``leave`` once, and every decision is audited (``install.standby``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import pytest

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal, Role, StandbyControl, StandbyVerdict
from agentzaaheen.core.policy.site_address import purpose as site_purpose
from agentzaaheen.core.policy.standby import purpose
from tests.fixtures.principals import ADMIN, OWNER
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_passkey_approvals import Clock, enrol
from tests.integration.test_site_address import passkeys_on

TENANT = UUID("00000000-0000-4000-8000-0000000000f7")


@pytest.fixture(autouse=True)
def _tenant(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT))


class Copy:
    """This copy's own standby switch, as the dashboard's ``Standby`` keeps it."""

    def __init__(self, *, on: bool = True) -> None:
        self.on = on
        self.left = 0

    async def leave(self) -> None:
        self.on = False
        self.left += 1


def control_with[T](
    test_db: ScratchDb,
    use: Callable[[StandbyControl, SoftAuthenticator, Copy], Awaitable[T]],
    *,
    on: bool = True,
) -> T:
    """The standby control over the real passkeys, the owner's passkey set up (made in this tenant)."""

    async def body() -> T:
        clock, device, copy = Clock(), SoftAuthenticator(), Copy(on=on)
        async with open_db(test_db.app_url) as db:
            passkeys = passkeys_on(db, clock)
            await enrol(passkeys, device)
            control = StandbyControl(
                db, TENANT, passkeys=passkeys, clock=clock, is_on=lambda: copy.on, leave=copy.leave
            )
            return await use(control, device, copy)

    return run(body())


def audit(test_db: ScratchDb) -> list[tuple[str, str]]:
    async def body() -> list[tuple[str, str]]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            rows = await conn.fetch(
                "SELECT outcome, reason_code FROM agentzaaheen.audit_log"
                " WHERE tenant_id = $1 AND action = 'install.standby' ORDER BY seq",
                TENANT,
            )
        finally:
            await conn.close()
        return [(r["outcome"], r["reason_code"]) for r in rows]

    return run(body())


def test_the_owner_goes_live_with_their_own_passkey_once(test_db: ScratchDb) -> None:
    async def use(control: StandbyControl, device: SoftAuthenticator, copy: Copy) -> list[object]:
        shown: list[object] = [control.may_go_live(OWNER), control.may_go_live(ADMIN)]
        shown.append(await control.go_live(None, principal=OWNER))  # asks for the passkey first
        signed = device.sign(await control.options(principal=OWNER))
        shown.append(await control.go_live(signed, principal=OWNER))
        shown.append((copy.on, copy.left))
        shown.append(await control.go_live(signed, principal=OWNER))  # already live
        try:
            await control.options(principal=OWNER)
        except PasskeyError as exc:
            shown.append(exc.code)
        return shown

    assert control_with(test_db, use) == [
        True,
        False,
        StandbyVerdict.NEEDS_PASSKEY,
        StandbyVerdict.LIVE,
        (False, 1),
        StandbyVerdict.ALREADY_LIVE,
        "standby.already_live",
    ]
    assert audit(test_db) == [("allow", "standby.live"), ("deny", "standby.already_live")]


def test_only_the_owner_may_and_nothing_is_signed_for_anyone_else(test_db: ScratchDb) -> None:
    async def use(control: StandbyControl, _d: SoftAuthenticator, copy: Copy) -> list[object]:
        shown: list[object] = []
        try:
            await control.options(principal=ADMIN)
        except PasskeyError as exc:
            shown.append(exc.code)
        shown.append(await control.go_live({"id": "x"}, principal=ADMIN))
        member = Principal(role=Role.MEMBER, user_id=ADMIN.user_id)
        shown.append(await control.go_live(None, principal=member))
        shown.append(copy.on)
        return shown

    assert control_with(test_db, use) == [
        "standby.not_allowed",
        StandbyVerdict.NOT_ALLOWED,
        StandbyVerdict.NOT_ALLOWED,
        True,
    ]
    assert audit(test_db) == [("deny", "standby.not_allowed")] * 2


@pytest.mark.parametrize("answer", ["other_change", "garbage"])
def test_a_signature_for_anything_else_keeps_the_copy_in_standby(test_db: ScratchDb, answer: str) -> None:
    async def use(control: StandbyControl, device: SoftAuthenticator, copy: Copy) -> list[object]:
        signed: dict[str, Any]
        if answer == "other_change":  # a real signature, for the site address instead
            signed = device.sign(await control._passkeys.step_up_options(site_purpose(TENANT, None), OWNER))
        else:
            signed = {"id": "not-a-passkey"}
        return [
            await control.go_live(signed, principal=OWNER),
            copy.on,
            purpose(TENANT) != site_purpose(TENANT, None),
        ]

    assert control_with(test_db, use) == [StandbyVerdict.PASSKEY_FAILED, True, True]
    assert audit(test_db) == [("deny", "standby.passkey_failed")]


def test_a_copy_already_live_refuses_before_any_signature(test_db: ScratchDb) -> None:
    async def use(control: StandbyControl, _d: SoftAuthenticator, copy: Copy) -> list[object]:
        shown: list[object] = []
        try:
            await control.options(principal=OWNER)
        except PasskeyError as exc:
            shown.append(exc.code)
        shown.append(await control.go_live({"id": "x"}, principal=OWNER))
        shown.append(copy.left)
        return shown

    assert control_with(test_db, use, on=False) == [
        "standby.already_live",
        StandbyVerdict.ALREADY_LIVE,
        0,
    ]
