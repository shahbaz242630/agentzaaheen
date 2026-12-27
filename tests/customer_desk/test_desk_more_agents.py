"""The window "Connect more agents": the list is honest, and an agent that is added there really works."""

from __future__ import annotations

from desk.abilities import ABILITIES, AREAS, PILLARS
from desk.portal import chat
from desk.portal.live import library
from desk.portal.live.roles import WORKERS
from desk.portal.samples import SAMPLES
from desk.world import of_app
from tests.customer_desk.live_page import L, agents, desk, full_round, ok, refused, yes
from tests.customer_desk.world import Visitor

LEFT_OUT = ["customers", "website", "analytics"]


def without_a_writer(me: Visitor) -> None:
    """Set the desk up as a judge who leaves the Content Writer out."""
    for path, body in (
        ("by-hand", {"source": "sample"}), ("team", {"areas": LEFT_OUT}), ("pillars", {}), ("finish", None),
    ):  # fmt: skip
        assert me.post(f"setup/{path}", body).status_code < 300


def add(me: Visitor, title: str) -> None:
    """What the window's button does: the agent's own switch, with the owner's yes."""
    path, change = f"{L}agents/{agents(me)[title]}", {"enabled": True, "cap_minor": 150}
    assert me.post(path, change).status_code == 403  # never without the yes
    ok(me.post(path, {**change, "credential": yes(me, f"{path}/options", change)}))


def test_the_list_has_every_agent_once_with_the_platforms_own_label() -> None:
    with desk() as (_, me):
        found = me.get("agent-list")
        listed = found["agents"]
        roles = [one["role_id"] for one in listed]
        assert len(roles) == len(set(roles))
        working = [one["role_id"] for one in listed if one["label"] == "works_now"]
        assert working == [worker.role for worker in WORKERS] == roles[: len(working)]
        assert {one["area"] for one in listed} <= {*(pillar.name for pillar in PILLARS), library.ALL_AREAS}
        labels = {area.id: area.label for area in AREAS} | {one.id: one.label for one in ABILITIES}
        for one in library.LATER:
            assert one.label == labels[one.like] != "works_now"
        assert {area.id for area in AREAS if area.label != "works_now"} <= {one.like for one in library.LATER}
        assert all(one["what"] and "—" not in one["what"] for one in listed)


def test_the_list_is_for_people_who_are_signed_in() -> None:
    with desk() as (world, _):
        assert world.visitor(signed_in=False).http.get("/api/agent-list").status_code == 401


def test_an_agent_left_out_in_the_set_up_is_added_and_works_in_the_next_round() -> None:
    with desk() as (world, _):
        me, other = world.visitor(set_up=False), world.visitor(set_up=False)
        for one in (me, other):
            without_a_writer(one)
        assert me.get("setup")["round"]["steps"] == 3
        assert full_round(me)["state"] == "finished"
        ran = me.get("setup")["round"]
        assert (ran["areas"], ran["posts_waiting"]) == (LEFT_OUT, 0)

        add(me, "Content Writer")
        now = me.get("setup")
        assert all(one["on"] for one in now["team"])
        assert now["round"]["areas"] == LEFT_OUT  # it did not work in the round that is over
        assert len(me.get(L + "chains")["chains"][0]["steps"]) == 4
        card = next(one for one in me.get(L[:-1])["cards"] if one["id"] == "agents")
        ready = next(one for one in card["metrics"] if one["label"] == "Agents ready")
        assert (ready["value"]["value"], ready["detail"]) == (4, "of 4")

        assert full_round(me)["state"] == "finished"
        ran = me.get("setup")["round"]
        assert (ran["steps"], ran["areas"]) == (4, ["customers", "website", "marketing", "analytics"])
        assert ran["posts_waiting"] == 1
        assert [one["on"] for one in other.get("setup")["team"]] == [True, True, False, True]


def test_the_chat_counts_only_those_who_go_in_the_round() -> None:
    with desk() as (world, _):
        me = world.visitor(set_up=False)
        without_a_writer(me)
        with of_app(world.app._app).store.tx() as tx:
            row = tx.one("SELECT desk_id FROM setup WHERE stage = 'workspace' AND approved_at IS NOT NULL")
            assert row is not None
            said = " ".join(one.text for one in chat._team_facts(tx, row["desk_id"]))
        assert "The full round runs 3 of them" in said
        assert "Content Writer (off," in said


def test_one_that_does_not_work_here_or_on_a_sample_cannot_be_added() -> None:
    with desk(others=True) as (_, me):
        for one in library.LATER:
            assert refused(me.post(L + "agents", {"role_id": one.role})) == (409, "agents.not_allowed")
        for slug in SAMPLES:
            answer = me.post(f"workspaces/{slug}/agents", {"role_id": "support-triage"})
            assert refused(answer) == (403, "demo.sample_only")
