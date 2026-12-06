"""The tenant's own settings on a real database (white label A3, migration 0034).

- No row means today's defaults, read by the page and by the morning job alike.
- A change saves only after Windows Hello signed exactly those values, once;
  every save and refusal is audited.
- The row sits behind the tenant wall: another tenant never sees it, a query
  that names no tenant is refused, and nobody can write another tenant's row.
- The database keeps its own rules too (whole minutes, gathering first, short
  names, no deleting), whatever the code above it says.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import asdict, replace
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import asyncpg
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.policy import (
    DEFAULT_SETTINGS,
    PasskeyApprovals,
    RegistryControl,
    SavedSettings,
    SettingsVerdict,
    TenantSettings,
    TenantSettingsControl,
)
from agentzaaheen.core.scheduler import Schedule, read_schedule
from agentzaaheen.core.store import SettingsRow, StoreError, TenantSettingsRows
from tests.fixtures.principals import ADMIN, OWNER
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_dashboard_switches import OURS, laptop_url, start, ui
from tests.integration.test_passkey_approvals import CODE, SITE, Clock, enrol, registry
from tools import laptop_db

__all__ = ["laptop_url", "ui"]  # pytest fixtures shared with the switches tests

TENANT = UUID("00000000-0000-4000-8000-0000000000f1")
OTHER_TENANT = UUID("00000000-0000-4000-8000-0000000000f2")
AT = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
WANTED = TenantSettings(
    time_zone="Europe/London",
    briefing_gather_time="06:00",
    briefing_send_time="08:30",
    weekly_meeting_day="friday",
    owner_display_name="Founder",
    product_name="Acme Ops",
)


@pytest.fixture(autouse=True)
def _tenants(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT))
    run(add_workspaces(test_db.app_url, OTHER_TENANT))


def row(**over: object) -> SettingsRow:
    values: dict[str, object] = {
        "time_zone": "Europe/London",
        "briefing_gather_time": time(6, 0),
        "briefing_send_time": time(8, 30),
        "weekly_meeting_day": "friday",
        "owner_display_name": "Founder",
        "product_name": "Acme Ops",
        "changed_by": "user:chairman",
        "changed_at": AT,
    }
    return SettingsRow(**{**values, **over})  # type: ignore[arg-type]


def settings[T](
    test_db: ScratchDb, use: Callable[[TenantSettingsControl, SoftAuthenticator, Clock], Awaitable[T]]
) -> T:
    """The settings control over the real passkey, with the passkey already set up."""

    async def body() -> T:
        clock, device = Clock(), SoftAuthenticator()
        async with open_db(test_db.app_url) as db:
            passkeys = PasskeyApprovals(
                db, TENANT, RegistryControl(db, TENANT, registry()), SITE, enrol_code=CODE, clock=clock
            )
            await enrol(passkeys, device)
            return await use(TenantSettingsControl(db, TENANT, passkeys=passkeys, clock=clock), device, clock)

    return run(body())


def audit(test_db: ScratchDb) -> list[tuple[str, str, str]]:
    async def body() -> list[tuple[str, str, str]]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            rows = await conn.fetch(
                "SELECT action, outcome, reason_code FROM agentzaaheen.audit_log"
                " WHERE tenant_id = $1 AND action = 'settings.save' ORDER BY seq",
                TENANT,
            )
        finally:
            await conn.close()
        return [(r["action"], r["outcome"], r["reason_code"]) for r in rows]

    return run(body())


def test_no_row_means_todays_defaults_for_the_page_and_the_morning_job(test_db: ScratchDb) -> None:
    async def body() -> tuple[object, Schedule]:
        async with open_db(test_db.app_url) as db:
            scope = db.scoped(TENANT)
            return await TenantSettingsRows(scope).get(), await read_schedule(scope)

    assert run(body()) == (None, Schedule())

    async def read(control: TenantSettingsControl, _d: SoftAuthenticator, _c: Clock) -> SavedSettings:
        return await control.read()

    saved = settings(test_db, read)
    assert (saved.settings, saved.changed_at) == (DEFAULT_SETTINGS, None)


def test_a_signed_change_is_saved_and_the_morning_job_follows_it(test_db: ScratchDb) -> None:
    async def use(control: TenantSettingsControl, device: SoftAuthenticator, clock: Clock) -> list[object]:
        unsigned = await control.save(WANTED, None, principal=OWNER)
        clock.now += timedelta(seconds=1)
        done = await control.save(WANTED, device.sign(await control.options(WANTED)), principal=OWNER)
        saved = await control.read()
        return [unsigned, done, saved.settings, saved.changed_at is not None]

    assert settings(test_db, use) == [SettingsVerdict.NEEDS_PASSKEY, SettingsVerdict.SAVED, WANTED, True]
    assert audit(test_db) == [("settings.save", "allow", "settings.saved")]

    async def schedule() -> Schedule:
        async with open_db(test_db.app_url) as db:
            return await read_schedule(db.scoped(TENANT))

    assert run(schedule()) == Schedule(
        zone=ZoneInfo("Europe/London"), gather_at=time(6, 0), brief_at=time(8, 30), meeting_day=4
    )


def test_a_signature_for_some_values_cannot_save_others_and_works_once(test_db: ScratchDb) -> None:
    async def use(control: TenantSettingsControl, device: SoftAuthenticator, clock: Clock) -> list[object]:
        clock.now += timedelta(seconds=1)
        signed = device.sign(await control.options(WANTED))
        swapped = await control.save(replace(WANTED, product_name="Someone Else"), signed, principal=OWNER)
        after_swap = (await control.read()).changed_at
        meant = await control.save(WANTED, signed, principal=OWNER)
        again = await control.save(WANTED, signed, principal=OWNER)
        return [swapped, after_swap, meant, again]

    assert settings(test_db, use) == [
        SettingsVerdict.PASSKEY_FAILED,
        None,
        SettingsVerdict.SAVED,
        SettingsVerdict.PASSKEY_FAILED,
    ]
    assert [line[2] for line in audit(test_db)] == [
        "settings.passkey_failed",
        "settings.saved",
        "settings.passkey_failed",
    ]


def test_bad_values_are_refused_and_audited_before_any_signature(test_db: ScratchDb) -> None:
    async def use(control: TenantSettingsControl, _d: SoftAuthenticator, _c: Clock) -> list[object]:
        return [
            await control.save(replace(WANTED, time_zone="Mars/Olympus"), None, principal=OWNER),
            await control.save(replace(WANTED, briefing_send_time="25:00"), None, principal=OWNER),
            await control.save(replace(WANTED, briefing_gather_time="09:00"), None, principal=OWNER),
            (await control.read()).changed_at,
        ]

    assert settings(test_db, use) == [
        SettingsVerdict.BAD_ZONE,
        SettingsVerdict.BAD_TIME,
        SettingsVerdict.BAD_ORDER,
        None,
    ]
    assert [line[1] for line in audit(test_db)] == ["deny", "deny", "deny"]


def test_another_tenant_never_sees_the_row_and_a_query_naming_none_is_refused(test_db: ScratchDb) -> None:
    async def body() -> tuple[object, object, int]:
        async with open_db(test_db.app_url) as db:
            await TenantSettingsRows(db.scoped(TENANT)).put(row(), step_up_at=AT)
            mine = await TenantSettingsRows(db.scoped(TENANT)).get()
            theirs = await TenantSettingsRows(db.scoped(OTHER_TENANT)).get()
        conn = await connect_as(test_db.app_url, OTHER_TENANT)
        try:  # no WHERE clause: the wall alone decides what is seen
            seen = int(await conn.fetchval("SELECT count(*) FROM agentzaaheen.tenant_settings"))
        finally:
            await conn.close()
        return mine, theirs, seen

    mine, theirs, seen = run(body())
    assert mine == row()
    assert (theirs, seen) == (None, 0)

    async def unnamed() -> None:
        conn = await asyncpg.connect(test_db.app_url)
        try:
            await conn.fetchval("SELECT count(*) FROM agentzaaheen.tenant_settings")
        finally:
            await conn.close()

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        run(unnamed())


def test_a_row_cannot_be_written_for_another_tenant(test_db: ScratchDb) -> None:
    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            await conn.execute(
                "INSERT INTO agentzaaheen.tenant_settings (tenant_id, changed_by, changed_at, step_up_at)"
                " VALUES ($1, 'user:chairman', $2, $2)",
                OTHER_TENANT,
                AT,
            )
        finally:
            await conn.close()

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        run(body())


def test_the_columns_default_to_todays_values(test_db: ScratchDb) -> None:
    async def body() -> SettingsRow | None:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            await conn.execute(
                "INSERT INTO agentzaaheen.tenant_settings (tenant_id, changed_by, changed_at, step_up_at)"
                " VALUES ($1, 'user:chairman', $2, $2)",
                TENANT,
                AT,
            )
        finally:
            await conn.close()
        async with open_db(test_db.app_url) as db:
            return await TenantSettingsRows(db.scoped(TENANT)).get()

    assert run(body()) == row(
        time_zone="Asia/Dubai",
        briefing_gather_time=time(5, 0),
        briefing_send_time=time(7, 0),
        weekly_meeting_day="monday",
        owner_display_name="Chairman",
        product_name="Agent Zaaheen",
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"briefing_gather_time": time(9, 0)},  # gathering after sending
        {"briefing_send_time": time(7, 0, 30)},  # not a whole minute
        {"weekly_meeting_day": "funday"},
        {"owner_display_name": ""},
        {"owner_display_name": " Padded"},
        {"product_name": "p" * 41},
        {"product_name": "Line\nbreak"},
        {"time_zone": "../etc/passwd"},
        {"changed_by": "agent:someone"},
    ],
)
def test_the_database_keeps_its_own_rules(test_db: ScratchDb, bad: dict[str, object]) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await TenantSettingsRows(db.scoped(TENANT)).put(row(**bad), step_up_at=AT)

    with pytest.raises(StoreError):
        run(body())


def test_the_app_may_change_the_row_but_never_delete_it(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await TenantSettingsRows(db.scoped(TENANT)).put(row(), step_up_at=AT)
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            await conn.execute("DELETE FROM agentzaaheen.tenant_settings")
        finally:
            await conn.close()

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        run(body())


def test_the_dashboard_shows_the_defaults_and_asks_windows_hello_to_change_them(
    ui: Path, laptop_url: SecretStr
) -> None:
    early = datetime(2026, 10, 25, 0, 0, tzinfo=UTC)
    with TestClient(start(ui, laptop_url, clock=lambda: early), base_url="http://127.0.0.1") as client:
        assert client.get("/api/settings").json() == {
            **asdict(DEFAULT_SETTINGS),
            "switches": True,
            "changed_at": None,
        }
        unsigned = client.post("/api/settings", json=asdict(WANTED), headers=OURS)
        assert (unsigned.status_code, unsigned.json()) == (409, {"detail": "settings.needs_passkey"})
        bad = client.post("/api/settings", json={**asdict(WANTED), "time_zone": "Mars/Olympus"}, headers=OURS)
        assert (bad.status_code, bad.json()) == (409, {"detail": "settings.bad_zone"})
        foreign = client.post("/api/settings", json=asdict(WANTED))
        assert foreign.status_code == 403

    async def saved() -> object:
        async with open_db(laptop_url.get_secret_value()) as db:
            return await TenantSettingsRows(db.scoped(laptop_db.LAPTOP_TENANT)).get()

    assert run(saved()) is None  # nothing was saved without Windows Hello


def test_only_the_owner_changes_the_tenants_settings(test_db: ScratchDb) -> None:
    async def use(control: TenantSettingsControl, _d: SoftAuthenticator, _c: Clock) -> SettingsVerdict:
        return await control.save(WANTED, None, principal=ADMIN)

    assert settings(test_db, use) is SettingsVerdict.NOT_ALLOWED  # the owner's alone (ADR-042)
    assert ("settings.save", "deny", "settings.not_allowed") in audit(test_db)
