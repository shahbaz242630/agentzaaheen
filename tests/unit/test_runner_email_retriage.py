"""Re-triage (0056): another look by the private model, only upwards, bounded, alerting only fresh mail.

A stand-in store, model and phone: no database, no network. The store's real version is held by
``tests/integration/test_email_retriage.py``. Every address is made up (example.com).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Coroutine, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agentzaaheen.core.runner.email_retriage import ALERT_WITHIN, PER_ROUND, RetriageJob
from agentzaaheen.core.runner.email_triage import (
    ALERT_TITLE,
    DATA_CLOSED,
    LEFTOVER_S,
    ModelFailure,
    TriageJob,
)
from agentzaaheen.core.sdk.email_triage import (
    CLASSES,
    MailClass,
    ModelOutcome,
    ModelVerdict,
    Triage,
    TriageSettings,
    never_lower,
)
from agentzaaheen.core.store import ConnectionRow
from agentzaaheen.core.store.email_triage import AskedEmail
from tests.unit.test_runner_email_triage import NOW, TIMEOUT, _Model, _Phone, _Store, row, verdict, waiting


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def asked(
    mail_class: str = "L3",
    *,
    body: str = "Hello, when will my order arrive? Thank you.",
    age: timedelta = timedelta(hours=2),
    category: str = "other",
    rule_ids: tuple[str, ...] = (),
) -> AskedEmail:
    return AskedEmail(waiting(body), NOW - age, mail_class, category, rule_ids)


@dataclass
class _Again:
    items: list[AskedEmail] = field(default_factory=list)
    gone: set[UUID] = field(default_factory=set)  # looked at meanwhile: the save finds no mark
    saved: list[tuple[UUID, Triage | None]] = field(default_factory=list)
    limits: list[int] = field(default_factory=list)
    lists: TriageSettings = field(default_factory=TriageSettings)

    async def asked(self, row: ConnectionRow, limit: int) -> Sequence[AskedEmail]:
        self.limits.append(limit)
        return self.items[:limit]

    async def own_addresses(self, row: ConnectionRow) -> frozenset[str]:
        return frozenset({"support@example.com"})

    async def settings(self, row: ConnectionRow) -> TriageSettings:
        return self.lists

    async def workspace_name(self, row: ConnectionRow) -> str:
        return "Shop"

    async def save_retriage(
        self, row: ConnectionRow, item: AskedEmail, triage: Triage | None, at: datetime
    ) -> bool:
        if item.email.id in self.gone:
            return False
        self.saved.append((item.email.id, triage))
        return True


def again(store: _Again, model: _Model | None = None, phone: _Phone | None = None, **kw: Any) -> RetriageJob:
    return RetriageJob(store, model, phone, clock=lambda: NOW, **kw)


def said(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().err.splitlines()]


# ---- another look ---------------------------------------------------------------------------------------


def test_with_no_private_model_nothing_is_asked_and_the_marks_wait() -> None:
    store = _Again([asked()])
    assert run(again(store).round(row(), "shop", budget_s=100.0)) == 0
    assert (store.limits, store.saved) == ([], [])


def test_nothing_marked_asks_the_model_nothing() -> None:
    model = _Model(verdict())
    assert run(again(_Again(), model).round(row(), "shop", budget_s=100.0)) == 0
    assert model.seen == []


def test_the_model_raises_a_class_and_a_fresh_severe_email_alerts_the_phone(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fresh = asked("L3")
    store, phone = _Again([fresh]), _Phone()
    assert run(again(store, _Model(verdict("L4", "legal")), phone).round(row(), "shop", budget_s=100.0)) == 1
    [(ref, kept)] = store.saved
    assert ref == fresh.email.id
    assert kept is not None
    assert (kept.mail_class, kept.category, kept.outcome, kept.model) == (
        MailClass.L4, "legal", ModelOutcome.ANSWERED, "local-gemma",
    )  # fmt: skip
    assert phone.sent == [(ALERT_TITLE, "Severe email waiting in Shop: legal")]
    lines = said(capsys)
    [summary] = [line for line in lines if line["event"] == "email_retriaged"]
    assert (summary["count"], summary["entries"], summary["failing"], summary["skipped"]) == (1, 1, 0, 0)
    assert "My order" not in json.dumps(lines)


def test_an_old_email_newly_severe_is_shown_not_alerted(capsys: pytest.CaptureFixture[str]) -> None:
    store, phone = _Again([asked("L3", age=ALERT_WITHIN + timedelta(minutes=1))]), _Phone()
    run(again(store, _Model(verdict("L4", "legal")), phone).round(row(), "shop", budget_s=100.0))
    assert store.saved[0][1] is not None
    assert store.saved[0][1].mail_class is MailClass.L4
    assert phone.sent == []
    [old] = [line for line in said(capsys) if line["event"] == "email_retriage_severe_old"]
    assert old["level"] == "warning"
    assert old["next"]


def test_an_email_already_severe_is_never_alerted_again() -> None:
    store, phone = _Again([asked("L4", category="money", rule_ids=("severe.money",))]), _Phone()
    run(again(store, _Model(verdict("L4", "legal")), phone).round(row(), "shop", budget_s=100.0))
    [(_, kept)] = store.saved
    assert kept is not None
    assert (kept.mail_class, kept.category, kept.rule_ids) == (MailClass.L4, "money", ("severe.money",))
    assert phone.sent == []


def test_a_lower_answer_keeps_the_class_but_records_that_the_model_read_it() -> None:
    store = _Again([asked("L3", rule_ids=())])
    run(again(store, _Model(verdict("L1", "thanks"))).round(row(), "shop", budget_s=100.0))
    [(_, kept)] = store.saved
    assert kept is not None
    assert (kept.mail_class, kept.category, kept.outcome, kept.confidence) == (
        MailClass.L3, "other", ModelOutcome.ANSWERED, 0.9,
    )  # fmt: skip


def test_rules_of_today_count_too_and_a_rules_only_l0_can_be_raised() -> None:
    store = _Again([asked("L0", category="loop", rule_ids=("loop.list_id",))])
    store.lists = TriageSettings(vip_senders=frozenset({"customer@example.com"}))
    run(again(store, _Model(verdict("L2", "how_to"))).round(row(), "shop", budget_s=100.0))
    [(_, kept)] = store.saved
    assert kept is not None
    assert kept.mail_class is MailClass.L3  # the VIP rule of today raises it
    assert "high.vip" in kept.rule_ids


def test_an_unsure_model_is_fail_closed_to_at_least_l3() -> None:
    store = _Again([asked("L0", category="loop", rule_ids=("loop.list_id",))])
    run(again(store, _Model(verdict("L1", "thanks", confidence=0.2))).round(row(), "shop", budget_s=100.0))
    [(_, kept)] = store.saved
    assert kept is not None
    assert (kept.mail_class, kept.outcome) == (MailClass.L3, ModelOutcome.LOW_CONFIDENCE)


def test_a_failed_look_changes_nothing_but_the_mark(capsys: pytest.CaptureFixture[str]) -> None:
    store = _Again([asked(), asked()])
    store.gone = {store.items[1].email.id}  # the second was looked at meanwhile
    assert run(again(store, _Model(TIMEOUT)).round(row(), "shop", budget_s=100.0)) == 1
    assert store.saved == [(store.items[0].email.id, None)]
    lines = said(capsys)
    failed = [line for line in lines if line["event"] == "email_retriage_failed"]
    assert [(line["kind"], line["code"]) for line in failed] == [("timeout", "net.timeout")] * 2
    [summary] = [line for line in lines if line["event"] == "email_retriaged"]
    assert (summary["count"], summary["failing"]) == (1, 1)


def test_a_look_taken_meanwhile_is_not_counted_nor_alerted() -> None:
    item = asked("L3")
    store, phone = _Again([item], gone={item.email.id}), _Phone()
    assert run(again(store, _Model(verdict("L4", "legal")), phone).round(row(), "shop", budget_s=100.0)) == 0
    assert phone.sent == []


def test_a_model_closed_to_customer_data_leaves_every_mark_for_later(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _Again([asked(), asked(), asked()])
    model = _Model(verdict("L4", "legal"), then=[verdict("L3", "other"), ModelFailure("closed", DATA_CLOSED)])
    assert run(again(store, model).round(row(), "shop", budget_s=100.0)) == 1
    assert len(store.saved) == 1  # the first was looked at; the model then closed: the rest wait
    lines = said(capsys)
    [closed] = [line for line in lines if line["event"] == "email_retriage_closed"]
    assert closed["count"] == 2
    [summary] = [line for line in lines if line["event"] == "email_retriaged"]
    assert summary["skipped"] == 2


def test_each_round_is_bounded_by_count_and_by_time() -> None:
    store = _Again([asked() for _ in range(PER_ROUND + 3)])
    model = _Model(verdict(), took=10.0)
    job = again(store, model, monotonic=lambda: model.now[0])
    assert run(job.round(row(), "shop", budget_s=25.0)) == 3  # 0 s, 10 s, 20 s: then the time is up
    assert store.limits == [PER_ROUND]
    assert len(model.seen) == 3


# ---- only the time new mail did not need ----------------------------------------------------------------


@dataclass
class _Leftover:
    budgets: list[float] = field(default_factory=list)

    async def round(self, row: ConnectionRow, project: str, *, budget_s: float) -> int:
        self.budgets.append(budget_s)
        return 0


def test_live_triage_hands_on_only_its_spare_time_and_only_with_no_mail_waiting() -> None:
    clock = [0.0]

    def triage(store: _Store, **kw: Any) -> tuple[TriageJob, _Leftover]:
        leftover = _Leftover()
        return TriageJob(store, None, None, clock=lambda: NOW, monotonic=lambda: clock[0], leftover=leftover,
                         **kw), leftover  # fmt: skip

    job, leftover = triage(_Store([]))
    run(job.round(row(), "shop"))
    assert leftover.budgets == [LEFTOVER_S]  # nothing new: at most one model timeout of looking again
    job, leftover = triage(_Store([]), budget_s=100.0)
    run(job.round(row(), "shop"))
    assert leftover.budgets == [100.0]
    job, leftover = triage(_Store([waiting(), waiting()]), per_round=2)
    run(job.round(row(), "shop"))
    assert leftover.budgets == []  # a full batch: more new mail may be waiting
    job, leftover = triage(_Store([waiting()]), per_round=2, budget_s=0.0)
    run(job.round(row(), "shop"))
    assert leftover.budgets == []  # no time left
    model = _Model(TIMEOUT)
    held = TriageJob(_Store([waiting()]), model, None, clock=lambda: NOW, leftover=(spare := _Leftover()))
    run(held.round(row(), "shop"))
    assert spare.budgets == []  # an email is waiting for its next try


# ---- never lower ----------------------------------------------------------------------------------------


@settings(max_examples=80, deadline=None)
@given(before=st.sampled_from(CLASSES), after=st.sampled_from(CLASSES))
def test_another_look_never_lowers_a_class(before: MailClass, after: MailClass) -> None:
    fresh = Triage(after, "legal", ("severe.legal",), "local-gemma", ModelOutcome.ANSWERED, 0.8)
    kept = never_lower(before, "other", (), fresh)
    assert kept.mail_class.rank == max(before.rank, after.rank)
    assert (kept.model, kept.outcome, kept.confidence) == ("local-gemma", ModelOutcome.ANSWERED, 0.8)
    raised = after.rank > before.rank
    assert (kept.category, kept.rule_ids) == (("legal", ("severe.legal",)) if raised else ("other", ()))


def test_the_verdict_helper_is_the_models_schema() -> None:
    assert isinstance(verdict("L4", "legal"), ModelVerdict)
