"""What the Board may decide: a fixed list in code, per kind (ADR-051 decision 2, ADR-SEC-023).

The Board (Claude on the tenant's own key, ``system:board``) decides only what
this table names. A kind not in it, or a decision not listed for its kind, is
a person's, whatever the reviewer said. The owner may take a kind off the list
for one workspace (``workspace_settings.board_kinds_off``); nothing in the app
adds to it: a new kind needs an amendment to ADR-051 and ADR-SEC-023, and a
change here (a test pins the table).

It lists two decisions on a chain run's result. **Accepting** it (slice 1) is a
label with no effect outside Agent Zaaheen. **Sending it back** (slice 2) has the
chain's last agent do its own step again with the reviewer's points, twice at
most, inside that agent's own caps. Anything a chain would send, spend or
publish still waits as a proposal of its own, for a person.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from enum import StrEnum
from types import MappingProxyType


class BoardKind(StrEnum):
    """Kinds of work item the Board may ever decide."""

    CHAIN_RESULT = "chain_result"


class BoardDecision(StrEnum):
    """Decisions the Board may ever make."""

    ACCEPT = "accept"
    SEND_BACK = "send_back"  # its agent does the last step again, twice at most (slice 2)


BOARD_LIST: Mapping[BoardKind, frozenset[BoardDecision]] = MappingProxyType(
    {BoardKind.CHAIN_RESULT: frozenset({BoardDecision.ACCEPT, BoardDecision.SEND_BACK})}
)

# Why the Board accepted a result, as the page shows it under "Accepted by the Board".
BOARD_REASON = (
    "The reviewer said it is ready with no points, and every check passed: no customer data, no secrets or "
    "customer names, within the day's limit."
)
# Why it sent one back, as the page shows it over the reviewer's points.
BOARD_SENT_BACK_REASON = (
    "The reviewer said it needs changes, so its agent does the last step again with the points below."
)


def board_may(kind: str, decision: str, *, kinds_off: Collection[str] = ()) -> bool:
    """Whether the Board may make ``decision`` on ``kind`` here (not taken off by the owner)."""
    if kind in kinds_off:
        return False
    listed = next((d for k, d in BOARD_LIST.items() if k.value == kind), frozenset())
    return any(d.value == decision for d in listed)


__all__ = [
    "BOARD_LIST",
    "BOARD_REASON",
    "BOARD_SENT_BACK_REASON",
    "BoardDecision",
    "BoardKind",
    "board_may",
]
