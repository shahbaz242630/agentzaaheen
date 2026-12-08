"""A background job that needs the laptop database keeps trying until it answers (8 Dec 2026).

On 8 Dec 2026 the dashboard started while its database was still starting; the mailbox reader tried
once, gave up for good, and a mailbox connected that afternoon was not read until a restart.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Coroutine
from typing import Any

import pytest

from agentzaaheen.core.store import StoreError, StoreErrorCode
from tools.dashboard_retry import DELAYS_S, when_ready


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


class _Waits:
    """A stand-in sleep: it writes the wait down and returns at once."""

    def __init__(self) -> None:
        self.seconds: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.seconds.append(seconds)


def _failing(times: int, error: Exception | None = None) -> Any:
    tries: list[int] = []

    async def make() -> str:
        tries.append(1)
        if len(tries) <= times:
            raise error or StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return "made"

    make.tries = tries  # type: ignore[attr-defined]
    return make


def _events(err: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in err.splitlines() if line.startswith("{")]


def test_a_database_that_answers_at_once_starts_the_job_on_the_first_try(
    capsys: pytest.CaptureFixture[str],
) -> None:
    waits = _Waits()
    assert run(when_ready("mailbox reader", _failing(0), sleep=waits)) == "made"
    assert waits.seconds == []
    printed = capsys.readouterr()
    assert [e["event"] for e in _events(printed.err)] == ["dashboard_job_started"]
    assert "waiting" not in printed.out


def test_it_tries_again_after_10_30_60_seconds_then_every_5_minutes_and_logs_each_change_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    waits, make = _Waits(), _failing(6)
    assert run(when_ready("mailbox reader", make, sleep=waits)) == "made"
    assert waits.seconds == [10.0, 30.0, 60.0, 300.0, 300.0, 300.0]
    assert DELAYS_S == (10.0, 30.0, 60.0, 300.0)
    assert len(make.tries) == 7
    printed = capsys.readouterr()
    waiting, started = _events(printed.err)  # one line when it starts failing, one when it works
    assert (waiting["event"], waiting["level"]) == ("dashboard_job_waiting", "warning")
    assert waiting["what"] == (
        "The mailbox reader has not started yet: the laptop database did not answer (store.unavailable)."
    )
    assert "first in 10 seconds" in waiting["why"]
    assert (started["event"], started["what"]) == (
        "dashboard_job_started",
        "The mailbox reader started (try 7).",
    )
    assert "waiting for the laptop database (store.unavailable)" in printed.out
    assert "started: the laptop database answered (try 7)" in printed.out


def test_any_error_is_tried_again_and_named_by_its_kind_never_its_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    waits = _Waits()
    run(when_ready("connector reader", _failing(1, RuntimeError("secret words")), sleep=waits))
    printed = capsys.readouterr()
    assert "secret words" not in printed.err + printed.out
    assert "(RuntimeError)" in _events(printed.err)[0]["what"]


def test_stopping_the_dashboard_ends_the_waiting() -> None:
    async def body() -> bool:
        async def never() -> str:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

        task = asyncio.create_task(when_ready("mailbox reader", never))  # the real sleep: 10 seconds
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return task.cancelled()

    assert run(body())
