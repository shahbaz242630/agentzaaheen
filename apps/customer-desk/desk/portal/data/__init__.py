"""Answers kept as files: the empty shape of every read, and the list of connectors, skills and plugins.

Both were read from the real dashboard server in its sample mode, so they are its own shapes.
"""

from __future__ import annotations

import json
from copy import deepcopy
from functools import cache
from pathlib import Path
from typing import Any


@cache
def _file(name: str) -> Any:  # noqa: ANN401  # JSON
    return json.loads((Path(__file__).parent / name).read_text(encoding="utf-8"))


def empty(name: str) -> Any:  # noqa: ANN401  # JSON
    """The empty answer of one read, such as ``W/agents`` (a workspace's) or ``briefings``."""
    return deepcopy(_file("empty.json")[name])


def registry() -> Any:  # noqa: ANN401  # JSON
    """The Customize page's connectors, skills and plugins."""
    return deepcopy(_file("registry.json"))
