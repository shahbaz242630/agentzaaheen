"""The chat's answer as it is written: Server-Sent Events on the chat's own routes (streamed chat).

- Asked with ``Accept: text/event-stream``: ``start``, the pieces as ``delta``, then ``done`` carrying
  exactly what the plain route returns; a reply that asked for a tool is taken back with ``reset``.
- Everything that refused a question before still refuses it first, as a plain HTTP error: a key
  pasted by mistake, another site, a cloud model not set up. The model gate refuses before any door
  is opened, and the stream says so with the same code.
- A heartbeat goes while nothing else does; Stop ends a stream part way with ``chat.stopped``;
  a page that goes away does not stop the answer, which is kept once.
- The page sees only a preview while it is written: a tool block is held back, and the length limit
  applies; ``done`` carries the checked answer.
- Log lines carry counts, never the question or the answer.

Fakes stand in for the models and the records; the app is driven over ASGI with no server.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, chat_stream, create_app
from agentzaaheen.core.api.app import ChatBackend, CloudState
from agentzaaheen.core.api.chat_stream import HEARTBEAT, STREAM_TYPE, AnswerStream, sse, wants_stream
from agentzaaheen.core.llm_gateway import (
    CLAUDE_CHAT,
    MAX_ANSWER_CHARS,
    ChatReply,
    Exchange,
    FactChat,
    GatedCloudModel,
    MemoryBook,
    SpendLedger,
    Tool,
)
from agentzaaheen.core.llm_gateway.chat import ACTED
from agentzaaheen.core.sdk import SourceError, SourceErrorCode, heard, install_log_sink, restarted
from tests.unit.test_api_chat import NOW, OURS, QUESTION
from tests.unit.test_api_chat_allow import FakeAllow, LinkingAllow
from tests.unit.test_api_chat_allow import client as allowing
from tests.unit.test_api_chat_records import FakeRecords
from tests.unit.test_cloud_chat_model import DEC, FakeDoor, gate_of

BASE = "http://127.0.0.1"
ZAAHEEN = "/api/workspaces/zaaheen/chat"
BOARD = "/api/chat"
STREAMED = {**OURS, "Accept": STREAM_TYPE}
SECRET_QUESTION = "How is revenue for example-customer-words?"

Event = tuple[str, Any]


def parse(raw: bytes) -> list[Event]:
    """The events of a stream, in order; a heartbeat is ``("heartbeat", None)``."""
    found: list[Event] = []
    for block in raw.decode().split("\n\n"):
        if not block:
            continue
        if block.startswith(":"):
            found.append(("heartbeat", None))
            continue
        name, data = block.split("\n", 1)
        found.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return found


class PiecesChat:
    """A chat backend whose model writes its answer in pieces (as ``core.net`` passes them on)."""

    model_id = "local-gemma"

    def __init__(self, pieces: Sequence[str] = ("MRR ", "is up."), answer: str = "MRR is up.") -> None:
        self.pieces = pieces
        self.answer = answer
        self.error: BaseException | None = None
        self.release: asyncio.Event | None = None  # set: the model waits here before its last piece
        self.started = 0
        self.cancelled = 0

    async def ask(
        self,
        question: str,
        facts: str,
        workspace: str | None = None,
        history: Sequence[Exchange] = (),
        *,
        documents: str = "",
    ) -> ChatReply:
        self.started += 1
        restarted()
        for piece in self.pieces:
            heard(piece)
        if self.release is not None:
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        if self.error is not None:
            raise self.error
        return ChatReply(self.answer)


def app_with(chat: ChatBackend, records: FakeRecords | None = None, **parts: Any) -> FastAPI:
    return create_app(SamplePortfolio(NOW), chat=chat, chats=records, **parts)


def asked(app: FastAPI, path: str = ZAAHEEN, question: Mapping[str, str] = QUESTION) -> httpx.Response:
    with TestClient(app, base_url=BASE) as c:
        response: httpx.Response = c.post(path, json=question, headers=STREAMED)
        return response


class Wire:
    """One streamed question over raw ASGI, read piece by piece as the server sends it; it can hang up."""

    def __init__(self, app: FastAPI, path: str = ZAAHEEN, question: Mapping[str, str] = QUESTION) -> None:
        self.app = app
        self.path = path
        self.body = json.dumps(question).encode()
        self.status: int | None = None
        self.chunks: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.gone = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self.task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        sent = False

        async def receive() -> dict[str, object]:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": self.body, "more_body": False}
            await self.gone.wait()
            return {"type": "http.disconnect"}

        async def send(message: Mapping[str, Any]) -> None:
            if message["type"] == "http.response.start":
                self.status = message["status"]
            elif message["type"] == "http.response.body":
                if message.get("body"):
                    await self.chunks.put(message["body"])
                if not message.get("more_body", False):
                    await self.chunks.put(None)

        headers = [(k.lower().encode(), v.encode()) for k, v in STREAMED.items()]
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": self.path,
            "raw_path": self.path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"127.0.0.1"), (b"content-type", b"application/json"), *headers],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 80),
        }
        try:
            await self.app(scope, receive, send)
        finally:
            await self.chunks.put(None)

    async def until(self, name: str) -> list[Event]:
        """Read events until one named ``name`` came (2 s at most, so a broken stream fails, never hangs)."""
        seen: list[Event] = []
        while not any(event == name for event, _ in seen):
            chunk = await asyncio.wait_for(self.chunks.get(), timeout=2)
            assert chunk is not None, f"the stream ended before {name}: {seen}"
            seen += parse(chunk)
        return seen

    async def rest(self) -> list[Event]:
        seen: list[Event] = []
        while (chunk := await asyncio.wait_for(self.chunks.get(), timeout=2)) is not None:
            seen += parse(chunk)
        return seen


async def until(check: Callable[[], bool]) -> None:
    for _ in range(400):
        if check():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("never happened")


# ---------------------------------------------------------------- the events


def test_a_streamed_answer_is_start_pieces_then_done_exactly_as_the_plain_route() -> None:
    records = FakeRecords()
    app = app_with(PiecesChat(), records)
    response = asked(app)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(STREAM_TYPE)
    assert response.headers["cache-control"] == "no-store"
    events = parse(response.content)
    assert events[0] == ("start", {"model_id": "local-gemma", "chat": "zaaheen"})
    assert events[1:3] == [("delta", {"text": "MRR "}), ("delta", {"text": "is up."})]
    plain = TestClient(app_with(PiecesChat()), base_url=BASE).post(ZAAHEEN, json=QUESTION, headers=OURS)
    assert events[3:] == [("done", plain.json())]
    assert [kept[2] for kept in records.kept] == ["MRR is up."]  # kept once, the checked answer


def test_the_boards_chat_streams_too_and_names_itself() -> None:
    events = parse(asked(app_with(PiecesChat()), BOARD).content)
    assert events[0] == ("start", {"model_id": "local-gemma", "chat": "board"})
    assert events[-1][0] == "done"


def test_without_the_stream_header_the_route_answers_plain_json_as_before() -> None:
    response = TestClient(app_with(PiecesChat()), base_url=BASE).post(ZAAHEEN, json=QUESTION, headers=OURS)
    assert response.headers["content-type"] == "application/json"
    assert response.json()["answer"] == "MRR is up."


def test_a_failed_answer_ends_with_the_same_code_as_the_plain_route() -> None:
    chat = PiecesChat()
    chat.error = SourceError(SourceErrorCode.UNAVAILABLE, "down")
    events = parse(asked(app_with(chat)).content)
    assert events[-1] == ("error", {"code": "source.unavailable", "status": 502})
    chat.error = SourceError(SourceErrorCode.REFUSED, "gate", detail_code="model.use_cap_reached")
    assert parse(asked(app_with(chat)).content)[-1] == (
        "error",
        {"code": "model.use_cap_reached", "status": 409},
    )


def test_an_unexpected_failure_ends_with_no_code_and_a_line_with_its_kind_only() -> None:
    chat = PiecesChat()
    chat.error = RuntimeError(SECRET_QUESTION)
    said: list[dict[str, object]] = []
    install_log_sink(lambda line: said.append(dict(line)))
    try:
        events = parse(asked(app_with(chat), question={**QUESTION, "question": SECRET_QUESTION}).content)
    finally:
        install_log_sink(None)
    assert events[-1] == ("error", {"code": None, "status": 500})
    failed = [line for line in said if line.get("event") == "chat_answer_failed"]
    assert [line["reason"] for line in failed] == ["RuntimeError"]
    assert SECRET_QUESTION not in json.dumps(said)  # never the question, in any line


# ---------------------------------------------------------------- refused before anything is streamed


def test_a_pasted_key_is_refused_before_any_stream_or_model() -> None:
    chat = PiecesChat()
    pasted = {**QUESTION, "question": "my key is sk-ant-api03-" + "k" * 40}
    response = asked(app_with(chat), question=pasted)
    assert (response.status_code, response.json()) == (422, {"detail": "chat.key_in_question"})
    assert chat.started == 0


def test_another_sites_stream_is_refused() -> None:
    with TestClient(app_with(PiecesChat()), base_url=BASE) as c:
        response = c.post(ZAAHEEN, json=QUESTION, headers={"Accept": STREAM_TYPE})
    assert response.status_code == 403


def test_a_model_that_is_not_connected_is_a_plain_error() -> None:
    response = asked(app_with(PiecesChat()), question={**QUESTION, "model_id": "cloud-claude"})
    assert (response.status_code, response.json()) == (503, {"detail": "chat.not_connected"})


class GatedClouds:
    """Claude on the real chat and model gate, with no customer-name list (so the gate refuses)."""

    def __init__(self) -> None:
        self.door = FakeDoor()
        ledger = SpendLedger(MemoryBook(), clock=lambda: DEC)

        async def gate() -> Any:
            return gate_of(None, ledger)

        self.chat = FactChat(GatedCloudModel(gate, self.door.opener, CLAUDE_CHAT), "cloud-claude")

    def offers(self) -> frozenset[str]:
        return frozenset({"cloud-claude"})

    async def state(self, model_id: str) -> CloudState:
        return CloudState(provider="anthropic", key_saved=True, accepted=True)

    def backend(self, model_id: str) -> ChatBackend:
        return self.chat

    async def accept(self, model_id: str) -> bool:
        return True


def test_the_model_gate_refuses_before_any_door_is_opened_and_the_stream_says_why() -> None:
    clouds = GatedClouds()
    records = FakeRecords()
    app = app_with(PiecesChat(), records, cloud=clouds)
    events = parse(asked(app, question={**QUESTION, "model_id": "cloud-claude"}).content)
    assert [name for name, _ in events] == ["start", "error"]  # no piece of anything
    assert events[-1] == ("error", {"code": "model.customer_data", "status": 409})
    assert clouds.door.opened == 0  # no request to the provider, streamed or not
    assert records.kept == []


# ---------------------------------------------------------------- heartbeat, Stop, the page going away


def test_a_heartbeat_goes_while_the_model_is_still_thinking(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_stream, "HEARTBEAT_S", 0.01)
    chat = PiecesChat(pieces=())
    chat.release = asyncio.Event()

    async def scenario() -> list[Event]:
        wire = Wire(app_with(chat))
        wire.start()
        seen = await wire.until("heartbeat")
        assert chat.release is not None
        chat.release.set()
        return seen + await wire.rest()

    events = asyncio.run(scenario())
    names = [name for name, _ in events]
    assert names[0] == "start"
    assert "heartbeat" in names
    assert names[-1] == "done"
    assert HEARTBEAT.startswith(b":")  # a comment line: every reader of the stream skips it


def test_stop_ends_a_stream_part_way_keeps_nothing_and_frees_the_turn() -> None:
    chat = PiecesChat(pieces=("Half an ",))
    chat.release = asyncio.Event()
    records = FakeRecords()
    app = app_with(chat, records)

    async def scenario() -> tuple[list[Event], httpx.Response, httpx.Response]:
        wire = Wire(app)
        wire.start()
        seen = await wire.until("delta")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as c:
            stopped = await c.post(f"{ZAAHEEN}/stop", json={}, headers=OURS)
            rest = await wire.rest()
            chat.release = None
            nxt = await c.post(ZAAHEEN, json={**QUESTION, "question": "next"}, headers=OURS)
        return seen + rest, stopped, nxt

    events, stopped, nxt = asyncio.run(scenario())
    assert stopped.json() == {"stopped": 1}
    assert events[-1] == ("error", {"code": "chat.stopped", "status": 409})
    assert chat.cancelled == 1  # the model call itself was ended
    assert nxt.status_code == 200
    assert [kept[1] for kept in records.kept] == ["next"]  # the stopped question was never kept


def test_a_page_that_goes_away_part_way_still_gets_its_answer_kept_once() -> None:
    chat = PiecesChat(pieces=("Part ",), answer="Part of it, then all of it.")
    chat.release = asyncio.Event()
    records = FakeRecords()
    app = app_with(chat, records)
    said: list[dict[str, object]] = []

    async def scenario() -> None:
        wire = Wire(app)
        wire.start()
        await wire.until("delta")
        wire.gone.set()  # the page closed, or the network dropped
        assert wire.task is not None
        await asyncio.wait_for(wire.task, timeout=2)
        assert chat.release is not None
        chat.release.set()
        await until(lambda: len(records.kept) == 1)
        await asyncio.sleep(0.02)  # nothing more is kept after

    install_log_sink(lambda line: said.append(dict(line)))
    try:
        asyncio.run(scenario())
    finally:
        install_log_sink(None)
    assert [kept[2] for kept in records.kept] == ["Part of it, then all of it."]
    assert chat.cancelled == 0
    closed = [line for line in said if line.get("event") == "chat_stream_closed"]
    assert [(line["outcome"], line["count"]) for line in closed] == [("left", 1)]
    assert "Part of it" not in json.dumps(said)  # the answer is in no line


# ---------------------------------------------------------------- what the page may see as it is written


def take(stream: AnswerStream) -> list[tuple[str, dict[str, object]]]:
    found: list[tuple[str, dict[str, object]]] = []
    while not stream.queue.empty():
        item = stream.queue.get_nowait()
        assert item is not None
        found.append(item)
    return found


def test_a_tool_block_is_held_back_and_a_new_reply_takes_the_old_one_back() -> None:
    stream = AnswerStream()
    for piece in ("  Let me check.", "\n`", "``tool\nname: load_skill", "\narg: x\n```", " more"):
        stream.piece(piece)
    # a lone backtick waits; then the block and everything after it are never shown
    assert take(stream) == [("delta", {"text": "Let me check."}), ("delta", {"text": "\n"})]
    stream.restart()
    stream.piece("The answer.")
    stream.restart()  # (an answer asked again)
    stream.restart()  # nothing shown since: no second reset
    assert take(stream) == [("reset", {}), ("delta", {"text": "The answer."}), ("reset", {})]
    assert (stream.deltas, stream.resets) == (3, 2)


def test_a_backtick_waits_until_it_is_clear_it_starts_no_block() -> None:
    stream = AnswerStream()
    stream.piece("Use `")
    stream.piece("x` here")
    assert take(stream) == [("delta", {"text": "Use "}), ("delta", {"text": "`x` here"})]


def test_the_preview_stops_at_the_answer_limit() -> None:
    stream = AnswerStream()
    stream.piece("a" * (MAX_ANSWER_CHARS + 50))
    stream.piece("more")
    (event,) = take(stream)
    assert event == ("delta", {"text": "a" * (MAX_ANSWER_CHARS - 1)})


def test_the_done_answer_replaces_the_preview_after_a_tool_and_the_limit() -> None:
    """The real chat: a tool first, then an answer past the limit; ``done`` is the checked answer."""

    class Writer:
        def __init__(self) -> None:
            self.replies = [
                "Checking.\n```tool\nname: load_skill\narg: triage\n```",
                "b" * (MAX_ANSWER_CHARS + 10),
            ]

        async def chat(
            self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
        ) -> str:
            reply = self.replies.pop(0)
            for at in range(0, len(reply), 7):
                heard(reply[at : at + 7])
            return reply

    async def skill(arg: str) -> str:
        return "the skill's text"

    tool = Tool("load_skill", "Loads a skill.", ("triage",), skill, trusted=True, label="Skill")
    chat = FactChat(Writer(), "local-gemma", tools=(tool,))
    events = parse(asked(app_with(chat)).content)
    names = [name for name, _ in events]
    assert names[0] == "start"
    assert "reset" in names  # the reply that asked for the tool was taken back
    shown = "".join(data["text"] for name, data in events[names.index("reset") :] if name == "delta")
    assert shown == "b" * (MAX_ANSWER_CHARS - 1)
    done = events[-1]
    assert done[0] == "done"
    assert done[1]["answer"] == "b" * (MAX_ANSWER_CHARS - 1) + "…"  # the checked answer, cut as before
    assert done[1]["used"] == ["Skill: triage"]


def test_an_action_ends_the_stream_with_our_own_sentence() -> None:
    """The real chat: the model asks for an acting tool; the page drops it and shows our sentence."""

    class Writer:
        def __init__(self) -> None:
            self.calls = 0

        async def chat(
            self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
        ) -> str:
            self.calls += 1
            reply = "Done!\n```tool\nname: test_note\narg: first\n```"
            for at in range(0, len(reply), 7):
                heard(reply[at : at + 7])
            return reply

    async def never(arg: str) -> str:
        raise AssertionError("an acting tool never runs in the chat")

    tool = Tool("test_note", "Writes a note.", ("first",), never, trusted=True, label="Note", acts=True)
    model = Writer()
    events = parse(asked(app_with(FactChat(model, "local-gemma", tools=(tool,)))).content)
    names = [name for name, _ in events]
    assert model.calls == 1  # no second call only to say "I asked you"
    after = names.index("reset")
    shown = "".join(data["text"] for name, data in events[after:] if name == "delta")
    assert shown == ACTED
    assert events[-1][0] == "done"
    assert events[-1][1]["answer"] == ACTED


def test_the_stream_header_is_read_from_accept_only() -> None:
    assert wants_stream("text/event-stream")
    assert wants_stream("application/json, text/event-stream")
    assert not wants_stream("application/json")
    assert not wants_stream(None)
    assert sse("delta", {"text": "é"}) == 'event: delta\ndata: {"text":"é"}\n\n'.encode()


@pytest.mark.parametrize("allow", [FakeAllow, LinkingAllow], ids=["asks_and_done", "opens"])
def test_the_cards_go_with_the_streamed_answer_exactly_as_with_the_plain_one(allow: type[FakeAllow]) -> None:
    """Deny/Allow cards, what ran under a grant, and Connect cards (ADR-SEC-019/021) are in ``done``."""
    plain = allowing(allow()).post(BOARD, json=QUESTION, headers=OURS).json()
    streamed = parse(allowing(allow()).post(BOARD, json=QUESTION, headers=STREAMED).content)
    assert streamed[-1] == ("done", plain)
    assert plain["asks"] or plain["done"] or plain["opens"]  # the cards are really there
