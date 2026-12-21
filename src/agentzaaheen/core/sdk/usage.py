"""What a local model's answer said it used: tokens in and out, and its own name (agent quality, 21 Dec).

Claude calls are counted by the model gate (``model_calls``). A local model's
calls were not counted at all: an agent run on it showed 0 tokens and no model.
The model client in ``core.net`` reads the counts an OpenAI-compatible server
sends with its answer (``usage``, and ``model``) and passes them to
:func:`used`; whoever asked for the answer may listen (:func:`usage_to`), as the
runner's checked model does for one run, and adds them up.

The listener lives in a context variable, like the chat's pieces
(:mod:`~agentzaaheen.core.sdk.pieces`): it belongs to the one task asking, never
to another run or request. With nobody listening :func:`used` does nothing. A
server that sends no counts sends nothing here: the run then still says 0.
Only numbers and a model's name pass here, never the prompt or the answer.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol, TypeGuard

MAX_MODEL_NAME = 128  # a run's model name (``ModelInfo.model_id``'s limit)


@dataclass(frozen=True)
class ModelUsage:
    """One answer's counts as its server said them; ``model`` is ``None`` when it did not name itself."""

    tokens_in: int
    tokens_out: int
    model: str | None = None


class UsageListener(Protocol):
    """Who adds up the counts of the answers asked for inside :func:`usage_to`."""

    def count(self, usage: ModelUsage) -> None:
        """One more answer's counts."""
        ...


_LISTENER: ContextVar[UsageListener | None] = ContextVar("agentzaaheen_model_usage", default=None)


@contextmanager
def usage_to(listener: UsageListener) -> Iterator[None]:
    """Send the counts of the answers read inside this block to ``listener``."""
    token = _LISTENER.set(listener)
    try:
        yield
    finally:
        _LISTENER.reset(token)


def used(usage: ModelUsage) -> None:
    """Pass one answer's counts on, if anyone listens."""
    listener = _LISTENER.get()
    if listener is not None:
        listener.count(usage)


def usage_of(payload: object) -> ModelUsage | None:
    """The counts in one answer (or the last piece of a streamed one), or ``None`` when it holds none.

    OpenAI-compatible servers say them as ``usage.prompt_tokens`` and ``usage.completion_tokens``; a
    count that is missing, negative or not a whole number is read as none.
    """
    if not isinstance(payload, dict):
        return None
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None
    tokens_in, tokens_out = usage.get("prompt_tokens"), usage.get("completion_tokens")
    name = payload.get("model")
    model = " ".join(name.split())[:MAX_MODEL_NAME] if isinstance(name, str) else ""
    if _count(tokens_in) and _count(tokens_out):
        return ModelUsage(tokens_in, tokens_out, model or None)
    return None


def _count(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


__all__ = ["MAX_MODEL_NAME", "ModelUsage", "UsageListener", "usage_of", "usage_to", "used"]
