"""The laptop's email-draft grant wrapper hands each call to the database's grants, unchanged (ADR-045 E4)."""

from __future__ import annotations

import asyncio
from typing import cast
from uuid import uuid4

from agentzaaheen.core.policy.tool_grants import GrantVerdict
from tests.fixtures.principals import ADMIN
from tools.dashboard_switches import LaptopSwitches, LaptopToolGrants


class _Grants:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    async def give(self, *args: object, principal: object) -> GrantVerdict:
        self.calls.append(("give", *args, principal))
        return GrantVerdict.DONE

    async def take(self, *args: object, principal: object) -> GrantVerdict:
        self.calls.append(("take", *args, principal))
        return GrantVerdict.NOT_ALLOWED


class _Switches:
    def __init__(self, grants: _Grants) -> None:
        self._grants = grants

    async def tool_grants(self) -> _Grants:
        return self._grants


def test_give_and_take_go_to_the_databases_grants_with_the_person() -> None:
    grants = _Grants()
    wrapper = LaptopToolGrants(cast(LaptopSwitches, _Switches(grants)))
    workspace, agent = uuid4(), uuid4()
    signed: dict[str, object] = {"id": "signed"}
    given = asyncio.run(wrapper.give(workspace, agent, "email.draft", signed, principal=ADMIN))
    taken = asyncio.run(wrapper.take(workspace, agent, "email.draft", principal=ADMIN))
    assert (given, taken) == (GrantVerdict.DONE, GrantVerdict.NOT_ALLOWED)
    assert grants.calls == [
        ("give", workspace, agent, "email.draft", signed, ADMIN),
        ("take", workspace, agent, "email.draft", ADMIN),
    ]
