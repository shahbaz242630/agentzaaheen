"""A finding that only repeats the agent's last one is not saved again; every number is made up."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.runner.chain_review import agent_schedule_actor, nobody_waits
from agentzaaheen.core.runner.repeats import only_new, repeats
from agentzaaheen.core.sdk import DataClass, Evidence, Finding, FindingKind, Severity, Trust
from agentzaaheen.core.store import AgentRun, AgentTask, TaskState
from agentzaaheen.core.store.agent_tasks import Again, ChainLink

NOW = datetime(2026, 6, 20, 6, 0, tzinfo=UTC)
TITLE = "Till sales are steady"
BODY = (
    "- Monthly sales total is AED 40.00 on 2026-06-19, from 5 payments (Till).\n"
    "- The bakery has 3 active subscribers, the same since 1 June (Till).\n"
    "- This rests on 19 days of numbers, and no refunds were seen (Till)."
)
# The same news the next day, in other words.
AGAIN = (
    "- The monthly sales total is AED 40 on 20 June 2026, from 5 payments (Till).\n"
    "- There are 3 active subscribers in the bakery, the same number since 2026-06-01 (Till).\n"
    "- This rests on 20 days of numbers; no refunds were seen (Till).\n\n"
    "(Till had numbers for only 20 of the 30 days asked for, from 2026-05-22 to 2026-06-20. The first is "
    "from 2026-06-01 and the last from 2026-06-20.)"
)


def finding(
    body: str = BODY,
    title: str = TITLE,
    *,
    severity: Severity = Severity.P3,
    kind: FindingKind = FindingKind.INFO,
    links: tuple[str, ...] = (),
) -> Finding:
    evidence = [Evidence(url=u) for u in links] + [Evidence(metric_id=f"agent_run:{uuid4()}")]
    return Finding(
        tenant_id=UUID(int=1), project_id=UUID(int=2), run_id=UUID(int=3), kind=kind, severity=severity,
        title=title, body=body, evidence=tuple(evidence), trust=Trust.UNTRUSTED,
        data_class=DataClass.INTERNAL,
    )  # fmt: skip


def run(*found: Finding, days_ago: int = 1) -> AgentRun:
    return AgentRun(uuid4(), NOW - timedelta(days=days_ago), "ok", None, found)


def test_the_same_news_in_other_words_is_a_repeat() -> None:
    assert repeats(finding(AGAIN), NOW, [run(finding())])
    assert only_new([finding(AGAIN)], NOW, [run(finding())]) == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("AED 40", "AED 41"),  # a number moved
        ("from 5 payments", "from 3 payments"),  # a number of its own changed for another one it knows
        ("same number since 2026-06-01", "same number since 2026-06-11"),  # another date
        ("20 days", "21 days"),  # more days than went by
        ("no refunds were seen", "refunds were seen"),
        ("the same number", "falling"),
        ("in the bakery", "in the bakery and Harbour Cafe"),
    ],
)
def test_anything_new_is_kept(old: str, new: str) -> None:
    assert old in AGAIN
    assert not repeats(finding(AGAIN.replace(old, new)), NOW, [run(finding())])


def test_a_new_link_another_subject_or_something_to_act_on_is_kept() -> None:
    before = [run(finding())]
    assert not repeats(finding(AGAIN, links=("https://example.org/new",)), NOW, before)
    assert not repeats(finding("The oven rota is ready for next week.", "Oven rota"), NOW, before)
    assert not repeats(finding(AGAIN, kind=FindingKind.RISK), NOW, before)
    serious = finding(severity=Severity.P2)
    assert not repeats(serious, NOW, [run(serious)])
    assert not repeats(finding(AGAIN), NOW, [])


def test_the_newest_one_like_it_decides_and_a_week_later_it_is_said_again() -> None:
    moved = finding(BODY.replace("40.00", "55.00"))
    assert not repeats(finding(AGAIN), NOW, [run(finding(), days_ago=2), run(moved)])  # it came back: news
    assert repeats(finding(), NOW, [run(finding(), days_ago=7)])
    assert not repeats(finding(), NOW, [run(finding(), days_ago=8)])


def test_versions_and_numbered_lists_are_read_as_written() -> None:
    old = finding("1. The oven software runs version 1.2.3 today [1].", "Oven software")
    assert repeats(
        finding("The oven software runs version 1.2.3 today [2].", "Oven software"), NOW, [run(old)]
    )
    newer = finding("1. The oven software runs version 1.2.4 today [1].", "Oven software")
    assert not repeats(newer, NOW, [run(old)])


def test_only_a_task_of_the_agents_own_schedule_has_nobody_waiting() -> None:
    agent, other = uuid4(), uuid4()

    def task(asked_by: str, chain: ChainLink | None = None, again: Again | None = None) -> AgentTask:
        return AgentTask(uuid4(), agent, "Look.", asked_by, NOW, TaskState.QUEUED, chain=chain, again=again)

    mine = agent_schedule_actor(agent)
    assert nobody_waits(task(mine))
    assert not nobody_waits(task(f"user:{uuid4()}"))
    assert not nobody_waits(task(agent_schedule_actor(other)))
    assert not nobody_waits(task(mine, again=Again(uuid4(), 2)))
    assert not nobody_waits(task(mine, chain=ChainLink(uuid4(), uuid4(), 0, None, 1)))
