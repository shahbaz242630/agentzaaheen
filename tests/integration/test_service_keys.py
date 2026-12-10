"""The service keys sealed in the vault from the page, and the server's one-time import (ADR-047 slice 5b-1).

On a real database:

- Saving and removing are the owner's alone, each signed with their own passkey for exactly that key (or
  that removal); admins are refused before anything is signed, bad keys before any signature.
- The database keeps only ciphertext; the page sees at most the last four characters; the audit log
  (``settings.service_key``) never holds a key. At the dashboard's start every saved key is opened.
- Only the Healthchecks key has a test (one read-only list); the others answer ``services.no_test``.
- ``import_server_keys`` (``tools.import_connector_keys --service-keys``) seals the seven credential-only
  keys into exactly the page's slots, one audit entry each as ``system:server-import``; a second run, or a
  key already saved on the page, changes nothing; a value the page's rule refuses is never sealed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.broker import KeySealer
from agentzaaheen.core.policy import (
    PasskeyApprovals,
    RegistryControl,
    ServiceSetting,
    ServiceVerdict,
)
from agentzaaheen.core.policy.service_key_import import ImportedKey, ImportVerdict, import_server_keys
from agentzaaheen.core.policy.service_keys import EXA_SLOT, HEALTHCHECKS_SLOT, TAVILY_SLOT, TRACES_SLOT
from agentzaaheen.core.store import Database
from agentzaaheen.core.vault import Keyring, MasterKey
from tests.fixtures.principals import ADMIN, OWNER
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_passkey_approvals import CODE, SITE, Clock, enrol, registry
from tools import vault_key
from tools.dashboard_alert_keys import saved_at_start
from tools.dashboard_service_keys import LaptopServiceKeys, LiveServiceTester, saved_services_at_start
from tools.dashboard_switches import LaptopSwitches
from tools.import_connector_keys import service_keys_wanted
from tools.laptop_db import LAPTOP_TENANT

TENANT = LAPTOP_TENANT
HOME = vault_key.CLAUDE_WORKSPACE
RING = Keyring([MasterKey.generate("test-1")], current_id="test-1")
OTHER_RING = Keyring([MasterKey.generate("test-2")], current_id="test-2")
EXA = "made-up-exa-" + "e" * 20  # each built here, never a real key
OTHER_EXA = "other-exa-" + "o" * 20
TAVILY = "made-up-tvly-" + "t" * 20
HC = "made-up-hc-" + "h" * 21
TRACES = "made-up-glc-" + "g" * 40
TOPIC = "made-up-topic-" + "t" * 10
PING = "https://hc-ping.com/" + "0" * 8 + "-0000-4000-8000-" + "0" * 12
D1 = "cf" + "k" * 38
CHECKER = "a" * 32 + "/12345678-90ab-cdef-1234-567890abcdef"
CREDS = {
    "AGENTZAAHEEN_NTFY_TOPIC": TOPIC,
    "AGENTZAAHEEN_BRIEFING_PING_URL": PING,
    "CLOUDFLARE_D1_READ_TOKEN_AGENTZAAHEEN": D1,
    "EXA_API_KEY_AGENTZAAHEEN": EXA,
    "TAVILY_API_KEY_AGENTZAAHEEN": TAVILY,
    "HEALTHCHECKS_READ_KEY_AGENTZAAHEEN": HC,
    "GRAFANA_WRITE_TOKEN_AGENTZAAHEEN": TRACES,
}
NOW = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, HOME))


@dataclass
class FakeTester:
    """Answers the Healthchecks test as told and remembers the key it was handed (never a real service)."""

    passes: bool = True
    calls: list[str] = field(default_factory=list)

    async def healthchecks(self, key: SecretStr) -> bool:
        self.calls.append(key.get_secret_value())
        return self.passes


class Switches:
    """What ``LaptopServiceKeys`` asks the laptop's switches for: the database and the passkeys."""

    def __init__(self, db: Database, passkeys: PasskeyApprovals) -> None:
        self._db = db
        self._passkeys = passkeys

    async def database(self) -> Database:
        return self._db

    async def passkey_signer(self) -> PasskeyApprovals:
        return self._passkeys


@dataclass
class World:
    keys: LaptopServiceKeys
    device: SoftAuthenticator
    clock: Clock
    tester: FakeTester
    db: Database
    passkeys: PasskeyApprovals


def with_keys[T](
    test_db: ScratchDb,
    use: Callable[[World], Awaitable[T]],
    *,
    keyring: Keyring | None = RING,
    from_credential: frozenset[ServiceSetting] = frozenset(),
) -> T:
    """The page's service keys over the real passkeys and vault, the owner's passkey set up."""

    async def body() -> T:
        clock, device, tester = Clock(), SoftAuthenticator(), FakeTester()
        async with open_db(test_db.app_url) as db:
            passkeys = PasskeyApprovals(
                db, TENANT, RegistryControl(db, TENANT, registry()), SITE, enrol_code=CODE, clock=clock
            )
            await enrol(passkeys, device)
            keys = LaptopServiceKeys(
                cast("LaptopSwitches", Switches(db, passkeys)),
                keyring,
                tester=cast("LiveServiceTester", tester),
                clock=clock,
                from_credential=from_credential,
            )
            return await use(World(keys, device, clock, tester, db, passkeys))

    return run(body())


async def signed_save(world: World, setting: ServiceSetting, value: str) -> ServiceVerdict:
    world.clock.now += timedelta(seconds=1)
    options = await world.keys.options(setting, SecretStr(value), principal=OWNER)
    return await world.keys.save(setting, SecretStr(value), world.device.sign(options), principal=OWNER)


async def signed_remove(world: World, setting: ServiceSetting) -> ServiceVerdict:
    world.clock.now += timedelta(seconds=1)
    options = await world.keys.options(setting, None, principal=OWNER)
    return await world.keys.remove(setting, world.device.sign(options), principal=OWNER)


def audit(test_db: ScratchDb, action: str = "settings.service_key") -> list[tuple[str, str, str, str]]:
    async def body() -> list[tuple[str, str, str, str]]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            rows = await conn.fetch(
                "SELECT actor, outcome, reason_code, coalesce(target_ref, '') || details::text AS rest"
                " FROM agentzaaheen.audit_log WHERE tenant_id = $1 AND action = $2 ORDER BY seq",
                TENANT,
                action,
            )
        finally:
            await conn.close()
        return [(r["actor"], r["outcome"], r["reason_code"], r["rest"]) for r in rows]

    return run(body())


def stored(test_db: ScratchDb) -> list[tuple[str, str, bytes]]:
    async def body() -> list[tuple[str, str, bytes]]:
        conn = await connect_as(test_db.app_url, TENANT, HOME)
        try:
            rows = await conn.fetch(
                "SELECT connector, name, wrapped_dek, ciphertext FROM agentzaaheen.sealed_secrets"
                " ORDER BY connector, name"
            )
        finally:
            await conn.close()
        return [(r["connector"], r["name"], bytes(r["wrapped_dek"]) + bytes(r["ciphertext"])) for r in rows]

    return run(body())


def test_the_owner_saves_each_key_with_a_passkey_and_the_start_opens_them(test_db: ScratchDb) -> None:
    async def use(world: World) -> list[object]:
        before = await world.keys.status()
        unsigned = await world.keys.save(ServiceSetting.EXA, SecretStr(EXA), None, principal=OWNER)
        done = [
            await signed_save(world, ServiceSetting.EXA, EXA),
            await signed_save(world, ServiceSetting.TAVILY, TAVILY),
            await signed_save(world, ServiceSetting.HEALTHCHECKS, HC),
            await signed_save(world, ServiceSetting.TRACES, TRACES),
        ]
        after = await world.keys.status()
        return [
            before.vault,
            [s.saved for s in before.settings],
            unsigned,
            done,
            [(s.setting, s.saved, s.ends_with, s.changed, s.saved_at is not None) for s in after.settings],
            [s.setting for s in after.settings if s.testable],
        ]

    assert with_keys(test_db, use) == [
        True,
        [False] * 4,
        ServiceVerdict.NEEDS_PASSKEY,
        [ServiceVerdict.SAVED] * 4,
        [
            (ServiceSetting.EXA, True, EXA[-4:], True, True),
            (ServiceSetting.TAVILY, True, TAVILY[-4:], True, True),
            (ServiceSetting.HEALTHCHECKS, True, HC[-4:], True, True),
            (ServiceSetting.TRACES, True, TRACES[-4:], True, True),
        ],
        [ServiceSetting.HEALTHCHECKS],
    ]
    opened = saved_services_at_start(SecretStr(test_db.app_url), RING)
    assert {name: value.get_secret_value() for name, value in opened.items()} == {
        EXA_SLOT: EXA,
        TAVILY_SLOT: TAVILY,
        HEALTHCHECKS_SLOT: HC,
        TRACES_SLOT: TRACES,
    }
    assert saved_services_at_start(SecretStr(test_db.app_url), OTHER_RING) == {}  # another vault opens none
    rows = stored(test_db)
    assert len(rows) == 4
    assert {connector for connector, _, _ in rows} == {"services"}
    assert not any(secret.encode() in row for _, _, row in rows for secret in (EXA, TAVILY, HC, TRACES))
    lines = audit(test_db)
    assert [(o, r) for _, o, r, _ in lines] == [("allow", "services.saved")] * 4
    assert lines[0][3] == 'credential:services:exa{"change": "save"}'
    assert not any(secret in str(lines) for secret in (EXA, TAVILY, HC, TRACES))


def test_a_signature_for_one_key_saves_nothing_else(test_db: ScratchDb) -> None:
    async def use(world: World) -> list[object]:
        world.clock.now += timedelta(seconds=1)
        signed = world.device.sign(
            await world.keys.options(ServiceSetting.EXA, SecretStr(EXA), principal=OWNER)
        )
        other = await world.keys.save(ServiceSetting.EXA, SecretStr(OTHER_EXA), signed, principal=OWNER)
        removal = await world.keys.remove(ServiceSetting.EXA, signed, principal=OWNER)
        return [other, removal, (await world.keys.status()).settings[0].saved]

    assert with_keys(test_db, use) == [ServiceVerdict.PASSKEY_FAILED, ServiceVerdict.PASSKEY_FAILED, False]
    assert [(o, r) for _, o, r, _ in audit(test_db)] == [("deny", "services.passkey_failed")] * 2


def test_only_the_owner_changes_or_tests_them_and_a_bad_key_is_refused_first(test_db: ScratchDb) -> None:
    async def use(world: World) -> list[object]:
        shown: list[object] = []
        for value in (SecretStr(EXA), None, SecretStr("short")):
            principal = OWNER if value is not None and len(value.get_secret_value()) < 10 else ADMIN
            try:
                await world.keys.options(ServiceSetting.EXA, value, principal=principal)
            except PasskeyError as exc:
                shown.append(exc.code)
        shown.append(await world.keys.save(ServiceSetting.EXA, SecretStr(EXA), {"id": "x"}, principal=ADMIN))
        shown.append(await world.keys.remove(ServiceSetting.EXA, {"id": "x"}, principal=ADMIN))
        shown.append(await world.keys.test(ServiceSetting.HEALTHCHECKS, principal=ADMIN))
        shown.append(await world.keys.save(ServiceSetting.EXA, SecretStr("short"), None, principal=OWNER))
        shown.append(world.tester.calls)
        return shown

    assert with_keys(test_db, use) == [
        "services.not_allowed",
        "services.not_allowed",
        "services.bad_key",
        ServiceVerdict.NOT_ALLOWED,
        ServiceVerdict.NOT_ALLOWED,
        ServiceVerdict.NOT_ALLOWED,
        ServiceVerdict.BAD_KEY,
        [],
    ]
    assert [r for _, _, r, _ in audit(test_db)] == ["services.not_allowed"] * 3 + ["services.bad_key"]


def test_without_the_vaults_key_nothing_can_be_saved(test_db: ScratchDb) -> None:
    async def use(world: World) -> list[object]:
        shown: list[object] = [(await world.keys.status()).vault]
        try:
            await world.keys.options(ServiceSetting.EXA, SecretStr(EXA), principal=OWNER)
        except PasskeyError as exc:
            shown.append(exc.code)
        shown.append(await world.keys.save(ServiceSetting.EXA, SecretStr(EXA), {"id": "x"}, principal=OWNER))
        # Removing needs no vault key (it only deletes), so it can still be signed for.
        shown.append(bool(await world.keys.options(ServiceSetting.EXA, None, principal=OWNER)))
        return shown

    assert with_keys(test_db, use, keyring=None) == [
        False,
        "services.no_vault",
        ServiceVerdict.NO_VAULT,
        True,
    ]


def test_the_owner_removes_one_with_a_passkey(test_db: ScratchDb) -> None:
    async def use(world: World) -> list[object]:
        await signed_save(world, ServiceSetting.TRACES, TRACES)
        unsigned = await world.keys.remove(ServiceSetting.TRACES, None, principal=OWNER)
        removed = await signed_remove(world, ServiceSetting.TRACES)
        status = (await world.keys.status()).settings[3]
        again = await signed_remove(world, ServiceSetting.TRACES)
        return [unsigned, removed, (status.saved, status.ends_with, status.changed), again]

    assert with_keys(test_db, use) == [
        ServiceVerdict.NEEDS_PASSKEY,
        ServiceVerdict.REMOVED,
        (False, None, True),
        ServiceVerdict.NOT_SET,
    ]
    assert stored(test_db) == []
    assert [r for _, _, r, _ in audit(test_db)] == ["services.saved", "services.removed", "services.not_set"]


def test_only_the_healthchecks_key_is_tested_and_with_the_saved_key(test_db: ScratchDb) -> None:
    async def use(world: World) -> list[object]:
        shown: list[object] = [await world.keys.test(ServiceSetting.HEALTHCHECKS, principal=OWNER)]
        await signed_save(world, ServiceSetting.HEALTHCHECKS, HC)
        await signed_save(world, ServiceSetting.EXA, EXA)
        shown.append(await world.keys.test(ServiceSetting.EXA, principal=OWNER))  # a search costs money
        shown.append(await world.keys.test(ServiceSetting.HEALTHCHECKS, principal=OWNER))
        world.tester.passes = False
        shown.append(await world.keys.test(ServiceSetting.HEALTHCHECKS, principal=OWNER))
        # A key the rule now refuses (put in the slot by hand) fails without reaching the service.
        await vault_key.service_slot(world.db, RING, HEALTHCHECKS_SLOT).save(SecretStr("short"))
        shown.append(await world.keys.test(ServiceSetting.HEALTHCHECKS, principal=OWNER))
        shown.append(world.tester.calls)
        return shown

    assert with_keys(test_db, use) == [
        ServiceVerdict.NOT_SET,
        ServiceVerdict.NO_TEST,
        ServiceVerdict.PASSED,
        ServiceVerdict.FAILED,
        ServiceVerdict.FAILED,
        [HC, HC],
    ]


def test_a_key_the_vault_cannot_open_shows_as_saved_with_nothing_of_it(test_db: ScratchDb) -> None:
    async def use(world: World) -> list[object]:
        await signed_save(world, ServiceSetting.EXA, EXA)
        elsewhere = LaptopServiceKeys(  # another copy, with another vault key, whose server credential wins
            cast("LaptopSwitches", Switches(world.db, world.passkeys)),
            OTHER_RING,
            tester=cast("LiveServiceTester", world.tester),
            clock=world.clock,
            from_credential=frozenset({ServiceSetting.EXA}),
        )
        exa = (await elsewhere.status()).settings[0]
        return [exa.saved, exa.ends_with, exa.from_credential, exa.changed]

    assert with_keys(test_db, use) == [True, None, True, False]


# ---------------------------------------------------------------- the server's one-time import


def importing(test_db: ScratchDb, creds: dict[str, str], config: Path) -> list[ImportedKey]:
    wanted, _notes = service_keys_wanted(creds, config)

    async def body() -> list[ImportedKey]:
        async with open_db(test_db.app_url) as db:
            return await import_server_keys(db, TENANT, HOME, wanted, sealer=KeySealer(RING), now=NOW)

    return run(body())


def test_the_import_seals_all_seven_into_the_pages_slots_once(test_db: ScratchDb, tmp_path: Path) -> None:
    (tmp_path / "checker-db.txt").write_text(CHECKER, encoding="utf-8")
    first = importing(test_db, CREDS, tmp_path)
    assert [(k.label, k.verdict) for k in first] == [
        ("alerts:ntfy", ImportVerdict.IMPORTED),
        ("alerts:healthchecks", ImportVerdict.IMPORTED),
        ("alerts:checker", ImportVerdict.IMPORTED),
        ("services:exa", ImportVerdict.IMPORTED),
        ("services:tavily", ImportVerdict.IMPORTED),
        ("services:healthchecks", ImportVerdict.IMPORTED),
        ("services:traces", ImportVerdict.IMPORTED),
    ]
    # The page's own start opens each one from exactly the slot the page uses.
    alerts = saved_at_start(SecretStr(test_db.app_url), RING)
    services = saved_services_at_start(SecretStr(test_db.app_url), RING)
    assert {k: v.get_secret_value() for k, v in alerts.items()} == {
        "ntfy_topic": TOPIC,
        "briefing_ping": PING,
        "checker_key": D1,
        "checker_db": CHECKER,
    }
    assert {k: v.get_secret_value() for k, v in services.items()} == {
        EXA_SLOT: EXA,
        TAVILY_SLOT: TAVILY,
        HEALTHCHECKS_SLOT: HC,
        TRACES_SLOT: TRACES,
    }
    rows = stored(test_db)
    assert len(rows) == 8
    assert not any(secret.encode() in row for _, _, row in rows for secret in CREDS.values())
    entries = audit(test_db, "settings.alert_key") + audit(test_db, "settings.service_key")
    assert len(entries) == 7  # one per key: the checker's key and id are one entry
    assert {(actor, outcome, reason) for actor, outcome, reason, _ in entries} == {
        ("system:server-import", "info", "settings.from_server_credential")
    }
    assert entries[2][3] == (
        'credential:alerts:checker{"change": "import", "source": "CLOUDFLARE_D1_READ_TOKEN_AGENTZAAHEEN'
        ' + checker-db.txt"}'
    )
    assert not any(secret in str(entries) for secret in (*CREDS.values(), CHECKER))
    # A second run changes nothing and says so.
    again = importing(test_db, CREDS, tmp_path)
    assert {k.verdict for k in again} == {ImportVerdict.ALREADY}
    assert len(audit(test_db, "settings.alert_key") + audit(test_db, "settings.service_key")) == 7


def test_a_key_saved_on_the_page_is_kept_and_a_refused_value_is_never_sealed(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def save_on_page(world: World) -> ServiceVerdict:
        return await signed_save(world, ServiceSetting.EXA, OTHER_EXA)

    assert with_keys(test_db, save_on_page) is ServiceVerdict.SAVED
    creds = {
        "EXA_API_KEY_AGENTZAAHEEN": EXA,
        "AGENTZAAHEEN_NTFY_TOPIC": "short",
        "TAVILY_API_KEY_AGENTZAAHEEN": TAVILY,
    }
    done = importing(test_db, creds, tmp_path)
    assert [(k.label, k.verdict, k.problem) for k in done] == [
        ("alerts:ntfy", ImportVerdict.BAD_VALUE, "alerts.bad_topic"),
        ("services:exa", ImportVerdict.ALREADY, None),
        ("services:tavily", ImportVerdict.IMPORTED, None),
    ]
    services = saved_services_at_start(SecretStr(test_db.app_url), RING)
    assert services[EXA_SLOT].get_secret_value() == OTHER_EXA  # the owner's value is never replaced
    assert services[TAVILY_SLOT].get_secret_value() == TAVILY
    assert saved_at_start(SecretStr(test_db.app_url), RING) == {}
    only_bad = importing(test_db, {"AGENTZAAHEEN_NTFY_TOPIC": "short"}, tmp_path)
    assert [(k.label, k.verdict) for k in only_bad] == [("alerts:ntfy", ImportVerdict.BAD_VALUE)]
    imported = [line for line in audit(test_db) if line[0] == "system:server-import"]
    assert [line[3] for line in imported] == [
        'credential:services:tavily{"change": "import", "source": "TAVILY_API_KEY_AGENTZAAHEEN"}'
    ]
