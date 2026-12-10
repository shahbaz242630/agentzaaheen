"""The alert keys sealed in the vault from the page, on a real database (ADR-047 slice 2).

- Saving and removing are the owner's alone, each signed with their own passkey for exactly that value
  (or that removal); admins are refused before anything is signed, bad values before any signature.
- The database keeps only ciphertext; the page sees at most the last four characters; the audit log
  (``settings.alert_key``) never holds a value.
- At the dashboard's start every saved value is opened (``saved_at_start``), in the install's workspace.
- Testing uses the saved value: the ntfy test is refused in standby (ADR-047 slice 1), the Healthchecks
  test only checks the address, the D1 test is handed the key and the checker's id.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import cast

import pytest
from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import (
    AlertSetting,
    AlertValue,
    AlertVerdict,
    PasskeyApprovals,
    RegistryControl,
)
from agentzaaheen.core.policy.alert_keys import CHECKER_DB_SLOT, CHECKER_KEY_SLOT, NTFY_SLOT, PING_SLOT
from agentzaaheen.core.store import Database
from agentzaaheen.core.vault import Keyring, MasterKey
from tests.fixtures.principals import ADMIN, OWNER
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_passkey_approvals import CODE, SITE, Clock, enrol, registry
from tools import vault_key
from tools.dashboard_alert_keys import LaptopAlertKeys, LiveTester, saved_at_start
from tools.dashboard_switches import LaptopSwitches
from tools.laptop_db import LAPTOP_TENANT

TENANT = LAPTOP_TENANT
HOME = vault_key.CLAUDE_WORKSPACE
RING = Keyring([MasterKey.generate("test-1")], current_id="test-1")
OTHER_RING = Keyring([MasterKey.generate("test-2")], current_id="test-2")
TOPIC = "made-up-topic-" + "t" * 10  # built here, never a real topic
OTHER_TOPIC = "other-topic-" + "o" * 10
PING = "https://hc-ping.com/" + "0" * 8 + "-0000-4000-8000-" + "0" * 12
KEY = "cf" + "k" * 38  # built here, never a real key
CHECKER = "a" * 32 + "/12345678-90ab-cdef-1234-567890abcdef"


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, HOME))


@dataclass
class FakeTester:
    """Answers each test as told and remembers what it was handed (never a real service)."""

    passes: bool = True
    calls: list[tuple[str, str, str | None]] = field(default_factory=list)

    async def ntfy(self, topic: SecretStr) -> bool:
        self.calls.append(("ntfy", topic.get_secret_value(), None))
        return self.passes

    async def checker(self, key: SecretStr, checker_db: str) -> bool:
        self.calls.append(("checker", key.get_secret_value(), checker_db))
        return self.passes


class Switches:
    """What ``LaptopAlertKeys`` asks the laptop's switches for: the database and the passkeys."""

    def __init__(self, db: Database, passkeys: PasskeyApprovals) -> None:
        self._db = db
        self._passkeys = passkeys

    async def database(self) -> Database:
        return self._db

    async def passkey_signer(self) -> PasskeyApprovals:
        return self._passkeys


@dataclass
class World:
    keys: LaptopAlertKeys
    device: SoftAuthenticator
    clock: Clock
    tester: FakeTester
    db: Database
    passkeys: PasskeyApprovals
    sending: list[bool]


def with_keys[T](
    test_db: ScratchDb,
    use: Callable[[World], Awaitable[T]],
    *,
    keyring: Keyring | None = RING,
    from_credential: frozenset[AlertSetting] = frozenset(),
) -> T:
    """The page's alert keys over the real passkeys and vault, the owner's passkey set up."""

    async def body() -> T:
        clock, device, tester, sending = Clock(), SoftAuthenticator(), FakeTester(), [True]
        async with open_db(test_db.app_url) as db:
            passkeys = PasskeyApprovals(
                db, TENANT, RegistryControl(db, TENANT, registry()), SITE, enrol_code=CODE, clock=clock
            )
            await enrol(passkeys, device)
            keys = LaptopAlertKeys(
                cast("LaptopSwitches", Switches(db, passkeys)),
                keyring,
                may_send=lambda: sending[0],
                tester=cast("LiveTester", tester),
                clock=clock,
                from_credential=from_credential,
            )
            return await use(World(keys, device, clock, tester, db, passkeys, sending))

    return run(body())


async def signed_save(world: World, setting: AlertSetting, value: AlertValue) -> AlertVerdict:
    world.clock.now += timedelta(seconds=1)
    options = await world.keys.options(setting, value, principal=OWNER)
    return await world.keys.save(setting, value, world.device.sign(options), principal=OWNER)


async def signed_remove(world: World, setting: AlertSetting) -> AlertVerdict:
    world.clock.now += timedelta(seconds=1)
    options = await world.keys.options(setting, None, principal=OWNER)
    return await world.keys.remove(setting, world.device.sign(options), principal=OWNER)


def audit(test_db: ScratchDb) -> list[tuple[str, str, str]]:
    async def body() -> list[tuple[str, str, str]]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            rows = await conn.fetch(
                "SELECT outcome, reason_code, coalesce(target_ref, '') || details::text AS rest"
                " FROM agentzaaheen.audit_log WHERE tenant_id = $1 AND action = 'settings.alert_key'"
                " ORDER BY seq",
                TENANT,
            )
        finally:
            await conn.close()
        return [(r["outcome"], r["reason_code"], r["rest"]) for r in rows]

    return run(body())


def stored(test_db: ScratchDb) -> list[bytes]:
    async def body() -> list[bytes]:
        conn = await connect_as(test_db.app_url, TENANT, HOME)
        try:
            rows = await conn.fetch("SELECT wrapped_dek, ciphertext FROM agentzaaheen.sealed_secrets")
        finally:
            await conn.close()
        return [bytes(r["wrapped_dek"]) + bytes(r["ciphertext"]) for r in rows]

    return run(body())


def test_the_owner_saves_each_setting_with_a_passkey_and_the_start_opens_them(test_db: ScratchDb) -> None:
    async def use(world: World) -> list[object]:
        before = await world.keys.status()
        unsigned = await world.keys.save(
            AlertSetting.NTFY, AlertValue(SecretStr(TOPIC)), None, principal=OWNER
        )
        done = [
            await signed_save(world, AlertSetting.NTFY, AlertValue(SecretStr(TOPIC))),
            await signed_save(world, AlertSetting.HEALTHCHECKS, AlertValue(SecretStr(PING))),
            await signed_save(world, AlertSetting.CHECKER, AlertValue(SecretStr(KEY), CHECKER)),
        ]
        after = await world.keys.status()
        return [
            before.vault,
            [s.saved for s in before.settings],
            unsigned,
            done,
            [(s.setting, s.saved, s.ends_with, s.changed, s.saved_at is not None) for s in after.settings],
        ]

    assert with_keys(test_db, use) == [
        True,
        [False, False, False],
        AlertVerdict.NEEDS_PASSKEY,
        [AlertVerdict.SAVED] * 3,
        [
            (AlertSetting.NTFY, True, TOPIC[-4:], True, True),
            (AlertSetting.HEALTHCHECKS, True, PING[-4:], True, True),
            (AlertSetting.CHECKER, True, KEY[-4:], True, True),
        ],
    ]
    opened = saved_at_start(SecretStr(test_db.app_url), RING)
    assert {name: value.get_secret_value() for name, value in opened.items()} == {
        NTFY_SLOT: TOPIC,
        PING_SLOT: PING,
        CHECKER_KEY_SLOT: KEY,
        CHECKER_DB_SLOT: CHECKER,
    }
    assert saved_at_start(SecretStr(test_db.app_url), OTHER_RING) == {}  # another vault opens none
    rows = stored(test_db)
    assert len(rows) == 4
    assert not any(secret.encode() in row for row in rows for secret in (TOPIC, PING, KEY))
    lines = audit(test_db)
    assert [(o, r) for o, r, _ in lines] == [("allow", "alerts.saved")] * 3
    assert lines[0][2] == 'credential:alerts:ntfy{"change": "save"}'
    assert not any(secret in str(lines) for secret in (TOPIC, PING, KEY, CHECKER))


def test_a_signature_for_one_value_saves_nothing_else(test_db: ScratchDb) -> None:
    async def use(world: World) -> list[object]:
        world.clock.now += timedelta(seconds=1)
        signed = world.device.sign(
            await world.keys.options(AlertSetting.NTFY, AlertValue(SecretStr(TOPIC)), principal=OWNER)
        )
        other = await world.keys.save(
            AlertSetting.NTFY, AlertValue(SecretStr(OTHER_TOPIC)), signed, principal=OWNER
        )
        removal = await world.keys.remove(AlertSetting.NTFY, signed, principal=OWNER)
        return [other, removal, (await world.keys.status()).settings[0].saved]

    assert with_keys(test_db, use) == [AlertVerdict.PASSKEY_FAILED, AlertVerdict.PASSKEY_FAILED, False]
    assert [(o, r) for o, r, _ in audit(test_db)] == [("deny", "alerts.passkey_failed")] * 2


def test_only_the_owner_changes_or_tests_them_and_nothing_is_signed_for_anyone_else(
    test_db: ScratchDb,
) -> None:
    async def use(world: World) -> list[object]:
        shown: list[object] = []
        for value in (AlertValue(SecretStr(TOPIC)), None):
            try:
                await world.keys.options(AlertSetting.NTFY, value, principal=ADMIN)
            except PasskeyError as exc:
                shown.append(exc.code)
        shown.append(
            await world.keys.save(
                AlertSetting.NTFY, AlertValue(SecretStr(TOPIC)), {"id": "x"}, principal=ADMIN
            )
        )
        shown.append(await world.keys.remove(AlertSetting.NTFY, {"id": "x"}, principal=ADMIN))
        shown.append(await world.keys.test(AlertSetting.NTFY, principal=ADMIN))
        shown.append(world.tester.calls)
        return shown

    assert with_keys(test_db, use) == [
        "alerts.not_allowed",
        "alerts.not_allowed",
        AlertVerdict.NOT_ALLOWED,
        AlertVerdict.NOT_ALLOWED,
        AlertVerdict.NOT_ALLOWED,
        [],
    ]
    assert [(o, r) for o, r, _ in audit(test_db)] == [("deny", "alerts.not_allowed")] * 3


def test_a_bad_value_is_refused_before_any_signature(test_db: ScratchDb) -> None:
    async def use(world: World) -> list[object]:
        shown: list[object] = []
        try:
            await world.keys.options(AlertSetting.CHECKER, AlertValue(SecretStr(KEY), "a/b"), principal=OWNER)
        except PasskeyError as exc:
            shown.append(exc.code)
        shown.append(
            await world.keys.save(AlertSetting.NTFY, AlertValue(SecretStr("short")), None, principal=OWNER)
        )
        return shown

    assert with_keys(test_db, use) == ["alerts.bad_checker_db", AlertVerdict.BAD_TOPIC]
    assert [(o, r) for o, r, _ in audit(test_db)] == [("deny", "alerts.bad_topic")]


def test_without_the_vaults_key_nothing_can_be_saved(test_db: ScratchDb) -> None:
    async def use(world: World) -> list[object]:
        shown: list[object] = [(await world.keys.status()).vault]
        try:
            await world.keys.options(AlertSetting.NTFY, AlertValue(SecretStr(TOPIC)), principal=OWNER)
        except PasskeyError as exc:
            shown.append(exc.code)
        shown.append(
            await world.keys.save(
                AlertSetting.NTFY, AlertValue(SecretStr(TOPIC)), {"id": "x"}, principal=OWNER
            )
        )
        # Removing needs no vault key (it only deletes), so it can still be signed for.
        shown.append(bool(await world.keys.options(AlertSetting.NTFY, None, principal=OWNER)))
        return shown

    assert with_keys(test_db, use, keyring=None) == [False, "alerts.no_vault", AlertVerdict.NO_VAULT, True]


def test_the_owner_removes_one_with_a_passkey(test_db: ScratchDb) -> None:
    async def use(world: World) -> list[object]:
        await signed_save(world, AlertSetting.CHECKER, AlertValue(SecretStr(KEY), CHECKER))
        unsigned = await world.keys.remove(AlertSetting.CHECKER, None, principal=OWNER)
        removed = await signed_remove(world, AlertSetting.CHECKER)
        status = (await world.keys.status()).settings[2]
        again = await signed_remove(world, AlertSetting.CHECKER)
        return [unsigned, removed, (status.saved, status.ends_with, status.changed), again]

    assert with_keys(test_db, use) == [
        AlertVerdict.NEEDS_PASSKEY,
        AlertVerdict.REMOVED,
        (False, None, True),
        AlertVerdict.NOT_SET,
    ]
    assert stored(test_db) == []
    assert [r for _, r, _ in audit(test_db)] == ["alerts.saved", "alerts.removed", "alerts.not_set"]


def test_each_test_uses_the_saved_value_and_the_ntfy_test_waits_for_go_live(test_db: ScratchDb) -> None:
    async def use(world: World) -> list[object]:
        shown: list[object] = [await world.keys.test(AlertSetting.NTFY, principal=OWNER)]
        await signed_save(world, AlertSetting.NTFY, AlertValue(SecretStr(TOPIC)))
        await signed_save(world, AlertSetting.HEALTHCHECKS, AlertValue(SecretStr(PING)))
        await signed_save(world, AlertSetting.CHECKER, AlertValue(SecretStr(KEY), CHECKER))
        world.sending[0] = False  # in standby: nothing is sent, not even a test
        shown.append(await world.keys.test(AlertSetting.NTFY, principal=OWNER))
        world.sending[0] = True
        shown.append(await world.keys.test(AlertSetting.NTFY, principal=OWNER))
        shown.append(await world.keys.test(AlertSetting.HEALTHCHECKS, principal=OWNER))
        shown.append(await world.keys.test(AlertSetting.CHECKER, principal=OWNER))
        world.tester.passes = False
        shown.append(await world.keys.test(AlertSetting.CHECKER, principal=OWNER))
        # A value the rules now refuse (put in the slot by hand) fails without reaching any service.
        await vault_key.alert_slot(world.db, RING, NTFY_SLOT).save(SecretStr("short"))
        shown.append(await world.keys.test(AlertSetting.NTFY, principal=OWNER))
        shown.append(world.tester.calls)
        return shown

    assert with_keys(test_db, use) == [
        AlertVerdict.NOT_SET,
        AlertVerdict.STANDBY,
        AlertVerdict.PASSED,
        AlertVerdict.PASSED,  # the address is checked; a ping would tell Healthchecks a briefing ran
        AlertVerdict.PASSED,
        AlertVerdict.FAILED,
        AlertVerdict.FAILED,
        [("ntfy", TOPIC, None), ("checker", KEY, CHECKER), ("checker", KEY, CHECKER)],
    ]
    tests = [r for o, r, rest in audit(test_db) if '"test"' in rest]
    assert tests == [
        "alerts.not_set",
        "alerts.standby",
        "alerts.test_passed",
        "alerts.test_passed",
        "alerts.test_passed",
        "alerts.test_failed",
        "alerts.test_failed",
    ]


def test_a_value_the_vault_cannot_open_shows_as_saved_with_nothing_of_it(test_db: ScratchDb) -> None:
    async def use(world: World) -> list[object]:
        await signed_save(world, AlertSetting.NTFY, AlertValue(SecretStr(TOPIC)))
        elsewhere = LaptopAlertKeys(  # another copy, with another vault key, whose server credential wins
            cast("LaptopSwitches", Switches(world.db, world.passkeys)),
            OTHER_RING,
            may_send=lambda: True,
            tester=cast("LiveTester", world.tester),
            clock=world.clock,
            from_credential=frozenset({AlertSetting.NTFY}),
        )
        ntfy = (await elsewhere.status()).settings[0]
        return [ntfy.saved, ntfy.ends_with, ntfy.from_credential, ntfy.changed]

    assert with_keys(test_db, use) == [True, None, True, False]
