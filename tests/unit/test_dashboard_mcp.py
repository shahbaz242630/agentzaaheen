"""The hourly check of approved custom MCP servers (ADR-041 slice 2): at start, then hourly, never fatal."""

from __future__ import annotations

import asyncio

import pytest

from tests.unit.test_log_door_lines import lines
from tools.dashboard_mcp import McpDriftCheck


def test_it_checks_at_start_and_again_after_each_wait() -> None:
    calls: list[int] = []

    async def check() -> int:
        calls.append(1)
        return 0

    async def scenario() -> None:
        job = McpDriftCheck(check, every_s=0.01)
        await job.start()
        await asyncio.sleep(0.05)
        await job.close()

    asyncio.run(scenario())
    assert len(calls) >= 2


def test_a_failed_round_is_logged_and_the_checks_go_on(capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[int] = []

    async def check() -> int:
        calls.append(1)
        raise ConnectionError("database down")

    async def scenario() -> None:
        job = McpDriftCheck(check, every_s=0.01)
        await job.start()
        await asyncio.sleep(0.05)
        await job.close()

    asyncio.run(scenario())
    assert len(calls) >= 2
    found = lines(capsys, "custom_mcp_drift_failed")
    assert found
    assert found[0]["kind"] == "ConnectionError"
    assert "database down" not in str(found[0])  # the kind only, never the message


def test_closing_before_starting_is_harmless() -> None:
    async def check() -> int:
        return 0

    asyncio.run(McpDriftCheck(check).close())
