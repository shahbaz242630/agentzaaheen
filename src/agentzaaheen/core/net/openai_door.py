"""The OpenAI door: one chat request to an OpenAI-compatible model host, with its counts (ADR-046 slice 6).

A model level the owner pointed at a host (Customize → Models) is asked
through here. It speaks the one OpenAI route every such host shares,
``POST /v1/chat/completions``, so it serves:

- **the fixed OpenAI door**, ``https://api.openai.com`` (kind ``openai_cloud``),
  the GPT amendment ADR-033 asked for;
- **a generic cloud** that speaks the same protocol (OpenRouter, Groq and
  others), only as ``cloud`` and only with the owner's price (the gateway
  refuses one without);
- **the customer's own machine** (llama.cpp, vLLM, Ollama, LM Studio), on its
  private network, with the address rules of the Test's probe.

Before each request the address is checked and **pinned**, exactly as the
Test's probe does it (``core.net.model_probe``): a cloud host must be a public
name on https 443 with every address public; a private host's addresses must
all be on one side of the network and stay there (a host that moves from
public to private or back between two calls is refused, DNS rebinding); plain
http only on a private network; a key over plain http only to this machine, a
compose service name, or (the key alone, never the Access token) the bundle's own
host machine at ``host.docker.internal`` (ADR-SEC-018 §6); never metadata
addresses or the SSH, Postgres and Redis ports. The connection goes to the
checked number, the name kept for the Host header and TLS.

The client sends only the model names it was given (pinned), opens the key
and Cloudflare Access token for each call and keeps no copy, refuses
redirects, caps the answer, is **never retried** (a retry costs money), and
fails with a code and the HTTP status only, never the prompt, the answer or a
key.

The answer is not streamed: a cloud API answers well within its own limits,
and the counts come with the whole answer. The one exception is the dashboard
chat showing an answer as it is written (``core.sdk.listening``): then the
request asks for a stream (``"stream": true``, and from OpenAI itself its
counts at the end), each text piece goes to ``core.sdk.heard`` as it comes, and
the pieces are put back into one answer with the same checks as below. A stream
must end with ``[DONE]`` (one cut off is refused); a host that ignores
``stream`` and sends one JSON answer is accepted too. The counts are what the spend caps
are worked out from: ``prompt_tokens`` less the cached ones in, cached ones as
cache reads, ``completion_tokens`` out (reasoning included, as OpenAI bills
it). A host that sends no counts is counted at its worst case (one token per
character of the prompt, and every token allowed out), so spend is never
under-counted. A refusal by the model (OpenAI's ``refusal`` field or a
``content_filter`` stop) comes back with ``stop_reason`` ``refusal``, so the
gateway says it declined instead of passing an empty answer on.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import TracebackType
from typing import Self

import httpx

from agentzaaheen.core.net.client import decode_object, read_capped, refuse_status
from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.net.model import (
    ACCESS_ID_HEADER,
    ACCESS_SECRET_HEADER,
    AccessSource,
    KeySource,
    check_model_name,
)
from agentzaaheen.core.net.model_probe import OPENAI_HOST, CheckedAddress, Trust, check_address, pin
from agentzaaheen.core.net.public import AddressClass, Resolver, is_ip_literal, pinned_url, resolve
from agentzaaheen.core.sdk import SourceError, elapsed_ms, get_logger, heard, listening, say, span

OPENAI_BASE = f"https://{OPENAI_HOST}"
CHAT_PATH = "/v1/chat/completions"
_OPERATION = f"POST {CHAT_PATH}"
REFUSAL = "refusal"  # the stop reason the gateway reads as "the model declined"
_FILTERED = "content_filter"
MAX_STOP_CHARS = 40
STREAM_TYPE = "text/event-stream"
_DATA = b"data:"
_DONE = "[DONE]"


@dataclass(frozen=True)
class HostReply:
    """A model host's answer text and what the call used (the same shape as ``ClaudeReply``)."""

    text: str
    stop_reason: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0


class OpenAIDoor:
    """Sends one chat request at a time to one OpenAI-compatible host, for its pinned model names only."""

    def __init__(  # noqa: PLR0913  # each is a separate, explicit knob
        self,
        base_url: str,
        *,
        trust: Trust,
        models: frozenset[str],
        key: KeySource | None = None,
        access: AccessSource | None = None,
        resolver: Resolver = resolve,
        timeout_s: float = 300.0,
        max_response_bytes: int = 4 * 1024 * 1024,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not models:
            raise NetError(NetErrorCode.BLOCKED, "the OpenAI door needs its pinned model names")
        for model in models:
            check_model_name(model)
        self._address: CheckedAddress = check_address(
            base_url, trust, carries_key=key is not None, carries_access=access is not None
        )
        self._models = models
        self._key = key
        self._access = access
        self._resolver = resolver
        self._side: AddressClass | None = None  # the side of the network the first call found
        self._deadline_s = timeout_s
        self._limit = max_response_bytes
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_s, connect=10.0),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
        self._log = get_logger("agentzaaheen.net.openai_door", host=self._address.host)

    @property
    def host(self) -> str:
        """The host name alone, for log lines."""
        return self._address.host

    @property
    def fixed_openai(self) -> bool:
        """Whether this is the fixed OpenAI door (``https://api.openai.com``)."""
        return self._address.host == OPENAI_HOST and self._address.scheme == "https"

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the connection pool."""
        await self._http.aclose()

    async def message(  # the request's own parts
        self,
        *,
        model: str,
        system: Sequence[str],
        messages: Sequence[Mapping[str, str]],
        max_tokens: int,
        effort: str | None = None,
    ) -> HostReply:
        """Ask ``model`` once. ``effort`` is Claude's setting and is not sent (no shared meaning here)."""
        del effort
        if model not in self._models:
            raise NetError(NetErrorCode.BLOCKED, "that model name is not pinned for this door")
        body = self._body(model, system, messages, max_tokens)
        host = self._address.host
        started = time.monotonic()
        try:
            with span(f"POST {host}", kind="client", attributes={"server.address": host}):
                payload = await self._post(body)
                reply = _reply(payload, worst_in=_chars(system, messages), worst_out=max_tokens)
                say(self._log, "model_door_answered", duration_ms=elapsed_ms(started))
                return reply
        except NetError as exc:
            say(self._log, "model_door_failed", code=exc.net_code.value, status=exc.status)
            raise exc.at(_OPERATION, 1, 1) from None

    def _body(
        self, model: str, system: Sequence[str], messages: Sequence[Mapping[str, str]], max_tokens: int
    ) -> dict[str, object]:
        said: list[dict[str, str]] = []
        prefix = "\n\n".join(text for text in system if text)
        if prefix:
            said.append({"role": "system", "content": prefix})
        said.extend({"role": m["role"], "content": m["content"]} for m in messages)
        # OpenAI's own API counts the newer field (reasoning models refuse the older one); every other
        # OpenAI-compatible server reads ``max_tokens``.
        limit = "max_completion_tokens" if self.fixed_openai else "max_tokens"
        body: dict[str, object] = {"model": model, "messages": said, limit: max(1, max_tokens)}
        body["stream"] = False
        if listening():  # the chat shows this answer as it is written
            body["stream"] = True
            if self.fixed_openai:  # OpenAI sends the counts only when asked; others count at the worst case
                body["stream_options"] = {"include_usage": True}
        return body

    async def _post(self, body: dict[str, object]) -> dict[str, object]:
        address = self._address
        extensions = (
            {"sni_hostname": address.host}
            if address.scheme == "https" and not is_ip_literal(address.host)
            else {}
        )
        try:
            async with asyncio.timeout(self._deadline_s):  # the lookup, the secrets and the answer, together
                side, number = await pin(address, self._resolver)
                if self._side is not None and side != self._side:
                    raise NetError(NetErrorCode.BLOCKED, "the host moved to another kind of network")
                self._side = side
                headers = {"Host": address.host_header, "Accept": "application/json"}
                headers |= await self._access_headers() | await self._key_header()
                url = pinned_url(address.scheme, number, address.port) + CHAT_PATH
                try:
                    async with self._http.stream(
                        "POST", url, json=body, headers=headers, extensions=extensions
                    ) as response:
                        refuse_status(response.status_code)
                        if response.headers.get("Content-Type", "").startswith(STREAM_TYPE):
                            return await _read_stream(response, self._limit)
                        raw = await read_capped(response, self._limit)
                finally:
                    del headers
        except (httpx.TimeoutException, TimeoutError):
            raise NetError(NetErrorCode.TIMEOUT, "the model host took too long") from None
        except httpx.TransportError:
            raise NetError(NetErrorCode.UNAVAILABLE, "could not reach the model host") from None
        except httpx.RequestError:  # e.g. a corrupt compressed body: a refusal, never a crash
            raise NetError(NetErrorCode.BAD_RESPONSE, "the answer could not be read") from None
        return decode_object(raw)

    async def _access_headers(self) -> dict[str, str]:
        if self._access is None:
            return {}
        try:
            token = await self._access()
        except SourceError:
            raise NetError(NetErrorCode.AUTH, "the host's access token could not be opened") from None
        return {
            ACCESS_ID_HEADER: token.client_id,
            ACCESS_SECRET_HEADER: token.client_secret.get_secret_value(),
        }

    async def _key_header(self) -> dict[str, str]:
        if self._key is None:
            return {}
        try:
            secret = await self._key()
        except SourceError:
            raise NetError(NetErrorCode.AUTH, "the host's key could not be opened") from None
        return {"Authorization": f"Bearer {secret.get_secret_value()}"}


class _Streamed:
    """A streamed answer put back together: its text, a refusal, why it stopped, and its counts."""

    def __init__(self) -> None:
        self.text: list[str] = []
        self.refusal: list[str] = []
        self.finish: object = None
        self.usage: object = None

    def take(self, event: dict[str, object]) -> None:
        """Add one piece; a piece that says ``error`` ends the answer as a failure."""
        if "error" in event:
            raise NetError(NetErrorCode.SERVER_ERROR, "the model stopped with an error", status=200)
        if event.get("usage") is not None:
            self.usage = event["usage"]
        choices = event.get("choices")
        first = choices[0] if isinstance(choices, list) and choices else None
        if not isinstance(first, dict):
            return  # the last piece with only the counts, or a piece with nothing in it
        if first.get("finish_reason") is not None:
            self.finish = first["finish_reason"]
        delta = first.get("delta")
        if not isinstance(delta, dict):
            return
        if isinstance(delta.get("refusal"), str):
            self.refusal.append(str(delta["refusal"]))  # never shown: the gateway says it declined
        if isinstance(delta.get("content"), str):
            self.text.append(str(delta["content"]))
            heard(self.text[-1])  # to the chat's page as it is written (never logged)

    def payload(self) -> dict[str, object]:
        """The answer as one JSON reply, for the same checks as an answer sent whole."""
        message = {"content": "".join(self.text), "refusal": "".join(self.refusal) or None}
        return {"choices": [{"message": message, "finish_reason": self.finish}], "usage": self.usage}


async def _read_stream(response: httpx.Response, limit: int) -> dict[str, object]:
    """Read a streamed answer to its ``[DONE]``; over ``limit`` bytes or cut off part way is refused."""
    streamed = _Streamed()
    pending = b""
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise NetError(NetErrorCode.TOO_LARGE, "the response is over the size cap", status=200)
        *lines, pending = (pending + chunk).split(b"\n")
        for line in lines:
            if _take_line(line.strip(), streamed):
                return streamed.payload()
    if _take_line(pending.strip(), streamed):
        return streamed.payload()
    raise NetError(NetErrorCode.BAD_RESPONSE, "the answer stopped before it finished", status=200)


def _take_line(line: bytes, streamed: _Streamed) -> bool:
    """One line of the stream; ``True`` at ``[DONE]`` (``:`` pings and other lines carry nothing)."""
    if not line.startswith(_DATA):
        return False
    data = line.removeprefix(_DATA).strip()
    if data == _DONE.encode():
        return True
    try:
        event = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise NetError(NetErrorCode.BAD_RESPONSE, "a piece of the answer is not JSON", status=200) from None
    if not isinstance(event, dict):
        raise NetError(NetErrorCode.BAD_RESPONSE, "a piece of the answer is not a JSON object", status=200)
    streamed.take(event)
    return False


def _chars(system: Sequence[str], messages: Sequence[Mapping[str, str]]) -> int:
    """The prompt's length in characters: at most one token each, the worst case when no counts come."""
    return sum(len(text) for text in system) + sum(len(m["content"]) for m in messages)


def _reply(payload: dict[str, object], *, worst_in: int, worst_out: int) -> HostReply:
    """The answer's text, why it stopped and its counts; ``BAD_RESPONSE`` for anything else."""
    choices = payload.get("choices")
    first = choices[0] if isinstance(choices, list) and choices else None
    message = first.get("message") if isinstance(first, dict) else None
    if not isinstance(first, dict) or not isinstance(message, dict):
        raise NetError(NetErrorCode.BAD_RESPONSE, "the answer has no message", status=200)
    content = message.get("content")
    if content is not None and not isinstance(content, str):
        raise NetError(NetErrorCode.BAD_RESPONSE, "the answer's text is not text", status=200)
    finish = first.get("finish_reason")
    stop = finish[:MAX_STOP_CHARS] if isinstance(finish, str) else "unknown"
    refused = message.get("refusal")
    if (isinstance(refused, str) and refused) or stop == _FILTERED:
        stop, content = REFUSAL, ""
    tokens_in, tokens_out, cached = _counts(payload.get("usage"), worst_in=worst_in, worst_out=worst_out)
    return HostReply(
        text=content or "",
        stop_reason=stop,
        input_tokens=tokens_in - cached,
        output_tokens=tokens_out,
        cache_read_tokens=cached,
    )


def _counts(usage: object, *, worst_in: int, worst_out: int) -> tuple[int, int, int]:
    """Tokens in, out and read from the cache; the worst case when the host sent no counts."""
    if usage is None:
        return worst_in, max(0, worst_out), 0
    if not isinstance(usage, dict):
        raise NetError(NetErrorCode.BAD_RESPONSE, "the answer's token counts are not usable", status=200)
    tokens_in = _count(usage.get("prompt_tokens"))
    tokens_out = _count(usage.get("completion_tokens"))
    details = usage.get("prompt_tokens_details")
    cached = _count(details.get("cached_tokens"), default=0) if isinstance(details, dict) else 0
    if cached > tokens_in:
        raise NetError(NetErrorCode.BAD_RESPONSE, "the answer's token counts are not usable", status=200)
    return tokens_in, tokens_out, cached


def _count(value: object, *, default: int | None = None) -> int:
    if value is None and default is not None:
        return default
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise NetError(NetErrorCode.BAD_RESPONSE, "the answer's token counts are not usable", status=200)
    return value
