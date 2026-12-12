"""The laptop's chat-asking wrapper hands each call to the database's rules, unchanged (ADR-SEC-019).

And the flag: the chat may ask to write the test note only when the operator set it.
"""

from __future__ import annotations

import asyncio
from typing import cast
from uuid import uuid4

from agentzaaheen.core.llm_gateway import ToolCall
from agentzaaheen.core.policy.chat_allow import TEST_NOTE, AllowVerdict, Answer, Answered
from tests.fixtures.principals import ADMIN, MEMBER
from tools.dashboard import CHAT_TEST_ACTION, chat_kinds
from tools.dashboard_switches import LaptopChatAllow, LaptopSwitches


class _Control:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    async def wanted(self, *args: object) -> list[object]:
        self.calls.append(("wanted", *args))
        return []

    async def options(self, *args: object) -> dict[str, object]:
        self.calls.append(("options", *args))
        return {"challenge": "c"}

    async def answer(self, *args: object, principal: object) -> Answered:
        self.calls.append(("answer", *args, principal))
        return Answered(AllowVerdict.DENIED)

    async def grants(self, *args: object) -> list[object]:
        self.calls.append(("grants", *args))
        return []

    async def revoke(self, *args: object) -> AllowVerdict:
        self.calls.append(("revoke", *args))
        return AllowVerdict.REVOKED


class _Switches:
    def __init__(self, control: _Control) -> None:
        self._control = control

    async def chat_allow(self) -> _Control:
        return self._control


def test_every_call_goes_to_the_databases_rules_with_the_person() -> None:
    control = _Control()
    wrapper = LaptopChatAllow(cast(LaptopSwitches, _Switches(control)))
    ask, grant, wants = uuid4(), uuid4(), [ToolCall("test_note", "first")]
    asyncio.run(wrapper.wanted(MEMBER, None, wants))
    asyncio.run(wrapper.options(ask, Answer.ALWAYS, ADMIN))
    answered = asyncio.run(wrapper.answer(ask, Answer.DENY, None, principal=MEMBER))
    asyncio.run(wrapper.grants(ADMIN, []))
    revoked = asyncio.run(wrapper.revoke(MEMBER, None, grant))
    assert (answered.verdict, revoked) == (AllowVerdict.DENIED, AllowVerdict.REVOKED)
    assert control.calls == [
        ("wanted", MEMBER, None, wants),
        ("options", ask, Answer.ALWAYS, ADMIN),
        ("answer", ask, Answer.DENY, None, MEMBER),
        ("grants", ADMIN, []),
        ("revoke", MEMBER, None, grant),
    ]


def test_the_test_note_is_offered_only_behind_the_operators_flag() -> None:
    assert chat_kinds({}) == ()
    assert chat_kinds({CHAT_TEST_ACTION: "yes"}) == ()
    assert chat_kinds({CHAT_TEST_ACTION: "1"}) == (TEST_NOTE,)
