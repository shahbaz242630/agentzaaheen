"""The laptop's settings wiring: the routes reach the settings control, the morning job the schedule (A3).

The real database is behind both in ``tests/integration/test_tenant_settings.py``;
here only that each call goes where it should, and that a zone given at start
reaches the schedule.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import time
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest

from agentzaaheen.core.api.registry import PasskeyStatus
from agentzaaheen.core.auth import Site, Sites
from agentzaaheen.core.policy import (
    DEFAULT_SETTINGS,
    Principal,
    SavedSettings,
    SavedSite,
    SettingsVerdict,
    SiteVerdict,
    TenantSettings,
)
from agentzaaheen.core.scheduler import Schedule
from tests.fixtures.principals import OWNER, acting_as
from tests.unit.test_log_door_lines import lines
from tools.dashboard_settings import LaptopSettings, LaptopSiteAddress, schedule_source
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


# ---- the owner's site address (ADR-042 §8)

LOCAL = Site(origin="http://localhost:8765")
SITE = "https://team.example.com"


class FakeSiteControl:
    """Stands in for ``SiteAddressControl``: keeps what it is told, and tells the wiring like it does."""

    def __init__(
        self, on_change: Callable[[str | None], Awaitable[object] | None], saved: str | None
    ) -> None:
        self.on_change = on_change
        self.saved = saved
        self.calls: list[tuple[str, object]] = []

    async def read(self) -> SavedSite:
        self.calls.append(("read", None))
        return SavedSite(self.saved, None)

    async def options(self, address: str | None, *, principal: Principal) -> dict[str, Any]:
        self.calls.append(("options", address))
        return {"challenge": "site"}

    async def save(
        self, address: str | None, credential: dict[str, Any] | None, *, principal: Principal
    ) -> SiteVerdict:
        self.calls.append(("save", address))
        self.saved = address
        told = self.on_change(address)
        if told is not None:
            await told
        return SiteVerdict.SAVED


class FakeSiteSwitches:
    def __init__(self, *, enrolled: bool = True, saved: str | None = None) -> None:
        self.enrolled = enrolled
        self.saved = saved
        self.control: FakeSiteControl | None = None

    async def passkey(self) -> PasskeyStatus:
        return PasskeyStatus(enrolled=self.enrolled, enrolment_open=False)

    async def site_address_control(
        self, on_change: Callable[[str | None], Awaitable[object] | None]
    ) -> FakeSiteControl:
        if self.control is None:
            self.control = FakeSiteControl(on_change, self.saved)
        return self.control


class EndedAt:
    """The sign-in gate's ``end_at``: which hosts' sessions were ended."""

    def __init__(self) -> None:
        self.hosts: list[str] = []

    async def __call__(self, rp_id: str) -> int:
        self.hosts.append(rp_id)
        return 2


def site_address(switches: FakeSiteSwitches, sites: Sites, ended: EndedAt | None = None) -> LaptopSiteAddress:
    return LaptopSiteAddress(cast(LaptopSwitches, switches), sites, end_sessions_at=ended)


def test_at_start_the_saved_site_address_is_answered(capsys: pytest.CaptureFixture[str]) -> None:
    sites = Sites(LOCAL)
    asyncio.run(site_address(FakeSiteSwitches(saved=SITE), sites).load())
    assert sites.remote is not None
    assert sites.remote.origin == SITE
    assert sites.for_host("team.example.com") is sites.remote
    assert lines(capsys, "site_address_in_use")
    assert not lines(capsys, "first_passkey_not_set_up")


def test_at_start_with_none_saved_only_localhost_is_answered() -> None:
    sites = Sites(LOCAL)
    asyncio.run(site_address(FakeSiteSwitches(), sites).load())
    assert sites.remote is None


def test_a_saved_address_todays_rules_refuse_is_left_out_and_said(capsys: pytest.CaptureFixture[str]) -> None:
    sites = Sites(LOCAL)
    asyncio.run(site_address(FakeSiteSwitches(saved="https://team"), sites).load())  # one label: not a name
    assert sites.remote is None
    assert [line["code"] for line in lines(capsys, "site_address_unusable")] == ["site.bad_host"]


def test_with_no_passkey_yet_the_start_warns_to_set_one_up_here_first(
    capsys: pytest.CaptureFixture[str],
) -> None:
    asyncio.run(site_address(FakeSiteSwitches(enrolled=False), Sites(LOCAL)).load())
    captured = capsys.readouterr()
    assert "no passkey is set up yet" in captured.out
    assert "before putting any tunnel or reverse proxy in front" in captured.out
    assert '"event": "first_passkey_not_set_up"' in captured.err


def test_the_routes_reach_the_site_address_control() -> None:
    switches = FakeSiteSwitches()
    wiring = site_address(switches, Sites(LOCAL))

    async def body() -> list[object]:
        return [
            (await wiring.read()).address,
            await wiring.options(SITE, principal=OWNER),
            await wiring.save(SITE, {"id": "cred"}, principal=OWNER),
        ]

    assert asyncio.run(body()) == [None, {"challenge": "site"}, SiteVerdict.SAVED]
    assert switches.control is not None
    assert switches.control.calls == [("read", None), ("options", SITE), ("save", SITE)]


def test_a_saved_address_is_answered_at_once_and_moving_or_removing_it_ends_its_sessions(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sites, ended = Sites(LOCAL), EndedAt()
    wiring = site_address(FakeSiteSwitches(), sites, ended)

    async def body() -> None:
        await wiring.save(SITE, {"id": "c"}, principal=OWNER)  # first set: no old sessions to end
        await wiring.save("https://Team.Example.com/", {"id": "c"}, principal=OWNER)  # the same host again
        await wiring.save("https://ops.example.org", {"id": "c"}, principal=OWNER)  # moved
        await wiring.save(None, {"id": "c"}, principal=OWNER)  # removed

    asyncio.run(body())
    assert ended.hosts == ["team.example.com", "ops.example.org"]
    assert sites.remote is None
    assert [line["count"] for line in lines(capsys, "site_sessions_ended")] == [2, 2]


def test_without_a_sign_in_gate_moving_the_address_still_answers_the_new_one() -> None:
    sites = Sites(LOCAL)
    wiring = site_address(FakeSiteSwitches(), sites)

    async def body() -> None:
        await wiring.save(SITE, {"id": "c"}, principal=OWNER)
        await wiring.save("https://ops.example.org", {"id": "c"}, principal=OWNER)

    asyncio.run(body())
    assert sites.remote is not None
    assert sites.remote.rp_id == "ops.example.org"
