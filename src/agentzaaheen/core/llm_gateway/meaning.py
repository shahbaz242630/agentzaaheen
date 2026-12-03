"""Meaning search's model (ADR-037, F12 slice 3): numbers that say what a passage or a question means.

Word search finds a passage only when it shares words with the question, so
"which VPS budget was approved?" missed the line about "USD 20-50/month". A
small embedding model on our own server (EmbeddingGemma 300M, the Gemma
licence we already use; measured 3 Dec 2026 on the Board's test set: 19/25
found against word search's 12/25) turns each passage and each question into
768 numbers; passages whose numbers point the same way as the question's mean
much the same thing, whatever their words.

:class:`Meaning` asks the model through a :class:`Embedder` (``core.net``'s
``ModelClient.embed`` in real use), with the model's own task wording (a
question and a passage are worded differently, as EmbeddingGemma was taught).
It never raises for the model: when the model can't be reached or answers
wrongly it logs why and returns ``None``, and the caller carries on with word
search alone. Every meaning is kept with the model's name, so a different
model later means every passage is read again rather than compared with
numbers from another model.

Must never: send anything but our own documents' passages and the question asked to
the model; reach any model but our own (the client's allowlist decides).
"""

from __future__ import annotations

import math
import time
from collections.abc import Sequence
from typing import Protocol

from agentzaaheen.core.sdk import SourceError, elapsed_ms, get_logger, say

EMBEDDING_GEMMA = "embeddinggemma-300m"  # kept beside every meaning (the database checks its shape)
DIMENSIONS = 768  # EmbeddingGemma's full size; the database column has exactly this many
BATCH = 16  # passages per request: one request stays well under the tunnel's 100-second limit
MAX_TEXT = 2000  # characters of a question sent (passages are at most 700 by how documents are cut)


class Embedder(Protocol):
    """Where meanings come from (``core.net.ModelClient`` in real use)."""

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One list of numbers per text, in order; raises ``SourceError`` when it can't."""
        ...


def question_text(question: str) -> str:
    """How EmbeddingGemma is asked for a question's meaning."""
    return f"task: search result | query: {question[:MAX_TEXT]}"


def passage_text(title: str, body: str) -> str:
    """How EmbeddingGemma is asked for a passage's meaning."""
    return f"title: {title or 'none'} | text: {body}"


class Meaning:
    """Turns questions and passages into meanings with our own server's embedding model."""

    def __init__(
        self, embedder: Embedder, *, name: str = EMBEDDING_GEMMA, dimensions: int = DIMENSIONS
    ) -> None:
        self.name = name
        self._embedder = embedder
        self._dimensions = dimensions
        self._log = get_logger("agentzaaheen.knowledge")

    async def of_question(self, question: str) -> list[float] | None:
        """The question's meaning, or ``None`` (logged) when the model can't give one."""
        found = await self._ask([question_text(question)], "question")
        return None if found is None else found[0]

    async def of_passages(self, pieces: Sequence[tuple[str, str]]) -> list[list[float]] | None:
        """Each (title, body) passage's meaning, in order; ``None`` (logged) if any could not be had."""
        if not pieces:
            return []
        texts = [passage_text(title, body) for title, body in pieces]
        meanings: list[list[float]] = []
        started = time.monotonic()
        for at in range(0, len(texts), BATCH):
            found = await self._ask(texts[at : at + BATCH], "passages")
            if found is None:
                return None
            meanings += found
        say(self._log, "meaning_read", count=len(meanings), duration_ms=elapsed_ms(started))
        return meanings

    async def _ask(self, texts: list[str], kind: str) -> list[list[float]] | None:
        try:
            found = await self._embedder.embed(texts)
        except SourceError as exc:
            say(self._log, "meaning_unavailable", kind=kind, code=exc.code.value)
            return None
        if len(found) != len(texts) or any(not _usable(m, self._dimensions) for m in found):
            say(self._log, "meaning_wrong_shape", kind=kind, count=len(found))
            return None
        return [_unit(m) for m in found]


def _usable(meaning: Sequence[float], dimensions: int) -> bool:
    return len(meaning) == dimensions and all(math.isfinite(n) for n in meaning) and any(meaning)


def _unit(meaning: Sequence[float]) -> list[float]:
    """The same direction at length 1, so the database compares directions only."""
    size = math.sqrt(sum(n * n for n in meaning))
    return [n / size for n in meaning]
