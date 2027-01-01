"""A later round's answer of the Board reviewer, for the fakes that stand in for it (ADR-051)."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

from agentzaaheen.core.llm_gateway import PromptPart
from agentzaaheen.core.runner.board_rounds import EARLIER_HEAD

_POINT = re.compile(r"^\d+\. \(round \d\) (.*)$", re.MULTILINE)


def asked_about(parts: Sequence[PromptPart]) -> list[str]:
    """The earlier points a review was asked about, in their order; none in a first round."""
    return [p for part in parts if part.text.startswith(EARLIER_HEAD) for p in _POINT.findall(part.text)]


def in_round(text: str, parts: Sequence[PromptPart]) -> str:
    """``text``, a first round's answer, as the same judgement in the shape of the round that is asked.

    In a later round a point said before is still open, any other earlier one is settled, and a point not
    said before is a new, serious one. What is not JSON stays as it is.
    """
    earlier = asked_about(parts)
    try:
        said = json.loads(text)
    except (ValueError, RecursionError):
        return text
    if not earlier or "points" not in said:
        return text
    points = said.pop("points")
    said["earlier"] = [
        {"n": n, "state": "open" if p in points else "settled", "why": "Seen."}
        for n, p in enumerate(earlier, start=1)
    ]
    said["new"] = [{"kind": "untrue", "point": p} for p in points if p not in earlier]
    return json.dumps(said)
