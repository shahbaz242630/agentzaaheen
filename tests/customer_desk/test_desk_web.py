"""The door: signing in, one desk per visitor, our own page only, headers, sizes, live events."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import app as platform
from desk import api
from desk import world as desk_world
from desk.api import versions
from desk.config import Settings
from desk.guard import HEADERS as DOOR_HEADERS
from desk.guard import REQUEST_HEADER
from desk.store import Store
from tests.customer_desk.world import (
    HEADERS,
    KEY,
    NAME,
    PASSWORD,
    SITE,
    Claude,
    Clock,
    World,
    look_up,
    reply,
    running,
)

SAM = "Where is DR-1042?"
OFFERS = ("This month: stronger boxes", "Paper tape for your parcels", "Tissue paper in new colours")
CHANGES: tuple[tuple[str, dict[str, str]], ...] = (
    ("run", {}),
    ("desk/reset", {}),
    ("emails", {"from_name": "a", "subject": "b", "body": "c"}),
    ("proposals/x/edit", {"body": "x"}),
    ("proposals/x/approve", {"digest": "x"}),
    ("proposals/x/turn-down", {}),
    ("emails/x/not-important", {}),
    ("lessons/x", {"state": "off"}),
)


def parts(world: World) -> desk_world.World:
    inner: desk_world.World = world.app._app.state.world
    return inner


def test_signing_in_and_out() -> None:
    with running() as world:
        me = world.visitor(signed_in=False)
        assert me.get("session") == {"required": True, "signed_in": False}
        cookie = me.sign_in().headers["set-cookie"]
        for part in ("__Host-desk=", "HttpOnly", "Secure", "SameSite=strict", "Path=/", "Max-Age=86400"):
            assert part in cookie
        assert "Domain" not in cookie
        assert me.get("session")["signed_in"] is True
        token = cookie.split("=", 1)[1].split(";")[0]
        with world.store.tx() as tx:
            stored = [tuple(row) for row in tx.all("SELECT * FROM desks")]
        assert token not in str(stored)
        me.post("session/end")
        assert me.get("session")["signed_in"] is False
        old = me.http.get("/api/desk", headers={"Cookie": f"__Host-desk={token}"})
        assert (old.status_code, old.json()) == (401, {"detail": "login.needed"})
        assert me.post("session/end").status_code == 204


def test_a_fresh_desk_has_the_whole_shop() -> None:
    with running() as world:
        desk = world.visitor().desk()
        assert (len(desk["emails"]), len(desk["orders"]), desk["shop"]) == (
            10,
            8,
            "Desert Rose Trading (demo)",
        )
        assert desk["usage"] == {"calls": 0, "calls_max": 200, "cost_usd": 0.0, "avg_seconds": None}
        assert (desk["running"], desk["fake_model"], desk["outbox"], desk["lessons"]) == (
            False,
            False,
            [],
            [],
        )
        assert {e["state"] for e in desk["emails"]} == {"new"}
        assert all("2026-12-2" in e["received_at"] for e in desk["emails"])


def test_every_route_needs_a_session() -> None:
    with running() as world:
        me = world.visitor(signed_in=False)
        answers = [me.http.get(f"/api/{path}") for path in ("desk", "events")]
        answers += [me.post(path, body) for path, body in CHANGES]
        assert [(a.status_code, a.json()) for a in answers] == [(401, {"detail": "login.needed"})] * 10


@pytest.mark.parametrize(("path", "body"), [*CHANGES, ("session", {}), ("session/end", {})])
def test_every_change_needs_our_own_page(path: str, body: dict[str, str]) -> None:
    with running() as world:
        me = world.visitor()
        before = me.desk()
        for change in (
            {"Origin": "https://evil.test"}, {"Origin": "null"}, {"Origin": ""}, {REQUEST_HEADER: ""},
            {REQUEST_HEADER: "0"}, {"Origin": SITE + ":444"},
        ):  # fmt: skip
            answer = me.http.post(f"/api/{path}", json=body, headers=change)
            assert (answer.status_code, answer.json()) == (403, {"detail": "request.forbidden"})
        assert me.desk() == before


def test_a_change_without_any_origin_is_refused() -> None:
    with running() as world:
        bare = TestClient(world.app, base_url=SITE, headers={REQUEST_HEADER: "1"})
        assert bare.post("/api/session", json={}).json() == {"detail": "request.forbidden"}
        assert bare.request("DELETE", "/api/desk").status_code == 403


def test_two_desks_never_reach_each_other() -> None:
    turns = [
        look_up(("policy", "delivery")),
        reply("Thank you for writing to us.", None, ["policy:delivery"]),
    ]
    with running(Claude(turns=turns)) as world:
        mine, theirs = world.visitor(), world.visitor()
        theirs.run(SAM)
        for subject in OFFERS:
            theirs.post(f"emails/{theirs.email(subject)['id']}/not-important")
        theirs.write_in("My private question", subject="Private")
        before = theirs.desk()
        offer, lesson = theirs.email(SAM)["proposal"], before["lessons"][0]
        email = theirs.email("Private")
        for path, body in (
            (f"proposals/{offer['id']}/edit", {"body": "mine now"}),
            (f"proposals/{offer['id']}/approve", {"digest": offer["digest"]}),
            (f"proposals/{offer['id']}/turn-down", {}),
            (f"emails/{email['id']}/not-important", {}),
            (f"lessons/{lesson['id']}", {"state": "active"}),
            ("run", {"email_id": email["id"]}),
        ):
            answer = mine.post(path, body)
            assert answer.status_code == 404, path
            assert answer.json()["detail"].endswith(".unknown")
        mine.post("desk/reset")
        mine.post("run")
        ids = {e["id"] for e in mine.finish()["emails"]}
        assert not ids & {e["id"] for e in before["emails"]}
        assert "private question" not in str(mine.desk())
        mine.post("session/end")
        assert theirs.desk() == before


def test_wrong_sign_ins_lock_one_address_only() -> None:
    with running(behind_tunnel=True) as world:
        me = world.visitor(signed_in=False)
        here, there = {"CF-Connecting-IP": "203.0.113.7"}, {"CF-Connecting-IP": "203.0.113.8"}
        for _ in range(10):
            wrong = me.sign_in("wrong", **here)
            assert (wrong.status_code, wrong.json()) == (401, {"detail": "login.wrong"})
        locked = me.sign_in(**here)  # the right password does not help now
        assert (locked.status_code, locked.json()) == (429, {"detail": "login.wait"})
        assert locked.headers["Retry-After"] == "600"
        assert me.sign_in(**there).status_code == 204
        world.clock.pass_(minutes=10, seconds=1)
        assert me.sign_in(**here).status_code == 204


def test_a_forwarded_address_is_not_believed_without_the_tunnel() -> None:
    with running(login_tries=2) as world:
        me = world.visitor(signed_in=False)
        for place in range(2):
            me.sign_in("wrong", **{"CF-Connecting-IP": f"203.0.113.{place}"})
        assert me.sign_in(**{"CF-Connecting-IP": "203.0.113.99"}).status_code == 429


def test_a_wrong_name_is_refused_too() -> None:
    with running() as world:
        me = world.visitor(signed_in=False)
        answer = me.post("session", {"username": "someone", "password": PASSWORD})
        assert answer.json() == {"detail": "login.wrong"}


def test_too_many_requests_from_one_address_wait() -> None:
    with running(requests_per_minute=5) as world:
        me = world.visitor(signed_in=False)
        assert [me.http.get("/api/session").status_code for _ in range(7)] == [200] * 5 + [429] * 2
        world.clock.pass_(seconds=61)
        assert me.http.get("/api/session").status_code == 200


def test_a_full_house_is_said_and_a_second_sign_in_replaces_ones_own_desk() -> None:
    with running(desks_open=2) as world:
        first, _ = world.visitor(), world.visitor()
        third = world.visitor(signed_in=False).sign_in()
        assert (third.status_code, third.json()) == (503, {"detail": "login.full"})
        assert first.sign_in().status_code == 204
        first.post("session/end")
        assert world.visitor().desk()["emails"]


def test_a_desk_ends_after_its_hours_even_with_the_agent_at_work() -> None:
    clock = Clock()
    with running(Claude(wait=5.0), clock=clock) as world:
        me = world.visitor()
        me.post("run")
        clock.pass_(hours=24, seconds=1)
        assert me.http.get("/api/desk").status_code == 401
        other = world.visitor()  # sweeps, and stops the first desk's agent
        with world.store.tx() as tx:
            assert tx.number("SELECT COUNT(*) FROM desks") == 1
            assert tx.number("SELECT COUNT(*) FROM emails") == 10
        assert other.desk()["running"] is False


def test_start_again_stops_the_agent_and_gives_a_fresh_inbox() -> None:
    with running(Claude(wait=5.0)) as world:
        me = world.visitor()
        old = {e["id"] for e in me.desk()["emails"]}
        me.post("run")
        assert me.desk()["running"] is True
        assert me.post("desk/reset").status_code == 204
        desk = me.desk()
        assert desk["running"] is False
        assert {e["state"] for e in desk["emails"]} == {"new"}
        assert not old & {e["id"] for e in desk["emails"]}


def test_after_a_restart_half_done_emails_are_new_again(tmp_path: Path) -> None:
    store = Store(tmp_path / "desk.sqlite3")
    with running(store=store) as world:
        world.visitor()
        with store.tx() as tx:
            tx.run("UPDATE emails SET state = 'working'")
    with running(store=store), store.tx() as tx:
        assert tx.number("SELECT COUNT(*) FROM emails WHERE state = 'new'") == 10
    store.close()


def test_typed_emails_are_limited_and_cleaned() -> None:
    good = {"from_name": "a", "subject": "b", "body": "c"}
    with running(typed_emails=2) as world:
        me = world.visitor()
        long = me.post("emails", {**good, "body": "x" * 2_001})
        assert (long.status_code, long.json()) == (413, {"detail": "email.too_long"})
        for bad in (
            {"subject": " "},
            {"body": "\n"},
            {"subject": "s" * 201},
            {"from_name": "n" * 81},
            {"more": "1"},
        ):
            assert me.post("emails", {**good, **bad}).status_code == 422
        sent = me.post(
            "emails", {"from_name": ' <b>"Eve"\u202e ', "subject": "a\r\nb", "body": "c\x00d"}
        ).json()
        assert (sent["from"], sent["subject"], sent["body"]) == (
            "b Eve <you@visitor.example.com>",
            "a b",
            "cd",
        )
        assert (sent["source"], sent["state"]) == ("you", "new")
        me.post("desk/reset")  # gives no typed emails back
        assert me.post("emails", {**good, "from_name": ""}).json()["from"].startswith("Visitor")
        third = me.post("emails", good)
        assert (third.status_code, third.json()) == (429, {"detail": "limit.desk"})


def test_a_huge_body_is_refused_before_it_is_read_whole() -> None:
    def endless() -> Iterator[bytes]:  # no Content-Length to go by
        for _ in range(100):
            yield b"x" * 10_000

    with running() as world:
        me = world.visitor()
        for content in (b"x" * 70_000, endless()):
            answer = me.http.post(
                "/api/emails", content=content, headers={"Content-Type": "application/json"}
            )
            assert (answer.status_code, answer.json()) == (413, {"detail": "request.too_large"})


def test_an_invalid_body_is_never_echoed() -> None:
    with running() as world:
        me = world.visitor(signed_in=False)
        answer = me.post("session", {"username": NAME, "password": PASSWORD, "more": PASSWORD})
        assert (answer.status_code, answer.json()) == (422, {"detail": "request.invalid"})


def test_an_edit_to_nothing_is_refused() -> None:
    with running() as world:
        assert world.visitor().post("proposals/x/edit", {"body": "\u200b "}).status_code == 422


def test_every_answer_has_the_security_headers(tmp_path: Path) -> None:
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<!doctype html><title>stub</title>", encoding="utf-8")
    (web / "app.js").write_text("1", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("outside", encoding="utf-8")
    with running(web=web) as world:
        me = world.visitor()
        paths = ("/", "/app.js", "/nope", "/api/desk", "/api/nope", "/api/session", "/%2e%2e/outside.txt")
        answers: list[httpx.Response] = [me.http.get(path) for path in paths]
        answers += [
            me.http.post("/api/run", json={"email_id": 5}),
            me.http.post("/api/run", headers={"Origin": "x"}),
        ]
        assert [a.status_code for a in answers] == [200, 200, 404, 200, 404, 200, 404, 422, 403]
        for answer in answers:
            for name, value in DOOR_HEADERS.items():
                assert answer.headers[name] == value
        assert "stub" in answers[0].text
        assert answers[1].headers["content-type"].startswith("text/javascript")
        assert answers[3].headers["cache-control"] == "no-store"
        for word in ("unsafe-inline", "unsafe-eval", "http:", "https:", "*"):
            assert word not in DOOR_HEADERS["Content-Security-Policy"]
        assert me.http.get("/openapi.json").status_code == 404
        assert me.http.get("/", headers={"Host": "evil.test"}).json() == {"detail": "request.wrong_host"}


def test_the_headers_are_the_platforms_own() -> None:
    assert REQUEST_HEADER == platform.REQUEST_HEADER
    assert DOOR_HEADERS.items() >= platform.SECURITY_HEADERS.items()


def test_the_key_and_the_password_are_never_shown(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    private = "a very private sentence"

    def fault(*_: object, **__: object) -> None:
        raise RuntimeError(f"{KEY} {PASSWORD}")

    with running(Claude(turns=[reply("Thank you for writing to us.")])) as world:
        me = world.visitor()
        me.write_in(private)
        me.run(SAM)
        assert set(world.claude.keys) == {KEY}
        seen.append(json.dumps(me.desk()))
        seen.append(me.sign_in("wrong").text)
        seen += [me.http.get(f"/api/{p}").text for p in ("session", "nope", "health")]
        monkeypatch.setattr("desk.view.desk", fault)
        broken = me.http.get("/api/desk")
        assert (broken.status_code, broken.json()) == (500, {"detail": "server.error"})
    logged = capsys.readouterr()
    everything = "\n".join([*seen, logged.out, logged.err])
    for secret in (KEY, PASSWORD, NAME):
        assert secret not in everything
    assert "RuntimeError" in logged.err
    assert private not in logged.out + logged.err
    assert "Thank you for writing" not in logged.out + logged.err


def test_a_missing_login_file_and_a_broken_store_are_said_as_codes(tmp_path: Path) -> None:
    store = Store(":memory:")
    app = api.create_app(
        Settings(site=SITE, login_file=tmp_path / "none", web_folder=tmp_path / "none"), store
    )
    with TestClient(app, base_url=SITE, headers=HEADERS) as http:
        answer = http.post("/api/session", json={"username": "a", "password": "b"})
        assert (answer.status_code, answer.json()) == (503, {"detail": "secret.missing"})
        assert http.get("/api/health").status_code == 204
        with store.tx() as tx:
            tx.run("DROP TABLE spend")
        assert http.get("/api/health").json() == {"detail": "desk.unavailable"}


def test_live_events_follow_the_desk_and_end_with_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "EVENT_STREAM_SECONDS", 40.0)
    with running() as world:
        me = world.visitor()
        inner, token = parts(world), me.http.cookies["__Host-desk"]
        desk_id = inner.desks.find(token)
        assert desk_id is not None

        async def follow(changes: dict[int, str]) -> list[str]:
            polls = 0

            async def sleep(_: float) -> None:
                nonlocal polls
                polls += 1
                if polls in changes:
                    with world.store.tx() as tx:
                        tx.run(changes[polls])

            return [piece async for piece in versions(inner, desk_id, token, sleep)]

        pieces = asyncio.run(follow({3: "UPDATE desks SET version = 77"}))
        assert pieces[0].startswith('event: desk\ndata: {"version": ')
        assert pieces[1] == 'event: desk\ndata: {"version": 77}\n\n'
        assert set(pieces[2:]) == {": still here\n\n"}
        assert len(asyncio.run(follow({1: "DELETE FROM desks"}))) == 1
        assert inner.streams.open == {}


def test_the_desk_says_when_it_ends_and_a_reset_does_not_change_it() -> None:
    with running() as world:
        me = world.visitor()
        first = me.desk()["session"]
        assert first["seconds_left"] == 24 * 3_600
        world.clock.pass_(hours=1)
        me.post("desk/reset")
        assert me.desk()["session"] == {"ends_at": first["ends_at"], "seconds_left": 23 * 3_600}


def test_the_event_stream_answers_as_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "EVENT_STREAM_SECONDS", 0.2)
    with running() as world:
        me = world.visitor()
        answer = me.http.get("/api/events")
        assert answer.headers["content-type"].startswith("text/event-stream")
        assert answer.text.count("event: desk") == 1
        inner = parts(world)
        inner.streams.open["desk", inner.desks.find(me.http.cookies["__Host-desk"]) or ""] = 6
        assert me.http.get("/api/events").status_code == 429


def test_the_sweeper_deletes_ended_desks_by_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "SWEEP_SECONDS", 0.01)
    clock = Clock()
    with running(clock=clock) as world:
        world.visitor()
        clock.pass_(hours=25)
        left = 1
        while left:
            with world.store.tx() as tx:
                left = tx.number("SELECT COUNT(*) FROM desks")


@pytest.mark.parametrize("content", [b"[" * 60_000, b"\xff", b'{"a":'], ids=["deep", "bytes", "cut"])
def test_a_body_that_is_no_json_gets_a_code_like_any_other(content: bytes) -> None:
    with running() as world:
        me = world.visitor()
        answer = me.http.post("/api/emails", content=content, headers={"Content-Type": "application/json"})
        assert (answer.status_code, answer.json()) == (422, {"detail": "request.invalid"})
