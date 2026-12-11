"""Each email's class against the real database (migration 0042, ADR-045 slice E3).

The wall keeps a class in its workspace and tenant; a class may only point at an
email of its own workspace; the database keeps the class, category, rule ids,
model and confidence to their shapes; the app may add a class once and never
delete one, nor change one the model gave (only another look at a class the
model never gave may raise it: ``test_email_retriage.py``); a class outlives
its email's blanked body; the triage store keeps a class with its audit entries
in one transaction; and the counts,
the waiting list (with each email's place in its thread) and ``email.read``'s
newest emails read what is there. Every address is example.com.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.api.email_reads import EmailReads, emails_text
from agentzaaheen.core.policy import Ledger
from agentzaaheen.core.runner.email_triage import StoreTriage, TriageJob
from agentzaaheen.core.sdk.email import MailMessage
from agentzaaheen.core.sdk.email_triage import RULES_ONLY, MailClass, ModelOutcome, Triage
from agentzaaheen.core.store import ConnectionRow, Database, StoreError, WorkspaceRow
from agentzaaheen.core.store.email import EmailMessages
from agentzaaheen.core.store.email_triage import Classification, EmailTriageRows
from tests.integration.conftest import ScratchDb, connect_as, open_db, run
from tests.integration.test_email_store import (
    NOW,
    OTHER_TENANT,
    OTHER_WORKSPACE,
    PROJECT,
    TENANT,
    _connect,
    _workspaces,  # noqa: F401  # the autouse fixture: both tenants' workspaces exist before each test
    message,
)
from tests.unit.test_runner_email_triage import row as connection_row

PLAIN: dict[str, Any] = {
    "dmarc": "pass",
    "attachments": (),
    "list_id": None,
    "body": "Hello, where is my order? Thank you.",
}


async def _save(db: Database, *emails: MailMessage) -> None:
    await EmailMessages(db.scoped(TENANT, PROJECT)).save_poll(
        "gmail", list(emails), history_id=None, code="email.read_ok", at=NOW, audit=None
    )


async def _ids(url: str, workspace: UUID = PROJECT) -> dict[str, UUID]:
    conn = await connect_as(url, TENANT, workspace)
    try:
        rows = await conn.fetch("SELECT provider_message_id, id FROM agentzaaheen.email_messages")
        return {r["provider_message_id"]: r["id"] for r in rows}
    finally:
        await conn.close()


def classified(message_id: UUID, mail_class: str = "L4", **changes: object) -> Classification:
    fields: dict[str, Any] = {
        "message_id": message_id, "mail_class": mail_class, "category": "money",
        "rule_ids": ("severe.money",), "model": "local-gemma", "model_outcome": "triage.model_answered",
        "confidence": 0.9, "classified_at": NOW,
    }  # fmt: skip
    fields.update(changes)
    return Classification(**fields)


def _job_row() -> ConnectionRow:
    return replace(connection_row(), tenant_id=TENANT, project_id=PROJECT)


# ---- the store -------------------------------------------------------------------------------------------


def test_waiting_emails_come_oldest_first_with_their_place_in_the_thread(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _save(
                db,
                message("m1", NOW - timedelta(hours=3), **PLAIN),
                message("m2", NOW - timedelta(hours=2), **PLAIN),
                message("m3", NOW - timedelta(hours=1), **PLAIN),
                message("x1", NOW - timedelta(hours=4), thread_id="t2", **PLAIN),
            )
            rows = EmailTriageRows(db.scoped(TENANT, PROJECT))
            waiting = await rows.waiting("gmail")
            assert [(w.subject, w.thread_position) for w in waiting] == [
                ("Order help", 1), ("Order help", 1), ("Order help", 2), ("Order help", 3),
            ]  # fmt: skip
            assert [w.attachments for w in waiting] == [0, 0, 0, 0]
            first = waiting[0]
            assert await rows.save(classified(first.id))
            assert not await rows.save(classified(first.id, "L0"))  # once per email
            assert first.id not in {w.id for w in await rows.waiting("gmail")}
            assert len(await rows.waiting("gmail", 2)) == 2
            assert await rows.waiting("outlook") == []

    run(body())


def test_counts_by_class_and_the_newest_emails_with_their_class(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _save(db, message("m1", NOW - timedelta(hours=2), **PLAIN), message("m2", NOW, **PLAIN))
            ids = await _ids(test_db.app_url)
            rows = EmailTriageRows(db.scoped(TENANT, PROJECT))
            await rows.save(classified(ids["m1"], "L4"))
            counts = await rows.counts(NOW - timedelta(days=1))
            assert counts == {"L0": 0, "L1": 0, "L2": 0, "L3": 0, "L4": 1}
            assert await rows.counts(NOW - timedelta(days=1), "outlook") == dict.fromkeys(counts, 0)
            assert await rows.counts(NOW + timedelta(minutes=1)) == dict.fromkeys(counts, 0)
            newest = await rows.newest()
            assert [(e.id, e.mail_class) for e in newest] == [(ids["m2"], None), (ids["m1"], "L4")]
            assert await EmailTriageRows(db.scoped(TENANT, OTHER_WORKSPACE)).newest() == []

    run(body())


def test_a_class_outlives_its_blanked_body(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _save(db, message("old", NOW - timedelta(days=31), **PLAIN))
            ids = await _ids(test_db.app_url)
            rows = EmailTriageRows(db.scoped(TENANT, PROJECT))
            await rows.save(classified(ids["old"], "L2", category="how_to", rule_ids=()))
            assert await EmailMessages(db.scoped(TENANT, PROJECT)).blank_expired(NOW) == 1
            [email] = await rows.newest()
            assert (email.body, email.mail_class) == (None, "L2")
            assert "(blanked after 30 days)" in emails_text([email])

    run(body())


# ---- the database's own rules ----------------------------------------------------------------------------


_ADD = """
INSERT INTO agentzaaheen.email_classifications (id, tenant_id, project_id, message_id, class, category,
    rule_ids, model, model_outcome, confidence, classified_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
"""


async def _insert(
    url: str, message_id: UUID, *changes: tuple[int, object], workspace: UUID = PROJECT
) -> None:
    values: list[object] = ["L4", "money", ["severe.money"], "local-gemma", "triage.model_answered", 0.9]
    for index, value in changes:
        values[index] = value
    conn = await connect_as(url, TENANT, workspace)
    try:
        await conn.execute(_ADD, uuid4(), TENANT, workspace, message_id, *values, NOW)
    finally:
        await conn.close()


@pytest.mark.parametrize(
    "change",
    [
        (0, "L5"),
        (1, "Money"),
        (2, ["Severe.Money"]),
        (2, ["severe"]),
        (2, [None]),
        (2, [f"a.b{chr(97 + i % 26)}" for i in range(33)]),
        (3, "bad label"),
        (4, "triage.guessed"),
        (5, 1.5),
        (5, None),  # an answered model always gives its confidence
        (3, "rules-only"),  # rules only is exactly the outcome of no model
    ],
)
def test_the_database_refuses_a_class_out_of_shape(test_db: ScratchDb, change: tuple[int, object]) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _save(db, message("m1", **PLAIN))

    run(body())
    ids = run(_ids(test_db.app_url))
    with pytest.raises(asyncpg.CheckViolationError):
        run(_insert(test_db.app_url, ids["m1"], change))


def test_a_rules_only_class_has_no_confidence(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _save(db, message("m1", **PLAIN), message("m2", **PLAIN))

    run(body())
    ids = run(_ids(test_db.app_url))
    run(_insert(test_db.app_url, ids["m1"], (3, "rules-only"), (4, "triage.rules_only"), (5, None)))
    with pytest.raises(asyncpg.CheckViolationError):
        run(_insert(test_db.app_url, ids["m2"], (3, "rules-only"), (4, "triage.rules_only"), (5, 0.5)))


def test_a_class_cannot_point_at_an_email_over_the_wall(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _save(db, message("m1", **PLAIN))

    run(body())
    ids = run(_ids(test_db.app_url))
    with pytest.raises(asyncpg.ForeignKeyViolationError):  # its own workspace, someone else's email
        run(_insert(test_db.app_url, ids["m1"], workspace=OTHER_WORKSPACE))
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        run(_insert(test_db.app_url, uuid4()))


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE agentzaaheen.email_classifications SET class = 'L0'",
        "DELETE FROM agentzaaheen.email_classifications",
        "TRUNCATE agentzaaheen.email_classifications",
        "UPDATE agentzaaheen.email_classifications SET trust = 'trusted'",
    ],
)
def test_the_app_may_only_add_a_class(test_db: ScratchDb, statement: str) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _save(db, message("m1", **PLAIN))
            ids = await _ids(test_db.app_url)
            await EmailTriageRows(db.scoped(TENANT, PROJECT)).save(classified(ids["m1"]))

    run(body())
    conn_url = test_db.app_url

    async def attempt() -> None:
        conn = await connect_as(conn_url, TENANT, PROJECT)
        try:
            await conn.execute(statement)
        finally:
            await conn.close()

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        run(attempt())


def test_a_class_is_seen_only_inside_its_own_workspace_and_tenant(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _save(db, message("m1", **PLAIN))
            ids = await _ids(test_db.app_url)
            await EmailTriageRows(db.scoped(TENANT, PROJECT)).save(classified(ids["m1"]))

    run(body())

    async def count(tenant: UUID, workspace: UUID) -> int:
        conn = await connect_as(test_db.app_url, tenant, workspace)
        try:
            return int(await conn.fetchval("SELECT count(*) FROM agentzaaheen.email_classifications"))
        finally:
            await conn.close()

    assert run(count(TENANT, PROJECT)) == 1
    assert run(count(TENANT, OTHER_WORKSPACE)) == 0
    assert run(count(OTHER_TENANT, PROJECT)) == 0


# ---- the triage job and email.read over the real tables --------------------------------------------------


def test_triage_keeps_each_class_with_its_audits_in_one_go_and_only_once(test_db: ScratchDb) -> None:
    sent: list[tuple[str, str]] = []

    async def phone(title: str, words: str) -> None:
        sent.append((title, words))

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _save(
                db, message("m1", NOW - timedelta(hours=1), **PLAIN), message("m2", NOW, list_id=None)
            )  # m2: severe (an attachment, a failed DMARC); not bulk mail, which is always L0
            ledger = Ledger(db, TENANT)
            job = TriageJob(StoreTriage(db.scoped(TENANT), ledger), None, phone, clock=lambda: NOW)
            row = _job_row()
            assert await job.round(row, "shop") == 2
            assert await job.round(row, "shop") == 0
            counts = await EmailTriageRows(db.scoped(TENANT, PROJECT)).counts(NOW - timedelta(days=1))
            assert counts == {"L0": 0, "L1": 0, "L2": 0, "L3": 1, "L4": 1}  # rules only: unmatched is L3
            assert (await ledger.verify()).ok

    run(body())
    assert len(sent) == 1
    assert sent[0][1].startswith("Severe email waiting in ")

    async def audits() -> list[tuple[str, str, object]]:
        conn = await asyncpg.connect(test_db.admin_url)
        try:
            rows = await conn.fetch(
                "SELECT action, target_ref, details FROM agentzaaheen.audit_log"
                " WHERE action LIKE 'email.%' AND action <> 'email.connected' ORDER BY seq"
            )
            return [(r["action"], r["target_ref"], r["details"]) for r in rows]
        finally:
            await conn.close()

    found = run(audits())
    assert [a for a, _, _ in found] == [
        "email.classified",
        "email.escalated",
        "email.classified",
        "email.escalated",
    ]
    every = " ".join(str(d) for _, _, d in found)
    assert "customer@example.com" not in every
    assert "Order help" not in every
    assert all(str(ref).startswith("email:") for _, ref, _ in found)
    model = run(_raw_model(test_db.admin_url))
    assert model == {RULES_ONLY}


async def _raw_model(url: str) -> set[str]:
    conn = await asyncpg.connect(url)
    try:
        return {r["model"] for r in await conn.fetch("SELECT model FROM agentzaaheen.email_classifications")}
    finally:
        await conn.close()


def test_email_read_hands_an_agent_its_own_workspaces_emails(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _save(db, message("m1", **PLAIN))

            async def database() -> Database:
                return db

            shop = WorkspaceRow(PROJECT, "shop", "Shop")
            other = WorkspaceRow(OTHER_WORKSPACE, "other", "Other")
            reads = EmailReads(database, TENANT, {PROJECT: shop, OTHER_WORKSPACE: other}.get)
            mine = await (await reads.tools_for(PROJECT)).runs["email.read"]({}, None)
            assert "Subject: Order help" in mine
            assert "from a sender at example.com" in mine
            theirs = await (await reads.tools_for(OTHER_WORKSPACE)).runs["email.read"]({}, None)
            assert theirs == "No emails are stored for this project yet."

    run(body())


def test_a_class_for_an_email_that_does_not_exist_is_refused_by_the_store(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            triage = Triage(MailClass.L3, "other", (), RULES_ONLY, ModelOutcome.NO_MODEL)
            store = StoreTriage(db.scoped(TENANT), Ledger(db, TENANT))
            with pytest.raises(StoreError):
                await store.save(_job_row(), uuid4(), triage, NOW)

    run(body())
