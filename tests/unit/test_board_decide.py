"""The Board accepts a routine chain result itself, only when code says so (ADR-051 slice 1, ADR-SEC-023).

Over fakes: no database, no Claude. Every path that is not "the owner switched it on, the reviewer said
ready with no points, and every code check passed" ends with a person, as before the Board.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from agentzaaheen.core.llm_gateway import FixedNames
from agentzaaheen.core.llm_gateway.cloud_check import KnownNames
from agentzaaheen.core.policy import AuditDraft
from agentzaaheen.core.policy.board_list import BOARD_LIST, BoardDecision, BoardKind, board_may
from agentzaaheen.core.runner.board_decide import BoardCode, BoardDecider, BoardLook, board_note, rules_hash
from agentzaaheen.core.runner.chain_review import BoardReviewer
from agentzaaheen.core.runner.chains import ChainRuns, StepEnd
from agentzaaheen.core.runner.work_posts import WorkStep
from agentzaaheen.core.sdk import DataClass
from agentzaaheen.core.store import ChainReview, ResultDecision, ReviewVerdict, StoreError, StoreErrorCode
from agentzaaheen.core.store.board_settings import BOARD_ACTOR, BoardSettings, BoardWeek, day_start
from agentzaaheen.core.store.switches import EngagedSwitch, SwitchScope
from tests.unit.test_chain_review import (
    CHAIN,
    PACK,
    RUN,
    SPACE,
    TASK,
    Asker,
    Board,
    ChainData,
    Claude,
    Data,
    ended,
    finding,
)
from tests.unit.test_log_door_lines import lines

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
READY = (
    '{"verdict": "ready", "summary": "It answers the task with sources.", "points": [], '
    '"outside_facts": "none"}'
)
READY_WITH_POINT = (
    '{"verdict": "ready", "summary": "Fine.", "points": ["Shorten the title."], "outside_facts": "none"}'
)
NAMES = KnownNames.of(["Fatima Example"], lambda text: text.encode())
MODEL = "claude-sonnet-5-5"


class Rows:
    """A fake workspace switch: the settings, the Board's decisions today, the model it pinned."""

    def __init__(self, settings: BoardSettings | None, *, today: int = 0) -> None:
        self.settings = settings
        self.today = today
        self.paused = False
        self.pinned: list[str] = []
        self.reads = 0

    async def get(self) -> BoardSettings | None:
        self.reads += 1
        return self.settings

    async def decided_since(self, since: datetime) -> int:
        assert since == day_start(NOW)
        return self.today

    async def pin_model(self, model: str) -> bool:
        self.pinned.append(model)
        if self.settings is not None:
            self.settings = replace(self.settings, model=model)
        return True

    async def pause(self, *, at: datetime) -> bool:
        if self.settings is None or not self.settings.on:
            return False
        self.paused = True
        self.settings = replace(self.settings, on=False)
        return True

    async def week(self, since: datetime) -> BoardWeek:  # pragma: no cover  # not read by the decider
        return BoardWeek(0, 0, 0, 0)


class Reviews:
    def __init__(self, *, decided_first: bool = False) -> None:
        self.decided: list[tuple[UUID, ResultDecision, str]] = []
        self.decided_first = decided_first

    async def decide(self, review_id: UUID, decision: ResultDecision, *, by: str, at: datetime) -> bool:
        if self.decided_first:
            return False
        self.decided.append((review_id, decision, by))
        return True


class BoardData:
    def __init__(
        self,
        settings: BoardSettings | None = BoardSettings(on=True, step_up_at=NOW),  # noqa: B008
        *,
        today: int = 0,
        names: KnownNames | None = NAMES,
        stops: Sequence[EngagedSwitch] = (),
        decided_first: bool = False,
    ) -> None:
        self.rows = Rows(settings, today=today)
        self.reviews = Reviews(decided_first=decided_first)
        self.names = names
        self.stops = list(stops)
        self.audit: list[AuditDraft] = []

    async def board_fixes(self, workspace_id: UUID) -> Any:  # pragma: no cover
        raise AssertionError("the Board never writes a chain's result itself")

    async def board_settings(self, workspace_id: UUID) -> Any:
        return self.rows

    async def chain_reviews(self, workspace_id: UUID) -> Any:
        return self.reviews

    async def name_source(self) -> Any:
        return _Names(self.names)

    async def stop_switches(self) -> list[EngagedSwitch]:
        return self.stops

    async def record(self, draft: AuditDraft) -> None:
        self.audit.append(draft)


class _Names:
    def __init__(self, names: KnownNames | None) -> None:
        self._names = names

    async def known_names(self) -> KnownNames | None:
        return self._names


def kept(
    verdict: ReviewVerdict | None = ReviewVerdict.READY,
    points: tuple[str, ...] = (),
    *,
    model: str | None = MODEL,
    summary: str = "It answers the task with sources.",
) -> ChainReview:
    return ChainReview(
        UUID(int=5), CHAIN.chain_id, RUN, TASK, NOW, verdict=verdict,
        summary=None if verdict is None else summary, points=points,
        skipped="review.no_model" if verdict is None else None, model=model, cost_micro=10, untrusted=True,
    )  # fmt: skip


def decide(
    data: BoardData, review: ChainReview, *, customer: bool = False, findings: Any = None
) -> ChainReview:
    decider = BoardDecider(data, clock=lambda: NOW)
    look = BoardLook(SPACE, review, findings or (finding(),), customer, rules_hash("rules"))

    async def go() -> ChainReview:
        return await decider.decide(look, before=await decider.before(SPACE))

    return asyncio.run(go())


def test_the_list_holds_two_kinds_and_their_decisions_and_the_owner_may_only_shrink_it() -> None:
    assert dict(BOARD_LIST) == {
        BoardKind.CHAIN_RESULT: frozenset({BoardDecision.ACCEPT, BoardDecision.SEND_BACK}),
        BoardKind.AGENT_RESULT: frozenset({BoardDecision.ACCEPT, BoardDecision.SEND_BACK, BoardDecision.FIX}),
    }
    assert not board_may("chain_result", "fix")  # it never finishes a chain's result itself
    assert not board_may("agent_result", "fix", kinds_off=("agent_result",))
    assert board_may("chain_result", "accept")
    assert board_may("chain_result", "send_back")
    assert not board_may("chain_result", "send_back", kinds_off=("chain_result",))
    assert not board_may("email_thread", "send_back")
    assert not board_may("chain_result", "set_aside")
    assert not board_may("email_thread", "accept")
    assert not board_may("custom_mcp", "accept")
    assert not board_may("chain_result", "accept", kinds_off=("chain_result",))


def test_a_ready_result_with_no_points_and_every_check_passed_is_accepted_by_the_board(
    capsys: pytest.CaptureFixture[str],
) -> None:
    data = BoardData()
    decided = decide(data, kept())
    logged = lines(capsys, "board_accepted")
    assert (decided.decision, decided.decided_by, decided.decided_at) == (
        ResultDecision.ACCEPTED,
        BOARD_ACTOR,
        NOW,
    )
    assert decided.untrusted is True  # web taint is allowed, and stays on the result
    assert data.reviews.decided == [(UUID(int=5), ResultDecision.ACCEPTED, "system:board")]
    assert data.rows.pinned == [MODEL]
    (entry,) = data.audit
    assert (entry.actor, entry.action, entry.reason_code) == (
        "system:board",
        "board.accepted",
        "board.accepted",
    )
    assert entry.details["rules_hash"] == rules_hash("rules")
    assert entry.details["model"] == MODEL
    assert entry.details["checks"]
    assert len(logged) == 1
    assert logged[0]["code"] == "board.accepted"
    assert "sources" not in str(logged)  # never the reviewer's words


def test_with_the_switch_off_or_no_settings_a_person_decides_and_nothing_is_audited() -> None:
    for settings in (BoardSettings(on=False), None):
        data = BoardData(settings)
        decided = decide(data, kept())
        assert decided.decision is None
        assert data.audit == []
        assert data.reviews.decided == []


@pytest.mark.parametrize(
    ("data", "review", "customer", "code"),
    [
        (BoardData(BoardSettings(on=True, kinds_off=("chain_result",))), kept(), False, BoardCode.KIND_OFF),
        (BoardData(stops=[EngagedSwitch(SwitchScope.ALL, "")]), kept(), False, BoardCode.STOPPED),
        (BoardData(stops=[EngagedSwitch(SwitchScope.PROJECT, str(SPACE.workspace_id))]), kept(), False,
            BoardCode.STOPPED),
        (BoardData(today=25), kept(), False, BoardCode.DAILY_CAP),
        (BoardData(BoardSettings(on=True, daily_cap=0)), kept(), False, BoardCode.DAILY_CAP),
        (BoardData(), kept(), True, BoardCode.CUSTOMER_DATA),
        (BoardData(), kept(None), False, BoardCode.NOT_REVIEWED),
        (BoardData(), kept(model=None), False, BoardCode.NOT_REVIEWED),
        (BoardData(), kept(ReviewVerdict.NEEDS_CHANGES, ("Cite it.",)), False, BoardCode.NOT_READY),
        (BoardData(), kept(ReviewVerdict.DO_NOT_USE), False, BoardCode.NOT_READY),
        (BoardData(), kept(ReviewVerdict.READY, ("Shorten it.",)), False, BoardCode.NOT_READY),
        (BoardData(names=None), kept(), False, BoardCode.NO_NAME_LIST),
        (BoardData(), kept(summary="Fatima Example asked for it."), False, BoardCode.LEAK),
        (BoardData(decided_first=True), kept(), False, BoardCode.DECIDED),
    ],
)  # fmt: skip
def test_anything_else_waits_for_a_person_with_the_reason_audited(
    data: BoardData, review: ChainReview, customer: bool, code: BoardCode
) -> None:
    decided = decide(data, review, customer=customer)
    assert decided.decision is None
    (entry,) = data.audit
    assert (entry.actor, entry.action, entry.reason_code) == ("system:board", "board.skipped", code.value)
    assert entry.details["checks"] is None
    if code is not BoardCode.DECIDED:
        assert data.reviews.decided == []


def test_an_answer_holding_a_secret_or_customer_data_is_a_persons() -> None:
    data = BoardData()
    secret = finding(body="the key is sk-ant-api03-" + "a" * 90)
    assert decide(data, kept(), findings=(secret,)).decision is None
    assert data.audit[-1].reason_code == BoardCode.LEAK.value
    customer = finding().model_copy(update={"data_class": DataClass.CUSTOMER_PII})
    assert decide(data, kept(), findings=(customer,)).decision is None
    assert data.audit[-1].reason_code == BoardCode.CUSTOMER_DATA.value


def test_another_model_pauses_the_board_until_the_owner_switches_it_on_again(
    capsys: pytest.CaptureFixture[str],
) -> None:
    data = BoardData(BoardSettings(on=True, step_up_at=NOW, model="claude-opus-5-5"))
    decided = decide(data, kept())
    assert decided.decision is None
    assert data.rows.paused
    assert [(d.action, d.reason_code) for d in data.audit] == [
        ("board.paused", "board.model_changed"),
        ("board.skipped", "board.model_changed"),
    ]
    assert len(lines(capsys, "board_paused")) == 1
    # Now off: the next result goes to a person with nothing more said.
    assert decide(data, kept()).decision is None
    assert len(data.audit) == 2


def test_the_same_model_keeps_deciding() -> None:
    data = BoardData(BoardSettings(on=True, step_up_at=NOW, model=MODEL))
    assert decide(data, kept()).decided_by == BOARD_ACTOR
    assert data.rows.pinned == []


def test_switched_off_between_the_checks_a_person_decides_silently() -> None:
    data = BoardData()

    class Flipping(Rows):
        async def get(self) -> BoardSettings | None:
            self.reads += 1
            return BoardSettings(on=self.reads == 1, step_up_at=NOW)

    data.rows = Flipping(None)
    assert decide(data, kept()).decision is None
    assert data.audit == []


def test_the_board_note_says_what_it_did_why_and_keeps_the_taint() -> None:
    accepted = replace(kept(), decision=ResultDecision.ACCEPTED, decided_by=BOARD_ACTOR, decided_at=NOW)
    note = board_note("Morning news", accepted)
    assert note.startswith("The Board accepted the result of the chain 'Morning news'")
    assert "ready with no points" in note
    assert "untrusted" in note
    assert "untrusted" not in board_note("Morning news", replace(accepted, untrusted=False))


# ---- through the reviewer and the chain


def reviewer(data: Data, claude: Claude, board: BoardData) -> BoardReviewer:
    async def model() -> Claude:
        return claude

    decider = BoardDecider(board, clock=lambda: NOW)
    return BoardReviewer(data, model, rules=PACK, clock=lambda: NOW, board=decider)


def test_the_chain_posts_the_boards_note_under_the_review_when_it_accepted() -> None:
    data, posts, board = ChainData(), Board(), BoardData()
    runs = ChainRuns(data, Asker(), clock=lambda: NOW, reviewer=reviewer(data, Claude(READY), board))
    asyncio.run(runs.after(SPACE, StepEnd(ended(), True, posts, answers=UUID(int=50))))  # type: ignore[arg-type]
    assert [n.step for n in posts.notes] == [
        WorkStep.CHAIN_FINISHED,
        WorkStep.CHAIN_REVIEWED,
        WorkStep.BOARD_DECIDED,
    ]
    assert posts.notes[-1].body.startswith("The Board accepted")
    (stored,) = data.reviews.kept
    assert stored.untrusted is True  # the chain's taint, kept with the review
    assert [d.action for d in board.audit] == ["board.accepted"]


def test_a_ready_answer_with_a_point_posts_only_the_review() -> None:
    data, posts, board = ChainData(), Board(), BoardData()
    runs = ChainRuns(
        data, Asker(), clock=lambda: NOW, reviewer=reviewer(data, Claude(READY_WITH_POINT), board)
    )
    asyncio.run(runs.after(SPACE, StepEnd(ended(), True, posts)))  # type: ignore[arg-type]
    assert [n.step for n in posts.notes] == [WorkStep.CHAIN_FINISHED, WorkStep.CHAIN_REVIEWED]
    assert [d.reason_code for d in board.audit] == ["board.not_ready"]


def test_customer_side_results_are_never_the_boards_even_unreviewed() -> None:
    data, board = Data(customer=True), BoardData()
    found = asyncio.run(reviewer(data, Claude(READY), board).review(SPACE, CHAIN, TASK, RUN, tainted=False))
    assert found is not None
    assert found.decision is None
    assert [d.reason_code for d in board.audit] == ["board.customer_data"]


def test_a_database_failure_of_the_board_keeps_the_note_and_leaves_it_to_a_person(
    capsys: pytest.CaptureFixture[str],
) -> None:
    data, board = Data(), BoardData()

    class Down(Reviews):
        async def decide(self, review_id: UUID, decision: ResultDecision, *, by: str, at: datetime) -> bool:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    board.reviews = Down()
    found = asyncio.run(reviewer(data, Claude(READY), board).review(SPACE, CHAIN, TASK, RUN, tainted=False))
    assert found is not None
    assert found.decision is None
    assert len(lines(capsys, "board_failed")) == 1


def test_fixed_names_feed_the_name_check() -> None:
    """The real name source shape (FixedNames) answers the decider the same way."""

    class Real(BoardData):
        async def name_source(self) -> Any:
            return FixedNames(NAMES)

    assert decide(Real(), kept()).decided_by == BOARD_ACTOR


def test_a_board_switched_off_meanwhile_by_someone_is_not_paused_twice() -> None:
    data = BoardData(BoardSettings(on=True, step_up_at=NOW, model="claude-opus-5-5"))

    class Gone(Rows):
        async def pause(self, *, at: datetime) -> bool:
            return False  # someone switched it off between the read and the pause

    data.rows = Gone(BoardSettings(on=True, step_up_at=NOW, model="claude-opus-5-5"))
    assert decide(data, kept()).decision is None
    assert [d.action for d in data.audit] == ["board.skipped"]
