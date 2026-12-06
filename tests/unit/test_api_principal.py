"""Who each request acts for (ADR-042 slice 2): the signed-in person, or the owner where nobody signs in."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.principal import Owner, acting, current
from agentzaaheen.core.api.session import SessionGate
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.store import StoreError, StoreErrorCode
from tests.fixtures.principals import OWNER, OWNER_ID, as_owner
from tests.unit.test_api_session import NOW, OURS, Clock, FakeSignIns, sign_in

WHO = "/api/test-whoami"


def _app(*, sign_ins: FakeSignIns | None = None, owner: Owner | None = None) -> tuple[FastAPI, TestClient]:
    """The app with a route that says who the request acts for (added after, so the gate guards it too)."""
    session = None if sign_ins is None else SessionGate(sign_ins, Clock())
    app = create_app(SamplePortfolio(NOW), session=session, owner=owner)

    @app.post(WHO)
    @app.get(WHO)
    async def whoami() -> dict[str, str]:
        return {"actor": acting().actor, "role": acting().role.value}

    return app, TestClient(app, base_url="http://localhost:8765")


def test_outside_a_request_nobody_acts() -> None:
    assert current() is None


def test_a_signed_in_request_acts_for_the_person_who_signed_in() -> None:
    sign_ins = FakeSignIns()
    _, client = _app(sign_ins=sign_ins)
    sign_in(client)
    assert client.get(WHO).json() == {"actor": OWNER.actor, "role": "owner"}
    client.post("/api/session/sign-out", json={}, headers=OURS)
    assert sign_ins.who == [OWNER_ID]  # the sign-out names whose session it was


def test_a_person_who_lost_their_role_is_signed_out_at_the_next_request() -> None:
    sign_ins = FakeSignIns()
    _, client = _app(sign_ins=sign_ins)
    sign_in(client)
    sign_ins.gone = True
    assert (client.get(WHO).status_code, sign_ins.audits) == (401, ["session.no_access"])
    sign_ins.gone = False
    assert client.get(WHO).status_code == 401  # that session is over: sign in again
    assert (sign_ins.audits, sign_ins.who) == (["session.no_access"], [OWNER_ID])


def test_when_who_is_signed_in_cannot_be_read_nothing_is_done() -> None:
    sign_ins = FakeSignIns()
    _, client = _app(sign_ins=sign_ins)
    sign_in(client)
    sign_ins.unreadable = True
    answer = client.get(WHO)
    assert (answer.status_code, answer.json()) == (503, {"detail": "session.store_unavailable"})
    sign_ins.unreadable = False
    assert client.get(WHO).status_code == 200  # still signed in once it can be read


def test_without_sign_in_each_change_acts_for_the_owner_and_without_one_for_nobody() -> None:
    async def nobody() -> Principal | None:
        return None

    async def broken() -> Principal | None:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    answers = []
    for owner in (as_owner, nobody, broken, None):
        _, client = _app(owner=owner)
        answer = client.post(WHO, json={}, headers=OURS)
        answers.append((answer.status_code, answer.json()))
    assert answers == [
        (200, {"actor": OWNER.actor, "role": "owner"}),
        (401, {"detail": "session.needed"}),
        (503, {"detail": "session.store_unavailable"}),
        (401, {"detail": "session.needed"}),
    ]


def test_without_sign_in_reading_a_page_never_asks_who_the_owner_is() -> None:
    asked: list[bool] = []

    async def counted() -> Principal | None:
        asked.append(True)
        return OWNER

    _, client = _app(owner=counted)
    assert client.get("/api/workspaces").status_code == 200
    assert client.get(WHO).status_code == 401  # a read acts for nobody: it can change nothing
    assert asked == []
