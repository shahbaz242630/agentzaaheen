"""How corrections of agents' work group into a lesson, by code only (ADR-050 slice 2). No database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from hypothesis import given
from hypothesis import strategies as st

from agentzaaheen.core.store.lesson_work import RunSoFar, review_verdict
from agentzaaheen.core.store.work_groups import (
    CHAIN_REVIEW,
    DRAFT_EDITED,
    DRAFT_REJECTED,
    EMAIL_REPLY,
    MIN_CORRECTIONS,
    Outcome,
    WorkFact,
    WorkKey,
    agent_target,
    applies_label,
    chain_text,
    draft_text,
    ranked,
    role_label,
    role_of,
    target_label,
    work_groups,
)

DAY1 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
ROLE = "role:support-desk"
CHAIN = str(UUID(int=7))


def fact(outcome: Outcome, at: datetime, *, who: str = ROLE, target: str = "email_thread") -> WorkFact:
    chain = outcome in {Outcome.SENT_BACK, Outcome.ACCEPTED}
    return WorkFact(
        None if chain else uuid4(), uuid4() if chain else None, who, CHAIN if chain else target, outcome,
        "user:someone", at,
    )  # fmt: skip


def test_three_edits_on_two_days_qualify_and_a_newer_approval_contradicts() -> None:
    edits = [
        fact(Outcome.EDITED, DAY1),
        fact(Outcome.EDITED, DAY1),
        fact(Outcome.EDITED, DAY1 + timedelta(days=1)),
    ]
    (group,) = work_groups(edits).values()
    assert (group.key.kind, group.corrections, group.days, group.qualifies) == (DRAFT_EDITED, 3, 2, True)
    older = fact(Outcome.APPROVED, DAY1)  # before the newest correction: no contradiction
    assert work_groups([*edits, older])[group.key.hash].qualifies
    newer = fact(Outcome.APPROVED, DAY1 + timedelta(days=2))
    assert not work_groups([*edits, newer])[group.key.hash].qualifies
    elsewhere = fact(Outcome.APPROVED, DAY1 + timedelta(days=2), who=EMAIL_REPLY)  # another group's approval
    assert work_groups([*edits, elsewhere])[group.key.hash].qualifies


def test_rejections_and_chains_form_their_own_groups() -> None:
    found = work_groups(
        [
            fact(Outcome.REJECTED, DAY1),
            fact(Outcome.SENT_BACK, DAY1),
            fact(Outcome.ACCEPTED, DAY1 + timedelta(1)),
        ]
    )
    kinds = {g.key.kind: g for g in found.values()}
    assert set(kinds) == {DRAFT_REJECTED, CHAIN_REVIEW}
    assert kinds[CHAIN_REVIEW].contradicted  # a newer acceptance
    assert not kinds[DRAFT_REJECTED].contradicted  # an acceptance never contradicts drafts
    assert fact(Outcome.APPROVED, DAY1).key is None


def test_the_reviewers_points_newest_first() -> None:
    old = WorkFact(None, uuid4(), ROLE, CHAIN, Outcome.SENT_BACK, "system:board_reviewer", DAY1, ("Old.",))
    new = WorkFact(None, uuid4(), ROLE, CHAIN, Outcome.SENT_BACK, "user:x", DAY1 + timedelta(1), ("A.", "B."))
    (group,) = work_groups([old, new]).values()
    assert group.points() == ["A.", "B.", "Old."]


def test_the_templates_name_counts_and_our_own_labels_only() -> None:
    edits = [fact(Outcome.EDITED, DAY1 + timedelta(days=n)) for n in range(3)]
    (edited,) = work_groups(edits).values()
    assert draft_text(edited).startswith("People edited 3 of the drafts you wrote for email replies")
    (rejected,) = work_groups([fact(Outcome.REJECTED, DAY1, target="support_ticket")]).values()
    assert "support ticket" in draft_text(rejected)
    (chain,) = work_groups([fact(Outcome.SENT_BACK, DAY1)]).values()
    assert "the chain Weekly prices" in chain_text(chain, "Weekly prices")
    assert "one of this project's chains" in chain_text(chain, None)
    assert target_label("email_thread") == "email replies"


def test_a_single_agents_results_are_their_own_group_and_never_called_a_chain() -> None:
    agent = UUID(int=7)  # the same id as the chain's: still another group
    back = WorkFact(
        None, uuid4(), ROLE, agent_target(agent), Outcome.SENT_BACK, "system:board_reviewer", DAY1
    )
    found = work_groups([back, fact(Outcome.SENT_BACK, DAY1), fact(Outcome.ACCEPTED, DAY1 + timedelta(1))])
    assert len(found) == 2
    mine = found[WorkKey(CHAIN_REVIEW, ROLE, f"agent:{agent}").hash]
    assert not mine.contradicted  # the chain's acceptance is not about this agent's own work
    words = chain_text(mine, None)
    assert words.startswith("1 results of this agent's own scheduled work were sent back or set aside")
    assert "chain" not in words


def test_a_chain_groups_hash_never_changes() -> None:
    """Lessons kept in a live database are found by it: a new hash would orphan them."""
    assert WorkKey(CHAIN_REVIEW, ROLE, CHAIN).hash == (
        "2ae4c2cf7b02c66b1291d1a80157cb9839d2c26469166cd1400581b4c597865d"
    )


def test_who_a_lesson_is_for_in_plain_words() -> None:
    assert role_of("role:support-desk") == "support-desk"
    assert role_of(EMAIL_REPLY) is None
    assert role_label("support-desk") == "Support desk"
    assert applies_label(ROLE) == "Support desk"
    assert applies_label(EMAIL_REPLY) == "Email replies (chat)"
    assert applies_label(None) is None
    assert applies_label("role:") == "role:"


def test_the_ranking_is_most_corrected_first_then_days() -> None:
    few = work_groups([fact(Outcome.EDITED, DAY1)])
    many = work_groups([fact(Outcome.REJECTED, DAY1), fact(Outcome.REJECTED, DAY1)])
    assert [g.key.kind for g in ranked([*few.values(), *many.values()])] == [DRAFT_REJECTED, DRAFT_EDITED]


def test_how_a_run_given_lessons_went() -> None:
    lesson, run_id = uuid4(), uuid4()
    assert RunSoFar(lesson, run_id, 0, 0, 0, "accepted").effect == "helped"
    assert RunSoFar(lesson, run_id, 0, 3, 0, "set_aside").effect == "contradicted"
    assert RunSoFar(lesson, run_id, 1, 2, 1, None).effect == "contradicted"
    assert RunSoFar(lesson, run_id, 0, 2, 0, None).effect == "helped"
    assert RunSoFar(lesson, run_id, 0, 2, 1, None).effect is None  # one still waits
    assert RunSoFar(lesson, run_id, 0, 0, 0, None).effect is None  # it made nothing
    assert review_verdict("set_aside", "ready") == "set_aside"
    assert review_verdict(None, "do_not_use") == "do_not_use"
    assert review_verdict("accepted", "ready") is None


_OUTCOMES = st.sampled_from(list(Outcome))
_WHO = st.sampled_from([ROLE, "role:writer", EMAIL_REPLY])
_FACTS = st.lists(
    st.builds(
        lambda outcome, who, hours: fact(outcome, DAY1 + timedelta(hours=hours), who=who),
        _OUTCOMES,
        _WHO,
        st.integers(min_value=0, max_value=24 * 6),
    ),
    max_size=30,
)


@given(_FACTS)
def test_every_correction_lands_in_exactly_one_group_of_its_own_key(facts: list[WorkFact]) -> None:
    groups = work_groups(facts)
    corrections = [f for f in facts if f.correction]
    assert sum(g.corrections for g in groups.values()) == len(corrections)
    for hashed, group in groups.items():
        assert hashed == group.key.hash
        assert all(f.key == group.key for f in group.evidence)
        assert list(group.evidence) == sorted(group.evidence, key=lambda f: f.at)
        assert group.days <= group.corrections
        if group.qualifies:
            assert group.corrections >= MIN_CORRECTIONS
            assert not group.contradicted


@given(_FACTS, st.permutations(range(30)))
def test_the_grouping_does_not_depend_on_the_order_of_the_facts(
    facts: list[WorkFact], order: list[int]
) -> None:
    shuffled = [facts[i] for i in order if i < len(facts)]
    first, second = work_groups(facts), work_groups(shuffled)
    assert set(first) == set(second)
    for hashed in first:
        assert (first[hashed].corrections, first[hashed].days, first[hashed].contradicted) == (
            second[hashed].corrections, second[hashed].days, second[hashed].contradicted,
        )  # fmt: skip


@given(st.text(min_size=1, max_size=40), st.text(min_size=1, max_size=40), st.text(min_size=1, max_size=40))
def test_the_key_hash_is_stable_and_names_all_three_parts(kind: str, who: str, target: str) -> None:
    key = WorkKey(kind, who, target)
    assert key.hash == WorkKey(kind, who, target).hash
    assert len(key.hash) == 64
    assert key.hash != WorkKey(kind, who, f"{target}x").hash
