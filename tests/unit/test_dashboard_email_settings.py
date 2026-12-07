"""The laptop's email triage lists wrapper hands each call to the database's rules, unchanged (ADR-045 E3)."""

from __future__ import annotations

import asyncio
from typing import cast
from uuid import uuid4

from agentzaaheen.core.policy.email_settings import SettingsVerdict, SettingsView
from agentzaaheen.core.sdk.email_triage import TriageSettings
from tests.fixtures.principals import ADMIN, MEMBER
from tools.dashboard_switches import LaptopEmailSettings, LaptopSwitches


class _Control:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    async def read(self, *args: object) -> SettingsView:
        self.calls.append(("read", *args))
        return SettingsView(may_read=True, may_change=False, lists=TriageSettings())

    async def options(self, *args: object) -> dict[str, object]:
        self.calls.append(("options", *args))
        return {"challenge": "c"}

    async def change(self, *args: object, principal: object) -> SettingsVerdict:
        self.calls.append(("change", *args, principal))
        return SettingsVerdict.NEEDS_PASSKEY


class _Switches:
    def __init__(self, control: _Control) -> None:
        self._control = control

    async def email_settings(self) -> _Control:
        return self._control


def test_read_options_and_change_go_to_the_databases_rules_with_the_person() -> None:
    control = _Control()
    wrapper = LaptopEmailSettings(cast(LaptopSwitches, _Switches(control)))
    workspace, wanted = uuid4(), TriageSettings(routine_categories=frozenset({"thanks"}))
    signed: dict[str, object] = {"id": "signed"}
    seen = asyncio.run(wrapper.read(workspace, MEMBER))
    options = asyncio.run(wrapper.options(workspace, wanted))
    verdict = asyncio.run(wrapper.change(workspace, wanted, signed, principal=ADMIN))
    assert (seen.may_read, options, verdict) == (True, {"challenge": "c"}, SettingsVerdict.NEEDS_PASSKEY)
    assert control.calls == [
        ("read", workspace, MEMBER),
        ("options", workspace, wanted),
        ("change", workspace, wanted, signed, ADMIN),
    ]
