"""The chat asks before it acts: Deny / Allow once / Always allow (ADR-SEC-019, ADR-048 step 2).

Stand-in rows, ledger and passkeys: no database. The real table is held by
``tests/integration/test_chat_allow_grants.py``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, cast
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.llm_gateway import ToolCall
from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Operation, Principal, Role
from agentzaaheen.core.policy import chat_allow as module
from agentzaaheen.core.policy.chat_allow import (
    ASK_FOR,
    FAILED_TEXT,
    GRANT_DAYS,
    MAX_PENDING,
    TEST_NOTE,
    ActionKind,
    AllowVerdict,
    Answer,
    ChatAllowControl,
    Level,
    always_purpose,
    once_purpose,
    target_print,
)
from agentzaaheen.core.store import Database, WorkspaceRow
from agentzaaheen.core.store.chat_allow import AllowGrant
from tests.fixtures.principals import ADMIN, AI_OPERATOR, MEMBER, OWNER, VIEWER

NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
TENANT = UUID("00000000-0000-4000-8000-0000000060a0")
BOARD = UUID("00000000-0000-4000-8000-0000000060b0")
PROJECT = WorkspaceRow(workspace_id=UUID("00000000-0000-4000-8000-0000000060c0"), slug="shop", name="Shop")
OTHER = WorkspaceRow(workspace_id=UUID("00000000-0000-4000-8000-0000000060d0"), slug="blog", name="Blog")
SIGNED: dict[str, object] = {"id": "signed"}
NOTE = ToolCall("test_note", "first")


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


class _Rows:
    grants: ClassVar[dict[tuple[UUID, bool], list[AllowGrant]]] = {}
    given: ClassVar[list[tuple[AllowGrant, object]]] = []
    revoked: ClassVar[list[tuple[UUID, str]]] = []

    def __init__(self, scope: tuple[UUID, UUID], *, board: bool) -> None:
        self.key = (scope[1], board)

    async def live(self, person: str, kind: str, target: str, now: datetime) -> AllowGrant | None:
        found = [
            g
            for g in _Rows.grants.get(self.key, [])
            if (g.person, g.kind, g.target) == (person, kind, target) and g.expires_at > now
        ]
        return found[0] if found else None

    async def listed(self, now: datetime) -> list[AllowGrant]:
        return [g for g in _Rows.grants.get(self.key, []) if g.expires_at > now]

    async def give(self, grant: AllowGrant, *, audit: object) -> bool:
        _Rows.given.append((grant, audit))
        if await self.live(grant.person, grant.kind, grant.target, grant.granted_at) is not None:
            return False
        _Rows.grants.setdefault(self.key, []).append(grant)
        return True

    async def revoke(self, grant_id: UUID, *, by: str, at: datetime, audit: object) -> bool:
        kept = _Rows.grants.get(self.key, [])
        found = [g for g in kept if g.grant_id == grant_id]
        if not found:
            return False
        kept.remove(found[0])
        _Rows.revoked.append((grant_id, by))
        return True


class _Ledger:
    drafts: ClassVar[list[AuditDraft]] = []

    def __init__(self, db: object, tenant_id: UUID) -> None:
        pass

    def chained(self, draft: AuditDraft) -> Callable[[object], object]:
        _Ledger.drafts.append(draft)
        return lambda head: head

    async def record(self, draft: AuditDraft) -> None:
        _Ledger.drafts.append(draft)


@dataclass
class _Passkeys:
    good: bool = True
    asked: list[str] = field(default_factory=list)
    signed: list[str] = field(default_factory=list)

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        self.asked.append(purpose)
        return {"challenge": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        self.signed.append(purpose)
        return NOW - timedelta(seconds=5) if self.good else None


class _Db:
    def scoped(self, tenant_id: UUID, workspace_id: UUID | None = None) -> tuple[UUID, UUID | None]:
        return tenant_id, workspace_id


@dataclass
class _Clock:
    now: datetime = NOW

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture(autouse=True)
def stand_ins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "ChatAllowRows", _Rows)
    monkeypatch.setattr(module, "Ledger", _Ledger)
    _Rows.grants, _Rows.given, _Rows.revoked = {}, [], []
    _Ledger.drafts = []


def control(
    *kinds: ActionKind, passkeys: _Passkeys | None = None, clock: _Clock | None = None, keys: bool = True
) -> ChatAllowControl:
    return ChatAllowControl(
        cast(Database, _Db()),
        TENANT,
        BOARD,
        kinds=kinds or (TEST_NOTE,),
        passkeys=(passkeys or _Passkeys()) if keys else None,
        clock=clock or _Clock(),
    )


def verdicts() -> list[str]:
    return [d.reason_code for d in _Ledger.drafts]


async def _ran(target: str) -> str:
    assert TEST_NOTE.run is not None
    return await TEST_NOTE.run(target)


async def _done(_target: str) -> str:
    return "Done."


async def _broken(_target: str) -> str:
    raise RuntimeError("the action broke")


OUTWARD = ActionKind(
    kind="test.send",
    tool="test_send",
    level=Level.ACT,
    operation=Operation.SEND_EMAIL,
    choices=("one",),
    description="Send a test (outward).",
    says="Send the test {target}.",
    run=_done,
)


# ---- the kinds -------------------------------------------------------------------------------------------


def test_the_test_note_may_be_always_allowed_and_needs_no_passkey_once() -> None:
    assert TEST_NOTE.may_always
    assert not TEST_NOTE.once_needs_passkey
    tool = TEST_NOTE.tool_for_chat()
    assert (tool.name, tool.acts, tool.choices) == ("test_note", True, ("first", "second"))
    assert asyncio.run(_ran("first")).startswith("The test note was written")


def test_an_outward_or_passkey_guarded_kind_is_never_always_and_always_needs_a_passkey() -> None:
    assert not OUTWARD.may_always
    assert OUTWARD.once_needs_passkey
    guarded = replace(TEST_NOTE, operation=Operation.SAVE_KEY)  # a passkey by hand: never "always"
    assert not guarded.may_always
    assert guarded.once_needs_passkey


def test_each_signature_covers_exactly_one_ask_kind_and_target() -> None:
    ask = uuid4()
    assert once_purpose(ask, "test.note", "first") != once_purpose(ask, "test.note", "second")
    assert once_purpose(ask, "test.note", "first") != always_purpose(ask, "test.note", "first")
    assert once_purpose(ask, "test.note", "first").startswith(f"step:chat-ask:{ask}:test.note:")
    assert len(target_print("first")) == 16
    assert "first" not in target_print("first")


# ---- asking ----------------------------------------------------------------------------------------------


def test_a_wanted_action_becomes_a_card_and_nothing_runs() -> None:
    allow = control()
    [outcome] = run(allow.wanted(MEMBER, PROJECT, [NOTE]))
    assert outcome.ran is None
    assert outcome.ask is not None
    assert outcome.says == 'Write the test note "first" to the audit log. Nothing else changes.'
    assert outcome.ask.expires_at == NOW + ASK_FOR
    assert outcome.ask.place.name == "shop"
    assert verdicts() == ["chat_allow.asked"]
    assert _Ledger.drafts[0].details["target_print"] == target_print("first")
    assert "first" not in str(_Ledger.drafts[0].details)  # never the target's words


def test_unknown_tools_choices_and_system_actors_are_never_asked() -> None:
    allow = control()
    wants = [ToolCall("nope", "first"), ToolCall("test_note", "third")]
    assert run(allow.wanted(MEMBER, None, wants)) == []
    assert run(allow.wanted(AI_OPERATOR, None, [NOTE])) == []
    assert verdicts() == []
    assert control(keys=False).tools()[0].acts
    assert (
        ChatAllowControl(
            cast(Database, _Db()), TENANT, BOARD, kinds=(), passkeys=None, clock=_Clock()
        ).tools()
        == []
    )


def test_a_person_keeps_at_most_twenty_asks_and_the_oldest_go_first() -> None:
    clock = _Clock()
    allow = control(clock=clock)
    first = run(allow.wanted(MEMBER, None, [NOTE]))[0].ask
    for n in range(MAX_PENDING):
        clock.now = NOW + timedelta(seconds=n + 1)
        run(allow.wanted(MEMBER, None, [NOTE]))
    run(allow.wanted(ADMIN, None, [NOTE]))  # someone else's asks never push mine out
    assert first is not None
    assert (
        run(allow.answer(first.ask_id, Answer.ONCE, None, principal=MEMBER)).verdict is AllowVerdict.UNKNOWN
    )


# ---- answering -------------------------------------------------------------------------------------------


def _asked(allow: ChatAllowControl, who: Principal = MEMBER, where: WorkspaceRow | None = PROJECT) -> UUID:
    ask = run(allow.wanted(who, where, [NOTE]))[0].ask
    assert ask is not None
    return ask.ask_id


def test_allow_once_runs_exactly_once_and_a_second_answer_finds_nothing() -> None:
    allow = control()
    ask = _asked(allow)
    done = run(allow.answer(ask, Answer.ONCE, None, principal=MEMBER))
    assert done.verdict is AllowVerdict.ALLOWED_ONCE
    assert done.result is not None
    assert "test note" in done.result
    again = run(allow.answer(ask, Answer.ONCE, None, principal=MEMBER))
    assert again.verdict is AllowVerdict.UNKNOWN
    assert verdicts() == [
        "chat_allow.asked",
        "chat_allow.allowed_once",
        "chat_allow.allowed_once",  # the action's end ("done")
        "chat_allow.unknown",
    ]
    assert [d.action for d in _Ledger.drafts] == [
        "chat_allow.ask",
        "chat_allow.answer",
        "chat_allow.done",
        "chat_allow.answer",
    ]
    assert _Rows.given == []  # once never keeps a grant


def test_deny_closes_the_ask_and_nothing_runs() -> None:
    allow = control()
    ask = _asked(allow)
    assert run(allow.answer(ask, Answer.DENY, None, principal=MEMBER)).verdict is AllowVerdict.DENIED
    assert run(allow.answer(ask, Answer.ONCE, None, principal=MEMBER)).verdict is AllowVerdict.UNKNOWN
    assert _Ledger.drafts[1].outcome is AuditOutcome.DENY


def test_only_the_person_asked_may_answer_and_the_ask_stays_theirs() -> None:
    allow = control()
    ask = _asked(allow)
    assert run(allow.answer(ask, Answer.ONCE, None, principal=OWNER)).verdict is AllowVerdict.NOT_YOURS
    assert run(allow.options(ask, Answer.ALWAYS, OWNER)) == {}
    assert run(allow.answer(ask, Answer.ONCE, None, principal=MEMBER)).verdict is AllowVerdict.ALLOWED_ONCE


def test_an_ask_expires_after_ten_minutes() -> None:
    clock = _Clock()
    allow = control(clock=clock)
    ask = _asked(allow)
    clock.now = NOW + ASK_FOR
    assert run(allow.answer(ask, Answer.ONCE, None, principal=MEMBER)).verdict is AllowVerdict.EXPIRED
    assert run(allow.answer(ask, Answer.ONCE, None, principal=MEMBER)).verdict is AllowVerdict.UNKNOWN


def test_a_viewer_may_not_allow_and_the_ask_closes() -> None:
    allow = control()
    viewer = Principal(role=Role.VIEWER, user_id=VIEWER.user_id)
    ask = _asked(allow, viewer)
    assert run(allow.answer(ask, Answer.ONCE, None, principal=viewer)).verdict is AllowVerdict.NOT_ALLOWED
    assert run(allow.answer(ask, Answer.ONCE, None, principal=viewer)).verdict is AllowVerdict.UNKNOWN


def test_someone_with_no_role_in_that_project_any_more_may_not_allow() -> None:
    allow = control()
    only_blog = Principal(
        role=Role.MEMBER,
        user_id=MEMBER.user_id,
        tenant_role=None,
        workspace_roles=((OTHER.workspace_id, Role.MEMBER),),
    )
    ask = _asked(allow, only_blog)
    assert run(allow.answer(ask, Answer.ONCE, None, principal=only_blog)).verdict is AllowVerdict.NOT_ALLOWED


def test_always_allow_needs_an_admins_passkey_for_exactly_that_grant() -> None:
    keys = _Passkeys()
    allow = control(passkeys=keys)
    ask = _asked(allow, ADMIN)
    assert run(allow.options(ask, Answer.ALWAYS, ADMIN)) == {
        "challenge": always_purpose(ask, "test.note", "first")
    }
    assert run(allow.options(ask, Answer.ONCE, ADMIN)) == {}  # no passkey for the test note once
    unsigned = run(allow.answer(ask, Answer.ALWAYS, None, principal=ADMIN))
    assert unsigned.verdict is AllowVerdict.NEEDS_PASSKEY
    done = run(allow.answer(ask, Answer.ALWAYS, SIGNED, principal=ADMIN))
    assert done.verdict is AllowVerdict.ALWAYS_ALLOWED
    assert keys.signed == [always_purpose(ask, "test.note", "first")]
    [(grant, _audit)] = _Rows.given
    assert (grant.person, grant.kind, grant.target) == (ADMIN.actor, "test.note", "first")
    assert grant.expires_at == NOW + timedelta(days=GRANT_DAYS)
    assert grant.step_up_at == NOW - timedelta(seconds=5)


def test_a_member_may_not_always_allow_but_may_still_allow_once() -> None:
    allow = control()
    ask = _asked(allow)
    refused = run(allow.answer(ask, Answer.ALWAYS, SIGNED, principal=MEMBER))
    assert refused.verdict is AllowVerdict.NOT_ALLOWED
    assert run(allow.answer(ask, Answer.ONCE, None, principal=MEMBER)).verdict is AllowVerdict.ALLOWED_ONCE


def test_a_failed_passkey_keeps_the_ask_open() -> None:
    keys = _Passkeys(good=False)
    allow = control(passkeys=keys)
    ask = _asked(allow, ADMIN)
    assert (
        run(allow.answer(ask, Answer.ALWAYS, SIGNED, principal=ADMIN)).verdict is AllowVerdict.PASSKEY_FAILED
    )
    keys.good = True
    assert (
        run(allow.answer(ask, Answer.ALWAYS, SIGNED, principal=ADMIN)).verdict is AllowVerdict.ALWAYS_ALLOWED
    )


def test_without_passkeys_nothing_that_needs_one_can_be_given() -> None:
    allow = control(keys=False)
    ask = _asked(allow, ADMIN)
    assert run(allow.options(ask, Answer.ALWAYS, ADMIN)) == {}
    assert run(allow.answer(ask, Answer.ALWAYS, SIGNED, principal=ADMIN)).verdict is AllowVerdict.NOT_ALLOWED
    assert run(allow.answer(ask, Answer.ONCE, None, principal=ADMIN)).verdict is AllowVerdict.ALLOWED_ONCE


def test_an_outward_kind_is_never_always_and_once_needs_a_passkey_for_that_ask() -> None:
    keys = _Passkeys()
    allow = control(OUTWARD, passkeys=keys)
    ask = run(allow.wanted(ADMIN, PROJECT, [ToolCall("test_send", "one")]))[0].ask
    assert ask is not None
    never = run(allow.answer(ask.ask_id, Answer.ALWAYS, SIGNED, principal=ADMIN))
    assert never.verdict is AllowVerdict.NEVER_ALWAYS
    assert run(allow.options(ask.ask_id, Answer.ONCE, ADMIN)) == {
        "challenge": once_purpose(ask.ask_id, "test.send", "one")
    }
    unsigned = run(allow.answer(ask.ask_id, Answer.ONCE, None, principal=ADMIN))
    assert unsigned.verdict is AllowVerdict.NEEDS_PASSKEY
    done = run(allow.answer(ask.ask_id, Answer.ONCE, SIGNED, principal=ADMIN))
    assert (done.verdict, done.result) == (AllowVerdict.ALLOWED_ONCE, "Done.")
    member_ask = run(allow.wanted(MEMBER, PROJECT, [ToolCall("test_send", "one")]))[0].ask
    assert member_ask is not None
    refused = run(allow.answer(member_ask.ask_id, Answer.ONCE, SIGNED, principal=MEMBER))
    assert refused.verdict is AllowVerdict.NOT_ALLOWED  # an admin's by hand: never a member's click


def test_an_action_that_breaks_is_written_down_as_failed() -> None:
    broken = replace(TEST_NOTE, run=_broken)
    allow = control(broken)
    ask = _asked(allow)
    assert run(allow.answer(ask, Answer.ONCE, None, principal=MEMBER)).verdict is AllowVerdict.FAILED
    assert verdicts()[-1] == "chat_allow.failed"


def test_answering_meanwhile_never_runs_it_twice() -> None:
    allow = control()
    ask = _asked(allow, ADMIN)

    class _Racing(_Passkeys):
        async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
            allow._asks.by_id.pop(ask)  # another answer took it while Windows Hello was open
            return NOW

    allow._passkeys = _Racing()
    assert run(allow.answer(ask, Answer.ALWAYS, SIGNED, principal=ADMIN)).verdict is AllowVerdict.UNKNOWN
    assert _Rows.given == []


# ---- standing grants -------------------------------------------------------------------------------------


def _always(allow: ChatAllowControl, where: WorkspaceRow | None = PROJECT) -> None:
    ask = _asked(allow, ADMIN, where)
    assert (
        run(allow.answer(ask, Answer.ALWAYS, SIGNED, principal=ADMIN)).verdict is AllowVerdict.ALWAYS_ALLOWED
    )


def test_a_standing_grant_runs_it_without_asking_only_for_that_person_chat_and_target() -> None:
    allow = control()
    _always(allow)
    [ran] = run(allow.wanted(ADMIN, PROJECT, [NOTE]))
    assert ran.ask is None
    assert ran.ran is not None
    assert "test note" in ran.ran
    assert verdicts()[-2:] == ["chat_allow.used_grant", "chat_allow.always_allowed"]
    # Another person, another chat, another target: asked again.
    assert run(allow.wanted(OWNER, PROJECT, [NOTE]))[0].ask is not None
    assert run(allow.wanted(ADMIN, None, [NOTE]))[0].ask is not None
    assert run(allow.wanted(ADMIN, OTHER, [NOTE]))[0].ask is not None
    assert run(allow.wanted(ADMIN, PROJECT, [ToolCall("test_note", "second")]))[0].ask is not None


def test_a_tainted_turn_never_uses_a_standing_grant() -> None:
    allow = control()
    _always(allow)
    assert run(allow.wanted(ADMIN, PROJECT, [NOTE], tainted=True))[0].ask is not None


def test_a_grant_never_outlives_the_persons_role() -> None:
    allow = control()
    _always(allow)
    demoted = Principal(role=Role.VIEWER, user_id=ADMIN.user_id)
    assert run(allow.wanted(demoted, PROJECT, [NOTE]))[0].ask is not None


def test_a_grant_that_ran_out_asks_again() -> None:
    clock = _Clock()
    allow = control(clock=clock)
    _always(allow)
    clock.now = NOW + timedelta(days=GRANT_DAYS)
    assert run(allow.wanted(ADMIN, PROJECT, [NOTE]))[0].ask is not None


def test_a_grant_whose_action_breaks_says_so() -> None:
    allow = control(replace(TEST_NOTE, run=_broken))
    ask = _asked(allow, ADMIN)  # the first run breaks too; the grant is still kept
    assert run(allow.answer(ask, Answer.ALWAYS, SIGNED, principal=ADMIN)).verdict is AllowVerdict.FAILED
    assert run(allow.wanted(ADMIN, PROJECT, [NOTE]))[0].ran == FAILED_TEXT


def test_a_grant_already_live_is_kept_and_the_answer_still_written_down() -> None:
    allow = control()
    _always(allow)
    ask = run(allow.wanted(OWNER, PROJECT, [NOTE]))[0].ask
    assert ask is not None
    _Rows.grants[(PROJECT.workspace_id, False)].append(
        replace(_Rows.grants[(PROJECT.workspace_id, False)][0], person=OWNER.actor, grant_id=uuid4())
    )
    before = len(_Ledger.drafts)
    assert run(allow.answer(ask.ask_id, Answer.ALWAYS, SIGNED, principal=OWNER)).verdict is (
        AllowVerdict.ALWAYS_ALLOWED
    )
    assert "chat_allow.always_allowed" in verdicts()[before:]


def test_the_access_list_shows_the_chats_a_person_sees_and_who_may_revoke() -> None:
    allow = control()
    _always(allow, None)
    _always(allow, PROJECT)
    _always(allow, OTHER)
    shown = run(allow.grants(OWNER, [PROJECT, OTHER]))
    assert [(v.place.name, v.may_revoke) for v in shown] == [("board", True), ("shop", True), ("blog", True)]
    assert shown[0].says.startswith('Write the test note "first"')
    viewer = run(allow.grants(VIEWER, [PROJECT]))
    assert [(v.place.name, v.may_revoke) for v in viewer] == [("board", False), ("shop", False)]
    only_blog = Principal(
        role=Role.MEMBER,
        user_id=MEMBER.user_id,
        tenant_role=None,
        workspace_roles=((OTHER.workspace_id, Role.MEMBER),),
    )
    assert [v.place.name for v in run(allow.grants(only_blog, [PROJECT, OTHER]))] == ["blog"]


def test_a_grant_of_a_kind_no_longer_offered_is_listed_by_its_name() -> None:
    allow = control()
    _always(allow)
    no_kinds = ChatAllowControl(cast(Database, _Db()), TENANT, BOARD, kinds=(), passkeys=None, clock=_Clock())
    [shown] = run(no_kinds.grants(OWNER, [PROJECT]))
    assert shown.says == "test.note"


def test_revoking_is_a_members_brake_and_takes_effect_at_once() -> None:
    allow = control()
    _always(allow)
    [grant] = _Rows.grants[(PROJECT.workspace_id, False)]
    viewer = Principal(role=Role.VIEWER, user_id=VIEWER.user_id)
    assert run(allow.revoke(viewer, PROJECT, grant.grant_id)) is AllowVerdict.NOT_ALLOWED
    assert run(allow.revoke(MEMBER, PROJECT, grant.grant_id)) is AllowVerdict.REVOKED
    assert _Rows.revoked == [(grant.grant_id, MEMBER.actor)]
    assert run(allow.revoke(MEMBER, PROJECT, grant.grant_id)) is AllowVerdict.NOT_FOUND
    assert run(allow.wanted(ADMIN, PROJECT, [NOTE]))[0].ask is not None
    assert verdicts()[-3:-1] == ["chat_allow.revoked", "chat_allow.not_found"]


def test_ai_operator_may_not_revoke() -> None:
    assert run(control().revoke(AI_OPERATOR, None, uuid4())) is AllowVerdict.NOT_ALLOWED
