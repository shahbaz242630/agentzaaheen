"""The alert keys for the dashboard (ADR-047 slice 2): read from the vault at start, changed on the page.

The owner saves the ntfy topic, the Healthchecks briefing ping and the
checker's D1 key and id on Customize, Settings, Alerts
(``core.policy.alert_keys``); they are sealed in the vault, in the install's
own workspace, so every backup carries them and the self-host bundle needs no
secret in ``.env``.

**At start** (:func:`saved_at_start`, then :func:`with_alert_keys`) the dashboard
fills each one the options name into its environment, under the same name a
server credential has (``AGENTZAAHEEN_NTFY_TOPIC``, …), so everything after
that reads them exactly as before. The rule, simplest and safe:

- **A credential wins.** A value already in the environment (our server's
  systemd credential, the laptop's variable) is used, and the saved one is not;
  the page says "a server credential is used instead". So a server that has
  them keeps working unchanged, and the credential can be removed once the
  same value is saved on the page.
- **Else the saved value is used**, said once in the log.
- **Else that part is left off**, said once with what to do: an option naming
  one of these keys never stops the start for want of it.

``checker-db.txt`` in the config folder wins over the checker's saved id the
same way. Values are read only at start, so a change on the page is used from
the next start; the page says so. Standby (ADR-047 slice 1) is untouched: the
uptime watch and the briefing still ask it before anything is sent, and the
ntfy test on the page is refused in standby too.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx
from pydantic import SecretStr

from agentzaaheen.core.broker import SealedSlot
from agentzaaheen.core.net import NetError, PushClient
from agentzaaheen.core.policy import (
    AlertKeysControl,
    AlertKeysStatus,
    AlertSetting,
    AlertValue,
    AlertVerdict,
    Principal,
)
from agentzaaheen.core.policy.alert_keys import (
    ALL_SLOTS,
    CHECKER_DB,
    CHECKER_DB_SLOT,
    CHECKER_KEY_SLOT,
    NTFY_SLOT,
    PING_SLOT,
    open_saved,
)
from agentzaaheen.core.policy.claude_key import KeySlot
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database, DatabaseSettings, StoreError
from agentzaaheen.core.vault import Keyring
from tools import laptop_db, vault_key
from tools.config_folder import BRIEFING_PING, CHECKER_KEY, NTFY_TOPIC
from tools.dashboard_switches import LaptopSwitches
from tools.slo_tool import AvailabilityReader

# Each setting: its slot, the environment name it is filled in under, and the option that names it.
FILLED = (
    (AlertSetting.NTFY, NTFY_SLOT, NTFY_TOPIC, "ntfy_topic_env"),
    (AlertSetting.HEALTHCHECKS, PING_SLOT, BRIEFING_PING, "briefing_ping_env"),
    (AlertSetting.CHECKER, CHECKER_KEY_SLOT, CHECKER_KEY, "checker_db_key_env"),
)
TEST_TITLE = "Agent Zaaheen test"
TEST_MESSAGE = "A test alert from Customize, Settings, Alerts. Nothing is wrong."
TEST_WINDOW = timedelta(hours=1)  # the D1 test reads the last hour's counts once


def alert_slots(db: Database, keyring: Keyring | None) -> dict[str, SealedSlot]:
    """Every alert slot of the install's own workspace, by name."""
    return {name: vault_key.alert_slot(db, keyring, name) for name in ALL_SLOTS}


SlotsOf = Callable[[Database, Keyring | None], Mapping[str, KeySlot]]


def open_at_start(url: SecretStr, keyring: Keyring, slots_of: SlotsOf) -> dict[str, SecretStr]:
    """Every value saved in ``slots_of``'s slots that opens, by slot; raises ``StoreError``.

    Run once at start, before the app's own event loop (the alert keys and the service keys use it).
    """

    async def read() -> dict[str, SecretStr]:
        db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=1))
        try:
            return await open_saved(slots_of(db, keyring))
        finally:
            await db.close()

    return asyncio.run(read())


def saved_at_start(url: SecretStr | None, keyring: Keyring | None) -> dict[str, SecretStr]:
    """At start, before the app runs: the saved alert values, by slot (none without a database or vault)."""
    if url is None or keyring is None:
        return {}
    try:
        return open_at_start(url, keyring, alert_slots)
    except StoreError as exc:
        say(get_logger("agentzaaheen.alerts"), "alert_keys_unreadable", code=exc.code.value)
        return {}


@dataclass(frozen=True)
class AtStart:
    """The options and environment with the alert keys filled in, and which came from a credential."""

    ns: argparse.Namespace
    env: dict[str, str]
    from_credential: frozenset[AlertSetting]


def with_alert_keys(
    ns: argparse.Namespace, env: Mapping[str, str], saved: Mapping[str, SecretStr]
) -> AtStart:
    """Fill each alert key the options name: a credential wins, else the saved one, else left off (said)."""
    ns = argparse.Namespace(**vars(ns))
    env = dict(env)
    log = get_logger("agentzaaheen.alerts")
    if ns.checker_db is None and CHECKER_DB_SLOT in saved:
        ns.checker_db = saved[CHECKER_DB_SLOT].get_secret_value()
    from_credential: set[AlertSetting] = set()
    for setting, slot, name, option in FILLED:
        if getattr(ns, option, None) != name:
            continue  # not asked for (phone switch off, no slo.yaml), or a laptop variable of another name
        if env.get(name, "").strip():
            from_credential.add(setting)
            say(log, "alert_key_in_use", setting=setting.value, source="a credential")
        elif slot in saved:
            env[name] = saved[slot].get_secret_value()
            say(log, "alert_key_in_use", setting=setting.value, source="the vault")
        if not env.get(name, "").strip() or (setting is AlertSetting.CHECKER and not ns.checker_db):
            say(log, "alert_key_missing", setting=setting.value)
            setattr(ns, option, None)
    return AtStart(ns, env, frozenset(from_credential))


class LiveTester:
    """The page's two tests that reach a service: one ntfy message, one read of the checker's counts."""

    def __init__(
        self, clock: Callable[[], datetime], transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._clock = clock
        self._transport = transport

    async def ntfy(self, topic: SecretStr) -> bool:
        """Send one short test message to ``topic``; whether ntfy took it."""
        try:
            async with PushClient(topic, transport=self._transport) as push:
                await push.send(TEST_TITLE, TEST_MESSAGE)
        except NetError:
            return False
        return True

    async def checker(self, key: SecretStr, checker_db: str) -> bool:
        """Read the checker's counts once with ``key``; whether the read worked."""
        match = CHECKER_DB.fullmatch(checker_db)
        if match is None:
            return False
        try:
            reader = AvailabilityReader(
                key,
                account=match["account"],
                database=match["database"],
                clock=self._clock,
                window=TEST_WINDOW,
                transport=self._transport,
            )
        except ValueError:
            return False
        await reader.refresh(force=True)
        return reader.latest is not None


class LaptopAlertKeys:
    """The alert key routes' view of the database (opens it on first use), as the person acting."""

    def __init__(  # noqa: PLR0913  # the database, the vault, standby, the tests, the time, the start's facts
        self,
        switches: LaptopSwitches,
        keyring: Keyring | None,
        *,
        may_send: Callable[[], bool],
        tester: LiveTester,
        clock: Callable[[], datetime],
        from_credential: frozenset[AlertSetting] = frozenset(),
    ) -> None:
        """``may_send`` is standby's (ADR-047): the ntfy test is refused while this copy sends nothing."""
        self._switches = switches
        self._keyring = keyring
        self._may_send = may_send
        self._tester = tester
        self._clock = clock
        self._from_credential = from_credential
        self._control: AlertKeysControl | None = None

    async def _made(self) -> AlertKeysControl:
        if self._control is None:
            db = await self._switches.database()
            self._control = AlertKeysControl(
                db,
                laptop_db.LAPTOP_TENANT,
                vault_key.CLAUDE_WORKSPACE,
                slots=alert_slots(db, self._keyring),
                passkeys=await self._switches.passkey_signer(),
                clock=self._clock,
                tester=self._tester,
                may_send=self._may_send,
                from_credential=self._from_credential,
            )
        return self._control

    async def status(self) -> AlertKeysStatus:
        """Whether the vault is ready, and each setting."""
        return await (await self._made()).status()

    async def options(
        self, setting: AlertSetting, value: AlertValue | None, *, principal: Principal
    ) -> dict[str, Any]:
        """Options for the owner's passkey to sign saving ``value`` (``None``: removing)."""
        return await (await self._made()).options(setting, value, principal=principal)

    async def save(
        self,
        setting: AlertSetting,
        value: AlertValue,
        credential: dict[str, Any] | None,
        *,
        principal: Principal,
    ) -> AlertVerdict:
        """Seal the value once the owner signed it."""
        return await (await self._made()).save(setting, value, credential, principal=principal)

    async def remove(
        self, setting: AlertSetting, credential: dict[str, Any] | None, *, principal: Principal
    ) -> AlertVerdict:
        """Remove the value once the owner signed it."""
        return await (await self._made()).remove(setting, credential, principal=principal)

    async def test(self, setting: AlertSetting, *, principal: Principal) -> AlertVerdict:
        """Try the saved value once."""
        return await (await self._made()).test(setting, principal=principal)
