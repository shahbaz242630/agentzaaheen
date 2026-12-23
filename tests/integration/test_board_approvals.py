"""The Board accepts routine chain results, against a real Postgres (migration 0074, ADR-051 slice 1).

The switch per workspace (on only by a person with a passkey, the owner's; off by an admin at once), the
database's own guard on it, the Board's decisions (only ever an accept of a ready result with no points),
the chain's stored taint, the measure, and that a Board decision never grades a lesson (decision 10).
All names and data are made up.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.api.board_digest import BoardDigest, PassedFact, read_board_digest
from agentzaaheen.core.llm_gateway import FixedNames
from agentzaaheen.core.llm_gateway.cloud_check import KnownNames
from agentzaaheen.core.policy import AuditDraft, Ledger
from agentzaaheen.core.policy.board_approvals import BoardApprovals, BoardVerdict, board_purpose
from agentzaaheen.core.runner.board_decide import BoardCode, BoardDecider, BoardLook, rules_hash
from agentzaaheen.core.sdk import Trust
from agentzaaheen.core.store import (
    AgentChains,
    AgentTasks,
    AuditRows,
    BoardFixes,
    ChainLink,
    ChainReview,
    ChainReviews,
    Database,
    Records,
    ResultDecision,
    ReviewVerdict,
    TaskState,
    WorkspaceRow,
)
from agentzaaheen.core.store.board_settings import BOARD_ACTOR, BoardChange, BoardSettings, BoardSettingsRows
from agentzaaheen.core.store.lesson_work import LessonWork
from agentzaaheen.core.store.switches import EngagedSwitch
from tests.fixtures.principals import ADMIN, MEMBER, OWNER
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_agent_chains import (
    CAFE,
    SHOP,
    TENANT,
    Clock,
    Hello,
    _agents,
    _chain,
    _step,
    signed,
)
from tests.integration.test_policy_ledger import draft
from tests.integration.test_store_records import run_record

NOW = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
MODEL = "claude-sonnet-5-5"


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, CAFE))


_GIVEN: dict[Path, list[UUID]] = {}  # the shop's agents, given once per test (by its own folder)


async def _review(db: Database, tmp_path: Path, *, trust: Trust | None = Trust.TRUSTED) -> ChainReview:
    """A finished two-step chain run of the shop and its ready review (kept): the step runs have ``trust``."""
    if tmp_path not in _GIVEN:
        _GIVEN[tmp_path] = await _agents(db, tmp_path)
    a, b, _, _ = _GIVEN[tmp_path]
    chain = _chain((a, b))
    scope = db.scoped(TENANT, SHOP)
    await AgentChains(scope).add(chain)
    tasks = AgentTasks(scope)
    chain_run = uuid4()
    last = uuid4()
    for n, (agent, step_trust) in enumerate(((a, Trust.TRUSTED), (b, trust))):
        link = ChainLink(chain.chain_id, chain_run, n, None if n == 0 else last)
        step = replace(_step(agent, link), task_id=uuid4())
        assert await tasks.add_step(step)
        assert await tasks.claim(agent, NOW) is not None
        run_id = None
        if step_trust is not None:
            run_id = uuid4()
            record = run_record(
                id=run_id, tenant_id=TENANT, project_id=SHOP, agent=str(agent), trust=step_trust
            )
            await Records(scope).add_run(record)
        await tasks.end(step.task_id, TaskState.FINISHED, NOW, run_id=run_id, outcome="ok")
        last = step.task_id
    review = ChainReview(
        uuid4(), chain.chain_id, chain_run, last, NOW, ReviewVerdict.READY, "It answers the task.", (),
        model=MODEL, cost_micro=100, untrusted=await tasks.chain_untrusted(chain_run),
    )  # fmt: skip
    assert await ChainReviews(scope).add(review)
    return review


def _switched_on(before: BoardSettings, at: datetime = NOW) -> BoardChange:
    return BoardChange(True, before.daily_cap, before.kinds_off, OWNER.actor, at, step_up_at=at)


def test_the_database_holds_the_switch_and_what_a_system_actor_may_decide(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            review = await _review(db, tmp_path)
            rows = BoardSettingsRows(db.scoped(TENANT, SHOP))
            assert await rows.get() is None  # no settings row yet: the Board is off
        conn = await connect_as(test_db.app_url, TENANT, SHOP)
        try:
            await conn.execute(
                "INSERT INTO agentzaaheen.workspace_settings (tenant_id, project_id, enabled, cap_minor, "
                "changed_by, changed_at) VALUES ($1, $2, false, NULL, $3, $4)",
                TENANT, SHOP, OWNER.actor, NOW,
            )  # fmt: skip
            for sql in (
                "UPDATE agentzaaheen.workspace_settings SET board_on = true",  # no step-up
                "UPDATE agentzaaheen.workspace_settings SET board_on = true, board_step_up_at = now(), "
                "board_changed_by = 'system:board'",  # not a person
                "UPDATE agentzaaheen.workspace_settings SET board_daily_cap = 30",  # a higher cap
            ):
                with pytest.raises(Exception, match="passkey step-up"):
                    await conn.execute(sql)
            with pytest.raises(Exception, match="check constraint"):  # signed, still out of range
                await conn.execute(
                    "UPDATE agentzaaheen.workspace_settings SET board_daily_cap = 500, "
                    "board_step_up_at = $1, board_changed_by = $2", NOW, OWNER.actor,
                )  # fmt: skip
            await conn.execute(
                "UPDATE agentzaaheen.workspace_settings SET board_on = true, board_step_up_at = $1, "
                "board_changed_by = $2", NOW, OWNER.actor,
            )  # fmt: skip
            # Safer needs no step-up: a lower cap, a kind taken off, switched off.
            await conn.execute("UPDATE agentzaaheen.workspace_settings SET board_daily_cap = 10")
            await conn.execute(
                "UPDATE agentzaaheen.workspace_settings SET board_kinds_off = '{chain_result}'"
            )
            with pytest.raises(Exception, match="passkey step-up"):  # a kind put back
                await conn.execute("UPDATE agentzaaheen.workspace_settings SET board_kinds_off = '{}'")
            with pytest.raises(Exception, match="check constraint"):  # not a kind the Board knows
                await conn.execute(
                    "UPDATE agentzaaheen.workspace_settings "
                    "SET board_kinds_off = '{chain_result,email_thread}'"
                )
            await conn.execute("UPDATE agentzaaheen.workspace_settings SET board_on = false")
            # A system actor only ever accepts a ready result with no points.
            with pytest.raises(Exception, match="system_decides_ready"):
                await conn.execute(
                    "UPDATE agentzaaheen.chain_reviews SET decision = 'set_aside', "
                    "decided_by = 'system:board', decided_at = now() WHERE review_id = $1", review.review_id,
                )  # fmt: skip
            with pytest.raises(Exception, match="permission denied"):  # the taint never changes
                await conn.execute("UPDATE agentzaaheen.chain_reviews SET untrusted = false")
        finally:
            await conn.close()

    run(body())


def test_the_chains_taint_is_judged_from_every_steps_run(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            clean = await _review(db, tmp_path, trust=Trust.TRUSTED)
            assert clean.untrusted is False
            web = await _review(db, tmp_path, trust=Trust.UNTRUSTED)
            assert web.untrusted is True
            stored = await ChainReviews(db.scoped(TENANT, SHOP)).get(web.review_id)
            assert stored is not None
            assert stored.untrusted is True
            assert not await AgentTasks(db.scoped(TENANT, SHOP)).chain_untrusted(uuid4())

    run(body())


class _Data:
    def __init__(self, db: Database, names: KnownNames | None) -> None:
        self.db = db
        self.names = names

    async def board_fixes(self, workspace_id: UUID) -> BoardFixes:  # pragma: no cover
        raise AssertionError("the Board never writes a chain's result itself")

    async def board_settings(self, workspace_id: UUID) -> BoardSettingsRows:
        return BoardSettingsRows(self.db.scoped(TENANT, workspace_id))

    async def chain_reviews(self, workspace_id: UUID) -> ChainReviews:
        return ChainReviews(self.db.scoped(TENANT, workspace_id))

    async def name_source(self) -> FixedNames:
        return FixedNames(self.names) if self.names is not None else _NoNames()  # type: ignore[return-value]

    async def stop_switches(self) -> list[EngagedSwitch]:
        return []

    async def record(self, entry: AuditDraft) -> None:
        await Ledger(self.db, TENANT).record(entry)


class _NoNames:
    async def known_names(self) -> None:
        return None


def test_the_owner_switches_the_board_on_and_it_accepts_a_ready_result_counted_apart_from_people(  # noqa: PLR0915
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:  # noqa: PLR0915  # one story: switch on, decide, measure, lessons, pause
        async with open_db(test_db.app_url) as db:
            clock = Clock()
            clock.now = NOW
            hello = Hello(clock)
            key = {"saved": False}

            async def key_saved() -> bool:
                return key["saved"]

            board = BoardApprovals(db, TENANT, passkeys=hello, key_saved=key_saved, clock=clock)
            view = await board.read(SHOP, MEMBER)
            assert (view.settings.on, view.may_switch_on, view.may_switch_off) == (False, False, False)
            assert await board.change(SHOP, on=True, daily_cap=None, credential=None, principal=ADMIN) is (
                BoardVerdict.NOT_ALLOWED
            )
            assert await board.change(SHOP, on=True, daily_cap=None, credential=None, principal=OWNER) is (
                BoardVerdict.NO_CLAUDE_KEY
            )
            key["saved"] = True
            assert await board.change(SHOP, on=True, daily_cap=None, credential=None, principal=OWNER) is (
                BoardVerdict.NEEDS_PASSKEY
            )
            purpose = board_purpose(SHOP, on=True, daily_cap=25, kinds_off=())
            assert await board.options(SHOP, on=True, daily_cap=25) == {"challenge": purpose}
            assert (
                await board.change(
                    SHOP, on=True, daily_cap=None, credential={"signed": "other"}, principal=OWNER
                )
                is BoardVerdict.PASSKEY_FAILED
            )
            assert (
                await board.change(SHOP, on=True, daily_cap=None, credential=signed(purpose), principal=OWNER)
                is BoardVerdict.SAVED
            )
            assert await board.change(SHOP, on=True, daily_cap=None, credential=None, principal=OWNER) is (
                BoardVerdict.UNCHANGED
            )
            assert await board.change(SHOP, on=True, daily_cap=999, credential=None, principal=OWNER) is (
                BoardVerdict.BAD_CAP
            )
            assert await board.change(SHOP, on=True, daily_cap=5, credential=None, principal=ADMIN) is (
                BoardVerdict.SAVED  # a lower cap: an admin's, at once
            )
            on = await board.read(SHOP, OWNER)
            assert (on.settings.on, on.settings.daily_cap, on.may_switch_on) == (True, 5, True)
            # Another workspace is untouched by this one's switch.
            assert (await board.read(CAFE, OWNER)).settings.on is False

            review = await _review(db, tmp_path, trust=Trust.UNTRUSTED)
            decider = BoardDecider(_Data(db, KnownNames.of(["Fatima Example"], str.encode)), clock=clock)
            workspace = WorkspaceRow(SHOP, "shop", "Shop")
            look = BoardLook(workspace, review, (), False, rules_hash("rules"))
            decided = await decider.decide(look, before=await decider.before(workspace))
            assert (decided.decided_by, decided.decision) == (BOARD_ACTOR, ResultDecision.ACCEPTED)
            stored = await ChainReviews(db.scoped(TENANT, SHOP)).get(review.review_id)
            assert stored is not None
            assert (stored.decided_by, stored.untrusted) == (BOARD_ACTOR, True)  # the taint stays
            rows = BoardSettingsRows(db.scoped(TENANT, SHOP))
            settings = await rows.get()
            assert settings is not None
            assert settings.model == MODEL  # pinned at its first decision
            assert await rows.decided_since(NOW - timedelta(hours=1)) == 1

            week = (await board.read(SHOP, OWNER)).week
            assert (week.by_board, week.by_people) == (1, 0)
            assert week.share_without_person == 1.0

            # Decision 10: the Board's accept is never a correction, evidence or "helped".
            facts = await LessonWork(db.scoped(TENANT, SHOP)).facts()
            assert review.review_id not in {f.review_id for f in facts}
            person = await _review(db, tmp_path)
            assert await ChainReviews(db.scoped(TENANT, SHOP)).decide(
                person.review_id, ResultDecision.ACCEPTED, by=OWNER.actor, at=NOW
            )
            facts = await LessonWork(db.scoped(TENANT, SHOP)).facts()
            assert person.review_id in {f.review_id for f in facts}

            # Another model pauses it; switching off is an admin's at once.
            other = await _review(db, tmp_path)
            other = replace(other, model="claude-opus-5-5")
            paused = await decider.decide(
                BoardLook(workspace, other, (), False, rules_hash("rules")),
                before=await decider.before(workspace),
            )
            assert paused.decision is None
            assert (await rows.get() or BoardSettings()).on is False
            assert await board.change(SHOP, on=False, daily_cap=None, credential=None, principal=ADMIN) is (
                BoardVerdict.UNCHANGED
            )

            audited = await AuditRows(db.scoped(TENANT)).all_rows()
            actions = {e.action for e in audited}
            assert {"board.switched", "board.accepted", "board.paused"} <= actions
            assert BoardCode.MODEL_CHANGED.value in {e.reason_code for e in audited}

    run(body())


def test_a_change_on_a_switch_someone_changed_meanwhile_is_not_kept(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            rows = BoardSettingsRows(db.scoped(TENANT, SHOP))
            ledger = Ledger(db, TENANT)
            before = BoardSettings()
            assert await rows.change(_switched_on(before), before=before, audit=ledger.chained(draft(0)))
            later = _switched_on(before, NOW + timedelta(minutes=1))
            assert not await rows.change(later, before=before, audit=ledger.chained(draft(1)))
            assert await rows.pause(at=NOW)
            assert not await rows.pause(at=NOW)
            assert not await rows.pin_model(MODEL)  # off: nothing pinned

    run(body())


def test_a_kind_taken_off_stops_the_board_there_until_the_owner_puts_it_back(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            clock = Clock()
            clock.now = NOW

            async def key_saved() -> bool:
                return True

            board = BoardApprovals(db, TENANT, passkeys=Hello(clock), key_saved=key_saved, clock=clock)
            for shop in (SHOP, CAFE):
                on = signed(board_purpose(shop, on=True, daily_cap=25, kinds_off=()))
                assert await board.change(shop, on=True, credential=on, principal=OWNER) is BoardVerdict.SAVED
            clock.now = NOW + timedelta(minutes=1)
            off, back = {"chain_result": False}, {"chain_result": True}
            assert await board.change(SHOP, kinds=off, credential=None, principal=MEMBER) is (
                BoardVerdict.NOT_ALLOWED
            )
            assert await board.change(SHOP, kinds=off, credential=None, principal=ADMIN) is BoardVerdict.SAVED
            assert (await board.read(SHOP, ADMIN)).settings.kinds_off == ("chain_result",)
            assert (await board.read(CAFE, ADMIN)).settings.kinds_off == ()  # the wall holds

            decider = BoardDecider(_Data(db, KnownNames.of(["Fatima Example"], str.encode)), clock=clock)
            workspace = WorkspaceRow(SHOP, "shop", "Shop")
            review = await _review(db, tmp_path)
            look = BoardLook(workspace, review, (), False, rules_hash("rules"))
            left = await decider.decide(look, before=await decider.before(workspace))
            assert left.decision is None  # a person's now

            here, next_door = db.scoped(TENANT, SHOP), db.scoped(TENANT, CAFE)
            digest = await read_board_digest(here, since=NOW, now=clock.now)
            assert digest == BoardDigest(
                decided=0, passed=(PassedFact(reason="board.kind_off", count=1),),
                week_by_board=0, week_closed=0,
            )  # fmt: skip
            assert await read_board_digest(next_door, since=NOW, now=clock.now) is None  # nothing there
            later = clock.now + timedelta(seconds=1)
            assert await read_board_digest(here, since=later, now=later) is None  # nothing since

            assert await board.change(SHOP, kinds=back, credential=None, principal=ADMIN) is (
                BoardVerdict.NOT_ALLOWED
            )
            assert await board.change(SHOP, kinds=back, credential=None, principal=OWNER) is (
                BoardVerdict.NEEDS_PASSKEY
            )
            theirs = signed(board_purpose(CAFE, on=True, daily_cap=25, kinds_off=()))
            assert await board.change(SHOP, kinds=back, credential=theirs, principal=OWNER) is (
                BoardVerdict.PASSKEY_FAILED  # signed for another workspace
            )
            ours = signed(board_purpose(SHOP, on=True, daily_cap=25, kinds_off=()))
            assert await board.change(SHOP, kinds=back, credential=ours, principal=OWNER) is (
                BoardVerdict.SAVED
            )
            decided = await decider.decide(look, before=await decider.before(workspace))
            assert decided.decided_by == BOARD_ACTOR
            digest = await read_board_digest(here, since=NOW, now=clock.now)
            assert digest is not None
            assert (digest.decided, digest.week_by_board, digest.week_closed) == (1, 1, 1)

            assert await board.change(SHOP, on=False, credential=None, principal=ADMIN) is BoardVerdict.SAVED
            assert await read_board_digest(here, since=NOW, now=clock.now) is None  # off: nothing is said

    run(body())
