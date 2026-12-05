"""A conversation per project (F19 slice 3): read back on opening a chat, New chat, questions wait their turn.

The conversation read back is the one the address names (``None`` for the
Board's). Without records every chat opens empty. A conversation that cannot be
read back is refused with a code, never half-shown, and the log line never
carries the words. A question asked while another is answered waits its turn
(Chairman's ask: switching projects lost his answer to ``chat.busy``); only a
long queue is still refused.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import MAX_WAITING
from agentzaaheen.core.llm_gateway import ChatReply, Exchange
from agentzaaheen.core.policy import ChatTurn, Conversation
from agentzaaheen.core.sdk import SourceError, SourceErrorCode, install_log_sink
from agentzaaheen.core.store import StoreError, StoreErrorCode
from tests.unit.test_api_chat import NOW, OURS, QUESTION, FakeChat
from tests.unit.test_api_chat_records import FakeRecords
from tests.unit.test_log_door_lines import lines

AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
TURN = ChatTurn(1, AT, "How is revenue?", "MRR is up.", "local-gemma", True)
ZAAHEEN = "/api/workspaces/zaaheen/chat/conversation"
BOARD = "/api/chat/conversation"
BASE = "http://127.0.0.1"


def client(records: FakeRecords | None) -> TestClient:
    return TestClient(
        create_app(SamplePortfolio(NOW), chat=FakeChat(), chats=records), base_url="http://127.0.0.1"
    )


def test_opening_a_chat_reads_back_its_conversation() -> None:
    records = FakeRecords()
    records.thread = Conversation(uuid4(), AT, (TURN,))
    response = client(records).get(ZAAHEEN)
    assert response.status_code == 200
    assert response.json() == {
        "kept": True,
        "turns": [
            {
                "question": "How is revenue?",
                "answer": "MRR is up.",
                "model_id": "local-gemma",
                "from_sample": True,
                "at": "2026-12-01T09:00:00Z",
            }
        ],
    }


def test_no_conversation_going_on_opens_empty() -> None:
    assert client(FakeRecords()).get(BOARD).json() == {"kept": True, "turns": []}


def test_without_records_every_chat_opens_empty() -> None:
    assert client(None).get(ZAAHEEN).json() == {"kept": False, "turns": []}
    assert client(None).post("/api/chat/new", json={}, headers=OURS).json() == {"ended": False}


def test_the_address_chooses_whose_conversation() -> None:
    seen: list[str | None] = []

    class Watching(FakeRecords):
        async def going_on(self, workspace: object) -> Conversation | None:
            seen.append(getattr(workspace, "slug", None))
            return None

    c = client(Watching())
    c.get(ZAAHEEN)
    c.get(BOARD)
    c.get("/api/workspaces/sandoq-kin/chat/conversation")
    assert seen == ["zaaheen", None, "sandoq-kin"]


def test_an_unknown_workspace_is_not_found() -> None:
    assert client(FakeRecords()).get("/api/workspaces/nobody/chat/conversation").status_code == 404


def test_a_database_failure_is_a_code_and_a_line_without_words(capsys: pytest.CaptureFixture[str]) -> None:
    records = FakeRecords(error=StoreError(StoreErrorCode.UNAVAILABLE, "down"))
    response = client(records).get(ZAAHEEN)
    assert (response.status_code, response.json()) == (503, {"detail": "chat.store_unavailable"})
    (line,) = lines(capsys, "chat_thread_failed")
    assert (line["workspace"], line["code"]) == ("zaaheen", "store.unavailable")


def test_a_turn_that_will_not_open_is_refused_not_half_shown(capsys: pytest.CaptureFixture[str]) -> None:
    class Broken(FakeRecords):
        async def going_on(self, workspace: object) -> Conversation | None:
            raise SourceError(SourceErrorCode.BAD_RESPONSE, "altered", detail_code="vault.bad_seal")

    response = client(Broken()).get(BOARD)
    assert (response.status_code, response.json()) == (503, {"detail": "chat.record_unreadable"})
    (line,) = lines(capsys, "chat_thread_failed")
    assert (line["workspace"], line["code"]) == ("board", "vault.bad_seal")


def test_new_chat_ends_the_conversation_of_that_chat_only() -> None:
    records = FakeRecords()
    records.thread = Conversation(uuid4(), AT, (TURN,))
    c = client(records)
    assert c.post("/api/workspaces/zaaheen/chat/new", json={}, headers=OURS).json() == {"ended": True}
    assert c.post("/api/chat/new", json={}, headers=OURS).status_code == 200
    assert records.ended == [("zaaheen", "new_chat"), (None, "new_chat")]


def test_new_chat_with_nothing_going_on_says_so() -> None:
    assert client(FakeRecords()).post("/api/chat/new", json={}, headers=OURS).json() == {"ended": False}


def test_new_chat_when_the_database_is_down_is_a_code() -> None:
    records = FakeRecords(error=StoreError(StoreErrorCode.UNAVAILABLE, "down"))
    response = client(records).post("/api/chat/new", json={}, headers=OURS)
    assert (response.status_code, response.json()) == (503, {"detail": "chat.store_unavailable"})


def test_new_chat_is_refused_to_another_site_or_without_our_header() -> None:
    records = FakeRecords()
    c = client(records)
    foreign = {**OURS, "Origin": "https://evil.example"}
    assert c.post("/api/chat/new", json={}, headers=foreign).status_code == 403
    assert c.post("/api/chat/new", json={}).status_code == 403
    assert records.ended == []


def test_reading_back_is_get_only() -> None:
    c = client(FakeRecords())
    assert c.post(BOARD, json={}, headers=OURS).status_code == 405
    assert c.get("/api/chat/new").status_code == 405


# ---------------------------------------------------------------- questions wait their turn


class SlowChat(FakeChat):
    """Answers only when released; counts how many answers run at once."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()
        self.running = 0
        self.most = 0
        self.started = 0

    async def ask(
        self,
        question: str,
        facts: str,
        workspace: str | None = None,
        history: Sequence[Exchange] = (),
        *,
        documents: str = "",
    ) -> ChatReply:
        self.histories.append(tuple(history))
        self.started += 1
        self.running += 1
        self.most = max(self.most, self.running)
        await self.release.wait()
        self.running -= 1
        self.workspaces.append(workspace)
        return ChatReply(f"answer to {question}")


def ask(c: httpx.AsyncClient, path: str, question: str) -> asyncio.Task[httpx.Response]:
    body = {**QUESTION, "question": question}
    return asyncio.create_task(c.post(path, json=body, headers=OURS))


async def until(check: object) -> None:
    for _ in range(200):
        if callable(check) and check():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("never happened")


def test_a_second_question_waits_its_turn_and_is_answered() -> None:
    chat = SlowChat()
    app = create_app(SamplePortfolio(NOW), chat=chat)
    said: list[dict[str, object]] = []

    def waiting() -> list[dict[str, object]]:
        return [line for line in said if line.get("event") == "chat_waiting"]

    async def scenario() -> list[httpx.Response]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as c:
            first = ask(c, "/api/workspaces/zaaheen/chat", "one")
            await until(lambda: chat.started == 1)
            second = ask(c, "/api/workspaces/sandoq-kin/chat", "two")
            await until(lambda: bool(waiting()))  # it reached the queue (no guessing how long that takes)
            await asyncio.sleep(0.02)
            assert chat.started == 1  # the second waits: never two answers at once
            chat.release.set()
            return [await first, await second]

    install_log_sink(lambda line: said.append(dict(line)))
    try:
        first, second = asyncio.run(scenario())
    finally:
        install_log_sink(None)
    assert (first.status_code, second.status_code) == (200, 200)
    assert (first.json()["answer"], second.json()["answer"]) == ("answer to one", "answer to two")
    assert chat.workspaces == ["zaaheen", "sandoq-kin"]  # answered in the order asked
    assert chat.most == 1
    (line,) = waiting()
    assert line["entries"] == 1


def test_only_a_long_queue_is_refused() -> None:
    chat = SlowChat()
    app = create_app(SamplePortfolio(NOW), chat=chat)
    said: list[dict[str, object]] = []

    def queue_full() -> bool:  # the log line is written in the same step a question joins the queue
        return any(s.get("event") == "chat_waiting" and s.get("entries") == MAX_WAITING for s in said)

    async def scenario() -> tuple[list[int], int]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as c:
            answering = ask(c, "/api/chat", "first")
            await until(lambda: chat.started == 1)
            waiting = [ask(c, "/api/chat", f"q{n}") for n in range(MAX_WAITING)]
            await until(queue_full)  # every one is waiting (no guessing how long that takes under load)
            # Refused at once, never left waiting (2 s at most, so a broken queue fails fast).
            refused = await asyncio.wait_for(c.post("/api/chat", json=QUESTION, headers=OURS), timeout=2)
            chat.release.set()
            done = [await answering, *[await w for w in waiting]]
            return [r.status_code for r in done], refused.status_code

    install_log_sink(lambda line: said.append(dict(line)))
    try:
        answered, refused = asyncio.run(scenario())
    finally:
        install_log_sink(None)
    assert answered == [200] * (MAX_WAITING + 1)
    assert refused == 429


def test_a_failed_answer_lets_the_next_question_through() -> None:
    chat = FakeChat(error=SourceError(SourceErrorCode.UNAVAILABLE, "down"))
    c = TestClient(create_app(SamplePortfolio(NOW), chat=chat), base_url="http://127.0.0.1")
    assert c.post("/api/chat", json=QUESTION, headers=OURS).status_code == 502
    chat.error = None
    assert c.post("/api/chat", json=QUESTION, headers=OURS).status_code == 200


# ---------------------------------------------------------------- Stop (Chairman, 3 Dec 2026)


class StoppableChat(SlowChat):
    """A slow answer that notes when it was cancelled (the model call closing)."""

    def __init__(self) -> None:
        super().__init__()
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
        try:
            return await super().ask(question, facts, workspace, history, documents=documents)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise


def test_stop_drops_the_question_being_answered_keeps_nothing_and_frees_the_turn() -> None:
    chat = StoppableChat()
    records = FakeRecords()
    app = create_app(SamplePortfolio(NOW), chat=chat, chats=records)

    async def scenario() -> list[httpx.Response]:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as c:
            first = ask(c, "/api/workspaces/zaaheen/chat", "long one")
            await until(lambda: chat.started == 1)
            stopped = await c.post("/api/workspaces/zaaheen/chat/stop", json={}, headers=OURS)
            dropped = await asyncio.wait_for(first, timeout=2)  # a broken Stop fails, never hangs
            chat.release.set()
            nxt = await c.post(
                "/api/workspaces/zaaheen/chat", json={**QUESTION, "question": "next"}, headers=OURS
            )
            return [stopped, dropped, nxt]

    stopped, dropped, nxt = asyncio.run(scenario())
    assert stopped.json() == {"stopped": 1}
    assert (dropped.status_code, dropped.json()) == (409, {"detail": "chat.stopped"})
    assert chat.cancelled == 1  # the model call itself was ended
    assert nxt.status_code == 200
    assert [turn[1] for turn in records.kept] == ["next"]  # the stopped question was never kept


def test_stop_also_drops_a_question_waiting_its_turn_and_only_in_that_chat() -> None:
    chat = StoppableChat()
    app = create_app(SamplePortfolio(NOW), chat=chat)

    async def scenario() -> list[httpx.Response]:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as c:
            board = ask(c, "/api/chat", "the Board's")
            await until(lambda: chat.started == 1)
            waiting = ask(c, "/api/workspaces/eva/chat", "Eva's, waiting")
            # Press Stop until the waiting question is there to stop (a fixed short sleep raced on a
            # busy laptop: Stop found nothing yet and the question then waited for ever). Stop with
            # nothing being asked drops nothing, so pressing it early changes nothing.
            for _ in range(200):
                stopped = await c.post("/api/workspaces/eva/chat/stop", json={}, headers=OURS)
                if stopped.json() != {"stopped": 0}:
                    break
                await asyncio.sleep(0.01)
            dropped = await asyncio.wait_for(waiting, timeout=2)
            chat.release.set()
            return [stopped, dropped, await board]

    stopped, dropped, board = asyncio.run(scenario())
    assert stopped.json() == {"stopped": 1}
    assert dropped.status_code == 409
    assert board.status_code == 200  # the Board's question was never touched
    assert chat.cancelled == 0  # Eva's never reached the model
    assert chat.started == 1


def test_stop_with_nothing_being_asked_says_none_and_is_ours_only() -> None:
    c = client(FakeRecords())
    assert c.post("/api/chat/stop", json={}, headers=OURS).json() == {"stopped": 0}
    assert c.post("/api/workspaces/zaaheen/chat/stop", json={}, headers=OURS).json() == {"stopped": 0}
    assert c.post("/api/chat/stop", json={}).status_code == 403  # without our header
    assert c.get("/api/chat/stop").status_code == 405
    assert c.post("/api/workspaces/nowhere/chat/stop", json={}, headers=OURS).status_code == 404
