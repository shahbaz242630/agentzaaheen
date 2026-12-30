"""Who reads and posts where on the message board (ADR-038, F14 slice 2a).

A role's **seat** on the board comes from its frozen job card (``ROLE.md``):

- every agent reads and posts in its project's channel and in ``help``;
- an agent whose card says it reports to a department head (or the head itself)
  also has its department's ``team-`` channel;
- heads and the Project Lead also sit in ``board``;
- a role that runs on Claude (its card's "Model" row, ADR-033) is never given a
  customer-side message: customer-side threads stay with local-model roles;
- any other role reads the customer-side messages of people and of the roles that
  work with customers (so support can ask it for help), but not another role's
  **retelling** (30 Dec 2026): what a run posts after reading one is customer-side
  too, so one such note used to mark every later agent's work, day after day, and
  the Board could read none of it;
- a role that works with customers' words (Customer Support, Reviews &
  Feedback, or any card whose "Model" row speaks of customers) marks what it
  posts customer-side, and so does every answer in that thread (the database).

A built-in job (the scout) has no card: it reads ``project`` and ``help`` and
nothing customer-side.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from agentzaaheen.core.registry.roles import level_of
from agentzaaheen.core.sdk import ModelLevel
from agentzaaheen.core.store import BoardChannel


class Department(StrEnum):
    """The seven departments with a head (``docs/hr``)."""

    ENGINEERING = "engineering"
    PRODUCT = "product"
    GROWTH = "growth"
    CUSTOMERS = "customers"
    FINANCE = "finance"
    AUDIT = "audit"
    OFFICE = "office"


TEAM_CHANNEL: Mapping[Department, BoardChannel] = {
    Department.ENGINEERING: BoardChannel.TEAM_ENGINEERING,
    Department.PRODUCT: BoardChannel.TEAM_PRODUCT,
    Department.GROWTH: BoardChannel.TEAM_GROWTH,
    Department.CUSTOMERS: BoardChannel.TEAM_CUSTOMERS,
    Department.FINANCE: BoardChannel.TEAM_FINANCE,
    Department.AUDIT: BoardChannel.TEAM_AUDIT,
    Department.OFFICE: BoardChannel.TEAM_OFFICE,
}

HEADS: Mapping[str, Department] = {
    "head-of-engineering": Department.ENGINEERING,
    "cpo": Department.PRODUCT,
    "cmo": Department.GROWTH,
    "head-of-customers": Department.CUSTOMERS,
    "cfo": Department.FINANCE,
    "chief-auditor": Department.AUDIT,
    "office-manager": Department.OFFICE,
}
BOARD_SEATS = frozenset({*HEADS, "project-lead"})
CUSTOMER_ROLES = frozenset({"customer-support", "reviews-feedback"})
# Whose customer-side messages any local-model role may read: they ask the team for help with a customer.
FIRST_HAND_ROLES = CUSTOMER_ROLES | {"support-triage"}

# The head's name as job cards write it in "Reports to"; the first one named is the department.
_HEAD_NAMES: tuple[tuple[re.Pattern[str], Department], ...] = (
    (re.compile(r"\bhead of engineering\b", re.IGNORECASE), Department.ENGINEERING),
    (re.compile(r"\bCPO\b"), Department.PRODUCT),
    (re.compile(r"\bCMO\b"), Department.GROWTH),
    (re.compile(r"\bhead of customers\b", re.IGNORECASE), Department.CUSTOMERS),
    (re.compile(r"\bCFO\b"), Department.FINANCE),
    (re.compile(r"\bchief auditor\b", re.IGNORECASE), Department.AUDIT),
    (re.compile(r"\boffice manager\b", re.IGNORECASE), Department.OFFICE),
)
_REPORTS_TO = re.compile(r"^\|\s*\*\*Reports to\*\*\s*\|([^\n]*)\|", re.MULTILINE)
_MODEL = re.compile(r"^\|\s*\*\*Model\*\*\s*\|([^\n]*)\|", re.MULTILINE)
_CUSTOMER_WORDS = re.compile(r"\bcustomer", re.IGNORECASE)


@dataclass(frozen=True)
class BoardSeat:
    """Where one role reads and posts, and what it may see."""

    channels: frozenset[BoardChannel]
    team: BoardChannel | None  # its department's channel, if it has one
    reads_customer_side: bool
    posts_customer_side: bool
    reads_retold: bool = False  # customer-side words another ordinary role passed on (customer roles only)

    def may_post(self, channel: BoardChannel) -> bool:
        """Whether it may post in ``channel``: only where it reads, and customer words never in ``board``."""
        return channel in self.channels and not (self.posts_customer_side and channel is BoardChannel.BOARD)


SYSTEM_SEAT = BoardSeat(
    frozenset({BoardChannel.PROJECT, BoardChannel.HELP}),
    None,
    reads_customer_side=False,
    posts_customer_side=False,
)


def department_of(role_id: str, card: str) -> Department | None:
    """The role's department: a head's own, or the first head its "Reports to" row names."""
    if role_id in HEADS:
        return HEADS[role_id]
    match = _REPORTS_TO.search(card)
    if match is None:
        return None
    row = match.group(1)
    named = [(found.start(), dept) for pattern, dept in _HEAD_NAMES if (found := pattern.search(row))]
    return min(named)[1] if named else None


def seat_for(role_id: str, pack: Mapping[str, str]) -> BoardSeat:
    """The seat of a workspace agent running the frozen ``pack``."""
    card = pack.get("ROLE.md", "")
    department = department_of(role_id, card)
    team = TEAM_CHANNEL[department] if department is not None else None
    channels = {BoardChannel.PROJECT, BoardChannel.HELP}
    if team is not None:
        channels.add(team)
    if role_id in BOARD_SEATS:
        channels.add(BoardChannel.BOARD)
    on_claude = level_of(card) >= ModelLevel.SONNET
    model_row = _MODEL.search(card)
    with_customers = role_id in CUSTOMER_ROLES or (
        model_row is not None and _CUSTOMER_WORDS.search(model_row.group(1)) is not None
    )
    return BoardSeat(
        frozenset(channels),
        team,
        reads_customer_side=not on_claude,
        posts_customer_side=with_customers,
        reads_retold=with_customers,
    )
