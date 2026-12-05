"""The tenant's settings: the rules each value must keep, and the defaults (white label A3).

A zone must be one this computer knows; times are ``HH:MM`` 24-hour with
gathering before sending; the meeting day is a weekday; names are short and
hold no control or text-reversing characters. The defaults are exactly
today's behaviour. A signature's purpose names the exact values.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, time
from uuid import UUID

import pytest

from agentzaaheen.core.policy import DEFAULT_SETTINGS, SettingsVerdict, TenantSettings, settings_problem
from agentzaaheen.core.policy.tenant_settings import cleaned, known_zones, purpose, settings_of
from agentzaaheen.core.store import SettingsRow

TENANT = UUID("00000000-0000-4000-8000-000000000001")
GOOD = TenantSettings(
    time_zone="Europe/London",
    briefing_gather_time="06:00",
    briefing_send_time="08:30",
    weekly_meeting_day="friday",
    owner_display_name="Founder",
    product_name="Acme Ops",
)
FULLWIDTH = "".join(chr(0xFF10 + int(ch)) if ch.isdigit() else ch for ch in "07:00")  # other digits


def test_the_defaults_are_todays_behaviour() -> None:
    today = TenantSettings(
        time_zone="Asia/Dubai",
        briefing_gather_time="05:00",
        briefing_send_time="07:00",
        weekly_meeting_day="monday",
        owner_display_name="Chairman",
        product_name="Agent Zaaheen",
    )
    assert today == DEFAULT_SETTINGS
    assert settings_problem(DEFAULT_SETTINGS) is None
    assert settings_of(None) == DEFAULT_SETTINGS


def test_good_settings_pass() -> None:
    assert settings_problem(GOOD) is None
    assert "Asia/Dubai" in known_zones()


@pytest.mark.parametrize("zone", ["Mars/Olympus", "", "asia/dubai", "Asia/Dubai/", "../etc/passwd", "A" * 65])
def test_a_zone_this_computer_does_not_know_is_refused(zone: str) -> None:
    assert settings_problem(replace(GOOD, time_zone=zone)) is SettingsVerdict.BAD_ZONE


@pytest.mark.parametrize("bad", ["7:00", "07:0", "24:00", "07:60", "07:00:00", "7am", "", FULLWIDTH])
def test_a_time_that_is_not_hh_mm_is_refused(bad: str) -> None:
    assert settings_problem(replace(GOOD, briefing_send_time=bad)) is SettingsVerdict.BAD_TIME
    assert settings_problem(replace(GOOD, briefing_gather_time=bad)) is SettingsVerdict.BAD_TIME


@pytest.mark.parametrize(("gather", "send"), [("08:30", "08:30"), ("09:00", "08:30"), ("23:59", "00:00")])
def test_the_summaries_must_be_gathered_before_the_briefing_goes(gather: str, send: str) -> None:
    wanted = replace(GOOD, briefing_gather_time=gather, briefing_send_time=send)
    assert settings_problem(wanted) is SettingsVerdict.BAD_ORDER


@pytest.mark.parametrize("day", ["Funday", "mon", "0", ""])
def test_the_meeting_day_is_a_weekday(day: str) -> None:
    assert settings_problem(replace(GOOD, weekly_meeting_day=day)) is SettingsVerdict.BAD_DAY


@pytest.mark.parametrize(
    "name",
    ["", "x" * 61, "Boss\nman", "Boss\x00", chr(0x202E) + "Boss", "Boss" + chr(0x2066)],
)
def test_an_empty_long_or_hidden_owner_name_is_refused(name: str) -> None:
    assert settings_problem(replace(GOOD, owner_display_name=name)) is SettingsVerdict.BAD_NAME


def test_the_product_name_has_its_own_shorter_limit() -> None:
    assert settings_problem(replace(GOOD, product_name="p" * 40)) is None
    assert settings_problem(replace(GOOD, product_name="p" * 41)) is SettingsVerdict.BAD_NAME
    assert settings_problem(replace(GOOD, owner_display_name="شاهباز")) is None  # any language


def test_spaces_at_the_ends_are_trimmed_and_the_day_lowercased_before_checking() -> None:
    messy = replace(
        GOOD, time_zone=" Europe/London ", owner_display_name="  Founder ", weekly_meeting_day="Friday"
    )
    assert cleaned(messy) == GOOD


def test_a_signature_purpose_names_the_exact_values() -> None:
    first = purpose(TENANT, GOOD)
    assert first.startswith(f"step:settings:{TENANT}:")
    assert first == purpose(TENANT, replace(GOOD))
    assert first != purpose(TENANT, replace(GOOD, product_name="Acme Ops 2"))
    assert first != purpose(TENANT, replace(GOOD, briefing_send_time="08:31"))
    assert first != purpose(UUID("00000000-0000-4000-8000-000000000002"), GOOD)


def test_a_saved_row_reads_back_as_hh_mm() -> None:
    saved = SettingsRow(
        time_zone="Europe/London",
        briefing_gather_time=time(6, 0),
        briefing_send_time=time(8, 30),
        weekly_meeting_day="friday",
        owner_display_name="Founder",
        product_name="Acme Ops",
        changed_by="user:chairman",
        changed_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert settings_of(saved) == GOOD
