"""The tenant's own settings on this laptop (white label A3).

Split from ``tools.dashboard`` so it stays wiring only. :class:`LaptopSettings`
is the settings routes' view of the laptop database (changing them needs the
same Windows Hello passkey as every other change), and :func:`schedule_source`
gives the morning job the zone, times and meeting day saved there, read fresh
at each check. A zone given at start (``--briefing-zone``) still wins.
:class:`LaptopSiteAddress` is the owner's site address (ADR-042 §8): read at
start and on each save into the :class:`~agentzaaheen.core.auth.Sites` the web
door answers, so a new address works at once.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from zoneinfo import ZoneInfo

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.auth import SiteAddressError, Sites
from agentzaaheen.core.policy import (
    Principal,
    SavedSettings,
    SavedSite,
    SettingsVerdict,
    SiteAddressControl,
    SiteVerdict,
    TenantSettings,
)
from agentzaaheen.core.scheduler import Schedule
from agentzaaheen.core.sdk import get_logger, say
from tools.dashboard_switches import LaptopSwitches


class LaptopSettings:
    """The settings routes' view of the laptop database (opens it on first use)."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def read(self) -> SavedSettings:
        """The settings in use now (the defaults until the first save)."""
        return await (await self._switches.settings_control()).read()

    async def options(self, wanted: TenantSettings) -> dict[str, Any]:
        """Options for Windows Hello to sign changing to exactly ``wanted``."""
        return await (await self._switches.settings_control()).options(wanted)

    async def save(self, wanted: TenantSettings, credential: dict[str, Any] | None) -> SettingsVerdict:
        """Save once this exact change is signed."""
        return await (await self._switches.settings_control()).save(wanted, credential, principal=acting())


class LaptopSiteAddress:
    """The site address routes' view of the database (ADR-042 §8); a save is answered at once by ``sites``."""

    def __init__(self, switches: LaptopSwitches, sites: Sites) -> None:
        self._switches = switches
        self._sites = sites

    async def _control(self) -> SiteAddressControl:
        return await self._switches.site_address_control(self._sites.set_remote)

    async def load(self) -> None:
        """At start: answer the saved site address, if any (one the rules now refuse is left out, said)."""
        saved = await (await self._control()).read()
        if saved.address is None:
            return
        log = get_logger("agentzaaheen.settings")
        try:
            self._sites.set_remote(saved.address)
        except SiteAddressError as exc:
            say(log, "site_address_unusable", code=exc.code)
            return
        say(log, "site_address_in_use", host=saved.address)

    async def read(self) -> SavedSite:
        """The site address in use now."""
        return await (await self._control()).read()

    async def options(self, address: str | None, *, principal: Principal) -> dict[str, Any]:
        """Options for the owner's passkey to sign exactly this address."""
        return await (await self._control()).options(address, principal=principal)

    async def save(
        self, address: str | None, credential: dict[str, Any] | None, *, principal: Principal
    ) -> SiteVerdict:
        """Save once the owner signed this exact address."""
        return await (await self._control()).save(address, credential, principal=principal)


def schedule_source(switches: LaptopSwitches, zone: str | None) -> Callable[[], Awaitable[Schedule]]:
    """The morning job's schedule from the saved settings; ``zone`` (from the command line) wins."""
    override = None if zone is None else ZoneInfo(zone)

    async def now() -> Schedule:
        return await switches.schedule(override)

    return now
