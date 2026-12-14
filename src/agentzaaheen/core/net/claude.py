"""The one door to Claude: a Messages API request to api.anthropic.com, nothing else (ADR-033).

Every Claude call in Agent Zaaheen goes through :class:`ClaudeClient`, and only after
the gateway's ``ModelGate`` has cleared it (level, customer data, spend caps).
The client:

- talks only to ``https://api.anthropic.com`` (fixed: no other host, no plain
  http, no redirects, no proxy settings from the environment);
- sends only the pinned model ids it was given;
- asks for the key once per call (the broker opens it; this module never
  can) and keeps no copy;
- caps the answer's size and returns the text plus the API's own token
  counts, which is what the spend caps are worked out from;
- is never retried: a retry costs credit, and a run that could not reach
  Claude is marked "did not run" instead;
- fails with a code and the HTTP status only, never the prompt, the answer
  or the key.

The API version is ``2026-10-21``, which refuses sampling settings such as
``temperature``, so none are sent. Opus 5.5 always thinks; its thinking
blocks come back empty and are ignored, and their tokens are counted in
``output_tokens`` (billed as output).

While the dashboard chat streams an answer to the page (``core.sdk.listening``),
the request asks for Claude's stream (``"stream": true``): each text piece is
passed to ``core.sdk.heard`` as it comes, thinking pieces are skipped, and the
reply returned is the same as a whole answer's (text, stop reason, the API's
counts from ``message_start`` and ``message_delta``). A stream that stops
before ``message_stop`` is refused, never half-used; an ``error`` event in it
is a failure like an HTTP error. A server that answers with one JSON reply is
accepted too. Nobody listening: nothing is streamed, exactly as before.
"""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from types import TracebackType
from typing import Self

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net.client import decode_object, read_capped
from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.sdk import elapsed_ms, get_logger, heard, listening, say, span

CLAUDE_HOST = "api.anthropic.com"
MESSAGES_PATH = "/v1/messages"
API_VERSION = "2026-10-21"
_OPERATION = f"POST {MESSAGES_PATH}"
_AUTH = frozenset({401, 403})
_BUSY = frozenset({429, 529})
_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
STREAM_TYPE = "text/event-stream"
_DATA = b"data:"
_BUSY_ERRORS = frozenset({"overloaded_error", "rate_limit_error"})

KeySource = Callable[[], Awaitable[SecretStr]]


@dataclass(frozen=True)
class ClaudeReply:
    """Claude's answer text and what the call used, as the API counted it."""

    text: str
    stop_reason: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_5m_tokens: int
    cache_write_1h_tokens: int


class ClaudeClient:
    """Sends one Messages request at a time to Claude, for the pinned models only."""

    def __init__(  # each is a separate, explicit knob
        self,
        key: KeySource,
        *,
        models: frozenset[str],
        timeout_s: float = 300.0,
        max_response_bytes: int = 4 * 1024 * 1024,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not models:
            raise NetError(NetErrorCode.BLOCKED, "the Claude client needs its pinned model ids")
        self._key = key
        self._models = models
        self._limit = max_response_bytes
        self._http = httpx.AsyncClient(
            base_url=f"https://{CLAUDE_HOST}",
            headers={"Accept": "application/json", "anthropic-version": API_VERSION},
            timeout=httpx.Timeout(timeout_s, connect=10.0),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
        self._log = get_logger("agentzaaheen.net.claude", host=CLAUDE_HOST)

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
    ) -> ClaudeReply:
        """Ask ``model`` once. ``system`` is the fixed prefix (role pack, rules), sent so it can be cached."""
        if model not in self._models:
            raise NetError(NetErrorCode.BLOCKED, "that model id is not pinned for this client")
        if effort is not None and effort not in _EFFORTS:
            raise NetError(NetErrorCode.BLOCKED, "that effort level does not exist")
        body = _body(model, system, messages, max_tokens, effort)
        if listening():  # the chat shows this answer as it is written
            body["stream"] = True
        started = time.monotonic()
        try:
            with span(f"POST {CLAUDE_HOST}", kind="client", attributes={"server.address": CLAUDE_HOST}):
                reply = await self._ask(body)
                say(self._log, "claude_answered", model=model, duration_ms=elapsed_ms(started))
                return reply
        except NetError as exc:
            say(
                self._log,
                "claude_call_failed",
                model=model,
                source="anthropic",
                code=exc.net_code.value,
                status=exc.status,
            )
            raise exc.at(_OPERATION, 1, 1) from None

    async def _ask(self, body: dict[str, object]) -> ClaudeReply:
        key = await self._key()
        headers = {"x-api-key": key.get_secret_value()}
        try:
            async with self._http.stream("POST", MESSAGES_PATH, json=body, headers=headers) as response:
                _refuse(response.status_code)
                if response.headers.get("Content-Type", "").startswith(STREAM_TYPE):
                    return _reply(await _read_stream(response, self._limit))
                raw = await read_capped(response, self._limit)
        except httpx.TimeoutException:
            raise NetError(NetErrorCode.TIMEOUT, "Claude took too long") from None
        except httpx.TransportError:
            raise NetError(NetErrorCode.UNAVAILABLE, "could not reach Claude") from None
        finally:
            del headers, key
        return _reply(decode_object(raw))


def _body(
    model: str,
    system: Sequence[str],
    messages: Sequence[Mapping[str, str]],
    max_tokens: int,
    effort: str | None,
) -> dict[str, object]:
    blocks: list[dict[str, object]] = [{"type": "text", "text": text} for text in system if text]
    if blocks:
        blocks[-1]["cache_control"] = {"type": "ephemeral"}  # the prefix up to here can be cached
    body: dict[str, object] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
    }
    if blocks:
        body["system"] = blocks
    if effort is not None:
        body["output_config"] = {"effort": effort}
    return body


class _Streamed:
    """A streamed reply put back together: its text, its counts so far, and whether it finished."""

    def __init__(self) -> None:
        self.text: list[str] = []
        self.usage: dict[str, object] = {}
        self.stop: object = None
        self.finished = False

    def take(self, event: dict[str, object]) -> None:
        """Add one event of the stream (``ping`` and the block starts and stops carry nothing we use)."""
        kind = event.get("type")
        if kind == "error":
            error = event.get("error")
            busy = isinstance(error, dict) and error.get("type") in _BUSY_ERRORS
            code = NetErrorCode.RATE_LIMITED if busy else NetErrorCode.SERVER_ERROR
            raise NetError(code, "Claude stopped the answer with an error", status=200)
        if kind == "message_start":
            message = event.get("message")
            usage = message.get("usage") if isinstance(message, dict) else None
            if isinstance(usage, dict):
                self.usage.update(usage)
        elif kind == "content_block_delta":
            delta = event.get("delta")
            said = isinstance(delta, dict) and delta.get("type") == "text_delta"
            text = delta.get("text") if said and isinstance(delta, dict) else None
            if isinstance(text, str):  # thinking and signature pieces are never shown
                self.text.append(text)
                heard(self.text[-1])  # to the chat's page as it is written (never logged)
        elif kind == "message_delta":
            delta, usage = event.get("delta"), event.get("usage")
            if isinstance(delta, dict) and "stop_reason" in delta:
                self.stop = delta["stop_reason"]
            if isinstance(usage, dict):
                self.usage.update(usage)  # counts here are the running totals
        elif kind == "message_stop":
            self.finished = True

    def payload(self) -> dict[str, object]:
        """The reply as a whole Messages answer, for the same checks as an answer sent in one piece."""
        if not self.finished:
            raise NetError(NetErrorCode.BAD_RESPONSE, "the answer stopped before it finished", status=200)
        content = [{"type": "text", "text": "".join(self.text)}]
        return {"content": content, "usage": self.usage, "stop_reason": self.stop}


async def _read_stream(response: httpx.Response, limit: int) -> dict[str, object]:
    """Read Claude's event stream to its end; over ``limit`` bytes or cut off part way is refused."""
    streamed = _Streamed()
    pending = b""
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise NetError(NetErrorCode.TOO_LARGE, "the response is over the size cap", status=200)
        *lines, pending = (pending + chunk).split(b"\n")
        for line in lines:
            _take_line(line.strip(), streamed)
    _take_line(pending.strip(), streamed)
    return streamed.payload()


def _take_line(line: bytes, streamed: _Streamed) -> None:
    """One line of the stream: only ``data:`` lines carry an event (``event:`` names it again)."""
    if not line.startswith(_DATA):
        return
    try:
        event = json.loads(line.removeprefix(_DATA).strip())
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise NetError(NetErrorCode.BAD_RESPONSE, "a piece of the answer is not JSON", status=200) from None
    if not isinstance(event, dict):
        raise NetError(NetErrorCode.BAD_RESPONSE, "a piece of the answer is not a JSON object", status=200)
    streamed.take(event)


def _refuse(status: int) -> None:
    if status == 200:  # only a plain OK carries a body we trust
        return
    if 300 <= status < 400:  # the 3xx range
        raise NetError(NetErrorCode.BLOCKED, "redirects are never followed", status=status)
    if status in _AUTH:
        raise NetError(NetErrorCode.AUTH, "Claude refused the key", status=status)
    if status in _BUSY:
        raise NetError(NetErrorCode.RATE_LIMITED, "Claude is busy or rate-limited us", status=status)
    if status >= 500:  # the server's own errors
        raise NetError(NetErrorCode.SERVER_ERROR, "Claude had an error", status=status)
    raise NetError(NetErrorCode.CLIENT_ERROR, "Claude refused the request", status=status)


def _reply(payload: dict[str, object]) -> ClaudeReply:
    content, usage, stop = payload.get("content"), payload.get("usage"), payload.get("stop_reason")
    if not isinstance(content, list) or not isinstance(usage, dict) or not isinstance(stop, str):
        raise NetError(NetErrorCode.BAD_RESPONSE, "the answer is not a Messages reply", status=200)
    text = "".join(
        str(block["text"])
        for block in content
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
    )
    written = usage.get("cache_creation")
    by_ttl = written if isinstance(written, dict) else {}
    write_5m = _count(by_ttl, "ephemeral_5m_input_tokens")
    write_1h = (
        _count(by_ttl, "ephemeral_1h_input_tokens")
        if by_ttl
        else _count(usage, "cache_creation_input_tokens")  # no split given: priced at the dearer 1-hour rate
    )
    return ClaudeReply(
        text=text,
        stop_reason=stop[:40],
        input_tokens=_count(usage, "input_tokens", required=True),
        output_tokens=_count(usage, "output_tokens", required=True),
        cache_read_tokens=_count(usage, "cache_read_input_tokens"),
        cache_write_5m_tokens=write_5m,
        cache_write_1h_tokens=write_1h,
    )


def _count(usage: Mapping[str, object], name: str, *, required: bool = False) -> int:
    value = usage.get(name)
    if value is None and not required:
        return 0
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise NetError(NetErrorCode.BAD_RESPONSE, "the answer's token counts are not usable", status=200)
    return value
