"""Fixtures shared by unit and integration tests."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator

import pytest
from hypothesis import settings

import tests.full_speed  # noqa: F401  # importing it is what asks for full speed
from agentzaaheen.core.api.principal import act_as
from tests.fixtures.principals import OWNER
from tests.untraced import build_routes_untraced
from tools.dashboard_reread import HourlyReads
from tools.dashboard_uptime import UptimeLive

# Property tests check answers, not speed: one stall on a busy laptop is not a failure. Hypothesis fails any
# example slower than 0.2 seconds by default, which blocked a push with nothing wrong in the code.
settings.register_profile("agentzaaheen", deadline=None)
settings.load_profile("agentzaaheen")

build_routes_untraced()

# A push runs these tests inside a git hook, where git's own variables name OUR repository and win over
# ``git -C``: a test that made a repository of its own wrote its commits into our branch (31 Dec 2026).
for _name in [name for name in os.environ if name.startswith("GIT_")]:
    del os.environ[_name]


@pytest.fixture(autouse=True)
def _no_thread_outlives_its_test() -> Iterator[None]:
    """Stop the dashboard's background readers a test started, when that test ends.

    Left waiting, the hourly one woke in the middle of another test once a full run took over an hour, and
    failed it by writing to a log that was closed by then.
    """
    started: list[HourlyReads | UptimeLive] = []
    hourly, uptime = HourlyReads.start, UptimeLive.start

    def start_hourly(self: HourlyReads) -> threading.Thread:
        started.append(self)
        return hourly(self)

    def start_uptime(self: UptimeLive) -> threading.Thread:
        started.append(self)
        return uptime(self)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(HourlyReads, "start", start_hourly)
        patch.setattr(UptimeLive, "start", start_uptime)
        yield
    for reader in started:
        reader.stop()


@pytest.fixture
def acting_owner() -> Iterator[None]:
    """Call the dashboard's parts directly as a request with no sign-in would: acting for ``OWNER``.

    A module that drives those parts outside an HTTP request opts in with
    ``pytestmark = pytest.mark.usefixtures("acting_owner")``. Runs started with ``asyncio.run`` copy it.
    """
    act_as(OWNER)
    yield
    act_as(None)
