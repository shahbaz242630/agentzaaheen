"""How the tests use the live business as the dashboard's own page does."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx

from desk.fake_model import FakeClaude
from tests.customer_desk.world import Claude, Visitor, World, running

L = "workspaces/desert-rose/"
type Json = dict[str, Any]


class Scripted(Claude):
    """The demo's own scripted model behind the test's transport, without its pauses."""

    def __init__(self) -> None:
        super().__init__()
        self._fake = FakeClaude(0.0)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._fake.handle_async_request(request)


class Held(Claude):
    """A model that answers nothing until ``held`` is taken away: what a test does meanwhile is certain."""

    held = True

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        while self.held:
            await asyncio.sleep(0.005)
        return await super().handle_async_request(request)


@contextmanager
def desk(
    claude: Claude | None = None, *, others: bool = False, **changes: Any
) -> Iterator[tuple[World, Visitor]]:
    with running(claude or Scripted(), **changes) as world:
        yield world, world.visitor(others=others)


def refused(answer: httpx.Response) -> tuple[int, str]:
    return answer.status_code, answer.json()["detail"]


def ok(answer: httpx.Response) -> Any:
    assert answer.status_code == 200, answer.text
    return answer.json()


def yes(me: Visitor, path: str, body: Json | None = None) -> Json:
    """The page's options for a step, taken as the owner's yes."""
    asked = ok(me.post(path, body))
    options = asked["options"]
    assert options["says"]
    return {"demo": True, "challenge": options["challenge"]}


def agents(me: Visitor) -> dict[str, str]:
    """The ids of the agents by title."""
    return {agent["title"]: agent["id"] for agent in me.get(L + "agents")["agents"]}


def until(me: Visitor, path: str, done: Any) -> Any:
    end = time.monotonic() + 20
    while not done(found := me.get(path)):
        assert time.monotonic() < end, found
        time.sleep(0.01)
    return found


def idle(me: Visitor) -> None:
    """Wait until no agent works."""
    busy = {"queued", "running"}
    until(me, L + "agent-status", lambda found: not any(one["state"] in busy for one in found["agents"]))


def give(me: Visitor, title: str, task: str) -> Json:
    """Give an agent a task and wait; the task as its page shows it."""
    path = f"{L}agents/{agents(me)[title]}"
    task_id = ok(me.post(f"{path}/ask", {"task": task}))["task_id"]
    ended = {"finished", "failed"}

    def over(found: Json) -> bool:
        return next(t for t in found["tasks"] if t["task_id"] == task_id)["state"] in ended

    found = until(me, f"{path}/tasks", over)
    return dict(next(t for t in found["tasks"] if t["task_id"] == task_id))


def full_round(me: Visitor) -> Json:
    """Run the chain with every agent in it and wait for its result."""
    chain = me.get(L + "chains")["chains"][0]["id"]
    ok(me.post(f"{L}chains/{chain}/run"))
    found = until(me, L + "chains", lambda page: page["chains"][0]["last_run"]["state"] != "running")
    return dict(found["chains"][0]["last_run"])


def drafts(me: Visitor) -> list[Json]:
    return list(ok(me.post(L + "email-drafts/read"))["drafts"])


def ask(me: Visitor, question: str, path: str = L + "chat") -> Json:
    return dict(ok(me.post(path, {"model_id": "claude", "question": question})))
