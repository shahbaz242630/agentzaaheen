"""The Board reviewer's one Claude call, through the model gate (ADR-049 slice d, ADR-048 step 7).

:class:`GatedReviewModel` asks Claude, on the tenant's own key, for the review
of one chain run's result. Before **every** call the
:class:`~agentzaaheen.core.llm_gateway.route.ModelGate` is asked about the
whole prompt, exactly as the chat's cloud calls are:

- something that looks like a secret refuses it (``review.secret``);
- one of our customers' names, an email address, a card or a phone number,
  any part tagged customer data, or having no customer-name list at all,
  refuses it (``review.customer_data``; nothing is trimmed, ADR-SEC-001);
- the call's worst case must fit under the Board review's monthly cap and the
  total (``review.no_budget``).

A cleared call goes through the one door to Claude (``core.net.ClaudeClient``),
opened for this one call with the key opened for this one call; what it cost
is recorded from the API's own counts under :attr:`Use.BOARD_REVIEW`. A call
that cannot reach Claude is ``review.unreachable``. A refusal is a
:class:`ReviewRefused` with its code; it is never answered by another model.
Nothing here logs the prompt, the answer or the key.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field

from agentzaaheen.core.llm_gateway.ask import ClaudeDoor
from agentzaaheen.core.llm_gateway.cloud_check import PromptPart
from agentzaaheen.core.llm_gateway.model_map import MODELS, ModelEntry, Usage
from agentzaaheen.core.llm_gateway.route import ModelGate, Refusal
from agentzaaheen.core.llm_gateway.spend import Use
from agentzaaheen.core.sdk import DataClass, ModelLevel, SourceError, get_logger, say

REVIEW_JOB = "board-review"  # the model job: the name its calls go by in the gate's lines
REVIEW_LEVEL = ModelLevel.SONNET  # the reviewer may use a level-3 model, never Opus
REVIEWER = MODELS[ModelLevel.SONNET]  # Claude Sonnet, pinned, with its price
REVIEW_EFFORT = "low"  # a short, fixed-shape answer: little thinking
# The output cap of a review. The model thinks before it answers, and what it thinks counts here too: with 800
# (31 Dec 2026) a long think could leave too little room and cut the answer off in the middle of its JSON. The
# answer itself is some 400 tokens at most; only what is written is paid for.
MAX_REVIEW_TOKENS = 2_500
MAX_FIX_TOKENS = 5_000  # the Board's own version of a result: at most what one review may read, written again


class ReviewSkip:
    """Why a review did not happen. Safe to log, store, audit and show (each in the error catalogue)."""

    NO_MODEL = "review.no_model"  # no Claude key saved, or no reviewer rules
    NO_BUDGET = "review.no_budget"  # the Board review's monthly cap, or the total, is reached
    CUSTOMER_DATA = "review.customer_data"  # customer data never goes to a cloud model
    SECRET = "review.secret"  # noqa: S105  # nosec B105  # a reason code, not a password
    UNREACHABLE = "review.unreachable"  # Claude could not be reached (network, key, or Claude itself)
    BAD_ANSWER = "review.bad_answer"  # the answer was not the fixed shape, twice (or Claude declined)


SKIP_CODES = frozenset(
    {
        ReviewSkip.NO_MODEL,
        ReviewSkip.NO_BUDGET,
        ReviewSkip.CUSTOMER_DATA,
        ReviewSkip.SECRET,
        ReviewSkip.UNREACHABLE,
        ReviewSkip.BAD_ANSWER,
    }
)

# The gate's refusals, as the reviewer says them.
_FROM_GATE: dict[Refusal, str] = {
    Refusal.CUSTOMER_DATA: ReviewSkip.CUSTOMER_DATA,
    Refusal.SECRET: ReviewSkip.SECRET,
    Refusal.USE_CAP: ReviewSkip.NO_BUDGET,
    Refusal.TOTAL_STOP: ReviewSkip.NO_BUDGET,
}


class ReviewRefused(Exception):  # noqa: N818  # it says why, like the gate's refusals
    """The review was not asked or not answered; ``code`` says why (a ``review.*`` code)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ReviewReply:
    """Claude's answer to one review call, which model gave it and what it cost (micro-USD)."""

    text: str = field(repr=False)
    model: str
    cost_micro: int
    declined: bool = False  # Claude's own safety check stopped the answer
    cut_off: bool = False  # it reached the output cap, so the text may stop in the middle


DoorOpener = Callable[[], AbstractAsyncContextManager[ClaudeDoor]]
GateSource = Callable[[], Awaitable[ModelGate]]


class GatedReviewModel:
    """The Board reviewer's Claude: each call cleared by the gate, sent through its door, its cost kept."""

    def __init__(self, gate: GateSource, door: DoorOpener, entry: ModelEntry = REVIEWER) -> None:
        self._gate = gate
        self._door = door
        self._entry = entry
        self._log = get_logger("agentzaaheen.board_review", model=entry.model_id)

    async def ask(self, system: str, parts: Sequence[PromptPart]) -> ReviewReply:
        """Claude's answer to ``parts`` (joined, as one user turn) under ``system``, or ``ReviewRefused``."""
        return await self._sent(system, parts, MAX_REVIEW_TOKENS)

    async def write(self, system: str, parts: Sequence[PromptPart]) -> ReviewReply:
        """The Board's own version of a result: the same gate, model and monthly cap, a longer answer."""
        return await self._sent(system, parts, MAX_FIX_TOKENS)

    async def _sent(self, system: str, parts: Sequence[PromptPart], max_tokens: int) -> ReviewReply:
        gate = await self._gate()
        cleared = await gate.clear_hosted(
            role=REVIEW_JOB,
            role_level=REVIEW_LEVEL,
            model=self._entry,
            parts=[PromptPart(system, DataClass.INTERNAL), *parts],  # our own rules, then what is reviewed
            max_output_tokens=max_tokens,
            use=Use.BOARD_REVIEW,
        )
        if cleared.refusal is not None or cleared.model is None:
            # A refusal of the level, the price or the use (none for a pinned Claude) says no model, too.
            code = _FROM_GATE.get(cleared.refusal or Refusal.NO_MODEL, ReviewSkip.NO_MODEL)
            say(self._log, "board_review_refused", model=self._entry.model_id, code=code)
            raise ReviewRefused(code)
        try:
            async with self._door() as door:
                reply = await door.message(
                    model=cleared.model.model_id,
                    system=[system],
                    messages=[{"role": "user", "content": "\n\n".join(p.text for p in parts)}],
                    max_tokens=max_tokens,
                    effort=REVIEW_EFFORT,
                )
        except SourceError as exc:  # NetError too: the key refused, a timeout, Claude down
            say(self._log, "board_review_unreachable", model=self._entry.model_id, code=exc.reason_code)
            raise ReviewRefused(ReviewSkip.UNREACHABLE) from None
        usage = Usage(
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            cache_read_tokens=reply.cache_read_tokens,
            cache_write_5m_tokens=reply.cache_write_5m_tokens,
            cache_write_1h_tokens=reply.cache_write_1h_tokens,
        )
        cost = await gate.record(Use.BOARD_REVIEW, cleared.model, usage, len(reply.text))
        return ReviewReply(
            reply.text,
            cleared.model.model_id,
            cost,
            declined=reply.stop_reason == "refusal",
            cut_off=reply.stop_reason == "max_tokens",
        )


__all__ = [
    "MAX_FIX_TOKENS",
    "MAX_REVIEW_TOKENS",
    "REVIEWER",
    "REVIEW_JOB",
    "SKIP_CODES",
    "GatedReviewModel",
    "ReviewRefused",
    "ReviewReply",
    "ReviewSkip",
]
