"""What a visitor may do on a sample business. Every step changes their own desk only, and nothing leaves it.

A step that asks for a passkey in the real app goes through ``portal.yes`` here: more power needs the
owner's yes for exactly that change, less power never does. What a step may not do is refused with the code
the page has words for.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any
from uuid import uuid4

from fastapi import HTTPException

from desk import advice, lessons
from desk.portal import yes
from desk.portal.samples import marks, story_of, views
from desk.portal.samples.parts import Chain, Lesson, Proposal
from desk.portal.samples.story import Story
from desk.store import Tx
from desk.words import cleaned

type Json = dict[str, Any]


class Step:
    """One request that changes something: the desk, the business, and the moment."""

    def __init__(self, tx: Tx, desk_id: str, slug: str, now: datetime) -> None:
        self.tx, self.desk_id, self.slug, self.now = tx, desk_id, slug, now
        self.story = story_of(tx, desk_id, slug, now)

    @property
    def marks(self) -> marks.Marks:
        """What this visitor changed so far."""
        return self.story.marks

    def keep(self, kind: str) -> Story:
        """Keep one kind of change; the story with it."""
        if not marks.fits(getattr(self.marks, kind)):
            raise HTTPException(409, "demo.full")
        marks.keep(self.tx, self.desk_id, self.slug, kind, self.marks)
        self.story = story_of(self.tx, self.desk_id, self.slug, self.now)
        return self.story

    def ask(self, action: str, about: Json, says: str) -> Json:
        """Make the page's question for exactly this."""
        about = {"project": self.slug, **about}
        options = yes.ask(self.tx, self.desk_id, self.now, action=action, about=about, says=says)
        return {"options": options}

    def signed(self, action: str, about: Json, credential: object, code: str) -> None:
        """Take the owner's yes for exactly this, once. ``code``: the page's word for "ask me first"."""
        if credential is None:
            raise HTTPException(403, code)
        about = {"project": self.slug, **about}
        yes.check(self.tx, self.desk_id, self.now, action=action, about=about, credential=credential)


# ---- switches


def _switch_words(name: str, on: bool, cap: int | None) -> str:  # the switch itself
    money = (
        "no monthly cap, so it may spend nothing" if cap is None else f"a cap of USD {cap / 100:.2f} a month"
    )
    return f"{name}: switched {'on' if on else 'off'}, with {money}."


def _riskier(was: tuple[bool, int | None], on: bool, cap: int | None) -> bool:  # the switch itself
    return (on and not was[0]) or (cap or 0) > (was[1] or 0)


def agent_role(told: Story, agent_id: str) -> str:
    """The agent's role, or 404."""
    role = told.role_of(agent_id)
    if role is None:
        raise HTTPException(404, "agents.unknown_agent")
    return role


def ask_agent(step: Step, agent_id: str, on: bool, cap: int | None) -> Json:  # the switch itself
    """The question before an agent may do more."""
    title = step.story.agent[agent_role(step.story, agent_id)].title
    about = {"agent": agent_id, "on": on, "cap": cap}
    return step.ask("sample.agent", about, _switch_words(f"The {title} agent", on, cap))


def set_agent(
    step: Step, agent_id: str, on: bool, cap: int | None, credential: object
) -> Json:  # the switch itself
    """Switch an agent or change its cap."""
    agent = step.story.agent[agent_role(step.story, agent_id)]
    if _riskier(step.story.switch(agent), on, cap):
        about = {"agent": agent_id, "on": on, "cap": cap}
        step.signed("sample.agent", about, credential, "agents.needs_passkey")
    step.marks.agents[agent_id] = {"enabled": on, "cap_minor": cap}
    return views.agents(step.keep("agents"))


def ask_workspace(step: Step, on: bool, cap: int | None) -> Json:  # the switch itself
    """The question before all agents together may do more."""
    about = {"on": on, "cap": cap}
    return step.ask("sample.workspace", about, _switch_words("All agents here", on, cap))


def set_workspace(step: Step, on: bool, cap: int | None, credential: object) -> Json:  # the switch itself
    """Switch the business's agents or change their cap together."""
    if _riskier(step.story.workspace(), on, cap):
        step.signed("sample.workspace", {"on": on, "cap": cap}, credential, "agents.needs_passkey")
    step.marks.workspace = {"enabled": on, "cap_minor": cap}
    return views.agents(step.keep("workspace"))


def _chain(step: Step, chain_id: str) -> Chain:
    chain = step.story.chain_ids.get(chain_id)
    if chain is None:
        raise HTTPException(404, "chain.unknown")
    return chain


def pause_chain(step: Step, chain_id: str) -> Json:
    """Stop a chain from starting at its times."""
    if not step.story.chain_on(_chain(step, chain_id)):
        raise HTTPException(409, "chain.not_on")
    step.marks.chains[chain_id] = "paused"
    return views.chains(step.keep("chains"))


def ask_resume(step: Step, chain_id: str) -> Json:
    """The question before a chain starts again."""
    name = _chain(step, chain_id).name
    return step.ask(
        "sample.chain.resume", {"chain": chain_id}, f"Let the chain “{name}” start at its times again."
    )


def resume_chain(step: Step, chain_id: str, credential: object) -> Json:
    """Let it start again."""
    if step.story.chain_on(_chain(step, chain_id)):
        raise HTTPException(409, "chain.not_paused")
    step.signed("sample.chain.resume", {"chain": chain_id}, credential, "chain.needs_passkey")
    step.marks.chains[chain_id] = "on"
    return views.chains(step.keep("chains"))


# ---- proposals and results


def _proposal(step: Step, proposal_id: str, state: str) -> Proposal:
    for one in step.story.about.proposals:
        if step.story.id("proposal", one.key) == proposal_id:
            if step.story.proposal(one)[0] != state:
                raise HTTPException(
                    409, "proposal.already_decided" if state == "proposed" else "proposal.not_failed"
                )
            return one
    raise HTTPException(404, "proposal.unknown")


def _decided(step: Step, proposal_id: str, state: str, verdict: str) -> Json:
    step.marks.proposals[proposal_id] = {"status": state, "at": step.now.isoformat()}
    told = step.keep("proposals")
    return {
        "verdict": verdict,
        "outcome": "mcp_call.done" if state == "sent" else None,
        **views.proposals(told),
    }


def ask_proposal(step: Step, proposal_id: str) -> Json:
    """The question before a proposal is sent."""
    one = _proposal(step, proposal_id, "proposed")
    if one.held:
        raise HTTPException(409, "proposal.held")
    says = (
        f"Send this once, exactly as shown: {one.tool}, on {one.server}. In this demo nothing really leaves."
    )
    return step.ask("sample.proposal", {"proposal": proposal_id}, says)


def approve_proposal(step: Step, proposal_id: str, credential: object) -> Json:
    """Send a proposal: on a sample, only its state changes."""
    if _proposal(step, proposal_id, "proposed").held:
        raise HTTPException(409, "proposal.held")
    step.signed("sample.proposal", {"proposal": proposal_id}, credential, "proposal.needs_passkey")
    return _decided(step, proposal_id, "sent", "proposal.sent")


def reject_proposal(step: Step, proposal_id: str) -> Json:
    """Turn a proposal down."""
    _proposal(step, proposal_id, "proposed")
    return _decided(step, proposal_id, "rejected", "proposal.rejected")


def propose_again(step: Step, proposal_id: str) -> Json:
    """Put one that was not sent back before the owner."""
    _proposal(step, proposal_id, "failed")
    return _decided(step, proposal_id, "proposed", "proposal.proposed_again")


def decide(step: Step, result_id: str, decision: str) -> Json:
    """Accept a result, or set it aside. Once."""
    result = next((one for one in step.story.results if one.id == result_id), None)
    if result is None:
        raise HTTPException(404, "chain_result.unknown")
    if result.decision is not None:
        raise HTTPException(409, "chain_result.decided")
    step.marks.results[result_id] = {"decision": decision, "at": step.now.isoformat()}
    return views.results(step.keep("results"))


# ---- lessons


def lesson_words(text: str, now: datetime) -> str:
    """A lesson in a person's own words, or why not."""
    words = " ".join(cleaned(text).split())
    code = lessons.shape_problem(words) or advice.taught_problem(words, "reply", now)
    if code is not None:
        raise HTTPException(422, code)
    return words


def lesson(told: Story, lesson_id: str) -> Lesson:
    """The sample's own lesson with this id, or 404."""
    for one in told.about.lessons:
        if told.id("lesson", one.key) == lesson_id and told.lesson(one)[0] != "deleted":
            return one
    raise HTTPException(404, "lesson.unknown")


def ask_lesson(step: Step, lesson_id: str, text: str | None) -> Json:
    """The question before a lesson in the reviewer's words is accepted."""
    one = lesson(step.story, lesson_id)
    words = one.text if text is None else lesson_words(text, step.now)
    title = step.story.agent[one.role].title
    return step.ask(
        "sample.lesson", {"lesson": lesson_id, "words": words}, f"Teach the {title} agent: “{words}”"
    )


def _move(step: Step, lesson_id: str, state: str, only: Collection[str], text: str | None = None) -> Json:
    """Change a lesson's state. ``only``: the states it may come from."""
    for mark in step.marks.taught:
        if mark["id"] == lesson_id:
            if mark["status"] not in only:
                raise HTTPException(409, "lesson.changed")
            mark["status"] = state
            return _shown(step.keep("taught"), lesson_id)
    one = lesson(step.story, lesson_id)
    was, words, decided = step.story.lesson(one)
    if was not in only:
        raise HTTPException(409, "lesson.changed")
    at = (
        step.now if was == "candidate" or decided is None else decided
    )  # its record counts from the first yes
    step.marks.lessons[lesson_id] = {
        "status": state, "text": text or words, "at": at.isoformat(), "moved": step.now.isoformat(),
    }  # fmt: skip
    return _shown(step.keep("lessons"), lesson_id)


def _shown(told: Story, lesson_id: str) -> Json:
    return next((one for one in views.lessons(told)["lessons"] if one["id"] == lesson_id), {})


def accept_lesson(step: Step, lesson_id: str, text: str | None, credential: object) -> Json:
    """Accept a candidate; the reviewer's words need the owner's yes for exactly them."""
    one = lesson(step.story, lesson_id)
    if step.story.lesson(one)[0] != "candidate":
        raise HTTPException(409, "lesson.changed")
    words = one.text if text is None else lesson_words(text, step.now)
    if one.kind == "chain.review":
        about = {"lesson": lesson_id, "words": words}
        step.signed("sample.lesson", about, credential, "lesson.needs_passkey")
    return _move(step, lesson_id, "active", {"candidate"}, words)


def set_lesson_aside(step: Step, lesson_id: str) -> Json:
    """Turn a candidate down."""
    return _move(step, lesson_id, "set_aside", {"candidate"})


def switch_lesson(step: Step, lesson_id: str, on: bool) -> Json:  # the switch itself
    """Switch an accepted lesson on or off."""
    return _move(step, lesson_id, "active" if on else "off", {"off"} if on else {"active"})


def delete_lesson(step: Step, lesson_id: str) -> Json:
    """Forget a lesson."""
    if any(mark["id"] == lesson_id for mark in step.marks.taught):
        step.marks.taught = [mark for mark in step.marks.taught if mark["id"] != lesson_id]
        step.keep("taught")
    else:
        _move(step, lesson_id, "deleted", {"active", "off"})
    return {"deleted": True}


def teach(step: Step, applies_to: str, text: str) -> Json:
    """A lesson in the owner's own words; it is on at once."""
    role = applies_to.removeprefix("role:")
    if not applies_to.startswith("role:") or role not in step.story.agent:
        raise HTTPException(422, "lesson.unknown_role")
    made = {
        "id": str(uuid4()), "role": role, "text": lesson_words(text, step.now), "at": step.now.isoformat(),
        "status": "active",
    }  # fmt: skip
    step.marks.taught.append(made)
    return _shown(step.keep("taught"), str(made["id"]))


# ---- the bell and the message board


def see(step: Step, task_ids: list[str] | None) -> Json:
    """Mark ended tasks read: these, or all of them."""
    fresh = [task.id for task in step.story.unseen() if task_ids is None or task.id in task_ids]
    if fresh:
        step.marks.seen.extend(fresh)
        step.keep("seen")
    return {"marked": len(fresh)}


def post(step: Step, channel: str, kind: str, body: str, reply_to: str | None) -> Json:
    """The owner's message, in a channel or answering a conversation."""
    words = cleaned(body).strip()
    if not words:
        raise HTTPException(422, "request.invalid")
    if reply_to is not None:
        thread = next((m for m in views.board(step.story) if m["thread_id"] == reply_to), None)
        if thread is None:
            raise HTTPException(404, "board.no_such_message")
        channel = thread["channel"]
    mark = {
        "id": str(uuid4()), "thread": reply_to, "channel": channel, "kind": kind, "body": words,
        "at": step.now.isoformat(),
    }  # fmt: skip
    step.marks.posts.append(mark)
    return {"message": views.posted(step.keep("posts"), mark, channel)}
