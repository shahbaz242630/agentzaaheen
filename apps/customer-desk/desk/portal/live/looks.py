"""The scout's advice. On the first page a look is followed by its next step, the team; here it only advises.

The engine hands what stood its check to :func:`keep` instead of setting the team, so a look touches
none of the owner's choices, whatever they change while it runs. Nothing follows until they sign the set-up.
"""

from __future__ import annotations

from typing import Any

from desk import files
from desk.portal import state
from desk.store import Tx

FOUND = "live:scout-found"


def found(tx: Tx, desk_id: str) -> dict[str, Any] | None:
    """The newest advice: ``result``, ``areas``, ``suggested`` and ``links``."""
    kept: dict[str, Any] | None = state.read(tx, desk_id, FOUND)
    return kept


def keep(
    tx: Tx, desk_id: str, result: dict[str, Any], areas: list[dict[str, str]], links: list[dict[str, str]]
) -> None:
    """Keep what a look found (``desk.scout.Keep``)."""
    told = dict(result)
    if files.price_lists(tx, desk_id):  # it is in the folder, so it is not missing
        told["missing"] = [one for one in told["missing"] if "price list" not in one.lower()]
    advice = {"suggested": told.pop("suggested", []), "result": told, "areas": areas, "links": links}
    if state.size(advice) > state.MAX_BYTES:  # long words: the sentences matter more than what they rest on
        advice = {**advice, "suggested": [], "links": []}
    state.keep(tx, desk_id, FOUND, advice)
