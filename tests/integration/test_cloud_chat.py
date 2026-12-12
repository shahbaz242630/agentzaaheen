"""The chat on Claude or GPT with the owner's own key, on a real database (V1-REVIEW item 7, ADR-048 step 1).

The OpenAI key is sealed on the Claude key's exact path (its own slot, its own
signature and codes); the notice is accepted once per provider by an owner or
admin and kept in the audit log; the laptop's cloud chats read both at each ask,
and every reply passes the model gate (no name list: nothing goes) before a fake
door. No network, no real key.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import cast

import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.principal import act_as
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.llm_gateway import ClaudeDoor, FixedNames, KnownNames, NameSource
from agentzaaheen.core.net import ClaudeReply
from agentzaaheen.core.policy import (
    ClaudeKeyControl,
    ClaudeKeyVerdict,
    CloudChatConsent,
    NoticeVerdict,
    PasskeyApprovals,
    Provider,
    RegistryControl,
)
from agentzaaheen.core.sdk import SourceError
from agentzaaheen.core.store import Database
from agentzaaheen.core.vault import Keyring, MasterKey
from tests.fixtures.principals import ADMIN, MEMBER, OWNER
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_passkey_approvals import CODE, SITE, Clock, enrol, registry
from tools import vault_key
from tools.dashboard_cloud_chat import LaptopCloudChats, LaptopOpenAIKeys
from tools.dashboard_switches import LaptopSwitches
from tools.laptop_db import LAPTOP_TENANT

TENANT = LAPTOP_TENANT
HOME = vault_key.CLAUDE_WORKSPACE
RING = Keyring([MasterKey.generate("test-1")], current_id="test-1")
OPENAI_KEY = SecretStr("sk-proj-" + "q" * 40)  # built here, never a real key
CLAUDE_KEY = SecretStr("sk-ant-api03-" + "k" * 40)  # built here, never a real key
REPLY = ClaudeReply(
    text="Revenue is steady.",
    stop_reason="end_turn",
    input_tokens=1_000,
    output_tokens=100,
    cache_read_tokens=0,
    cache_write_5m_tokens=0,
    cache_write_1h_tokens=0,
)


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, HOME))


class Switches:
    """What ``LaptopCloudChats`` asks the laptop's switches for."""

    def __init__(
        self, db: Database, passkeys: PasskeyApprovals, clock: Clock, names: NameSource | None
    ) -> None:
        self._db = db
        self._passkeys = passkeys
        self._names = names
        self._claude = ClaudeKeyControl(
            db, TENANT, HOME, slot=vault_key.claude_slot(db, RING), passkeys=passkeys, clock=clock
        )

    async def database(self) -> Database:
        return self._db

    async def passkey_signer(self) -> PasskeyApprovals:
        return self._passkeys

    async def claude_key_control(self) -> ClaudeKeyControl:
        return self._claude

    async def name_source(self) -> NameSource | None:
        return self._names


class FakeDoor:
    def __init__(self) -> None:
        self.models: list[str] = []

    async def message(  # mirrors the door
        self,
        *,
        model: str,
        system: Sequence[str],
        messages: Sequence[Mapping[str, str]],
        max_tokens: int,
        effort: str | None = None,
    ) -> ClaudeReply:
        self.models.append(model)
        return REPLY

    def opener(self) -> AbstractAsyncContextManager[ClaudeDoor]:
        @asynccontextmanager
        async def opened() -> AsyncIterator[ClaudeDoor]:
            yield self

        return opened()


@dataclass
class World:
    chats: LaptopCloudChats
    switches: Switches
    device: SoftAuthenticator
    clock: Clock
    db: Database


def world[T](
    test_db: ScratchDb, use: Callable[[World], Awaitable[T]], *, names: NameSource | None = None
) -> T:
    async def body() -> T:
        clock, device = Clock(), SoftAuthenticator()
        async with open_db(test_db.app_url) as db:
            passkeys = PasskeyApprovals(
                db, TENANT, RegistryControl(db, TENANT, registry()), SITE, enrol_code=CODE, clock=clock
            )
            await enrol(passkeys, device)
            switches = Switches(db, passkeys, clock, names)
            chats = LaptopCloudChats(cast("LaptopSwitches", switches), RING, clock=clock)
            act_as(OWNER)
            try:
                return await use(World(chats, switches, device, clock, db))
            finally:
                act_as(None)

    return run(body())


async def save_openai(w: World, key: SecretStr = OPENAI_KEY) -> ClaudeKeyVerdict:
    keys = LaptopOpenAIKeys(w.chats)
    w.clock.now += timedelta(seconds=1)
    return await keys.save(key, w.device.sign(await keys.options(key)))


def audit(test_db: ScratchDb) -> list[tuple[str, str, str, str]]:
    async def body() -> list[tuple[str, str, str, str]]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            rows = await conn.fetch(
                "SELECT action, outcome, reason_code, coalesce(target_ref, '') AS target"
                " FROM agentzaaheen.audit_log WHERE tenant_id = $1 ORDER BY seq",
                TENANT,
            )
        finally:
            await conn.close()
        return [(r["action"], r["outcome"], r["reason_code"], r["target"]) for r in rows]

    return run(body())


def test_the_openai_key_is_sealed_on_the_claude_keys_path_in_its_own_slot(test_db: ScratchDb) -> None:
    async def use(w: World) -> list[object]:
        keys = LaptopOpenAIKeys(w.chats)
        before = (await keys.status()).saved
        unsigned = await keys.save(OPENAI_KEY, None)
        done = await save_openai(w)
        opened = await (await w.chats.openai_control()).key_source()()
        claude_saved = (await (await w.switches.claude_key_control()).status()).saved
        slot = vault_key.openai_slot(w.db, RING)
        return [before, unsigned, done, (await keys.status()).saved, opened.get_secret_value(), claude_saved,
                (await slot.open()).get_secret_value()]  # fmt: skip

    assert world(test_db, use) == [
        False,
        ClaudeKeyVerdict.NEEDS_PASSKEY,
        ClaudeKeyVerdict.SAVED,
        True,
        OPENAI_KEY.get_secret_value(),
        False,  # a separate key from Claude's
        OPENAI_KEY.get_secret_value(),
    ]
    lines = audit(test_db)
    assert ("openai_key.save", "allow", "openai_key.saved", "credential:openai:api_key") in lines
    assert not any(OPENAI_KEY.get_secret_value() in str(line) for line in lines)


def test_a_claude_key_is_never_saved_as_the_openai_key(test_db: ScratchDb) -> None:
    async def use(w: World) -> list[object]:
        keys = LaptopOpenAIKeys(w.chats)
        with pytest.raises(PasskeyError) as asked:
            await keys.options(CLAUDE_KEY)
        return [asked.value.code, await keys.save(CLAUDE_KEY, {"id": "x"})]

    assert world(test_db, use) == ["openai_key.bad_key", ClaudeKeyVerdict.BAD_KEY]
    assert audit(test_db)[-1][:3] == ("openai_key.save", "deny", "openai_key.bad_key")


def test_the_notice_is_accepted_once_per_provider_by_an_owner_or_admin(test_db: ScratchDb) -> None:
    async def use(w: World) -> list[object]:
        consent = CloudChatConsent(w.db, TENANT, HOME, clock=w.clock)
        before = await consent.accepted(Provider.ANTHROPIC)
        refused = await consent.accept(Provider.ANTHROPIC, principal=MEMBER)
        after_refusal = await consent.accepted(Provider.ANTHROPIC)
        yes = await consent.accept(Provider.ANTHROPIC, principal=ADMIN)
        member_again = await consent.accept(Provider.ANTHROPIC, principal=MEMBER)
        return [before, refused, after_refusal, yes, member_again, await consent.accepted(Provider.ANTHROPIC),
                await consent.accepted(Provider.OPENAI)]  # fmt: skip

    assert world(test_db, use) == [
        False,
        NoticeVerdict.NOT_ALLOWED,
        False,
        NoticeVerdict.ACCEPTED,
        NoticeVerdict.NOT_ALLOWED,
        True,  # a later refusal never undoes the yes
        False,  # each provider is agreed to on its own
    ]
    lines = audit(test_db)
    assert ("cloud_chat.anthropic_accepted", "allow", "cloud_chat.accepted", "cloud_chat:anthropic") in lines
    assert ("cloud_chat.notice_refused", "deny", "cloud_chat.not_allowed", "cloud_chat:anthropic") in lines


def test_a_cloud_model_is_ready_once_its_key_is_saved_and_its_notice_accepted(test_db: ScratchDb) -> None:
    async def use(w: World) -> list[object]:
        first = await w.chats.state("cloud-gpt")
        await save_openai(w)
        keyed = await w.chats.state("cloud-gpt")
        accepted = await w.chats.accept("cloud-gpt")
        ready = await w.chats.state("cloud-gpt")
        claude = await w.chats.state("cloud-claude")
        return [first.key_saved, first.accepted, keyed.key_saved, accepted, ready.accepted, ready.provider,
                claude.key_saved, claude.accepted, sorted(w.chats.offers())]  # fmt: skip

    assert world(test_db, use) == [
        False, False, True, True, True, "openai", False, False, ["cloud-claude", "cloud-gpt"],
    ]  # fmt: skip


def test_a_member_cannot_accept_the_notice_for_everyone(test_db: ScratchDb) -> None:
    async def use(w: World) -> list[object]:
        act_as(MEMBER)
        return [await w.chats.accept("cloud-claude"), (await w.chats.state("cloud-claude")).accepted]

    assert world(test_db, use) == [False, False]


def test_with_no_customer_name_list_the_cloud_chat_sends_nothing(test_db: ScratchDb) -> None:
    async def use(w: World) -> str:
        with pytest.raises(SourceError) as refused:
            await w.chats.backend("cloud-claude").ask("How is revenue?", "Project: Demo")
        return refused.value.reason_code

    assert world(test_db, use) == "model.customer_data"


def test_a_cleared_reply_is_answered_and_counted_against_the_board_chats_cap(test_db: ScratchDb) -> None:
    door = FakeDoor()

    async def use(w: World) -> list[object]:
        chats = w.chats
        chats._door_for = lambda _offer: door.opener  # type: ignore[method-assign,assignment]
        answered = await chats.backend("cloud-gpt").ask("How is revenue?", "Project: Demo")
        same = chats.backend("cloud-gpt") is chats.backend("cloud-gpt")
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            rows = await conn.fetch("SELECT use, model, cost_micro FROM agentzaaheen.model_calls")
        finally:
            await conn.close()
        return [answered.answer, same, [(r["use"], r["model"], r["cost_micro"] > 0) for r in rows]]

    assert world(test_db, use, names=FixedNames(KnownNames.empty())) == [
        "Revenue is steady.",
        True,
        [("board-chat", "gpt-5.5", True)],
    ]
    assert door.models == ["gpt-5.5"]


def test_each_providers_door_is_the_one_door_for_it(test_db: ScratchDb) -> None:
    async def use(w: World) -> list[str]:
        from tools.dashboard_cloud_chat import OFFERS  # noqa: PLC0415

        found = []
        for offer in OFFERS.values():
            async with w.chats._door_for(offer)() as door:
                found.append(type(door).__name__)
        return found

    assert world(test_db, use) == ["ClaudeClient", "OpenAIDoor"]
