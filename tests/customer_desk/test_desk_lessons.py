"""Lessons: proposed by code from the owner's marks, accepted by the owner, never over a serious email."""

from __future__ import annotations

from typing import Any

import pytest

from agentzaaheen.core.sdk.email_triage import MailClass
from desk import lessons
from desk.seed import NEXT_OFFER, OFFERS
from tests.customer_desk.world import Claude, Visitor, reply, running, sort_as

SUBJECTS = ("This month: stronger boxes", "Paper tape for your parcels", "Tissue paper in new colours")
SAM = "Where is DR-1042?"


def teach(me: Visitor) -> dict[str, Any]:
    for subject in SUBJECTS:
        assert me.post(f"emails/{me.email(subject)['id']}/not-important").status_code == 204
    lesson: dict[str, Any] = me.desk()["lessons"][0]
    return lesson


def test_the_third_mark_proposes_a_lesson_with_its_evidence() -> None:
    with running() as world:
        me = world.visitor()
        for subject in SUBJECTS[:2]:
            for _ in range(2):  # marking twice counts once
                me.post(f"emails/{me.email(subject)['id']}/not-important")
        assert me.desk()["lessons"] == []
        lesson = teach(me)
        assert (lesson["state"], lesson["sender"], lesson["used"]) == ("proposed", OFFERS[1], 0)
        assert sorted(lesson["evidence"]) == sorted(SUBJECTS)


def test_an_accepted_lesson_sorts_the_next_offer() -> None:
    with running(Claude(sort=sort_as("L2", "sales"))) as world:
        me = world.visitor()
        lesson = teach(me)
        assert me.post(f"lessons/{lesson['id']}", {"state": "active"}).status_code == 204
        me.run(NEXT_OFFER.subject)
        email = me.email(NEXT_OFFER.subject)
        assert email["state"] == "no_reply"
        assert email["steps"][-1]["text"] == "Your lesson about this sender: no reply needed."
        assert me.desk()["lessons"][0]["used"] == 1
        assert world.claude.talks == []
        me.post(f"lessons/{lesson['id']}", {"state": "off"})
        me.post(f"lessons/{lesson['id']}", {"state": "active"})  # only one more offer ever comes
        assert sum(e["subject"] == NEXT_OFFER.subject for e in me.desk()["emails"]) == 1


def test_a_lesson_switched_off_changes_nothing() -> None:
    with running(Claude(sort=sort_as("L2", "sales"))) as world:
        me = world.visitor()
        lesson = teach(me)
        me.post(f"lessons/{lesson['id']}", {"state": "active"})
        me.post(f"lessons/{lesson['id']}", {"state": "off"})
        me.run(NEXT_OFFER.subject)
        assert me.email(NEXT_OFFER.subject)["state"] == "needs_owner"
        assert me.desk()["lessons"][0]["used"] == 0


@pytest.mark.parametrize(("level", "category"), [("L3", "bug"), ("L4", "legal")])
def test_a_lesson_never_lowers_a_serious_email(level: str, category: str) -> None:
    with running(Claude(sort=sort_as(level, category))) as world:
        me = world.visitor()
        lesson = teach(me)
        me.post(f"lessons/{lesson['id']}", {"state": "active"})
        me.run(NEXT_OFFER.subject)
        email = me.email(NEXT_OFFER.subject)
        assert (email["level"], email["state"]) == (level, "needs_owner")
        assert me.desk()["lessons"][0]["used"] == 0


def test_only_l0_to_l2_may_be_touched() -> None:
    assert [level.value for level in MailClass if lessons.applies(level)] == ["L0", "L1", "L2"]


def test_marking_a_severe_email_does_not_close_it() -> None:
    bank = "Our new bank details"
    with running() as world:
        me = world.visitor()
        me.run(bank)
        me.post(f"emails/{me.email(bank)['id']}/not-important")
        assert (me.email(bank)["state"], me.email(bank)["not_important"]) == ("needs_owner", True)


def test_marking_closes_an_open_reply_for_good() -> None:
    with running(Claude(turns=[reply("Thank you for writing.")])) as world:
        me = world.visitor()
        me.run(SAM)
        offer = me.email(SAM)["proposal"]
        me.post(f"emails/{me.email(SAM)['id']}/not-important")
        assert me.email(SAM)["state"] == "no_reply"
        assert me.post(f"proposals/{offer['id']}/approve", {"digest": offer["digest"]}).status_code == 409


def test_unknown_ids_states_and_an_email_at_work_are_refused() -> None:
    with running(Claude(wait=5.0)) as world:
        me = world.visitor()
        assert me.post("emails/nope/not-important").json() == {"detail": "email.unknown"}
        assert me.post("lessons/nope", {"state": "active"}).json() == {"detail": "lesson.unknown"}
        assert me.post("lessons/nope", {"state": "proposed"}).status_code == 422
        me.post("run", {"email_id": me.email(SAM)["id"]})
        while me.email(SAM)["state"] != "working":
            pass
        busy = me.post(f"emails/{me.email(SAM)['id']}/not-important")
        assert (busy.status_code, busy.json()) == (409, {"detail": "email.busy"})
