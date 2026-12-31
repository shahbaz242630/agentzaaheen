"""Message-board channels (ADR-038, F14 slice 2a): who reads and posts where, and the model's board line.

No database here: a role's seat from its job card, the ``board:`` line's channel, answer and
request words, and what the model is shown. The store, the turn limit and the runner's own
checks are in ``tests/integration/test_board_channels.py``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.policy.board import (
    BOARD_SEATS,
    HEADS,
    SYSTEM_SEAT,
    Department,
    department_of,
    seat_for,
)
from agentzaaheen.core.runner.agent import MessageDraft
from agentzaaheen.core.runner.shape import MAX_RETRIES, ShapeRefusal
from agentzaaheen.core.runner.tool_loop import (
    MAX_CALLS,
    NOTE_FAULTS,
    Answer,
    StepShape,
    board_text,
    messages_for,
)
from agentzaaheen.core.store import Board, BoardChannel, BoardKind, BoardMessage
from agentzaaheen.core.store.board import MAX_MESSAGE_CHARS, MAX_READ
from tests.fixtures.principals import OWNER

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
TENANT = UUID("00000000-0000-4000-8000-0000000000e1")
EVA = UUID("00000000-0000-4000-8000-0000000000e2")
AGENT = UUID("00000000-0000-4000-8000-0000000000e4")
RUN = UUID("00000000-0000-4000-8000-0000000000e3")
NL = chr(10)
FENCE = "```"
CHAIRMAN = OWNER.actor  # the person who posts, by id (ADR-042)


def card(reports_to: str, model: str) -> dict[str, str]:
    """A frozen pack's job card with the two rows the seat is read from."""
    return {
        "ROLE.md": NL.join(
            [
                "# A role",
                "",
                "| | |",
                "|---|---|",
                "| **Highest permission** | Read |",
                f"| **Reports to** | {reports_to} |",
                f"| **Model** | {model} |",
            ]
        )
    }


LOCAL = "Local open-source model"
OPUS = "Claude Opus 5.5, medium effort (`../../_shared/models.md`)"


def message(  # each is a separate field of the message
    body: str,
    *,
    at: int = 9,
    channel: BoardChannel = BoardChannel.PROJECT,
    thread: UUID | None = None,
    closed: bool = False,
    author: str = f"agent:{AGENT}",
) -> BoardMessage:
    agent = author != CHAIRMAN
    return BoardMessage(
        id=uuid4(),
        tenant_id=TENANT,
        project_id=EVA,
        author=author,
        role="monitoring" if agent else None,
        run_id=RUN if agent else None,
        kind=BoardKind.DISCUSSION,
        body=body,
        posted_at=NOW.replace(hour=at),
        channel=channel,
        thread_id=thread,
        thread_closed=closed,
    )


def answer(*lines: str) -> str:
    return NL.join([f"{FENCE}answer", "title: Status pages", "sources: none", *lines, FENCE])


def shape(
    seat_role: str = "monitoring", *board: BoardMessage, pack: dict[str, str] | None = None
) -> StepShape:
    """A step checker for a role, shown ``board`` (given newest first, as the store gives it)."""
    seat = seat_for(seat_role, pack if pack is not None else card("Head of Engineering", LOCAL))
    return StepShape({}, "", calls_left=MAX_CALLS, board=board, seat=seat)


# ---- seats from the job card


@pytest.mark.parametrize(
    ("reports_to", "department"),
    [
        ("Head of Engineering", Department.ENGINEERING),
        ("CPO (every report also goes to the CMO)", Department.PRODUCT),  # the first named
        ("CMO (the craft) and the project's Project Lead (the project)", Department.GROWTH),
        ("Head of Customers", Department.CUSTOMERS),
        ("CFO", Department.FINANCE),
        ("Chief Auditor", Department.AUDIT),
        ("Office Manager", Department.OFFICE),
        ("CEO. Project decisions go to the Board", None),
        ("the CPOs of other companies", None),  # a whole word only
    ],
)
def test_a_roles_department_is_the_first_head_it_reports_to(
    reports_to: str, department: Department | None
) -> None:
    assert department_of("a-role", card(reports_to, LOCAL)["ROLE.md"]) is department


def test_a_head_is_its_own_department_and_a_card_without_the_row_has_none() -> None:
    assert department_of("cfo", "") is Department.FINANCE
    assert department_of("a-role", "# A role") is None
    assert set(HEADS) < BOARD_SEATS
    assert "project-lead" in BOARD_SEATS


def test_a_team_agent_reads_its_project_help_and_its_department() -> None:
    seat = seat_for(
        "monitoring", card("Head of Engineering", "Code, no AI (Tier 0). The local model explains")
    )
    assert seat.channels == {BoardChannel.PROJECT, BoardChannel.HELP, BoardChannel.TEAM_ENGINEERING}
    assert seat.team is BoardChannel.TEAM_ENGINEERING
    assert (seat.reads_customer_side, seat.posts_customer_side) == (True, False)
    assert not seat.reads_retold
    assert not seat.may_post(BoardChannel.BOARD)
    assert not seat.may_post(BoardChannel.TEAM_CUSTOMERS)


def test_a_head_on_claude_sits_on_board_and_never_reads_customer_side() -> None:
    seat = seat_for("head-of-customers", card("CEO. Customer decisions go to the Board", OPUS))
    assert seat.channels == {
        BoardChannel.PROJECT,
        BoardChannel.HELP,
        BoardChannel.TEAM_CUSTOMERS,
        BoardChannel.BOARD,
    }
    assert seat.reads_customer_side is False
    assert seat.may_post(BoardChannel.BOARD)


def test_sonnet_counts_as_claude_too() -> None:
    seat = seat_for("code-reviewer", card("Head of Engineering", "Claude Sonnet 5.5 (the exception)"))
    assert seat.reads_customer_side is False


@pytest.mark.parametrize(
    ("role", "model"),
    [
        ("customer-support", LOCAL),  # by name
        ("reviews-feedback", LOCAL),
        (
            "a-new-role",
            "**Local model only.** It reads customer emails, so never a cloud model",
        ),  # by its card
    ],
)
def test_customer_work_is_posted_customer_side_and_never_in_board(role: str, model: str) -> None:
    seat = seat_for(role, card("Head of Customers", model))
    assert seat.posts_customer_side is True
    assert seat.reads_customer_side is True
    assert not seat.may_post(BoardChannel.BOARD)


def test_a_customer_role_that_somehow_sits_on_board_still_cannot_post_there() -> None:
    seat = seat_for("project-lead", card("CEO", "Local model; it reads customer emails"))
    assert BoardChannel.BOARD in seat.channels
    assert seat.posts_customer_side is True
    assert not seat.may_post(BoardChannel.BOARD)


def test_a_built_in_job_reads_project_and_help_and_nothing_customer_side() -> None:
    assert SYSTEM_SEAT.channels == {BoardChannel.PROJECT, BoardChannel.HELP}
    assert SYSTEM_SEAT.reads_customer_side is False
    assert SYSTEM_SEAT.team is None


# ---- the model's board line


def note(text: str, checker: StepShape | None = None) -> MessageDraft | None:
    step = (checker or shape()).check(answer(f"board: {text}", "The answer."))
    assert isinstance(step, Answer)
    return step.board


def test_a_plain_note_goes_to_the_project_channel_and_starts_a_thread() -> None:
    posted = note("the status page answers slowly")
    assert posted is not None
    assert (posted.channel, posted.reply_to, posted.kind) == (
        BoardChannel.PROJECT,
        None,
        BoardKind.DISCUSSION,
    )


@pytest.mark.parametrize(
    ("words", "channel", "kind"),
    [
        ("help: request: who can check it?", BoardChannel.HELP, BoardKind.REQUEST),
        ("request: help: who can check it?", BoardChannel.HELP, BoardKind.REQUEST),  # any order
        ("team: who can check it?", BoardChannel.TEAM_ENGINEERING, BoardKind.DISCUSSION),
        ("Project: who can check it?", BoardChannel.PROJECT, BoardKind.DISCUSSION),
        ("HELP = who can check it?", BoardChannel.HELP, BoardKind.DISCUSSION),
    ],
)
def test_words_before_the_note_say_where_it_goes(words: str, channel: BoardChannel, kind: BoardKind) -> None:
    posted = note(words)
    assert posted is not None
    assert (posted.channel, posted.kind, posted.body) == (channel, kind, "who can check it?")


def fault(text: str, checker: StepShape) -> str:
    """What was wrong with the note of an answer that is kept all the same."""
    step = checker.check(answer(f"board: {text}", "The answer."))
    assert isinstance(step, Answer)
    assert step.body == "The answer."
    return step.board_fault


@pytest.mark.parametrize("words", ["board: the heads should know", "team: the heads should know"])
def test_a_channel_the_role_has_no_seat_in_becomes_the_project_channel(words: str) -> None:
    """30 Dec 2026: a finished review was refused until it was lost, for its note's channel alone."""
    no_team = shape("a-role", pack=card("CEO", LOCAL))
    posted = note(words, no_team)
    assert posted is not None
    assert (posted.channel, posted.reply_to) == (BoardChannel.PROJECT, None)
    assert posted.body == "the heads should know"
    assert fault(words, no_team) == "loop.board_channel"


def test_a_note_too_long_is_left_out_never_cut() -> None:
    checker = shape("monitoring")
    assert note("x" * (MAX_MESSAGE_CHARS + 1), checker) is None
    assert fault("x" * (MAX_MESSAGE_CHARS + 1), checker) == "loop.long_board"
    whole = note("x" * MAX_MESSAGE_CHARS, checker)
    assert whole is not None
    assert len(whole.body) == MAX_MESSAGE_CHARS


def test_a_head_may_post_in_board() -> None:
    head = shape("head-of-engineering", pack=card("CEO only", OPUS))
    posted = note("board: request: a weekly number for uptime?", head)
    assert posted is not None
    assert (posted.channel, posted.kind) == (BoardChannel.BOARD, BoardKind.REQUEST)


@pytest.mark.parametrize("role", ["project-lead", "a-role"])  # with a seat in board, and without one
def test_a_run_shown_customer_side_words_cannot_post_in_board(role: str) -> None:
    shown = message("a customer complaint").model_copy(update={"customer_side": True})
    tainted = shape(role, shown, pack=card("CEO", LOCAL))
    for _ in range(MAX_RETRIES):
        with pytest.raises(ShapeRefusal) as refused:
            note("board: heads, look", tainted)
        assert refused.value.code == "loop.board_customer_side"
    step = tainted.check(answer("board: board: heads, look", "The answer."))  # the last try
    assert isinstance(step, Answer)
    assert (step.body, step.board, step.board_fault) == ("The answer.", None, "loop.board_customer_side")
    posted = note("help: who can look?", shape(role, shown, pack=card("CEO", LOCAL)))
    assert posted is not None
    assert posted.channel is BoardChannel.HELP


def test_reply_answers_the_numbered_message_in_its_own_channel() -> None:
    older = message("is the sign-in page slow for you?", at=8, channel=BoardChannel.HELP)
    newer = message("unrelated", at=9)
    checker = shape("monitoring", newer, older)  # newest first: [1] is the older one
    for words in (
        "reply 1: yes, 4 s at 09:00",
        "reply [1]: yes, 4 s at 09:00",
        "reply #1: yes, 4 s at 09:00",
    ):
        posted = note(words, checker)
        assert posted is not None
        assert (posted.reply_to, posted.channel, posted.body) == (
            older.id,
            BoardChannel.HELP,
            "yes, 4 s at 09:00",
        )


def test_reply_with_a_request_word_keeps_both() -> None:
    first = message("is the sign-in page slow for you?")
    posted = note("request: reply 1: can you send the times?", shape("monitoring", first))
    assert posted is not None
    assert (posted.reply_to, posted.kind) == (first.id, BoardKind.REQUEST)


@pytest.mark.parametrize("number", [0, 2, 99])
def test_a_reply_to_a_message_not_shown_is_left_out(number: int) -> None:
    checker = shape("monitoring", message("one"))
    assert note(f"reply {number}: yes", checker) is None
    assert fault(f"reply {number}: yes", checker) == "loop.board_reply"


def test_a_reply_into_a_closed_conversation_is_left_out() -> None:
    checker = shape("monitoring", message("long thread", closed=True))
    assert note("reply 1: one more thing", checker) is None
    assert fault("reply 1: one more thing", checker) == "loop.board_closed"


@pytest.mark.parametrize("asked", ["help", "board"])  # one it may post in, and one it may not
def test_a_reply_is_never_moved_to_another_channel_than_it_named(asked: str) -> None:
    team = message("only for the team", channel=BoardChannel.TEAM_ENGINEERING)
    checker = shape("monitoring", team)
    assert note(f"{asked}: reply 1: yes", checker) is None
    assert fault(f"{asked}: reply 1: yes", checker) == "loop.board_reply_channel"


def test_every_note_fault_has_words_for_the_log() -> None:
    assert all(said and not said.endswith(".") for said in NOTE_FAULTS.values())


@pytest.mark.parametrize("words", ["none", "help: none", "reply 1: none", "request:"])
def test_none_after_the_words_is_still_no_note(words: str) -> None:
    assert note(words, shape("monitoring", message("one"))) is None


def test_a_note_that_only_starts_with_a_channel_like_word_keeps_its_text() -> None:
    posted = note("helpful: the cache fixed it")
    assert posted is not None
    assert (posted.channel, posted.body) == (BoardChannel.PROJECT, "helpful: the cache fixed it")


# ---- what the model is shown


def test_the_model_sees_numbers_channels_answers_and_closed_conversations() -> None:
    root = message("is the sign-in page slow?", at=7, channel=BoardChannel.HELP, closed=True)
    reply = message("yes, 4 s", at=8, channel=BoardChannel.HELP, thread=root.id, closed=True, author=CHAIRMAN)
    lone = message("an answer to something older", at=9, thread=uuid4())
    shown = board_text((lone, reply, root))
    assert (
        "[1] 2026-12-03 07:00 UTC, the monitoring agent (discussion, in help, conversation closed): is the"
        in shown
    )
    assert (
        "[2] 2026-12-03 08:00 UTC, the owner (discussion, in help, answering [1], conversation closed)"
        in shown
    )
    assert (
        "[3] 2026-12-03 09:00 UTC, the monitoring agent (discussion, in project, answering an earlier "
        "message)" in shown
    )


def test_the_prompt_names_only_the_seats_channels() -> None:
    team_agent = messages_for({}, (), "task", (), seat_for("monitoring", card("Head of Engineering", LOCAL)))
    system = team_agent[0]["content"]
    assert "team (your department's channel, team-engineering)" in system
    assert "board (the heads" not in system
    assert "'reply N:'" in system
    head = messages_for({}, (), "task", (), seat_for("cfo", card("CEO", OPUS)))[0]["content"]
    assert "team (your department's channel, team-finance)" in head
    assert "board (the heads and the owner)" in head
    plain = messages_for({}, (), "task")[0]["content"]
    assert "project (the default), help;" in plain


# ---- the store's own checks (no database needed)


class _Scope:
    tenant_id = TENANT

    def require_workspace(self) -> UUID:
        return EVA

    def connection(self) -> object:
        raise AssertionError("no database read expected")


def test_a_message_in_board_can_never_be_customer_side() -> None:
    fields = {**message("x", channel=BoardChannel.BOARD).model_dump(), "customer_side": True}
    with pytest.raises(ValueError, match="never holds customer-side"):
        BoardMessage.model_validate(fields)


def test_reading_no_channels_reads_nothing_and_limits_are_checked() -> None:
    board = Board(_Scope())  # type: ignore[arg-type]
    assert asyncio.run(board.readable((), customer_side=False, now=NOW)) == []
    for limit in (0, MAX_READ + 1):
        with pytest.raises(ValueError, match="read 1 to"):
            asyncio.run(board.readable((BoardChannel.HELP,), customer_side=False, now=NOW, limit=limit))
        with pytest.raises(ValueError, match="read 1 to"):
            asyncio.run(board.newest(limit))
