"""The chat on a cloud model: Claude or GPT on the owner's own key, through the model gate (V1-REVIEW 7).

The dashboard chat (:class:`~agentzaaheen.core.llm_gateway.chat.FactChat`) asks
its model for one reply at a time. :class:`GatedCloudModel` is that model when
the person picked Claude or GPT: before **every** reply it asks the
:class:`~agentzaaheen.core.llm_gateway.route.ModelGate` about the whole prompt
(the rules, the facts, the conversation so far, the documents and the
question), exactly as an agent's Claude call is asked:

- a secret anywhere in it refuses the call (``model.secret``);
- one of our customers' names, an email address, a customer ID, a card or a
  phone number refuses it, and so does having no customer-name list at all
  (``model.customer_data``; nothing is trimmed, ADR-SEC-001);
- the call's worst case must fit under the Board chat's monthly cap and the
  total (``model.use_cap_reached``, ``model.total_stop_reached``).

A refused reply raises a :class:`~agentzaaheen.core.sdk.SourceError` whose code
says why; it is never answered by another model instead. A cleared reply goes
through the one door for that provider (``core.net.ClaudeClient`` or
``core.net.OpenAIDoor`` to ``api.openai.com``), opened for this one reply with
the key opened for this one call, and what it cost is recorded from the API's
own counts. Nothing here logs the prompt, the answer or the key.

:func:`key_in_text` finds an API key pasted into the chat by mistake, so the
door can refuse the question before any model, log line or record sees it.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager

from agentzaaheen.core.llm_gateway.ask import ClaudeDoor
from agentzaaheen.core.llm_gateway.cloud_check import PromptPart
from agentzaaheen.core.llm_gateway.model_map import MODELS, ModelEntry, Price, Usage
from agentzaaheen.core.llm_gateway.route import ModelGate
from agentzaaheen.core.llm_gateway.spend import Use
from agentzaaheen.core.sdk import (
    DataClass,
    ModelLevel,
    SourceError,
    SourceErrorCode,
    get_logger,
    say,
)

CHAT_ROLE = "chat"  # the name the chat's calls go by in the gate's lines and the spend rows
CHAT_LEVEL = ModelLevel.SONNET  # the chat may use a level-3 model, never Opus
CLAUDE_CHAT = MODELS[ModelLevel.SONNET]
# GPT for the chat (V1-REVIEW item 7): OpenAI's published price, USD per million tokens (checked 12 Dec 2026).
GPT_CHAT = ModelEntry(ModelLevel.SONNET, "gpt-5.5", cloud=True, price=Price.of("5", "30", "0.50"))
DECLINED = "model.declined"  # the model's own safety check stopped the answer

# Key shapes (the page's ``keyShapes.ts`` has the same list): Anthropic's sk-ant-..., OpenAI's sk-proj-... and
# sk-... (even when cut short while pasting), then other services' tokens. Only shapes no ordinary question
# has: the log's wider net would also catch words such as "basic overview".
_KEY_SHAPES: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![A-Za-z0-9])sk-(?:ant-|proj-|svcacct-|admin-)?[A-Za-z0-9_-]{12,}"),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})"),
    re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{10,}"),
    re.compile(r"\b[sd]k_[A-Za-z0-9]{16,}"),  # RevenueCat
    re.compile(r"\bwhsec_[A-Za-z0-9+/=]{10,}"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)

DoorOpener = Callable[[], AbstractAsyncContextManager[ClaudeDoor]]
GateSource = Callable[[], Awaitable[ModelGate]]


def key_in_text(text: str) -> bool:
    """Whether ``text`` holds an API key or a service's token (so it must never go to a model or be kept)."""
    return any(shape.search(text) for shape in _KEY_SHAPES)


class GatedCloudModel:
    """One cloud model for the chat: each reply cleared by the gate, sent through its door, its cost kept."""

    def __init__(
        self, gate: GateSource, door: DoorOpener, entry: ModelEntry, *, effort: str | None = None
    ) -> None:
        self._gate = gate
        self._door = door
        self._entry = entry
        self._effort = effort
        self._log = get_logger("agentzaaheen.cloud_chat", model=entry.model_id)

    async def chat(
        self,
        messages: Sequence[Mapping[str, str]],
        *,
        max_tokens: int,
        temperature: float,  # noqa: ARG002  # the cloud APIs choose their own; none is sent
    ) -> str:
        """The model's reply to ``messages``, or ``SourceError`` saying why it was not asked or answered."""
        gate = await self._gate()
        parts = [PromptPart(m["content"], DataClass.INTERNAL) for m in messages]
        cleared = await gate.clear_hosted(
            role=CHAT_ROLE,
            role_level=CHAT_LEVEL,
            model=self._entry,
            parts=parts,
            max_output_tokens=max_tokens,
            use=Use.BOARD_CHAT,
        )
        if cleared.refusal is not None or cleared.model is None:
            reason = str(cleared.refusal)
            say(self._log, "chat_cloud_refused", model=self._entry.model_id, reason=reason)
            raise SourceError(SourceErrorCode.REFUSED, "the model gate refused the call", detail_code=reason)
        turns = [m for m in messages if m["role"] != "system"]
        async with self._door() as door:
            reply = await door.message(
                model=cleared.model.model_id,
                system=[m["content"] for m in messages if m["role"] == "system"],
                messages=[{"role": m["role"], "content": m["content"]} for m in turns],
                max_tokens=max_tokens,
                effort=self._effort,
            )
        usage = Usage(
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            cache_read_tokens=reply.cache_read_tokens,
            cache_write_5m_tokens=reply.cache_write_5m_tokens,
            cache_write_1h_tokens=reply.cache_write_1h_tokens,
        )
        await gate.record(Use.BOARD_CHAT, cleared.model, usage, len(reply.text))
        if reply.stop_reason == "refusal":
            raise SourceError(SourceErrorCode.REFUSED, "the model declined to answer", detail_code=DECLINED)
        return reply.text
