"""Each health tool says how it stands, by the same reads it answers from. All made up."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import pytest

from agentzaaheen.core.api.held import HeldRead
from agentzaaheen.core.policy.data_sources import SourceFacts, SourceState
from agentzaaheen.core.sdk import HeartbeatReport
from agentzaaheen.core.store import WorkspaceRow
from tests.unit.test_connector_reads import EVA, NOW, WORKSPACE
from tests.unit.test_payment_reads import broken, stand
from tools.dashboard_monitoring import HEALTHCHECKS_READ, MONITORING_TOOLS
from tools.dashboard_watch_reads import WatchReads

FRESH = HeldRead(timedelta(minutes=5), HeartbeatReport(source="healthchecks", checks=(), fetched_at=NOW))
OLD = HeldRead(
    timedelta(minutes=5),
    HeartbeatReport(source="healthchecks", checks=(), fetched_at=NOW - timedelta(days=1)),
)


def stands(held: Mapping[str, HeldRead], statuses: Any) -> dict[str, SourceState]:
    def mine(wid: object) -> WorkspaceRow | None:
        return WORKSPACE if wid == EVA else None

    reads = WatchReads(None, lambda _p, c: held.get(c), mine, lambda: NOW, statuses=statuses)
    return asyncio.run(reads.tools_for(EVA)).stands


@pytest.mark.parametrize(
    ("held", "statuses", "expected"),
    [
        ({"healthchecks": FRESH}, stand({}), SourceState.READY),
        ({"healthchecks": OLD}, stand({}), SourceState.UNREADABLE),
        ({}, stand({"healthchecks": "live"}), SourceState.UNREADABLE),
        ({}, stand({}), SourceState.NOT_SET_UP),
        ({}, broken, SourceState.UNCHECKED),
    ],
)
def test_a_health_tool_stands_as_its_reads_do(
    held: dict[str, HeldRead], statuses: Any, expected: SourceState
) -> None:
    found = stands(held, statuses)
    assert set(found) == set(MONITORING_TOOLS)
    assert found[HEALTHCHECKS_READ] is expected
    assert SourceFacts(found).for_reviewer().count(".read): ") == len(MONITORING_TOOLS)
