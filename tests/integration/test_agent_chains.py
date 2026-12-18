"""Agent chains against a real Postgres (migration 0064, ADR-049 slice b).

A chain is 2 to 5 different agents of one project, behind its workspace's
wall; it is added, read and changed but never deleted, and once removed it
never changes again. A chain's step task must be for the chain's own agent at
that step while the chain is on, and at most one of a chain's tasks waits or
runs at a time. Making, changing, resuming and removing a chain need an
admin's own passkey for exactly that change; pausing is the brake.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.policy import AgentControl, AgentVerdict, Principal
from agentzaaheen.core.policy.chains import ChainChange, ChainControl, ChainVerdict, ChainWords, chain_purpose
from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.store import (
    AgentChain,
    AgentChains,
    AgentTask,
    AgentTasks,
    AuditRows,
    Board,
    BoardChannel,
    BoardKind,
    BoardMessage,
    ChainLink,
    ChainState,
    Database,
    StoreError,
    TaskState,
)
from tests.fixtures.principals import ADMIN, MEMBER, OWNER, VIEWER
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_policy_agents import ME
from tests.unit.test_registry_roles import pack

TENANT = UUID("00000000-0000-4000-8000-0000000000e1")
SHOP = UUID("00000000-0000-4000-8000-0000000000e2")
CAFE = UUID("00000000-0000-4000-8000-0000000000e3")
OTHER_TENANT = UUID("00000000-0000-4000-8000-0000000000e4")
NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
WHO = OWNER.actor
ROLES = ("monitoring", "research", "writer", "editor")


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, CAFE))


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class Hello:
    """Windows Hello as the rules see it: a "signature" is the exact purpose it signs, by its person."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.asked: list[str] = []

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        self.asked.append(purpose)
        return {"challenge": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        return self.clock() if answer == {"signed": purpose, "by": by.actor} else None


def signed(purpose: str, by: Principal = OWNER) -> dict[str, object]:
    return {"signed": purpose, "by": by.actor}


async def _agents(db: Database, tmp_path: Path, workspace: UUID = SHOP) -> list[UUID]:
    for role in ROLES:
        if not (tmp_path / role).exists():
            pack(tmp_path, role)
    rules = AgentControl(db, TENANT, load_roles(tmp_path), lambda: NOW)
    for role in ROLES:
        assert await rules.give(workspace, role, **ME) is AgentVerdict.DONE
    view = (await rules.view(workspace)).agents
    return [next(v.agent.agent_id for v in view if v.agent.role_id == role) for role in ROLES]


def _chain(
    steps: tuple[UUID, ...], *, state: ChainState = ChainState.ON, name: str = "Morning news"
) -> AgentChain:
    return AgentChain(
        uuid4(), name, "Find the news, then write it up.", steps, state, WHO, NOW, WHO, NOW, NOW
    )


def _step(agent: UUID, link: ChainLink, n: int = 1) -> AgentTask:
    return AgentTask(UUID(int=n), agent, f"Step {link.step + 1}.", WHO, NOW, TaskState.QUEUED, chain=link)


def test_a_chain_is_kept_listed_changed_and_removed_for_good(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            a, b, c, _ = await _agents(db, tmp_path)
            shop = AgentChains(db.scoped(TENANT, SHOP))
            chain = _chain((a, b))
            await shop.add(chain)
            assert await shop.get(chain.chain_id) == chain
            assert [x.chain_id for x in await shop.listed()] == [chain.chain_id]
            assert await shop.edit(chain.chain_id, name="Evening news", task="New words.", steps=(b, c, a),
                                   step_up_at=NOW + timedelta(minutes=1))  # fmt: skip
            edited = await shop.get(chain.chain_id)
            assert edited is not None
            assert (edited.name, edited.task, edited.steps) == ("Evening news", "New words.", (b, c, a))
            assert await shop.move(chain.chain_id, ChainState.ON, ChainState.PAUSED, by=WHO, now=NOW)
            assert not await shop.move(chain.chain_id, ChainState.ON, ChainState.PAUSED, by=WHO, now=NOW)
            assert await shop.move(chain.chain_id, ChainState.PAUSED, ChainState.REMOVED, by=WHO, now=NOW)
            assert await shop.listed() == []  # a removed chain is not listed, but kept
            gone = await shop.get(chain.chain_id)
            assert gone is not None
            assert gone.state is ChainState.REMOVED
            assert not await shop.edit(chain.chain_id, name="x", task="y", steps=(a, b), step_up_at=NOW)
            with pytest.raises(StoreError):  # removed is final, even for a direct move
                await shop.move(chain.chain_id, ChainState.REMOVED, ChainState.ON, by=WHO, now=NOW)
            # The wall: the cafe sees none of the shop's chains.
            assert await AgentChains(db.scoped(TENANT, CAFE)).get(chain.chain_id) is None
            with pytest.raises(StoreError):
                AgentChains(db.scoped(TENANT))  # a tenant-only handle cannot read a workspace's chains
            with pytest.raises(ValueError, match="list 1 to"):
                await shop.listed(limit=51)

    run(body())


def test_the_database_holds_a_chains_rules(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            a, b, c, d = await _agents(db, tmp_path)
            (elsewhere, *_) = await _agents(db, tmp_path, CAFE)
            shop = AgentChains(db.scoped(TENANT, SHOP))
            for steps in ((a,), (a, a), (a, elsewhere), (a, b, c, d, a, b)):
                with pytest.raises(StoreError):  # too few, the same agent twice, another project's, too many
                    await shop.add(_chain(steps))
            for name in ("", "a/b", "line\nbreak", "x" * 81):
                with pytest.raises(StoreError):
                    await shop.add(_chain((a, b), name=name))
            chain = _chain((a, b))
            await shop.add(chain)
        conn = await connect_as(test_db.app_url, TENANT, SHOP)
        try:
            with pytest.raises(Exception, match="permission denied"):
                await conn.execute("DELETE FROM agentzaaheen.agent_chains")
            with pytest.raises(Exception, match="permission denied"):
                await conn.execute("UPDATE agentzaaheen.agent_chains SET created_by = 'user:someone'")
            with pytest.raises(Exception, match="each agent is in a chain once"):
                await conn.execute("UPDATE agentzaaheen.agent_chains SET steps = $1", [a, b, a])
            # Another workspace's row: its agents are behind their own wall, and so is the row.
            with pytest.raises(Exception, match=r"row-level security|same project"):
                await conn.execute(
                    "INSERT INTO agentzaaheen.agent_chains (tenant_id, project_id, chain_id, name, task,"
                    " steps, state, created_by, created_at, state_changed_by, state_changed_at, step_up_at)"
                    " VALUES ($1, $2, $3, 'x', 'y', $4, 'on', $5, $6, $5, $6, $6)",
                    TENANT, CAFE, uuid4(), [a, b], WHO, NOW,
                )  # fmt: skip
        finally:
            await conn.close()
        other = await connect_as(test_db.app_url, OTHER_TENANT, SHOP)
        try:  # another tenant naming the same workspace sees nothing
            assert await other.fetchval("SELECT count(*) FROM agentzaaheen.agent_chains") == 0
        finally:
            await other.close()

    run(body())


def test_a_chains_steps_are_its_own_agents_one_run_at_a_time(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            a, b, c, _ = await _agents(db, tmp_path)
            chains = AgentChains(db.scoped(TENANT, SHOP))
            chain = _chain((a, b, c))
            await chains.add(chain)
            tasks = AgentTasks(db.scoped(TENANT, SHOP))
            run_id = uuid4()
            first = ChainLink(chain.chain_id, run_id, 0)
            assert not await tasks.chain_busy(chain.chain_id)
            assert await tasks.add_step(_step(a, first, 1))
            assert await tasks.chain_busy(chain.chain_id)
            assert not await tasks.add_step(_step(a, ChainLink(chain.chain_id, uuid4(), 0), 2))  # busy
            with pytest.raises(StoreError):  # step 0 is the first agent's, not the second's
                await tasks.add_step(_step(b, ChainLink(chain.chain_id, uuid4(), 0), 3))
            with pytest.raises(ValueError, match="names its chain"):
                await tasks.add_step(AgentTask(uuid4(), a, "x", WHO, NOW, TaskState.QUEUED))
            got = await tasks.get(UUID(int=1))
            assert got is not None
            assert got.chain == first
            assert await tasks.get(UUID(int=99)) is None
            taken = await tasks.claim(a, NOW)
            assert taken is not None
            assert taken.chain == first
            await tasks.end(taken.task_id, TaskState.FINISHED, NOW, outcome="ok")
            second = ChainLink(chain.chain_id, run_id, 1, UUID(int=1))
            with pytest.raises(StoreError):  # a later step names the task before it
                await tasks.add_step(_step(b, ChainLink(chain.chain_id, run_id, 1), 4))
            with pytest.raises(StoreError):  # and the first names none
                await tasks.add_step(_step(a, ChainLink(chain.chain_id, run_id, 0, UUID(int=1)), 5))
            assert await tasks.add_step(_step(b, second, 6))
            assert (await tasks.chains_latest())[chain.chain_id].chain == second
            await chains.move(chain.chain_id, ChainState.ON, ChainState.PAUSED, by=WHO, now=NOW)
            taken = await tasks.claim(b, NOW)
            assert taken is not None
            await tasks.end(taken.task_id, TaskState.FINISHED, NOW, outcome="ok")
            with pytest.raises(StoreError):  # nothing is queued for a paused chain
                await tasks.add_step(_step(c, ChainLink(chain.chain_id, run_id, 2, UUID(int=6)), 7))
            # A plain task has no chain.
            await tasks.add(AgentTask(UUID(int=8), c, "Plain.", WHO, NOW, TaskState.QUEUED))
            plain = await tasks.get(UUID(int=8))
            assert plain is not None
            assert plain.chain is None
        conn = await connect_as(test_db.app_url, TENANT, SHOP)
        try:
            with pytest.raises(Exception, match="permission denied"):  # a task's chain never changes
                await conn.execute("UPDATE agentzaaheen.agent_tasks SET chain_step = 2")
        finally:
            await conn.close()

    run(body())


def test_a_runs_notes_say_whether_it_may_hold_customer_words(test_db: ScratchDb, tmp_path: Path) -> None:
    def note(
        agent: UUID, run_id: UUID, *, thread: UUID | None = None, customer_side: bool = False
    ) -> BoardMessage:
        message_id = uuid4()
        return BoardMessage(
            id=message_id, tenant_id=TENANT, project_id=SHOP, author=f"agent:{agent}", role="research",
            run_id=run_id, kind=BoardKind.DISCUSSION, body="A note.", posted_at=NOW,
            channel=BoardChannel.PROJECT, thread_id=thread or message_id, customer_side=customer_side,
        )  # fmt: skip

    async def body() -> list[bool]:
        async with open_db(test_db.app_url) as db:
            a, *_ = await _agents(db, tmp_path)
            board = Board(db.scoped(TENANT, SHOP))
            tasks = AgentTasks(db.scoped(TENANT, SHOP))
            said = []
            for n, (later, customer_side) in enumerate(
                ((True, False), (False, False), (True, True), (None, False))
            ):
                run_id = UUID(int=100 + n)
                await tasks.add(AgentTask(run_id, a, "x", WHO, NOW, TaskState.QUEUED))
                if later is not None:
                    started = note(a, run_id)
                    assert await board.add_work_note(started)
                    if later:
                        assert await board.add_work_note(
                            note(a, run_id, thread=started.id, customer_side=customer_side)
                        )
                said.append(await board.run_customer_side(run_id))
            return said

    # clean only with its later note kept and nothing customer side; no later note, or none, counts as tainted
    assert run(body()) == [False, True, True, True]


# ---- the owner's changes


def control(db: Database, clock: Clock, hello: Hello | None) -> ChainControl:
    return ChainControl(db, TENANT, passkeys=hello, clock=clock)


def test_making_a_chain_needs_a_valid_list_and_a_passkey_for_exactly_it(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> tuple[list[ChainVerdict], list[str]]:
        clock = Clock()
        hello = Hello(clock)
        async with open_db(test_db.app_url) as db:
            a, b, c, _ = await _agents(db, tmp_path)
            (elsewhere, *_) = await _agents(db, tmp_path, CAFE)
            rules = control(db, clock, hello)
            words = ChainWords("  Morning news ", " Find the news. ", (a, b))
            verdicts = [
                (await rules.create(SHOP, ChainWords("a/b", "x", (a, b)), None, principal=OWNER))[0],
                (await rules.create(SHOP, ChainWords("ok", " ", (a, b)), None, principal=OWNER))[0],
                (await rules.create(SHOP, ChainWords("ok", "x", (a, a)), None, principal=OWNER))[0],
                (await rules.create(SHOP, ChainWords("ok", "x", (a, elsewhere)), None, principal=OWNER))[0],
                (await rules.create(SHOP, words, None, principal=MEMBER))[0],
                (await rules.create(SHOP, words, None, principal=OWNER))[0],
                (await rules.create(SHOP, words, {"signed": "something else"}, principal=OWNER))[0],
                # signed for other words: it fits nothing else
                (
                    await rules.create(
                        SHOP,
                        words,
                        signed(
                            chain_purpose(
                                ChainChange.CREATE, SHOP, ChainWords("Morning news", "Find the news.", (a, c))
                            )
                        ),
                        principal=OWNER,
                    )
                )[0],
            ]
            purpose = chain_purpose(ChainChange.CREATE, SHOP, words)
            assert await rules.options(ChainChange.CREATE, SHOP, words) == {"challenge": purpose}
            verdict, chain_id = await rules.create(SHOP, words, signed(purpose, ADMIN), principal=ADMIN)
            verdicts.append(verdict)
            assert chain_id is not None
            (made,) = await rules.listed(SHOP)
            assert (made.chain_id, made.name, made.task, made.steps, made.state, made.created_by) == (
                chain_id, "Morning news", "Find the news.", (a, b), ChainState.ON, ADMIN.actor,
            )  # fmt: skip
            assert await control(db, clock, None).options(ChainChange.CREATE, SHOP, words) == {}
            audit = await AuditRows(db.scoped(TENANT)).all_rows()
        return verdicts, [
            f"{e.action}:{e.reason_code}:{e.details}" for e in audit if e.action == "chain.create"
        ]

    verdicts, audit = run(body())
    assert verdicts == [
        ChainVerdict.BAD_NAME,
        ChainVerdict.BAD_TASK,
        ChainVerdict.BAD_STEPS,
        ChainVerdict.UNKNOWN_AGENT,
        ChainVerdict.NOT_ALLOWED,  # a member may not make one
        ChainVerdict.NEEDS_PASSKEY,
        ChainVerdict.PASSKEY_FAILED,
        ChainVerdict.PASSKEY_FAILED,
        ChainVerdict.DONE,
    ]
    assert len(audit) == len(verdicts)  # every attempt audited, with counts and codes only
    assert all("Morning" not in line and "news" not in line for line in audit)
    assert audit[-1] == "chain.create:chain.done:{'steps': 2, 'verdict': 'chain.done'}"


def test_pause_is_the_brake_and_resume_edit_and_remove_need_a_passkey(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> list[ChainVerdict]:
        clock = Clock()
        hello = Hello(clock)
        async with open_db(test_db.app_url) as db:
            a, b, c, _ = await _agents(db, tmp_path)
            chains = AgentChains(db.scoped(TENANT, SHOP))
            chain = _chain((a, b))
            await chains.add(chain)
            rules = control(db, clock, hello)
            cid = chain.chain_id
            resume, remove = chain_purpose(ChainChange.RESUME, cid), chain_purpose(ChainChange.REMOVE, cid)
            edited = ChainWords("Evening news", "Write it up.", (c, a))
            edit = chain_purpose(ChainChange.EDIT, cid, edited)
            said = [
                await rules.pause(SHOP, cid, principal=VIEWER),  # a viewer only reads
                await rules.pause(SHOP, uuid4(), principal=MEMBER),
                await rules.pause(SHOP, cid, principal=MEMBER),  # the brake: a member's, no passkey
                await rules.pause(SHOP, cid, principal=MEMBER),  # already paused
                await rules.resume(SHOP, cid, None, principal=MEMBER),  # a member may not
                await rules.resume(SHOP, cid, None, principal=OWNER),
                await rules.resume(SHOP, cid, signed(remove), principal=OWNER),  # signed for another change
                await rules.resume(SHOP, cid, signed(resume), principal=OWNER),
                await rules.resume(SHOP, cid, signed(resume), principal=OWNER),  # it is on already
                await rules.edit(SHOP, cid, edited, None, principal=OWNER),
                await rules.edit(SHOP, uuid4(), edited, signed(edit), principal=OWNER),
                await rules.edit(SHOP, cid, edited, signed(edit), principal=OWNER),
            ]
            changed = await chains.get(cid)
            assert changed is not None
            assert (changed.name, changed.steps, changed.step_up_at) == ("Evening news", (c, a), NOW)
            # Not while a run of it is under way.
            tasks = AgentTasks(db.scoped(TENANT, SHOP))
            assert await tasks.add_step(_step(c, ChainLink(cid, uuid4(), 0)))
            said.append(await rules.edit(SHOP, cid, edited, signed(edit), principal=OWNER))
            said += [
                await rules.remove(SHOP, cid, None, principal=OWNER),
                await rules.remove(SHOP, cid, signed(remove), principal=OWNER),  # a run may be under way
                await rules.remove(SHOP, cid, signed(remove), principal=OWNER),
                await rules.pause(SHOP, cid, principal=OWNER),
                await rules.resume(SHOP, cid, signed(resume), principal=OWNER),
                await rules.edit(SHOP, cid, edited, signed(edit), principal=OWNER),
            ]
            assert await rules.last_steps(SHOP) != {}
            return said

    assert run(body()) == [
        ChainVerdict.NOT_ALLOWED,
        ChainVerdict.UNKNOWN,
        ChainVerdict.DONE,
        ChainVerdict.NOT_ON,
        ChainVerdict.NOT_ALLOWED,
        ChainVerdict.NEEDS_PASSKEY,
        ChainVerdict.PASSKEY_FAILED,
        ChainVerdict.DONE,
        ChainVerdict.NOT_PAUSED,
        ChainVerdict.NEEDS_PASSKEY,
        ChainVerdict.UNKNOWN,
        ChainVerdict.DONE,
        ChainVerdict.BUSY,
        ChainVerdict.NEEDS_PASSKEY,
        ChainVerdict.DONE,
        ChainVerdict.REMOVED,
        ChainVerdict.REMOVED,
        ChainVerdict.REMOVED,
        ChainVerdict.REMOVED,
    ]
