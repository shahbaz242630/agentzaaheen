"""The daily lesson rounds (ADR-050 slice 1): once a day per workspace, a failure never stops them."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.store import WorkspaceRow
from tools.dashboard_lessons import LessonRounds

EVA = WorkspaceRow(UUID(int=1), "eva", "Eva")
SHOP = WorkspaceRow(UUID(int=2), "shop", "Shop")
NOW = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)


class Rounds:
    def __init__(self) -> None:
        self.asked: list[list[UUID]] = []
        self.fail = False

    async def __call__(self, workspaces: Sequence[UUID]) -> int:
        if self.fail:
            raise RuntimeError("down")
        self.asked.append(list(workspaces))
        return 2


def test_each_workspace_once_a_day_and_a_new_day_runs_again() -> None:
    rounds, now = Rounds(), [NOW]
    directory = WorkspaceDirectory([EVA])
    job = LessonRounds(rounds, directory, clock=lambda: now[0])
    assert asyncio.run(job.round()) == 2
    assert asyncio.run(job.round()) == 0  # the same day: nothing is due
    directory.replace([EVA, SHOP])
    asyncio.run(job.round())  # a workspace added today is still due
    now[0] = NOW + timedelta(days=1)
    asyncio.run(job.round())
    assert rounds.asked == [[EVA.workspace_id], [SHOP.workspace_id], [EVA.workspace_id, SHOP.workspace_id]]


def test_a_failed_round_is_said_and_tried_again() -> None:
    rounds = Rounds()
    rounds.fail = True
    job = LessonRounds(rounds, WorkspaceDirectory([EVA]), clock=lambda: NOW)
    assert asyncio.run(job.round()) == 0
    rounds.fail = False
    assert asyncio.run(job.round()) == 2  # not marked done when it failed


def test_start_runs_a_round_and_close_stops_it() -> None:
    rounds = Rounds()

    async def body() -> None:
        job = LessonRounds(
            rounds, WorkspaceDirectory([EVA]), clock=lambda: NOW, first_after_s=0, every_s=3600
        )
        await job.start()
        await asyncio.sleep(0.05)
        await job.close()
        await LessonRounds(rounds, WorkspaceDirectory([]), clock=lambda: NOW).close()  # never started

    asyncio.run(body())
    assert rounds.asked == [[EVA.workspace_id]]
