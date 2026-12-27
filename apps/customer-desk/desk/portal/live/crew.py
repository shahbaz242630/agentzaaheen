"""The work the page asks for: tasks for one agent, chains of agents, the scout, and the agents' own times.

Every piece of work is a task with a row of its own, worked one after the other for each desk. The work
itself is the engine's: a run goes through ``api.start_run`` and ``api.start_prepare``, with the same
refusals and limits as the button of the first page, so nothing here can do more than they do: read, sort
and write proposals. Whatever would leave the business or change it still waits for the owner's yes.

An agent's own time counts while somebody uses the desk (the last hour), so a desk nobody looks at spends
nothing. What came due meanwhile starts when they are back.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import HTTPException

from agentzaaheen.core.sdk.injection import injection_signs
from desk import api, rules, setup
from desk.chat import Doors, Place, Refused, asks_for_work
from desk.chat_facts import Facts, Known
from desk.limits import LimitError
from desk.log import note
from desk.model import ModelError
from desk.portal import state
from desk.portal.live import answers, chains, looks, notes, progress, team, waits
from desk.portal.live.answers import Outcome
from desk.portal.live.office import fill_folder
from desk.portal.live.roles import BY_ROLE, WORKERS, Worker
from desk.shift import Plan
from desk.store import Tx, stamp
from desk.words import cleaned
from desk.world import World

MOST_WAITING, MOST_KEPT, MAX_TASK = 5, 40, 2_000  # tasks waiting for one agent, tasks kept, characters
CLOCK_SECONDS = 15.0
SOMEBODY_HERE = timedelta(hours=1)
STARTED = "live:started"
SCOUT = "scout"  # a task that is the scout's own, never listed with an agent's
_TASK = "live:task:"
LIMIT_WORDS = "The demo's spending limit is reached, so this could not run. What is already done stays."

type Task = dict[str, Any]


class NotNow(HTTPException):
    """The work was not taken, with a code the page has words for."""

    def __init__(self, code: str, status: int = 409) -> None:
        super().__init__(status, code)


class NoDoors:
    """For a place where nothing may be set going."""

    def __init__(self, code: str = "chat.only_answers") -> None:
        self._code = code

    def start(self, desk_id: str, job: str | None, topic: str | None) -> list[str]:
        """Refused."""
        del desk_id, job, topic
        raise Refused(self._code)

    def prepare(self, desk_id: str, email_id: str) -> None:
        """Refused."""
        del desk_id, email_id
        raise Refused(self._code)


# ---- the rows


def tasks(tx: Tx, desk_id: str) -> list[Task]:
    """Every task kept on a desk, the newest first."""
    rows = tx.all(
        "SELECT data FROM portal WHERE desk_id = ? AND substr(name, 1, ?) = ?", desk_id, len(_TASK), _TASK
    )
    return sorted((json.loads(row["data"]) for row in rows), key=lambda task: -int(task["n"]))


def _keep(tx: Tx, desk_id: str, task: Task) -> None:
    state.keep(tx, desk_id, _TASK + task["id"], task)
    tx.touch(desk_id)


def _forget_old(tx: Tx, desk_id: str, kept: Sequence[Task]) -> None:
    for old in [task for task in kept if task["state"] in {"finished", "failed"}][MOST_KEPT:]:
        tx.run("DELETE FROM portal WHERE desk_id = ? AND name = ?", desk_id, _TASK + old["id"])


def seen(tx: Tx, desk_id: str, ids: Sequence[str] | None) -> int:
    """Mark ended tasks as read (all of them without ``ids``); how many were not before."""
    marked = 0
    for task in tasks(tx, desk_id):
        ended = task["state"] in {"finished", "failed"}
        if ended and not task["seen"] and (ids is None or task["id"] in ids):
            _keep(tx, desk_id, {**task, "seen": True})
            marked += 1
    return marked


def _wants_the_job(task: Task) -> bool:
    """Whether to do the agent's job for this task, or only to answer a question about it."""
    return task["by"] != "you" or "?" not in task["text"] or asks_for_work(task["text"])


class Crew:
    """Works through each desk's tasks, one at a time."""

    def __init__(self, world: World) -> None:
        self._world = world
        self._workers: dict[str, asyncio.Task[None]] = {}
        self._clock: asyncio.Task[None] | None = None

    # ---- the helper's part (``world.Helper``)

    def busy(self, desk_id: str) -> bool:
        """Whether tasks are being worked on."""
        return desk_id in self._workers

    async def stop(self, desk_id: str) -> None:
        """Stop and wait until nothing is written any more."""
        worker = self._workers.get(desk_id)
        if worker is not None:
            worker.cancel()
            await asyncio.wait([worker])
            if self._workers.get(desk_id) is worker:
                self._workers.pop(desk_id, None)

    async def aclose(self) -> None:
        """Stop everything."""
        if self._clock is not None:
            self._clock.cancel()
        for desk_id in list(self._workers):
            await self.stop(desk_id)

    # ---- giving work

    def check(self, tx: Tx, desk_id: str, worker: Worker) -> None:
        """Raise :class:`NotNow` when this agent may not take a task now."""
        if setup.unfinished(tx, desk_id):
            raise NotNow("setup.unfinished")
        if (code := team.refusal(tx, desk_id, worker)) is not None:
            raise NotNow(code)
        waiting = [t for t in tasks(tx, desk_id) if t["state"] in {"queued", "running"}]
        if sum(t["role"] == worker.role for t in waiting) >= MOST_WAITING:
            raise NotNow("ask.busy")

    def give(  # noqa: PLR0913  # what a task is, each named
        self,
        desk_id: str,
        worker: Worker,
        text: str,
        *,
        by: str = "you",
        topic: str | None = None,
        email_id: str | None = None,
        chain: dict[str, Any] | None = None,
    ) -> str:
        """Queue a task and return its id at once. Raises :class:`NotNow`."""
        words = cleaned(text).strip()[:MAX_TASK]
        if not words:
            raise NotNow("ask.empty", 422)
        if worker.uses_ai:
            self._may_spend(desk_id)
        with self._world.store.tx() as tx:
            self.check(tx, desk_id, worker)
            task_id = self._queue(tx, desk_id, worker.role, words, by=by, topic=topic, email_id=email_id,
                                  chain=chain)  # fmt: skip
        self.wake(desk_id)
        return task_id

    def _may_spend(self, desk_id: str) -> None:
        try:
            self._world.model.check(desk_id)
        except LimitError as exc:
            note("job_stopped", code=exc.code)
            raise NotNow("run.workspace_cap_used", 429) from None

    def _queue(  # noqa: PLR0913  # one field each
        self, tx: Tx, desk_id: str, role: str, text: str, *, by: str, topic: str | None = None,
        email_id: str | None = None, chain: dict[str, Any] | None = None,
    ) -> str:  # fmt: skip
        kept = tasks(tx, desk_id)
        task_id = str(uuid4())
        _forget_old(tx, desk_id, kept)
        _keep(tx, desk_id, {
            "id": task_id, "n": 1 + max((int(t["n"]) for t in kept), default=0), "role": role, "text": text,
            "by": by, "topic": topic, "email_id": email_id, "chain": chain, "state": "queued",
            "asked_at": stamp(self._world.clock()), "started_at": None, "finished_at": None, "outcome": None,
            "code": None, "seen": False, "answers": [],
        })  # fmt: skip
        return task_id

    def look(self, desk_id: str) -> None:
        """Send the scout. Raises :class:`NotNow`."""
        try:
            self._world.model.check(desk_id)
        except LimitError:
            raise NotNow("scout.limit", 429) from None
        with self._world.store.tx() as tx:
            if setup.unfinished(tx, desk_id):  # the set-up sends the scout itself
                raise NotNow("setup.unfinished")
            if team.over_cap(tx, desk_id) is not None:
                raise NotNow("scout.cap")
            if any(t["role"] == SCOUT and t["state"] in {"queued", "running"} for t in tasks(tx, desk_id)):
                raise NotNow("scout.busy")
            self._queue(tx, desk_id, SCOUT, "Look at the business.", by="you")
        self.wake(desk_id)

    def run_chain(self, desk_id: str, chain_id: str, *, by: str = "you") -> str:
        """Start a chain at its first agent; the first task's id. Raises :class:`NotNow`."""
        with self._world.store.tx() as tx:
            chain = chains.one(tx, desk_id, chain_id)
            if chain is None:
                raise NotNow("chain.unknown", 404)
            if chain["state"] != "on":
                raise NotNow("chain.not_on")
            if (chain["last_run"] or {}).get("state") == "running":
                raise NotNow("chain.busy")
            roles = chains.roles_now(tx, desk_id, chain)
            for role in roles:
                self.check(tx, desk_id, BY_ROLE[role])
        run = {"id": chain_id, "run": str(uuid4()), "step": 1, "by": by, "roles": roles}
        task_id = self.give(desk_id, BY_ROLE[roles[0]], chain["task"], by="chain", chain=run)
        with self._world.store.tx() as tx:
            chains.ran(tx, desk_id, chain_id, "running", 1, self._world.clock(), went=roles)
        return task_id

    # ---- doing it

    def wake(self, desk_id: str) -> None:
        """Begin on a desk's waiting tasks, unless somebody is at them already."""
        self.start_clock()
        if desk_id not in self._workers:
            self._workers[desk_id] = asyncio.create_task(self._work(desk_id))

    async def _work(self, desk_id: str) -> None:
        try:
            while True:
                await self._world.runner.wait(desk_id)  # the first page's own run, if there is one
                task = self._next(desk_id)
                if task is None:
                    return
                await self._do(desk_id, task)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the last door of a background task: logged, and the task is closed as interrupted
            note("job_crashed", job="task", error=type(exc).__name__)
        finally:
            if self._workers.get(desk_id) is asyncio.current_task():
                self._workers.pop(desk_id, None)

    def _next(self, desk_id: str) -> Task | None:
        """Take the oldest waiting task."""
        with self._world.store.tx() as tx:
            waiting = [task for task in tasks(tx, desk_id) if task["state"] == "queued"]
            if not waiting:
                return None
            task = {**waiting[-1], "state": "running", "started_at": stamp(self._world.clock())}
            if task["chain"] is not None:  # a round's page follows its steps
                task["trail"] = progress.begin(tx, desk_id, BY_ROLE[task["role"]])
            _keep(tx, desk_id, task)
            return task

    async def _do(self, desk_id: str, task: Task) -> None:
        if task["role"] == SCOUT:
            outcome = await self._scout(desk_id)
        else:
            outcome = await self._job(desk_id, BY_ROLE[task["role"]], task)
        code = None if outcome.done else "run.stopped"
        with self._world.store.tx() as tx:
            if tx.one("SELECT id FROM desks WHERE id = ?", desk_id) is None:
                return
            ended = {
                **task, "state": "finished" if outcome.done else "failed",
                "answers": answers.fitting(outcome.answers),
                "finished_at": stamp(self._world.clock()), "outcome": "done" if outcome.done else "failed",
                "code": code, "seen": task["role"] == SCOUT,
            }  # fmt: skip
            if "trail" in task:
                ended["trail"] = progress.end(tx, task["trail"])
            _keep(tx, desk_id, ended)
            if task["by"] == "schedule":
                chains.keep_result(tx, desk_id, ended, None, self._world.clock())
        if task["chain"] is not None:
            self._go_on(desk_id, ended)

    def _go_on(self, desk_id: str, ended: Task) -> None:
        """A chain's step has ended: hand over to the next agent, or close the run."""
        run = ended["chain"]
        with self._world.store.tx() as tx:
            chain = chains.one(tx, desk_id, run["id"])
            if chain is None:
                return
            roles = run.get("roles") or chain["roles"]  # who set out, whatever was switched since
            step, last = int(run["step"]), len(roles)
            if ended["state"] == "failed" or step >= last:
                said = "stopped" if ended["state"] == "failed" else "finished"
                chains.ran(tx, desk_id, run["id"], said, step, self._world.clock())
                if said == "finished":
                    chains.keep_result(tx, desk_id, ended, chain, self._world.clock())
                return
        worker = BY_ROLE[roles[step]]
        text = f"Step {step + 1} of {last} in “{chain['name']}”. {worker.task}"
        try:
            self.give(desk_id, worker, text, by="chain", chain={**run, "step": step + 1})
            said, at = "running", step + 1
        except HTTPException:
            said, at = "stopped", step + 1
        with self._world.store.tx() as tx:
            chains.ran(tx, desk_id, run["id"], said, at, self._world.clock())

    async def _scout(self, desk_id: str) -> Outcome:
        """The engine's own scout. What it finds is kept as advice, so it changes nothing."""
        with self._world.store.tx() as tx:
            fill_folder(tx, desk_id, self._world.clock())
        self._world.runner.start(desk_id, Plan(("scout",), advise=looks.keep))
        await self._world.runner.wait(desk_id)
        with self._world.store.tx() as tx:
            job = tx.one("SELECT state FROM jobs WHERE desk_id = ? AND job = 'scout'", desk_id)
        return Outcome(done=job is not None and job["state"] == "done")

    async def _job(self, desk_id: str, worker: Worker, task: Task) -> Outcome:
        world, done, given = self._world, None, list[str]()
        if _wants_the_job(task):
            try:
                with world.store.tx() as tx:
                    fill_folder(tx, desk_id, world.clock())
                    if (code := team.refusal(tx, desk_id, worker)) is not None:
                        return answers.stopped(OFF_WORDS.get(code, LIMIT_WORDS))
                    given = _unread(tx, desk_id) if worker.job == "inbox" else []
                if task["email_id"] is not None:
                    given = [task["email_id"]]
                    api.start_prepare(world, desk_id, task["email_id"])
                else:
                    api.start_run(world, desk_id, api.RunBody(job=worker.job, topic=_topic(worker, task)))
                await world.runner.wait(desk_id)
            except LimitError:
                return answers.stopped(LIMIT_WORDS)
            except HTTPException as exc:
                return answers.stopped(OFF_WORDS.get(str(exc.detail), LIMIT_WORDS))
            with world.store.tx() as tx:
                done = answers.of(tx, desk_id, worker, given)
                if (told := notes.said(tx, desk_id, worker.area, task["started_at"])) is not None:
                    done = Outcome(
                        [*done.answers, answers.answer("What the Board said", told, untrusted=True)],
                        done.done,
                    )
        if task["by"] != "you" or (done is not None and not done.done):
            return done or Outcome()
        return await self._answered(desk_id, worker, task, done)

    async def _answered(self, desk_id: str, worker: Worker, task: Task, done: Outcome | None) -> Outcome:
        """What a person's own task gets: the agent's answer in words, then what the work came to."""
        with self._world.store.tx() as tx:
            over = team.over_cap(tx, desk_id, worker)
        if (
            over is not None
        ):  # the work itself may have used the cap up: what it came to is told without the AI
            return done or answers.stopped(OFF_WORDS[over])
        said = await self._tell(desk_id, worker, task["text"], done)
        if said is None:
            return done or answers.stopped(
                "I could not check my answer against the desk. Please ask in another way."
            )
        return Outcome([said, *(done.answers if done else [])])

    async def _tell(
        self, desk_id: str, worker: Worker, text: str, done: Outcome | None
    ) -> dict[str, Any] | None:
        """The agent's own answer to what a person typed, checked like every answer of the chat."""
        model = self._world.chat.model(None)
        if model is None:
            return None
        place = Place(f"task:{worker.role}", _facts_for(worker, done), NoDoors())
        try:
            told = await self._world.chat.tell(desk_id, text[:1_000], model, place)
        except (LimitError, ModelError) as exc:
            note("chat_stopped", code=exc.code)
            self._spent(desk_id, worker, exc.micro if isinstance(exc, ModelError) else 0)
            return None
        self._spent(desk_id, worker, told.micro)
        if told.text is None:
            return None
        sources = [str(one["text"]) for one in told.sources]
        return answers.answer("Answer", told.text, sources, untrusted=True)

    def _spent(self, desk_id: str, worker: Worker, micro: int) -> None:
        """Count what an agent's own answer cost to that agent."""
        with self._world.store.tx() as tx:
            if tx.one("SELECT id FROM desks WHERE id = ?", desk_id) is not None:
                team.add_told(tx, desk_id, worker, micro)

    # ---- the agents' own times

    def start_clock(self) -> None:
        """Begin to look at the clock, once."""
        if self._clock is None:
            self._clock = asyncio.create_task(self._watch())

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(CLOCK_SECONDS)
            try:
                for desk_id in self._desks_in_use():
                    self._start_due_on(desk_id)
                    await asyncio.sleep(0)  # the visitors' requests go first
            except Exception as exc:  # noqa: BLE001 - tried again at the next look; logged
                note("job_crashed", job="clock", error=type(exc).__name__)

    def start_due(self) -> int:
        """Start whatever came due on the desks somebody uses; how much that was."""
        return sum(self._start_due_on(desk_id) for desk_id in self._desks_in_use())

    def _desks_in_use(self) -> list[str]:
        now = self._world.clock()
        with self._world.store.tx() as tx:
            rows = tx.all(
                "SELECT id FROM desks WHERE ends_at > ? AND used_at >= ?",
                stamp(now),
                stamp(now - SOMEBODY_HERE),
            )
        return [str(row["id"]) for row in rows]

    def _start_due_on(self, desk_id: str) -> int:
        """One desk alone: whatever goes wrong on it, the others have their turn."""
        started = 0
        try:
            with self._world.store.tx() as tx:
                due = _due(tx, desk_id, self._world.clock())
        except Exception as exc:  # noqa: BLE001 - one desk's fault must not stop the others; it is logged
            note("job_crashed", job="clock", error=type(exc).__name__)
            return 0
        for start in due:
            try:
                start(self)
                started += 1
            except (
                HTTPException,
                LimitError,
            ):  # off, paused or over a cap: it does not run, as the page says
                note("job_stopped", code="schedule.not_now")
            except Exception as exc:  # noqa: BLE001 - the same for one start; it is logged
                note("job_crashed", job="clock", error=type(exc).__name__)
        return started


OFF_WORDS = {
    "run.workspace_off": "The project's agents are paused.",
    "run.agent_off": "This agent is switched off.",
    "area.off": "This agent is switched off.",
    "connection.off": "The connection it works on is switched off.",
    "run.no_workspace_cap": "The project has no monthly cap, so nothing may be spent.",
    "run.no_agent_cap": "This agent has no monthly cap, so it may spend nothing.",
    "run.workspace_cap_used": "The project's monthly cap is used up.",
    "run.agent_cap_used": "This agent's monthly cap is used up.",
    "email.unknown": "That email is not here any more.",
    "email.not_preparable": "No reply may be prepared for that email.",
}


def _unread(tx: Tx, desk_id: str) -> list[str]:
    rows = tx.all("SELECT id FROM emails WHERE desk_id = ? AND state IN ('new', 'failed')", desk_id)
    return [str(row["id"]) for row in rows]


def _topic(worker: Worker, task: Task) -> str | None:
    """What the post should be about: the person's own words, as far as the engine takes them."""
    if worker.job != "content" or task["by"] in {"schedule", "chain"}:
        return None
    topic = " ".join((task["topic"] or (task["text"] if task["by"] == "you" else "")).split())[:200]
    return topic if topic and not injection_signs(topic) else None


def _facts_for(worker: Worker, done: Outcome | None) -> Callable[[Tx, str, str], Facts]:
    """The desk's facts, and what this agent has just done."""

    def facts(tx: Tx, desk_id: str, question: str) -> Facts:
        told = f"You answer as {worker.title}. "
        more = []
        if done is None:
            told += "This is a question: answer it from the facts, and start nothing."
        else:
            told += (
                "The work for this task is done already. Say in a few words what came of it; start nothing."
            )
            words = "\n".join(f"{one['title']}: {one['body']}" for one in done.answers)
            more.append(
                Known("result", f"What came of the task: {words}", "What came of it", "report", outside=True)
            )
        known = Known("task", told, worker.title, "report")
        return Facts((known, *more, *waits.known(tx, desk_id, question)))

    return facts


def _due(tx: Tx, desk_id: str, now: datetime) -> list[Callable[[Crew], object]]:
    """What should start now, each noted as started so that it starts once."""
    opened = tx.one("SELECT MIN(at) AS at FROM history WHERE desk_id = ?", desk_id)
    if opened is None or opened["at"] is None or setup.unfinished(tx, desk_id):
        return []
    known = {*BY_ROLE, *(chain["id"] for chain in chains.all_of(tx, desk_id))}  # a removed chain is forgotten
    kept = {name: at for name, at in (state.read(tx, desk_id, STARTED) or {}).items() if name in known}
    found: list[Callable[[Crew], object]] = []

    def is_due(name: str, schedule: dict[str, Any]) -> bool:
        moment = team.last_due(schedule, now)
        if moment is None:
            return False
        since = max(datetime.fromisoformat(at) for at in (opened["at"], schedule.get("since", opened["at"])))
        if moment <= since or datetime.fromisoformat(kept.get(name, opened["at"])) >= moment:
            return False
        kept[name] = now.isoformat()
        return True

    for worker in WORKERS:
        schedule = team.schedule_of(tx, desk_id, worker)
        if schedule["on"] and is_due(worker.role, schedule):
            found.append(_give_later(desk_id, worker, schedule["task"]))
    for chain in chains.all_of(tx, desk_id):
        if (
            chain["schedule"] is not None
            and chain["state"] == "on"
            and is_due(chain["id"], chain["schedule"])
        ):
            found.append(_chain_later(desk_id, chain["id"]))
    if found:
        state.keep(tx, desk_id, STARTED, kept)
    return found


def _give_later(desk_id: str, worker: Worker, text: str) -> Callable[[Crew], object]:
    return lambda crew: crew.give(desk_id, worker, text, by="schedule")


def _chain_later(desk_id: str, chain_id: str) -> Callable[[Crew], object]:
    return lambda crew: crew.run_chain(desk_id, chain_id, by="schedule")


def crew_of(world: World) -> Crew:
    """The app's one crew."""
    for helper in world.helpers:
        if isinstance(helper, Crew):
            return helper
    crew = Crew(world)
    world.helpers.append(crew)
    return crew


def settle(tx: Tx, desk_id: str, world: World) -> None:
    """Close what a restart left half done, so nothing waits for ever. Never a reason for a page to fail."""
    if crew_of(world).busy(desk_id):
        return
    at = stamp(world.clock())
    for task in tasks(tx, desk_id):
        if task["state"] not in {"queued", "running"}:
            continue
        try:
            closed = {**task, "state": "failed", "code": "task.interrupted", "finished_at": at}
            if "trail" in task:
                closed["trail"] = progress.end(tx, task["trail"])
            _keep(tx, desk_id, closed)
            if (run := task["chain"]) is not None:
                chains.ran(tx, desk_id, run["id"], "stopped", int(run["step"]), world.clock())
        except HTTPException as exc:  # no room for the note: the page is read all the same
            note("job_stopped", code=str(exc.detail))


class ChatDoors(Doors):
    """The chat's two ways to set work going, through the same tasks a person gives."""

    def __init__(self, world: World) -> None:
        self._world = world

    def start(self, desk_id: str, job: str | None, topic: str | None) -> list[str]:
        """One agent's job, or every agent's in their order."""
        crew = crew_of(self._world)
        workers = [worker for worker in WORKERS if job in {None, worker.job}]
        with self._world.store.tx() as tx:
            if job is None:  # the ones that are off are left out, as in the engine's own whole run
                workers = [worker for worker in workers if team.is_on(tx, desk_id, worker)] or workers
        try:
            for worker in workers:
                with self._world.store.tx() as tx:
                    crew.check(tx, desk_id, worker)
            for worker in workers:
                text = (
                    f"Asked in the chat: write about {topic}"
                    if topic
                    else f"Asked in the chat. {worker.task}"
                )
                crew.give(desk_id, worker, text, by="chat", topic=topic)
        except HTTPException as exc:
            raise Refused(str(exc.detail)) from None
        return [str(worker.job) for worker in workers]

    def prepare(self, desk_id: str, email_id: str) -> None:
        """A reply to one email, for the owner's yes."""
        with self._world.store.tx() as tx:
            email = tx.one("SELECT * FROM emails WHERE id = ? AND desk_id = ?", email_id, desk_id)
        if email is None:
            raise Refused("email.unknown")
        if not rules.may_prepare(email):
            raise Refused("email.not_preparable")
        text = f"Asked in the chat: prepare a reply to “{email['subject'][:120]}”"
        try:
            crew_of(self._world).give(desk_id, WORKERS[0], text, by="chat", email_id=email_id)
        except HTTPException as exc:
            raise Refused(str(exc.detail)) from None
