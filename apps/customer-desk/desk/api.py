"""The web side: the routes under ``/api`` and the page's own files.

Every route but the sign-in and the health check gets its desk from the caller's
cookie (:data:`Mine`), never from the request, so no route can name another desk.
Refusals are codes: ``{"detail": "login.wrong"}``.
"""

from __future__ import annotations

import asyncio
import json
import mimetypes
import sqlite3
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from datetime import UTC, datetime
from functools import partial
from typing import Any, Literal, Self

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from agentzaaheen.core.sdk.injection import injection_signs
from desk import (
    abilities,
    approvals,
    chat,
    files,
    lessons,
    portal,
    repository,
    rules,
    seed,
    setup,
    site,
    view,
)
from desk.agent import Agent
from desk.board import Board
from desk.checks import MAX_REPLY
from desk.config import SecretMissingError, Settings, read_logins
from desk.content import Writer
from desk.guard import VISITOR_KEY, Guard
from desk.host import ModelHost, host_for
from desk.limits import (
    GUEST,
    LIMIT_UNAVAILABLE,
    Budget,
    Counter,
    LimitError,
    Who,
    total_micro,
)
from desk.list_reader import ListReader
from desk.log import note
from desk.model import Model
from desk.portal.live.office import fill_folder
from desk.repository import Repositories
from desk.runner import BusyError, Runner
from desk.scout import Scout
from desk.sessions import COOKIE, Desks, DesksFullError, Login, ManyDesksError, role_of
from desk.shift import ALL_JOBS, Job, Plan, RunJob, Shift
from desk.store import Row, Store
from desk.turns import Turns
from desk.words import cleaned
from desk.world import Mine, Streams, W, World, end_desk, of_app, quiet, who_is

SWEEP_SECONDS = 300.0
EVENT_POLL_SECONDS = 0.4
EVENT_BEAT_SECONDS = 15.0
EVENT_STREAM_SECONDS = 600.0  # then the page's EventSource connects again
REPOSITORIES_PER_HOUR = 5  # one address

# Windows may give .js as text/plain, which browsers refuse together with "nosniff".
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("font/woff2", ".woff2")


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginBody(_Body):
    """The sign-in form."""

    username: str = Field(max_length=200)
    password: SecretStr = Field(max_length=400)


class RunBody(_Body):
    """The whole shift, one job, or one email."""

    email_id: str | None = Field(default=None, max_length=64)
    job: RunJob | None = None
    topic: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _one_wish(self) -> Self:
        if self.email_id is not None and self.job is not None:
            raise ValueError("a job or an email, not both")
        if self.topic is not None and (self.job != "content" or injection_signs(self.topic)):
            raise ValueError("a topic is for the content job, in plain words")
        return self


class StartBody(_Body):
    """What the visitor brings."""

    source: Literal["sample", "files", "repository"]
    repository: str | None = Field(default=None, max_length=200)
    what: Literal["business", "website", "shop", "app", "saas"] | None = None
    how: Literal["github", "folder"] | None = None

    @model_validator(mode="after")
    def _named(self) -> Self:
        if (self.source == "repository") != (self.repository is not None):
            raise ValueError("a repository is named exactly when one is brought")
        return self


class TeamBody(_Body):
    """The areas the owner says yes to."""

    areas: list[str] = Field(min_length=1, max_length=20)


class OptionBody(_Body):
    """The service a pillar is connected with. There is no place for a key: it is a sample."""

    option: str = Field(max_length=40)


class NothingBody(_Body):
    """No wish beyond the address."""


class SwitchBody(_Body):
    """A connection on or off."""

    on: bool


class EditBody(_Body):
    """The reply in the owner's own words."""

    body: str = Field(min_length=1, max_length=MAX_REPLY)


class ApproveBody(_Body):
    """The digest of the text the person saw."""

    digest: str = Field(max_length=128)


class TurnDownBody(_Body):
    """Why not, if they want to say."""

    reason: str | None = Field(default=None, max_length=500)


class EmailBody(_Body):
    """An email the visitor types as a customer."""

    from_name: str = Field(max_length=80)
    subject: str = Field(max_length=200)
    body: str = Field(max_length=20_000)


class ChatBody(_Body):
    """A question or a wish, and which AI should answer."""

    message: str = Field(max_length=4_000)
    model: str | None = Field(default=None, max_length=20)


class LessonBody(_Body):
    """Accept a lesson, or switch it off."""

    state: Literal["active", "off"]


def _session_routes(app: FastAPI) -> None:
    @app.get("/api/health", status_code=204)
    async def health(world: W) -> None:
        total_micro(world.store)

    @app.get("/api/demo")
    async def demo(world: W) -> dict[str, bool]:
        return {"scripted": world.fake_model}  # the page's bar says so when no real AI answers

    @app.get("/api/session")
    async def session(request: Request, world: W) -> dict[str, bool]:
        signed_in = world.desks.find(request.cookies.get(COOKIE)) is not None
        return {"required": True, "signed_in": signed_in}

    @app.post("/api/session", status_code=204)
    async def sign_in(body: LoginBody, request: Request, response: Response, world: W) -> None:
        who = request.scope[VISITOR_KEY]
        tried = f"{who}|{body.username}"  # so wrong tries at one login never shut out the other
        if wait := world.wrong.wait(tried):
            raise HTTPException(429, "login.wait", headers={"Retry-After": str(wait)})
        role = role_of(world.login, body.username, body.password.get_secret_value())
        if role is None:
            world.wrong.add(tried)
            note("login_refused")
            raise HTTPException(401, "login.wrong")
        await sweep(world)
        visitor = world.store.visitor_key(who)
        try:
            world.desks.may_open(visitor, role)
            before = world.desks.find(request.cookies.get(COOKIE)) or world.desks.longest_idle(role)
        except ManyDesksError as exc:
            raise HTTPException(429, exc.code) from None
        except DesksFullError as exc:
            raise HTTPException(503, exc.code) from None
        if before is not None:
            await end_desk(world, before)
        token = world.desks.open(visitor, role)
        seconds = int(world.settings.desk_hours * 3600)
        response.set_cookie(
            COOKIE, token, max_age=seconds, path="/", secure=True, httponly=True, samesite="strict"
        )


def _session(desk: Row | None, world: World) -> dict[str, Any] | None:
    """When this demo ends, so the page can tell that from signing out in another tab."""
    if desk is None:
        return None
    left = (datetime.fromisoformat(desk["ends_at"]) - world.clock()).total_seconds()
    return {"ends_at": desk["ends_at"], "seconds_left": max(0, int(left))}


def _desk_routes(app: FastAPI) -> None:
    @app.post("/api/desk/reset", status_code=204)
    async def reset(mine: Mine, world: W) -> None:
        await quiet(world, mine)
        world.desks.reset(mine)

    @app.get("/api/events")
    async def events(mine: Mine, request: Request, world: W) -> StreamingResponse:
        leave = world.streams.enter(who_is(world, mine), mine)  # counted here, before anything can wait
        if leave is None:
            raise HTTPException(429, "request.too_many")
        pieces = versions(world, mine, request.cookies.get(COOKIE))
        return _Events(pieces, leave)


def _first_desk_routes(app: FastAPI) -> None:
    @app.post("/api/session/end", status_code=204)
    async def sign_out(request: Request, response: Response, world: W) -> None:
        desk_id = world.desks.find(request.cookies.get(COOKIE))
        if desk_id is not None:
            await end_desk(world, desk_id)
        response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")

    @app.get("/api/desk")
    async def desk(mine: Mine, world: W) -> dict[str, Any]:
        with world.store.tx() as tx:
            whole = view.desk(
                tx,
                mine,
                world.settings,
                model=model_of(world),
                running=world.runner.running(mine),
                job=world.runner.job(mine),
                fake_model=world.fake_model,
            )
            ends = tx.one("SELECT ends_at FROM desks WHERE id = ?", mine)
            return {**whole, "chat": chat.shown(tx, mine, world.chat), "session": _session(ends, world)}

    @app.post("/api/run", status_code=202)
    async def run(mine: Mine, world: W, body: RunBody | None = None) -> dict[str, Any]:
        return start_run(world, mine, body or RunBody())


def start_run(world: World, desk_id: str, wish: RunBody) -> dict[str, Any]:
    """Start the whole shift, one job or one email: for the button and for the chat alike."""
    if world.runner.running(desk_id):
        raise HTTPException(409, BusyError.code)
    jobs: tuple[Job, ...] = ALL_JOBS
    if wish.email_id is not None:
        jobs = ("inbox",)
    elif wish.job is not None:
        jobs = (wish.job,)
    allowed(world, desk_id, jobs)
    ids = _emails_to_do(world, desk_id, wish.email_id) if "inbox" in jobs else []
    if {"inbox", "content"} & set(jobs):  # the website can do without a model, and the report needs none
        world.model.check(desk_id)
    if jobs == ("inbox",) and not ids:
        return {"emails": 0, "jobs": []}
    if not {"inbox", "content"} & set(jobs):
        _count_free_run(world, desk_id)
    topic = cleaned(wish.topic or "").strip() or None
    world.runner.start(desk_id, Plan(jobs, ids, topic=topic))
    _touch(world, desk_id)
    return {"emails": len(ids), "jobs": list(jobs)}


def _count_free_run(world: World, desk_id: str) -> None:
    """Runs that go on without money are counted too, so nobody can fill the disk with them.

    A website run may ask the AI about a new price list. It counts all the same: when the money is gone
    it still runs, on the rules, and nothing but this count would end that.
    """
    with world.store.tx() as tx:
        counted = tx.run(
            "UPDATE desks SET free_runs = free_runs + 1 WHERE id = ? AND free_runs < ?",
            desk_id,
            world.settings.free_runs,
        )
    if counted != 1:
        raise HTTPException(429, "limit.desk")


def start_prepare(world: World, desk_id: str, email_id: str) -> None:
    """Have a reply written that the owner asked for: for the button and for the chat alike."""
    if world.runner.running(desk_id):
        raise HTTPException(409, BusyError.code)
    with world.store.tx() as tx:
        email = tx.one("SELECT * FROM emails WHERE id = ? AND desk_id = ?", email_id, desk_id)
    if email is None:
        raise HTTPException(404, lessons.EMAIL_UNKNOWN)
    if not rules.may_prepare(email):
        raise HTTPException(409, "email.not_preparable")
    allowed(world, desk_id, ("inbox",))
    world.model.check(desk_id)
    world.runner.start(desk_id, Plan(("inbox",), [email_id], prepare=True))
    _touch(world, desk_id)


def allowed(world: World, desk_id: str, jobs: tuple[Job, ...]) -> None:
    """Refuse a run in the middle of the journey, and a single job the owner's choices leave out."""
    with world.store.tx() as tx:
        if setup.unfinished(tx, desk_id):
            raise HTTPException(409, "setup.unfinished")
        code = setup.refusal(tx, desk_id, jobs[0]) if len(jobs) == 1 else None
    if code is not None:
        raise HTTPException(409, code)


async def _repository(world: World, who: Who, address: str | None) -> repository.Documents | None:
    """Read the public repository the visitor named, if they named one."""
    if address is None:
        return None
    name = repository.name_of(address)
    if world.repositories is None:
        raise HTTPException(503, "repository.unavailable")
    if who.role != GUEST:
        return await world.repositories.read(name)
    if world.asked.wait(who.visitor):
        raise HTTPException(429, "request.too_many")
    world.asked.add(who.visitor)
    return await world.repositories.read(name, organiser=False)


def _platform_routes(app: FastAPI) -> None:
    @app.get("/api/platform")
    async def whole(mine: Mine, world: W) -> dict[str, object]:
        del mine
        return {**abilities.shown(), "repository": world.repositories is not None}


def _not_while_scouting(world: World, desk_id: str) -> None:
    """The scout's answer proposes a team, so nothing is decided while it still reads."""
    if world.runner.job(desk_id) == "scout":
        raise HTTPException(409, BusyError.code)


def _setup_routes(app: FastAPI, *, any_source: bool) -> None:
    """The set-up. ``any_source``: also a visitor's own files or repository, for the engine's tests only."""

    def scout(world: World, desk_id: str) -> None:
        world.runner.start(desk_id, Plan(("scout",)))
        _touch(world, desk_id)

    @app.post("/api/setup/start", status_code=202)
    async def start(body: StartBody, mine: Mine, world: W) -> None:
        if body.source != "sample" and not any_source:
            raise HTTPException(422, "request.invalid")
        if world.runner.running(mine):
            raise HTTPException(409, BusyError.code)
        world.model.check(mine)
        documents = await _repository(world, who_is(world, mine), body.repository)
        if world.runner.running(mine):  # somebody was faster while GitHub answered
            raise HTTPException(409, BusyError.code)
        with world.store.tx() as tx:
            if documents is not None:
                repository.keep(tx, mine, documents)
            setup.start(tx, mine, body.source, world.clock(), what=body.what, how=body.how)
            if body.source == "sample":  # its price list comes with it
                fill_folder(tx, mine, world.clock())
        scout(world, mine)

    @app.post("/api/setup/scout", status_code=202)
    async def look_again(mine: Mine, world: W) -> None:
        if world.runner.running(mine):
            raise HTTPException(409, BusyError.code)
        with world.store.tx() as tx:
            setup.again(tx, mine)
        world.model.check(mine)
        scout(world, mine)

    @app.post("/api/setup/by-hand", status_code=204)
    async def by_hand(body: StartBody, mine: Mine, world: W) -> None:
        """On to the team without the scout: it cannot run at the spending limit, or it failed."""
        if body.source != "sample":
            raise HTTPException(422, "request.invalid")
        _not_while_scouting(world, mine)
        with world.store.tx() as tx:
            setup.start(tx, mine, body.source, world.clock(), what=body.what, how=body.how)
            fill_folder(tx, mine, world.clock())
            setup.by_hand(tx, mine, world.clock())

    @app.post("/api/setup/team", status_code=204)
    async def team(body: TeamBody, mine: Mine, world: W) -> None:
        _not_while_scouting(world, mine)
        with world.store.tx() as tx:
            setup.approve_team(tx, mine, body.areas, world.clock())

    _pillar_routes(app)
    _way_out_routes(app)


def _way_out_routes(app: FastAPI) -> None:
    @app.post("/api/setup/finish", status_code=204)
    async def finish(mine: Mine, world: W) -> None:
        _not_while_scouting(world, mine)
        with world.store.tx() as tx:
            setup.finish(tx, mine, world.clock())

    @app.post("/api/setup/skip", status_code=204)
    async def skip(mine: Mine, world: W) -> None:
        """A shortcut for tests and tools. No page offers it: a visitor walks through the set-up."""
        if world.runner.job(mine) == "scout":
            await world.runner.stop(mine)
        with world.store.tx() as tx:
            tx.run(
                "UPDATE jobs SET state = 'new' WHERE desk_id = ? AND job = 'scout' AND state = 'working'",
                mine,
            )
            setup.skip(tx, mine, world.clock())


def _pillar_routes(app: FastAPI) -> None:
    @app.post("/api/setup/pillars", status_code=204)
    async def connect_rest(body: NothingBody, mine: Mine, world: W) -> None:
        del body
        _not_while_scouting(world, mine)
        with world.store.tx() as tx:
            setup.connect_rest(tx, mine, world.clock())

    @app.post("/api/setup/pillars/{pillar}", status_code=204)
    async def connect_one(pillar: str, body: OptionBody, mine: Mine, world: W) -> None:
        _not_while_scouting(world, mine)
        with world.store.tx() as tx:
            setup.connect_pillars(tx, mine, {pillar: body.option}, world.clock())


def _switch_routes(app: FastAPI) -> None:
    @app.post("/api/connections/{name}", status_code=204)
    async def connect(name: str, body: SwitchBody, mine: Mine, world: W) -> None:
        with world.store.tx() as tx:
            setup.connect(tx, mine, name, world.clock(), is_on=body.on)


def _emails_to_do(world: World, desk_id: str, wanted: str | None) -> list[str]:
    with world.store.tx() as tx:
        if wanted is None:
            rows = tx.all(
                "SELECT id FROM emails WHERE desk_id = ? AND state IN ('new', 'failed') ORDER BY place DESC",
                desk_id,
            )
        else:
            rows = tx.all("SELECT id FROM emails WHERE desk_id = ? AND id = ?", desk_id, wanted)
            if not rows:
                raise HTTPException(404, lessons.EMAIL_UNKNOWN)
    return [row["id"] for row in rows]


def _shop_routes(app: FastAPI) -> None:
    """The made-up website of the caller's own desk (``site``)."""

    @app.get(site.STYLE_PATH)
    async def style() -> Response:
        return Response(site.STYLE, media_type="text/css")

    @app.get("/shop/{path:path}")
    async def page(path: str, request: Request, world: W) -> HTMLResponse:
        desk_id = world.desks.find(request.cookies.get(COOKIE))
        if desk_id is None:
            return HTMLResponse(site.signed_out(), status_code=401)
        with world.store.tx() as tx:
            status, html = site.answer(tx, desk_id, site.ROOT + path)
        return HTMLResponse(html, status_code=status)


def _work_routes(app: FastAPI) -> None:
    @app.post("/api/proposals/{proposal_id}/edit")
    async def edit(proposal_id: str, body: EditBody, mine: Mine, world: W) -> dict[str, Any]:
        text = cleaned(body.body).strip()
        if not text:
            raise HTTPException(422, "request.invalid")
        with world.store.tx() as tx:
            return view.proposal(approvals.edit(tx, mine, proposal_id, text, world.clock()))

    @app.post("/api/proposals/{proposal_id}/approve", status_code=204)
    async def approve(proposal_id: str, body: ApproveBody, mine: Mine, world: W) -> None:
        with world.store.tx() as tx:
            approvals.approve(tx, mine, proposal_id, body.digest, world.clock())

    @app.post("/api/proposals/{proposal_id}/turn-down", status_code=204)
    async def turn_down(proposal_id: str, mine: Mine, world: W, body: TurnDownBody | None = None) -> None:
        reason = cleaned(body.reason or "").strip() if body else ""
        with world.store.tx() as tx:
            approvals.turn_down(tx, mine, proposal_id, reason or None, world.clock())

    @app.post("/api/emails")
    async def write_in(body: EmailBody, mine: Mine, world: W) -> dict[str, Any]:
        name = " ".join(cleaned(body.from_name).translate({ord(c): " " for c in '<>"'}).split())
        subject, text = " ".join(cleaned(body.subject).split()), cleaned(body.body).strip()
        if not subject or not text:
            raise HTTPException(422, "request.invalid")
        if len(text) > world.settings.typed_chars:
            raise HTTPException(413, "email.too_long")
        mail = seed.Mail(name or "Visitor", seed.VISITOR, subject, text)  # its address is ours, so proven
        with world.store.tx() as tx:
            counted = tx.run(
                "UPDATE desks SET typed = typed + 1 WHERE id = ? AND typed < ?",
                mine,
                world.settings.typed_emails,
            )
            if counted != 1:
                raise HTTPException(429, "limit.desk")
            email_id = seed.add_email(tx, mine, mail, world.clock(), "you")
            tx.history(mine, world.clock(), "you", f"You wrote in as a customer: {subject[:80]}")
            return view.one_email(tx, mine, email_id)

    @app.post("/api/emails/{email_id}/prepare", status_code=202)
    async def prepare(email_id: str, mine: Mine, world: W) -> None:
        start_prepare(world, mine, email_id)

    @app.post("/api/emails/{email_id}/handled", status_code=204)
    async def handled(email_id: str, mine: Mine, world: W) -> None:
        with world.store.tx() as tx:
            lessons.handled(tx, mine, email_id, world.clock())

    @app.post("/api/emails/{email_id}/not-important", status_code=204)
    async def not_important(email_id: str, mine: Mine, world: W) -> None:
        with world.store.tx() as tx:
            lessons.mark(tx, mine, email_id, world.clock())

    @app.post("/api/lessons/{lesson_id}", status_code=204)
    async def lesson(lesson_id: str, body: LessonBody, mine: Mine, world: W) -> None:
        with world.store.tx() as tx:
            lessons.set_state(tx, mine, lesson_id, body.state, world.clock())


def _count_file(world: World, who: Who, desk_id: str) -> None:
    """Reading a file takes the processor for a moment, so an address may send only so many."""
    if wait := world.files.wait(who.visitor):
        raise HTTPException(429, "file.too_often", headers={"Retry-After": str(wait)})
    if world.reading.full(who, desk_id):
        raise HTTPException(503, "file.busy", headers={"Retry-After": "2"})
    world.files.add(who.visitor)


def _file_routes(app: FastAPI) -> None:
    @app.post("/api/files")
    async def upload(name: str, request: Request, mine: Mine, world: W) -> dict[str, Any]:
        raw, who = await request.body(), who_is(world, mine)
        if who.role == GUEST:
            _count_file(world, who, mine)
        async with world.reading.turn(who, mine):
            file = await asyncio.to_thread(files.parsed, name[:200], raw)
        with world.store.tx() as tx:
            file_id = files.keep(tx, mine, file, source="you", now=world.clock())
            return view.file(files.one(tx, mine, file_id))


def _first_file_routes(app: FastAPI) -> None:
    @app.post("/api/files/sample")
    async def sample(mine: Mine, world: W) -> dict[str, Any]:
        with world.store.tx() as tx:
            return view.file(files.one(tx, mine, files.add_sample(tx, mine, world.clock())))

    @app.get("/api/files/{file_id}")
    async def read(file_id: str, mine: Mine, world: W) -> dict[str, str]:
        with world.store.tx() as tx:
            row = files.one(tx, mine, file_id)
            return {"id": row["id"], "name": row["name"], "text": row["text"]}

    @app.post("/api/files/{file_id}/remove", status_code=204)
    async def remove(file_id: str, mine: Mine, world: W) -> None:
        with world.store.tx() as tx:
            files.remove(tx, mine, file_id, world.clock())


class ChatDoors:
    """What the chat can set going: exactly these two, with the refusals a button gets."""

    def __init__(self, world: Callable[[], World]) -> None:
        self._world = world

    def start(self, desk_id: str, job: str | None, topic: str | None) -> list[str]:
        """The whole shift, or one job."""
        with _refused():
            started = start_run(self._world(), desk_id, RunBody.model_validate({"job": job, "topic": topic}))
        return [str(name) for name in started["jobs"]]

    def prepare(self, desk_id: str, email_id: str) -> None:
        """A reply for the owner's yes."""
        with _refused():
            start_prepare(self._world(), desk_id, email_id)


@contextmanager
def _refused() -> Iterator[None]:
    try:
        yield
    except HTTPException as exc:
        raise chat.Refused(str(exc.detail)) from None
    except LimitError as exc:
        raise chat.Refused(exc.code) from None


def chat_model(world: World, desk_id: str, wanted: str | None) -> Model:
    """The AI for one more question on this desk now, or the refusal: for every chat box alike."""
    if world.chat.busy(desk_id):
        raise HTTPException(409, "chat.busy")
    model = world.chat.model(wanted)
    if model is None:
        raise HTTPException(409, "chat.model")
    if model.open_calls(desk_id) > world.settings.emails_at_once:  # cleared ones still being paid for
        raise HTTPException(409, "chat.busy")
    model.check(desk_id)
    return model


def _chat_routes(app: FastAPI) -> None:
    @app.post("/api/desk/chat", status_code=202)
    async def ask(body: ChatBody, mine: Mine, world: W) -> dict[str, str]:
        message = cleaned(body.message).strip()
        if not message:
            raise HTTPException(422, "request.invalid")
        if len(message) > chat.MAX_CHARS:
            raise HTTPException(413, "chat.too_long")
        return {"id": world.chat.ask(mine, message, chat_model(world, mine, body.model))}

    @app.post("/api/desk/chat/clear", status_code=204)
    async def clear(mine: Mine, world: W) -> None:
        await world.chat.clear(mine)


def _chat_choices(
    settings: Settings, model: Model, private: Model | None, *, fake: bool
) -> list[chat.Choice]:
    """The AIs by the chat box, each only as far as it is really there."""
    note = "The same agent runs on your own server by a setting. It is not connected in this public demo."
    claude = model if settings.model == "claude" else None
    own = private if claude else model
    name = "Scripted answers, not a real AI" if fake else "Claude"
    cloud = None if fake else "In the cloud, by Anthropic. Your question and the made-up facts go to it."
    return [
        chat.Choice("claude", name, "works_now", cloud if claude else "Not used on this server.", claude),
        chat.Choice("private", "Private AI on your own server", "works_now" if own else "being_built",
                    None if own else note, own),
        chat.Choice("other", "Other AI models", "planned", "More to choose from, by the same setting."),
    ]  # fmt: skip


def model_of(world: World) -> dict[str, str]:
    """Which model answers and where the text is processed, for the page to say."""
    if world.fake_model:
        return {"label": "Scripted answers, not a real AI", "where": "own_server"}
    return {"label": world.model.label, "where": world.model.where}


def _touch(world: World, desk_id: str) -> None:
    with world.store.tx() as tx:
        tx.touch(desk_id)


async def sweep(world: World) -> None:
    """Delete every desk past its time, its running agent first."""
    ended = world.desks.ended()
    for desk_id in ended:
        await end_desk(world, desk_id)
    if ended:
        note("desks_ended", desks=len(ended))


async def versions(
    world: World, desk_id: str, token: str | None, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
) -> AsyncIterator[str]:
    """The live events: the desk's version now and at each change, until the session or the stream ends."""
    last, quiet, lived = -1, 0.0, 0.0
    while lived < EVENT_STREAM_SECONDS:
        version = world.desks.version(desk_id, token)
        if version is None:
            return
        if version != last:
            last, quiet = version, 0.0
            yield f"event: desk\ndata: {json.dumps({'version': version})}\n\n"
        elif quiet >= EVENT_BEAT_SECONDS:
            quiet = 0.0
            yield ": still here\n\n"
        await sleep(EVENT_POLL_SECONDS)
        quiet += EVENT_POLL_SECONDS
        lived += EVENT_POLL_SECONDS


class _Events(StreamingResponse):
    """A stream that is taken off the count however it ends, also before its first piece."""

    def __init__(self, pieces: AsyncIterator[str], ended: Callable[[], None]) -> None:
        super().__init__(pieces, media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})
        self._ended = ended

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send the stream, then count it off."""
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._ended()


_PROPOSAL_STATUS = {approvals.UNKNOWN: 404}
_LESSON_STATUS = {lessons.EMAIL_BUSY: 409, lessons.EMAIL_NOT_YOURS: 409}


def _refusals(app: FastAPI) -> None:
    """Every known error as a code. Nothing a visitor typed, and nothing of an error, is ever echoed."""

    def answer(status: int, code: str) -> JSONResponse:
        return JSONResponse({"detail": code}, status_code=status)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, __: RequestValidationError) -> JSONResponse:
        return answer(422, "request.invalid")

    @app.exception_handler(StarletteHTTPException)
    async def refused(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        unread = exc.status_code == 400  # the framework's own words for a body that is no JSON
        status, code = (422, "request.invalid") if unread else (exc.status_code, str(exc.detail))
        return JSONResponse({"detail": code}, status_code=status, headers=exc.headers)

    @app.exception_handler(LimitError)
    async def limit(_: Request, exc: LimitError) -> JSONResponse:
        return answer(503 if exc.code == LIMIT_UNAVAILABLE else 429, exc.code)

    @app.exception_handler(approvals.ProposalError)
    async def not_sent(_: Request, exc: approvals.ProposalError) -> JSONResponse:
        return answer(_PROPOSAL_STATUS.get(exc.code, 409), exc.code)

    @app.exception_handler(lessons.LessonError)
    async def not_taught(_: Request, exc: lessons.LessonError) -> JSONResponse:
        return answer(_LESSON_STATUS.get(exc.code, 404), exc.code)

    @app.exception_handler(setup.SetupError)
    async def not_now(_: Request, exc: setup.SetupError) -> JSONResponse:
        return answer(exc.status, exc.code)

    @app.exception_handler(repository.RepositoryError)
    async def not_read(_: Request, exc: repository.RepositoryError) -> JSONResponse:
        return answer(exc.status, exc.code)

    @app.exception_handler(files.FileError)
    async def not_taken(_: Request, exc: files.FileError) -> JSONResponse:
        return answer(exc.status, exc.code)

    @app.exception_handler(SecretMissingError)
    async def no_secret(_: Request, exc: SecretMissingError) -> JSONResponse:
        note("secret_missing")
        return answer(503, exc.code)

    @app.exception_handler(sqlite3.Error)
    async def no_store(_: Request, exc: sqlite3.Error) -> JSONResponse:
        note("request_failed", error=type(exc).__name__)
        return answer(503, "desk.unavailable")

    @app.exception_handler(Exception)
    async def fault(_: Request, __: Exception) -> JSONResponse:
        return answer(500, "server.error")  # the guard writes the log line


def _has_organisers(login: Login) -> bool:
    """Whether the login file holds a second login. A missing file is told at the first sign-in."""
    try:
        return len(login()) > 1
    except SecretMissingError:
        return False


def first_page_routes(app: FastAPI) -> None:
    """The routes of the demo's first page, which nobody is served any more.

    They drive the engine directly, with no step through ``portal.yes``, so the real app must not have them:
    ``main`` never asks for them. The engine's tests do, to reach the engine without the dashboard.
    """
    _first_desk_routes(app)
    _first_file_routes(app)
    _work_routes(app)
    _switch_routes(app)
    _chat_routes(app)


def create_app(  # noqa: PLR0913, PLR0915  # each is a separate, explicit part
    settings: Settings,
    store: Store,
    *,
    login: Login | None = None,
    key: Callable[[], SecretStr] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    host: ModelHost | None = None,
    github: httpx.AsyncBaseTransport | None = None,
    fake_model: bool = False,
    first_page: bool = False,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    monotonic: Callable[[], float] = time.monotonic,
) -> ASGIApp:
    """The whole app over an open store. The clock, the login, the key and the network can be stand-ins.

    ``first_page`` is only for the engine's own tests: see :func:`first_page_routes`.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        store.recover()
        logins = login or partial(read_logins, settings)
        two = _has_organisers(logins)
        budget = Budget(store, settings, clock, organisers=two)
        model = Model(
            settings, budget, host or host_for(settings, key=key, transport=transport), organisers=two
        )
        reading = Turns(1)
        board = Board(store, model, settings, clock, monotonic)
        agent = Agent(store, model, settings, clock, monotonic, board)

        shift = Shift(
            agent, Writer(store, model, settings, clock, board),
            Scout(store, model, settings, clock, reading),
            ListReader(store, model, settings, clock, reading), store,
            emails_at_once=settings.at_once(settings.emails_at_once), clock=clock, monotonic=monotonic,
        )  # fmt: skip

        def ended(desk_id: str) -> None:
            with store.tx() as tx:
                tx.touch(desk_id)

        private = None
        if settings.model == "claude" and settings.private_url is not None:
            own = settings.model_copy(update={"model": "private"})
            private = Model(own, budget, host_for(own), organisers=two)
        doors = ChatDoors(lambda: of_app(app))
        talk = chat.Chat(
            store, settings, _chat_choices(settings, model, private, fake=fake_model), doors,
            clock=clock, monotonic=monotonic,
        )  # fmt: skip

        world = World(
            settings, store, model, Runner(shift, ended), talk,
            Desks(store, settings, clock), logins,
            Counter(settings.login_tries, settings.login_minutes * 60, monotonic),
            clock, fake_model, Streams(settings.visitor_streams),
            Repositories(clock, monotonic, github, repository.KEPT_FOR_ORGANISERS if two else 0)
            if settings.public_repositories else None,
            Counter(REPOSITORIES_PER_HOUR, 3_600.0, monotonic),
            Counter(settings.visitor_files, 3_600.0, monotonic), reading,
        )  # fmt: skip
        app.state.world = world

        async def sweeping() -> None:
            while True:
                await asyncio.sleep(SWEEP_SECONDS)
                with suppress(sqlite3.Error):  # tried again next time
                    await sweep(world)

        await sweep(world)
        sweeper = asyncio.create_task(sweeping())
        note("desk_started", fake_model=fake_model)
        try:
            yield
        finally:
            sweeper.cancel()
            for helper in world.helpers:
                await helper.aclose()
            await world.chat.aclose()
            await world.runner.aclose()
            await model.aclose()
            if private is not None:
                await private.aclose()

    app = FastAPI(title="Agent Zaaheen", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    _refusals(app)
    _session_routes(app)
    _desk_routes(app)
    _file_routes(app)
    _shop_routes(app)
    _platform_routes(app)
    _setup_routes(app, any_source=first_page)
    if first_page:
        first_page_routes(app)

    portal.register(app)

    @app.api_route("/api/{rest:path}", methods=["GET", "POST"], include_in_schema=False)
    async def unknown(rest: str) -> None:
        del rest
        raise HTTPException(404, "request.unknown")

    if settings.web_folder.is_dir():
        app.mount("/", StaticFiles(directory=settings.web_folder, html=True))
    return Guard(app, settings, monotonic, Desks(store, settings, clock).role)
