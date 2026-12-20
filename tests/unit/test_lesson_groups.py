"""How marks group into a lesson, by code only (ADR-050 slice 1), and the lesson text filter.

Every sender, domain and list here is made up (example.com style).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.llm_gateway import KnownNames
from agentzaaheen.core.policy.lessons import MAX_TEXT, text_problem
from agentzaaheen.core.store.lesson_groups import (
    GroupKey,
    MarkFact,
    category_label,
    groups_of,
    held_out,
    key_of,
    lesson_text,
    may_suggest,
    sender_domain,
)

DAY1 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
DAY2 = DAY1 + timedelta(days=1)
NEWS = key_of("other", ("low.bulk",), "Letters@News.Example.com", " <Weekly.Example.com> ")


def fact(
    at: datetime,
    *,
    by: str = "user:a",
    mark: str = "not_important",
    mail_class: str = "L3",
    key: GroupKey = NEWS,
    message: UUID | None = None,
) -> MarkFact:
    return MarkFact(message or uuid4(), mail_class, key, mark, by, at)


def test_the_key_is_lower_cased_sorted_and_hashed_the_same_way_every_time() -> None:
    assert NEWS.sender_domain == "news.example.com"
    assert NEWS.list_id == "<weekly.example.com>"
    same = key_of("other", ["low.bulk", "low.bulk"], "other@news.example.com", "<weekly.example.com>")
    assert same.hash == NEWS.hash
    assert len(NEWS.hash) == 64
    assert key_of("other", (), "x@news.example.com", "  ").list_id is None
    assert key_of("other", ("b.x", "a.y"), "x@news.example.com", None).rule_ids == ("a.y", "b.x")
    assert key_of("thanks", ("low.bulk",), "x@news.example.com", "<weekly.example.com>").hash != NEWS.hash
    assert sender_domain("no-at-sign") is None
    assert sender_domain("someone@") is None


def test_three_separate_clicks_on_two_days_make_a_group_qualify() -> None:
    (group,) = groups_of([fact(DAY1), fact(DAY1 + timedelta(hours=1)), fact(DAY2)]).values()
    assert (group.clicks, group.days, group.contradicted, group.qualifies) == (3, 2, False, True)
    assert lesson_text(group) == (
        "Emails sorted as Other, from the same sender domain and mailing list, were marked Not important "
        "3 times on 2 days."
    )


def test_a_mark_all_is_one_click_however_many_emails_it_took() -> None:
    press = [fact(DAY1) for _ in range(40)]  # one person, one moment: one click
    (group,) = groups_of([*press, fact(DAY2)]).values()
    assert (len(group.evidence), group.clicks, group.qualifies) == (41, 2, False)
    (more,) = groups_of([*press, fact(DAY2), fact(DAY2 + timedelta(hours=2), by="user:b")]).values()
    assert (more.clicks, more.qualifies) == (3, True)


def test_three_clicks_on_one_day_are_not_enough() -> None:
    (group,) = groups_of([fact(DAY1 + timedelta(minutes=n)) for n in range(5)]).values()
    assert (group.clicks, group.days, group.qualifies) == (5, 1, False)


def test_severe_and_l4_emails_and_dealt_with_marks_are_never_evidence() -> None:
    severe = key_of("other", ("severe.money",), "x@news.example.com", None)
    facts = [
        *(fact(DAY1 + timedelta(days=n), key=severe) for n in range(4)),
        *(fact(DAY1 + timedelta(days=n), mail_class="L4") for n in range(4)),
        *(fact(DAY1 + timedelta(days=n), mark="dealt_with") for n in range(4)),
    ]
    assert groups_of(facts) == {}
    assert not may_suggest("L4", ())
    assert not may_suggest("L3", ("severe.legal",))
    assert may_suggest("L3", ("high.urgent",))


def test_a_newer_dealt_with_mark_of_the_same_kind_contradicts_the_lesson() -> None:
    marks = [fact(DAY1), fact(DAY1 + timedelta(hours=1)), fact(DAY2)]
    (older,) = groups_of([*marks, fact(DAY1 - timedelta(days=1), mark="dealt_with")]).values()
    assert older.qualifies  # handled before the newest Not important: no contradiction
    (newer,) = groups_of([*marks, fact(DAY2 + timedelta(hours=1), mark="dealt_with")]).values()
    assert (newer.contradicted, newer.qualifies) == (True, False)
    other_kind = key_of("billing", (), "x@news.example.com", None)
    (still,) = groups_of(
        [*marks, fact(DAY2 + timedelta(hours=1), mark="dealt_with", key=other_kind)]
    ).values()
    assert still.qualifies


def test_without_a_list_id_the_sentence_says_only_the_sender_domain() -> None:
    key = key_of("how_to", (), "x@help.example.com", None)
    (group,) = groups_of(
        [fact(DAY1, key=key), fact(DAY1, by="user:b", key=key), fact(DAY2, key=key)]
    ).values()
    assert "from the same sender domain, were" in lesson_text(group)
    assert category_label("how_to") == "How to"


def test_about_one_email_in_ten_is_held_out_and_always_the_same_one() -> None:
    ids = [UUID(int=n) for n in range(2000)]
    held = [i for i in ids if held_out(i)]
    assert 120 < len(held) < 280  # about 10%
    assert all(held_out(i) for i in held)


def test_the_text_filter_refuses_links_control_characters_length_details_and_names() -> None:
    names = KnownNames.of(["Zorblax Quentaro"], lambda text: text.encode())
    assert text_problem("Newsletters rarely need you.", names) is None
    assert text_problem("x" * (MAX_TEXT + 1)) == "length"
    assert text_problem("   ") == "length"
    assert text_problem("Line one\nline two") == "control"
    assert text_problem("See https://example.com") == "link"
    assert text_problem("See WWW.example.com") == "link"
    assert text_problem("Mail ops@example.com about it") == "customer_detail"
    assert text_problem("Emails from Zorblax Quentaro rarely need you.", names) == "customer_name"
    assert text_problem("Emails from Zorblax Quentaro rarely need you.", None) is None


@pytest.mark.parametrize("bad", ["\x7f", "\x00"])
def test_every_control_character_is_refused(bad: str) -> None:
    assert text_problem(f"a{bad}b") == "control"
