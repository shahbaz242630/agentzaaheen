"""Meaning search's model and blend (ADR-037, F12 slice 3), with a pretend model and plain rows.

The model is asked in EmbeddingGemma's own wording, in batches; its meanings are
made length 1; a model that fails or answers wrongly gives ``None`` (logged),
never an exception. The blend lets meaning lead and a passage both lists find rise.
"""

from __future__ import annotations

import asyncio
import io
import json
import math
from collections.abc import Sequence
from typing import Any

import pytest

from agentzaaheen.core.llm_gateway.meaning import (
    BATCH,
    MAX_TEXT,
    Meaning,
    MeaningModel,
    passage_text,
    question_text,
)
from agentzaaheen.core.net.model import MAX_EMBED_TEXTS
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.store import knowledge
from agentzaaheen.core.store.knowledge import MEANING_WEIGHT, WORD_WEIGHT, blend, varied, vector_text
from tools.dashboard_knowledge import RoundMeanings, _question_meaning
from tools.knowledge_check import utf8_out

GEMMA = MeaningModel("embeddinggemma-300m", 768)  # the default meaning model, at its full size
DIMENSIONS = GEMMA.size
EMBEDDING_GEMMA = GEMMA.label


class Model:
    """A pretend embedding model: answers with ``answer(texts)``, or fails; keeps every request."""

    def __init__(self, answer: Any = None, *, fail: bool = False) -> None:  # any callable
        self.asked: list[list[str]] = []
        self._answer = answer or (lambda texts: [[3.0, 4.0] + [0.0] * (DIMENSIONS - 2) for _ in texts])
        self._fail = fail

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.asked.append(list(texts))
        if self._fail:
            raise SourceError(SourceErrorCode.UNAVAILABLE, "pretend: down")
        result: list[list[float]] = self._answer(texts)
        return result


def events(err: str) -> list[dict[str, Any]]:
    return [json.loads(raw) for raw in err.splitlines() if raw.startswith("{")]


def test_a_question_and_a_passage_are_worded_as_embeddinggemma_was_taught() -> None:
    assert question_text("which budget?") == "task: search result | query: which budget?"
    assert passage_text("Decisions > ADR-035", "One VPS.") == "title: Decisions > ADR-035 | text: One VPS."
    assert passage_text("", "Body.") == "title: none | text: Body."
    assert len(question_text("x" * 5000)) == len("task: search result | query: ") + MAX_TEXT


def test_a_questions_meaning_is_made_length_one() -> None:
    model = Model()
    meaning = asyncio.run(Meaning(model, GEMMA).of_question("which budget?"))
    assert meaning is not None
    assert meaning[:2] == [0.6, 0.8]
    assert math.isclose(sum(n * n for n in meaning), 1.0)
    assert model.asked == [["task: search result | query: which budget?"]]


def test_passages_are_asked_in_batches_and_come_back_in_order(capsys: pytest.CaptureFixture[str]) -> None:
    def answer(texts: Sequence[str]) -> list[list[float]]:
        return [[float(len(t))] + [1.0] * (DIMENSIONS - 1) for t in texts]

    model = Model(answer)
    pieces = [(f"T{i}", "b" * i) for i in range(BATCH + 3)]
    found = asyncio.run(Meaning(model, GEMMA).of_passages(pieces))
    assert found is not None
    assert len(found) == BATCH + 3
    assert [len(batch) for batch in model.asked] == [BATCH, 3]
    assert found[0][0] < found[-1][0]  # longer text, bigger first number: the order held
    read = [e for e in events(capsys.readouterr().err) if e["event"] == "meaning_read"]
    assert read[0]["count"] == BATCH + 3
    assert asyncio.run(Meaning(model, GEMMA).of_passages([])) == []


def test_a_model_that_is_down_gives_none_and_says_so(capsys: pytest.CaptureFixture[str]) -> None:
    model = Model(fail=True)
    assert asyncio.run(Meaning(model, GEMMA).of_question("q")) is None
    assert asyncio.run(Meaning(model, GEMMA).of_passages([("t", "b")] * (BATCH + 1))) is None
    assert len(model.asked) == 2  # the passages stop at the first failed batch
    said = [e for e in events(capsys.readouterr().err) if e["event"] == "meaning_unavailable"]
    assert [(e["kind"], e["code"]) for e in said] == [
        ("question", "source.unavailable"),
        ("passages", "source.unavailable"),
    ]


@pytest.mark.parametrize(
    "answer",
    [
        lambda texts: [],  # nothing back
        lambda texts: [[1.0] * (DIMENSIONS - 1) for _ in texts],  # the wrong size: another model
        lambda texts: [[0.0] * DIMENSIONS for _ in texts],  # no direction at all
        lambda texts: [[math.inf] + [1.0] * (DIMENSIONS - 1) for _ in texts],
    ],
)
def test_an_unusable_answer_gives_none_and_says_so(answer: Any, capsys: pytest.CaptureFixture[str]) -> None:
    assert asyncio.run(Meaning(Model(answer), GEMMA).of_question("q")) is None
    assert [e["event"] for e in events(capsys.readouterr().err)] == ["meaning_wrong_shape"]


def test_the_models_label_with_its_size_is_kept_with_each_meaning() -> None:
    assert Meaning(Model(), GEMMA).name == "embeddinggemma-300m@768"
    assert Meaning(Model(), MeaningModel("other-1", 384)).name == "other-1@384"
    # EmbeddingGemma's shorter sizes are labels of their own: never compared with the full size.
    assert MeaningModel("embeddinggemma-300m", 512).label != GEMMA.label


@pytest.mark.parametrize(
    ("name", "size"),
    [("", 768), ("Upper", 768), ("has space", 768), ("a@b", 768), ("x" * 65, 768), ("ok", 0), ("ok", 2001)],
)
def test_a_meaning_model_needs_a_short_lowercase_name_and_a_size_of_1_to_2000(name: str, size: int) -> None:
    with pytest.raises(ValueError, match="short lowercase name"):
        MeaningModel(name, size)


def test_a_meaning_of_another_size_is_refused_as_the_wrong_shape(capsys: pytest.CaptureFixture[str]) -> None:
    small = Meaning(Model(), MeaningModel("embeddinggemma-300m", 256))  # the host gives 768
    assert asyncio.run(small.of_question("q")) is None
    assert [e["event"] for e in events(capsys.readouterr().err)] == ["meaning_wrong_shape"]


# ---- the blend


def row(source: str, position: int = 0) -> dict[str, Any]:
    return {"source": source, "position": position}


def names(rows: Sequence[dict[str, Any]]) -> list[str]:
    return [f"{r['source']}#{r['position']}" for r in rows]


def test_meaning_leads_the_blend() -> None:
    near = [row("a"), row("b"), row("c")]
    worded = [row("x"), row("y")]
    assert names(blend(near, worded))[:2] == ["a#0", "b#0"]  # meaning's first two before words' first
    assert MEANING_WEIGHT > WORD_WEIGHT


def test_a_passage_both_lists_find_rises() -> None:
    near = [row("a"), row("b"), row("c"), row("d")]
    worded = [row("d"), row("x")]
    assert names(blend(near, worded))[:2] == ["a#0", "d#0"]  # d: fourth by meaning, first by words


def test_a_strong_word_match_comes_before_a_weak_meaning_match() -> None:
    near = [row("a"), row("b"), row("c"), row("d")]
    worded = [row("x")]
    assert names(blend(near, worded)).index("x#0") < names(blend(near, worded)).index("d#0")


def test_equal_scores_keep_meanings_order_and_a_passage_is_kept_once() -> None:
    assert names(blend([row("a", 1), row("a", 2)], [])) == ["a#1", "a#2"]
    assert names(blend([row("a")], [row("a")])) == ["a#0"]
    assert blend([], []) == []


@pytest.mark.parametrize(
    ("each", "expected"),
    [
        (1, ["a#1", "b#0", "c#0", "a#2", "a#3", "a#4"]),
        (2, ["a#1", "a#2", "b#0", "c#0", "a#3", "a#4"]),
    ],
)
def test_other_documents_get_a_turn_before_one_document_holds_more_passages(
    monkeypatch: pytest.MonkeyPatch, each: int, expected: list[str]
) -> None:
    monkeypatch.setattr(knowledge, "PER_DOCUMENT", each)
    ranked = [row("a", 1), row("a", 2), row("a", 3), row("b"), row("a", 4), row("c")]
    assert names(varied(ranked)) == expected  # nothing lost, nothing added, order kept within each part


def test_a_document_still_fills_the_rest_when_no_other_matched() -> None:
    ranked = [row("a", 1), row("a", 2), row("a", 3)]
    assert names(varied(ranked)) == ["a#1", "a#2", "a#3"]
    assert varied([]) == []


def test_a_meaning_is_written_in_pgvectors_text_form_and_never_holds_odd_numbers() -> None:
    assert vector_text([0.5, -1, 2.0]) == "[0.5,-1.0,2.0]"
    for odd in ([], [math.nan], [math.inf, 1.0]):
        with pytest.raises(ValueError, match="finite"):
            vector_text(odd)


# ---- one round of a job, and a chat question


def test_a_round_stops_asking_after_the_first_failure() -> None:
    model = Model(fail=True)
    round_ = RoundMeanings(Meaning(model, GEMMA))
    assert round_.by == EMBEDDING_GEMMA
    assert asyncio.run(round_.of([("t", "b")])) is None
    assert round_.down
    assert asyncio.run(round_.of([("t", "b")])) is None
    assert len(model.asked) == 1


def test_a_round_counts_the_passages_given_a_meaning() -> None:
    round_ = RoundMeanings(Meaning(Model(), GEMMA))
    asyncio.run(round_.of([("t", "b"), ("u", "c")]))
    asyncio.run(round_.of([("v", "d")]))
    assert round_.meant == 3
    assert not round_.down


def test_without_a_model_a_round_asks_nothing() -> None:
    round_ = RoundMeanings(None)
    assert round_.by is None
    assert round_.down
    assert asyncio.run(round_.of([("t", "b")])) is None


def test_a_chat_questions_meaning_comes_with_its_model_or_not_at_all() -> None:
    meaning, by = asyncio.run(_question_meaning(Meaning(Model(), GEMMA), "q"))
    assert by == EMBEDDING_GEMMA
    assert meaning is not None
    assert asyncio.run(_question_meaning(Meaning(Model(fail=True), GEMMA), "q")) == (None, None)
    assert asyncio.run(_question_meaning(None, "q")) == (None, None)


def test_a_chat_question_waits_only_a_few_seconds_for_its_meaning(capsys: pytest.CaptureFixture[str]) -> None:
    class Stuck:
        async def embed(self, texts: Sequence[str]) -> list[list[float]]:
            await asyncio.sleep(10)
            return []

    assert asyncio.run(_question_meaning(Meaning(Stuck(), GEMMA), "q", wait_s=0.05)) == (None, None)
    said = [e for e in events(capsys.readouterr().err) if e["event"] == "meaning_unavailable"]
    assert [(e["kind"], e["code"]) for e in said] == [("question", "net.timeout")]


def test_one_batch_of_passages_fits_in_one_request_the_client_allows() -> None:
    assert 1 <= BATCH <= MAX_EMBED_TEXTS


def test_the_test_sets_output_can_write_any_title() -> None:
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252")
    utf8_out(stream)
    stream.write("MASTER HANDOFF: Agent Zaaheen (يقظان)\n")
    stream.flush()
    assert "يقظان" in raw.getvalue().decode("utf-8")
    utf8_out(object())  # anything else is left alone
