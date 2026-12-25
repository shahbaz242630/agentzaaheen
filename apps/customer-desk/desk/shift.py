"""One shift: the inbox, then the website, then the content, then the report.

"Look after my business" is all four in that order; each can also run alone. A
job that fails does not stop the next: without money for the model the website is still
checked and the report still written.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from desk import report, setup, site, site_check
from desk.agent import Agent, Result
from desk.content import Writer
from desk.limits import usage_of
from desk.list_reader import ListReader
from desk.log import note
from desk.scout import Keep, Scout
from desk.store import Store, stamp

type RunJob = Literal["inbox", "website", "content", "report"]
type Job = RunJob | Literal["scout"]
ALL_JOBS: tuple[RunJob, ...] = ("inbox", "website", "content", "report")


@dataclass(frozen=True)
class Plan:
    """What one run does."""

    jobs: tuple[Job, ...]
    emails: Sequence[str] = ()
    prepare: bool = False  # the owner asked for a reply to these emails
    topic: str | None = None
    advise: Keep | None = None  # the scout only advises: this keeps what it found


class Shift:
    """Does the jobs of a plan, one after the other."""

    def __init__(  # noqa: PLR0913  # each is a separate, explicit part
        self,
        agent: Agent,
        writer: Writer,
        scout: Scout,
        lists: ListReader,
        store: Store,
        *,
        emails_at_once: int,
        clock: Callable[[], datetime],
        monotonic: Callable[[], float],
    ) -> None:
        self._agent, self._writer, self._scout, self._store = agent, writer, scout, store
        self._lists = lists
        self._at_once, self._clock, self._monotonic = emails_at_once, clock, monotonic
        self.now: dict[str, Job] = {}  # desk -> the job it is at
        self._started: dict[str, float] = {}

    async def run(self, desk_id: str, plan: Plan) -> None:
        """Do the plan's jobs in order, and keep how long that really took from start to end."""
        started = self._started[desk_id] = self._monotonic()
        with self._store.tx() as tx:
            before = usage_of(tx, desk_id)
        try:
            for job in plan.jobs:
                self.now[desk_id] = job
                if self._is_off(desk_id, job):
                    continue
                if job == "inbox":
                    await self._inbox(desk_id, plan)
                else:
                    await self._job(desk_id, job, plan)
        finally:
            self.now.pop(desk_id, None)
            self._started.pop(desk_id, None)
        if plan.jobs != ("scout",):
            with self._store.tx() as tx:
                after = usage_of(tx, desk_id)
                tx.run(
                    "INSERT OR REPLACE INTO last_run (desk_id, jobs, seconds, cost_micro, calls, ended_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    desk_id, ", ".join(plan.jobs), round(self._monotonic() - started, 1),
                    after.micro - before.micro, after.calls - before.calls, stamp(self._clock()),
                )  # fmt: skip
        note("run_ended", emails=len(plan.emails), jobs=len(plan.jobs))

    def _is_off(self, desk_id: str, job: Job) -> bool:
        """Whether the owner's choices leave this job out; then a step says so."""
        with self._store.tx() as tx:
            code = setup.refusal(tx, desk_id, job)
            if code is None:
                return False
            what = "this area is off in your team" if code == "area.off" else "its connection is off"
            tx.job_step(desk_id, job, self._clock(), "stop", f"Left out: {what}.", by="code")
        return True

    async def _job(self, desk_id: str, job: Job, plan: Plan) -> None:
        started = self._monotonic()
        with self._store.tx() as tx:
            tx.run("UPDATE jobs SET state = 'working' WHERE desk_id = ? AND job = ?", desk_id, job)
            tx.touch(desk_id)
        state, micro = "done", 0
        try:
            if job == "content":
                state, micro = await self._content(desk_id, plan)
            elif job == "scout":
                state, micro = await self._scout.look(desk_id, plan.advise)
            else:
                if job == "website":  # without money or a model the rules read the lists
                    micro = await self._read_lists(desk_id)
                with self._store.tx() as tx:
                    if job == "website":
                        site_check.run(tx, desk_id, self._clock())
                    else:
                        report.write(tx, desk_id, self._clock(), self._so_far(desk_id, plan))
        except Exception as exc:  # noqa: BLE001 - one job's fault must not stop the next; it is logged and shown
            note("job_crashed", job=job, error=type(exc).__name__)
            state = "failed"
            with self._store.tx() as tx:
                tx.job_step(desk_id, job, self._clock(), "stop", "Stopped: the desk had a fault.", by="code")
        with self._store.tx() as tx:
            tx.run(
                "UPDATE jobs SET state = CASE state WHEN 'working' THEN ? ELSE state END, last_run_at = ?, "
                "seconds = COALESCE(seconds, 0) + ?, cost_micro = cost_micro + ? WHERE desk_id = ? "
                "AND job = ?",
                state, stamp(self._clock()), round(self._monotonic() - started, 3), micro, desk_id, job,
            )  # fmt: skip
            tx.touch(desk_id)

    async def _read_lists(self, desk_id: str) -> int:
        """Have the AI read the columns of new price lists. A fault there must not stop the check."""
        try:
            return await self._lists.read(desk_id)
        except Exception as exc:  # noqa: BLE001 - the check goes on with what the rules read; it is logged and shown
            note("job_crashed", job="website", error=type(exc).__name__)
            text = (
                "The columns of your price lists were read by the program's rules only: the desk had a fault."
            )
            with self._store.tx() as tx:
                tx.job_step(desk_id, "website", self._clock(), "stop", text, by="code")
            return 0

    def _so_far(self, desk_id: str, plan: Plan) -> float | None:
        """Seconds since this shift began; ``None`` for the report alone, which tells of the last one."""
        return self._monotonic() - self._started[desk_id] if len(plan.jobs) > 1 else None

    async def _content(self, desk_id: str, plan: Plan) -> tuple[str, int]:
        """Write a post, unless one waits already, or the whole shift finds one published."""
        with self._store.tx() as tx:
            waits = tx.number(
                "SELECT COUNT(*) FROM proposals WHERE desk_id = ? AND kind = 'post' AND state = 'open'",
                desk_id,
            )
            skip = None
            if waits:
                skip = "needs_approval", "A post already waits for your yes, so I wrote no second one."
            elif len(plan.jobs) > 1 and site.posts(tx, desk_id):
                skip = "done", "A post is already published. Ask me for another when you want one."
            if skip is not None:
                tx.job_step(desk_id, "content", self._clock(), "stop", skip[1], by="code")
                return skip[0], 0
        return await self._writer.write(desk_id, plan.topic)

    async def _inbox(self, desk_id: str, plan: Plan) -> None:
        """Work on the emails, a few side by side."""
        work: Callable[[str, str], Awaitable[Result]] = (
            self._agent.prepare if plan.prepare else self._agent.handle
        )
        slots = asyncio.Semaphore(self._at_once)
        limit_reached = False

        async def one(email_id: str) -> None:
            nonlocal limit_reached
            async with slots:
                if limit_reached:  # the rest stay "new"
                    return
                try:
                    result = await work(desk_id, email_id)
                except Exception as exc:  # noqa: BLE001 - one email's fault must not stop the others; it is logged and shown
                    note("email_crashed", error=type(exc).__name__)
                    self._agent.crashed(desk_id, email_id)
                    return
                limit_reached = limit_reached or result.state == "failed"

        async with asyncio.TaskGroup() as group:
            for email_id in plan.emails:
                group.create_task(one(email_id))
