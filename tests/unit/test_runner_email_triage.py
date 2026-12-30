"""Email triage after each poll (ADR-045 E3): rules, the private model, fail closed, audits, L4 alerts.

A stand-in store, model and phone: no database, no network, no real model or ntfy. The
store's real version is held by ``tests/integration/test_email_triage_store.py``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Coroutine, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, cast
from uuid import UUID, uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.policy import AuditDraft, Ledger
from agentzaaheen.core.runner import email_triage as module
from agentzaaheen.core.runner.email_triage import (
    ALERT_TITLE,
    MODEL_ATTEMPTS,
    TIMED_OUT,
    ModelClassifier,
    ModelFailure,
    StoreTriage,
    TriageJob,
    alert_text,
    facts_of,
)
from agentzaaheen.core.sdk.email_triage import (
    RULES_ONLY,
    MailClass,
    ModelOutcome,
    ModelVerdict,
    Triage,
    TriageSettings,
)
from agentzaaheen.core.store import ConnectionRow, Scoped, WorkspaceRow
from agentzaaheen.core.store.email import MailboxRow
from agentzaaheen.core.store.email_settings import TriageListsRow
from agentzaaheen.core.store.email_triage import Classification, WaitingEmail

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
WORKSPACE = UUID("00000000-0000-4000-8000-0000000048b1")
TENANT = UUID("00000000-0000-4000-8000-0000000048b0")


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def row(connector: str = "gmail") -> ConnectionRow:
    then = NOW - timedelta(days=2)
    return ConnectionRow(
        id=uuid4(), tenant_id=TENANT, project_id=WORKSPACE, connector=connector, status="live",
        settings={"client_id": "c"}, connected_by="user:x", connected_at=then, rotated_at=None,
        status_by="user:x", status_at=then, last_probe_at=then, last_probe_codes=("oauth.scopes_exact",),
        last_read_at=None, last_read_code=None, created_at=then, updated_at=then,
    )  # fmt: skip


def waiting(body: str = "Hello, when will my order arrive? Thank you.", **changes: object) -> WaitingEmail:
    fields: dict[str, object] = {
        "id": uuid4(), "connector": "gmail", "sender": "customer@example.com", "subject": "My order",
        "body": body, "attachments": 0, "spf": "pass", "dkim": "pass", "dmarc": "pass",
        "auto_submitted": None, "list_id": None, "precedence": None, "thread_position": 1,
    }  # fmt: skip
    fields.update(changes)
    return WaitingEmail(**fields)  # type: ignore[arg-type]


@dataclass
class _Store:
    items: list[WaitingEmail] = field(default_factory=list)
    address: str | None = "support@example.com"
    already: set[UUID] = field(default_factory=set)
    saved: list[tuple[UUID, Triage]] = field(default_factory=list)
    asked: list[int] = field(default_factory=list)
    lists: TriageSettings = field(default_factory=TriageSettings)

    async def waiting(self, row: ConnectionRow, limit: int) -> Sequence[WaitingEmail]:
        self.asked.append(limit)
        return self.items[:limit]

    async def own_addresses(self, row: ConnectionRow) -> frozenset[str]:
        return frozenset() if self.address is None else frozenset({self.address})

    async def settings(self, row: ConnectionRow) -> TriageSettings:
        return self.lists

    async def workspace_name(self, row: ConnectionRow) -> str:
        return "Shop"

    async def save(self, row: ConnectionRow, message_id: UUID, triage: Triage, at: datetime) -> bool:
        if message_id in self.already:
            return False
        self.already.add(message_id)
        self.saved.append((message_id, triage))
        return True


TIMEOUT = ModelFailure("timeout", "net.timeout")


@dataclass
class _Model:
    answer: ModelVerdict | ModelFailure = TIMEOUT
    seen: list[tuple[UUID, str, str | None]] = field(default_factory=list)
    then: list[ModelVerdict | ModelFailure] = field(default_factory=list)  # answers in turn, then `answer`
    took: float = 0.0  # seconds each call adds to `now`
    now: list[float] = field(default_factory=lambda: [0.0])

    @property
    def label(self) -> str:
        return "local-gemma"

    async def classify(self, ref: UUID, subject: str, body: str | None) -> ModelVerdict | ModelFailure:
        self.seen.append((ref, subject, body))
        self.now[0] += self.took
        return self.then.pop(0) if self.then else self.answer


@dataclass
class _Phone:
    fails: bool = False
    sent: list[tuple[str, str]] = field(default_factory=list)

    async def __call__(self, title: str, message: str) -> None:
        if self.fails:
            raise NetError(NetErrorCode.RATE_LIMITED, "slow down")
        self.sent.append((title, message))


def verdict(mail_class: str = "L2", category: str = "how_to", confidence: float = 0.9) -> ModelVerdict:
    return ModelVerdict.model_validate({"class": mail_class, "category": category, "confidence": confidence})


def job(store: _Store, model: _Model | None = None, phone: _Phone | None = None, **kw: Any) -> TriageJob:
    return TriageJob(store, model, phone, clock=lambda: NOW, **kw)


# ---- the job --------------------------------------------------------------------------------------------


def test_with_no_private_model_rules_decide_and_unmatched_emails_are_l3() -> None:
    store = _Store([waiting(), waiting(list_id="<news.other.example>")])
    assert run(job(store).round(row(), "shop")) == 2
    plain, newsletter = (t for _, t in store.saved)
    assert (plain.mail_class, plain.model, plain.outcome) == (MailClass.L3, RULES_ONLY, ModelOutcome.NO_MODEL)
    assert (newsletter.mail_class, newsletter.rule_ids) == (MailClass.L0, ("loop.list_id",))


def test_the_private_model_classifies_and_can_only_raise() -> None:
    store = _Store([waiting(), waiting("Please refund me, thank you.")])
    model = _Model(verdict("L2", "how_to"))
    run(job(store, model).round(row(), "shop"))
    money, plain = (t for _, t in store.saved)  # the severe one first
    assert (plain.mail_class, plain.model, plain.confidence) == (MailClass.L2, "local-gemma", 0.9)
    assert (money.mail_class, money.category) == (MailClass.L4, "money")
    assert [subject for _, subject, _ in model.seen] == ["My order", "My order"]


def test_list_mail_is_l0_without_asking_the_model_and_tells_nobody() -> None:
    offer = waiting("Urgent: your card refund offer ends today.", precedence="bulk", attachments=1)
    store, model, phone = _Store([waiting(), offer]), _Model(verdict("L2", "how_to")), _Phone()
    assert run(job(store, model, phone).round(row(), "shop")) == 2
    bulk = dict(store.saved)[offer.id]
    assert (bulk.mail_class, bulk.category, bulk.model) == (MailClass.L0, "loop", RULES_ONLY)
    assert [ref for ref, _, _ in model.seen] == [store.items[0].id]  # only the person's email was asked
    assert phone.sent == []  # list mail from an honest sender is never severe: no alert


def test_list_mail_whose_sender_check_failed_is_severe_and_tells_the_owner_once() -> None:
    trick = waiting("This month: news for makers.", list_id="<news.other.example>", dmarc="fail")
    store, model, phone = _Store([waiting(), trick]), _Model(verdict("L0", "loop")), _Phone()
    assert run(job(store, model, phone).round(row(), "shop")) == 2
    first, found = store.saved[0]
    assert (first, found.mail_class, found.category) == (trick.id, MailClass.L4, "spoofing")
    assert [message for _, message in phone.sent] == ["Severe email waiting in Shop: sender not verified"]


@pytest.mark.parametrize("check", ["spf", "dkim"])
def test_proven_list_mail_with_an_spf_or_dkim_fail_tells_nobody(check: str) -> None:
    forwarded = waiting("This month: news.", list_id="<news.other.example>", **{check: "fail"})
    store, model, phone = _Store([forwarded]), _Model(verdict("L4", "spoofing")), _Phone()
    assert run(job(store, model, phone).round(row(), "shop")) == 1
    assert [t.mail_class for _, t in store.saved] == [MailClass.L0]
    assert (model.seen, phone.sent) == ([], [])


def test_an_automated_payment_alert_stays_severe_and_a_plain_notice_is_l0() -> None:
    dispute = waiting(
        "A customer opened a chargeback. Respond within 7 days.", sender="no-reply@pay.example.com"
    )
    notice = waiting("Here is your weekly summary.", sender="no-reply@pay.example.com")
    store, model, phone = _Store([notice, dispute]), _Model(verdict("L2", "how_to")), _Phone()
    assert run(job(store, model, phone).round(row(), "shop")) == 2
    saved = dict(store.saved)
    assert (saved[dispute.id].mail_class, saved[dispute.id].category) == (MailClass.L4, "money")
    assert (saved[notice.id].mail_class, saved[notice.id].model) == (MailClass.L0, RULES_ONLY)
    assert [ref for ref, _, _ in model.seen] == [dispute.id]  # the plain notice was not asked about
    assert phone.sent == [(ALERT_TITLE, "Severe email waiting in Shop: money")]


def test_a_failed_model_is_tried_again_next_round_and_after_its_last_try_the_email_is_l3(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _Store([waiting()])
    triage = job(store, _Model())
    for _ in range(MODEL_ATTEMPTS - 1):
        assert run(triage.round(row(), "shop")) == 0
        assert store.saved == []  # left unclassified for the next round
    assert run(triage.round(row(), "shop")) == 1
    [(_, kept)] = store.saved
    assert (kept.mail_class, kept.outcome) == (MailClass.L3, ModelOutcome.FAILED)
    said = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    failed = [line for line in said if line["event"] == "email_model_failed"]
    assert [line["attempt"] for line in failed] == list(range(1, MODEL_ATTEMPTS))
    assert {(line["kind"], line["code"], line["level"]) for line in failed} == {
        ("timeout", "net.timeout", "warning")
    }
    [gave_up] = [line for line in said if line["event"] == "email_model_gave_up"]
    assert (gave_up["attempt"], gave_up["reason"]) == (MODEL_ATTEMPTS, "no tries left")
    assert gave_up["next"]
    rounds = [line for line in said if line["event"] == "email_triaged"]
    assert [line["skipped"] for line in rounds] == [1] * (MODEL_ATTEMPTS - 1) + [0]
    text = json.dumps(said)
    assert "My order" not in text
    assert "customer@example.com" not in text
    assert "when will my order" not in text


def test_an_email_the_rules_made_severe_is_kept_and_alerted_at_its_first_failure(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store, phone = _Store([waiting("Please refund me.")]), _Phone()
    assert run(job(store, _Model(), phone).round(row(), "shop")) == 1
    [(_, kept)] = store.saved
    assert (kept.mail_class, kept.outcome, kept.category) == (MailClass.L4, ModelOutcome.FAILED, "money")
    assert phone.sent == [(ALERT_TITLE, "Severe email waiting in Shop: money")]
    said = capsys.readouterr().err
    assert '"event": "email_model_failed"' not in said
    assert "the rules already found it severe" in said


def test_an_answer_after_a_failure_counts_and_clears_the_tries() -> None:
    first, second = waiting(), waiting()
    store = _Store([first, second])
    model = _Model(verdict(), then=[TIMEOUT, TIMEOUT])  # both fail once, then both answer
    triage = job(store, model)
    assert run(triage.round(row(), "shop")) == 0
    assert run(triage.round(row(), "shop")) == 2
    assert [t.outcome for _, t in store.saved] == [ModelOutcome.ANSWERED, ModelOutcome.ANSWERED]
    store.items, store.already, store.saved = [first], set(), []  # the same email, waiting again
    model.answer = TIMEOUT
    rounds = 0
    while not store.saved:
        rounds += 1
        run(triage.round(row(), "shop"))
    assert rounds == MODEL_ATTEMPTS  # all its tries again: the count was cleared when it got a class


def test_severe_emails_go_first_and_the_round_stops_asking_when_its_time_is_up() -> None:
    plain, other, severe = waiting(), waiting(), waiting("Please refund me.")
    store = _Store([plain, other, severe])
    model = _Model(verdict(), took=6.0)
    triage = job(store, model, budget_s=10.0, monotonic=lambda: model.now[0])
    assert run(triage.round(row(), "shop")) == 2
    assert [ref for ref, _, _ in model.seen] == [severe.id, plain.id]  # 12 s used: `other` waits
    assert [ref for ref, _ in store.saved] == [severe.id, plain.id]
    model.now[0], model.took = 0.0, 12.0
    store.items = [other, waiting("Please refund me."), waiting("A refund, please.")]
    assert run(triage.round(row(), "shop")) == 2  # both severe ones are asked even past the time
    assert other.id not in {ref for ref, _ in store.saved}


@settings(max_examples=60, deadline=None)
@given(
    answers=st.lists(st.booleans(), min_size=MODEL_ATTEMPTS, max_size=MODEL_ATTEMPTS), severe=st.booleans()
)
def test_a_failing_model_never_lowers_a_class_nor_holds_an_email_past_its_last_try(
    answers: list[bool], severe: bool
) -> None:
    item = waiting("Please refund me." if severe else "Where is it? Thank you.")
    store = _Store([item])
    triage = job(
        store, _Model(verdict("L0", "thanks"), then=[verdict() if ok else TIMEOUT for ok in answers])
    )
    rounds = 0
    while not store.saved:
        rounds += 1
        run(triage.round(row(), "shop"))
    [(_, kept)] = store.saved
    first_answer = answers.index(True) + 1 if True in answers else MODEL_ATTEMPTS
    assert rounds == (1 if severe else first_answer)
    if severe:
        assert kept.mail_class is MailClass.L4  # the rules' class stands, answer or not
    if kept.outcome is ModelOutcome.FAILED:
        assert kept.mail_class.rank >= MailClass.L3.rank


def test_our_own_sends_are_l0_and_nothing_is_read_without_waiting_emails() -> None:
    store = _Store([waiting(sender="support@example.com")])
    run(job(store).round(row(), "shop"))
    assert store.saved[0][1].rule_ids == ("loop.own_address",)
    empty = _Store([], address=None)
    assert run(job(empty).round(row(), "shop")) == 0
    nobody = _Store([waiting(sender="support@example.com")], address=None)
    run(job(nobody).round(row(), "shop"))
    assert nobody.saved[0][1].mail_class is MailClass.L3  # no own address known: not L0


def test_each_round_is_bounded() -> None:
    store = _Store([waiting() for _ in range(5)])
    assert run(job(store, per_round=2).round(row(), "shop")) == 2
    assert store.asked == [2]


def test_a_severe_email_tells_the_owner_once_with_no_content() -> None:
    attached = waiting("Here is the file. Thank you.", attachments=1)
    store, phone = _Store([attached]), _Phone()
    run(job(store, None, phone).round(row(), "shop"))
    assert phone.sent == [(ALERT_TITLE, "Severe email waiting in Shop: attachment")]
    run(job(store, None, phone).round(row(), "shop"))  # classified already: no second alert
    assert len(phone.sent) == 1


def test_an_email_classified_meanwhile_sends_no_alert() -> None:
    attached = waiting(attachments=1)
    store, phone = _Store([attached], already={attached.id}), _Phone()
    assert run(job(store, None, phone).round(row(), "shop")) == 0
    assert phone.sent == []


def test_an_alert_that_fails_or_has_no_phone_is_logged_never_raised(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run(job(_Store([waiting(attachments=1)]), None, _Phone(fails=True)).round(row(), "shop"))
    run(job(_Store([waiting(attachments=1)]), None, None).round(row(), "shop"))
    said = capsys.readouterr().err
    assert said.count("email_severe_not_alerted") == 2
    assert "net.rate_limited" in said
    assert "briefing.no_topic" in said
    assert "customer@example.com" not in said
    assert "My order" not in said


def test_the_round_is_logged_in_counts_only(capsys: pytest.CaptureFixture[str]) -> None:
    run(
        job(_Store([waiting("Urgent, thank you."), waiting()]), _Model(verdict(confidence=0.2))).round(
            row(), "shop"
        )
    )
    said = capsys.readouterr().err
    assert '"event": "email_triaged"' in said
    assert '"count": 2' in said
    assert '"entries": 2' in said
    assert '"failing": 2' in said  # unsure is not a failure: kept at once, never tried again
    assert '"skipped": 0' in said
    assert "Urgent" not in said


def test_the_alert_wording_is_fixed() -> None:
    triage = Triage(MailClass.L4, "instructions", ("severe.instructions",), RULES_ONLY, ModelOutcome.NO_MODEL)
    assert alert_text("Shop", triage) == "Severe email waiting in Shop: text addressed to the AI"


def test_facts_of_carries_what_the_rules_read() -> None:
    item = waiting(thread_position=3, precedence="bulk")
    facts = facts_of(item)
    assert (facts.thread_position, facts.precedence, facts.reply_to, facts.reply_to_flag) == (
        3,
        "bulk",
        None,
        None,
    )
    other = facts_of(waiting(reply_to="elsewhere@example.net", reply_to_flag="several"))
    assert (other.reply_to, other.reply_to_flag) == ("elsewhere@example.net", "several")


def test_the_workspaces_lists_steer_the_rules_and_the_model() -> None:
    vip = waiting(sender="vip@example.com")
    lists = TriageSettings(
        vip_senders=frozenset({"vip@example.com"}), routine_categories=frozenset({"how_to"})
    )
    store = _Store([vip, waiting()], lists=lists)
    run(job(store, _Model(verdict("L1", "how_to"))).round(row(), "shop"))
    (_, from_vip), (_, plain) = store.saved
    assert (from_vip.mail_class, from_vip.rule_ids) == (MailClass.L3, ("high.vip",))
    assert plain.mail_class is MailClass.L1  # on the routine list: the model's L1 stands
    no_lists = _Store([waiting()])
    run(job(no_lists, _Model(verdict("L1", "how_to"))).round(row(), "shop"))
    assert no_lists.saved[0][1].mail_class is MailClass.L2  # nothing routine by default


def test_a_reply_to_that_differs_or_names_several_is_l3() -> None:
    store = _Store([
        waiting(reply_to="elsewhere@example.net"),
        waiting(reply_to="customer@example.com", reply_to_flag="several"),
        waiting(reply_to="customer@example.com"),
    ])  # fmt: skip
    run(job(store, _Model(verdict())).round(row(), "shop"))
    differs, several, same = (t for _, t in store.saved)
    assert "high.reply_to_differs" in differs.rule_ids
    assert "high.reply_to_differs" in several.rule_ids
    assert same.rule_ids == ()


# ---- the model -------------------------------------------------------------------------------------------


@dataclass
class _Chat:
    answer: str = '{"class": "L2", "category": "how_to", "confidence": 0.8}'
    fails: Exception | None = None
    slow: bool = False
    seen: list[Sequence[Mapping[str, str]]] = field(default_factory=list)

    async def chat(
        self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
    ) -> str:
        self.seen.append(messages)
        if self.fails is not None:
            raise self.fails
        if self.slow:
            await asyncio.sleep(5)
        assert temperature == 0.0
        return self.answer


def test_the_model_classifier_fences_the_email_and_reads_a_checked_answer() -> None:
    chat = _Chat()
    classifier = ModelClassifier(chat, "local-gemma")
    assert classifier.label == "local-gemma"
    ref = uuid4()
    got = run(classifier.classify(ref, "Order", "Where is it?"))
    assert isinstance(got, ModelVerdict)
    assert got.mail_class is MailClass.L2
    assert chat.seen[0][1]["content"].startswith(f'<untrusted source="email" id="{ref}">')


@pytest.mark.parametrize(
    ("chat", "failure"),
    [
        (_Chat(fails=NetError(NetErrorCode.TIMEOUT, "no answer")), ModelFailure("timeout", "net.timeout")),
        (_Chat(fails=NetError(NetErrorCode.UNAVAILABLE, "down")), ModelFailure("error", "net.unavailable")),
        (_Chat(fails=RuntimeError("the words of an email")), ModelFailure("error", "RuntimeError")),
        (_Chat(slow=True), ModelFailure("timeout", TIMED_OUT)),
        (_Chat(answer="sure, L1"), ModelFailure("bad_answer", "triage.answer_not_json", chars=8)),
    ],
)
def test_a_model_that_fails_is_slow_or_answers_badly_says_why_in_codes(
    chat: _Chat, failure: ModelFailure
) -> None:
    assert run(ModelClassifier(chat, "m", timeout_s=0.05).classify(uuid4(), "s", "b")) == failure


# ---- the store --------------------------------------------------------------------------------------------


@dataclass
class _Ledger:
    drafts: list[AuditDraft] = field(default_factory=list)

    def chained(self, draft: AuditDraft) -> AuditDraft:
        self.drafts.append(draft)
        return draft


@dataclass
class _Scope:
    tenant_id: UUID = TENANT
    within_ids: list[UUID] = field(default_factory=list)

    def within(self, workspace_id: UUID) -> _Scope:
        self.within_ids.append(workspace_id)
        return self


class _Rows:
    kept: ClassVar[list[tuple[Classification, list[object]]]] = []

    def __init__(self, scope: object) -> None:
        self.scope = scope

    async def waiting(self, connector: str, limit: int) -> list[WaitingEmail]:
        return [waiting()][:limit]

    async def save(self, found: Classification, audits: Sequence[object] = ()) -> bool:
        _Rows.kept.append((found, list(audits)))
        return True


class _Mailboxes:
    box: MailboxRow | None = MailboxRow("gmail", "support@example.com", NOW, None, None, None, 0)

    def __init__(self, scope: object) -> None:
        pass

    async def get(self, connector: str) -> MailboxRow | None:
        return _Mailboxes.box

    async def addresses_of(self, connector: str) -> frozenset[str]:
        box = _Mailboxes.box
        return frozenset() if box is None else frozenset({box.address, "help@example.com"})


class _Workspaces:
    def __init__(self, scope: object) -> None:
        pass

    async def workspaces(self) -> list[WorkspaceRow]:
        return [WorkspaceRow(WORKSPACE, "shop", "Shop")]


class _Settings:
    row: TriageListsRow | None = None

    def __init__(self, scope: object) -> None:
        pass

    async def get(self) -> TriageListsRow | None:
        return _Settings.row


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> tuple[StoreTriage, _Ledger, _Scope]:
    monkeypatch.setattr(module, "EmailTriageRows", _Rows)
    monkeypatch.setattr(module, "EmailSettingsRows", _Settings)
    _Settings.row = None
    monkeypatch.setattr(module, "Mailboxes", _Mailboxes)
    monkeypatch.setattr(module, "WorkspaceRows", _Workspaces)
    _Rows.kept = []
    ledger, scope = _Ledger(), _Scope()
    return StoreTriage(cast(Scoped, scope), cast(Ledger, ledger)), ledger, scope


def test_the_store_keeps_a_class_with_its_audits_and_no_words(
    store: tuple[StoreTriage, _Ledger, _Scope],
) -> None:
    triage_store, ledger, scope = store
    message = uuid4()
    severe = Triage(MailClass.L4, "money", ("severe.money", "severe.attachment"), "local-gemma",
                    ModelOutcome.ANSWERED, 0.876)  # fmt: skip
    assert run(triage_store.save(row(), message, severe, NOW))
    [(found, audits)] = _Rows.kept
    rules = ("severe.money", "severe.attachment")
    assert found == Classification(
        message, "L4", "money", rules, "local-gemma", "triage.model_answered", 0.876, NOW
    )
    assert [d.action for d in ledger.drafts] == ["email.classified", "email.escalated"]
    classified, escalated = ledger.drafts
    assert classified.target_ref == f"email:{message}"
    assert classified.details == {
        "mail_class": "L4", "category": "money", "rules": "severe.money,severe.attachment", "rule_count": 2,
        "model": "local-gemma", "confidence_pct": 88,
    }  # fmt: skip
    assert classified.correlation_id == escalated.correlation_id
    assert escalated.details == {"mail_class": "L4", "category": "money"}
    assert len(audits) == 2
    assert scope.within_ids == [WORKSPACE]


def test_a_quiet_class_has_one_audit_and_a_long_rule_list_is_cut(
    store: tuple[StoreTriage, _Ledger, _Scope],
) -> None:
    triage_store, ledger, _ = store
    many = tuple(f"loop.rule_{chr(97 + i)}{'x' * 20}" for i in range(12))
    quiet = Triage(MailClass.L0, "loop", many, RULES_ONLY, ModelOutcome.NO_MODEL)
    run(triage_store.save(row(), uuid4(), quiet, NOW))
    [classified] = ledger.drafts
    assert classified.details["confidence_pct"] is None
    assert classified.details["rule_count"] == 12
    shown = str(classified.details["rules"])
    assert len(shown) <= 200
    assert shown.split(",") == list(many[: len(shown.split(","))])


def test_the_store_reads_waiting_emails_the_address_and_the_name(
    store: tuple[StoreTriage, _Ledger, _Scope],
) -> None:
    triage_store, _, _ = store
    assert len(run(triage_store.waiting(row(), 5))) == 1
    # The mailbox's own address and its shared mailboxes' (ADR-SEC-020).
    assert run(triage_store.own_addresses(row())) == {"support@example.com", "help@example.com"}
    assert run(triage_store.workspace_name(row())) == "Shop"
    assert run(triage_store.workspace_name(replace(row(), project_id=uuid4()))) == "a project"
    _Mailboxes.box = None
    try:
        assert run(triage_store.own_addresses(row())) == frozenset()
    finally:
        _Mailboxes.box = MailboxRow("gmail", "support@example.com", NOW, None, None, None, 0)


def test_the_store_reads_the_workspaces_lists_or_the_defaults(
    store: tuple[StoreTriage, _Ledger, _Scope],
) -> None:
    triage_store, _, _ = store
    assert run(triage_store.settings(row())) == TriageSettings()
    _Settings.row = TriageListsRow(("vip@example.com",), ("thanks",), ("ar", "en"), "user:x", NOW)
    assert run(triage_store.settings(row())) == TriageSettings(
        vip_senders=frozenset({"vip@example.com"}),
        routine_categories=frozenset({"thanks"}),
        languages=frozenset({"ar", "en"}),
    )
