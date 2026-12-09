"""The owner's site address on a real database (ADR-042 §8, slice 5, migration 0053).

- Each passkey works only at the host it was made at: one made at localhost is
  refused at the site address and one made there is refused at localhost, even
  when the signature itself names the other host.
- A first passkey for the site address comes from the start-up code typed at
  the site address (recovery that keeps the owner's other passkeys); the tenant's
  very first passkey is never made there, with a code or without.
- Setting, changing and clearing the address need the owner's own passkey for
  exactly that address; admins are refused; malformed addresses are refused
  before any signature; every decision is audited, never with the address.
- Saving the other settings never touches the address, and the database keeps
  its own floor on what an address may be.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError, Site, through
from agentzaaheen.core.policy import (
    PasskeyApprovals,
    Principal,
    RegistryControl,
    Role,
    SiteAddressControl,
    SiteVerdict,
    TenantSettingsControl,
)
from agentzaaheen.core.policy.site_address import purpose
from agentzaaheen.core.store import Database, PasskeyRows, StoreError, TenantSettingsRows
from tests.fixtures.principals import ADMIN, OWNER
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_dashboard_switches import HERE, laptop_url, start, ui
from tests.integration.test_passkey_approvals import CODE, SITE, Clock, enrol, registry
from tests.integration.test_tenant_settings import WANTED
from tools import laptop_db

__all__ = ["laptop_url", "ui"]  # pytest fixtures shared with the switches tests

TENANT = UUID("00000000-0000-4000-8000-0000000000f3")
ADDRESS = "https://team.example.com"
REMOTE = Site(rp_id="team.example.com", origin=ADDRESS)


@pytest.fixture(autouse=True)
def _tenant(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT))


def passkeys_on(
    db: Database, clock: Clock, *, code: str | None = CODE, first_run: bool = False, keep_others: bool = False
) -> PasskeyApprovals:
    """This tenant's passkeys as one dashboard start makes them (localhost outside a request)."""
    control = RegistryControl(db, TENANT, registry())
    return PasskeyApprovals(
        db, TENANT, control, SITE, enrol_code=code, clock=clock, first_run=first_run, keep_others=keep_others
    )


def at_site_device() -> SoftAuthenticator:
    return SoftAuthenticator(origin=ADDRESS, rp_id=REMOTE.rp_id)


async def signed_in(passkeys: PasskeyApprovals, device: SoftAuthenticator, **knobs: object) -> UUID | None:
    return await passkeys.sign_in(device.sign(await passkeys.sign_in_options(), **knobs))  # type: ignore[arg-type]


async def site_passkey(db: Database, clock: Clock) -> SoftAuthenticator:
    """The owner's first passkey for the site address: the start-up code typed at the site address."""
    device = at_site_device()
    recovery = passkeys_on(
        db, clock, keep_others=True
    )  # a restart with --recover-owner --keep-other-passkeys
    with through(REMOTE):
        await recovery.enrol(CODE, device.register(await recovery.enrol_options(CODE)))
    return device


def test_each_passkey_works_only_at_the_host_it_was_made_at(test_db: ScratchDb) -> None:
    async def body() -> list[object]:
        clock, local = Clock(), SoftAuthenticator()
        async with open_db(test_db.app_url) as db:
            passkeys = passkeys_on(db, clock)
            owner = await enrol(passkeys, local)
            remote = await site_passkey(db, clock)
            rows = await PasskeyRows(db.scoped(TENANT)).of_user(owner.user_id)  # type: ignore[arg-type]
            later = passkeys_on(db, clock, code=None)
            shown: list[object] = [sorted(r.rp_id for r in rows)]
            with through(REMOTE):
                shown.append(await signed_in(later, local))  # a localhost passkey at the site
                # ... even when its signature names the site: the stored passkey was made for localhost
                shown.append(await signed_in(later, local, origin=ADDRESS, rp_id=REMOTE.rp_id))
                shown.append(await signed_in(later, remote) == owner.user_id)
            shown.append(await signed_in(later, remote))  # a site passkey at localhost
            shown.append(await signed_in(later, remote, origin="http://localhost:8765", rp_id="localhost"))
            shown.append(await signed_in(later, local) == owner.user_id)
            return shown

    assert run(body()) == [["localhost", "team.example.com"], None, None, True, None, None, True]
    assert ("session.sign_in", "deny", "passkey.other_host") in audit(test_db, "session.sign_in")


def test_a_step_up_offers_and_accepts_only_this_hosts_passkeys(test_db: ScratchDb) -> None:
    async def body() -> list[object]:
        clock, local = Clock(), SoftAuthenticator()
        async with open_db(test_db.app_url) as db:
            passkeys = passkeys_on(db, clock)
            owner = await enrol(passkeys, local)
            remote = await site_passkey(db, clock)
            later = passkeys_on(db, clock, code=None)
            with through(REMOTE):
                offered = await later.step_up_options("step:test:one", owner)
                refused = await later.step_up("step:test:one", local.sign(offered), by=owner)
                offered = await later.step_up_options("step:test:two", owner)
                allowed = await later.step_up("step:test:two", remote.sign(offered), by=owner)
            listed = offered["allowCredentials"]
            return [refused, allowed is not None, len(listed)]  # type: ignore[arg-type]

    assert run(body()) == [None, True, 1]


def test_a_challenge_made_at_one_host_is_never_answered_at_the_other(test_db: ScratchDb) -> None:
    async def body() -> UUID | None:
        clock, local = Clock(), SoftAuthenticator()
        async with open_db(test_db.app_url) as db:
            passkeys = passkeys_on(db, clock)
            await enrol(passkeys, local)
            remote = await site_passkey(db, clock)
            later = passkeys_on(db, clock, code=None)
            options = await later.sign_in_options()  # asked at localhost ...
            with through(REMOTE):
                return await later.sign_in(remote.sign(options))  # ... answered at the site address

    assert run(body()) is None
    assert ("session.sign_in", "deny", "passkey.no_challenge") in audit(test_db, "session.sign_in")


def test_asking_for_sign_in_options_in_a_loop_never_replaces_the_one_being_signed(test_db: ScratchDb) -> None:
    async def body() -> bool:
        clock, local = Clock(), SoftAuthenticator()
        async with open_db(test_db.app_url) as db:
            passkeys = passkeys_on(db, clock)
            owner = await enrol(passkeys, local)
            remote = await site_passkey(db, clock)
            later = passkeys_on(db, clock, code=None)
            with through(REMOTE):
                mine = await later.sign_in_options()
                for _ in range(20):  # someone else at the site address, asking again and again
                    await later.sign_in_options()
                return await later.sign_in(remote.sign(mine)) == owner.user_id

    assert run(body()) is True


def test_wrong_codes_at_the_site_never_close_recovery_at_localhost(test_db: ScratchDb) -> None:
    async def body() -> list[object]:
        clock, local = Clock(), SoftAuthenticator()
        async with open_db(test_db.app_url) as db:
            await enrol(passkeys_on(db, clock), local)
            recovery = passkeys_on(db, clock, keep_others=True)
            shown: list[object] = []
            with through(REMOTE):
                for _ in range(5):
                    try:
                        await recovery.enrol_options("ffffffff")
                    except PasskeyError as exc:
                        shown.append(exc.code)
                try:
                    await recovery.enrol_options(CODE)
                except PasskeyError as exc:
                    shown.append(exc.code)
                shown.append((await recovery.overview()).enrolment_open)
            shown.append((await recovery.overview()).enrolment_open)  # still open at localhost
            shown.append("challenge" in await recovery.enrol_options(CODE))
            return shown

    assert run(body()) == [*["passkey.wrong_code"] * 5, "passkey.enrol_closed", False, True, True]


def test_the_tenants_first_passkey_is_never_made_at_the_site_address(test_db: ScratchDb) -> None:
    async def body() -> list[object]:
        clock = Clock()
        async with open_db(test_db.app_url) as db:
            passkeys = passkeys_on(db, clock, first_run=True)
            shown: list[object] = []
            with through(REMOTE):
                shown.append((await passkeys.overview()).first_run_open)
                for attempt in (
                    passkeys.first_run_options,
                    lambda: passkeys.enrol_options(CODE),
                ):
                    try:
                        await attempt()
                    except PasskeyError as exc:
                        shown.append(exc.code)
            shown.append((await passkeys.overview()).first_run_open)  # still open at localhost
            shown.append(await PasskeyRows(db.scoped(TENANT)).active())
            return shown

    assert run(body()) == [False, "passkey.first_run_closed", "passkey.first_at_localhost", True, None]


def test_a_code_set_up_answered_at_the_site_with_no_passkey_yet_is_refused(test_db: ScratchDb) -> None:
    # Options asked at localhost, the answer sent at the site address: still never the tenant's first passkey.
    async def body() -> list[object]:
        clock, device = Clock(), SoftAuthenticator()
        async with open_db(test_db.app_url) as db:
            passkeys = passkeys_on(db, clock)
            options = await passkeys.enrol_options(CODE)
            with through(REMOTE):
                try:
                    await passkeys.enrol(CODE, device.register(options))
                except PasskeyError as exc:
                    return [exc.code, await PasskeyRows(db.scoped(TENANT)).active()]
            return ["saved"]

    # The challenge was made at localhost, so the site address has none to answer: nothing is saved.
    assert run(body()) == ["passkey.no_challenge", None]


def control_with[T](
    test_db: ScratchDb,
    use: Callable[[SiteAddressControl, SoftAuthenticator, Clock, list[str | None]], Awaitable[T]],
) -> T:
    """The site address control over the real passkeys, the owner's localhost passkey set up."""

    async def body() -> T:
        clock, device, heard = Clock(), SoftAuthenticator(), list[str | None]()
        async with open_db(test_db.app_url) as db:
            passkeys = passkeys_on(db, clock)
            await enrol(passkeys, device)
            control = SiteAddressControl(db, TENANT, passkeys=passkeys, clock=clock, on_change=heard.append)
            return await use(control, device, clock, heard)

    return run(body())


def test_the_owner_sets_changes_and_clears_it_with_their_own_passkey(test_db: ScratchDb) -> None:
    async def use(
        control: SiteAddressControl, device: SoftAuthenticator, clock: Clock, heard: list[str | None]
    ) -> list[object]:
        shown: list[object] = [await control.read()]
        shown.append(await control.save(" HTTPS://Team.Example.com/ ", None, principal=OWNER))
        signed = device.sign(await control.options(" HTTPS://Team.Example.com/ ", principal=OWNER))
        shown.append(await control.save(" HTTPS://Team.Example.com/ ", signed, principal=OWNER))
        shown.append((await control.read()).address)
        clock.now += timedelta(seconds=1)
        signed = device.sign(await control.options("https://ops.example.org:8443", principal=OWNER))
        shown.append(await control.save("https://ops.example.org:8443", signed, principal=OWNER))
        signed = device.sign(await control.options("", principal=OWNER))
        shown.append(await control.save("", signed, principal=OWNER))
        shown.append((await control.read()).address)
        shown.append(list(heard))
        return shown

    first, *rest = control_with(test_db, use)
    assert (first.address, first.changed_at) == (None, None)  # type: ignore[attr-defined]
    assert rest == [
        SiteVerdict.NEEDS_PASSKEY,
        SiteVerdict.SAVED,
        ADDRESS,
        SiteVerdict.SAVED,
        SiteVerdict.SAVED,
        None,
        [ADDRESS, "https://ops.example.org:8443", None],
    ]
    assert audit(test_db, "settings.site_address") == [("settings.site_address", "allow", "site.saved")] * 3
    assert "team.example.com" not in str(details(test_db))  # the audit never holds the address


def test_a_signature_for_one_address_cannot_save_another(test_db: ScratchDb) -> None:
    async def use(
        control: SiteAddressControl, device: SoftAuthenticator, _c: Clock, heard: list[str | None]
    ) -> list[object]:
        signed = device.sign(await control.options(ADDRESS, principal=OWNER))
        other = await control.save("https://evil.example.net", signed, principal=OWNER)
        return [
            other,
            (await control.read()).address,
            heard,
            purpose(TENANT, ADDRESS) != purpose(TENANT, None),
        ]

    assert control_with(test_db, use) == [SiteVerdict.PASSKEY_FAILED, None, [], True]


def test_only_an_owner_may_set_it(test_db: ScratchDb) -> None:
    async def use(
        control: SiteAddressControl, _d: SoftAuthenticator, _c: Clock, _h: list[str | None]
    ) -> list[object]:
        shown: list[object] = []
        try:
            await control.options(ADDRESS, principal=ADMIN)
        except PasskeyError as exc:
            shown.append(exc.code)
        shown.append(await control.save(ADDRESS, {"id": "x"}, principal=ADMIN))
        member = Principal(role=Role.MEMBER, user_id=ADMIN.user_id)
        shown.append(await control.save(ADDRESS, None, principal=member))
        shown.append((await control.read()).address)
        return shown

    assert control_with(test_db, use) == [
        "site.not_allowed",
        SiteVerdict.NOT_ALLOWED,
        SiteVerdict.NOT_ALLOWED,
        None,
    ]


@pytest.mark.parametrize(
    ("typed", "verdict"),
    [
        ("http://team.example.com", SiteVerdict.NOT_HTTPS),
        ("https://team.example.com/app", SiteVerdict.HAS_PATH),
        ("https://user@team.example.com", SiteVerdict.HAS_USER),
        ("https://10.0.0.5", SiteVerdict.IP_ADDRESS),
        ("https://localhost", SiteVerdict.LOCAL_NAME),
        ("https://team.example.com:70000", SiteVerdict.BAD_PORT),
    ],
)
def test_a_malformed_address_is_refused_and_audited_before_any_signature(
    test_db: ScratchDb, typed: str, verdict: SiteVerdict
) -> None:
    async def use(
        control: SiteAddressControl, _d: SoftAuthenticator, _c: Clock, heard: list[str | None]
    ) -> list[object]:
        shown: list[object] = []
        try:
            await control.options(typed, principal=OWNER)
        except PasskeyError as exc:
            shown.append(exc.code)
        shown.append(await control.save(typed, {"id": "x"}, principal=OWNER))
        shown.append(heard)
        return shown

    assert control_with(test_db, use) == [verdict.value, verdict, []]
    assert audit(test_db, "settings.site_address") == [("settings.site_address", "deny", verdict.value)]


def test_saving_the_other_settings_keeps_the_site_address(test_db: ScratchDb) -> None:
    async def body() -> list[object]:
        clock, device = Clock(), SoftAuthenticator()
        async with open_db(test_db.app_url) as db:
            passkeys = passkeys_on(db, clock)
            await enrol(passkeys, device)
            site = SiteAddressControl(db, TENANT, passkeys=passkeys, clock=clock)
            await site.save(
                ADDRESS, device.sign(await site.options(ADDRESS, principal=OWNER)), principal=OWNER
            )
            clock.now += timedelta(seconds=1)
            settings = TenantSettingsControl(db, TENANT, passkeys=passkeys, clock=clock)
            saved = await settings.save(WANTED, device.sign(await settings.options(WANTED)), principal=OWNER)
            return [saved.value, (await site.read()).address, (await settings.read()).settings == WANTED]

    assert run(body()) == ["settings.saved", ADDRESS, True]


@pytest.mark.parametrize(
    "bad",
    [
        "http://team.example.com",
        "https://team.example.com/",
        "https://Team.example.com",
        "https://team..example.com",
        "https://team.example.com/path",
        "https://user@team.example.com",
        "https://" + "a" * 300 + ".com",
    ],
)
def test_the_database_keeps_its_own_floor_on_the_address(test_db: ScratchDb, bad: str) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            at = Clock().now
            await TenantSettingsRows(db.scoped(TENANT)).put_site(
                bad, changed_by=OWNER.actor, changed_at=at, step_up_at=at
            )

    with pytest.raises(StoreError):
        run(body())


def test_the_store_saves_reads_and_clears_the_address(test_db: ScratchDb) -> None:
    async def body() -> list[object]:
        async with open_db(test_db.app_url) as db:
            rows, at = TenantSettingsRows(db.scoped(TENANT)), Clock().now
            shown: list[object] = [await rows.site_address()]
            await rows.put_site(ADDRESS, changed_by=OWNER.actor, changed_at=at, step_up_at=at)
            shown.append(await rows.site_address())
            await rows.put_site(None, changed_by=OWNER.actor, changed_at=at, step_up_at=at)
            shown.append(await rows.site_address())
            shown.append(await rows.get() is not None)  # a row with the defaults now exists
            return shown

    at = Clock().now
    assert run(body()) == [None, (ADDRESS, at), None, True]


def audit(test_db: ScratchDb, action: str) -> list[tuple[str, str, str]]:
    async def body() -> list[tuple[str, str, str]]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            rows = await conn.fetch(
                "SELECT action, outcome, reason_code FROM agentzaaheen.audit_log"
                " WHERE tenant_id = $1 AND action = $2 ORDER BY seq",
                TENANT,
                action,
            )
        finally:
            await conn.close()
        return [(r["action"], r["outcome"], r["reason_code"]) for r in rows]

    return run(body())


def details(test_db: ScratchDb) -> list[object]:
    async def body() -> list[object]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            rows = await conn.fetch(
                "SELECT details, target_ref FROM agentzaaheen.audit_log WHERE tenant_id = $1", TENANT
            )
        finally:
            await conn.close()
        return [(r["details"], r["target_ref"]) for r in rows]

    return run(body())


# ---- the whole dashboard over the laptop database: set it, answer it, restart, remove it


def signed(client: TestClient, path: str, body: dict[str, object], device: SoftAuthenticator) -> Response:
    """POST ``body`` to ``path`` once the owner's passkey signed the options it asked for."""
    options = client.post(f"{path}/options", json=body, headers=HERE).json()["options"]
    answer: Response = client.post(path, json={**body, "credential": device.sign(options)}, headers=HERE)
    return answer


def test_the_dashboard_sets_answers_keeps_and_removes_the_site_address(
    ui: Path, laptop_url: SecretStr, capsys: pytest.CaptureFixture[str]
) -> None:
    owner, this_computer = SoftAuthenticator(), ("127.0.0.1", 50000)
    with TestClient(
        start(ui, laptop_url, sign_in=True), base_url="http://localhost:8765", client=this_computer
    ) as c:
        assert "no passkey is set up yet" in capsys.readouterr().out  # the start warns until the first exists
        options = c.post("/api/passkey/first/options", json={}, headers=HERE).json()["options"]
        assert (
            c.post(
                "/api/passkey/first", json={"credential": owner.register(options)}, headers=HERE
            ).status_code
            == 200
        )
        assert c.get("/api/settings/site").json() == {
            "switches": True,
            "address": None,
            "opened_at": "http://localhost:8765",
            "changed_at": None,
        }
        assert c.get(f"{ADDRESS}/").status_code == 400  # not answered yet
        unsigned = c.post("/api/settings/site", json={"address": ADDRESS}, headers=HERE)
        assert (unsigned.status_code, unsigned.json()) == (409, {"detail": "site.needs_passkey"})
        saved = signed(c, "/api/settings/site", {"address": ADDRESS}, owner)
        assert (saved.status_code, saved.json()["address"]) == (200, ADDRESS)
        assert c.get(f"{ADDRESS}/").status_code == 200  # answered at once, no restart
        assert c.get(f"{ADDRESS}/api/session").json() == {"required": True, "signed_in": False}

    # A restart answers the saved address from the start, and no longer warns (a passkey exists).
    with TestClient(
        start(ui, laptop_url, sign_in=True), base_url="http://localhost:8765", client=this_computer
    ) as c:
        assert "no passkey is set up yet" not in capsys.readouterr().out
        assert c.get(f"{ADDRESS}/").status_code == 200
        options = c.post("/api/session/options", json={}, headers=HERE).json()["options"]
        assert (
            c.post("/api/session", json={"credential": owner.sign(options)}, headers=HERE).status_code == 200
        )
        removed = signed(c, "/api/settings/site", {"address": ""}, owner)
        assert (removed.status_code, removed.json()["address"]) == (200, None)
        assert c.get(f"{ADDRESS}/").status_code == 400  # localhost only again, at once
        assert c.get("/api/session").json()["signed_in"] is True  # localhost's own sign-in is untouched

    async def stored() -> object:
        async with open_db(laptop_url.get_secret_value()) as db:
            return await TenantSettingsRows(db.scoped(laptop_db.LAPTOP_TENANT)).site_address()

    assert run(stored()) is None


def test_a_saved_address_todays_rules_refuse_is_never_answered(ui: Path, laptop_url: SecretStr) -> None:
    async def save_old() -> None:  # passes the database's floor, not today's rules (one label)
        async with open_db(laptop_url.get_secret_value()) as db:
            at = Clock().now
            await TenantSettingsRows(db.scoped(laptop_db.LAPTOP_TENANT)).put_site(
                "https://team", changed_by=OWNER.actor, changed_at=at, step_up_at=at
            )

    run(save_old())
    with TestClient(start(ui, laptop_url, sign_in=True), base_url="http://localhost:8765") as c:
        assert c.get("https://team/").status_code == 400
        assert c.get("/").status_code == 200
