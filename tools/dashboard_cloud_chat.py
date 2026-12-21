"""The chat on Claude or GPT with the owner's own key, on the laptop database (V1-REVIEW 7, ADR-048).

Split from ``tools.dashboard`` so it stays wiring only.

- :class:`LaptopCloudChats` is the app's ``CloudChats``: the two cloud models the
  chat's menu offers (``cloud-claude``, ``cloud-gpt``), whether each one's key is
  saved and its notice accepted (read at each ask, so a key saved a moment ago
  counts at once, with no restart), and the chat on each.
- Each reply goes through :class:`~agentzaaheen.core.llm_gateway.GatedCloudModel`:
  the model gate first (secrets, our customers' names and details, the Board
  chat's monthly cap and the total, read from the laptop database's spend rows),
  then the one door for that provider, its key opened from the vault for that one
  call. The Claude key is the very one the agents use (``claude`` / ``api_key``);
  the OpenAI key has its own slot beside it (``openai`` / ``api_key``).
- :class:`LaptopOpenAIKeys` saves the OpenAI key exactly as the Claude key is
  saved: pasted once, Windows Hello signs that exact save, sealed in the vault.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api.app import ChatBackend, CloudState
from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.llm_gateway import (
    CLAUDE_CHAT,
    GPT_CHAT,
    ClaudeDoor,
    FactChat,
    GatedCloudModel,
    ModelEntry,
    ModelGate,
    SpendLedger,
    StoreBook,
    Tool,
)
from agentzaaheen.core.llm_gateway.chat import Advice
from agentzaaheen.core.net import OPENAI_BASE, ClaudeClient, OpenAIDoor
from agentzaaheen.core.policy import (
    ClaudeKeyControl,
    ClaudeKeyStatus,
    ClaudeKeyVerdict,
    CloudChatConsent,
    NoticeVerdict,
    Provider,
)
from agentzaaheen.core.policy.claude_key import OPENAI
from agentzaaheen.core.store import ModelCalls
from agentzaaheen.core.vault import Keyring
from tools.dashboard_switches import LAPTOP_TENANT, LaptopSwitches
from tools.vault_key import CLAUDE_WORKSPACE, openai_slot

MAX_ANSWER_TOKENS = 1500  # room for a full answer (thinking included), far under the Board chat's cap


@dataclass(frozen=True)
class CloudOffer:
    """One cloud model of the chat's menu: its menu id, whose it is, its pinned model and price."""

    model_id: str
    provider: Provider
    entry: ModelEntry
    effort: str | None  # Claude's effort; OpenAI's door sends none


OFFERS: dict[str, CloudOffer] = {
    offer.model_id: offer
    for offer in (
        CloudOffer("cloud-claude", Provider.ANTHROPIC, CLAUDE_CHAT, "low"),
        CloudOffer("cloud-gpt", Provider.OPENAI, GPT_CHAT, None),
    )
}


class LaptopCloudChats:
    """The chat's cloud models on the laptop database: their state, the notice, and the chat on each."""

    def __init__(  # noqa: PLR0913  # the database, the keys, the clock, the network, actions and lessons
        self,
        switches: LaptopSwitches,
        keyring: Keyring | None,
        *,
        clock: Callable[[], datetime],
        transport: httpx.AsyncBaseTransport | None = None,
        actions: Sequence[Tool] = (),
        advice: Advice | None = None,
    ) -> None:
        self._actions = tuple(actions)  # tools that act: the chat only asks the person (ADR-SEC-019)
        self._advice = advice  # a project's lessons for email replies (ADR-050 slice 2)
        self._switches = switches
        self._keyring = keyring
        self._clock = clock
        self._transport = transport
        self._openai: ClaudeKeyControl | None = None
        self._chats: dict[str, FactChat] = {}

    def offers(self) -> frozenset[str]:
        """The menu ids that can be set up here."""
        return frozenset(OFFERS)

    async def state(self, model_id: str) -> CloudState:
        """Whether the model's key is saved and its notice accepted, read now."""
        offer = OFFERS[model_id]
        status = await (await self._control(offer.provider)).status()
        accepted = await (await self._consent()).accepted(offer.provider)
        return CloudState(provider=offer.provider.value, key_saved=status.saved, accepted=accepted)

    def backend(self, model_id: str) -> ChatBackend:
        """The chat on that model (one per model, kept, so its facts stay steady between questions)."""
        chat = self._chats.get(model_id)
        if chat is None:
            offer = OFFERS[model_id]
            model = GatedCloudModel(self._gate, self._door_for(offer), offer.entry, effort=offer.effort)
            chat = self._chats[model_id] = FactChat(
                model, model_id, tools=self._actions, max_tokens=MAX_ANSWER_TOKENS, advice=self._advice
            )
        return chat

    async def accept(self, model_id: str) -> bool:
        """Record that the person acting read the notice and said yes; ``False`` if their role may not."""
        verdict = await (await self._consent()).accept(OFFERS[model_id].provider, principal=acting())
        return verdict is NoticeVerdict.ACCEPTED

    async def openai_control(self) -> ClaudeKeyControl:
        """Saving and opening the OpenAI key: the Claude key's control, for the OpenAI slot."""
        if self._openai is None:
            db = await self._switches.database()
            self._openai = ClaudeKeyControl(
                db,
                LAPTOP_TENANT,
                CLAUDE_WORKSPACE,
                slot=openai_slot(db, self._keyring),
                passkeys=await self._switches.passkey_signer(),
                clock=self._clock,
                kind=OPENAI,
            )
        return self._openai

    async def _control(self, provider: Provider) -> ClaudeKeyControl:
        if provider is Provider.ANTHROPIC:
            return await self._switches.claude_key_control()
        return await self.openai_control()

    async def _consent(self) -> CloudChatConsent:
        return CloudChatConsent(
            await self._switches.database(), LAPTOP_TENANT, CLAUDE_WORKSPACE, clock=self._clock
        )

    async def _gate(self) -> ModelGate:
        """The model gate over the laptop's spend rows and customer names, read fresh for each reply."""
        db = await self._switches.database()
        ledger = SpendLedger(StoreBook(ModelCalls(db.scoped(LAPTOP_TENANT))), clock=self._clock)
        return ModelGate(ledger, await self._switches.name_source())

    def _door_for(self, offer: CloudOffer) -> Callable[[], AbstractAsyncContextManager[ClaudeDoor]]:
        provider = offer.provider
        models = frozenset({offer.entry.model_id})

        async def key() -> SecretStr:  # opened for this one call; nothing keeps a copy
            return await (await self._control(provider)).key_source()()

        def door() -> AbstractAsyncContextManager[ClaudeDoor]:
            if provider is Provider.ANTHROPIC:
                return ClaudeClient(key, models=models, transport=self._transport)
            return OpenAIDoor(OPENAI_BASE, trust="cloud", models=models, key=key, transport=self._transport)

        return door


class LaptopOpenAIKeys:
    """The OpenAI key routes' view of the laptop database: the same save as the Claude key's."""

    def __init__(self, chats: LaptopCloudChats) -> None:
        self._chats = chats

    async def status(self) -> ClaudeKeyStatus:
        """Whether the vault is ready and a key is saved."""
        return await (await self._chats.openai_control()).status()

    async def options(self, key: SecretStr) -> dict[str, Any]:
        """Options for Windows Hello to sign saving exactly ``key``."""
        return await (await self._chats.openai_control()).options(key)

    async def save(self, key: SecretStr, credential: dict[str, Any] | None) -> ClaudeKeyVerdict:
        """Seal the key once this exact save is signed."""
        return await (await self._chats.openai_control()).save(key, credential, principal=acting())
