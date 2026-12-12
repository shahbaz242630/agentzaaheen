"""The Chairman decides a proposal; an approved one is sent once, exactly as proposed (F20 slice 3b-2a).

Real database, real passkey (SoftAuthenticator), real runner, door and gate;
the MCP server is a fake. A proposal comes from a real run of an agent given
an acting tool. Approving needs Windows Hello for exactly that proposal, the
tool still given and still counting for that agent, and a passed leak check;
then the exact arguments go out once through the caller (every outbound rule
again) and the proposal ends sent or failed, never sent twice. The database
holds the same moves underneath (migration 0023).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.policy import (
    Channel,
    DecideVerdict,
    GiveVerdict,
    Giving,
    McpCallVerdict,
    Principal,
    Proposals,
    Target,
    action_purpose,
)
from agentzaaheen.core.policy.agent_mcp_tools import TARGET_KIND
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.runner import RunTicket
from agentzaaheen.core.sdk import ActionLevel, ActionStatus
from agentzaaheen.core.store import Records, StoreError, StoreErrorCode
from tests.fixtures.principals import ADMIN, MEMBER, OWNER, OWNER_ID, VIEWER
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tests.integration.test_agent_mcp_tools import Rig, audited, rig, runner
from tests.integration.test_custom_mcp_approval import PRINT
from tests.integration.test_custom_mcp_calls import Answer, FreshListing
from tests.integration.test_runner import EVA, TENANT, ZAAHEEN, FakeAgent
from tests.unit.test_registry_roles import pack

SEND = "mcp.example.send"
ARGS = {"to": "team", "text": "The build is green again."}


@pytest.fixture
def library(tmp_path: Path) -> RoleLibrary:
    pack(tmp_path, "monitoring")
    pack(tmp_path, "ops", permission="Act")
    pack(tmp_path, "support", permission="Act")
    return load_roles(tmp_path)


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, EVA, ZAAHEEN))


def proposals(r: Rig) -> Proposals:
    return Proposals(
        r.db,
        TENANT,
        passkeys=r.tools._passkeys,  # the same challenges as the rig's giving
        tools=r.tools,
        caller=r.caller,
        clock=r.clock,
    )


async def proposed(
    r: Rig, args: dict[str, object] | None = None, *, read_first: bool = False, tool: str = SEND
) -> tuple[UUID, UUID]:
    """An approved server, an ops agent given ``send`` (and ``search``), and one proposal from its run."""
    server = await r.approve()
    agent = await r.agent("ops", switched_on=True)
    await r.give(agent, server, "send")
    await r.give(agent, server, "search")
    return agent, await propose_in_a_run(r, agent, args, read_first=read_first, tool=tool)


async def propose_in_a_run(
    r: Rig, agent: UUID, args: dict[str, object] | None = None, *, read_first: bool = False, tool: str = SEND
) -> UUID:
    """One run of ``agent`` that proposes ``tool`` with ``args``: the proposal's id."""
    ids: list[UUID] = []

    async def during(ticket: RunTicket) -> None:
        assert ticket.door is not None
        if read_first:
            await ticket.door.use("mcp.example.search", {"q": "status"})
        answer = await ticket.door.use(tool, args or ARGS, target=Target(kind=TARGET_KIND, ref=tool))
        assert answer.proposal_id is not None, answer.reason
        ids.append(answer.proposal_id)

    await runner(r).run(EVA, agent, FakeAgent(role_id="ops", tools=frozenset(), during=during))
    return ids[0]


async def approve(r: Rig, action_id: UUID, *, sign: bool = True, workspace: UUID = EVA) -> DecideVerdict:
    p = proposals(r)
    r.clock.now += timedelta(seconds=1)
    signed = r.device.sign(await p.options(action_id)) if sign else None
    return (await p.approve(workspace, action_id, signed, principal=OWNER)).verdict


async def row(r: Rig, action_id: UUID) -> asyncpg.Record:
    async with r.db.scoped(TENANT, EVA).connection() as conn:
        found = await conn.fetchrow(
            "SELECT status, approved_by, approved_at, finished_at, outcome, tainted, payload"
            " FROM agentzaaheen.actions WHERE id = $1",
            action_id,
        )
    assert found is not None
    return found


def sends(r: Rig) -> list[tuple[str, dict[str, object]]]:
    return [(tool, args) for _url, tool, args, _key in r.server.called]


# ---- approving, signed with Windows Hello, sends once


def test_approved_is_sent_once_exactly_as_proposed(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[list[DecideVerdict], list[tuple[str, dict[str, object]]], asyncpg.Record]:
        _agent, action = await proposed(r)
        assert sends(r) == []  # proposing sends nothing
        first = await approve(r, action)
        again = await approve(r, action)
        return [first, again], sends(r), await row(r, action)

    verdicts, sent, found = rig(test_db, library, use)
    assert verdicts == [DecideVerdict.SENT, DecideVerdict.ALREADY_DECIDED]
    assert sent == [("send", ARGS)]  # the server's own tool name, the exact arguments, once
    assert (found["status"], found["approved_by"], found["outcome"]) == ("sent", OWNER_ID, "mcp_call.done")
    assert found["approved_at"] is not None
    assert found["finished_at"] is not None
    assert found["tainted"] is False
    outcomes = [(o, code) for o, code, _ in audited(test_db, "proposal.approve")]
    assert outcomes == [("allow", "proposal.sent"), ("deny", "proposal.already_decided")]


def test_without_its_own_signature_nothing_is_approved(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[list[DecideVerdict], str]:
        _agent, action = await proposed(r)
        p = proposals(r)
        unsigned = await approve(r, action, sign=False)
        other = r.device.sign(await r.tools._passkeys.step_up_options(action_purpose(uuid4())))  # type: ignore[union-attr]
        elsewhere = (await p.approve(EVA, action, other, principal=OWNER)).verdict
        return [unsigned, elsewhere], (await row(r, action))["status"]

    verdicts, status = rig(test_db, library, use)
    assert verdicts == [DecideVerdict.NEEDS_PASSKEY, DecideVerdict.PASSKEY_FAILED]
    assert status == "proposed"


def test_a_rejected_proposal_can_never_be_approved(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[list[DecideVerdict], asyncpg.Record, int]:
        _agent, action = await proposed(r)
        p = proposals(r)
        rejected = (await p.reject(EVA, action, principal=OWNER)).verdict
        twice = (await p.reject(EVA, action, principal=OWNER)).verdict
        later = await approve(r, action)
        return [rejected, twice, later], await row(r, action), len(sends(r))

    verdicts, found, sent = rig(test_db, library, use)
    assert verdicts == [DecideVerdict.REJECTED, DecideVerdict.ALREADY_DECIDED, DecideVerdict.ALREADY_DECIDED]
    assert (found["status"], found["approved_by"], found["outcome"]) == ("rejected", None, None)
    assert found["finished_at"] is not None
    assert sent == 0
    assert [code for _, code, _ in audited(test_db, "proposal.reject")] == [
        "proposal.rejected",
        "proposal.already_decided",
    ]


def test_a_tool_taken_away_or_re_approved_cannot_be_sent(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[DecideVerdict | None]:
        agent, action = await proposed(r)
        p = proposals(r)
        before = await p.approvable(EVA, action)
        server = next(s.id for s in await r.mcp.servers() if s.name == "example")
        await r.tools.take(EVA, Giving(agent, server, "send", "a" * 64), principal=OWNER)
        after = await p.approvable(EVA, action)
        return [before, after, await approve(r, action)]

    assert rig(test_db, library, use) == [None, DecideVerdict.NOT_GIVEN, DecideVerdict.NOT_GIVEN]


def test_only_the_proposing_agents_own_tool_counts(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> DecideVerdict:
        agent, action = await proposed(r)
        server = next(s.id for s in await r.mcp.servers() if s.name == "example")
        other = await r.agent("support")
        assert await r.give(other, server, "send") is GiveVerdict.DONE  # another agent has the same tool
        await r.tools.take(EVA, Giving(agent, server, "send", PRINT), principal=OWNER)
        return await approve(r, action)

    assert rig(test_db, library, use) is DecideVerdict.NOT_GIVEN


def test_a_switched_off_server_no_longer_sends(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> DecideVerdict:
        _agent, action = await proposed(r)
        await r.mcp.switch_off("example", principal=OWNER, channel=Channel.DASHBOARD, now=r.clock())
        return await approve(r, action)

    assert rig(test_db, library, use) is DecideVerdict.NOT_GIVEN


def test_a_failed_leak_check_is_held_for_ever(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[DecideVerdict | None, DecideVerdict, int]:
        _agent, action = await proposed(r, {"to": "Grace Hopper"})
        held = await proposals(r).approvable(EVA, action)
        return held, await approve(r, action), len(sends(r))

    assert rig(test_db, library, use) == (DecideVerdict.HELD, DecideVerdict.HELD, 0)


def test_another_workspace_cannot_see_or_decide_it(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[int, int, DecideVerdict, DecideVerdict]:
        _agent, action = await proposed(r)
        p = proposals(r)
        mine, theirs = await p.listed(EVA), await p.listed(ZAAHEEN)
        return (
            len(mine),
            len(theirs),
            (await p.reject(ZAAHEEN, action, principal=OWNER)).verdict,
            await approve(r, action, workspace=ZAAHEEN),
        )

    assert rig(test_db, library, use) == (1, 0, DecideVerdict.UNKNOWN, DecideVerdict.UNKNOWN)


def test_the_list_names_the_tool_and_what_happened(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[tuple[object, ...]]:
        _agent, action = await proposed(r)
        before = (await proposals(r).listed(EVA))[0]
        await approve(r, action)
        after = (await proposals(r).listed(EVA))[0]
        return [
            (v.id == action, v.tool, v.server, v.server_tool, v.arguments, v.status, v.outcome, v.tainted)
            for v in (before, after)
        ]

    assert rig(test_db, library, use) == [
        (True, SEND, "example", "send", ARGS, "proposed", None, False),
        (True, SEND, "example", "send", ARGS, "sent", "mcp_call.done", False),
    ]


# ---- at the moment of sending, every outbound rule runs again


def test_a_server_whose_tools_changed_is_switched_off_and_nothing_goes(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> tuple[DecideVerdict, asyncpg.Record, int, str]:
        _agent, action = await proposed(r)
        r.server.listing = FreshListing(fingerprint="f" * 64)
        verdict = await approve(r, action)
        status = next(s.status for s in await r.mcp.servers() if s.name == "example")
        return verdict, await row(r, action), len(sends(r)), status

    verdict, found, sent, status = rig(test_db, library, use)
    assert verdict is DecideVerdict.SEND_FAILED
    assert (found["status"], found["outcome"]) == ("failed", "mcp_call.changed")
    assert sent == 0
    assert status == "changed"


def test_a_failed_send_ends_failed_and_is_never_tried_again(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[list[DecideVerdict], asyncpg.Record, int]:
        _agent, action = await proposed(r)
        r.server.answer = NetError(NetErrorCode.TIMEOUT, "slow")
        first = await approve(r, action)
        r.server.answer = Answer("ok")
        again = await approve(r, action)
        return [first, again], await row(r, action), len(sends(r))

    verdicts, found, sent = rig(test_db, library, use)
    assert verdicts == [DecideVerdict.SEND_FAILED, DecideVerdict.ALREADY_DECIDED]
    assert (found["status"], found["outcome"]) == (
        "failed",
        "mcp_call.maybe_sent",
    )  # it went out, then failed
    assert sent == 1


def test_an_answer_that_says_it_failed_ends_failed(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[DecideVerdict, str]:
        _agent, action = await proposed(r)
        r.server.answer = Answer("No such list.", is_error=True)
        return await approve(r, action), (await row(r, action))["outcome"]

    assert rig(test_db, library, use) == (DecideVerdict.SEND_FAILED, "mcp_call.error_answer")


def test_the_caller_sends_only_acting_tools_on_approval(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[McpCallVerdict]:
        await r.approve()
        reads = await r.caller.send_approved("example", "search", {"q": "x"}, action_id=uuid4())
        acts = await r.caller.call("example", "send", ARGS, run_id=uuid4())
        names = await r.caller.send_approved("example", "send", {"to": "Grace Hopper"}, action_id=uuid4())
        return [reads.verdict, acts.verdict, names.verdict]

    assert rig(test_db, library, use) == [
        McpCallVerdict.READS,
        McpCallVerdict.ACTS,
        McpCallVerdict.CUSTOMER_DATA,
    ]


# ---- what kind of proposal can be sent


def test_a_proposal_from_a_run_that_read_outside_text_is_marked_tainted(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> tuple[bool, bool, DecideVerdict]:
        _agent, action = await proposed(r, read_first=True)
        view = (await proposals(r).listed(EVA))[0]
        return (await row(r, action))["tainted"], view.tainted, await approve(r, action)

    assert rig(test_db, library, use) == (True, True, DecideVerdict.SENT)  # the Chairman's own signature only


def test_a_proposal_we_cannot_send_is_refused_before_any_signature(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> list[DecideVerdict | None]:
        _agent, action = await proposed(r)
        records = Records(r.db.scoped(TENANT, EVA))
        mcp = await records.get_action(action)
        assert mcp is not None
        other = mcp.model_copy(update={"id": uuid4(), "target_kind": "ticket", "idempotency_key": "other"})
        drafted = mcp.model_copy(
            update={"id": uuid4(), "level": ActionLevel.DRAFT, "idempotency_key": "draft"}
        )
        retargeted = mcp.model_copy(
            update={"id": uuid4(), "target_ref": "mcp.example.other", "idempotency_key": "re"}
        )
        found = []
        for a in (other, drafted, retargeted):
            assert await records.add_action(a)
            found.append(await proposals(r).approvable(EVA, a.id))
        found.append(await proposals(r).approvable(EVA, uuid4()))
        return found

    assert rig(test_db, library, use) == [
        DecideVerdict.CANNOT_SEND,
        DecideVerdict.CANNOT_SEND,
        DecideVerdict.CANNOT_SEND,
        DecideVerdict.UNKNOWN,
    ]


# ---- the database holds the same moves (migration 0023)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE agentzaaheen.actions SET status = 'approved', approved_by = $2, approved_at = now()"
        " WHERE id = $1",  # sent -> approved: nothing goes back
        "UPDATE agentzaaheen.actions SET status = 'sent', outcome = 'mcp_call.done', finished_at = now()"
        " WHERE id = $1",  # sent -> sent: never twice
        "UPDATE agentzaaheen.actions SET approved_by = $2 WHERE id = $1",  # who approved never changes
    ],
)
def test_the_database_refuses_any_other_move(
    test_db: ScratchDb, library: RoleLibrary, statement: str
) -> None:
    async def use(r: Rig) -> None:
        _agent, action = await proposed(r)
        await approve(r, action)
        async with r.db.scoped(TENANT, EVA).connection() as conn:
            args = [action, uuid4()] if "$2" in statement else [action]
            await conn.execute(statement, *args)

    with pytest.raises(StoreError) as caught:
        rig(test_db, library, use)
    assert caught.value.code is not StoreErrorCode.UNAVAILABLE


def test_the_arguments_of_a_proposal_can_never_be_changed(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> None:
        _agent, action = await proposed(r)
        async with r.db.scoped(TENANT, EVA).connection() as conn:
            await conn.execute("UPDATE agentzaaheen.actions SET payload = '{}' WHERE id = $1", action)

    with pytest.raises(StoreError) as caught:
        rig(test_db, library, use)
    assert caught.value.code is StoreErrorCode.DENIED


def test_a_proposal_is_never_written_already_approved(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> None:
        _agent, action = await proposed(r)
        records = Records(r.db.scoped(TENANT, EVA))
        mcp = await records.get_action(action)
        assert mcp is not None
        await records.add_action(
            mcp.model_copy(
                update={
                    "id": uuid4(),
                    "idempotency_key": "born-approved",
                    "status": ActionStatus.APPROVED,
                    "approved_by": OWNER_ID,
                    "approved_at": r.clock(),
                }
            )
        )

    with pytest.raises(StoreError):
        rig(test_db, library, use)


def test_store_moves_only_from_the_state_they_must_be_in(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[object]:
        _agent, action = await proposed(r)
        records = Records(r.db.scoped(TENANT, EVA))
        now = r.clock()
        early = await records.finish_action(
            action, sent=True, outcome="mcp_call.done", at=now
        )  # not approved
        approved = await records.approve_action(action, by=OWNER_ID, at=now)
        twice = await records.approve_action(action, by=OWNER_ID, at=now)
        rejected = await records.reject_action(action, at=now)
        done = await records.finish_action(action, sent=False, outcome="mcp_call.failed", at=now)
        listed = await records.actions([ActionStatus.FAILED], limit=5)
        return [
            early,
            approved is not None,
            twice,
            rejected,
            None if done is None else done.status,
            [a.id == action for a in listed],
        ]

    assert rig(test_db, library, use) == [None, True, None, None, ActionStatus.FAILED, [True]]


def test_listing_refuses_an_odd_limit(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await Records(db.scoped(TENANT, EVA)).actions([ActionStatus.PROPOSED], limit=0)

    with pytest.raises(ValueError, match="list 1 to"):
        run(body())


# ---- each layer on its own (found by the deliberate breaks)


def test_a_decided_proposal_gets_no_challenge(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[DecideVerdict | None]:
        _agent, action = await proposed(r)
        await approve(r, action)
        rejected = await propose_in_a_run(r, _agent, {"to": "ops"})
        await proposals(r).reject(EVA, rejected, principal=OWNER)
        return [await proposals(r).approvable(EVA, a) for a in (action, rejected)]

    assert rig(test_db, library, use) == [DecideVerdict.ALREADY_DECIDED, DecideVerdict.ALREADY_DECIDED]


def test_a_tool_given_again_as_read_only_does_not_send_an_old_act_proposal(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> tuple[GiveVerdict, DecideVerdict, int]:
        agent, action = await proposed(r)
        me = {"principal": OWNER, "channel": Channel.DASHBOARD}
        await r.mcp.switch_off("example", **me, now=r.clock())  # type: ignore[arg-type]
        both = ("search", "send")  # "send" now ticked "only reads"
        r.clock.now += timedelta(seconds=1)
        signed = r.device.sign(await r.mcp.approve_options("example", PRINT, both))
        await r.mcp.approve("example", PRINT, both, signed, now=r.clock(), principal=OWNER)
        server = next(s.id for s in await r.mcp.servers() if s.name == "example")
        given = await r.give(agent, server, "send")  # given again, as a read tool
        return given, await approve(r, action), len(sends(r))

    assert rig(test_db, library, use) == (GiveVerdict.DONE, DecideVerdict.NOT_GIVEN, 0)


class RejectedWhileSigning:
    """Windows Hello signs, but in that moment the proposal was decided elsewhere (rejected)."""

    def __init__(self, r: Rig) -> None:
        self._r = r
        self._real = r.tools._passkeys
        assert self._real is not None

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        return await self._real.step_up_options(purpose)  # type: ignore[union-attr]

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        signed = await self._real.step_up(purpose, answer, by=OWNER)  # type: ignore[union-attr]
        action = UUID(purpose.rsplit(":", 1)[1])
        await Records(self._r.db.scoped(TENANT, EVA)).reject_action(action, at=self._r.clock())
        return signed


def test_a_proposal_decided_while_signing_is_never_sent(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[DecideVerdict, str, int]:
        _agent, action = await proposed(r)
        p = Proposals(
            r.db,
            TENANT,
            passkeys=RejectedWhileSigning(r),
            tools=r.tools,
            caller=r.caller,
            clock=r.clock,
        )
        r.clock.now += timedelta(seconds=1)
        signed = r.device.sign(await p.options(action))
        verdict = (await p.approve(EVA, action, signed, principal=OWNER)).verdict
        return verdict, (await row(r, action))["status"], len(sends(r))

    assert rig(test_db, library, use) == (DecideVerdict.ALREADY_DECIDED, "rejected", 0)


def test_each_send_checks_the_tool_list_fresh_and_is_recorded_under_its_action(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> tuple[list[DecideVerdict], list[UUID], list[UUID]]:
        agent, first = await proposed(r)
        second = await propose_in_a_run(r, agent, {"to": "ops"})
        verdicts = [await approve(r, first)]
        r.server.listing = FreshListing(fingerprint="f" * 64)  # the server changed between the two sends
        verdicts.append(await approve(r, second))
        async with r.db.scoped(TENANT).connection() as conn:
            runs = await conn.fetch("SELECT run_id FROM agentzaaheen.custom_mcp_calls ORDER BY seq")
        return verdicts, [x["run_id"] for x in runs], [first, second]

    verdicts, recorded, actions = rig(test_db, library, use)
    assert verdicts == [DecideVerdict.SENT, DecideVerdict.SEND_FAILED]
    assert recorded == actions  # one record per send, under the action's own id


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE agentzaaheen.actions SET status = 'approved' WHERE id = $1",  # approved -> approved
        "UPDATE agentzaaheen.actions SET status = 'sent', outcome = 'mcp_call.done', finished_at = now(),"
        " approved_by = $2 WHERE id = $1",  # sent, with another approver
        # No end time.
        "UPDATE agentzaaheen.actions SET status = 'sent', outcome = 'mcp_call.done' WHERE id = $1",
        "UPDATE agentzaaheen.actions SET status = 'failed', finished_at = now() WHERE id = $1",  # no outcome
    ],
)
def test_an_approved_proposal_moves_only_to_a_full_end(
    test_db: ScratchDb, library: RoleLibrary, statement: str
) -> None:
    async def use(r: Rig) -> None:
        _agent, action = await proposed(r)
        await Records(r.db.scoped(TENANT, EVA)).approve_action(action, by=OWNER_ID, at=r.clock())
        async with r.db.scoped(TENANT, EVA).connection() as conn:
            args = [action, uuid4()] if "$2" in statement else [action]
            await conn.execute(statement, *args)

    with pytest.raises(StoreError):
        rig(test_db, library, use)


def test_the_store_never_approves_a_held_proposal_and_lists_by_state(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> tuple[object, list[UUID], list[UUID]]:
        agent, held = await proposed(r, {"to": "Grace Hopper"})
        fine = await propose_in_a_run(r, agent, {"to": "ops"})
        records = Records(r.db.scoped(TENANT, EVA))
        approved = await records.approve_action(held, by=OWNER_ID, at=r.clock())
        await records.reject_action(fine, at=r.clock())
        proposed_now = [a.id for a in await records.actions([ActionStatus.PROPOSED])]
        rejected_now = [a.id for a in await records.actions([ActionStatus.REJECTED])]
        return approved, proposed_now, rejected_now, held, fine  # type: ignore[return-value]

    approved, proposed_now, rejected_now, held, fine = rig(test_db, library, use)  # type: ignore[misc]
    assert approved is None
    assert proposed_now == [held]
    assert rejected_now == [fine]


def test_without_a_passkey_set_up_nothing_is_approved(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[dict[str, object], DecideVerdict, str]:
        _agent, action = await proposed(r)
        p = Proposals(r.db, TENANT, passkeys=None, tools=r.tools, caller=r.caller, clock=r.clock)
        return (
            await p.options(action),
            (await p.approve(EVA, action, {"id": "x"}, principal=OWNER)).verdict,
            (await row(r, action))["status"],
        )

    assert rig(test_db, library, use) == ({}, DecideVerdict.NOT_ALLOWED, "proposed")


def test_a_built_in_jobs_proposal_is_never_sendable(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> DecideVerdict | None:
        _agent, action = await proposed(r)
        records = Records(r.db.scoped(TENANT, EVA))
        mcp = await records.get_action(action)
        assert mcp is not None
        run_of = await records.get_run(mcp.run_id)
        assert run_of is not None
        job_run = run_of.model_copy(update={"id": uuid4(), "agent": "scout"})  # a built-in job, not an agent
        await records.add_run(job_run)
        from_job = mcp.model_copy(update={"id": uuid4(), "run_id": job_run.id, "idempotency_key": "job"})
        assert await records.add_action(from_job)
        return await proposals(r).approvable(EVA, from_job.id)

    assert rig(test_db, library, use) is DecideVerdict.NOT_GIVEN


# ---- the page's words, and proposing again (F20 3c)


def test_the_list_says_when_and_whether_a_send_reached_the_server(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> list[tuple[str, str | None, bool]]:
        agent, sent = await proposed(r)
        await approve(r, sent)  # answered: reached
        timed_out = await propose_in_a_run(r, agent, {"to": "a"})
        r.server.answer = NetError(NetErrorCode.TIMEOUT, "slow")
        await approve(r, timed_out)  # went out, then failed: maybe
        r.server.answer = Answer("ok")
        refused = await propose_in_a_run(r, agent, {"to": "b"})
        waiting = await propose_in_a_run(r, agent, {"to": "c"})
        r.server.listing = FreshListing(fingerprint="f" * 64)
        await approve(r, refused)  # never left (the tools changed: switched off)
        views = {v.id: v for v in await proposals(r).listed(EVA)}
        return [
            (views[a].status, views[a].reached, views[a].created_at is not None)
            for a in (sent, timed_out, refused, waiting)
        ]

    assert rig(test_db, library, use) == [
        ("sent", "yes", True),
        ("failed", "maybe", True),
        ("failed", "no", True),
        ("proposed", None, True),
    ]


def test_the_list_names_the_agent_that_made_each_proposal(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[str | None, str]:
        agent, action = await proposed(r)
        (view,) = [v for v in await proposals(r).listed(EVA) if v.id == action]
        return view.agent, str(agent)

    made_by, agent = rig(test_db, library, use)
    assert made_by == agent


def test_a_failed_proposal_can_be_proposed_again_once(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[list[DecideVerdict], list[tuple[str, object]], DecideVerdict, int]:
        _agent, action = await proposed(r)
        r.server.answer = NetError(NetErrorCode.TIMEOUT, "slow")
        await approve(r, action)
        r.server.answer = Answer("ok")
        p = proposals(r)
        verdicts = [
            (await p.again(EVA, action, principal=OWNER)).verdict,
            (await p.again(EVA, action, principal=OWNER)).verdict,
        ]
        views = await p.listed(EVA)
        fresh = next(v for v in views if v.id != action)
        sent = await approve(r, fresh.id)  # still needs his signature; sent once
        return verdicts, [(v.status, v.arguments) for v in views], sent, len(sends(r))

    verdicts, views, sent, calls = rig(test_db, library, use)
    assert verdicts == [DecideVerdict.PROPOSED_AGAIN, DecideVerdict.ALREADY_DECIDED]
    assert sorted(views, key=lambda v: v[0]) == [("failed", ARGS), ("proposed", ARGS)]
    assert sent is DecideVerdict.SENT
    assert calls == 2  # the timed-out try, then the approved copy
    assert [code for _, code, _ in audited(test_db, "proposal.again")] == [
        "proposal.proposed_again",
        "proposal.already_decided",
    ]


def test_only_a_failed_proposal_is_proposed_again(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[DecideVerdict]:
        agent, sent = await proposed(r)
        waiting = await propose_in_a_run(r, agent, {"to": "x"})
        rejected = await propose_in_a_run(r, agent, {"to": "y"})
        await proposals(r).reject(EVA, rejected, principal=OWNER)
        await approve(r, sent)
        p = proposals(r)
        return [(await p.again(EVA, a, principal=OWNER)).verdict for a in (sent, waiting, rejected, uuid4())]

    assert rig(test_db, library, use) == [
        DecideVerdict.NOT_FAILED,
        DecideVerdict.NOT_FAILED,
        DecideVerdict.NOT_FAILED,
        DecideVerdict.UNKNOWN,
    ]


def test_a_copy_keeps_the_taint_and_a_held_one_is_never_copied_as_passed(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> tuple[bool, bool]:
        _agent, action = await proposed(r, read_first=True)
        r.server.answer = NetError(NetErrorCode.TIMEOUT, "slow")
        await approve(r, action)
        await proposals(r).again(EVA, action, principal=OWNER)
        fresh = next(v for v in await proposals(r).listed(EVA) if v.id != action)
        return fresh.tainted, fresh.held

    assert rig(test_db, library, use) == (True, False)


def test_a_viewer_and_a_member_decide_nothing_and_an_admin_may_reject(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> tuple[list[DecideVerdict], int]:
        _agent, action = await proposed(r)
        p = proposals(r)
        r.clock.now += timedelta(seconds=1)
        signed = r.device.sign(await p.options(action))
        verdicts = [
            (await p.reject(EVA, action, principal=VIEWER)).verdict,
            (await p.again(EVA, action, principal=VIEWER)).verdict,
            (await p.approve(EVA, action, signed, principal=MEMBER)).verdict,  # refused before the signature
            (await p.reject(EVA, action, principal=MEMBER)).verdict,  # members propose; admins decide
            (await p.reject(EVA, action, principal=ADMIN)).verdict,
        ]
        return verdicts, len(sends(r))

    verdicts, sent = rig(test_db, library, use)
    assert verdicts == [
        DecideVerdict.NOT_ALLOWED,
        DecideVerdict.NOT_ALLOWED,
        DecideVerdict.NOT_ALLOWED,
        DecideVerdict.NOT_ALLOWED,
        DecideVerdict.REJECTED,
    ]
    assert sent == 0
