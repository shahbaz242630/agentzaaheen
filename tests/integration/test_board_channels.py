"""Message-board channels, threads and the turn limit, in the real database and the runner (F14 slice 2a).

ADR-038: an agent reads only its own channels and ``help``; Claude-based heads never read a
customer-side message; a thread closes to agents after 10 messages or 24 hours and the
Chairman's message reopens it; the database keeps these rules even if the code above it does not.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.policy import AgentControl, AgentVerdict
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.runner import AgentResult, Runner, RunReport, RunTicket
from agentzaaheen.core.runner.agent import MessageDraft
from agentzaaheen.core.sdk import RunOutcome
from agentzaaheen.core.store import (
    MIGRATIONS,
    Board,
    BoardChannel,
    BoardKind,
    BoardMessage,
    Database,
    Records,
    migrate,
)
from tests.fixtures.principals import OWNER
from tests.integration.conftest import (
    ScratchDb,
    Server,
    add_workspaces,
    connect_as,
    drop_database,
    empty_database,
    open_db,
    run,
)
from tests.integration.test_policy_agents import ME
from tests.integration.test_runner import (
    EVA,
    NOW,
    TENANT,
    TOOLS,
    ZAAHEEN,
    Clock,
    FakeAgent,
    _audit,
    _hello,
    found,
)
from tests.unit.test_registry_roles import TEST_TOOLS

NL = chr(10)
CHAIRMAN = OWNER.actor  # the person who posts, by id (ADR-042)


def _write_pack(root: Path, role: str, reports_to: str, model: str) -> None:
    folder = root / role
    folder.mkdir(parents=True)
    card = NL.join(
        [
            f"# {role}",
            "",
            "| | |",
            "|---|---|",
            "| **Held by** | AI agent |",
            "| **Highest permission** | Read |",
            f"| **Reports to** | {reports_to} |",
            f"| **Model** | {model} |",
            f"| **Tools** | {TEST_TOOLS} |",
            "",
            "## Mission",
            "Do one job.",
            "",
        ]
    )
    (folder / "ROLE.md").write_text(card, encoding="utf-8")
    (folder / "authority.md").write_text("# Authority\n\nOnly read.\n", encoding="utf-8")


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, EVA, ZAAHEEN))


@pytest.fixture
def library(tmp_path: Path) -> RoleLibrary:
    _write_pack(tmp_path, "monitoring", "Head of Engineering", "Code, no AI (Tier 0)")
    _write_pack(
        tmp_path, "customer-support", "Head of Customers", "**Local model only.** It reads customer emails"
    )
    _write_pack(tmp_path, "head-of-engineering", "CEO only", "Claude Opus 5.5, medium effort")
    _write_pack(tmp_path, "sales", "CMO", "Local open-source model")
    _write_pack(tmp_path, "project-lead", "CEO", "Local open-source model")  # a local board seat
    return load_roles(tmp_path)


async def _give(db: Database, library: RoleLibrary, *roles: str) -> dict[str, UUID]:
    """Eva's agents for ``roles``, switched on."""
    rules = AgentControl(db, TENANT, library, lambda: NOW)
    await rules.set_workspace(EVA, enabled=True, cap_minor=1000, **ME, step_up_at=_hello(1))
    for role in roles:
        assert await rules.give(EVA, role, **ME) is AgentVerdict.DONE
    ids = {v.agent.role_id: v.agent.agent_id for v in (await rules.view(EVA)).agents}
    for n, agent in enumerate(ids.values(), start=2):
        await rules.set_agent(EVA, agent, enabled=True, cap_minor=500, **ME, step_up_at=_hello(n))
    return ids


def _runner(db: Database, library: RoleLibrary, clock: Clock | None = None) -> Runner:
    tick = clock or Clock()
    return Runner(db, TENANT, AgentControl(db, TENANT, library, tick), TOOLS, tick)


def _agent(role: str, *posts: MessageDraft) -> FakeAgent:
    return FakeAgent(role_id=role, answer=AgentResult(findings=(found(),), messages=posts))


_RAW = """
INSERT INTO agentzaaheen.board_messages
    (id, tenant_id, project_id, author, role, run_id, kind, body, posted_at, channel, thread_id,
    customer_side)
VALUES ($1, $2, $3, $4, $5, $6, 'discussion', $7, $8, $9, $10, $11)
"""


async def _raw(  # each is a separate field of the row
    url: str,
    *,
    body: str = "hello",
    channel: str = "project",
    thread: UUID | None = None,
    at: datetime = NOW,
    chairman: bool = False,
    customer_side: bool = False,
    workspace: UUID = EVA,
    by: str = "",
) -> UUID:
    """One message written straight into the table, as the app role (around the runner)."""
    message_id = uuid4()
    by = by or ("customer-support" if customer_side else "monitoring")
    author, role, run_id = (CHAIRMAN, None, None) if chairman else (f"agent:{uuid4()}", by, uuid4())
    conn = await connect_as(url, TENANT, workspace)
    try:
        await conn.execute(
            _RAW,
            message_id,
            TENANT,
            workspace,
            author,
            role,
            run_id,
            body,
            at,
            channel,
            thread or message_id,
            customer_side,
        )
    finally:
        await conn.close()
    return message_id


async def _all(db: Database) -> list[BoardMessage]:
    return await Board(db.scoped(TENANT, EVA)).newest(50, now=NOW)


# ---- who reads what


def test_each_agent_reads_only_its_own_channels_and_claude_never_reads_customer_side(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    for channel in ("project", "help", "team-engineering", "team-customers", "team-growth", "board"):
        run(_raw(test_db.app_url, body=channel, channel=channel))
    run(_raw(test_db.app_url, body="customer-side help", channel="help", customer_side=True))
    agents = {
        role: FakeAgent(role_id=role) for role in ("monitoring", "head-of-engineering", "customer-support")
    }

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ids = await _give(db, library, *agents)
            for role, agent in agents.items():
                await _runner(db, library).run(EVA, ids[role], agent)

    run(body())

    def bodies(role: str) -> set[str]:
        ticket: RunTicket = agents[role].tickets[0]
        return {m.body for m in ticket.board}

    assert bodies("monitoring") == {"project", "help", "team-engineering", "customer-side help"}
    assert bodies("head-of-engineering") == {"project", "help", "team-engineering", "board"}  # Claude
    assert bodies("customer-support") == {"project", "help", "team-customers", "customer-side help"}


def test_customer_work_is_marked_customer_side_and_so_is_every_answer_in_its_thread(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def body() -> tuple[list[BoardMessage], RunReport]:
        async with open_db(test_db.app_url) as db:
            ids = await _give(db, library, "customer-support", "monitoring", "head-of-engineering")
            ask = _agent("customer-support", MessageDraft(channel=BoardChannel.HELP, body="Is sign-in down?"))
            await _runner(db, library).run(EVA, ids["customer-support"], ask)
            (shown,) = [m for m in await _all(db) if m.channel is BoardChannel.HELP]
            answer = _agent("monitoring", MessageDraft(body="It is up.", reply_to=shown.id))
            await _runner(db, library).run(EVA, ids["monitoring"], answer)
            head = FakeAgent(role_id="head-of-engineering", findings=(found(),))
            report = await _runner(db, library).run(EVA, ids["head-of-engineering"], head)
            assert head.tickets[0].board == ()  # the whole thread stays with local-model roles
            return await _all(db), report

    messages, report = run(body())
    assert report.outcome is RunOutcome.OK
    (reply, ask) = messages
    assert (ask.customer_side, ask.is_answer) == (True, False)
    assert (reply.customer_side, reply.thread, reply.channel) == (True, ask.id, BoardChannel.HELP)


def test_what_a_run_writes_after_reading_customer_side_is_customer_side_too(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    run(_raw(test_db.app_url, body="A customer is upset.", channel="help", customer_side=True))

    async def body() -> tuple[list[BoardMessage], RunReport, FakeAgent]:
        async with open_db(test_db.app_url) as db:
            ids = await _give(db, library, "monitoring", "head-of-engineering", "project-lead")
            retold = _agent(
                "monitoring", MessageDraft(channel=BoardChannel.HELP, body="Sign-in upsets people.")
            )
            await _runner(db, library).run(EVA, ids["monitoring"], retold)
            to_board = _agent(
                "project-lead", MessageDraft(channel=BoardChannel.BOARD, body="Heads: sign-in.")
            )
            refused = await _runner(db, library).run(EVA, ids["project-lead"], to_board)
            head = FakeAgent(role_id="head-of-engineering", findings=(found(),))
            await _runner(db, library).run(EVA, ids["head-of-engineering"], head)
            return await _all(db), refused, head

    messages, refused, head = run(body())
    retold = next(m for m in messages if m.channel is BoardChannel.HELP)
    assert retold.customer_side  # a new thread, yet its words may be the customer's
    assert (refused.outcome, refused.messages, refused.messages_refused) == (RunOutcome.OK, 0, 1)
    assert all(m.channel is not BoardChannel.BOARD for m in messages)
    assert head.tickets[0].board == ()  # the Claude head sees neither


def test_a_retelling_reaches_only_customer_roles_so_its_mark_stops_spreading(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    """30 Dec 2026: one marked note marked every later agent's work, day after day."""
    run(_raw(test_db.app_url, body="retold", customer_side=True, by="sales"))
    run(_raw(test_db.app_url, body="Support started: Sort the inbox.", customer_side=True))

    async def body() -> tuple[FakeAgent, FakeAgent, list[BoardMessage]]:
        async with open_db(test_db.app_url) as db:
            ids = await _give(db, library, "monitoring", "customer-support")
            other = _agent("monitoring", MessageDraft(body="All up."))
            await _runner(db, library).run(EVA, ids["monitoring"], other)
            support = FakeAgent(role_id="customer-support")
            await _runner(db, library).run(EVA, ids["customer-support"], support)
            return other, support, await _all(db)

    other, support, messages = run(body())
    assert other.tickets[0].board == ()
    assert {m.body for m in support.tickets[0].board} == {
        "retold",
        "All up.",
        "Support started: Sort the inbox.",
    }
    assert [m.customer_side for m in messages if m.body == "All up."] == [False]


# ---- where an agent may post


def test_a_post_outside_the_roles_seat_or_to_a_message_never_shown_is_not_kept(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    posts = [
        MessageDraft(channel=BoardChannel.BOARD, body="Heads, look."),  # not a head
        MessageDraft(channel=BoardChannel.TEAM_GROWTH, body="Hi growth."),  # not its department
        MessageDraft(body="An answer.", reply_to=uuid4()),  # never shown to it
    ]

    async def body() -> tuple[list[RunReport], list[BoardMessage], list[tuple[str, str]]]:
        async with open_db(test_db.app_url) as db:
            ids = await _give(db, library, "monitoring")
            reports = [
                await _runner(db, library).run(EVA, ids["monitoring"], _agent("monitoring", post))
                for post in posts
            ]
            return reports, await _all(db), await _audit(db)

    reports, kept, audit = run(body())
    assert [(r.outcome, r.findings, r.messages, r.messages_refused) for r in reports] == [
        (RunOutcome.OK, 1, 0, 1)
    ] * 3
    assert kept == []
    assert audit.count(("board.message_refused", "run.message_refused")) == 3


def test_a_team_note_lands_in_the_department_and_a_head_posts_in_board(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def body() -> list[BoardMessage]:
        async with open_db(test_db.app_url) as db:
            ids = await _give(db, library, "monitoring", "head-of-engineering")
            team = _agent(
                "monitoring", MessageDraft(channel=BoardChannel.TEAM_ENGINEERING, body="Cert renews.")
            )
            await _runner(db, library).run(EVA, ids["monitoring"], team)
            board = _agent(
                "head-of-engineering",
                MessageDraft(channel=BoardChannel.BOARD, kind=BoardKind.REQUEST, body="Ok?"),
            )
            await _runner(db, library).run(EVA, ids["head-of-engineering"], board)
            return await _all(db)

    head, team = run(body())
    assert (team.channel, team.role, team.customer_side) == (
        BoardChannel.TEAM_ENGINEERING,
        "monitoring",
        False,
    )
    assert (head.channel, head.kind) == (BoardChannel.BOARD, BoardKind.REQUEST)


# ---- the turn limit


def _thread(url: str, size: int, *, start: datetime = NOW, chairman_last: bool = False) -> UUID:
    root = run(_raw(url, at=start))
    for n in range(1, size):
        last = n == size - 1
        run(_raw(url, thread=root, at=start + timedelta(minutes=n), chairman=chairman_last and last))
    return root


def test_a_thread_closes_to_agents_after_ten_messages(test_db: ScratchDb, library: RoleLibrary) -> None:
    root = _thread(test_db.app_url, 10)

    async def body() -> tuple[RunReport, FakeAgent, list[tuple[str, str]]]:
        async with open_db(test_db.app_url) as db:
            ids = await _give(db, library, "monitoring")
            agent = _agent("monitoring", MessageDraft(body="One more.", reply_to=root))
            return await _runner(db, library).run(EVA, ids["monitoring"], agent), agent, await _audit(db)

    report, agent, audit = run(body())
    assert all(m.thread_closed for m in agent.tickets[0].board)  # it was told
    assert (report.outcome, report.messages, report.messages_refused) == (RunOutcome.OK, 0, 1)
    assert ("board.message_refused", "run.message_refused") in audit


def test_nine_messages_still_take_a_tenth(test_db: ScratchDb, library: RoleLibrary) -> None:
    root = _thread(test_db.app_url, 9)

    async def body() -> RunReport:
        async with open_db(test_db.app_url) as db:
            ids = await _give(db, library, "monitoring")
            agent = _agent("monitoring", MessageDraft(body="The tenth.", reply_to=root))
            return await _runner(db, library).run(EVA, ids["monitoring"], agent)

    assert run(body()).messages == 1


def test_a_thread_closes_to_agents_after_24_hours(test_db: ScratchDb) -> None:
    root = run(_raw(test_db.app_url, at=NOW - timedelta(hours=24, minutes=1)))
    fresh = run(_raw(test_db.app_url, at=NOW - timedelta(hours=23, minutes=59)))
    with pytest.raises(asyncpg.CheckViolationError, match="closed"):
        run(_raw(test_db.app_url, thread=root, at=NOW))
    run(_raw(test_db.app_url, thread=fresh, at=NOW))  # still open


def test_the_chairmans_message_reopens_a_closed_thread(test_db: ScratchDb) -> None:
    root = _thread(test_db.app_url, 10)
    run(_raw(test_db.app_url, thread=root, at=NOW + timedelta(hours=30), chairman=True))  # always allowed
    later = NOW + timedelta(hours=31)
    for n in range(9):  # the count starts again from the Chairman's message
        run(_raw(test_db.app_url, thread=root, at=later + timedelta(minutes=n)))
    with pytest.raises(asyncpg.CheckViolationError, match="closed"):
        run(_raw(test_db.app_url, thread=root, at=later + timedelta(minutes=10)))


def test_a_thread_that_closes_while_the_run_works_drops_only_the_note(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    root = _thread(test_db.app_url, 9)

    async def fill(_ticket: RunTicket) -> None:  # another run posts the 10th meanwhile
        await _raw(test_db.app_url, thread=root, at=NOW)

    async def body() -> tuple[RunReport, list[BoardMessage], list[tuple[str, str]]]:
        async with open_db(test_db.app_url) as db:
            ids = await _give(db, library, "monitoring")
            agent = _agent("monitoring", MessageDraft(body="An 11th.", reply_to=root))
            agent.during = fill
            report = await _runner(db, library).run(EVA, ids["monitoring"], agent)
            assert await Records(db.scoped(TENANT, EVA)).get_run(report.run_id) is not None
            return report, await _all(db), await _audit(db)

    report, messages, audit = run(body())
    assert (report.outcome, report.findings, report.messages, report.messages_refused) == (
        RunOutcome.OK,
        1,
        0,
        1,
    )
    assert len(messages) == 10
    assert ("board.message_refused", "run.message_refused") in audit
    assert ("board.message_posted", "run.ok") not in audit


# ---- the database's own rules


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"channel": "help"}, asyncpg.CheckViolationError),  # an answer stays in its thread's channel
        ({"thread": "missing"}, asyncpg.ForeignKeyViolationError),  # it answers a thread that exists
        ({"thread": "other workspace"}, asyncpg.ForeignKeyViolationError),
        ({"channel": "nowhere"}, asyncpg.CheckViolationError),
        ({"thread": "an answer"}, asyncpg.ForeignKeyViolationError),  # a thread's first message only
    ],
)
def test_the_database_refuses_an_answer_written_around_the_code(
    test_db: ScratchDb, change: dict[str, str], error: type[Exception]
) -> None:
    root = run(_raw(test_db.app_url))
    answer = run(_raw(test_db.app_url, thread=root))
    elsewhere = run(_raw(test_db.app_url, workspace=ZAAHEEN))
    thread = {"missing": uuid4(), "other workspace": elsewhere, "an answer": answer}.get(
        change.get("thread", ""), root
    )
    if change.get("channel") == "nowhere":
        thread = None  # type: ignore[assignment]
    with pytest.raises(error):
        run(_raw(test_db.app_url, channel=change.get("channel", "project"), thread=thread))


def test_the_board_channel_never_holds_customer_side_words(test_db: ScratchDb) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        run(_raw(test_db.app_url, channel="board", customer_side=True))
    root = run(_raw(test_db.app_url, channel="help", customer_side=True))
    run(_raw(test_db.app_url, channel="help", thread=root))
    (answer, _) = run(_newest(test_db.app_url))
    assert answer.customer_side  # marked by the database, though the writer did not say so


async def _newest(url: str) -> list[BoardMessage]:
    async with open_db(url) as db:
        return await _all(db)


def test_slice_ones_messages_become_project_threads_of_their_own(server: Server) -> None:
    name = empty_database(server)
    from tests.integration.conftest import OWNER  # noqa: PLC0415  # the test owner's name

    url = server.url(OWNER, server.owner_password, name)
    admin = server.url(*_admin_login(server), name)

    async def body() -> list[asyncpg.Record]:
        async with open_db(url) as db:
            await migrate(db, MIGRATIONS[:28])
        await add_workspaces(url, TENANT, EVA)
        conn = await asyncpg.connect(admin)  # as slice 1 left them, in a workspace archived since
        try:
            await conn.execute(
                "INSERT INTO agentzaaheen.board_messages"
                " (id, tenant_id, project_id, author, role, run_id, kind, body, posted_at)"
                " VALUES ($1, $2, $3, 'user:chairman', NULL, NULL, 'discussion', 'Old.', $4)",
                uuid4(),
                TENANT,
                EVA,
                NOW,
            )
            await conn.execute(
                "UPDATE agentzaaheen.workspaces SET state = 'archived', state_changed_by = 'user:chairman',"
                " state_changed_at = $1, step_up_at = $1 WHERE workspace_id = $2",
                NOW,
                EVA,
            )
        finally:
            await conn.close()
        async with open_db(url) as db:
            await migrate(db)
        conn = await asyncpg.connect(admin)
        try:
            return await conn.fetch(
                "SELECT id, thread_id, channel, customer_side FROM agentzaaheen.board_messages"
            )
        finally:
            await conn.close()

    try:
        (row,) = run(body())
    finally:
        drop_database(server, name)
    assert (row["thread_id"], row["channel"], row["customer_side"]) == (row["id"], "project", False)


def _admin_login(server: Server) -> tuple[str, str]:
    from urllib.parse import urlsplit  # noqa: PLC0415

    parts = urlsplit(server.admin_url)
    return parts.username or "", parts.password or ""
