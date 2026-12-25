"""Answers kept as files: the empty shape of every read, the connectors and skills, and a made-up set-up.

``empty.json`` and ``registry.json`` were read from the real dashboard server in its sample mode, so they are
its own shapes. ``customize.json`` is made up. In it a time is written as its distance from now, ``ago:5h`` or
``in:12d``, and ``hex:<name>`` stands for a fingerprint.
"""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

_DISTANCE = re.compile(r"(ago|in):(\d+)([dhm])")
_UNITS = {"d": "days", "h": "hours", "m": "minutes"}


@cache
def _file(name: str) -> Any:  # noqa: ANN401  # JSON
    return json.loads((Path(__file__).parent / name).read_text(encoding="utf-8"))


def empty(name: str) -> Any:  # noqa: ANN401  # JSON
    """The empty answer of one read, such as ``W/agents`` (a workspace's) or ``briefings``."""
    return deepcopy(_file("empty.json")[name])


def registry() -> Any:  # noqa: ANN401  # JSON
    """The Customize page's connectors, skills and plugins."""
    return deepcopy(_file("registry.json"))


def customize(now: datetime) -> Any:  # noqa: ANN401  # JSON
    """The made-up set-up of the Customize page, with its times counted from ``now``."""
    return _dated(_file("customize.json"), now)


def _dated(value: Any, now: datetime) -> Any:  # noqa: ANN401  # JSON
    if isinstance(value, dict):
        return {key: _dated(one, now) for key, one in value.items()}
    if isinstance(value, list):
        return [_dated(one, now) for one in value]
    if not isinstance(value, str):
        return value
    if value.startswith("hex:"):
        return hashlib.sha256(value.encode()).hexdigest()
    if (found := _DISTANCE.fullmatch(value)) is None:
        return value
    distance = timedelta(**{_UNITS[found[3]]: int(found[2])})
    return (now - distance if found[1] == "ago" else now + distance).isoformat()
