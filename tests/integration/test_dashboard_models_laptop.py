"""The laptop's switches wire Customize → Models (``tools.dashboard_switches``, ADR-046 slice 4).

- Until the dashboard says how the Test reaches a host, a test sends nothing (refused as an address).
- Once wired, the Test goes through the probe it was given, and a folder's Our server approval asks the
  host provider it was given.
- A host's own sealed secret is opened from the vault for one call; without the vault it fails closed.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.policy import HostDraft, HostSecrets, HostVerdict, ModelHost
from agentzaaheen.core.sdk import SourceError
from agentzaaheen.core.store import HostTie
from tests.fixtures.principals import ADMIN
from tests.integration.conftest import run
from tests.integration.test_dashboard_switches import _switches, laptop_url
from tests.integration.test_model_host_control import FakeProbe, Opener

__all__ = ["laptop_url"]  # a fixture used by name

LAN = HostDraft(
    "lan-ollama", "openai_compatible", "http://ollama:11434", "qwen3:8b", frozenset({"chat"}), "none"
)


def test_until_wired_the_test_sends_nothing(laptop_url: SecretStr) -> None:
    async def body() -> str | None:
        switches = _switches(laptop_url)
        try:
            verdict, report = await (await switches.model_host_control()).test(LAN, principal=ADMIN)
            assert verdict is HostVerdict.DONE
            assert report is not None
            assert await switches.model_hosts() == []  # a fresh laptop database has no host
            return report.verdict
        finally:
            await switches.close()

    assert run(body()) == "model_host.refused_address"


def test_once_wired_the_test_and_folder_approvals_use_what_they_were_given(laptop_url: SecretStr) -> None:
    opener = Opener()
    asked: list[str] = []

    async def folder_host() -> HostTie | None:
        asked.append("asked")
        return None

    async def body() -> bool:
        switches = _switches(laptop_url)
        switches.connect_models(opener=opener, folder_host=folder_host)
        try:
            _, report = await (await switches.model_host_control()).test(LAN, principal=ADMIN)
            control = await switches.folder_control()
            assert await control._tie("our_server") is None  # asks the provider
            assert await control._tie("local_only") is None  # never for another setting
            return report is not None and report.passed
        finally:
            await switches.close()

    assert run(body())
    assert opener.opened == [("lan-ollama", HostSecrets())]
    assert asked == ["asked"]


def test_a_hosts_own_secret_without_the_vault_fails_closed(laptop_url: SecretStr) -> None:
    async def body() -> None:
        switches = _switches(laptop_url)  # started with no vault master key
        try:
            with pytest.raises(SourceError):
                await switches.model_host_secret(uuid4(), "api_key")
        finally:
            await switches.close()

    run(body())


def test_the_fake_probe_is_the_one_the_policy_tests_use() -> None:
    assert isinstance(run(Opener()(ModelHost("x", "openai_compatible", "http://a:1", "m", "cloud",
                                              frozenset({"chat"})), None)), FakeProbe)  # fmt: skip
