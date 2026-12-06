"""The tenant's own settings on this laptop (white label A3).

Split from ``tools.dashboard`` so it stays wiring only. :class:`LaptopSettings`
is the settings routes' view of the laptop database (changing them needs the
same Windows Hello passkey as every other change), and :func:`schedule_source`
gives the morning job the zone, times and meeting day saved there, read fresh
at each check. A zone given at start (``--briefing-zone``) still wins.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from zoneinfo import ZoneInfo

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.policy import SavedSettings, SettingsVerdict, TenantSettings
from agentzaaheen.core.scheduler import Schedule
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


def schedule_source(switches: LaptopSwitches, zone: str | None) -> Callable[[], Awaitable[Schedule]]:
    """The morning job's schedule from the saved settings; ``zone`` (from the command line) wins."""
    override = None if zone is None else ZoneInfo(zone)

    async def now() -> Schedule:
        return await switches.schedule(override)

    return now
