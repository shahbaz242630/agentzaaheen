"""The whole journey with the scripted model, as somebody tries it on their own computer."""

from __future__ import annotations

from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from desk import board, chat
from desk import main as module
from desk.api import create_app
from desk.config import Settings
from desk.fake_model import FakeClaude
from desk.main import build
from tests.customer_desk.world import HEADERS, Visitor

LOCAL = "http://localhost:8770"


@pytest.fixture
def me(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Visitor]:
    monkeypatch.setattr(module, "FakeClaude", lambda: FakeClaude(0.0))
    monkeypatch.setattr(module, "create_app", partial(create_app, first_page=True))
    settings = Settings(database=tmp_path / "d.sqlite3", login_file=tmp_path / "none")
    headers = {**HEADERS, "Origin": LOCAL}
    with TestClient(build(settings, fake_model=True), base_url=LOCAL, headers=headers) as http:
        answer = http.post("/api/session", json={"username": "demo", "password": "demo"})
        http.headers["Cookie"] = answer.headers["set-cookie"].split(";")[0]  # as a browser does at localhost
        yield Visitor(http)


def ask(me: Visitor, message: str) -> dict[str, Any]:
    assert me.post("desk/chat", {"message": message}).status_code == 202
    while (now := me.desk()["chat"])["busy"]:
        pass
    found: dict[str, Any] = now["messages"][-1]
    assert (found["state"], found["held_back"]) == ("done", []), message
    return found


def told(me: Visitor, maker: str) -> list[dict[str, Any]]:
    """The Board's reviews of one area's work, as the pages read them."""
    store = me.http.app._app.state.world.store  # type: ignore[attr-defined]  # the app behind its guard
    with store.tx() as tx:
        desk_id = tx.one("SELECT id FROM desks")["id"]
        return [one for one in board.reviews(tx, desk_id) if one["maker"] == maker]


def test_the_whole_journey(me: Visitor) -> None:
    assert me.post("setup/start", {"source": "sample"}).status_code == 202
    now = me.finish()["setup"]
    assert (now["stage"], now["scout"]["result"]["clear"], now["scout"]["result"]["dropped"]) == (
        "team",
        True,
        0,
    )
    areas = [item["area"] for item in now["team"] if item["on"]]
    assert areas == ["customers", "website", "marketing", "analytics"]
    assert me.post("setup/team", {"areas": areas}).status_code == 204
    for item in now["connections"]:
        assert item["reason"]
    assert me.post("setup/pillars", {}).status_code == 204
    assert all(item["on"] for item in me.desk()["setup"]["connections"])
    assert me.post("setup/finish").status_code == 204
    for question in chat.BEFORE[:2]:
        assert ask(me, question)["action"] is None
    assert ask(me, chat.BEFORE[2])["action"]["kind"] == "started"
    desk = me.finish()
    assert (desk["website"]["state"], desk["content"]["state"]) == ("needs_approval", "needs_approval")
    bulk = me.email("Quotation for 200 ceramic bowls")["proposal"]
    assert "The wholesale price is 38 dirhams each" in bulk["body"]
    for question in chat.AFTER:
        assert ask(me, question)["sources"]
    assert ask(me, "Tell me a joke")["action"] is None
    assert [(r["verdict"], r["try"]) for r in told(me, "marketing")] == [("ready", 2), ("needs_changes", 1)]
    steps = [step["text"] for step in desk["content"]["steps"]]
    assert any(text.startswith("The Board sent it back: The post never says what") for text in steps)
    assert desk["content"]["proposal"]["subject"] == "A present, wrapped for you"
    offers = [found["proposal"] for found in desk["website"]["findings"]] + [
        desk["content"]["proposal"],
        bulk,
    ]
    for offer in offers:
        assert me.post(f"proposals/{offer['id']}/approve", {"digest": offer["digest"]}).status_code == 204
    done = me.desk()
    assert (done["website"]["state"], len(done["content"]["posts"]), len(done["outbox"])) == ("done", 1, 1)


def test_it_only_knows_the_sample_business_and_goes_nowhere(me: Visitor) -> None:
    me.http.post("/api/files", params={"name": "mine.txt"}, content=b"We repair boats in the harbour.")
    assert me.post("setup/start", {"source": "files"}).status_code == 202
    assert me.finish()["setup"]["scout"]["result"]["clear"] is False
    assert me.get("platform")["repository"] is False
    answer = me.post("setup/start", {"source": "repository", "repository": "a/b"})
    assert answer.json() == {"detail": "repository.unavailable"}


def test_two_shortened_replies_teach_the_scripted_agent_to_write_shorter(me: Visitor) -> None:
    me.post("setup/skip")
    for subject in ("Can my delivery come on another day?", "Wrong size, sorry"):
        me.run(subject)
        offer = me.email(subject)["proposal"]
        assert "Thank you for writing to us." in offer["body"]
        short = "Hello,\n\nIt is as you wish.\n\nDesert Rose Trading"
        offer = me.post(f"proposals/{offer['id']}/edit", {"body": short}).json()
        assert me.post(f"proposals/{offer['id']}/approve", {"digest": offer["digest"]}).status_code == 204
    lesson = me.desk()["lessons"][0]
    assert (lesson["state"], len(lesson["evidence"])) == ("proposed", 2)
    me.post(f"lessons/{lesson['id']}", {"state": "active"})
    me.run("Sending the lamp back")
    email = me.email("Sending the lamp back")
    assert "Thank you for writing to us." not in email["proposal"]["body"]
    assert "Used 1 lesson you taught." in [step["text"] for step in email["steps"]]
    assert me.desk()["lessons"][0]["used"] == 1
