"""The alert keys at the dashboard's start, and the page's tests (ADR-047 slice 2), with no database.

- A credential in the environment wins over a value saved on the page; else the saved one is filled in
  under the same name; else the option is left off and said, so the start never stops for want of one.
- ``checker-db.txt`` (``--checker-db``) wins over the checker's saved id.
- The ntfy test sends one fixed message; the D1 test reads once; neither says why it failed.

Saving, opening and the passkey on a real database: ``tests/integration/test_alert_keys.py``.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.policy import AlertSetting, AlertValue, AlertVerdict
from agentzaaheen.core.policy.alert_keys import (
    CHECKER_DB_SLOT,
    CHECKER_KEY_SLOT,
    NTFY_SLOT,
    PING_SLOT,
    alert_problem,
    purpose,
)
from agentzaaheen.plugins.connectors.availability import d1_answer
from tools.dashboard_alert_keys import LiveTester, saved_at_start, with_alert_keys

NOW = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
TOPIC = "made-up-topic-" + "t" * 10  # built here, never a real topic
OTHER_TOPIC = "other-topic-" + "o" * 10
PING = "https://hc-ping.com/" + "0" * 8 + "-0000-4000-8000-" + "0" * 12
KEY = "cf" + "k" * 38  # built here, never a real key
CHECKER = "a" * 32 + "/12345678-90ab-cdef-1234-567890abcdef"
NTFY_ENV = "AGENTZAAHEEN_NTFY_TOPIC"
PING_ENV = "AGENTZAAHEEN_BRIEFING_PING_URL"
D1_ENV = "CLOUDFLARE_D1_READ_TOKEN_AGENTZAAHEEN"
TENANT = UUID("00000000-0000-4000-8000-0000000000a7")


def options(*, send: bool = True, slo: bool = True, checker_db: str | None = None) -> argparse.Namespace:
    """The options our server or the bundle hands the dashboard (``tools.config_folder``)."""
    return argparse.Namespace(
        ntfy_topic_env=NTFY_ENV if send else None,
        briefing_ping_env=PING_ENV if send else None,
        checker_db_key_env=D1_ENV if slo else None,
        checker_db=checker_db,
    )


ALL_SAVED = {
    NTFY_SLOT: SecretStr(TOPIC),
    PING_SLOT: SecretStr(PING),
    CHECKER_KEY_SLOT: SecretStr(KEY),
    CHECKER_DB_SLOT: SecretStr(CHECKER),
}


def test_the_saved_values_are_filled_in_under_the_credentials_names(
    capsys: pytest.CaptureFixture[str],
) -> None:
    given = options()
    start = with_alert_keys(given, {}, ALL_SAVED)
    assert start.env == {NTFY_ENV: TOPIC, PING_ENV: PING, D1_ENV: KEY}
    assert (start.ns.ntfy_topic_env, start.ns.briefing_ping_env, start.ns.checker_db_key_env) == (
        NTFY_ENV,
        PING_ENV,
        D1_ENV,
    )
    assert start.ns.checker_db == CHECKER
    assert start.from_credential == frozenset()
    assert given.checker_db is None  # the options handed in are left as they were
    said = capsys.readouterr().err
    assert said.count("alert_key_in_use") == 3
    assert "the vault" in said
    assert TOPIC not in said
    assert KEY not in said


def test_a_credential_wins_and_the_page_is_told(capsys: pytest.CaptureFixture[str]) -> None:
    env = {NTFY_ENV: OTHER_TOPIC, D1_ENV: "cred-" + "c" * 30}
    start = with_alert_keys(options(checker_db="b" * 32 + "/x"), env, ALL_SAVED)
    assert start.env[NTFY_ENV] == OTHER_TOPIC
    assert start.env[PING_ENV] == PING  # the one without a credential still comes from the vault
    assert start.env[D1_ENV] == env[D1_ENV]
    assert start.ns.checker_db == "b" * 32 + "/x"  # checker-db.txt wins over the saved id
    assert start.from_credential == {AlertSetting.NTFY, AlertSetting.CHECKER}
    assert "a credential" in capsys.readouterr().err


def test_one_found_nowhere_is_left_off_and_said(capsys: pytest.CaptureFixture[str]) -> None:
    start = with_alert_keys(options(), {NTFY_ENV: "  "}, {CHECKER_KEY_SLOT: SecretStr(KEY)})
    assert (start.ns.ntfy_topic_env, start.ns.briefing_ping_env, start.ns.checker_db_key_env) == (None,) * 3
    said = capsys.readouterr().err
    assert said.count("alert_key_missing") == 3  # the checker's key alone, with no id, is not enough
    assert "Customize, Settings, Alerts" in said


def test_options_not_asked_for_are_left_alone() -> None:
    laptop = argparse.Namespace(
        ntfy_topic_env="MY_TOPIC", briefing_ping_env=None, checker_db_key_env=None, checker_db=None
    )
    start = with_alert_keys(laptop, {}, ALL_SAVED)
    assert start.ns.ntfy_topic_env == "MY_TOPIC"  # a laptop's own variable: refused later as before
    assert start.env == {}
    off = with_alert_keys(options(send=False, slo=False), {}, ALL_SAVED)
    assert off.env == {}
    assert off.ns.checker_db == CHECKER  # harmless without the key's option: nothing reads it


def test_without_a_database_or_a_vault_nothing_is_read() -> None:
    assert saved_at_start(None, None) == {}
    assert saved_at_start(SecretStr("postgresql://nowhere/x"), None) == {}


def test_each_value_is_checked_by_its_own_rule() -> None:
    good = {
        AlertSetting.NTFY: AlertValue(SecretStr(TOPIC)),
        AlertSetting.HEALTHCHECKS: AlertValue(SecretStr(PING)),
        AlertSetting.CHECKER: AlertValue(SecretStr(KEY), CHECKER),
    }
    assert [alert_problem(s, v) for s, v in good.items()] == [None, None, None]
    bad = [
        (AlertSetting.NTFY, AlertValue(SecretStr("short")), AlertVerdict.BAD_TOPIC),
        (AlertSetting.NTFY, AlertValue(SecretStr("has space" + "x" * 10)), AlertVerdict.BAD_TOPIC),
        (AlertSetting.HEALTHCHECKS, AlertValue(SecretStr("http://hc-ping.com/x")), AlertVerdict.BAD_PING),
        (
            AlertSetting.HEALTHCHECKS,
            AlertValue(SecretStr("https://example.com/" + PING[-36:])),
            AlertVerdict.BAD_PING,
        ),
        (AlertSetting.CHECKER, AlertValue(SecretStr(KEY)), AlertVerdict.BAD_CHECKER_DB),
        (AlertSetting.CHECKER, AlertValue(SecretStr(KEY), "a/b"), AlertVerdict.BAD_CHECKER_DB),
        (AlertSetting.CHECKER, AlertValue(SecretStr("short"), CHECKER), AlertVerdict.BAD_KEY),
        (AlertSetting.CHECKER, AlertValue(SecretStr("k" * 300), CHECKER), AlertVerdict.BAD_KEY),
        (
            AlertSetting.CHECKER,
            AlertValue(SecretStr("with space " + "k" * 20), CHECKER),
            AlertVerdict.BAD_KEY,
        ),
    ]
    assert [alert_problem(s, v) for s, v, _ in bad] == [verdict for _, _, verdict in bad]


def test_a_signature_names_the_setting_and_exactly_the_value_or_the_removal() -> None:
    made = {
        purpose(TENANT, AlertSetting.NTFY, AlertValue(SecretStr(TOPIC))),
        purpose(TENANT, AlertSetting.NTFY, AlertValue(SecretStr(OTHER_TOPIC))),
        purpose(TENANT, AlertSetting.NTFY, None),
        purpose(TENANT, AlertSetting.HEALTHCHECKS, None),
        purpose(TENANT, AlertSetting.CHECKER, AlertValue(SecretStr(KEY), CHECKER)),
        purpose(TENANT, AlertSetting.CHECKER, AlertValue(SecretStr(KEY), "b" * 32 + CHECKER[32:])),
    }
    assert len(made) == 6
    assert all(p.startswith(f"step:alerts:{TENANT}:") for p in made)
    assert not any(TOPIC in p or KEY in p for p in made)


class Answers:
    def __init__(self, *answers: httpx.Response) -> None:
        self.answers = list(answers)
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        return self.answers.pop(0)


def live(answers: Answers) -> LiveTester:
    return LiveTester(lambda: NOW, httpx.MockTransport(answers))


def test_the_ntfy_test_sends_one_fixed_message_and_says_only_whether_it_went() -> None:
    went = Answers(httpx.Response(200))
    assert asyncio.run(live(went).ntfy(SecretStr(TOPIC))) is True
    (sent,) = went.seen
    assert sent.url.path == f"/{TOPIC}"
    assert b"Nothing is wrong" in sent.content
    assert asyncio.run(live(Answers(httpx.Response(403))).ntfy(SecretStr(TOPIC))) is False
    assert asyncio.run(live(Answers()).ntfy(SecretStr("short"))) is False  # refused before sending


def test_the_checker_test_reads_once_and_says_only_whether_it_worked() -> None:
    read = Answers(httpx.Response(200, json=d1_answer([])))
    assert asyncio.run(live(read).checker(SecretStr(KEY), CHECKER)) is True
    assert len(read.seen) == 1
    assert asyncio.run(live(Answers(httpx.Response(403))).checker(SecretStr(KEY), CHECKER)) is False
    assert asyncio.run(live(Answers()).checker(SecretStr(KEY), "a/b")) is False
    dashes = "a" * 32 + "/" + "-" * 36  # the right shape, but not a database id Cloudflare makes
    assert asyncio.run(live(Answers()).checker(SecretStr(KEY), dashes)) is False
