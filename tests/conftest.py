"""Fixtures shared by unit and integration tests."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from hypothesis import settings

from agentzaaheen.core.api.principal import act_as
from tests.fixtures.principals import OWNER

# Property tests check answers, not speed: one stall on a busy laptop is not a failure. Hypothesis fails any
# example slower than 0.2 seconds by default, which blocked a push with nothing wrong in the code.
settings.register_profile("agentzaaheen", deadline=None)
settings.load_profile("agentzaaheen")


@pytest.fixture
def acting_owner() -> Iterator[None]:
    """Call the dashboard's parts directly as a request with no sign-in would: acting for ``OWNER``.

    A module that drives those parts outside an HTTP request opts in with
    ``pytestmark = pytest.mark.usefixtures("acting_owner")``. Runs started with ``asyncio.run`` copy it.
    """
    act_as(OWNER)
    yield
    act_as(None)
