"""The demo seed tool on a real database: a made-up project that teaches one lesson, and nothing else touched.

- Seeding makes the project, keeps the made-up emails, sorts them by the real triage rules, marks the
  supplier's offers Not important on separate days and runs the lessons round: one candidate lesson waits.
- The invoice email asking to pay new bank details is L4, is never marked and is never a lesson's evidence.
- A project the tool did not make is refused, and nothing in it changes; a run again reuses its own project.
- ``--remove`` archives and erases it through the normal rules; its address stays used (and refused).

Every address here is on example.com, example.org or example.net; the company is made up.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import asyncpg
import pytest
from pydantic import SecretStr

from agentzaaheen.core.policy import Channel
from agentzaaheen.core.policy.lessons import LessonDesk
from agentzaaheen.core.policy.workspaces import LifecycleVerdict, WorkspaceControl
from agentzaaheen.core.store import (
    AuditRows,
    Database,
    StoreError,
    StoreErrorCode,
    UserRows,
    WorkspaceRow,
    WorkspaceRows,
)
from agentzaaheen.core.store.lessons import Lessons
from tests.fixtures.principals import ADMIN, OWNER, OWNER_ID
from tests.integration.conftest import ScratchDb, connect_as, open_db, run
from tests.unit.test_log_door_lines import lines
from tools import demo_seed, server_core
from tools.demo_seed import DemoSeed, Refused, person_of, planned

TENANT = UUID("d3d3d3d3-0000-4000-8000-000000000001")
REAL = UUID("d3d3d3d3-0000-4000-8000-0000000000aa")
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
COMPANY = "Made-up Gift Shop"


class Ticking:
    """A clock that moves on a little at each look, as a real one does (two step-ups never share a time)."""

    def __init__(self, at: datetime = NOW) -> None:
        self.at = at

    def __call__(self) -> datetime:
        self.at += timedelta(milliseconds=1)
        return self.at


@pytest.fixture(autouse=True)
def _tenant(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            rows = WorkspaceRows(db.scoped(TENANT))
            await rows.add_tenant("Test tenant")
            await rows.add(WorkspaceRow(workspace_id=REAL, slug="real-shop", name="Real shop"))
            await UserRows(db.scoped(TENANT)).add_owner(OWNER_ID, "Test Owner", by="system:identity", at=NOW)

    run(body())


async def _rows(test_db: ScratchDb, sql: str, workspace: UUID, *args: object) -> list[asyncpg.Record]:
    conn = await connect_as(test_db.app_url, TENANT, workspace)
    try:
        return await conn.fetch(sql, workspace, *args)
    finally:
        await conn.close()


_EMAILS = """
SELECT m.id, m.provider_message_id, c.class AS mail_class, c.category, c.rule_ids, k.mark,
    k.marked_at
FROM agentzaaheen.email_messages AS m
LEFT JOIN agentzaaheen.email_classifications AS c ON c.project_id = m.project_id AND c.message_id = m.id
LEFT JOIN agentzaaheen.email_marks AS k ON k.project_id = m.project_id AND k.message_id = m.id
WHERE m.project_id = $1
"""


def test_the_made_up_inbox_uses_example_domains_and_no_amounts() -> None:
    inbox = planned(COMPANY, NOW, 5)
    assert [p.message.received_at for p in inbox] == sorted(p.message.received_at for p in inbox)
    domains = {p.message.sender.rpartition("@")[2] for p in inbox}
    domains |= {p.message.reply_to.rpartition("@")[2] for p in inbox if p.message.reply_to}
    assert all(
        d.split(".")[-2:] in (["example", "com"], ["example", "org"], ["example", "net"]) for d in domains
    )
    assert not any(ch.isdigit() for p in inbox for ch in p.message.subject + p.message.body)
    marked = sorted(p.marked_at for p in inbox if p.marked_at is not None)
    assert len(marked) == demo_seed.OFFERS
    assert len({m.date() for m in marked}) >= 2
    assert all(m < NOW for m in marked)
    assert demo_seed.utc_now().tzinfo is UTC


def test_seeding_teaches_one_lesson_and_the_severe_email_stays_severe(
    test_db: ScratchDb, capsys: pytest.CaptureFixture[str]
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            clock = Ticking()
            seed = DemoSeed(db, TENANT, await person_of(db, TENANT, None), clock=clock)
            done = await seed.seed("made-up-shop", f"  {COMPANY} ", 5)
            assert (done.created, done.emails, done.clicks, done.proposed) == (True, 11, 4, 1)
            assert (done.workspace.slug, done.workspace.name) == ("made-up-shop", COMPANY)
            ws = done.workspace.workspace_id

            emails = {r["provider_message_id"]: r for r in await _rows(test_db, _EMAILS, ws)}
            bank = emails["demo-bank-change"]
            assert (bank["mail_class"], bank["category"], bank["mark"]) == ("L4", "money", None)
            assert "severe.money" in bank["rule_ids"]
            assert {emails[f"demo-letter-{n}"]["mail_class"] for n in (1, 2)} == {"L0"}
            assert {emails[f"demo-question-{n}"]["mail_class"] for n in (1, 2, 3)} == {"L3"}
            offers = [emails[f"demo-offer-{n}"] for n in range(demo_seed.OFFERS)]
            assert {(o["mail_class"], o["mark"]) for o in offers} == {("L3", "not_important")}
            assert len({o["marked_at"].date() for o in offers}) >= 2

            lessons = await LessonDesk(_opened(db), TENANT, clock=clock).listed(ws, OWNER)
            assert lessons is not None
            (lesson,) = lessons
            assert (lesson.status, lesson.clicks, lesson.sender_domain) == (
                "candidate",
                4,
                "offers.example.org",
            )
            evidence = {e.message_id for e in await Lessons(db.scoped(TENANT, ws)).evidence(lesson.id)}
            assert evidence == {o["id"] for o in offers}
            assert bank["id"] not in evidence

            actions = [r.action for r in await AuditRows(db.scoped(TENANT)).all_rows() if r.project_id == ws]
            assert actions[0] == "workspaces.add"
            for action in ("demo_seed.email_added", "email.classified", "email.marked", "lesson.proposed"):
                assert action in actions
            assert actions[-1] == "demo_seed.seeded"

            again = await seed.seed("made-up-shop", COMPANY, 5)  # its own project: reused, nothing doubled
            assert (again.created, again.emails, again.clicks, again.proposed) == (False, 0, 0, 0)

    run(body())
    (filled, _) = lines(capsys, "demo_seed_filled")
    assert filled["what"].startswith("The demo seed tool put 11 made-up email(s) in project made-up-shop")


def _opened(db: Database) -> Callable[[], Awaitable[Database]]:
    async def opened() -> Database:
        return db

    return opened


def test_a_project_it_did_not_make_is_refused_and_untouched(
    test_db: ScratchDb, capsys: pytest.CaptureFixture[str]
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            seed = DemoSeed(db, TENANT, await person_of(db, TENANT, OWNER_ID), clock=Ticking())
            for call in (seed.seed("real-shop", COMPANY, 5), seed.remove("real-shop")):
                with pytest.raises(Refused) as refused:
                    await call
                assert refused.value.code == "demo_seed.not_ours"
            assert await _rows(test_db, _EMAILS, REAL) == []
            assert [w.slug for w in await WorkspaceRows(db.scoped(TENANT)).workspaces()] == ["real-shop"]
            for slug, company, days, code in (
                ("Not An Address", COMPANY, 5, "demo_seed.bad_address"),
                ("demo", "x" * 81, 5, "demo_seed.bad_name"),
                ("demo", COMPANY, 1, "demo_seed.bad_days"),
                ("demo", COMPANY, 8, "demo_seed.bad_days"),
            ):
                with pytest.raises(Refused) as refused:
                    await seed.seed(slug, company, days)
                assert refused.value.code == code
            with pytest.raises(Refused) as refused:
                await seed.remove("never-made")
            assert refused.value.code == "demo_seed.not_ours"

    run(body())
    said = lines(capsys, "demo_seed_refused")
    assert (
        said[0]["what"]
        == "The demo seed tool refused project real-shop (demo_seed.not_ours); nothing was changed."
    )


def test_remove_archives_and_erases_it_and_its_address_stays_used(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            seed = DemoSeed(db, TENANT, await person_of(db, TENANT, None), clock=Ticking())
            ws = (await seed.seed("made-up-shop", COMPANY, 2)).workspace.workspace_id
            assert await seed.remove("made-up-shop") is LifecycleVerdict.DONE
            rows = WorkspaceRows(db.scoped(TENANT))
            assert [w.slug for w in await rows.workspaces()] == ["real-shop"]
            assert await rows.archived() == []
            assert await _rows(test_db, _EMAILS, ws) == []  # erased for good
            audit = [r for r in await AuditRows(db.scoped(TENANT)).all_rows() if r.project_id == ws]
            assert [r.action for r in audit[-3:]] == [
                "workspaces.archive",
                "workspaces.erase",
                "demo_seed.removed",
            ]
            assert audit[-1].details == {
                "via": "terminal", "passkey": False, "archive": "workspaces.done", "erase": "workspaces.done",
            }  # fmt: skip
            with pytest.raises(Refused) as refused:  # an address is never used again
                await seed.seed("made-up-shop", COMPANY, 2)
            assert refused.value.code == "demo_seed.not_ours"

    run(body())


def test_an_archived_demo_is_erased_and_never_seeded(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            clock = Ticking()
            person = await person_of(db, TENANT, None)
            seed = DemoSeed(db, TENANT, person, clock=clock)
            ws = (await seed.seed("made-up-shop", COMPANY, 2)).workspace.workspace_id
            control = WorkspaceControl(db, TENANT, clock)
            archived = await control.archive(
                ws, principal=person, channel=Channel.DASHBOARD, step_up_at=clock()
            )
            assert archived.verdict is LifecycleVerdict.DONE
            with pytest.raises(Refused) as refused:
                await seed.seed("made-up-shop", COMPANY, 2)
            assert refused.value.code == "demo_seed.archived"
            assert await seed.remove("made-up-shop") is LifecycleVerdict.DONE

    run(body())


def test_only_an_owner_of_the_whole_tenant_runs_it(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            assert (await person_of(db, TENANT, OWNER_ID)).user_id == OWNER_ID
            assert ADMIN.user_id is not None
            for user in (ADMIN.user_id, UUID(int=99)):
                with pytest.raises(Refused) as refused:
                    await person_of(db, TENANT, user)
                assert refused.value.code == "demo_seed.not_owner"

    run(body())


# ---- the command line -------------------------------------------------------------------------------------


def _main(test_db: ScratchDb, *argv: str) -> int:
    async def the_test_db() -> SecretStr:
        return SecretStr(test_db.app_url)

    return demo_seed.main(list(argv), prepare=the_test_db, clock=Ticking(), tenant=TENANT, environ={})


def test_the_command_seeds_removes_and_says_so(
    test_db: ScratchDb, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _main(test_db, "--workspace", "made-up-shop", "--company", COMPANY, "--days", "3") == 0
    out = capsys.readouterr().out
    assert "made the demo project made-up-shop" in out
    assert "11 new made-up email(s), 4 Not important click(s); the lessons round proposed 1 lesson(s)" in out
    assert _main(test_db, "--workspace", "real-shop", "--company", COMPANY) == 1
    assert "refused (demo_seed.not_ours)" in capsys.readouterr().out
    assert _main(test_db, "--workspace", "made-up-shop", "--remove") == 0
    assert "was archived and erased" in capsys.readouterr().out


def test_the_command_says_why_it_did_not_start(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    async def no_db() -> SecretStr | None:
        return None

    assert demo_seed.main(["--workspace", "demo"], prepare=no_db) == 1
    assert "give the made-up company's name" in capsys.readouterr().out
    assert demo_seed.main(["--workspace", "demo", "--company", COMPANY], prepare=no_db) == 1
    assert "laptop database is not running" in capsys.readouterr().out
    argv = ["--workspace", "demo", "--remove", "--from-credentials"]
    assert demo_seed.main(argv, environ={}) == 1
    assert "no credentials from systemd" in capsys.readouterr().out
    (tmp_path / server_core.DB_PASSWORD).write_text("", encoding="utf-8")
    assert demo_seed.main(argv, environ={server_core.CREDENTIALS: str(tmp_path)}) == 1
    assert f"the credential {server_core.DB_PASSWORD} is missing" in capsys.readouterr().out


def test_from_credentials_uses_the_servers_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / server_core.DB_PASSWORD).write_text("pw", encoding="utf-8")
    asked: list[str] = []

    async def set_up(admin: str) -> SecretStr:
        asked.append(admin)
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    argv = ["--workspace", "demo", "--remove", "--from-credentials"]
    assert demo_seed.main(argv, environ={server_core.CREDENTIALS: str(tmp_path)}, set_up=set_up) == 1
    assert asked == [server_core.admin_url("pw")]
    assert "the database could not be used (store.unavailable)" in capsys.readouterr().out


def test_the_command_says_when_erasing_did_not_happen(
    monkeypatch: pytest.MonkeyPatch, test_db: ScratchDb, capsys: pytest.CaptureFixture[str]
) -> None:
    async def refused_erase(self: DemoSeed, slug: str) -> LifecycleVerdict:
        return LifecycleVerdict.NOT_ARCHIVED

    monkeypatch.setattr(DemoSeed, "remove", refused_erase)
    assert _main(test_db, "--workspace", "made-up-shop", "--remove") == 1
    assert "made-up-shop could not be erased (workspaces.not_archived)" in capsys.readouterr().out
