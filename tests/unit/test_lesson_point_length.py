"""A reviewer's long point still becomes a lesson, cut after a whole word (2 Jan 2027)."""

from agentzaaheen.core.policy import lesson_work_round
from agentzaaheen.core.policy.lessons import MAX_TEXT


def test_a_long_point_is_cut_to_a_lessons_length() -> None:
    assert lesson_work_round._MAX_TEXT == MAX_TEXT
    for point in ("word " * 90, "w" * 450):
        cut = lesson_work_round._fitting(point.strip())
        assert len(cut) <= MAX_TEXT
        assert cut.endswith("…")
    assert lesson_work_round._fitting("Say the number.") == "Say the number."
