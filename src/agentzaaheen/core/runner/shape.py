"""Checkpoint 3: every model answer must have the role's shape, or it is sent back (ADR-036, F11 slice 2).

An agent never holds the model itself. The runner gives it a
:class:`CheckedModel`, whose only way to ask is :meth:`CheckedModel.answer`
with a :class:`Shape`: code that turns the answer into the role's checked
result, or refuses it with a :class:`ShapeRefusal` (a code for the logs and
a plain sentence for the model). A refused answer is sent back with that
sentence, at most :data:`MAX_RETRIES` more times; then the run ends as
**needs a look** (:class:`NeedsALookError`), never with a blank or a guess.

Each try is one model call and one of the run's steps. What the model wrote
is never logged; only codes and counts. The counts a local model's server
sends with each answer (``core.sdk.used``: tokens in and out, its own name)
are added up on the checked model, so the run's record says them.

A run that needs a look keeps its last refusal's code with the generic one
(:func:`needs_a_look_code`, e.g. ``run.needs_a_look.loop.bad_marker``), so a
task says why its answers were refused, not only that they were.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Protocol, runtime_checkable

from agentzaaheen.core.llm_gateway import ChatModel
from agentzaaheen.core.sdk import ModelUsage, get_logger, say, usage_to

MAX_RETRIES = 2  # after the first answer: three tries in all
NEEDS_A_LOOK = "run.needs_a_look"
MAX_TASK_CODE = 80  # a task's code (``agent_tasks.code``'s limit)
_CODE = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)*$")
_RETRY = (
    "Your answer was refused by the checks: {tell} "
    "Answer again, following the rules and the exact shape you were given. Nothing else."
)


# The answer reached its length limit: said by code, whatever the shape's own check made of the half answer.
CUT_OFF = "answer.cut_off"
_CUT_OFF_TELL = "it was too long, so its end was cut off. Write a much shorter one, and finish it."
_CUT_OFF_KEPT = 400  # characters of a cut-off answer sent back: all of it would fill the model's memory


class ShapeRefusal(Exception):  # noqa: N818  # a refusal, not an error: the run goes on
    """An answer that does not have the role's shape: ``code`` for the logs, ``tell`` for the model.

    ``asked``: the tool it asked for and does not have, in words that are safe to log.
    """

    def __init__(self, code: str, tell: str, *, asked: str = "") -> None:
        super().__init__(code)
        self.code = code if _CODE.fullmatch(code) and len(code) <= 64 else "shape.refused"
        self.tell = tell
        self.asked = asked


class AgentFailedError(Exception):
    """A run that ended for a known reason: its ``code`` is saved on the run (``could_not_run``)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class NeedsALookError(AgentFailedError):
    """Every try was refused: the run needs a person to look. ``last`` is the last refusal's code."""

    def __init__(self, last: str) -> None:
        super().__init__(NEEDS_A_LOOK)
        self.last = last


def needs_a_look_code(code: str | None, last: str | None) -> str | None:
    """A task's code: ``run.needs_a_look`` with its last refusal's code after it, when there is one.

    ``run.needs_a_look.loop.bad_marker`` still starts with the generic code (what a chain retries on);
    any other code, or a last refusal that does not fit, is kept as it is.
    """
    if code != NEEDS_A_LOOK or last is None:
        return code
    specific = f"{NEEDS_A_LOOK}.{last}"
    return specific if _CODE.fullmatch(specific) and len(specific) <= MAX_TASK_CODE else code


def needed_a_look(code: str | None) -> bool:
    """Whether a run's or task's code says its answers kept being refused (with or without the last code)."""
    return code is not None and (code == NEEDS_A_LOOK or code.startswith(f"{NEEDS_A_LOOK}."))


def last_refusal(code: str) -> str | None:
    """The last refusal's code inside a task's code (``loop.bad_marker``), or ``None``."""
    return code.removeprefix(f"{NEEDS_A_LOOK}.") if code.startswith(f"{NEEDS_A_LOOK}.") else None


# The model agent's refusals (``core.runner.tool_loop``) in plain words, for the note of a task that stopped.
REFUSAL_WORDS: Mapping[str, str] = {
    "loop.one_block": "it did not write exactly one tool block or one answer block",
    "loop.unknown_tool": "it asked for a tool it does not have",
    "loop.bad_args": "its tool arguments were not one JSON object",
    "loop.no_calls_left": "it asked for another tool after its last call",
    "loop.bad_title": "its answer had no title line of at most 120 characters",
    "loop.bad_sources": "its sources line held neither links nor 'none'",
    CUT_OFF: "it was too long and its end was cut off",
    "loop.unseen_source": "it cited a link it never read",
    "loop.empty": "its answer had a title but no text",
    "loop.many_sources": "it listed too many links",
    "loop.bad_marker": "its source numbers did not match the links on its sources line",
    "loop.wrong_source": "it gave a price the number of a source that does not show it",
    "loop.no_page_opened": "it answered before opening any page it found",
    "loop.many_findings": "it wrote more findings than one answer may hold",
    "loop.board_customer_side": "its note for the board channel could hold customer words",
}


def refusal_words(code: str) -> str:
    """A refusal's code in plain words; an unknown one is named by its code."""
    return REFUSAL_WORDS.get(code, f"code {code}")


class Shape[T](Protocol):
    """A role's answer shape: the checked result, or a :class:`ShapeRefusal`."""

    def check(self, answer: str) -> T:
        """The answer, checked by code."""
        ...


@runtime_checkable
class JsonShape(Protocol):
    """A shape that is one JSON object: ``schema`` says which, so a server that can is held to it."""

    @property
    def schema(self) -> Mapping[str, object]:
        """The JSON Schema of the answer. The shape's own check is still what decides."""
        ...


@runtime_checkable
class JsonModel(Protocol):
    """A model whose server can be held to a JSON Schema (``core.net.ModelClient``)."""

    async def chat_json(
        self,
        messages: Sequence[Mapping[str, str]],
        schema: Mapping[str, object],
        *,
        max_tokens: int,
        temperature: float,
    ) -> str:
        """The assistant's reply text, in the shape of ``schema``."""
        ...


class CheckedModel:
    """The model as an agent sees it: it can only ask for an answer in a shape."""

    def __init__(self, model: ChatModel, *, role: str, run_id: str) -> None:
        self._model = model
        self._role = role
        self._run_id = run_id
        self._log = get_logger("agentzaaheen.runner")
        self.attempts = 0
        self.last_refusal: str | None = None
        self.tokens_in = 0  # as the model's server said them (a local server; 0 when it says nothing)
        self.tokens_out = 0
        self.model_name: str | None = None  # the name the server answered under, when it said one

    def count(self, usage: ModelUsage) -> None:
        """One answer's counts, as its server said them (``core.sdk.usage_to``)."""
        self.tokens_in += usage.tokens_in
        self.tokens_out += usage.tokens_out
        self.model_name = usage.model or self.model_name

    async def answer[T](
        self, messages: Sequence[Mapping[str, str]], shape: Shape[T], *, max_tokens: int, temperature: float
    ) -> T:
        """The model's answer in ``shape``; refused answers go back with the reason, at most twice."""
        talk = [dict(m) for m in messages]
        for attempt in range(1, MAX_RETRIES + 2):
            self.attempts += 1
            written = self.tokens_out
            with usage_to(self):
                if isinstance(shape, JsonShape) and isinstance(self._model, JsonModel):
                    text = await self._model.chat_json(
                        talk, shape.schema, max_tokens=max_tokens, temperature=temperature
                    )
                else:
                    text = await self._model.chat(talk, max_tokens=max_tokens, temperature=temperature)
            try:
                return shape.check(text)
            except ShapeRefusal as refusal:
                code, tell = refusal.code, refusal.tell
                if self.tokens_out - written >= max_tokens:  # as its server counted
                    code, tell = CUT_OFF, _CUT_OFF_TELL
                    text = f"{text[:_CUT_OFF_KEPT]} (...)"
                self.last_refusal = code
                say(self._log, "agent_answer_refused", role=self._role, run_id=self._run_id,
                    attempt=attempt, code=code)  # fmt: skip
                if refusal.asked:
                    say(self._log, "agent_asked_unknown_tool", role=self._role, run_id=self._run_id,
                        attempt=attempt, tool=refusal.asked)  # fmt: skip
                talk = [*talk, {"role": "assistant", "content": text},
                        {"role": "user", "content": _RETRY.format(tell=tell)}]  # fmt: skip
        say(self._log, "agent_needs_a_look", role=self._role, run_id=self._run_id, attempt=self.attempts,
            code=self.last_refusal or "shape.refused")  # fmt: skip
        raise NeedsALookError(self.last_refusal or "shape.refused")
