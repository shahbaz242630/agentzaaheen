"""One sample business at one moment: what ran, what it cost, what was found and what still waits.

The content says what each run made; here code works out *when* (from the schedules), and every count, sum
and state on every page comes from the same lists, so no two pages can disagree. The past is fixed at the
moment the desk was opened, so nothing jumps while a visitor looks around.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from functools import cached_property
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

from desk.portal.samples.marks import Marks
from desk.portal.samples.parts import (
    WEEK,
    Agent,
    Answer,
    Business,
    CardOf,
    Chain,
    Decision,
    Every,
    Flag,
    Lesson,
    Number,
    Proposal,
    Review,
    When,
    Work,
)  # fmt: skip

REVIEW_MINUTES = 2
DAYS_KEPT = 28  # of daily summaries
QUIET_RUNS = 4  # how many runs that found nothing new are listed
NOTHING_NEW = "run.nothing_new"
_WORST = ("ok", "warn", "alert")


@dataclass(frozen=True)
class Task:
    """One task an agent worked on, with its times."""

    id: str
    role: str
    words: str
    started: datetime
    finished: datetime
    answers: tuple[Answer, ...]
    code: str | None = None
    unseen: bool = False
    handed: str | None = None  # the title of the agent it went to next, in a chain
    said: str | None = None  # what the Board did with it

    @property
    def failed(self) -> bool:
        """Whether it ended without what was asked."""
        return self.code is not None and self.code != NOTHING_NEW


@dataclass(frozen=True)
class Plan:
    """One schedule, an agent's own or a chain's, and what its runs made."""

    key: tuple[str, ...]
    name: str
    chain: str | None  # the chain's id
    words: str
    steps: tuple[str, ...]
    every: Every
    works: tuple[Work, ...]


@dataclass(frozen=True)
class Looked:
    """A try the Board sent back, with its times."""

    answer: Answer
    review: Review
    at: datetime
    decided_at: datetime


@dataclass(frozen=True)
class Result:
    """One finished result with the reviewer's note, and what was decided."""

    id: str
    run: str
    name: str
    role: str  # the agent whose answer it is
    chain: str | None  # the chain's id
    task: str
    answer: Answer
    review: Review
    at: datetime
    decision: Decision
    decided_at: datetime | None
    earlier: tuple[Looked, ...]  # newest first


_DUBAI = ZoneInfo("Asia/Dubai")


@dataclass(frozen=True)
class Clockwork:
    """The desk's own settings: its time zone, and when summaries, briefing and weekly meeting are."""

    zone: ZoneInfo = _DUBAI
    gather: time = time(5, 0)
    send: time = time(7, 0)
    meeting: str = "monday"

    def day(self, at: datetime) -> date:
        """The owner's date at a moment."""
        return at.astimezone(self.zone).date()

    def at(self, day: date, clock: str | time) -> datetime:
        """A local time on a day."""
        clock = time.fromisoformat(clock) if isinstance(clock, str) else clock
        return datetime.combine(day, clock, self.zone)

    def made_at(self, day: date) -> datetime:
        """When that day's summary was made."""
        return self.at(day, self.gather)

    def sent_at(self, day: date) -> datetime:
        """When that day's briefing went."""
        return self.at(day, self.send)

    def summary_days(self, now: datetime) -> list[date]:
        """The days that have a daily summary, the newest first."""
        today = self.day(now)
        first = today if now >= self.made_at(today) else today - timedelta(days=1)
        return [first - timedelta(days=n) for n in range(DAYS_KEPT)]

    def last_meeting(self, until: datetime) -> datetime:
        """The last weekly meeting: that day, when the summaries were made."""
        day = self.day(until)
        while WEEK[day.weekday()] != self.meeting or self.made_at(day) > until:
            day -= timedelta(days=1)
        return self.made_at(day)


DUBAI = Clockwork()


def _tone(flags: Sequence[Flag]) -> str:
    return max((flag.tone if flag.tone in _WORST else "ok" for flag in flags), key=_WORST.index, default="ok")


class Story:
    """A business, the moment its desk was opened, now, and what the visitor changed."""

    def __init__(  # what a story is made of
        self,
        business: Business,
        opened: datetime,
        now: datetime,
        marks: Marks | None = None,
        *,
        clock: Clockwork = DUBAI,
    ) -> None:
        self.clock = clock
        self.about, self.opened, self.now = business, opened, max(now, opened)
        self.marks = marks or Marks()
        self.agent = {agent.role: agent for agent in business.agents}
        self.chain_ids = {self.id("chain", chain.key): chain for chain in business.chains}

    # ---- ids and times

    def id(self, *parts: object) -> str:
        """The same id for the same thing, on every desk."""
        return str(uuid5(NAMESPACE_URL, "/".join(map(str, ("sample", self.about.id, *parts)))))

    def at(self, when: When, took: float = 0) -> datetime:
        """When it began: the last such time that was over (with what it took) when the desk was opened."""
        day = self.clock.day(self.opened)
        while self.clock.at(day, when.time) + timedelta(minutes=took) > self.opened:
            day -= timedelta(days=1)
        return self.clock.at(day - timedelta(days=when.days), when.time)

    def runs(self, every: Every, took: float, until: datetime | None = None) -> Iterator[datetime]:
        """The starts of a schedule that were over by ``until``, the newest first, without end."""
        until = until or self.opened
        day = self.clock.day(until)
        while True:
            start = self.clock.at(day, every.time)
            if WEEK[day.weekday()] in every.days and start + timedelta(minutes=took) <= until:
                yield start
            day -= timedelta(days=1)

    def _count(self, every: Every, took: float, since: datetime, until: datetime) -> int:
        count = 0
        for start in self.runs(every, took, until):
            if start < since:
                return count
            count += 1
        return count

    def _took(self, steps: Sequence[str], works: Sequence[Work]) -> float:
        """How long the longest of these runs took, so every run of a schedule is counted the same way."""
        minutes = [self.agent[role].minutes for role in steps]
        tries = max((len(work.earlier) for work in works), default=0)
        return sum(minutes) + REVIEW_MINUTES + tries * (minutes[-1] + REVIEW_MINUTES + 1)

    # ---- what ran

    @cached_property
    def _ran(self) -> tuple[list[Task], list[Result]]:
        tasks: list[Task] = []
        results: list[Result] = []
        for agent in self.about.agents:
            for n, asked in enumerate(agent.asked):
                started = self.at(asked.at, agent.minutes)
                tasks.append(Task(
                    self.id("asked", agent.role, n), agent.role, asked.words, started,
                    started + timedelta(minutes=agent.minutes),
                    () if asked.answer is None else (asked.answer,), asked.code, asked.unseen,
                ))  # fmt: skip
        for plan in self._plans():
            wanted = {work.back: work for work in plan.works}
            for back, start in enumerate(self.runs(plan.every, self._took(plan.steps, plan.works))):
                work = wanted.pop(back, None)
                if work is not None:
                    made, result = self._worked(plan, start, work)
                    tasks.extend(made)
                    results.append(result)
                elif plan.chain is None and back < QUIET_RUNS:
                    tasks.append(self._quiet(plan, start, back))
                if not wanted and back >= QUIET_RUNS:
                    break
        tasks.sort(key=lambda task: (task.finished, task.id), reverse=True)
        results.sort(key=lambda result: (result.at, result.id), reverse=True)
        return tasks, results

    def _plans(self) -> Iterator[Plan]:
        """Every schedule there is: each agent's own, then the chains'."""
        for agent in self.about.agents:
            if agent.every is not None:
                key = (agent.role,)
                yield Plan(key, agent.title, None, agent.task, key, agent.every, agent.works)
        for chain in self.about.chains:
            chain_id = self.id("chain", chain.key)
            yield Plan(
                ("chain", chain.key), chain.name, chain_id, chain.task, chain.steps, chain.every, chain.works
            )

    def _quiet(self, plan: Plan, start: datetime, back: int) -> Task:
        """A run that found the same as the one before."""
        role = plan.steps[0]
        end = start + timedelta(minutes=self.agent[role].minutes)
        return Task(self.id("quiet", role, back), role, plan.words, start, end, (), NOTHING_NEW)

    def _worked(self, plan: Plan, start: datetime, work: Work) -> tuple[list[Task], Result]:
        """One run as it went: each step, each try the Board sent back, and the last one."""
        clock, last, key = start, len(plan.steps) - 1, (*plan.key, work.back)
        made: list[Task] = []

        def step(n: int, answer: Answer, words: str) -> Task:
            nonlocal clock
            began, agent = clock, self.agent[plan.steps[n]]
            clock = began + timedelta(minutes=agent.minutes)
            return Task(self.id("run", *key, len(made)), agent.role, words, began, clock, (answer,))

        def told(n: int) -> str:
            return plan.words if n == 0 else self._step_words(plan, n)

        for n in range(last):
            made.append(
                replace(step(n, work.answers[n], told(n)), handed=self.agent[plan.steps[n + 1]].title)
            )
        words = told(last)
        looked: list[Looked] = []
        for n, sent in enumerate(reversed(work.earlier), 1):
            points = " ".join(sent.review.points)
            said = f"The Board sent it back for fixes ({n} of 2): {points}"
            made.append(replace(step(last, sent.answer, words), said=said))
            read = clock + timedelta(minutes=REVIEW_MINUTES)
            clock = read + timedelta(minutes=1)
            looked.insert(0, Looked(sent.answer, sent.review, read, clock))
            words = f"Do it again. The Board asks: {points}"
        said_yes = "The Board accepted it: ready, with no points." if work.decision == "board" else None
        made.append(replace(step(last, work.answers[last], words), unseen=work.unseen, said=said_yes))
        read = clock + timedelta(minutes=REVIEW_MINUTES)
        result_id = self.id("result", *key)
        decision, decided_at = work.decision, None
        if decision is not None:
            decided_at = min(read + timedelta(minutes=0 if decision == "board" else 38), self.opened)
        elif (mark := self.marks.results.get(result_id)) is not None:
            decision, decided_at = mark["decision"], datetime.fromisoformat(mark["at"])
        return made, Result(
            result_id, self.id("chain-run", *key), plan.name, plan.steps[last], plan.chain, plan.words,
            work.answers[last], work.review, read, decision, decided_at, tuple(looked),
        )  # fmt: skip

    def _step_words(self, plan: Plan, n: int) -> str:
        before = self.agent[plan.steps[n - 1]].title
        return (
            f"Step {n + 1} of {len(plan.steps)} of the chain “{plan.name}”: go on from what the {before} "
            "handed over."
        )

    @property
    def tasks(self) -> list[Task]:
        """Every listed task, the newest first."""
        return self._ran[0]

    @property
    def results(self) -> list[Result]:
        """Every listed result, the newest first."""
        return self._ran[1]

    def unseen(self) -> list[Task]:
        """The bell: ended tasks nobody has read yet."""
        return [task for task in self.tasks if task.unseen and task.id not in self.marks.seen]

    # ---- agents, their switches and their spend

    def agent_id(self, role: str) -> str:
        """An agent's id."""
        return self.id("agent", role)

    def role_of(self, agent_id: str) -> str | None:
        """The role of the agent with this id."""
        return next((role for role in self.agent if self.agent_id(role) == agent_id), None)

    def switch(self, agent: Agent) -> tuple[bool, int | None]:
        """Whether an agent is on, and its monthly cap."""
        mark = self.marks.agents.get(self.agent_id(agent.role))
        return (agent.on, agent.cap) if mark is None else (mark["enabled"], mark["cap_minor"])

    def workspace(self) -> tuple[bool, int | None]:
        """Whether the business's agents are on, and their monthly cap together."""
        mark = self.marks.workspace
        return (mark["enabled"], mark["cap_minor"]) if mark else (True, self.about.cap)

    def times_run(self, role: str, since: datetime, until: datetime) -> int:
        """How often an agent's schedules started it, by itself and in chains."""
        agent = self.agent[role]
        count = 0
        if agent.every is not None:
            count += self._count(agent.every, self._took((role,), agent.works), since, until)
        for chain in self.about.chains:
            if role in chain.steps:
                count += self._count(chain.every, self._took(chain.steps, chain.works), since, until)
        return count

    def spent(self, role: str, until: datetime | None = None) -> int:
        """What an agent spent this month, in US cents: its runs times what one costs."""
        until = until or self.opened
        month = self.clock.at(self.clock.day(until).replace(day=1), "00:00")
        asked = sum(1 for one in self.agent[role].asked if month <= self.at(one.at) <= until)
        return (self.times_run(role, month, until) + asked) * self.agent[role].cost // 10

    def spent_in_all(self, until: datetime | None = None) -> int:
        """The same for the whole business."""
        return sum(self.spent(role, until) for role in self.agent)

    def chain_on(self, chain: Chain) -> bool:
        """Whether a chain starts at its times."""
        return self.marks.chains.get(self.id("chain", chain.key), "on") == "on"

    # ---- what waits, and what the Board did

    def proposal(self, one: Proposal) -> tuple[str, datetime, datetime | None]:
        """A proposal's status, when it was made and when it ended."""
        made = self.at(one.at, 45)
        mark = self.marks.proposals.get(self.id("proposal", one.key))
        if mark is not None:
            at = datetime.fromisoformat(mark["at"])
            return (mark["status"], at, None) if mark["status"] == "proposed" else (mark["status"], made, at)
        ended = None if one.status == "proposed" else made + timedelta(minutes=41)
        return one.status, made, ended

    def lesson(self, one: Lesson) -> tuple[str, str, datetime | None]:
        """A lesson's status, its words and when it was decided. ``deleted``: the visitor deleted it."""
        mark = self.marks.lessons.get(self.id("lesson", one.key))
        since = None if one.since is None else self.at(one.since)
        if mark is None:
            return one.status, one.text, since
        return mark["status"], mark["text"], datetime.fromisoformat(mark["at"])

    def undecided(self) -> int:
        """Results that wait for the owner."""
        return sum(1 for result in self.results if result.decision is None)

    def proposals_waiting(self) -> int:
        """Proposals that wait for the owner."""
        return sum(1 for one in self.about.proposals if self.proposal(one)[0] == "proposed")

    def yours(self) -> list[tuple[datetime, str]]:
        """What the visitor decided here, and when."""
        said = {
            "sent": "You approved", "rejected": "You turned down", "proposed": "You proposed again",
            "accepted": "You accepted the result of", "set_aside": "You set aside the result of",
        }  # fmt: skip
        found = [
            (mark["at"], f"{said[mark['status']]}: {one.tool}.")
            for one in self.about.proposals
            if (mark := self.marks.proposals.get(self.id("proposal", one.key))) is not None
        ]
        found += [
            (mark["at"], f"{said[mark['decision']]} {one.name}.")
            for one in self.results
            if (mark := self.marks.results.get(one.id)) is not None
        ]
        moved = {"active": "is on", "off": "is off", "set_aside": "was set aside", "deleted": "was deleted"}
        found += [
            (mark.get("moved", mark["at"]), f"Your decision about a lesson: it {moved[mark['status']]}.")
            for mark in self.marks.lessons.values()
        ]
        found += [(mark["at"], "You taught an agent a lesson.") for mark in self.marks.taught]
        found += [(mark["at"], "You wrote on Messages.") for mark in self.marks.posts]
        return [(datetime.fromisoformat(at), text) for at, text in found]

    def board_did(self, since: datetime, until: datetime) -> tuple[int, int]:
        """How many results the Board accepted by itself and how often it sent one back."""
        accepted = sum(
            1 for r in self.results
            if r.decision == "board" and r.decided_at is not None and since < r.decided_at <= until
        )  # fmt: skip
        return accepted, len(self.sent_back(since, until))

    def sent_back(self, since: datetime, until: datetime) -> list[tuple[str, str]]:
        """What the Board sent back: the result's name and its first reason."""
        return [
            (r.name, one.review.points[0])
            for r in self.results for one in r.earlier if since < one.decided_at <= until
        ]  # fmt: skip

    def people_did(self, since: datetime, until: datetime) -> int:
        """How many results the owner decided."""
        return sum(
            1 for r in self.results
            if r.decision in {"accepted", "set_aside"}
            and r.decided_at is not None and since < r.decided_at <= until
        )  # fmt: skip

    # ---- health and numbers, now and on any day

    def flags(self, at: datetime) -> list[tuple[CardOf, Flag]]:
        """What the checks had found and was not yet put right at ``at``."""
        return [
            (card, flag) for card in self.about.cards for flag in card.flags
            if self.at(flag.since) <= at and (flag.until is None or at < self.at(flag.until))
        ]  # fmt: skip

    def health(self, at: datetime | None = None) -> str:
        """The worst of what is open."""
        return _tone([flag for _, flag in self.flags(at or self.now)])

    def number(self, one: Number, days: int) -> int:
        """A card's number ``days`` ago. Today's is the one written down."""
        if days <= 0:
            return one.now
        told = hashlib.sha256(f"{self.about.id}/{one.label}/{days}".encode()).digest()
        waver = int.from_bytes(told[:4]) % (2 * one.swing + 1) - one.swing
        amount = max(0, one.now - one.step * days + waver)
        return amount if one.kind == "count" else amount // 100 * 100  # money in whole units

    def outages(self, since: datetime, until: datetime) -> list[tuple[str, datetime, datetime]]:
        """The pages that did not answer: which, from when, until when."""
        found = []
        for one in self.about.outages:
            start = self.at(one.at, one.minutes)
            if since < start <= until:
                found.append((one.page, start, start + timedelta(minutes=one.minutes)))
        return sorted(found, key=lambda outage: outage[1])

    def health_changes(self) -> list[tuple[datetime, str, str, str]]:
        """Every change of health: when, from, to, and why."""
        moments: dict[datetime, str] = {}
        for card in self.about.cards:
            for flag in card.flags:
                moments[self.at(flag.since)] = f"{card.title}: {flag.text}"
                if flag.until is not None:
                    moments[self.at(flag.until)] = f"{card.title}: put right."
        found = []
        for at in sorted(moments):
            before, after = self.health(at - timedelta(seconds=1)), self.health(at)
            if before != after:
                found.append((at, before, after, moments[at]))
        return found
