"""A project's own pages: Overview, Proposals, Daily summary, Tech stack, Agents, Messages, Folders.

The live business has its own routes (``portal.live``, registered first) and an empty page where it has
none. For the samples every answer is worked out by ``samples.views`` and every step by ``samples.steps``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from desk.portal import live
from desk.portal.data import empty
from desk.portal.live import library
from desk.portal.live.roles import ROLES
from desk.portal.samples import LIVE, SAMPLES, daily, shown_on, steps, story_of, views
from desk.portal.samples.parts import Folder
from desk.portal.samples.steps import Step
from desk.portal.samples.story import Story
from desk.store import Tx
from desk.world import Mine, W, World

type Json = dict[str, Any]

EMPTY = ("board/email-reports", "emails-waiting", "email-drafts", "email-draft-grants")
READS: dict[str, Callable[[Story], Json]] = {
    "agents": views.agents,
    "agent-status": views.status,
    "proposals": views.proposals,
    "chains": views.chains,
    "chain-results": views.results,
    "agent-schedules": views.schedules,
    "scout": views.scout,
    "setup": views.setup,
    "profile": views.profile,
    "folders": views.folders,
    "left-laptop": views.left_laptop,
    "board": lambda told: {"messages": views.board(told)},
    "summaries": daily.summaries,
    "summaries/days": lambda told: daily.days(told.clock, told.now),
}
# What the page reads with a POST, because in the real app it names people. A sample has no mailbox.
POST_READS: dict[str, Callable[[Story], Json]] = {
    "lessons": views.lessons,
    "emails/recent": lambda _: {
        "may_read": True, "may_write": False, "window_days": 7, "total": 0, "rows": [],
    },
    "board/email-reports": lambda _: {"messages": []},
}  # fmt: skip
SAMPLE_ONLY = "demo.sample_only"  # the page's words for it: ``ui/src/demoWords.ts``
REFUSED = (
    "agents", "agents/{rest:path}", "chains", "chains/{rest:path}", "setup", "setup/options", "archive",
    "archive/options", "folders", "folders/{rest:path}", "scout",
)  # fmt: skip
Id = Annotated[str, Field(min_length=1, max_length=64)]


class Body(BaseModel):
    """What a visitor sends: nothing unknown, everything bounded."""

    model_config = ConfigDict(extra="forbid", str_max_length=2_000)


class Nothing(Body):
    """No words at all."""


class Yes(Body):
    """The answer to the page's question."""

    credential: dict[str, Any] | None = None


class SwitchIn(Body):
    """A switch and a monthly cap in US cents."""

    enabled: bool
    cap_minor: Annotated[int, Field(ge=0, le=100_000_000)] | None = None


class SignedSwitchIn(SwitchIn):
    """The same with the yes."""

    credential: dict[str, Any] | None = None


class ChainOptionsIn(Body):
    """Which change of a chain is asked about. Only going on is possible on a sample."""

    change: Literal["create", "edit", "resume", "remove", "schedule"]
    chain_id: Id | None = None
    chain: dict[str, Any] | None = None
    schedule: dict[str, Any] | None = None


class DecisionIn(Body):
    """What the owner decides about a result."""

    decision: Literal["accepted", "set_aside"]


class WordsIn(Body):
    """A lesson's words, when the owner changed them."""

    text: str | None = None


class SignedWordsIn(WordsIn):
    """The same with the yes."""

    credential: dict[str, Any] | None = None


class TeachIn(Body):
    """A lesson in the owner's own words."""

    applies_to: Annotated[str, Field(max_length=80)]
    text: str


class SeenIn(Body):
    """Which ended tasks were read; none named: all."""

    task_ids: Annotated[list[Id], Field(max_length=50)] | None = None


class PostIn(Body):
    """A message on the board."""

    channel: Literal[
        "project", "help", "board", "team-engineering", "team-product", "team-growth", "team-customers",
        "team-finance", "team-audit", "team-office",
    ] = "project"  # fmt: skip
    kind: Literal["request", "discussion"] = "discussion"
    body: Annotated[str, Field(min_length=1, max_length=1_000)]
    reply_to: Id | None = None


def known(slug: str) -> str:
    """The business, or 404. One this desk does not show yet was refused before (``world.mine_of``)."""
    if slug != LIVE and slug not in SAMPLES:
        raise HTTPException(404, "workspace.unknown")
    return slug


def sample(slug: str) -> str:
    """A sample business, or 404: what the live one has is answered before."""
    if slug not in SAMPLES:
        raise HTTPException(404, "request.unknown" if slug == LIVE else "workspace.unknown")
    return slug


def _told(world: World, mine: str, slug: str) -> Story:
    with world.store.tx() as tx:
        return story_of(tx, mine, sample(slug), world.clock())


def _stepped(world: World, mine: str, slug: str, do: Callable[[Step], Json]) -> Json:
    """One step, whole or not at all."""

    def within(tx: Tx) -> Json:
        return do(Step(tx, mine, sample(slug), world.clock()))

    with world.store.tx() as tx:
        return within(tx)


def register(app: FastAPI) -> None:
    """Every project's routes."""
    _overview(app)
    _reads(app)
    _agents(app)
    _proposals(app)
    _lessons(app)
    _folders(app)
    _refusals(app)


def _overview(app: FastAPI) -> None:
    @app.get("/api/roles")
    async def roles(mine: Mine) -> list[Json]:
        del mine
        return list(ROLES)

    @app.get("/api/agent-list")
    async def agent_list(mine: Mine) -> Json:
        """What "Connect more agents" offers. The same for every desk."""
        del mine
        return library.shown()

    @app.get("/api/workspaces")
    async def every(mine: Mine, world: W) -> list[Json]:
        now = world.clock()
        with world.store.tx() as tx:
            first = live.project(tx, mine, now)
            shown = shown_on(tx, mine)
            return [first, *(views.summary(story_of(tx, mine, slug, now)) for slug in shown)]

    @app.get("/api/workspaces/{slug}")
    async def one(slug: str, mine: Mine, world: W) -> Json:
        now = world.clock()
        with world.store.tx() as tx:
            if known(slug) == LIVE:
                return {"project": live.project(tx, mine, now), "cards": live.cards(tx, mine, now)}
            told = story_of(tx, mine, slug, now)
        return {"project": views.summary(told), "cards": views.cards(told)}


def _reads(app: FastAPI) -> None:
    def add(name: str, read: Callable[[Story], Json] | None) -> None:
        @app.get(f"/api/workspaces/{{slug}}/{name}", name=name)
        async def answer(slug: str, mine: Mine, world: W) -> Any:  # noqa: ANN401  # JSON
            if read is None or known(slug) == LIVE:
                known(slug)
                return empty(f"W/{name}")
            return read(_told(world, mine, slug))

    def add_post(name: str, read: Callable[[Story], Json]) -> None:
        @app.post(f"/api/workspaces/{{slug}}/{name}/read", name=f"{name}/read")
        async def answer(slug: str, body: Nothing, mine: Mine, world: W) -> Json:
            del body
            return read(_told(world, mine, slug))

    for name, read in READS.items():
        add(name, read)
    for name in EMPTY:
        add(name, None)
    for name, read in POST_READS.items():
        add_post(name, read)

    @app.get("/api/workspaces/{slug}/summaries/day/{day}")
    async def summary_on(slug: str, day: date, mine: Mine, world: W) -> Json:
        return daily.summary_on(_told(world, mine, slug), day)

    @app.get("/api/workspaces/{slug}/activity")
    async def activity(slug: str, mine: Mine, world: W, day: date | None = None) -> Json:
        told = _told(world, mine, slug)
        chosen = day or told.clock.day(told.now)
        return {"connected": True, "day": chosen.isoformat(), "changes": daily.activity(told, chosen)}

    @app.get("/api/workspaces/{slug}/agent-tools")
    async def tools(slug: str, mine: Mine) -> list[Json]:
        del mine
        known(slug)
        return []


def _agents(app: FastAPI) -> None:
    base = "/api/workspaces/{slug}"

    @app.get(base + "/agents/{agent_id}/tasks")
    async def tasks(slug: str, agent_id: str, mine: Mine, world: W) -> Json:
        told = _told(world, mine, slug)
        return views.tasks(told, steps.agent_role(told, agent_id))

    @app.get(base + "/agents/{agent_id}/answers")
    async def answers(slug: str, agent_id: str, mine: Mine, world: W) -> Json:
        told = _told(world, mine, slug)
        return views.answers(told, steps.agent_role(told, agent_id))

    @app.post(base + "/agents/{agent_id}/options")
    async def ask_agent(slug: str, agent_id: str, body: SwitchIn, mine: Mine, world: W) -> Json:
        return _stepped(
            world, mine, slug, lambda s: steps.ask_agent(s, agent_id, body.enabled, body.cap_minor)
        )

    @app.post(base + "/agents/{agent_id}")
    async def set_agent(slug: str, agent_id: str, body: SignedSwitchIn, mine: Mine, world: W) -> Json:
        return _stepped(
            world, mine, slug,
            lambda s: steps.set_agent(s, agent_id, body.enabled, body.cap_minor, body.credential),
        )  # fmt: skip

    @app.post(base + "/settings/options")
    async def ask_workspace(slug: str, body: SwitchIn, mine: Mine, world: W) -> Json:
        return _stepped(world, mine, slug, lambda s: steps.ask_workspace(s, body.enabled, body.cap_minor))

    @app.post(base + "/settings")
    async def set_workspace(slug: str, body: SignedSwitchIn, mine: Mine, world: W) -> Json:
        return _stepped(
            world, mine, slug, lambda s: steps.set_workspace(s, body.enabled, body.cap_minor, body.credential)
        )

    @app.post(base + "/tasks/seen")
    async def seen(slug: str, body: SeenIn, mine: Mine, world: W) -> Json:
        return _stepped(world, mine, slug, lambda s: steps.see(s, body.task_ids))

    @app.post(base + "/chains/options")
    async def ask_chain(slug: str, body: ChainOptionsIn, mine: Mine, world: W) -> Json:
        sample(slug)
        if body.change != "resume" or body.chain_id is None:
            raise HTTPException(403, SAMPLE_ONLY)
        chain_id = body.chain_id
        return _stepped(world, mine, slug, lambda s: steps.ask_resume(s, chain_id))

    @app.post(base + "/chains/{chain_id}/pause")
    async def pause(slug: str, chain_id: str, body: Nothing, mine: Mine, world: W) -> Json:
        del body
        return _stepped(world, mine, slug, lambda s: steps.pause_chain(s, chain_id))

    @app.post(base + "/chains/{chain_id}/resume")
    async def resume(slug: str, chain_id: str, body: Yes, mine: Mine, world: W) -> Json:
        return _stepped(world, mine, slug, lambda s: steps.resume_chain(s, chain_id, body.credential))

    @app.post(base + "/board", status_code=201)
    async def post(slug: str, body: PostIn, mine: Mine, world: W) -> Json:
        return _stepped(
            world, mine, slug, lambda s: steps.post(s, body.channel, body.kind, body.body, body.reply_to)
        )


def _proposals(app: FastAPI) -> None:
    base = "/api/workspaces/{slug}"

    @app.post(base + "/proposals/{proposal_id}/options")
    async def ask(slug: str, proposal_id: str, body: Nothing, mine: Mine, world: W) -> Json:
        del body
        return _stepped(world, mine, slug, lambda s: steps.ask_proposal(s, proposal_id))

    @app.post(base + "/proposals/{proposal_id}/approve")
    async def approve(slug: str, proposal_id: str, body: Yes, mine: Mine, world: W) -> Json:
        return _stepped(world, mine, slug, lambda s: steps.approve_proposal(s, proposal_id, body.credential))

    @app.post(base + "/proposals/{proposal_id}/reject")
    async def reject(slug: str, proposal_id: str, body: Nothing, mine: Mine, world: W) -> Json:
        del body
        return _stepped(world, mine, slug, lambda s: steps.reject_proposal(s, proposal_id))

    @app.post(base + "/proposals/{proposal_id}/again")
    async def again(slug: str, proposal_id: str, body: Nothing, mine: Mine, world: W) -> Json:
        del body
        return _stepped(world, mine, slug, lambda s: steps.propose_again(s, proposal_id))

    @app.post(base + "/chain-results/{result_id}/decide")
    async def decide(slug: str, result_id: str, body: DecisionIn, mine: Mine, world: W) -> Json:
        return _stepped(world, mine, slug, lambda s: steps.decide(s, result_id, body.decision))


def _lessons(app: FastAPI) -> None:
    base = "/api/workspaces/{slug}/lessons"

    @app.post(base + "/teach")
    async def teach(slug: str, body: TeachIn, mine: Mine, world: W) -> Json:
        return _stepped(world, mine, slug, lambda s: steps.teach(s, body.applies_to, body.text))

    @app.post(base + "/export")
    async def export(slug: str, body: Nothing, mine: Mine, world: W, response: Response) -> Json:
        del body
        told = _told(world, mine, slug)
        name = f"lessons-{slug}-{told.clock.day(told.now).isoformat()}.json"
        response.headers["Content-Disposition"] = f'attachment; filename="{name}"'
        return {"project": slug, "sample": True, "lessons": views.lessons(told)["lessons"]}

    @app.post(base + "/{lesson_id}/evidence/read")
    async def evidence(slug: str, lesson_id: str, body: Nothing, mine: Mine, world: W) -> Json:
        del body
        told = _told(world, mine, slug)
        return views.evidence(told, steps.lesson(told, lesson_id))

    @app.post(base + "/{lesson_id}/accept/options")
    async def ask(slug: str, lesson_id: str, body: WordsIn, mine: Mine, world: W) -> Json:
        return _stepped(world, mine, slug, lambda s: steps.ask_lesson(s, lesson_id, body.text))

    @app.post(base + "/{lesson_id}/accept")
    async def accept(slug: str, lesson_id: str, body: SignedWordsIn, mine: Mine, world: W) -> Json:
        return _stepped(
            world, mine, slug, lambda s: steps.accept_lesson(s, lesson_id, body.text, body.credential)
        )

    def simple(name: str, do: Callable[[Step, str], Json]) -> None:
        @app.post(f"{base}/{{lesson_id}}/{name}", name=f"lesson/{name}")
        async def change(slug: str, lesson_id: str, body: Nothing, mine: Mine, world: W) -> Json:
            del body
            return _stepped(world, mine, slug, lambda s: do(s, lesson_id))

    simple("set-aside", steps.set_lesson_aside)
    simple("switch-off", lambda s, lesson_id: steps.switch_lesson(s, lesson_id, False))  # off
    simple("switch-on", lambda s, lesson_id: steps.switch_lesson(s, lesson_id, True))  # on
    simple("delete", steps.delete_lesson)


def _folders(app: FastAPI) -> None:
    base = "/api/workspaces/{slug}/folders/{folder_id}"

    def inside(world: World, mine: str, slug: str, folder_id: str) -> Folder:
        found = views.folder(_told(world, mine, slug), folder_id)
        if found is None:
            raise HTTPException(404, "folders.no_such_folder")
        return found

    @app.get(base + "/list")
    async def browse(slug: str, folder_id: str, mine: Mine, world: W, path: str = "") -> Json:
        found = views.listing(inside(world, mine, slug, folder_id), path.strip("/"))
        if found is None:
            raise HTTPException(404, "bridge.not_found")
        return found

    @app.get(base + "/read")
    async def read(slug: str, folder_id: str, mine: Mine, world: W, path: str) -> Json:
        folder = inside(world, mine, slug, folder_id)
        if path in folder.blocked:
            raise HTTPException(403, "bridge.blocked_name")
        if path not in folder.files:
            raise HTTPException(404, "bridge.not_found")
        return {"name": path, "text": folder.files[path], "cut": False}

    @app.get(base + "/search")
    async def search(slug: str, folder_id: str, mine: Mine, world: W, q: str) -> Json:
        words = q.lower().split()
        if not 1 <= len(words) <= 10:  # as the real bridge asks
            raise HTTPException(422, "bridge.bad_query")
        return views.search(inside(world, mine, slug, folder_id), words)


def _refusals(app: FastAPI) -> None:
    """Every other change of a sample is refused, in words, before its body is read."""

    async def refuse(slug: str, mine: Mine) -> None:
        del mine
        sample(slug)
        raise HTTPException(403, SAMPLE_ONLY)

    for path in REFUSED:
        app.api_route(
            f"/api/workspaces/{{slug}}/{path}", methods=["POST", "PUT", "PATCH", "DELETE"], name=f"no: {path}"
        )(refuse)
