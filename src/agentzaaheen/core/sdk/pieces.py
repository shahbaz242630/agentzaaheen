"""An answer's pieces as the model writes them, for the chat that shows them word by word (streamed chat).

The dashboard chat waits for a model that may take a minute on a CPU. To show
the answer as it is written, the door that asks for it sets a listener here
(:func:`pieces_to`) for that one question; the model clients in ``core.net``
pass each piece of text they read to :func:`heard`, and the chat says when a
new model reply starts (:func:`restarted`, e.g. after a tool was used), so the
page can clear what the earlier reply showed.

The listener lives in a context variable: it belongs to the one task answering
that one question, never to another request, an agent run or a tool. With no
listener every call here does nothing, so the clients work as before.

Nothing here logs, keeps or judges the text: the whole answer is still checked
and kept by the chat as before, and the page is given that checked answer at
the end, replacing what was streamed.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol


class PieceListener(Protocol):
    """Who hears the pieces of one answer (the chat's stream, ``core.api.chat_stream``)."""

    def piece(self, text: str) -> None:
        """One more piece of the model's reply, as it was read."""
        ...

    def restart(self) -> None:
        """A new model reply starts: what the earlier one showed is not the answer."""
        ...


_LISTENER: ContextVar[PieceListener | None] = ContextVar("agentzaaheen_answer_pieces", default=None)


@contextmanager
def pieces_to(listener: PieceListener | None) -> Iterator[None]:
    """Send the pieces read inside this block to ``listener`` (``None``: nobody, e.g. while a tool runs)."""
    token = _LISTENER.set(listener)
    try:
        yield
    finally:
        _LISTENER.reset(token)


def listening() -> bool:
    """Whether someone hears the pieces now (a client may then ask its model for a stream)."""
    return _LISTENER.get() is not None


def heard(text: str) -> None:
    """Pass one piece of a model's reply on, if anyone listens; empty pieces are dropped."""
    listener = _LISTENER.get()
    if listener is not None and text:
        listener.piece(text)


def restarted() -> None:
    """Say a new model reply starts, if anyone listens."""
    listener = _LISTENER.get()
    if listener is not None:
        listener.restart()
