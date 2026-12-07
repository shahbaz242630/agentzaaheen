"""Each email's Reply-To and each workspace's triage lists, on a real database (migration 0047, ADR-045 E3).

The Reply-To is kept with the email (the first address and a flag), never changed by
the app, and read by triage; the lists are kept behind the workspace wall, to their
shapes, changed only by compare and swap with their audit entry, never deleted by the
app, read by triage at each round, and deleted with the workspace. Every address is
example.com and made up here.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import asyncpg
import pytest

from agentzaaheen.core.policy import Ledger, Principal
from agentzaaheen.core.policy.email_settings import EmailSettingsControl, SettingsVerdict
from agentzaaheen.core.runner.email_triage import StoreTriage, TriageJob
from agentzaaheen.core.sdk.email_triage import clean_lists
from agentzaaheen.core.store import Database
from agentzaaheen.core.store.email import EmailMessages
from agentzaaheen.core.store.email_settings import EmailSettingsRows, TriageListsRow
from agentzaaheen.core.store.email_triage import EmailTriageRows
from tests.fixtures.principals import ADMIN, OWNER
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
LISTS = TriageListsRow(("vip@example.com",), ("thanks",), ("ar", "en"), OWNER.actor, NOW)


async def _save(db: Database, *emails: Any) -> None:
    await EmailMessages(db.scoped(TENANT, PROJECT)).save_poll(
        "gmail", list(emails), history_id=None, code="email.read_ok", at=NOW, audit=None
    )


async def _as_app(url: str, statement: str, *args: object, workspace: UUID = PROJECT) -> object:
    conn = await connect_as(url, TENANT, workspace)
    try:
        return await conn.fetchval(statement, *args)
    finally:
        await conn.close()


# ---- the Reply-To ----------------------------------------------------------------------------------------


def test_the_reply_to_is_kept_with_the_email_and_read_by_triage(test_db: ScratchDb) -> None:
    async def body() -> list[tuple[str | None, str | None]]:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _save(
                db,
                message("m1", NOW - timedelta(hours=2), **PLAIN),
                message("m2", NOW - timedelta(hours=1), reply_to="elsewhere@example.net", **PLAIN),
                message("m3", NOW, reply_to="customer@example.com", reply_to_flag="several", **PLAIN),
            )
            waiting = await EmailTriageRows(db.scoped(TENANT, PROJECT)).waiting("gmail")
            return [(w.reply_to, w.reply_to_flag) for w in waiting]

    assert run(body()) == [
        (None, None),
        ("elsewhere@example.net", None),
        ("customer@example.com", "several"),
    ]


@pytest.mark.parametrize(
    ("reply_to", "flag"),
    [
        ("not an address", None),
        ("a@example.com", "unreadable"),  # unreadable has no address
        (None, "several"),  # several keep the first
        ("a@example.com", "many"),
    ],
)
def test_the_database_keeps_a_reply_to_to_its_shape(
    test_db: ScratchDb, reply_to: str | None, flag: str | None
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _save(db, message("m1", **PLAIN))

    run(body())
    with pytest.raises(asyncpg.CheckViolationError):
        run(_insert_email(test_db.app_url, reply_to, flag))


async def _insert_email(url: str, reply_to: str | None, flag: str | None) -> None:
    conn = await connect_as(url, TENANT, PROJECT)
    try:
        await conn.execute(
            "INSERT INTO agentzaaheen.email_messages (id, tenant_id, project_id, connector,"
            " provider_message_id,"
            " provider_thread_id, received_at, fetched_at, sender, subject, body, body_cut, body_expires_at,"
            " attachments, spf, dkim, dmarc, reply_to, reply_to_flag)"
            " VALUES (gen_random_uuid(), $1, $2, 'gmail', 'odd1', 't1', $3::timestamptz, $3,"
            " 'a@example.com', 's', 'b', false, $3::timestamptz + interval '30 days', '[]'::jsonb,"
            " 'pass', 'pass', 'pass', $4, $5)",
            TENANT,
            PROJECT,
            NOW,
            reply_to,
            flag,
        )
    finally:
        await conn.close()


def test_the_app_never_changes_a_kept_reply_to(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await _save(db, message("m1", reply_to="elsewhere@example.net", **PLAIN))

    run(body())
    for statement in (
        "UPDATE agentzaaheen.email_messages SET reply_to = NULL",
        "UPDATE agentzaaheen.email_messages SET reply_to_flag = 'several'",
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            run(_as_app(test_db.app_url, statement))


# ---- the lists -------------------------------------------------------------------------------------------


def test_lists_are_kept_read_and_changed_only_on_what_was_judged(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            rows = EmailSettingsRows(db.scoped(TENANT, PROJECT))
            assert await rows.get() is None
            assert await rows.save(LISTS, before=None)
            assert not await rows.save(LISTS, before=None)  # a first save once only
            kept = await rows.get()
            assert kept == LISTS
            newer = replace(LISTS, vip_senders=(), changed_at=NOW + timedelta(minutes=1), step_up_at=NOW)
            stale = replace(LISTS, routine_categories=())
            assert not await rows.save(newer, before=stale)  # judged against lists that are not there
            assert await rows.get() == LISTS
            assert await rows.save(newer, before=kept)
            assert await rows.get() == newer

    run(body())


def test_lists_are_seen_only_inside_their_own_workspace_and_tenant(test_db: ScratchDb) -> None:
    async def body() -> tuple[object, object, object]:
        async with open_db(test_db.app_url) as db:
            await EmailSettingsRows(db.scoped(TENANT, PROJECT)).save(LISTS, before=None)
            here = await EmailSettingsRows(db.scoped(TENANT, PROJECT)).get()
            next_door = await EmailSettingsRows(db.scoped(TENANT, OTHER_WORKSPACE)).get()
            stranger = await EmailSettingsRows(db.scoped(OTHER_TENANT, PROJECT)).get()
            return here, next_door, stranger

    here, next_door, stranger = run(body())
    assert (here, next_door, stranger) == (LISTS, None, None)


_ADD = (
    "INSERT INTO agentzaaheen.email_triage_settings (tenant_id, project_id, vip_senders, routine_categories,"
    " languages, changed_by, changed_at) VALUES ($1, $2, $3, $4, $5, $6, $7)"
)


@pytest.mark.parametrize(
    ("vips", "routine", "languages"),
    [
        (["two words@example.com"], [], ["en"]),
        (["a@b@example.com"], [], ["en"]),
        (["a,b@example.com"], [], ["en"]),
        (["no-at-sign"], [], ["en"]),
        ([None], [], ["en"]),
        ([f"p{i}@example.com" for i in range(201)], [], ["en"]),
        ([], ["money"], ["en"]),  # a severe category is never routine
        ([], ["vip"], ["en"]),
        ([], [], []),  # at least one language
        ([], [], ["eng"]),
        ([], [], ["EN"]),
        ([], [], [f"{a}{b}" for a in "ab" for b in "abcdefghijk"]),  # more than 20
    ],
)
def test_the_database_keeps_lists_to_their_shape(
    test_db: ScratchDb, vips: list[str | None], routine: list[str], languages: list[str]
) -> None:
    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT, PROJECT)
        try:
            await conn.execute(_ADD, TENANT, PROJECT, vips, routine, languages, OWNER.actor, NOW)
        finally:
            await conn.close()

    with pytest.raises(asyncpg.CheckViolationError):
        run(body())


def test_lists_at_their_limits_are_kept(test_db: ScratchDb) -> None:
    vips = sorted(f"p{i}@example.com" for i in range(200))
    routine = sorted(["how_to", "account", "billing", "bug", "feedback", "thanks", "sales", "other"])
    languages = sorted(f"{a}{b}" for a in "ab" for b in "abcdefghij")
    full = TriageListsRow(tuple(vips), tuple(routine), tuple(languages), OWNER.actor, NOW)

    async def body() -> TriageListsRow | None:
        async with open_db(test_db.app_url) as db:
            rows = EmailSettingsRows(db.scoped(TENANT, PROJECT))
            await rows.save(full, before=None)
            return await rows.get()

    assert run(body()) == full


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM agentzaaheen.email_triage_settings",
        "TRUNCATE agentzaaheen.email_triage_settings",
        "UPDATE agentzaaheen.email_triage_settings SET tenant_id = gen_random_uuid()",
        "UPDATE agentzaaheen.email_triage_settings SET project_id = gen_random_uuid()",
    ],
)
def test_the_app_never_deletes_lists_or_moves_them(test_db: ScratchDb, statement: str) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await EmailSettingsRows(db.scoped(TENANT, PROJECT)).save(LISTS, before=None)

    run(body())
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        run(_as_app(test_db.app_url, statement))


# ---- triage and the policy over the real lists ---------------------------------------------------------


def test_triage_reads_the_workspaces_lists_at_each_round(test_db: ScratchDb) -> None:
    async def body() -> list[tuple[str, tuple[str, ...]]]:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            vip = dict(PLAIN, sender="vip@example.com")
            await _save(db, message("m1", NOW - timedelta(hours=1), **vip), message("m2", NOW, **PLAIN))
            await EmailSettingsRows(db.scoped(TENANT, PROJECT)).save(LISTS, before=None)
            job = TriageJob(StoreTriage(db.scoped(TENANT), Ledger(db, TENANT)), None, None, clock=lambda: NOW)
            await job.round(replace(connection_row(), tenant_id=TENANT, project_id=PROJECT), "shop")
            conn = await connect_as(test_db.app_url, TENANT, PROJECT)
            try:
                rows = await conn.fetch(
                    "SELECT m.provider_message_id, c.rule_ids FROM agentzaaheen.email_classifications c"
                    " JOIN agentzaaheen.email_messages m ON m.id = c.message_id"
                    " ORDER BY m.provider_message_id"
                )
            finally:
                await conn.close()
            return [(r["provider_message_id"], tuple(r["rule_ids"])) for r in rows]

    assert run(body()) == [("m1", ("high.vip",)), ("m2", ())]  # English and Arabic: no language guess


class _Passkeys:
    async def step_up_options(self, purpose: str) -> dict[str, object]:
        return {"challenge": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> Any:
        return NOW - timedelta(seconds=5)


def test_the_policy_saves_with_its_audit_and_lowering_needs_the_passkey(test_db: ScratchDb) -> None:
    async def body() -> list[tuple[str, str]]:
        async with open_db(test_db.app_url) as db:
            control = EmailSettingsControl(db, TENANT, passkeys=_Passkeys(), clock=lambda: NOW)
            stricter = clean_lists(["vip@example.com"], [], ["en"])
            assert await control.change(PROJECT, stricter, None, principal=ADMIN) is SettingsVerdict.SAVED
            looser = clean_lists(["vip@example.com"], ["thanks"], ["en"])
            assert (
                await control.change(PROJECT, looser, None, principal=ADMIN) is SettingsVerdict.NEEDS_PASSKEY
            )
            signed = await control.change(PROJECT, looser, {"id": "s"}, principal=ADMIN)
            assert signed is SettingsVerdict.SAVED
            kept = await EmailSettingsRows(db.scoped(TENANT, PROJECT)).get()
            assert kept is not None
            assert (kept.routine_categories, kept.step_up_at) == (("thanks",), NOW - timedelta(seconds=5))
            assert (await Ledger(db, TENANT).verify()).ok
            conn = await connect_as(test_db.app_url, TENANT, PROJECT)
            try:
                rows = await conn.fetch(
                    "SELECT action, reason_code, details::text AS shown FROM agentzaaheen.audit_log"
                    " WHERE action = 'email_settings.change' ORDER BY seq"
                )
            finally:
                await conn.close()
            assert all("vip@example.com" not in r["shown"] for r in rows)  # counts only, never an address
            return [(r["action"], r["reason_code"]) for r in rows]

    assert run(body()) == [
        ("email_settings.change", "email_settings.saved"),
        ("email_settings.change", "email_settings.saved"),
    ]
