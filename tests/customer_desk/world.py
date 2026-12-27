"""A Customer Desk to test against: a scripted Claude, a set clock, two visitors. No network, no key."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.llm_gateway.email_triage import SYSTEM as SORT_SYSTEM
from desk.api import create_app
from desk.board import SYSTEM as BOARD_SYSTEM
from desk.config import Settings
from desk.list_reader import SYSTEM as LIST_SYSTEM
from desk.portal.samples import SAMPLES
from desk.setup import AT_START
from desk.store import Store

SITE = "https://desk.test"
HEADERS = {"X-AgentZaaheen-Request": "1", "Origin": SITE}
KEY = "planted-claude-" + "k" * 30
NAME, PASSWORD = "judge-canary", "planted-password-canary"
NOON = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)  # a Wednesday, 12:00 in Dubai

type Turn = Mapping[str, Any] | str | Exception | httpx.Response
type Talk = Sequence[Mapping[str, str]]


def sort_as(level: str = "L2", category: str = "other", confidence: float = 0.9) -> dict[str, Any]:
    return {"class": level, "category": category, "confidence": confidence, "reasons": ["a reason"]}


def look_up(*pairs: tuple[str, str]) -> dict[str, Any]:
    return {"next": "look_up", "lookups": [{"tool": tool, "value": value} for tool, value in pairs]}


def reply(text: str, action: Mapping[str, str] | None = None, facts: Sequence[str] = ()) -> dict[str, Any]:
    return {"next": "reply", "reply": text, "action": action, "facts_used": list(facts)}


def sent_back(*points: str) -> dict[str, Any]:
    return {"verdict": "needs_changes", "points": list(points)}


def columns(**said: Any) -> dict[str, Any]:
    """What the model says about the columns of a price list; the sample's, but for ``said``."""
    return {
        "price_list": True, "first_line_is_headings": True, "item": [1], "size": [2], "price": 3,
        "sale_price": None, "discount_percent": None, "sizes_across": [], "currency_column": None,
        "not_for_shoppers": [], "vat": "not_said", "currency": "not_said", "unsure": False, **said,
    }  # fmt: skip


SAMPLE_COLUMNS = columns()
READY = {"verdict": "ready", "points": []}
OWNER = {"next": "owner", "reason": "a person must decide"}


def message(text: str, *, stop: str = "end_turn", usage: Mapping[str, int] | None = None) -> httpx.Response:
    counts = {"input_tokens": 1_000, "output_tokens": 100} if usage is None else usage
    return httpx.Response(
        200, json={"content": [{"type": "text", "text": text}], "stop_reason": stop, "usage": counts}
    )


class Claude(httpx.AsyncBaseTransport):
    """Answers from a script: ``sort`` for the sorting, ``turns`` one by one for the rest (then the last).

    ``board`` answers the Board's own calls the same way. They are kept apart, in ``reviewed``. So are the
    questions about the columns of a price list, in ``lists_read``; ``lists`` answers them.
    """

    def __init__(
        self,
        sort: Turn | None = None,
        turns: Sequence[Turn] = (OWNER,),
        wait: float = 0.0,
        board: Sequence[Turn] = (READY,),
        lists: Sequence[Turn] = (SAMPLE_COLUMNS,),
    ) -> None:
        self.lists, self.lists_read = list(lists), list[dict[str, Any]]()
        self.board, self.reviewed = list(board), list[dict[str, Any]]()
        self.sort: Turn = sort_as() if sort is None else sort
        self.turns, self.wait = list(turns), wait
        self.requests: list[dict[str, Any]] = []
        self.keys: list[str] = []
        self.answered = 0

    @property
    def talks(self) -> list[Talk]:
        """The messages of every request that was not a sorting."""
        return [r["messages"] for r in self.requests if r["system"][0]["text"] != SORT_SYSTEM]

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(await request.aread())
        judging = body["system"][0]["text"] == BOARD_SYSTEM
        reading = body["system"][0]["text"] == LIST_SYSTEM
        (self.reviewed if judging else self.lists_read if reading else self.requests).append(body)
        self.keys.append(request.headers["x-api-key"])
        if self.wait:
            await asyncio.sleep(self.wait)
        if body["system"][0]["text"] == SORT_SYSTEM:
            turn = self.sort
        elif judging:
            turn = self.board[min(len(self.reviewed), len(self.board)) - 1]
        elif reading:
            turn = self.lists[min(len(self.lists_read), len(self.lists)) - 1]
        else:
            turn = self.turns[min(self.answered, len(self.turns) - 1)]
            self.answered += 1
        if isinstance(turn, Exception):
            raise turn
        if isinstance(turn, httpx.Response):  # a fresh copy: one response can be read only once
            return httpx.Response(turn.status_code, content=turn.content)
        return message(turn if isinstance(turn, str) else json.dumps(turn))


class OwnServer(Claude):
    """The same script behind an OpenAI-compatible API, as a private server speaks it."""

    def __init__(self, *args: Any, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.hosts: list[str] = []
        self.sent: list[dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(await request.aread())
        self.hosts.append(str(request.url))
        self.sent.append(body)
        system, *messages = body["messages"]
        told = {"system": [{"text": system["content"]}], "messages": messages}
        same = httpx.Request("POST", "https://x", json=told, headers={"x-api-key": "none"})
        answer = await super().handle_async_request(same)
        try:
            said = json.loads(answer.content)
        except ValueError:
            return answer
        if answer.status_code != 200:
            return answer
        stop = "stop" if said["stop_reason"] == "end_turn" else "length"
        choice = {"message": {"content": said["content"][0]["text"]}, "finish_reason": stop}
        return httpx.Response(200, json={"choices": [choice]})


class Clock:
    """The time, moved by hand."""

    def __init__(self) -> None:
        self.now, self.ticks = NOON, 0.0

    def __call__(self) -> datetime:
        return self.now

    def monotonic(self) -> float:
        return self.ticks

    def pass_(self, **delta: float) -> None:
        self.now += timedelta(**delta)
        self.ticks += timedelta(**delta).total_seconds()


def login() -> list[tuple[SecretStr, SecretStr]]:
    return [(SecretStr(NAME), SecretStr(PASSWORD))]


def key() -> SecretStr:
    return SecretStr(KEY)


class Visitor:
    """One browser."""

    def __init__(self, http: TestClient) -> None:
        self.http = http

    def sign_in(self, password: str = PASSWORD, **headers: str) -> httpx.Response:
        answer: httpx.Response = self.http.post(
            "/api/session", json={"username": NAME, "password": password}, headers=headers
        )
        return answer

    def get(self, path: str) -> Any:
        return self.http.get(f"/api/{path}").json()

    def post(self, path: str, body: Mapping[str, Any] | None = None) -> httpx.Response:
        answer: httpx.Response = self.http.post(f"/api/{path}", json={} if body is None else dict(body))
        return answer

    def set_up(self, *, others: bool = False) -> None:
        """Go past the set-up with everything on, as "Skip, set it up for me" does."""
        left = [f"others/{slug}" for slug in SAMPLES if slug not in AT_START]
        for step in ("skip", *left) if others else ("skip",):
            if (answer := self.post(f"setup/{step}")).status_code != 204:
                raise RuntimeError(answer.text)

    def desk(self) -> dict[str, Any]:
        desk: dict[str, Any] = self.get("desk")
        return desk

    def email(self, subject: str) -> dict[str, Any]:
        return next(e for e in self.desk()["emails"] if e["subject"] == subject)

    def order(self, number: str) -> dict[str, Any]:
        return next(o for o in self.desk()["orders"] if o["number"] == number)

    def finish(self) -> dict[str, Any]:
        """Wait until the agent stops; the desk then."""
        end = time.monotonic() + 20
        while (desk := self.desk())["running"]:
            if time.monotonic() > end:
                raise TimeoutError("the agent did not stop")
            time.sleep(0.01)
        return desk

    def run(self, subject: str | None = None) -> dict[str, Any]:
        """Run the agent on one email (or the whole inbox) and wait."""
        body = {"job": "inbox"} if subject is None else {"email_id": self.email(subject)["id"]}
        answer = self.post("run", body)
        if answer.status_code != 202:
            raise RuntimeError(answer.text)
        return self.finish()

    def work(self, job: str, **wish: str) -> dict[str, Any]:
        """Run one job and wait."""
        answer = self.post("run", {"job": job, **wish})
        if answer.status_code != 202:
            raise RuntimeError(answer.text)
        return self.finish()

    def write_in(self, body: str, subject: str = "A question") -> dict[str, Any]:
        """Type an email as a customer, run the agent on it, and read it again."""
        sent = self.post("emails", {"from_name": "Visitor", "subject": subject, "body": body}).json()
        self.post("run", {"email_id": sent["id"]})
        return next(e for e in self.finish()["emails"] if e["id"] == sent["id"])


class World:
    """A running app and what stands around it."""

    def __init__(self, claude: Claude, settings: Settings, store: Store, clock: Clock, app: Any) -> None:
        self.claude, self.settings, self.store, self.clock, self.app = claude, settings, store, clock, app

    def visitor(self, *, signed_in: bool = True, set_up: bool = True, others: bool = False) -> Visitor:
        """Another browser on the same running app: past the set-up, unless a test wants to see it.

        ``others``: with the sample business added that is not there from the start.
        """
        return self._ready(TestClient(self.app, base_url=SITE, headers=HEADERS), signed_in, set_up, others)

    @staticmethod
    def _ready(http: TestClient, signed_in: bool, set_up: bool, others: bool) -> Visitor:
        visitor = Visitor(http)
        if signed_in and visitor.sign_in().status_code != 204:
            raise RuntimeError("could not sign in")
        if signed_in and set_up:
            visitor.set_up(others=others)
        return visitor


@contextmanager
def running(
    claude: Claude | None = None,
    *,
    store: Store | None = None,
    clock: Clock | None = None,
    web: Path | None = None,
    keys: Callable[[], SecretStr] = key,
    github: httpx.AsyncBaseTransport | None = None,
    logins: Callable[[], list[tuple[SecretStr, SecretStr]]] = login,
    first_page: bool = True,
    **changes: Any,
) -> Iterator[World]:
    """The app, started; every browser shares its one event loop.

    The first page's routes, which the real app does not have, are there to reach the engine by.
    """
    claude, clock = claude or Claude(), clock or Clock()
    changes = {"ask_again_seconds": (), **changes}  # one try for each call, unless a test is about the others
    settings = Settings(site=SITE, web_folder=web or Path("no-such-folder"), **changes)
    kept = store or Store(":memory:")
    app = create_app(
        settings,
        kept,
        login=logins,
        key=keys,
        transport=claude,
        clock=clock,
        monotonic=clock.monotonic,
        github=github,
        first_page=first_page,
    )
    with TestClient(app, base_url=SITE, headers=HEADERS) as first:
        world = World(claude, settings, kept, clock, app)
        portal = first.portal

        def visitor(*, signed_in: bool = True, set_up: bool = True, others: bool = False) -> Visitor:
            http = TestClient(app, base_url=SITE, headers=HEADERS)
            http.portal = portal  # the same event loop as the app's own tasks
            return world._ready(http, signed_in, set_up, others)

        world.visitor = visitor  # type: ignore[method-assign]  # shares the first browser's loop
        yield world
