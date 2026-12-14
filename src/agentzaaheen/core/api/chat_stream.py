"""The chat's answer as it is written: Server-Sent Events on the chat's own routes (streamed chat).

A question asked with ``Accept: text/event-stream`` is answered as a stream on
the same address (``/api/chat``, ``/api/workspaces/{slug}/chat``), after the
same checks as a plain question (our page only, the workspace's walls, a key
pasted by mistake, the model being set up). A refusal there is still a plain
HTTP error. Once the stream is open, these events come, each one a JSON object:

- ``start``: ``{"model_id", "chat"}`` (``chat`` is ``board`` or the workspace's slug);
- ``delta``: ``{"text"}``, the next piece of the answer as the model writes it;
- ``reset``: ``{}``, the text so far was not the answer (the model asked for a tool); clear it;
- ``done``: the whole answer exactly as the plain route returns it (``ChatAnswer``: the checked text,
  what it used, its Deny/Allow cards). The page shows this text in place of the pieces;
- ``error``: ``{"code", "status"}``, the same codes as the plain route's HTTP errors (``chat.stopped``
  after Stop, ``model.customer_data``, ``net.timeout``, ...); ``code`` is ``null`` for an
  unexpected failure.

``done`` or ``error`` is always last. While nothing else is sent (the documents
being searched, the question waiting its turn, a CPU reading the prompt) a
comment line goes every :data:`HEARTBEAT_S` seconds, so a proxy never sees a
silent request (Cloudflare cuts one after about 100 seconds).

What is streamed is only a preview of the model's words: a tool block and
anything after it are held back, and so is anything past the answer's length
limit. The answer that counts is the one in ``done``, checked and kept by the
chat exactly as before; it is kept once, also when the page goes away part
way (the answer runs as its own task and finishes without it).

Nothing here logs the question or the answer: the closing line has counts only.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from typing import Literal

from fastapi import HTTPException

from agentzaaheen.core.api.views import ChatAnswer
from agentzaaheen.core.llm_gateway import MAX_ANSWER_CHARS
from agentzaaheen.core.sdk import error_type, get_logger, say

STREAM_TYPE = "text/event-stream"
HEARTBEAT_S = 10.0  # well under Cloudflare's ~100 s, and under the 15 s the page may expect
HEARTBEAT = b": still working\n\n"
FENCE = "```"  # a tool block starts with one (``core.llm_gateway.tools``); never shown as it is written
STREAM_HEADERS = {"X-Accel-Buffering": "no"}  # a proxy that buffers would hold the pieces back

EventName = Literal["start", "delta", "reset", "done", "error"]


def wants_stream(accept: str | None) -> bool:
    """Whether the page asked for the answer as a stream."""
    return accept is not None and STREAM_TYPE in accept


def sse(event: EventName, data: Mapping[str, object]) -> bytes:
    """One event as Server-Sent Events: its name, then its JSON on one ``data:`` line."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n".encode()


def _visible(text: str) -> str:
    """What of one model reply may be shown while it is written: up to a tool block, within the limit."""
    shown = text.lstrip()
    fence = shown.find(FENCE)
    shown = shown[:fence] if fence >= 0 else shown.rstrip("`")  # a ` or `` may become a fence
    return shown[: MAX_ANSWER_CHARS - 1]


class AnswerStream:
    """Hears one answer's pieces (``core.sdk.PieceListener``) and queues them as events for the page."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[tuple[EventName, dict[str, object]] | None] = asyncio.Queue()
        self.deltas = 0  # counts for the closing line, never the words
        self.resets = 0
        self.stopped = False
        self._reply = ""  # the model reply being written now
        self._shown = 0  # how much of it the page has
        self._held = False  # a tool block began, or the limit was reached: nothing more of this reply

    def piece(self, text: str) -> None:
        """The next piece of the reply: the part the page may see now goes as a ``delta``."""
        if self._held:
            return
        self._reply += text
        visible = _visible(self._reply)
        if len(visible) > self._shown:
            self.queue.put_nowait(("delta", {"text": visible[self._shown :]}))
            self.deltas += 1
            self._shown = len(visible)
        self._held = FENCE in self._reply or self._shown >= MAX_ANSWER_CHARS - 1

    def restart(self) -> None:
        """A new model reply starts: the page clears what the earlier one showed, if it showed anything."""
        if self._shown:
            self.queue.put_nowait(("reset", {}))
            self.resets += 1
        self._reply, self._shown, self._held = "", 0, False

    def end(self, *, stopped: bool) -> None:
        """The answer is over (``stopped``: by Stop); the last event can now be sent."""
        self.stopped = stopped
        self.queue.put_nowait(None)


def outcome(task: asyncio.Task[ChatAnswer], *, stopped: bool) -> tuple[EventName, dict[str, object]]:
    """The last event for a finished answer: ``done`` with the answer, or ``error`` with its code."""
    if task.cancelled():
        return "error", {"code": "chat.stopped" if stopped else None, "status": 409 if stopped else 500}
    failure = task.exception()
    if failure is None:
        return "done", task.result().model_dump(mode="json")
    if isinstance(failure, HTTPException) and isinstance(failure.detail, str):
        return "error", {"code": failure.detail, "status": failure.status_code}
    return "error", {"code": None, "status": 500}


async def events(
    task: asyncio.Task[ChatAnswer], stream: AnswerStream, start: Mapping[str, object]
) -> AsyncIterator[bytes]:
    """The stream the page reads: ``start``, the pieces with heartbeats between, then ``done`` or ``error``.

    If the page goes away part way this simply stops; the answer's own task goes on and is kept.
    """
    log = get_logger("agentzaaheen.api")
    ended = "left"  # the page went away before the end
    try:
        yield sse("start", start)
        while True:
            try:
                item = await asyncio.wait_for(stream.queue.get(), HEARTBEAT_S)
            except TimeoutError:
                yield HEARTBEAT
                continue
            if item is None:
                break
            yield sse(*item)
        last, data = outcome(task, stopped=stream.stopped)
        ended = last if data.get("code") != "chat.stopped" else "stopped"
        yield sse(last, data)
    finally:
        say(
            log,
            "chat_stream_closed",
            workspace=str(start.get("chat")),
            outcome=ended,
            count=stream.deltas,
            entries=stream.resets,
        )


def unexpected(task: asyncio.Task[ChatAnswer]) -> None:
    """Log an answer that failed in a way no code was given for (its kind only, never its words)."""
    if task.cancelled():
        return
    failure = task.exception()  # read here, so it is never "never retrieved" when the page left
    if failure is not None and not isinstance(failure, HTTPException):
        say(get_logger("agentzaaheen.api"), "chat_answer_failed", reason=error_type(failure))
