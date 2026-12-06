"""The laptop's settings wiring: the routes reach the settings control, the morning job the schedule (A3).

The real database is behind both in ``tests/integration/test_tenant_settings.py``;
here only that each call goes where it should, and that a zone given at start
reaches the schedule.
"""

from __future__ import annotations

import asyncio
from datetime import time
from typing import Any, cast
from zoneinfo import ZoneInfo

from agentzaaheen.core.policy import (
    DEFAULT_SETTINGS,
    Principal,
    SavedSettings,
    SettingsVerdict,
    TenantSettings,
)
from agentzaaheen.core.scheduler import Schedule
from tests.fixtures.principals import OWNER, acting_as
from tools.dashboard_settings import LaptopSettings, schedule_source
from tools.dashboard_switches import LaptopSwitches


class FakeControl:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    async def read(self) -> SavedSettings:
        self.calls.append(("read", None))
        return SavedSettings(DEFAULT_SETTINGS, None)

    async def options(self, wanted: TenantSettings) -> dict[str, Any]:
        self.calls.append(("options", wanted))
        return {"challenge": "c"}

    async def save(
        self, wanted: TenantSettings, credential: dict[str, Any] | None, *, principal: Principal
    ) -> SettingsVerdict:
        self.calls.append(("save", credential))
        return SettingsVerdict.SAVED


class FakeSwitches:
    def __init__(self) -> None:
        self.control = FakeControl()
        self.zones: list[ZoneInfo | None] = []

    async def settings_control(self) -> FakeControl:
        return self.control

    async def schedule(self, zone: ZoneInfo | None = None) -> Schedule:
        self.zones.append(zone)
        return Schedule(zone=zone or ZoneInfo("Europe/London"), gather_at=time(6), brief_at=time(8))


def test_the_routes_reach_the_settings_control() -> None:
    fake = FakeSwitches()
    settings = LaptopSettings(cast(LaptopSwitches, fake))

    async def body() -> list[object]:
        return [
            (await settings.read()).settings,
            await settings.options(DEFAULT_SETTINGS),
            await acting_as(OWNER, settings.save(DEFAULT_SETTINGS, {"id": "cred"})),
        ]

    assert asyncio.run(body()) == [DEFAULT_SETTINGS, {"challenge": "c"}, SettingsVerdict.SAVED]
    assert [name for name, _ in fake.control.calls] == ["read", "options", "save"]


def test_the_morning_job_reads_the_saved_schedule_and_a_start_up_zone_wins() -> None:
    fake = FakeSwitches()

    async def read(zone: str | None) -> Schedule:
        return await schedule_source(cast(LaptopSwitches, fake), zone)()

    saved = asyncio.run(read(None))
    assert saved == Schedule(zone=ZoneInfo("Europe/London"), gather_at=time(6), brief_at=time(8))
    assert asyncio.run(read("Asia/Dubai")).zone == ZoneInfo("Asia/Dubai")
    assert fake.zones == [None, ZoneInfo("Asia/Dubai")]
