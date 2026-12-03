"""The message board's store (migration 0028, F14 slice 1): saved with a run's end, read newest first.

Append-only: the app may add and read, never change or remove a message. The database refuses a
message that is not a request or discussion, too long, or written by anyone but an agent's run or
the Chairman. Walls (another workspace sees nothing) are in ``test_store_walls``.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.store import Board, BoardKind, BoardMessage, Records
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_store_records import NOW, PROJECT, TENANT, run_record

AGENT = UUID("00000000-0000-4000-8000-0000000000a7")


def board_post(
    run_id: UUID, body: str = "Could Monitoring watch the status page?", minutes: int = 0
) -> BoardMessage:
    """One agent's message, from run ``run_id``, in tenant ``TENANT``, workspace ``PROJECT``."""
    return BoardMessage(
        id=uuid4(),
        tenant_id=TENANT,
        project_id=PROJECT,
        author=f"agent:{AGENT}",
        role="research-competitors",
        run_id=run_id,
        kind=BoardKind.REQUEST,
        body=body,
        posted_at=NOW + timedelta(minutes=minutes),
    )


@pytest.fixture(autouse=True)
def _workspace(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.admin_url, TENANT, PROJECT))


def test_messages_are_saved_with_the_runs_end_and_read_newest_first(test_db: ScratchDb) -> None:
    async def body() -> list[BoardMessage]:
        async with open_db(test_db.app_url) as db:
            here = db.scoped(TENANT, PROJECT)
            for minutes in (0, 1, 2):
                ended = run_record()
                await Records(here).end_run(
                    ended, [], messages=[board_post(ended.id, f"note {minutes}", minutes)]
                )
            return await Board(here).newest(2)

    newest = run(body())
    assert [m.body for m in newest] == ["note 2", "note 1"]
    assert newest[0].kind is BoardKind.REQUEST
    assert newest[0].posted_at == NOW + timedelta(minutes=2)


def test_a_message_must_name_the_run_it_came_from(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ended = run_record()
            await Records(db.scoped(TENANT, PROJECT)).end_run(ended, [], messages=[board_post(uuid4())])

    with pytest.raises(ValueError, match="must name the run"):
        run(body())


def test_reading_asks_for_a_sensible_number(test_db: ScratchDb) -> None:
    async def body(limit: int) -> None:
        async with open_db(test_db.app_url) as db:
            await Board(db.scoped(TENANT, PROJECT)).newest(limit)

    for limit in (0, 51):
        with pytest.raises(ValueError, match="read 1 to 50"):
            run(body(limit))


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE agentzaaheen.board_messages SET body = 'changed'",
        "DELETE FROM agentzaaheen.board_messages",
    ],
)
def test_the_app_can_never_change_or_remove_a_message(test_db: ScratchDb, sql: str) -> None:
    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT, PROJECT)
        try:
            await conn.execute(sql)
        finally:
            await conn.close()

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        run(body())


_INSERT = """
INSERT INTO agentzaaheen.board_messages
    (id, tenant_id, project_id, author, role, run_id, kind, body, posted_at, channel, thread_id)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, now(), 'project', $1)
"""


@pytest.mark.parametrize(
    ("author", "role", "with_run", "kind", "text"),
    [
        (f"agent:{AGENT}", "monitoring", True, "order", "Do it now."),  # never an order
        (f"agent:{AGENT}", "monitoring", True, "request", ""),  # never empty
        (f"agent:{AGENT}", "monitoring", True, "request", "x" * 1001),  # short
        (f"agent:{AGENT}", "monitoring", False, "request", "No run."),  # an agent writes from a run
        (f"agent:{AGENT}", None, True, "request", "No role."),  # and names its role
        ("user:chairman", None, True, "request", "A run."),  # the Chairman has no run
        ("system:runner", None, False, "request", "Who?"),  # nobody else writes
        (f"agent:{AGENT}", "Not A Role", True, "request", "Odd role."),
    ],
)
def test_the_database_refuses_a_message_written_around_the_code(  # one row's fields
    test_db: ScratchDb, author: str, role: str | None, with_run: bool, kind: str, text: str
) -> None:
    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT, PROJECT)
        try:
            run_id = uuid4() if with_run else None
            await conn.execute(_INSERT, uuid4(), TENANT, PROJECT, author, role, run_id, kind, text)
        finally:
            await conn.close()

    with pytest.raises(asyncpg.CheckViolationError):
        run(body())


def test_the_chairman_may_have_a_message_without_a_run(test_db: ScratchDb) -> None:
    async def body() -> list[BoardMessage]:
        conn = await connect_as(test_db.app_url, TENANT, PROJECT)
        try:
            await conn.execute(
                _INSERT, uuid4(), TENANT, PROJECT, "user:chairman", None, None, "discussion", "Hi."
            )
        finally:
            await conn.close()
        async with open_db(test_db.app_url) as db:
            return await Board(db.scoped(TENANT, PROJECT)).newest()

    (only,) = run(body())
    assert (only.author, only.run_id, only.role) == ("user:chairman", None, None)
