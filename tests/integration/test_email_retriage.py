"""Re-triage against the real database (migration 0056): another look at emails the model never classified.

The database lets a class change only on a row the model never classified (failed, or rules only),
only upwards, never back to rules only, and only with the time of the look; asking marks a bounded
batch with its audit entry in one transaction; the reader's look keeps its class with its audits in
one transaction; the asks' rules follow the roles; the reader's round takes the look with the time new
mail left and alerts a fresh severe email; the terminal command asks as ops. Every address is example.com.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import asyncpg
import pytest

from agentzaaheen.core.policy import Ledger
from agentzaaheen.core.policy.email_retriage import OPS_ACTOR, RetriageControl, RetriageVerdict
from agentzaaheen.core.runner.email_retriage import RetriageJob, StoreRetriage
from agentzaaheen.core.runner.email_triage import TriageJob
from agentzaaheen.core.sdk.email_triage import MailClass, ModelOutcome, Triage
from agentzaaheen.core.store import ConnectionRow, Database
from agentzaaheen.core.store.email_triage import Classification, EmailTriageRows
from tests.fixtures.principals import ADMIN, MEMBER, VIEWER
from tests.integration.conftest import ScratchDb, connect_as, open_db, run
from tests.integration.test_email_store import (
    NOW,
    PROJECT,
    TENANT,
    _connect,
    _workspaces,  # noqa: F401  # the autouse fixture: both tenants' workspaces exist before each test
    message,
)
from tests.integration.test_email_triage_store import PLAIN, _ids, _save, classified
from tests.unit.test_runner_email_triage import _Model, _Phone, verdict
from tests.unit.test_runner_email_triage import row as connection_row
from tools import email_retriage as cli

FAILED: dict[str, Any] = {"mail_class": "L3", "category": "other", "rule_ids": (),
                          "model_outcome": "triage.model_failed", "confidence": None}  # fmt: skip
RULES_ONLY: dict[str, Any] = {"mail_class": "L3", "category": "other", "rule_ids": (), "model": "rules-only",
                              "model_outcome": "triage.rules_only", "confidence": None}  # fmt: skip


def _row() -> ConnectionRow:
    return replace(connection_row(), tenant_id=TENANT, project_id=PROJECT)


def _rows(db: Database) -> EmailTriageRows:
    return EmailTriageRows(db.scoped(TENANT, PROJECT))


async def _three(db: Database, url: str) -> dict[str, UUID]:
    """m1 answered by the model, m2 failed, m3 rules only (m3 newest)."""
    await _connect(db)
    await _save(
        db,
        message("m1", NOW - timedelta(hours=3), **PLAIN),
        message("m2", NOW - timedelta(hours=2), **PLAIN),
        message("m3", NOW - timedelta(hours=1), **PLAIN),
    )
    ids = await _ids(url)
    rows = _rows(db)
    await rows.save(classified(ids["m1"], "L2", category="how_to", rule_ids=()))
    await rows.save(classified(ids["m2"], **FAILED))
    await rows.save(classified(ids["m3"], classified_at=NOW + timedelta(seconds=1), **RULES_ONLY))
    return ids


async def _audits(url: str) -> list[tuple[str, str, str, dict[str, Any]]]:
    conn = await asyncpg.connect(url)
    try:
        rows = await conn.fetch(
            "SELECT action, actor, reason_code, details FROM agentzaaheen.audit_log"
            " WHERE action IN ('email.retriage_asked', 'email.retriaged', 'email.escalated') ORDER BY seq"
        )
        return [(r["action"], r["actor"], r["reason_code"], _parsed(r["details"])) for r in rows]
    finally:
        await conn.close()


def _parsed(details: object) -> dict[str, Any]:
    found = json.loads(details) if isinstance(details, str) else details
    assert isinstance(found, dict)
    return found


def _no_draft(count: int) -> Any:  # the store's audit factory, as the policy hands it
    raise AssertionError("not called")


# ---- the database's own rules ----------------------------------------------------------------------------


async def _try(url: str, statement: str, *args: object) -> None:
    conn = await connect_as(url, TENANT, PROJECT)
    try:
        await conn.execute(statement, *args)
    finally:
        await conn.close()


@pytest.mark.parametrize(
    ("message_id", "statement", "error"),
    [
        # a class the model answered is final
        ("m1", "UPDATE agentzaaheen.email_classifications SET class = 'L4', retriaged_at = now()"
               " WHERE message_id = $1", asyncpg.InsufficientPrivilegeError),
        ("m1", "UPDATE agentzaaheen.email_classifications SET retriage_asked_at = now()"
               " WHERE message_id = $1", asyncpg.InsufficientPrivilegeError),
        # never lower
        ("m2", "UPDATE agentzaaheen.email_classifications SET class = 'L2', retriaged_at = now()"
               " WHERE message_id = $1", asyncpg.CheckViolationError),
        # never back to rules only
        ("m2", "UPDATE agentzaaheen.email_classifications SET model = 'rules-only',"
               " model_outcome = 'triage.rules_only', retriaged_at = now() WHERE message_id = $1",
         asyncpg.CheckViolationError),
        # a new class only with the time of the look
        ("m2", "UPDATE agentzaaheen.email_classifications SET class = 'L4' WHERE message_id = $1",
         asyncpg.CheckViolationError),
        # the rows' other columns stay as they were
        ("m2", "UPDATE agentzaaheen.email_classifications SET classified_at = now() WHERE message_id = $1",
         asyncpg.InsufficientPrivilegeError),
        ("m2", "UPDATE agentzaaheen.email_classifications SET trust = 'trusted' WHERE message_id = $1",
         asyncpg.InsufficientPrivilegeError),
        ("m2", "DELETE FROM agentzaaheen.email_classifications WHERE message_id = $1",
         asyncpg.InsufficientPrivilegeError),
    ],
)  # fmt: skip
def test_the_database_lets_a_class_change_only_upwards_on_a_row_the_model_never_classified(
    test_db: ScratchDb, message_id: str, statement: str, error: type[Exception]
) -> None:
    async def body() -> dict[str, UUID]:
        async with open_db(test_db.app_url) as db:
            return await _three(db, test_db.app_url)

    ids = run(body())
    with pytest.raises(error):
        run(_try(test_db.app_url, statement, ids[message_id]))


def test_the_time_of_the_last_look_only_moves_forward(test_db: ScratchDb) -> None:
    async def body() -> dict[str, UUID]:
        async with open_db(test_db.app_url) as db:
            ids = await _three(db, test_db.app_url)
            assert await _rows(db).save_retriage(ids["m2"], None, NOW, ()) is False  # not asked: nothing
            await _rows(db).ask_retriage(NOW, lambda n: Ledger(db, TENANT).chained(_ask_draft(n)))
            assert await _rows(db).save_retriage(ids["m2"], None, NOW, ())
            return ids

    ids = run(body())
    with pytest.raises(asyncpg.CheckViolationError):
        run(_try(test_db.app_url, "UPDATE agentzaaheen.email_classifications SET retriaged_at = $2"
                 " WHERE message_id = $1", ids["m2"], NOW - timedelta(days=1)))  # fmt: skip


def _ask_draft(count: int) -> Any:  # an AuditDraft
    from agentzaaheen.core.policy import AuditDraft, AuditOutcome  # noqa: PLC0415  # test helper only

    return AuditDraft(at=NOW, actor=OPS_ACTOR, action="email.retriage_asked", outcome=AuditOutcome.ALLOW,
                      reason_code="email_retriage.asked", correlation_id=PROJECT, project_id=PROJECT,
                      target_ref="email:retriage", details={"count": count})  # fmt: skip


# ---- the store -------------------------------------------------------------------------------------------


def test_asking_marks_a_bounded_batch_newest_first_with_its_audit(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ids = await _three(db, test_db.app_url)
            rows = _rows(db)
            assert (await rows.retriage_counts()).unread == 2
            ledger = Ledger(db, TENANT)
            assert await rows.ask_retriage(NOW, lambda n: ledger.chained(_ask_draft(n)), limit=1) == 1
            counts = await rows.retriage_counts()
            assert (counts.unread, counts.asked) == (1, 1)
            [first] = await rows.asked("gmail", 5)
            assert first.email.id == ids["m3"]  # the newest class first
            assert (first.mail_class, first.category, first.rule_ids) == ("L3", "other", ())
            assert first.email.thread_position == 3
            assert first.received_at == NOW - timedelta(hours=1)
            assert await rows.asked("outlook", 5) == []
            assert await rows.ask_retriage(NOW, lambda n: ledger.chained(_ask_draft(n))) == 1
            assert await rows.ask_retriage(NOW, lambda n: ledger.chained(_ask_draft(n))) == 0  # all marked
            assert [a.email.id for a in await rows.asked("gmail", 5)] == [ids["m3"], ids["m2"]]
            assert (await ledger.verify()).ok

    run(body())
    assert [(a, d) for a, _, _, d in run(_audits(test_db.admin_url))] == [
        ("email.retriage_asked", {"count": 1}), ("email.retriage_asked", {"count": 1}),
        ("email.retriage_asked", {"count": 0}),
    ]  # fmt: skip


def test_an_ask_that_fails_marks_nothing(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _three(db, test_db.app_url)
            with pytest.raises(AssertionError):
                await _rows(db).ask_retriage(NOW, _no_draft)
            assert (await _rows(db).retriage_counts()).asked == 0  # one transaction: no mark without audit

    run(body())


# ---- the asks' rules --------------------------------------------------------------------------------------


def test_members_see_admins_ask_viewers_see_nothing_and_every_ask_is_audited(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _three(db, test_db.app_url)
            control = RetriageControl(db, TENANT, clock=lambda: NOW)
            hidden = await control.view(PROJECT, VIEWER)
            assert (hidden.may_read, hidden.unread) == (False, 0)
            seen = await control.view(PROJECT, MEMBER)
            assert (seen.may_read, seen.may_ask, seen.unread, seen.asked) == (True, False, 2, 0)
            refused = await control.ask(PROJECT, MEMBER)
            assert (refused.verdict, refused.marked) == (RetriageVerdict.NOT_ALLOWED, 0)
            done = await control.ask(PROJECT, ADMIN)
            assert (done.verdict, done.marked, done.view.unread, done.view.asked) == (
                RetriageVerdict.ASKED, 2, 0, 2,
            )  # fmt: skip
            again = await control.ask(PROJECT, ADMIN)
            assert (again.verdict, again.marked) == (RetriageVerdict.NOTHING, 0)
            assert (await Ledger(db, TENANT).verify()).ok

    run(body())
    found = run(_audits(test_db.admin_url))
    assert [(a, actor, code) for a, actor, code, _ in found] == [
        ("email.retriage_asked", MEMBER.actor, "email_retriage.not_allowed"),
        ("email.retriage_asked", ADMIN.actor, "email_retriage.asked"),
        ("email.retriage_asked", ADMIN.actor, "email_retriage.nothing"),
    ]


# ---- the look, in the reader's round ----------------------------------------------------------------------


def test_the_readers_round_looks_again_only_upwards_alerts_fresh_mail_and_audits_each_look(
    test_db: ScratchDb,
) -> None:
    phone = _Phone()

    async def body() -> dict[str, UUID]:
        async with open_db(test_db.app_url) as db:
            ids = await _three(db, test_db.app_url)
            await RetriageControl(db, TENANT, clock=lambda: NOW).ask(PROJECT, ADMIN)
            store = StoreRetriage(db.scoped(TENANT), Ledger(db, TENANT))
            model = _Model(verdict("L1", "thanks"), then=[verdict("L4", "legal")])  # m3 first: newest
            again = RetriageJob(store, model, phone, clock=lambda: NOW)
            triage = TriageJob(store, model, phone, clock=lambda: NOW, leftover=again)
            assert await triage.round(_row(), "shop") == 0  # no new mail: the spare time goes to the looks
            assert {ref for ref, _, _ in model.seen} == {ids["m2"], ids["m3"]}
            counts = await _rows(db).retriage_counts()
            assert (counts.unread, counts.asked) == (0, 0)
            assert await triage.round(_row(), "shop") == 0
            assert len(model.seen) == 2  # nothing marked any more: the model is not asked again
            assert (await Ledger(db, TENANT).verify()).ok
            return ids

    ids = run(body())
    assert len(phone.sent) == 1
    assert phone.sent[0][1] == "Severe email waiting in w-" + PROJECT.hex + ": legal"

    async def classes() -> dict[UUID, tuple[Any, ...]]:
        conn = await asyncpg.connect(test_db.admin_url)
        try:
            rows = await conn.fetch(
                "SELECT message_id, class, model, model_outcome, confidence,"
                " retriaged_at IS NOT NULL AS looked FROM agentzaaheen.email_classifications"
            )
            fields = ("class", "model", "model_outcome", "confidence", "looked")
            return {r["message_id"]: tuple(r[f] for f in fields) for r in rows}
        finally:
            await conn.close()

    found = run(classes())
    assert found[ids["m3"]] == ("L4", "local-gemma", "triage.model_answered", 0.9, True)
    assert found[ids["m2"]] == ("L3", "local-gemma", "triage.model_answered", 0.9, True)  # L1 said: kept L3
    assert found[ids["m1"]] == ("L2", "local-gemma", "triage.model_answered", 0.9, False)  # never touched
    looks = [(a, code, d) for a, _, code, d in run(_audits(test_db.admin_url)) if a != "email.retriage_asked"]
    assert [a for a, _, _ in looks] == ["email.retriaged", "email.escalated", "email.retriaged"]
    raised, _, kept = (d for _, _, d in looks)
    assert isinstance(raised, dict)
    assert isinstance(kept, dict)
    assert (raised["before_class"], raised["mail_class"], raised["raised"]) == ("L3", "L4", True)
    assert (kept["before_class"], kept["mail_class"], kept["raised"]) == ("L3", "L3", False)
    assert "customer@example.com" not in str(looks)
    assert "Order help" not in str(looks)


def test_a_failed_look_keeps_the_class_and_takes_the_mark_off(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ids = await _three(db, test_db.app_url)
            await RetriageControl(db, TENANT, clock=lambda: NOW).ask_as(PROJECT, OPS_ACTOR)
            store = StoreRetriage(db.scoped(TENANT), Ledger(db, TENANT))
            [m3, m2] = await store.asked(_row(), 5)
            assert await store.save_retriage(_row(), m2, None, NOW)
            assert not await store.save_retriage(_row(), m2, None, NOW)  # once per ask
            raised = Triage(
                MailClass.L4, "legal", ("severe.legal",), "local-gemma", ModelOutcome.ANSWERED, 0.7
            )
            assert await store.save_retriage(_row(), m3, raised, NOW)
            counts = await _rows(db).retriage_counts()
            assert (counts.unread, counts.asked) == (1, 0)  # m2 failed again: it may be asked for again
            assert ids

    run(body())
    looks = [(a, code, d) for a, _, code, d in run(_audits(test_db.admin_url)) if a != "email.retriage_asked"]
    assert [(a, code) for a, code, _ in looks] == [
        ("email.retriaged", "triage.model_failed"),
        ("email.retriaged", "triage.model_answered"),
        ("email.escalated", "triage.model_answered"),
    ]
    failed = looks[0][2]
    assert isinstance(failed, dict)
    assert (failed["mail_class"], failed["raised"], failed["model"]) == ("L3", False, None)


# ---- the terminal command ---------------------------------------------------------------------------------


def test_the_terminal_command_prints_counts_and_asks_as_ops(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _three(db, test_db.app_url)

    run(body())
    from pydantic import SecretStr  # noqa: PLC0415  # only this test needs it

    url = SecretStr(test_db.app_url)
    slug = f"w-{PROJECT.hex}"
    shown = run(cli.retriage(url, slug, ask=False, tenant=TENANT, clock=lambda: NOW))
    assert shown == [f"email-retriage: {slug}: 2 email(s) the model never classified and not asked about;"
                     " 0 waiting for the mailbox reader's look."]  # fmt: skip
    asked = run(cli.retriage(url, slug, ask=True, tenant=TENANT, clock=lambda: NOW))
    assert asked[0] == f"email-retriage: 2 email(s) of {slug} marked for another look by the private model."
    nothing = run(cli.retriage(url, slug, ask=True, tenant=TENANT, clock=lambda: NOW))
    assert nothing[0] == f"email-retriage: no email of {slug} needs another look; nothing was marked."
    missing = run(cli.retriage(url, "nobody", ask=True, tenant=TENANT, clock=lambda: NOW))
    assert missing == ["email-retriage: there is no active project 'nobody' here; nothing was asked."]
    assert [actor for _, actor, _, _ in run(_audits(test_db.admin_url))] == [OPS_ACTOR, OPS_ACTOR]

    async def prepared() -> SecretStr:
        return url

    assert cli.main(["--workspace", slug], prepare=prepared, tenant=TENANT, clock=lambda: NOW) == 0
    assert cli.main(["--workspace", "nobody"], prepare=prepared, tenant=TENANT, clock=lambda: NOW) == 1


def test_a_classification_row_can_still_be_written_as_before(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _save(db, message("m9", NOW, **PLAIN))
            ids = await _ids(test_db.app_url)
            assert await _rows(db).save(Classification(ids["m9"], "L2", "how_to", (), "local-gemma",
                                                       "triage.model_answered", 0.8, NOW))  # fmt: skip

    run(body())
