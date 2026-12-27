"""The Agents tab: the agents with their switches, caps and times, their tasks, and the chains."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from pydantic import Field, StringConstraints, field_validator, model_validator

from desk import api
from desk.portal import state
from desk.portal.live import chains, team
from desk.portal.live.common import HERE, Body, Empty, Id, Json, Signed, options, signed
from desk.portal.live.crew import MAX_TASK, Task, crew_of, seen, settle, tasks
from desk.portal.live.roles import BY_ROLE, WORKERS, Worker
from desk.store import Tx
from desk.words import cleaned, shortened
from desk.world import Mine, W, World

type Day = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
type Clock = Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
MAX_CAP = 10_000_000  # cents


class Switch(Body):
    """On or off, and the monthly cap."""

    enabled: bool
    cap_minor: int | None = Field(ge=0, le=10**15)  # over MAX_CAP it is refused with a reason


class SignedSwitch(Signed, Switch):
    """The same, with the yes it may need."""


class Give(Body):
    """A role to add."""

    role_id: Id


class Ask(Body):
    """A task in the person's own words."""

    task: str = Field(max_length=MAX_TASK)


class SeenBody(Body):
    """Which ended tasks were read; none named: all of them."""

    task_ids: list[Id] | None = Field(default=None, max_length=200)


class Times(Body):
    """A time of day and its weekdays."""

    time: Clock
    days: list[Day] = Field(min_length=1, max_length=7)


class Schedule(Times):
    """When an agent starts by itself, and with which task."""

    task: str = Field(min_length=1, max_length=MAX_TASK)
    on: bool

    @field_validator("task")
    @classmethod
    def _readable(cls, value: str) -> str:
        if not (text := cleaned(value).strip()):
            raise ValueError("a task has words")
        return text


class ScheduleBody(Body):
    """An agent's new schedule."""

    schedule: Schedule


class SignedSchedule(Signed, ScheduleBody):
    """The same, with its yes."""


class ChainBody(Body):
    """A chain as the person writes it."""

    name: str = Field(max_length=200)
    task: str = Field(max_length=4_000)
    steps: list[Id] = Field(max_length=20)


class SignedChain(Signed, ChainBody):
    """The same, with its yes."""


class ChainTimes(Signed):
    """A chain's new schedule, or none."""

    schedule: Times | None


class ChainAsk(Body):
    """Which change to a chain the yes is for."""

    change: Literal["create", "edit", "resume", "remove", "schedule"]
    chain_id: Id | None = None
    chain: ChainBody | None = None
    schedule: Times | None = None

    @model_validator(mode="after")
    def _whole(self) -> Self:
        if (self.change != "create" and self.chain_id is None) or (
            self.change in {"create", "edit"} and self.chain is None
        ):
            raise ValueError("a change names its chain")
        return self


class Decision(Body):
    """What the owner decided about a result."""

    decision: Literal["accepted", "set_aside"]


def _days(times: Times) -> str:
    return "1 day" if len(times.days) == 1 else f"{len(times.days)} days"


def _worker(desk_id: str, wanted: str) -> Worker:
    worker = team.worker_of(desk_id, wanted)
    if worker is None:
        raise HTTPException(404, "run.no_agent")
    return worker


def _model(world: World) -> str:
    return api.model_of(world)["label"]


# ---- tasks as the page reads them


def _task(task: Task) -> Json:
    fields = ("state", "asked_at", "started_at", "finished_at", "outcome", "code", "seen", "answers")
    return {"task_id": task["id"], "task": task["text"], **{key: task[key] for key in fields}}


def status(tx: Tx, desk_id: str, world: World) -> list[Json]:
    """Each agent's newest task in short; the first page's own run counts as working."""
    kept, found = tasks(tx, desk_id), []
    now_at = world.runner.job(desk_id)
    for worker in WORKERS:
        newest = next((task for task in kept if task["role"] == worker.role), None)
        shown = None if newest is None else {key: newest[key] for key in ("state", "finished_at", "seen")}
        if now_at == worker.job and (shown is None or shown["state"] not in {"queued", "running"}):
            shown = {"state": "running", "finished_at": None, "seen": False}
        if shown is not None:
            found.append({"agent_id": team.agent_id(desk_id, worker), **shown})
    return found


def notifications(tx: Tx, desk_id: str, slug: str, name: str) -> list[Json]:
    """The bell: ended tasks nobody read yet (``Notification``), the newest first."""
    return [
        {
            "workspace": slug, "workspace_name": name,
            "agent_id": team.agent_id(desk_id, BY_ROLE[task["role"]]),
            "agent_title": BY_ROLE[task["role"]].title, "task_id": task["id"],
            "task": shortened(task["text"], 120),
            "state": task["state"], "finished_at": task["finished_at"],
        }
        for task in tasks(tx, desk_id)
        if task["role"] in BY_ROLE and task["state"] in {"finished", "failed"} and not task["seen"]
    ]  # fmt: skip


# ---- the agents


def _agent_routes(app: FastAPI) -> None:
    @app.get(f"{HERE}/agents")
    async def agents(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            return team.page(tx, mine, _model(world))

    @app.post(f"{HERE}/agents")
    async def give(body: Give, mine: Mine) -> Json:
        del mine
        code = "agents.already_given" if team.known_role(body.role_id) else "agents.not_allowed"
        raise HTTPException(409, code)  # the four are here from the start; the other roles do not run here

    def rises(tx: Tx, desk_id: str, worker: Worker | None, change: Switch) -> bool:
        """Whether a change lets more happen than now: only then a yes is needed."""
        on = not team.paused(tx, desk_id) if worker is None else team.is_on(tx, desk_id, worker)
        cap = team.project_cap(tx, desk_id) if worker is None else team.agent_cap(tx, desk_id, worker)
        return (change.enabled and not on) or (change.cap_minor or 0) > (cap or 0)

    def about(agent: str, change: Switch) -> list[object]:
        if (change.cap_minor or 0) > MAX_CAP:
            raise HTTPException(422, "agents.cap_too_big")
        return [agent, change.enabled, change.cap_minor]

    def cap_words(cap: int | None) -> str:
        return "no cap" if cap is None else f"a monthly cap of USD {cap / 100:.2f}"

    @app.post(f"{HERE}/settings/options")
    async def project_yes(body: Switch, mine: Mine, world: W) -> Json:
        says = (
            f"Agents of this project: {'on' if body.enabled else 'paused'}, with {cap_words(body.cap_minor)}?"
        )
        with world.store.tx() as tx:
            return options(tx, mine, world.clock(), action="project", about=about("project", body), says=says)

    @app.post(f"{HERE}/settings")
    async def project(body: SignedSwitch, mine: Mine, world: W) -> Json:
        wanted = about("project", body)
        with world.store.tx() as tx:
            if rises(tx, mine, None, body):
                signed(tx, mine, world.clock(), action="project", about=wanted,
                       credential=body.credential, failed="agents.passkey_failed")  # fmt: skip
            team.set_project(tx, mine, enabled=body.enabled, cap=body.cap_minor)
            said = f"on, with {cap_words(body.cap_minor)}" if body.enabled else "paused"
            tx.history(mine, world.clock(), "you", f"You set the project's agents: {said}.")
            return team.page(tx, mine, _model(world))

    @app.post(HERE + "/agents/{agent}/options")
    async def agent_yes(agent: str, body: Switch, mine: Mine, world: W) -> Json:
        worker = _worker(mine, agent)
        says = f"{worker.title}: {'on' if body.enabled else 'off'}, with {cap_words(body.cap_minor)}?"
        with world.store.tx() as tx:
            return options(tx, mine, world.clock(), action="agent", about=about(agent, body), says=says)

    @app.post(HERE + "/agents/{agent}")
    async def one(agent: str, body: SignedSwitch, mine: Mine, world: W) -> Json:
        worker, wanted = _worker(mine, agent), about(agent, body)
        with world.store.tx() as tx:
            if rises(tx, mine, worker, body):
                signed(tx, mine, world.clock(), action="agent", about=wanted,
                       credential=body.credential, failed="agents.passkey_failed")  # fmt: skip
            team.set_agent(tx, mine, worker, enabled=body.enabled, cap=body.cap_minor)
            said = f"{'on' if body.enabled else 'off'}, with {cap_words(body.cap_minor)}"
            tx.history(mine, world.clock(), "you", f"You set {worker.title}: {said}.")
            return team.page(tx, mine, _model(world))

    @app.get(f"{HERE}/agent-tools")
    async def tools(mine: Mine) -> list[Json]:
        del mine
        return []

    @app.get(f"{HERE}/email-draft-grants")
    async def grants(mine: Mine) -> Json:
        return {"agents": [team.agent_id(mine, WORKERS[0])]}

    @app.post(HERE + "/agents/{agent}/email-draft/remove")
    async def no_drafts(agent: str, body: Empty, mine: Mine) -> Json:
        del body
        _worker(mine, agent)
        raise HTTPException(409, "tool_grant.not_allowed")  # switching the agent off is what stops it here


def _task_routes(app: FastAPI) -> None:
    @app.post(HERE + "/agents/{agent}/ask")
    async def ask(agent: str, body: Ask, mine: Mine, world: W) -> Json:
        worker = _worker(mine, agent)
        return {"verdict": "ask.started", "task_id": crew_of(world).give(mine, worker, body.task)}

    @app.get(HERE + "/agents/{agent}/tasks")
    async def listed(agent: str, mine: Mine, world: W) -> Json:
        worker = _worker(mine, agent)
        with world.store.tx() as tx:
            settle(tx, mine, world)
            found = [_task(task) for task in tasks(tx, mine) if task["role"] == worker.role]
        return {"connected": True, "tasks": found}

    @app.get(HERE + "/agents/{agent}/answers")
    async def answered(agent: str, mine: Mine, world: W) -> Json:
        worker = _worker(mine, agent)
        with world.store.tx() as tx:
            kept = [task for task in tasks(tx, mine) if task["role"] == worker.role]
        runs = [
            {
                "run_id": task["id"], "started_at": task["started_at"], "outcome": task["outcome"],
                "code": task["code"], "answers": task["answers"],
            }
            for task in kept
            if task["started_at"] is not None and task["outcome"] is not None
        ]  # fmt: skip
        return {"working": any(task["state"] in {"queued", "running"} for task in kept), "runs": runs}

    @app.get(f"{HERE}/agent-status")
    async def states(mine: Mine, world: W) -> Json:
        crew_of(world).start_clock()
        with world.store.tx() as tx:
            settle(tx, mine, world)
            return {"agents": status(tx, mine, world)}

    @app.post(f"{HERE}/tasks/seen")
    async def read(body: SeenBody, mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            return {"marked": seen(tx, mine, body.task_ids)}


def _schedule_routes(app: FastAPI) -> None:
    def about(agent: str, schedule: Schedule) -> list[object]:
        return [agent, schedule.model_dump()]

    @app.get(f"{HERE}/agent-schedules")
    async def all_times(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            return team.schedules(tx, mine)

    @app.post(HERE + "/agents/{agent}/schedule/options")
    async def time_yes(agent: str, body: ScheduleBody, mine: Mine, world: W) -> Json:
        worker, wanted = _worker(mine, agent), body.schedule
        says = f"{worker.title} does not start by itself any more?"
        if wanted.on:
            says = f"{worker.title} starts by itself at {wanted.time}, on {_days(wanted)} a week?"
        with world.store.tx() as tx:
            return options(tx, mine, world.clock(), action="schedule", about=about(agent, wanted), says=says)

    @app.put(HERE + "/agents/{agent}/schedule")
    async def set_time(agent: str, body: SignedSchedule, mine: Mine, world: W) -> Json:
        worker, wanted, now = _worker(mine, agent), body.schedule, world.clock()
        with world.store.tx() as tx:
            signed(tx, mine, now, action="schedule", about=about(agent, wanted), credential=body.credential,
                   failed="agents.passkey_failed")  # fmt: skip
            team.set_schedule(tx, mine, worker, wanted.model_dump(), now)
            tx.history(mine, now, "you", f"You set when {worker.title} starts by itself.")
            return team.schedules(tx, mine)


# ---- chains


def _checked(desk_id: str, wanted: ChainBody) -> Json:
    """A chain's own fields, or the page's code for what is wrong with them."""
    name, task = " ".join(cleaned(wanted.name).split()), cleaned(wanted.task).strip()
    if not 1 <= len(name) <= 80 or "/" in name or not name.isprintable():
        raise HTTPException(422, "chain.bad_name")
    if not 1 <= len(task) <= MAX_TASK:
        raise HTTPException(422, "chain.bad_task")
    if not 2 <= len(wanted.steps) <= 5 or len(set(wanted.steps)) != len(wanted.steps):
        raise HTTPException(422, "chain.bad_steps")
    found = [team.worker_of(desk_id, step) for step in wanted.steps]
    known = [worker.role for worker in found if worker is not None]
    if len(known) != len(found):
        raise HTTPException(422, "chain.unknown_agent")
    return {"name": name, "task": task, "roles": known}


def _chain(tx: Tx, desk_id: str, chain_id: str) -> Json:
    chain = chains.one(tx, desk_id, chain_id)
    if chain is None:
        raise HTTPException(404, "chain.unknown")
    return chain


def _still(chain: Json) -> Json:
    if (chain["last_run"] or {}).get("state") == "running":
        raise HTTPException(409, "chain.busy")
    return chain


def _tell(tx: Tx, desk_id: str, world: World, text: str) -> None:
    tx.history(desk_id, world.clock(), "you", text)


def _chain_yes(change: str, chain_id: str | None, wanted: object) -> list[object]:
    return [change, chain_id, wanted]


def _sign(  # noqa: PLR0913, PLR0917  # one part of the yes each
    tx: Tx, mine: str, now: datetime, change: str, chain_id: str | None, wanted: object, body: Signed
) -> None:
    signed(tx, mine, now, action="chain", about=_chain_yes(change, chain_id, wanted),
           credential=body.credential, failed="chain.passkey_failed")  # fmt: skip


def _chain_routes(app: FastAPI) -> None:
    @app.get(f"{HERE}/chains")
    async def listed(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            settle(tx, mine, world)
            return chains.page(tx, mine)

    @app.post(f"{HERE}/chains/options")
    async def chain_yes(body: ChainAsk, mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            name = body.chain.name if body.chain else _chain(tx, mine, body.chain_id or "")["name"]
            wanted: Any = None
            if body.chain is not None:
                wanted = _checked(mine, body.chain)
            elif body.change == "schedule":
                wanted = None if body.schedule is None else body.schedule.model_dump()
            says = f"{body.change.capitalize()} the chain “{name[:80]}”?"
            if body.change == "schedule":
                says = f"The chain “{name[:80]}” does not start by itself any more?"
                if (times := body.schedule) is not None:
                    says = (
                        f"The chain “{name[:80]}” starts by itself at {times.time}, on {_days(times)} a week?"
                    )
            about = _chain_yes(body.change, body.chain_id, wanted)
            return options(tx, mine, world.clock(), action="chain", about=about, says=says)

    @app.post(f"{HERE}/chains")
    async def create(body: SignedChain, mine: Mine, world: W) -> Json:
        wanted, now = _checked(mine, body), world.clock()
        with world.store.tx() as tx:
            if len(chains.all_of(tx, mine)) >= chains.MOST_CHAINS:
                raise HTTPException(409, state.FULL)
            _sign(tx, mine, now, "create", None, wanted, body)
            chains.keep(
                tx,
                mine,
                {"id": str(uuid4()), **wanted, "state": "on", "last_run": None, "schedule": None},
                new=True,
            )
            tx.history(mine, now, "you", f"You made the chain {wanted['name']}.")
            return chains.page(tx, mine)

    @app.patch(HERE + "/chains/{chain_id}")
    async def edit(chain_id: str, body: SignedChain, mine: Mine, world: W) -> Json:
        wanted = _checked(mine, body)
        with world.store.tx() as tx:
            chain = _still(_chain(tx, mine, chain_id))
            _sign(tx, mine, world.clock(), "edit", chain_id, wanted, body)
            chains.keep(tx, mine, {**chain, **wanted}, new=True)
            _tell(tx, mine, world, f"You changed the chain {wanted['name']}.")
            return chains.page(tx, mine)


def _chain_state_routes(app: FastAPI) -> None:
    @app.post(HERE + "/chains/{chain_id}/pause")
    async def pause(chain_id: str, body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            chain = _chain(tx, mine, chain_id)
            chains.keep(tx, mine, {**chain, "state": "paused"})
            _tell(tx, mine, world, f"You paused the chain {chain['name']}.")
            return chains.page(tx, mine)

    @app.post(HERE + "/chains/{chain_id}/resume")
    async def resume(chain_id: str, body: Signed, mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            chain = _chain(tx, mine, chain_id)
            if chain["state"] != "paused":
                raise HTTPException(409, "chain.not_paused")
            _sign(tx, mine, world.clock(), "resume", chain_id, None, body)
            chains.keep(tx, mine, {**chain, "state": "on"})
            _tell(tx, mine, world, f"You let the chain {chain['name']} go on.")
            return chains.page(tx, mine)

    @app.post(HERE + "/chains/{chain_id}/remove")
    async def remove(chain_id: str, body: Signed, mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            chain = _still(_chain(tx, mine, chain_id))
            _sign(tx, mine, world.clock(), "remove", chain_id, None, body)
            chains.remove(tx, mine, chain_id)
            _tell(tx, mine, world, f"You removed the chain {chain['name']}.")
            return chains.page(tx, mine)

    @app.put(HERE + "/chains/{chain_id}/schedule")
    async def chain_time(chain_id: str, body: ChainTimes, mine: Mine, world: W) -> Json:
        wanted, now = None if body.schedule is None else body.schedule.model_dump(), world.clock()
        with world.store.tx() as tx:
            chain = _chain(tx, mine, chain_id)
            _sign(tx, mine, now, "schedule", chain_id, wanted, body)
            kept = None if wanted is None else {**wanted, "since": now.isoformat()}
            chains.keep(tx, mine, {**chain, "schedule": kept})
            _tell(tx, mine, world, f"You set when the chain {chain['name']} starts by itself.")
            return chains.page(tx, mine)

    @app.post(HERE + "/chains/{chain_id}/run")
    async def run(chain_id: str, body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            settle(tx, mine, world)
        return {"verdict": "chain.started", "task_id": crew_of(world).run_chain(mine, chain_id)}


def _result_routes(app: FastAPI) -> None:
    @app.get(f"{HERE}/chain-results")
    async def results(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            return chains.results_page(tx, mine)

    @app.post(HERE + "/chain-results/{result_id}/decide")
    async def decide(result_id: str, body: Decision, mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            code = chains.decide(tx, mine, result_id, body.decision, world.clock())
            if code is not None:
                raise HTTPException(404 if code.endswith("unknown") else 409, code)
            return chains.results_page(tx, mine)


def register(app: FastAPI) -> None:
    """Every route of the Agents tab but the scout's."""
    _task_routes(app)
    _schedule_routes(app)
    _agent_routes(app)
    _chain_routes(app)
    _chain_state_routes(app)
    _result_routes(app)
