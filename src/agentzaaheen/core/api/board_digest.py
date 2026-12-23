"""What the Board did by itself, in the owner's morning briefing and email report (ADR-051 decision 9).

:func:`read_board_digest` reads one workspace, behind its own wall, since the
last digest: how many results the Board decided, what went to a person and why
(from the audit log), and the week's measure as the Board approvals card shows
it. ``None`` when the Board is switched off there or nothing happened, so
nothing is said. :func:`digest_text` words it from fixed templates: counts and
our own words only, never a chain's name, a result or a reviewer's words.

A proposal or a lesson always waits for a person, so it is not listed as
passed on by the Board; the week's measure counts it.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.policy.board_approvals import WEEK
from agentzaaheen.core.store import AuditRows, Scoped
from agentzaaheen.core.store.board_settings import BoardSettingsRows

# The audit entries that say a result went to a person: the Board's own, and a fix that never finished.
_ACTIONS = ("board.skipped", "chain.review_skipped", "agent.review_skipped")
# Why each went to a person, in plain words (a test holds this list to the Board's own codes). A code not
# here is left out: ``board.decided`` (a person was first), and a skipped review's (the Board's own says it).
PASSED_WORDS: Mapping[str, str] = {
    "board.kind_off": "this kind of work is taken off the Board's list",
    "board.stopped": "a stop switch was on",
    "board.daily_cap": "the daily limit was reached",
    "board.customer_data": "may hold customer data",
    "board.not_reviewed": "could not be reviewed",
    "board.not_ready": "the reviewer did not call it ready",
    "board.rounds_used": "still needs changes after 2 fixes",
    "board.fix_refused": "its agent could not take the fix",
    "board.no_name_list": "the customer-name check is not set up",
    "board.leak_check": "may hold a secret or customer details",
    "board.model_changed": "the Board's model changed",
    "board.not_allowed": "the access rules stopped the Board",
    "board.always_person": "about spending, code, a client or something severe",
    "board.outside_text": "the Board's own version was made from outside text",
    "board.fix_checks": "the Board's own version did not pass its checks",
    "board.fix_failed": "the Board could not write its own version",
    "board.fix_too_long": "too long for the Board to write again",
    "board.fix_used": "the Board tried its own version before",
    "review.fix_stopped": "the fix did not finish",
    "review.cut_off": "the review was cut off",
}


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PassedFact(_View):
    """Results that went to a person for one reason (a code of :data:`PASSED_WORDS`)."""

    reason: str
    count: int = Field(ge=1)


class BoardDigest(_View):
    """One workspace's Board since the last digest, and the week's decisions closed, in counts."""

    decided: int = Field(ge=0)  # accepted, and each result sent back for fixes
    passed: tuple[PassedFact, ...] = ()
    week_by_board: int = Field(default=0, ge=0)
    week_closed: int = Field(default=0, ge=0)


async def read_board_digest(scope: Scoped, *, since: datetime, now: datetime) -> BoardDigest | None:
    """The workspace's digest since ``since``; ``None``: the Board is off here, or nothing happened."""
    rows = BoardSettingsRows(scope)
    settings = await rows.get()
    if settings is None or not settings.on:
        return None
    decided = await rows.decided_since(since)
    reasons = await AuditRows(scope).reasons(scope.require_workspace(), _ACTIONS, since)
    passed = tuple(PassedFact(reason=code, count=n) for code, n in reasons if code in PASSED_WORDS)
    if not decided and not passed:
        return None
    week = await rows.week(now - WEEK)
    return BoardDigest(
        decided=decided,
        passed=passed,
        week_by_board=week.by_board,
        week_closed=week.by_board + week.by_people,
    )


def digest_text(digest: BoardDigest, *, last: str) -> str:
    """The digest in plain words; ``last`` names what it follows ("briefing", "email report")."""
    parts = [f"The Board decided {digest.decided or 'none'} by itself since the last {last}."]
    if digest.passed:
        reasons = ", ".join(f"{PASSED_WORDS[p.reason]} ({p.count})" for p in digest.passed)
        parts.append(f"{sum(p.count for p in digest.passed)} went to a person: {reasons}.")
    if digest.week_closed:
        share = round(100 * digest.week_by_board / digest.week_closed)
        parts.append(
            f"Last 7 days: {share}% of decisions closed without a person "
            f"({digest.week_by_board} of {digest.week_closed})."
        )
    return " ".join(parts)


__all__ = ["PASSED_WORDS", "BoardDigest", "PassedFact", "digest_text", "read_board_digest"]
