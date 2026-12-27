"""What every route needs: the open app, and the caller's own desk from their cookie."""

from __future__ import annotations

from collections import Counter as Counts
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Protocol

from fastapi import Depends, FastAPI, HTTPException, Request

from desk import chat, setup
from desk.config import Settings
from desk.limits import GUEST, ORGANISER, Counter, Who, who_of
from desk.model import Model
from desk.repository import Repositories
from desk.runner import Runner
from desk.sessions import COOKIE, Desks, Login
from desk.store import Store
from desk.turns import Turns

STREAMS_PER_DESK = 6
STREAMS_IN_ALL = {GUEST: 400, ORGANISER: 300}  # apart, so visitors cannot take the organisers' part


class Streams:
    """The live streams that are open: by desk, by address and by login."""

    def __init__(self, per_visitor: int) -> None:
        self._per_visitor = per_visitor
        self.open: Counts[tuple[str, str]] = Counts()

    def enter(self, who: Who, desk_id: str) -> Callable[[], None] | None:
        """Count one more and get what counts it off again; ``None`` when there are too many."""
        most = {("desk", desk_id): STREAMS_PER_DESK, ("login", who.role): STREAMS_IN_ALL[who.role]}
        if who.role == GUEST:
            most["address", who.visitor] = self._per_visitor
        if any(self.open[key] >= limit for key, limit in most.items()):
            return None
        self.open.update(most.keys())

        def leave() -> None:
            self.open.subtract(most.keys())
            for key in most:
                if not self.open[key]:
                    del self.open[key]

        return leave


class Helper(Protocol):
    """Something that works on desks beside the runner and the chat, and has to stop with them."""

    def busy(self, desk_id: str) -> bool:
        """Whether it is at work on a desk."""
        ...

    async def stop(self, desk_id: str) -> None:
        """Stop its work on a desk and wait until it no longer writes."""
        ...

    async def aclose(self) -> None:
        """Stop everything."""
        ...


@dataclass(frozen=True)
class World:
    """Everything a route needs, made once per app."""

    settings: Settings
    store: Store
    model: Model
    runner: Runner
    chat: chat.Chat
    desks: Desks
    login: Login
    wrong: Counter
    clock: Callable[[], datetime]
    fake_model: bool
    streams: Streams
    repositories: Repositories | None
    asked: Counter  # how often an address brought a repository
    files: Counter  # how often an address sent a file
    reading: Turns  # long texts, one at a time for the whole app
    helpers: list[Helper] = field(default_factory=list)


def of_app(app: FastAPI) -> World:
    """The open app's parts."""
    world: World = app.state.world
    return world


def world_of(request: Request) -> World:
    """The same, for a request."""
    return of_app(request.app)


W = Annotated[World, Depends(world_of)]


def mine_of(request: Request, world: W) -> str:
    """The caller's own desk, or 401.

    The one place every route passes: a business this desk does not show yet has no address on it, 404.
    """
    desk_id = world.desks.find(request.cookies.get(COOKIE))
    if desk_id is None:
        raise HTTPException(401, "login.needed")
    slug = request.path_params.get("slug", setup.OWN)
    if slug != setup.OWN:
        with world.store.tx() as tx:
            if slug not in setup.samples_of(tx, desk_id):
                raise HTTPException(404, "workspace.unknown")
    return desk_id


Mine = Annotated[str, Depends(mine_of)]


def who_is(world: World, desk_id: str) -> Who:
    """Whose desk it is: every share is counted by the address that opened it."""
    with world.store.tx() as tx:
        return who_of(tx, desk_id)


async def quiet(world: World, desk_id: str) -> None:
    """Stop all work on a desk, also what another request starts while this one waits."""
    while (
        any(one.busy(desk_id) for one in world.helpers)
        or world.chat.busy(desk_id)
        or world.runner.running(desk_id)
    ):
        for one in world.helpers:  # first: they may start a run
            await one.stop(desk_id)
        await world.chat.stop(desk_id)
        await world.runner.stop(desk_id)


async def end_desk(world: World, desk_id: str) -> None:
    """Stop its work, then delete a desk."""
    await quiet(world, desk_id)
    world.desks.end(desk_id)
