"""What a visitor changed on one sample business of their own desk (``portal.state``), read and kept.

Each kind of change has a name of its own, so none can fill the room of another. Only ids that the sample
really has are ever kept, and what a visitor writes is bounded here as well as in the routes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, fields
from typing import Any

from desk.portal import state
from desk.store import Tx

type Json = dict[str, Any]

MOST_CHARS = 18_000  # of one kind, as JSON; ``state`` refuses more than 20,000


@dataclass
class Marks:
    """The changes, each by the id of what was changed."""

    agents: dict[str, Json] = field(default_factory=dict)  # enabled, cap_minor
    workspace: Json = field(default_factory=dict)  # enabled, cap_minor
    chains: dict[str, str] = field(default_factory=dict)  # on, paused
    proposals: dict[str, Json] = field(default_factory=dict)  # status, at
    results: dict[str, Json] = field(default_factory=dict)  # decision, at
    lessons: dict[str, Json] = field(default_factory=dict)  # status, text, at
    taught: list[Json] = field(default_factory=list)  # id, role, text, at
    posts: list[Json] = field(default_factory=list)  # id, thread, channel, kind, body, at
    seen: list[str] = field(default_factory=list)  # task ids


KINDS = tuple(one.name for one in fields(Marks))


def _name(slug: str, kind: str) -> str:
    return f"sample.{slug}.{kind}"


def read(tx: Tx, desk_id: str, slug: str) -> Marks:
    """Everything this visitor changed on this business."""
    found = {kind: state.read(tx, desk_id, _name(slug, kind)) for kind in KINDS}
    return Marks(**{kind: value for kind, value in found.items() if value is not None})


def fits(value: object) -> bool:
    """Whether a kind's changes still fit in its room."""
    return len(json.dumps(value)) <= MOST_CHARS


def keep(tx: Tx, desk_id: str, slug: str, kind: str, marks: Marks) -> None:
    """Keep one kind of change."""
    state.keep(tx, desk_id, _name(slug, kind), getattr(marks, kind))
