"""Re-reading documents for meaning when the meaning model changes (ADR-046 slice 5), without a database.

The meaning label (model and size) each host gives; a round reads at most its share again, a whole
document at a time, and swaps it in only as read; progress says "N of M"; a round stops at the first
problem and says why; documents go only to a host that may have them; the reading jobs' rounds ask
that too. The swap itself, on a real database, is in ``tests/integration/test_embedding_size.py``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from agentzaaheen.core.llm_gateway.meaning import Meaning, MeaningModel
from agentzaaheen.core.policy.model_routes import (
    IMPORTED_MEANING,
    ModelHost,
    data_allowed,
    meaning_model,
)
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.store import Kept, StoreError, StoreErrorCode, Tally
from tools import dashboard_reembed
from tools.dashboard_knowledge import RoundMeanings
from tools.dashboard_reembed import Reembed

NEW = MeaningModel("embed-b.0123abcd", 4)
OLD = "embeddinggemma-300m@768"
NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
HOST_ID = UUID("0123abcd-0000-4000-8000-000000000001")


def events(err: str) -> list[dict[str, Any]]:
    return [json.loads(raw) for raw in err.splitlines() if raw.startswith("{")]


def host(**given: Any) -> ModelHost:  # any ModelHost field
    fields: dict[str, Any] = {
        "label": "embed-b",
        "kind": "openai_compatible",
        "base_url": "https://embed.example.test",
        "upstream_model": "some-embedder",
        "trust": "private",
        "uses": frozenset({"embed"}),
        "host_id": HOST_ID,
        "embed_dims": 4,
    }
    return ModelHost(**{**fields, **given})


# ---- which label a host's meanings carry


def test_a_tested_host_is_named_by_its_label_and_id_with_its_tested_size() -> None:
    found = meaning_model(host())
    assert found == MeaningModel("embed-b.0123abcd", 4)
    assert found is not None
    assert found.label == "embed-b.0123abcd@4"


def test_a_new_host_behind_an_old_label_never_passes_for_the_old_one() -> None:
    again = host(host_id=UUID("99999999-0000-4000-8000-000000000001"))
    assert meaning_model(again) != meaning_model(host())


def test_the_same_host_at_another_size_is_another_label() -> None:
    small, full = meaning_model(host(embed_dims=256)), meaning_model(host(embed_dims=768))
    assert small is not None
    assert full is not None
    assert small.label != full.label


def test_a_host_never_tested_gives_no_meanings() -> None:
    assert meaning_model(host(embed_dims=None)) is None
    assert meaning_model(host(host_id=None)) is None
    assert meaning_model(None) is None


def test_the_imported_host_keeps_embeddinggemmas_name_so_nothing_is_read_again() -> None:
    imported = meaning_model(host(imported=True, embed_dims=None, host_id=None))
    assert imported == MeaningModel(IMPORTED_MEANING, 768)
    assert imported is not None
    assert imported.label == OLD  # what migration 0050 gives every meaning kept before
    tested = meaning_model(host(imported=True, embed_dims=512))
    assert tested is not None
    assert tested.label == "embeddinggemma-300m@512"  # its shorter size is its own label


def test_a_long_host_label_still_makes_a_label_the_database_accepts() -> None:
    found = meaning_model(host(label="a" * 64))
    assert found is not None
    assert len(found.name) <= 64


def test_documents_need_a_private_host_with_a_fresh_passed_test() -> None:
    fresh = host(verdict="model_host.passed", tested_at=NOW)
    assert data_allowed(fresh, "documents", now=NOW)
    assert not data_allowed(
        host(trust="cloud", verdict="model_host.passed", tested_at=NOW), "documents", now=NOW
    )
    assert not data_allowed(host(), "documents", now=NOW)  # never tested
    assert not data_allowed(None, "documents", now=NOW)


# ---- the job, against pretend rows and a pretend model


class Model:
    """A pretend meaning model giving ``NEW.size`` numbers per text; can fail; counts requests."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.asked: list[list[str]] = []

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.asked.append(list(texts))
        if self.fail:
            raise SourceError(SourceErrorCode.UNAVAILABLE, "pretend: the model is down")
        return [[1.0, 2.0, 3.0, 4.0] for _ in texts]


class Shelf:
    """Pretend passages: per document, its blob, passages and label; ``remean`` swaps as the store does."""

    def __init__(self, docs: dict[str, tuple[int, str | None]], *, change: set[str] | None = None) -> None:
        # source -> (how many passages, label of their meanings or None)
        self.docs: dict[str, tuple[int, str | None]] = dict(docs)
        self.change = change or set()  # documents read again by their own job meanwhile
        self.swapped: list[tuple[str, int, str]] = []
        self.fail_tally = False

    async def tally(self, meant_by: str) -> Tally:
        if self.fail_tally:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "pretend: the database is down")
        total = sum(pieces for pieces, _ in self.docs.values())
        meant = sum(pieces for pieces, label in self.docs.values() if label == meant_by)
        return Tally(meant=meant, total=total)

    async def unmeant(self, meant_by: str) -> set[str]:
        return {source for source, (_, label) in self.docs.items() if label != meant_by}

    async def passages(self, source: str) -> Kept | None:
        pieces, _ = self.docs[source]
        return Kept(source, "a" * 40, tuple((f"t{i}", f"body {i}") for i in range(pieces)))

    async def remean(self, kept: Kept, meanings: Sequence[Sequence[float]], meant_by: str) -> bool:
        assert len(meanings) == len(kept.pieces)
        if kept.source in self.change:
            return False
        self.docs[kept.source] = (len(kept.pieces), meant_by)
        self.swapped.append((kept.source, len(meanings), meant_by))
        return True


def job(shelves: list[Shelf], model: Model, **given: Any) -> Reembed:  # Reembed's options
    async def now() -> list[Shelf]:
        return shelves

    return Reembed(Meaning(model, NEW), now, **given)  # type: ignore[arg-type]  # pretend shelves


def test_a_round_reads_again_at_most_its_share_a_whole_document_at_a_time(
    capsys: pytest.CaptureFixture[str],
) -> None:
    board = Shelf({"a.md": (3, OLD), "b.md": (3, OLD), "c.md": (3, None)})
    project = Shelf({"d.md": (2, OLD)})
    reembed = job([board, project], Model(), per_round=5, every_s=7.0)
    assert asyncio.run(reembed.round()) == 7.0
    assert board.swapped == [("a.md", 3, NEW.label), ("b.md", 3, NEW.label)]  # 6: the second one is whole
    assert reembed.progress() == (6, 11)
    lines = events(capsys.readouterr().err)
    assert [e["event"] for e in lines if e["event"].startswith("reembed")] == [
        "reembed_started",
        "reembed_progress",
    ]
    started = next(e for e in lines if e["event"] == "reembed_started")
    assert (started["count"], started["entries"]) == (11, 11)
    assert "Started re-reading documents for meaning: 11 of 11 passages" in started["what"]


def test_rounds_carry_on_until_every_passage_has_the_new_label_then_say_so(
    capsys: pytest.CaptureFixture[str],
) -> None:
    board = Shelf({"a.md": (3, OLD), "b.md": (3, None)})
    project = Shelf({"d.md": (2, "other@4")})
    reembed = job([board, project], Model(), per_round=3)
    waits = [asyncio.run(reembed.round()) for _ in range(4)]
    assert waits[:2] == [dashboard_reembed.EVERY_S] * 2
    assert waits[2:] == [dashboard_reembed.IDLE_S] * 2
    assert reembed.progress() is None
    assert {label for _, label in board.docs.values()} | {label for _, label in project.docs.values()} == {
        NEW.label
    }
    said = [e["event"] for e in events(capsys.readouterr().err) if e["event"].startswith("reembed")]
    assert said == [
        "reembed_started",
        "reembed_progress",
        "reembed_progress",
        "reembed_progress",
        "reembed_finished",
    ]


def test_nothing_to_read_again_asks_the_model_nothing() -> None:
    model = Model()
    reembed = job([Shelf({"a.md": (2, NEW.label)}), Shelf({})], model)
    assert asyncio.run(reembed.round()) == dashboard_reembed.IDLE_S
    assert model.asked == []
    assert reembed.progress() is None


def test_after_a_restart_the_job_carries_on_from_the_rows_themselves() -> None:
    board = Shelf({"a.md": (2, NEW.label), "b.md": (2, OLD)})  # half done before the restart
    reembed = job([board], Model())
    asyncio.run(reembed.round())
    assert board.swapped == [("b.md", 2, NEW.label)]  # only what was left


def test_a_model_that_fails_stops_the_round_and_says_why(capsys: pytest.CaptureFixture[str]) -> None:
    board = Shelf({"a.md": (2, OLD), "b.md": (2, OLD)})
    model = Model(fail=True)
    reembed = job([board], model)
    assert asyncio.run(reembed.round()) == dashboard_reembed.RETRY_S
    assert len(model.asked) == 1  # stopped at the first failure, not once per document
    assert board.swapped == []
    stopped = [e for e in events(capsys.readouterr().err) if e["event"] == "reembed_stopped"]
    assert len(stopped) == 1
    assert stopped[0]["what"] == (
        "Stopped re-reading documents for meaning (0 of 4 done): "
        "the meaning host did not give usable meanings."
    )
    assert stopped[0]["level"] == "warning"
    assert reembed.progress() == (0, 4)  # the page still says how far it is


def test_a_database_that_cannot_be_read_stops_the_round(capsys: pytest.CaptureFixture[str]) -> None:
    board = Shelf({"a.md": (2, OLD)})
    board.fail_tally = True
    assert asyncio.run(job([board], Model()).round()) == dashboard_reembed.RETRY_S
    stopped = [e for e in events(capsys.readouterr().err) if e["event"] == "reembed_stopped"]
    assert stopped[0]["reason"] == "the database could not be read or written"


def test_documents_go_only_to_a_host_that_may_have_them_now(capsys: pytest.CaptureFixture[str]) -> None:
    board = Shelf({"a.md": (2, OLD)})
    model = Model()

    async def closed() -> bool:
        return False

    assert asyncio.run(job([board], model, allowed=closed).round()) == dashboard_reembed.RETRY_S
    assert model.asked == []
    assert "meaning_documents_closed" in [e["event"] for e in events(capsys.readouterr().err)]


def test_a_document_changed_meanwhile_is_left_to_its_own_job() -> None:
    board = Shelf({"a.md": (2, OLD), "b.md": (2, OLD)}, change={"a.md"})
    reembed = job([board], Model())
    asyncio.run(reembed.round())
    assert board.swapped == [("b.md", 2, NEW.label)]
    assert reembed.progress() == (2, 4)


def test_a_round_where_every_document_changed_waits_long_before_looking_again() -> None:
    board = Shelf({"a.md": (2, OLD)}, change={"a.md"})
    assert asyncio.run(job([board], Model()).round()) == dashboard_reembed.IDLE_S


def test_the_job_starts_and_stops_with_the_dashboard() -> None:
    async def body() -> None:
        reembed = job([Shelf({})], Model(), first_after_s=3600.0)
        await reembed.start()
        await reembed.close()

    asyncio.run(body())


# ---- the reading jobs' rounds ask the same gate


def test_a_reading_round_sends_documents_only_while_the_host_may_have_them(
    capsys: pytest.CaptureFixture[str],
) -> None:
    asked: list[int] = []

    async def closed() -> bool:
        asked.append(1)
        return False

    model = Model()
    round_ = RoundMeanings(Meaning(model, NEW), closed)
    assert asyncio.run(round_.of([("t", "b")])) is None
    assert asyncio.run(round_.of([("t", "b")])) is None
    assert round_.down
    assert model.asked == []
    assert asked == [1]  # asked once a round
    assert "meaning_documents_closed" in [e["event"] for e in events(capsys.readouterr().err)]


def test_an_open_gate_is_asked_once_and_the_round_goes_on() -> None:
    asked: list[int] = []

    async def open_() -> bool:
        asked.append(1)
        return True

    round_ = RoundMeanings(Meaning(Model(), NEW), open_)
    asyncio.run(round_.of([("t", "b")]))
    asyncio.run(round_.of([("u", "c")]))
    assert round_.meant == 2
    assert asked == [1]
