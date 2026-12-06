"""Fixtures shared by unit and integration tests."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agentzaaheen.core.api.principal import act_as
from tests.fixtures.principals import OWNER


@pytest.fixture
def acting_owner() -> Iterator[None]:
    """Call the dashboard's parts directly as a request with no sign-in would: acting for ``OWNER``.

    A module that drives those parts outside an HTTP request opts in with
    ``pytestmark = pytest.mark.usefixtures("acting_owner")``. Runs started with ``asyncio.run`` copy it.
    """
    act_as(OWNER)
    yield
    act_as(None)
