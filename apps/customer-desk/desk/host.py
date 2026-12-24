"""Where the model runs: one small interface, two ways to fill it. Chosen by a setting.

:class:`ModelHost` takes a system text and messages and gives back the text, whether the
answer was finished, and its token counts; it fails with a ``NetError`` code, a timeout
included. Nothing outside this module knows which one is behind it:

- :class:`ClaudeHost`: Claude, through the platform's one door to it.
- :class:`PrivateHost`: the owner's own server with an OpenAI-compatible chat API (llama.cpp,
  vLLM, Ollama, LM Studio), through the platform's door for such hosts.

**A private host is private by its address, not by its name.** It costs nothing here, so a
cloud service named as private would slip past the spending caps. Every address it resolves
to must be loopback or in a private range, at every call, whatever the scheme; one public
number and nothing is sent. (What cannot be seen from here: a program on the own server that
passes the text on to a cloud.)
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Literal, Protocol
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

from agentzaaheen.core.llm_gateway.model_map import MODELS, Price, Usage
from agentzaaheen.core.net.claude import ClaudeClient, ClaudeReply
from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.net.openai_door import HostReply, OpenAIDoor
from agentzaaheen.core.net.public import Resolver, is_ip_literal, is_private, resolve
from agentzaaheen.core.sdk import ModelLevel
from desk.config import Settings, read_host_key, read_key

SONNET = MODELS[ModelLevel.SONNET]
type Where = Literal["cloud", "own_server"]
type Key = Callable[[], SecretStr]


@dataclass(frozen=True)
class Reply:
    """One answer: its text, whether it came to its natural end, and what it used."""

    text: str
    finished: bool
    usage: Usage


class ModelHost(Protocol):
    """A model that can be asked. ``price`` is per million tokens; own servers have none."""

    @property
    def label(self) -> str:
        """The model's name for people."""
        ...

    @property
    def where(self) -> Where:
        """Where the text is processed."""
        ...

    @property
    def price(self) -> Price | None:
        """What a call costs."""
        ...

    async def ask(
        self, system: str, messages: Sequence[Mapping[str, str]], *, max_tokens: int, effort: str
    ) -> Reply:
        """Ask once, never again by itself. Raises ``NetError``."""
        ...

    async def aclose(self) -> None:
        """Close the connections."""
        ...


def _later(key: Key) -> Callable[[], Awaitable[SecretStr]]:
    async def read() -> SecretStr:
        return key()

    return read


def _reply(answer: ClaudeReply | HostReply, natural_end: str) -> Reply:
    usage = Usage(
        answer.input_tokens,
        answer.output_tokens,
        answer.cache_read_tokens,
        answer.cache_write_5m_tokens,
        answer.cache_write_1h_tokens,
    )
    return Reply(answer.text, answer.stop_reason == natural_end, usage)


class ClaudeHost:
    """Claude Sonnet, pinned and priced in the platform's model map."""

    where: Where = "cloud"
    price = SONNET.price
    label = f"Claude ({SONNET.model_id})"

    def __init__(self, key: Key, timeout_s: float, transport: httpx.AsyncBaseTransport | None = None) -> None:
        models = frozenset({SONNET.model_id})
        self._claude = ClaudeClient(_later(key), models=models, timeout_s=timeout_s, transport=transport)

    async def ask(
        self, system: str, messages: Sequence[Mapping[str, str]], *, max_tokens: int, effort: str
    ) -> Reply:
        """One Messages request."""
        answer = await self._claude.message(
            model=SONNET.model_id, system=[system], messages=messages, max_tokens=max_tokens, effort=effort
        )
        return _reply(answer, "end_turn")

    async def aclose(self) -> None:
        """Close the connections."""
        await self._claude.aclose()


class PrivateHost:
    """A model on the owner's own server. Refuses any address that is not private."""

    where: Where = "own_server"
    price: Price | None = None

    def __init__(  # noqa: PLR0913  # each is a separate, explicit part
        self,
        url: str,
        model: str,
        *,
        label: str | None = None,
        key: Key | None = None,
        timeout_s: float = 300.0,
        resolver: Resolver = resolve,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        host = urlsplit(url).hostname or ""
        if is_ip_literal(host) and not is_private(host):
            raise NetError(NetErrorCode.BLOCKED, "a private model host has a private address")
        self.label = label or f"Own server ({model})"
        self._model = model
        self._door = OpenAIDoor(
            url,
            trust="private",
            models=frozenset({model}),
            key=None if key is None else _later(key),
            resolver=partial(_only_private, resolver),
            timeout_s=timeout_s,
            transport=transport,
        )

    async def ask(
        self, system: str, messages: Sequence[Mapping[str, str]], *, max_tokens: int, effort: str
    ) -> Reply:
        """One chat request, to the address just checked."""
        answer = await self._door.message(
            model=self._model, system=[system], messages=messages, max_tokens=max_tokens, effort=effort
        )
        return _reply(answer, "stop")

    async def aclose(self) -> None:
        """Close the connections."""
        await self._door.aclose()


async def _only_private(resolver: Resolver, host: str) -> list[str]:
    """The addresses of ``host``, refused unless all are private. The door connects to one of these."""
    addresses = list(await resolver(host))
    if not all(is_private(address) for address in addresses):
        raise NetError(NetErrorCode.BLOCKED, "a private model host has a private address")
    return addresses


def host_for(
    settings: Settings, *, key: Key | None = None, transport: httpx.AsyncBaseTransport | None = None
) -> ModelHost:
    """The model the settings name. The key and the network can be stand-ins."""
    if settings.model == "claude":
        return ClaudeHost(key or partial(read_key, settings), settings.call_timeout_seconds, transport)
    has_key = settings.private_key_file is not None
    return PrivateHost(
        settings.private_url or "",
        settings.private_model,
        label=settings.private_label,
        key=(key or partial(read_host_key, settings)) if has_key else None,
        timeout_s=settings.private_timeout_seconds,
        transport=transport,
    )
