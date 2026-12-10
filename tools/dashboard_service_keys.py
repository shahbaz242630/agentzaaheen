"""The service keys for the dashboard (ADR-047 slice 5b-1): read from the vault at start, changed on the page.

The owner saves the Exa and Tavily web search keys, the Healthchecks read key
and the Grafana traces token on Customize, Settings, Service keys
(``core.policy.service_keys``); they are sealed in the vault, in the install's
own workspace, so every backup carries them and the self-host bundle needs no
secret in ``.env``. It is the alert keys' start (``tools.dashboard_alert_keys``)
for these four, with the same rule:

- **A credential wins.** A value already in the environment (our server's
  systemd credential, the laptop's variable) is used, and the saved one is not;
  the page says "a server credential is used instead".
- **Else the saved value is used**, said once in the log.
- **Else that part is off**, said once with what to do (web search falls back
  to the next search, Monitoring shows Healthchecks as not connected, no traces
  are sent). It never stops the start.

Only an option naming the very credential name our server and the bundle use
(``tools.config_folder``) is filled; a laptop variable of another name is left
as it was. The traces token needs ``otel.txt``'s address and stack id too, so
without the token all three tracing options are left off together.

Values are read only at start, so a change on the page is used from the next
start; the page says so. The Healthchecks key's Test lists the checks once
(read-only, free); Exa, Tavily and the traces token have no test (a search
costs money; a test span would write into the trace store).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from pydantic import SecretStr

from agentzaaheen.core.broker import SealedSlot
from agentzaaheen.core.policy import (
    Principal,
    ServiceKeysControl,
    ServiceKeysStatus,
    ServiceSetting,
    ServiceVerdict,
)
from agentzaaheen.core.policy.service_keys import (
    ALL_SLOTS,
    EXA_SLOT,
    HEALTHCHECKS_SLOT,
    TAVILY_SLOT,
    TRACES_SLOT,
)
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database, StoreError
from agentzaaheen.core.vault import Keyring
from tools import laptop_db, vault_key
from tools.config_folder import EXA_KEY, HEALTHCHECKS_KEY, OTEL_TOKEN, TAVILY_KEY
from tools.dashboard_alert_keys import open_at_start
from tools.dashboard_healthchecks import HealthchecksReader
from tools.dashboard_switches import LaptopSwitches

# Each key: its slot, the environment name it is filled in under, and the option that names it.
FILLED = (
    (ServiceSetting.EXA, EXA_SLOT, EXA_KEY, "exa_key_env"),
    (ServiceSetting.TAVILY, TAVILY_SLOT, TAVILY_KEY, "tavily_key_env"),
    (ServiceSetting.HEALTHCHECKS, HEALTHCHECKS_SLOT, HEALTHCHECKS_KEY, "healthchecks_key_env"),
    (ServiceSetting.TRACES, TRACES_SLOT, OTEL_TOKEN, "otel_token_env"),
)
# Tracing is all three options or none: without the token the address and the stack id go too.
TRACING_OPTIONS = ("otel_token_env", "otel_endpoint", "otel_user")


def service_slots(db: Database, keyring: Keyring | None) -> dict[str, SealedSlot]:
    """Every service key slot of the install's own workspace, by name."""
    return {name: vault_key.service_slot(db, keyring, name) for name in ALL_SLOTS}


def saved_services_at_start(url: SecretStr | None, keyring: Keyring | None) -> dict[str, SecretStr]:
    """At start, before the app runs: the saved service keys, by slot (none without a database or vault)."""
    if url is None or keyring is None:
        return {}
    try:
        return open_at_start(url, keyring, service_slots)
    except StoreError as exc:
        say(get_logger("agentzaaheen.services"), "service_keys_unreadable", code=exc.code.value)
        return {}


@dataclass(frozen=True)
class ServicesAtStart:
    """The options and environment with the service keys filled in, and which came from a credential."""

    ns: argparse.Namespace
    env: dict[str, str]
    from_credential: frozenset[ServiceSetting]


def with_service_keys(
    ns: argparse.Namespace, env: Mapping[str, str], saved: Mapping[str, SecretStr]
) -> ServicesAtStart:
    """Fill each service key the options name: a credential wins, else the saved one, else off (said)."""
    ns = argparse.Namespace(**vars(ns))
    env = dict(env)
    log = get_logger("agentzaaheen.services")
    from_credential: set[ServiceSetting] = set()
    for setting, slot, name, option in FILLED:
        if getattr(ns, option, None) != name:
            continue  # not asked for (no otel.txt), or a laptop variable of another name
        if env.get(name, "").strip():
            from_credential.add(setting)
            say(log, "service_key_in_use", setting=setting.value, source="a credential")
        elif slot in saved:
            env[name] = saved[slot].get_secret_value()
            say(log, "service_key_in_use", setting=setting.value, source="the vault")
        else:
            say(log, "service_key_missing", setting=setting.value)
            for off in TRACING_OPTIONS if setting is ServiceSetting.TRACES else (option,):
                setattr(ns, off, None)
    return ServicesAtStart(ns, env, frozenset(from_credential))


class LiveServiceTester:
    """The page's one test that reaches a service: one read-only list of the Healthchecks checks."""

    def __init__(
        self, clock: Callable[[], datetime], transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._clock = clock
        self._transport = transport

    async def healthchecks(self, key: SecretStr) -> bool:
        """List the checks once with the read-only ``key``; whether the read worked (never why)."""
        reader = HealthchecksReader(key, clock=self._clock, transport=self._transport)
        await reader.refresh()
        return reader.latest is not None


class LaptopServiceKeys:
    """The service key routes' view of the database (opens it on first use), as the person acting."""

    def __init__(
        self,
        switches: LaptopSwitches,
        keyring: Keyring | None,
        *,
        tester: LiveServiceTester,
        clock: Callable[[], datetime],
        from_credential: frozenset[ServiceSetting] = frozenset(),
    ) -> None:
        self._switches = switches
        self._keyring = keyring
        self._tester = tester
        self._clock = clock
        self._from_credential = from_credential
        self._control: ServiceKeysControl | None = None

    async def _made(self) -> ServiceKeysControl:
        if self._control is None:
            db = await self._switches.database()
            self._control = ServiceKeysControl(
                db,
                laptop_db.LAPTOP_TENANT,
                vault_key.CLAUDE_WORKSPACE,
                slots=service_slots(db, self._keyring),
                passkeys=await self._switches.passkey_signer(),
                clock=self._clock,
                tester=self._tester,
                from_credential=self._from_credential,
            )
        return self._control

    async def status(self) -> ServiceKeysStatus:
        """Whether the vault is ready, and each key."""
        return await (await self._made()).status()

    async def options(
        self, setting: ServiceSetting, value: SecretStr | None, *, principal: Principal
    ) -> dict[str, Any]:
        """Options for the owner's passkey to sign saving ``value`` (``None``: removing)."""
        return await (await self._made()).options(setting, value, principal=principal)

    async def save(
        self,
        setting: ServiceSetting,
        value: SecretStr,
        credential: dict[str, Any] | None,
        *,
        principal: Principal,
    ) -> ServiceVerdict:
        """Seal the key once the owner signed it."""
        return await (await self._made()).save(setting, value, credential, principal=principal)

    async def remove(
        self, setting: ServiceSetting, credential: dict[str, Any] | None, *, principal: Principal
    ) -> ServiceVerdict:
        """Remove the key once the owner signed it."""
        return await (await self._made()).remove(setting, credential, principal=principal)

    async def test(self, setting: ServiceSetting, *, principal: Principal) -> ServiceVerdict:
        """Try the saved key once."""
        return await (await self._made()).test(setting, principal=principal)
