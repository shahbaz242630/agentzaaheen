"""The service keys at the dashboard's start, and the page's one test (ADR-047 slice 5b-1), with no database.

- A credential in the environment wins over a key saved on the page; else the saved one is filled in under
  the same name; else the option is left off and said, so the start never stops for want of one.
- Without the traces token, the trace store's address and stack id are left off with it (all or none).
- The Healthchecks test lists the checks once with the saved read key and says only whether it worked.

Saving, opening and the passkey on a real database: ``tests/integration/test_service_keys.py``.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.policy import ServiceSetting, ServiceVerdict
from agentzaaheen.core.policy.service_keys import (
    EXA_SLOT,
    HEALTHCHECKS_SLOT,
    TAVILY_SLOT,
    TRACES_SLOT,
    purpose,
    service_problem,
)
from tools import dashboard
from tools.dashboard_service_keys import LiveServiceTester, saved_services_at_start, with_service_keys

NOW = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
EXA = "made-up-exa-" + "e" * 20  # built here, never a real key
TAVILY = "made-up-tvly-" + "t" * 20
HC = "made-up-hc-" + "h" * 21
TRACES = "made-up-glc-" + "g" * 40
EXA_ENV = "EXA_API_KEY_AGENTZAAHEEN"
TAVILY_ENV = "TAVILY_API_KEY_AGENTZAAHEEN"
HC_ENV = "HEALTHCHECKS_READ_KEY_AGENTZAAHEEN"
TRACES_ENV = "GRAFANA_WRITE_TOKEN_AGENTZAAHEEN"
ENDPOINT = "https://otlp.example.com/otlp"  # made up here
TENANT = UUID("00000000-0000-4000-8000-0000000000a8")
ALL_SAVED = {
    EXA_SLOT: SecretStr(EXA),
    TAVILY_SLOT: SecretStr(TAVILY),
    HEALTHCHECKS_SLOT: SecretStr(HC),
    TRACES_SLOT: SecretStr(TRACES),
}


def options(*, otel: bool = True) -> argparse.Namespace:
    """The options our server or the bundle hands the dashboard (``tools.config_folder``)."""
    return argparse.Namespace(
        exa_key_env=EXA_ENV,
        tavily_key_env=TAVILY_ENV,
        healthchecks_key_env=HC_ENV,
        otel_token_env=TRACES_ENV if otel else None,
        otel_endpoint=ENDPOINT if otel else None,
        otel_user="123" if otel else None,
    )


def test_the_saved_keys_are_filled_in_under_the_credentials_names(capsys: pytest.CaptureFixture[str]) -> None:
    given = options()
    start = with_service_keys(given, {"OTHER": "x"}, ALL_SAVED)
    assert start.env == {"OTHER": "x", EXA_ENV: EXA, TAVILY_ENV: TAVILY, HC_ENV: HC, TRACES_ENV: TRACES}
    assert (start.ns.otel_token_env, start.ns.otel_endpoint) == (TRACES_ENV, ENDPOINT)
    assert start.from_credential == frozenset()
    said = capsys.readouterr().err
    assert said.count("service_key_in_use") == 4
    assert "the vault" in said
    assert not any(secret in said for secret in (EXA, TAVILY, HC, TRACES))


def test_a_credential_wins_and_the_page_is_told(capsys: pytest.CaptureFixture[str]) -> None:
    env = {EXA_ENV: "cred-" + "c" * 20, TRACES_ENV: "cred-" + "g" * 30}
    start = with_service_keys(options(), env, ALL_SAVED)
    assert start.env[EXA_ENV] == env[EXA_ENV]
    assert start.env[TRACES_ENV] == env[TRACES_ENV]
    assert start.env[TAVILY_ENV] == TAVILY  # the one without a credential still comes from the vault
    assert start.from_credential == {ServiceSetting.EXA, ServiceSetting.TRACES}
    assert "a credential" in capsys.readouterr().err


def test_one_found_nowhere_is_left_off_and_said_and_tracing_goes_whole(
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = with_service_keys(options(), {EXA_ENV: "  "}, {TAVILY_SLOT: SecretStr(TAVILY)})
    assert (start.ns.exa_key_env, start.ns.tavily_key_env, start.ns.healthchecks_key_env) == (
        None,
        TAVILY_ENV,
        None,
    )
    assert (start.ns.otel_token_env, start.ns.otel_endpoint, start.ns.otel_user) == (None, None, None)
    said = capsys.readouterr().err
    assert said.count("service_key_missing") == 3
    assert "Customize, Settings, Service keys" in said


def test_options_not_asked_for_are_left_alone() -> None:
    laptop = argparse.Namespace(
        exa_key_env="MY_EXA", tavily_key_env=None, healthchecks_key_env=None, otel_token_env=None
    )
    start = with_service_keys(laptop, {}, ALL_SAVED)
    assert start.ns.exa_key_env == "MY_EXA"  # a laptop's own variable: read as before
    assert start.env == {}
    no_otel = with_service_keys(options(otel=False), {}, {})
    assert no_otel.ns.otel_endpoint is None
    assert TRACES_ENV not in no_otel.env


def test_without_a_database_or_a_vault_nothing_is_read() -> None:
    assert saved_services_at_start(None, None) == {}
    assert saved_services_at_start(SecretStr("postgresql://nowhere/x"), None) == {}


def test_the_dashboard_understands_the_options_it_is_filled_in_under() -> None:
    ns = dashboard._parser().parse_args(
        [
            "--exa-key-env",
            EXA_ENV,
            "--otel-token-env",
            TRACES_ENV,
            "--otel-endpoint",
            ENDPOINT,
            "--otel-user",
            "1",
        ]
    )
    start = with_service_keys(ns, {}, ALL_SAVED)
    assert (start.ns.exa_key_env, start.ns.otel_token_env) == (EXA_ENV, TRACES_ENV)
    assert start.env == {EXA_ENV: EXA, TRACES_ENV: TRACES}


def test_one_rule_checks_every_service_key() -> None:
    assert service_problem(SecretStr(EXA)) is None
    assert service_problem(SecretStr("k" * 512)) is None
    for bad in ("short", "k" * 513, "has a space " + "k" * 20, "tab\t" + "k" * 20, "é" * 20):
        assert service_problem(SecretStr(bad)) is ServiceVerdict.BAD_KEY


def test_a_signature_names_the_key_and_exactly_the_value_or_the_removal() -> None:
    made = {
        purpose(TENANT, ServiceSetting.EXA, SecretStr(EXA)),
        purpose(TENANT, ServiceSetting.EXA, SecretStr(TAVILY)),
        purpose(TENANT, ServiceSetting.TAVILY, SecretStr(EXA)),
        purpose(TENANT, ServiceSetting.EXA, None),
        purpose(TENANT, ServiceSetting.TRACES, None),
    }
    assert len(made) == 5
    assert all(p.startswith(f"step:services:{TENANT}:") for p in made)
    assert not any(EXA in p or TAVILY in p for p in made)


def test_the_healthchecks_test_lists_the_checks_once_and_says_only_whether_it_worked() -> None:
    seen: list[httpx.Request] = []

    def answer(status: int) -> LiveServiceTester:
        def reply(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(status, json={"checks": []})

        return LiveServiceTester(lambda: NOW, httpx.MockTransport(reply))

    assert asyncio.run(answer(200).healthchecks(SecretStr(HC))) is True
    (asked,) = seen
    assert (asked.method, str(asked.url)) == ("GET", "https://healthchecks.io/api/v3/checks/")
    assert asked.headers["X-Api-Key"] == HC
    assert asyncio.run(answer(401).healthchecks(SecretStr(HC))) is False
