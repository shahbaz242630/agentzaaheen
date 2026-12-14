"""The model doors stream an answer only while the dashboard chat listens (streamed chat).

- Nobody listening: each door asks exactly as before (no ``stream`` for Claude and the OpenAI door).
- Listening: Claude and the OpenAI door ask for a stream, pass each text piece on as it comes, and
  return the same whole reply (text, stop reason, counts) as an answer sent in one piece. Thinking
  pieces and refusals are never passed on. A stream cut off part way, or one that says ``error``, fails.
- The local model client passes on each piece it reads, and a server's one JSON answer as one piece.
- The listener belongs to the block that set it, and tool runs set nobody.

No real network: an ``httpx.MockTransport`` answers.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.net import (
    OPENAI_BASE,
    ClaudeClient,
    ClaudeReply,
    HostReply,
    ModelClient,
    NetError,
    NetErrorCode,
    OpenAIDoor,
)
from agentzaaheen.core.net.public import Resolver
from agentzaaheen.core.sdk import heard, listening, pieces_to, restarted

FAKE_KEY = "test-key-" + "k" * 24  # built here, never a real key
PINNED = frozenset({"claude-sonnet-5-5"})
TASK = [{"role": "user", "content": "How is the week going?"}]
SSE = {"Content-Type": "text/event-stream"}

Handler = Callable[[httpx.Request], httpx.Response]


class Ears:
    """A listener that writes down what it heard."""

    def __init__(self) -> None:
        self.pieces: list[str] = []
        self.restarts = 0

    def piece(self, text: str) -> None:
        self.pieces.append(text)

    def restart(self) -> None:
        self.restarts += 1


async def _key() -> SecretStr:
    return SecretStr(FAKE_KEY)


def _events(*events: dict[str, object], end: bytes = b"") -> bytes:
    lines = [f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events]
    return b"".join(lines) + end


CLAUDE_STREAM = _events(
    {"type": "message_start", "message": {"usage": {"input_tokens": 900, "cache_read_input_tokens": 40}}},
    {"type": "ping"},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "hmm"}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "s"}},
    {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Revenue "}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "is up."}},
    {"type": "content_block_stop", "index": 1},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 12}},
    {"type": "message_stop"},
)


def claude(handler: Handler, ears: Ears | None) -> ClaudeReply:
    async def run() -> ClaudeReply:
        async with ClaudeClient(_key, models=PINNED, transport=httpx.MockTransport(handler)) as c:
            with pieces_to(ears):
                return await c.message(
                    model="claude-sonnet-5-5", system=["Rules."], messages=TASK, max_tokens=400
                )

    return asyncio.run(run())


def test_claude_streams_only_while_the_chat_listens_and_returns_the_same_reply() -> None:
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=CLAUDE_STREAM, headers=SSE)

    ears = Ears()
    reply = claude(handler, ears)
    assert bodies[0]["stream"] is True
    assert ears.pieces == ["Revenue ", "is up."]  # never the thinking or the signature
    assert reply.text == "Revenue is up."  # the reply's own field
    assert reply.stop_reason == "end_turn"
    assert (reply.input_tokens, reply.output_tokens) == (900, 12)
    assert reply.cache_read_tokens == 40


def test_claude_with_nobody_listening_asks_for_one_answer_as_before() -> None:
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        whole = {
            "content": [{"type": "text", "text": "Whole."}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
        return httpx.Response(200, json=whole)

    ears = Ears()
    assert claude(handler, None).text == "Whole."
    assert "stream" not in bodies[0]
    assert claude(handler, ears).text == "Whole."  # a server that sent one JSON
    assert ears.pieces == []


def test_claude_refusal_comes_back_as_its_stop_reason() -> None:
    stream = _events(
        {"type": "message_start", "message": {"usage": {"input_tokens": 5}}},
        {"type": "message_delta", "delta": {"stop_reason": "refusal"}, "usage": {"output_tokens": 0}},
        {"type": "message_stop"},
    )
    reply = claude(lambda _r: httpx.Response(200, content=stream, headers=SSE), Ears())
    assert reply.stop_reason == "refusal"  # the gateway then says it declined


@pytest.mark.parametrize(
    ("stream", "code"),
    [
        (CLAUDE_STREAM.rsplit(b"event: message_stop", 1)[0], NetErrorCode.BAD_RESPONSE),  # cut off
        (_events({"type": "error", "error": {"type": "overloaded_error"}}), NetErrorCode.RATE_LIMITED),
        (_events({"type": "error", "error": {"type": "api_error"}}), NetErrorCode.SERVER_ERROR),
        (b"data: not json\n\n", NetErrorCode.BAD_RESPONSE),
        (b"data: [1]\n\n", NetErrorCode.BAD_RESPONSE),
    ],
    ids=["cut_off", "busy", "error", "not_json", "not_object"],
)
def test_claude_stream_that_breaks_fails_with_a_code(stream: bytes, code: NetErrorCode) -> None:
    with pytest.raises(NetError) as caught:
        claude(lambda _r: httpx.Response(200, content=stream, headers=SSE), Ears())
    assert caught.value.net_code is code


def test_claude_stream_cap_counts_the_bytes() -> None:
    async def run() -> None:
        handler = httpx.MockTransport(lambda _r: httpx.Response(200, content=CLAUDE_STREAM, headers=SSE))
        async with ClaudeClient(_key, models=PINNED, transport=handler, max_response_bytes=100) as c:
            with pieces_to(Ears()):
                await c.message(model="claude-sonnet-5-5", system=[], messages=TASK, max_tokens=10)

    with pytest.raises(NetError) as caught:
        asyncio.run(run())
    assert caught.value.net_code is NetErrorCode.TOO_LARGE


# ---------------------------------------------------------------- the OpenAI door


def _public() -> Resolver:
    async def resolver(host: str) -> Sequence[str]:
        return ["104.16.0.1"]

    return resolver


def _chunk(content: str | None = None, *, finish: str | None = None, **delta: object) -> bytes:
    said = dict(delta)
    if content is not None:
        said["content"] = content
    event = {"choices": [{"delta": said, "finish_reason": finish}]}
    return f"data: {json.dumps(event)}\n\n".encode()


USAGE = {"prompt_tokens": 100, "completion_tokens": 9, "prompt_tokens_details": {"cached_tokens": 10}}
OPENAI_STREAM = (
    b": keep-alive\n\n"
    + _chunk(role="assistant")
    + _chunk("MRR ")
    + _chunk("is up.")
    + _chunk(finish="stop")
    + f"data: {json.dumps({'choices': [], 'usage': USAGE})}\n\n".encode()
    + b"data: [DONE]\n\n"
)


def openai(handler: Handler, ears: Ears | None, base: str = OPENAI_BASE) -> HostReply:
    async def run() -> HostReply:
        door = OpenAIDoor(
            base,
            trust="cloud",
            models=frozenset({"gpt-model"}),
            key=_key,
            resolver=_public(),
            transport=httpx.MockTransport(handler),
        )
        async with door:
            with pieces_to(ears):
                return await door.message(model="gpt-model", system=["Rules."], messages=TASK, max_tokens=400)

    return asyncio.run(run())


def test_the_openai_door_streams_only_while_the_chat_listens() -> None:
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=OPENAI_STREAM, headers=SSE)

    ears = Ears()
    reply = openai(handler, ears)
    assert bodies[0]["stream"] is True
    assert bodies[0]["stream_options"] == {"include_usage": True}
    assert ears.pieces == ["MRR ", "is up."]
    assert reply.text == "MRR is up."
    assert reply.stop_reason == "stop"
    assert (reply.input_tokens, reply.cache_read_tokens) == (90, 10)


def test_the_openai_door_with_nobody_listening_is_unchanged() -> None:
    bodies: list[dict[str, object]] = []
    whole = {"choices": [{"message": {"content": "Whole."}, "finish_reason": "stop"}], "usage": USAGE}

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=whole)

    assert openai(handler, None).text == "Whole."
    assert bodies[0]["stream"] is False
    assert "stream_options" not in bodies[0]


def test_a_streamed_refusal_is_never_passed_on_and_comes_back_as_refusal() -> None:
    stream = _chunk(refusal="I can't help with that.") + _chunk(finish="stop") + b"data: [DONE]\n\n"
    ears = Ears()
    reply = openai(lambda _r: httpx.Response(200, content=stream, headers=SSE), ears)
    assert ears.pieces == []
    assert (reply.stop_reason, reply.text) == ("refusal", "")


def test_a_streamed_answer_with_no_counts_is_counted_at_its_worst_case() -> None:
    stream = _chunk("Hi.") + _chunk(finish="stop") + b"data: [DONE]\n\n"
    reply = openai(lambda _r: httpx.Response(200, content=stream, headers=SSE), Ears())
    assert reply.output_tokens == 400  # every token allowed out


@pytest.mark.parametrize(
    ("stream", "code"),
    [
        (_chunk("cut ") + _chunk("off"), NetErrorCode.BAD_RESPONSE),
        (b'data: {"error": {"message": "boom"}}\n\n', NetErrorCode.SERVER_ERROR),
        (b"data: nope\n\n", NetErrorCode.BAD_RESPONSE),
        (b'data: "text"\n\n', NetErrorCode.BAD_RESPONSE),
        (OPENAI_STREAM.replace(b"data: [DONE]\n\n", b"") * 30_000, NetErrorCode.TOO_LARGE),
    ],
    ids=["cut_off", "error", "not_json", "not_object", "too_large"],
)
def test_an_openai_stream_that_breaks_fails_with_a_code(stream: bytes, code: NetErrorCode) -> None:
    with pytest.raises(NetError) as caught:
        openai(lambda _r: httpx.Response(200, content=stream, headers=SSE), Ears())
    assert caught.value.net_code is code


def test_a_done_line_without_a_trailing_newline_still_ends_the_answer() -> None:
    stream = _chunk("Last.") + b"data: [DONE]"
    assert openai(lambda _r: httpx.Response(200, content=stream, headers=SSE), Ears()).text == "Last."


# ---------------------------------------------------------------- the local model client


def local(handler: Handler, ears: Ears | None) -> str:
    async def run() -> str:
        async with ModelClient(
            "http://127.0.0.1:8080", model="gemma", transport=httpx.MockTransport(handler)
        ) as c:
            with pieces_to(ears):
                return await c.chat(TASK, max_tokens=100, temperature=0.2)

    return asyncio.run(run())


def test_the_local_model_passes_each_piece_on_as_it_reads_it() -> None:
    stream = _chunk(role="assistant") + _chunk("All ") + _chunk("green.") + b"data: [DONE]\n\n"
    ears = Ears()
    answer = local(lambda _r: httpx.Response(200, content=stream, headers=SSE), ears)
    assert (answer, ears.pieces) == ("All green.", ["All ", "green."])


def test_a_local_server_that_sends_one_answer_is_one_piece() -> None:
    whole = {"choices": [{"message": {"content": "One go."}}]}
    ears = Ears()
    assert local(lambda _r: httpx.Response(200, json=whole), ears) == "One go."
    assert ears.pieces == ["One go."]
    assert local(lambda _r: httpx.Response(200, json=whole), None) == "One go."  # nobody: nothing heard


# ---------------------------------------------------------------- the listener itself


def test_the_listener_belongs_to_its_block_and_empty_pieces_are_dropped() -> None:
    ears = Ears()
    assert not listening()
    heard("nobody hears this")
    restarted()
    with pieces_to(ears):
        assert listening()
        heard("one")
        heard("")
        restarted()
        with pieces_to(None):  # a tool runs: nobody listens
            assert not listening()
            heard("tool text")
        heard("two")
    assert not listening()
    assert (ears.pieces, ears.restarts) == (["one", "two"], 1)
