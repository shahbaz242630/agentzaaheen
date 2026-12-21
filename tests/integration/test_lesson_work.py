"""Lessons from corrected work, on a real database (migration 0073, ADR-050 slice 2).

- An edit names the draft it replaced, once, in the same project; the database refuses anything else, and
  edits kept before the migration are linked by it.
- The daily round proposes ``draft.edited`` / ``draft.rejected`` after 3 corrections on 2 UTC days (a newer
  approval without an edit contradicts them; a person's own reply is never evidence; a chat's reply is for
  ``task:email_reply``) and ``chain.review`` from results the Board reviewer sent back (its point, word for
  word: untrusted; or a fixed template).
- An untrusted lesson is accepted by the owner only, with their passkey for exactly that sentence; switched
  back on by the owner only. A person may teach a lesson of their own. The evidence shows the edits.
- Runs given lessons are counted once as helped or contradicted.

Projects, roles and words are made up.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger, Principal
from agentzaaheen.core.policy.lessons import LessonDesk, LessonVerdict, accept_purpose
from agentzaaheen.core.sdk import Action, ActionLevel, DataClass
from agentzaaheen.core.store import (
    AgentChain,
    AgentChains,
    AgentRows,
    AgentTask,
    AgentTasks,
    AuditRows,
    ChainLink,
    ChainReview,
    ChainReviews,
    ChainState,
    Database,
    NewAgent,
    Records,
    ResultDecision,
    ReviewVerdict,
    RoleVersion,
    RoleVersionRows,
    RunStart,
    RunStarts,
    StoreError,
    TaskState,
    migrate,
)
from agentzaaheen.core.store.connections import AuditBuild
from agentzaaheen.core.store.lesson_work import LessonWork, WorkItem
from agentzaaheen.core.store.lessons import Lesson
from agentzaaheen.core.store.migrations import MIGRATIONS
from agentzaaheen.core.store.work_groups import work_groups
from tests.fixtures.principals import ADMIN, MEMBER, OWNER
from tests.integration.conftest import (
    OWNER as DB_OWNER,
)
from tests.integration.conftest import (
    ScratchDb,
    Server,
    add_workspaces,
    drop_database,
    empty_database,
    open_db,
    run,
)
from tests.integration.test_store_records import run_record

TENANT = UUID("00000000-0000-4000-8000-0000000000d1")
SHOP = UUID("00000000-0000-4000-8000-0000000000d2")
OTHER = UUID("00000000-0000-4000-8000-0000000000d3")
DAY1 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
DAY2 = DAY1 + timedelta(days=1)
DAY3 = DAY1 + timedelta(days=2)
PERSON = "user:0f0f0f0f-0000-4000-8000-000000000002"
WRITER = "user:0f0f0f0f-0000-4000-8000-000000000001"


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


class Signer:
    """A passkey that signs exactly what it was asked to (``{"ok": purpose}``), at the clock's time."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.asked: list[str] = []

    async def step_up_options(self, purpose: str, by: Principal | None = None) -> dict[str, object]:
        self.asked.append(purpose)
        return {"challenge": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        return self.clock() if answer.get("ok") == purpose else None


@dataclass
class Shop:
    db: Database
    drafter: UUID
    checker: UUID
    clock: Clock
    signer: Signer
    desk: LessonDesk

    @property
    def records(self) -> Records:
        return Records(self.db.scoped(TENANT, SHOP))


def _opened(db: Database) -> Callable[[], Awaitable[Database]]:
    async def opened() -> Database:
        return db

    return opened


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, OTHER))


async def _shop(db: Database) -> Shop:
    roles = RoleVersionRows(db.scoped(TENANT))
    agents: list[UUID] = []
    for role in ("drafter", "checker"):
        await roles.put(RoleVersion(role, "f" * 64, {"ROLE.md": f"# {role}"}, "draft", DAY1))
        agent = uuid4()
        await AgentRows(db.scoped(TENANT, SHOP)).add(
            NewAgent(agent, role, "f" * 64, "local-gemma", by=PERSON, at=DAY1)
        )
        agents.append(agent)
    clock = Clock(DAY1)
    signer = Signer(clock)

    async def signing() -> Signer:
        return signer

    desk = LessonDesk(_opened(db), TENANT, clock=clock, passkeys=signing)
    return Shop(db, agents[0], agents[1], clock, signer, desk)


async def _run(shop: Shop, agent: UUID, role: str = "drafter", workspace: UUID = SHOP) -> UUID:
    run_id = uuid4()
    here = shop.db.scoped(TENANT, workspace)
    await RunStarts(here).open(RunStart(run_id, agent, role, "f" * 64, DAY1, DAY1 + timedelta(minutes=5)))
    await Records(here).add_run(
        run_record(id=run_id, tenant_id=TENANT, project_id=workspace, agent=str(agent))
    )
    return run_id


def _draft(run_id: UUID | None, workspace: UUID = SHOP, **payload: object) -> Action:
    return Action(
        tenant_id=TENANT, project_id=workspace, run_id=run_id, tool="email.draft", level=ActionLevel.DRAFT,
        target_kind="email_thread", target_ref=str(uuid4()), idempotency_key=f"draft:{uuid4()}",
        payload={"to": "someone@example.com", "body": "Hello, the words a draft holds.", **payload},
        data_classes=(DataClass.CUSTOMER_PII,), leak_check_passed=True,
    )  # fmt: skip


async def _drafted(shop: Shop, *, workspace: UUID = SHOP, **payload: object) -> Action:
    run_id = await _run(shop, shop.drafter, workspace=workspace)
    made = _draft(run_id, workspace, **payload)
    assert await Records(shop.db.scoped(TENANT, workspace)).add_action(made)
    return made


async def _edited(shop: Shop, original: Action, at: datetime, workspace: UUID = SHOP) -> Action:
    kept = {
        k: original.payload[k] for k in ("written_by", "via") if k in original.payload
    }  # as the edit route
    edit = _draft(original.run_id, workspace, body="Hello, better words.", edited_by=PERSON, **kept)
    edit = edit.model_copy(update={"idempotency_key": f"edit:{original.id}:{uuid4().hex}"})
    assert await Records(shop.db.scoped(TENANT, workspace)).replace_action(edit, original.id, at=at)
    return edit


async def _round(shop: Shop, at: datetime, workspace: UUID = SHOP) -> int:
    shop.clock.at = at
    return (await shop.desk.round(workspace, "shop")).proposed


async def _lessons(shop: Shop, workspace: UUID = SHOP) -> list[Lesson]:
    found = await shop.desk.listed(workspace, OWNER)
    assert found is not None
    return found


# ---- the edit link -----------------------------------------------------------------------------------


def test_an_edit_names_the_draft_it_replaced_once_in_the_same_project(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            original = await _drafted(shop)
            edit = await _edited(shop, original, DAY1)
            stored = await shop.records.get_action(original.id)
            assert stored is not None
            assert stored.status.value == "rejected"
            again = _draft(original.run_id, body="Third words.", edited_by=PERSON)
            assert not await shop.records.replace_action(again, original.id, at=DAY2)  # decided already
            assert await shop.records.get_action(again.id) is None  # and nothing was kept
            async with db.scoped(TENANT, SHOP).connection() as conn:
                assert (
                    await conn.fetchval(
                        "SELECT replaces_action_id FROM agentzaaheen.actions WHERE id = $1", edit.id
                    )
                    == original.id
                )
                with pytest.raises(asyncpg.InsufficientPrivilegeError):  # never changed by the app
                    await conn.execute(
                        "UPDATE agentzaaheen.actions SET replaces_action_id = NULL WHERE id = $1", edit.id
                    )
            other = await _drafted(shop, workspace=OTHER)
            cross = _draft(original.run_id, body="Across projects.", edited_by=PERSON)
            with pytest.raises(StoreError):  # the replaced proposal must be in the same project
                async with db.scoped(TENANT, SHOP).connection() as conn:
                    await conn.execute(
                        "INSERT INTO agentzaaheen.actions (id, tenant_id, project_id, run_id, tool, level,"
                        " payload, target_kind, target_ref, data_classes, leak_check_passed, idempotency_key,"
                        " status, replaces_action_id) SELECT $1, tenant_id, project_id, run_id, tool, level,"
                        " payload, target_kind, target_ref, data_classes, leak_check_passed, $2, status, $3"
                        " FROM agentzaaheen.actions WHERE id = $4",
                        cross.id, "x:1", other.id, edit.id,
                    )  # fmt: skip
            with pytest.raises(StoreError):  # and never itself, nor replaced twice
                async with db.scoped(TENANT, SHOP).connection() as conn:
                    await conn.execute(
                        "INSERT INTO agentzaaheen.actions (id, tenant_id, project_id, run_id, tool, level,"
                        " payload, target_kind, target_ref, data_classes, leak_check_passed, idempotency_key,"
                        " status, replaces_action_id) SELECT $1, tenant_id, project_id, run_id, tool, level,"
                        " payload, target_kind, target_ref, data_classes, leak_check_passed, $2, status, $3"
                        " FROM agentzaaheen.actions WHERE id = $4",
                        cross.id, "x:2", original.id, edit.id,
                    )  # fmt: skip

    run(body())


def test_edits_kept_before_the_migration_are_linked_by_it(server: Server) -> None:
    name = empty_database(server)
    url = server.url(DB_OWNER, server.owner_password, name)

    async def body() -> tuple[list[asyncpg.Record], UUID, UUID]:
        async with open_db(url) as db:
            await migrate(db, tuple(m for m in MIGRATIONS if m.version < 73))
        await add_workspaces(url, TENANT, SHOP)
        async with open_db(url) as db:
            here = Records(db.scoped(TENANT, SHOP))
            parent = run_record(tenant_id=TENANT, project_id=SHOP)
            await here.add_run(parent)
            original = _draft(parent.id)
            await here.add_action(original)
            edit = _draft(parent.id, body="Edited.", edited_by=PERSON)
            edit = edit.model_copy(update={"idempotency_key": f"edit:{original.id}:{'a' * 32}"})
            await here.add_action(edit)
            later = edit.model_copy(
                update={"id": uuid4(), "idempotency_key": f"edit:{original.id}:{'b' * 32}"}
            )
            await here.add_action(
                later
            )  # a second edit of the same original (a race): only the first is linked
            await here.reject_action(original.id, at=DAY1)
            stray = _draft(parent.id).model_copy(update={"idempotency_key": f"edit:{uuid4()}:{'c' * 32}"})
            await here.add_action(stray)  # names an original that does not exist: left alone
            assert await migrate(db, tuple(m for m in MIGRATIONS if m.version <= 73)) == [73]
            async with db.scoped(TENANT, SHOP).connection() as conn:
                linked = await conn.fetch(
                    "SELECT id, replaces_action_id FROM agentzaaheen.actions"
                    " WHERE replaces_action_id IS NOT NULL"
                )
            return linked, edit.id, original.id

    try:
        rows, edit_id, original_id = run(body())
    finally:
        drop_database(server, name)
    assert [(r["id"], r["replaces_action_id"]) for r in rows] == [(edit_id, original_id)]


# ---- drafts ------------------------------------------------------------------------------------------


def test_three_edits_on_two_days_propose_a_draft_lesson_a_newer_approval_contradicts(
    test_db: ScratchDb,
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            for at in (DAY1, DAY1 + timedelta(hours=1)):
                await _edited(shop, await _drafted(shop), at)
            assert await _round(shop, DAY1 + timedelta(hours=2)) == 0  # two corrections, one day
            await _edited(shop, await _drafted(shop), DAY2)
            mine = _draft(None, written_by=WRITER)  # a person's own reply: never evidence
            assert await shop.records.add_action(mine)
            await _edited(shop, mine, DAY2)
            assert await _round(shop, DAY2 + timedelta(hours=1)) == 1
            (lesson,) = await _lessons(shop)
            assert (lesson.kind, lesson.applies_to, lesson.trust, lesson.status) == (
                "draft.edited", "role:drafter", "trusted", "candidate",
            )  # fmt: skip
            assert (lesson.clicks, lesson.days, lesson.emails, lesson.category, lesson.rule_ids) == (
                3, 2, 0, None, None,
            )  # fmt: skip
            assert lesson.text.startswith("People edited 3 of the drafts you wrote for email replies")
            verdict, items = await shop.desk.evidence(SHOP, ADMIN, lesson.id)
            assert verdict is LessonVerdict.DONE
            assert all(isinstance(x, WorkItem) and x.kind == "edit" for x in items)
            first = items[0]
            assert isinstance(first, WorkItem)
            assert (first.before, first.after, first.by) == (
                "Hello, the words a draft holds.", "Hello, better words.", PERSON,
            )  # fmt: skip
            approved = await _drafted(shop)  # approved without an edit, after the newest correction
            assert await shop.records.approve_action(approved.id, by=UUID(int=9), at=DAY3) is not None
            shop.clock.at = DAY3
            refused = await shop.desk.accept(SHOP, OWNER, lesson.id, None)
            assert refused.verdict is LessonVerdict.EVIDENCE_GONE
            assert await _round(shop, DAY3 + timedelta(hours=1)) == 0  # never proposed again

    run(body())


def test_rejections_without_a_replacement_and_the_chats_replies(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            ledger = Ledger(db, TENANT)
            for at in (DAY1, DAY1 + timedelta(hours=1), DAY2):
                made = await _drafted(shop)
                assert await shop.records.reject_action(made.id, at=at) is not None
                await ledger.record(
                    AuditDraft(
                        at=at, actor=PERSON, action="proposal.reject", outcome=AuditOutcome.ALLOW,
                        reason_code="proposal.rejected", correlation_id=uuid4(), project_id=SHOP,
                        target_ref=f"action:{made.id}",
                    )
                )  # fmt: skip
            for at in (DAY1, DAY2, DAY2 + timedelta(hours=1)):  # the chat's replies, edited by a person
                reply = _draft(None, written_by=WRITER, via="chat")
                assert await shop.records.add_action(reply)
                await _edited(shop, reply, at)
            assert await _round(shop, DAY2 + timedelta(hours=2)) == 2
            by_kind = {x.kind: x for x in await _lessons(shop)}
            rejected, chat = by_kind["draft.rejected"], by_kind["draft.edited"]
            assert (rejected.applies_to, chat.applies_to) == ("role:drafter", "task:email_reply")
            assert rejected.text.startswith("People turned down 3 of the drafts you wrote for email replies")
            _, items = await shop.desk.evidence(SHOP, OWNER, rejected.id)
            assert {(x.kind, x.by) for x in items if isinstance(x, WorkItem)} == {("reject", PERSON)}
            assert await shop.desk.listed(OTHER, OWNER) == []  # a lesson never loads into another project

    run(body())


# ---- chain results -----------------------------------------------------------------------------------


async def _chain(shop: Shop) -> AgentChain:
    chain = AgentChain(
        uuid4(), "Weekly prices", "Find prices.", (shop.drafter, shop.checker), ChainState.ON, PERSON, DAY1,
        PERSON, DAY1, DAY1,
    )  # fmt: skip
    await AgentChains(shop.db.scoped(TENANT, SHOP)).add(chain)
    return chain


async def _reviewed(  # the shop, the chain, when, and what the reviewer and a person said
    shop: Shop,
    chain: AgentChain,
    at: datetime,
    verdict: ReviewVerdict,
    points: tuple[str, ...] = (),
    decision: ResultDecision | None = None,
) -> tuple[UUID, UUID]:
    here = shop.db.scoped(TENANT, SHOP)
    run_id = await _run(shop, shop.drafter)
    task = AgentTask(
        uuid4(),
        shop.drafter,
        "Step 1.",
        PERSON,
        at,
        TaskState.QUEUED,
        chain=ChainLink(chain.chain_id, uuid4(), 0),
    )
    assert await AgentTasks(here).add_step(task)
    assert await AgentTasks(here).claim(shop.drafter, at) is not None
    await AgentTasks(here).end(task.task_id, TaskState.FINISHED, at, run_id=run_id, outcome="ok")
    review = ChainReview(uuid4(), chain.chain_id, uuid4(), task.task_id, at, verdict, "Summary.", points)
    assert await ChainReviews(here).add(review)
    if decision is not None:
        assert await ChainReviews(here).decide(review.review_id, decision, by=PERSON, at=at)
    return review.review_id, run_id


def test_a_chain_sent_back_three_times_proposes_the_reviewers_point_untrusted(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            chain = await _chain(shop)
            await _reviewed(shop, chain, DAY1, ReviewVerdict.NEEDS_CHANGES, ("Old point.",))
            await _reviewed(
                shop, chain, DAY1 + timedelta(hours=1), ReviewVerdict.READY, (), ResultDecision.SET_ASIDE
            )
            await _reviewed(
                shop,
                chain,
                DAY2,
                ReviewVerdict.DO_NOT_USE,
                ("See https://example.com for it.", "Cite every price."),
            )
            await _reviewed(shop, chain, DAY1, ReviewVerdict.READY)  # no decision, ready: no fact at all
            assert await _round(shop, DAY2 + timedelta(hours=1)) == 1
            (lesson,) = await _lessons(shop)
            assert (lesson.kind, lesson.applies_to, lesson.trust) == (
                "chain.review",
                "role:drafter",
                "untrusted",
            )
            assert (
                lesson.text == "Cite every price."
            )  # the newest point that passes the filter, word for word
            _, items = await shop.desk.evidence(SHOP, OWNER, lesson.id)
            verdicts = sorted(str(x.verdict) for x in items if isinstance(x, WorkItem))
            assert verdicts == ["do_not_use", "needs_changes", "set_aside"]

            shop.clock.at = DAY3
            assert (
                await shop.desk.accept(SHOP, ADMIN, lesson.id, None)
            ).verdict is LessonVerdict.OWNER_PASSKEY
            assert await shop.desk.accept_options(SHOP, ADMIN, lesson.id, None) == (
                LessonVerdict.OWNER_PASSKEY,
                {},
            )
            assert (
                await shop.desk.accept(SHOP, OWNER, lesson.id, None)
            ).verdict is LessonVerdict.NEEDS_PASSKEY
            wrong: dict[str, object] = {"ok": accept_purpose(lesson.id, "Another sentence.")}
            assert (
                await shop.desk.accept(SHOP, OWNER, lesson.id, None, wrong)
            ).verdict is LessonVerdict.NEEDS_PASSKEY
            verdict, options = await shop.desk.accept_options(SHOP, OWNER, lesson.id, " Cite each price. ")
            assert (verdict, options) == (
                LessonVerdict.DONE,
                {"challenge": accept_purpose(lesson.id, "Cite each price.")},
            )
            done = await shop.desk.accept(
                SHOP,
                OWNER,
                lesson.id,
                "Cite each price.",
                {"ok": accept_purpose(lesson.id, "Cite each price.")},
            )
            assert done.verdict is LessonVerdict.DONE
            assert done.lesson is not None
            assert (done.lesson.status, done.lesson.text) == ("active", "Cite each price.")
            async with db.scoped(TENANT, SHOP).connection() as conn:
                assert (
                    await conn.fetchval(
                        "SELECT step_up_at FROM agentzaaheen.lessons WHERE id = $1", lesson.id
                    )
                    == DAY3
                )
            assert (await shop.desk.switch_off(SHOP, ADMIN, lesson.id)).verdict is LessonVerdict.DONE
            assert (await shop.desk.switch_on(SHOP, ADMIN, lesson.id)).verdict is LessonVerdict.OWNER_PASSKEY
            assert (await shop.desk.switch_on(SHOP, OWNER, lesson.id)).verdict is LessonVerdict.DONE
            actions = [r.action for r in await AuditRows(db.scoped(TENANT)).all_rows()]
            assert "lesson.accepted" in actions
            assert "lesson.edited" in actions

    run(body())


def test_a_chain_with_no_usable_point_is_worded_by_the_template(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            chain = await _chain(shop)
            for at in (DAY1, DAY1 + timedelta(hours=1), DAY2):
                await _reviewed(
                    shop, chain, at, ReviewVerdict.NEEDS_CHANGES, ("Read www.example.com first.",)
                )
            assert await _round(shop, DAY2 + timedelta(hours=1)) == 1
            (lesson,) = await _lessons(shop)
            assert lesson.trust == "trusted"
            assert lesson.text.startswith("The Board reviewer sent back 3 results of the chain Weekly prices")
            await _reviewed(shop, chain, DAY3, ReviewVerdict.NEEDS_CHANGES, (), ResultDecision.ACCEPTED)
            shop.clock.at = DAY3
            assert (
                await shop.desk.accept(SHOP, OWNER, lesson.id, None)
            ).verdict is LessonVerdict.EVIDENCE_GONE

    run(body())


# ---- a person's own lesson, given to runs, helped and contradicted -----------------------------------


def test_teach_checks_who_and_the_words_and_is_active_at_once(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            roles = [r.applies_to for r in await shop.desk.roles(SHOP)]
            assert roles == ["role:checker", "role:drafter", "task:email_reply"]
            assert (
                await shop.desk.teach(SHOP, MEMBER, "role:drafter", "Be brief.")
            ).verdict is LessonVerdict.NOT_ALLOWED
            assert (
                await shop.desk.teach(SHOP, ADMIN, "role:nobody", "Be brief.")
            ).verdict is LessonVerdict.UNKNOWN_ROLE
            refused = await shop.desk.teach(SHOP, ADMIN, "role:drafter", "See https://example.com")
            assert refused.verdict is LessonVerdict.TEXT_REFUSED
            taught = await shop.desk.teach(SHOP, ADMIN, "task:email_reply", "  Greet people by name.  ")
            assert taught.verdict is LessonVerdict.DONE
            assert taught.lesson is not None
            lesson = taught.lesson
            assert (lesson.kind, lesson.status, lesson.trust, lesson.text, lesson.applies_to) == (
                "person.taught", "active", "trusted", "Greet people by name.", "task:email_reply",
            )  # fmt: skip
            assert await shop.desk.evidence(SHOP, OWNER, lesson.id) == (LessonVerdict.DONE, [])
            assert (await shop.desk.switch_off(SHOP, ADMIN, lesson.id)).verdict is LessonVerdict.DONE
            assert (
                await shop.desk.switch_on(SHOP, ADMIN, lesson.id)
            ).verdict is LessonVerdict.DONE  # no evidence needed
            audited = [(r.action, r.reason_code) for r in await AuditRows(db.scoped(TENANT)).all_rows()]
            assert ("lesson.taught", "lesson.done") in audited
            assert ("lesson.taught", "lesson.unknown_role") in audited

    run(body())


def test_runs_given_a_lesson_are_counted_once_as_helped_or_contradicted(test_db: ScratchDb) -> None:
    async def body() -> Lesson:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            taught = (await shop.desk.teach(SHOP, ADMIN, "role:drafter", "Keep replies short.")).lesson
            assert taught is not None
            work = LessonWork(db.scoped(TENANT, SHOP))
            ledger = Ledger(db, TENANT)

            def given() -> AuditBuild:
                return ledger.chained(
                    AuditDraft(
                        at=DAY1, actor="system:runner", action="lesson.given", outcome=AuditOutcome.INFO,
                        reason_code="lesson.given", correlation_id=uuid4(), project_id=SHOP,
                    )
                )  # fmt: skip

            good, bad, waiting, quiet, edited = [await _run(shop, shop.drafter) for _ in range(5)]
            chain = await _chain(shop)
            _, accepted = await _reviewed(shop, chain, DAY1, ReviewVerdict.READY, (), ResultDecision.ACCEPTED)
            for run_id in (good, bad, waiting, quiet, edited, accepted):
                assert await work.give(run_id, [taught.id], at=DAY1, audits=[given()]) == 1
            assert await work.give(good, [taught.id], at=DAY1, audits=[given()]) == 0  # once per run
            for run_id in (good, bad, waiting, edited):
                made = _draft(run_id)
                assert await shop.records.add_action(made)
                if run_id == good:
                    assert await shop.records.approve_action(made.id, by=UUID(int=9), at=DAY1)
                elif run_id == bad:
                    assert await shop.records.reject_action(made.id, at=DAY1)
                elif run_id == edited:
                    await _edited(shop, made, DAY1)
            for _ in range(2):  # counted once, however often the round runs
                await _round(shop, DAY2)
            (lesson,) = await _lessons(shop)
            return lesson

    lesson = run(body())
    assert (lesson.used, lesson.runs, lesson.helped, lesson.contradicted) == (6, 6, 2, 2)
    assert lesson.retire_suggested  # contradicted twice: a person is asked to retire it


def test_an_active_draft_lesson_goes_back_to_candidate_when_contradicted(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            for at in (DAY1, DAY1 + timedelta(hours=1), DAY2):
                await _edited(shop, await _drafted(shop), at)
            assert await _round(shop, DAY2 + timedelta(hours=1)) == 1
            (lesson,) = await _lessons(shop)
            assert await shop.desk.accept_options(SHOP, ADMIN, lesson.id, None) == (LessonVerdict.DONE, {})
            assert await shop.desk.accept_options(SHOP, MEMBER, lesson.id, None) == (
                LessonVerdict.NOT_ALLOWED,
                {},
            )
            assert await shop.desk.accept_options(SHOP, OWNER, uuid4(), None) == (LessonVerdict.UNKNOWN, {})
            done = await shop.desk.accept(SHOP, ADMIN, lesson.id, None)  # trusted: no passkey
            assert done.verdict is LessonVerdict.DONE
            approved = await _drafted(shop)
            assert await shop.records.approve_action(approved.id, by=UUID(int=9), at=DAY3) is not None
            await _round(shop, DAY3 + timedelta(hours=1))
            (back,) = await _lessons(shop)
            assert back.status == "candidate"

    run(body())


def test_without_passkeys_nobody_may_accept_an_untrusted_lesson(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            chain = await _chain(shop)
            for at in (DAY1, DAY1 + timedelta(hours=1), DAY2):
                await _reviewed(shop, chain, at, ReviewVerdict.NEEDS_CHANGES, ("Cite every price.",))
            assert await _round(shop, DAY2 + timedelta(hours=1)) == 1
            (lesson,) = await _lessons(shop)
            bare = LessonDesk(_opened(db), TENANT, clock=shop.clock)
            assert await bare.accept_options(SHOP, OWNER, lesson.id, None) == (
                LessonVerdict.OWNER_PASSKEY,
                {},
            )
            refused = await bare.accept(SHOP, OWNER, lesson.id, None, {"ok": "x"})
            assert refused.verdict is LessonVerdict.OWNER_PASSKEY

    run(body())


def test_the_store_changes_nothing_twice(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = await _shop(db)
            for at in (DAY1, DAY1 + timedelta(hours=1), DAY2):
                await _edited(shop, await _drafted(shop), at)
            work = LessonWork(db.scoped(TENANT, SHOP))
            (group,) = work_groups(await work.facts()).values()
            ledger = Ledger(db, TENANT)

            def audit(name: str) -> AuditBuild:
                return ledger.chained(
                    AuditDraft(
                        at=DAY2, actor="system:lessons", action=name, outcome=AuditOutcome.ALLOW,
                        reason_code="lesson.done", correlation_id=uuid4(), project_id=SHOP,
                    )
                )  # fmt: skip

            lesson_id = uuid4()
            assert await work.propose(
                lesson_id, group, "Words.", trust="trusted", at=DAY2, audit=audit("lesson.proposed")
            )
            assert not await work.propose(
                uuid4(), group, "Again.", trust="trusted", at=DAY2, audit=audit("lesson.proposed")
            )
            assert await work.add_evidence(lesson_id, []) == 0
            assert await work.add_evidence(lesson_id, group.evidence) == 0  # each kept once
            run_id = await _run(shop, shop.drafter)
            assert (
                await work.give(run_id, [lesson_id], at=DAY2, audits=[audit("lesson.given")]) == 0
            )  # not active
            taught = (await shop.desk.teach(SHOP, ADMIN, "role:drafter", "Be brief.")).lesson
            assert taught is not None
            assert await work.give(run_id, [taught.id], at=DAY2, audits=[audit("lesson.given")]) == 1
            assert await work.count(taught.id, run_id, "helped", at=DAY2, audit=audit("lesson.helped"))
            assert not await work.count(taught.id, run_id, "helped", at=DAY2, audit=audit("lesson.helped"))
            async with db.scoped(TENANT, SHOP).connection() as conn:
                with pytest.raises(asyncpg.CheckViolationError):  # counted once, whatever the app sends
                    await conn.execute(
                        "UPDATE agentzaaheen.lesson_runs SET outcome = 'contradicted', counted_at = $1",
                        DAY3,
                    )

    run(body())
