"""Who may do what, from where (test IDs ``mcp/ai_operator_cannot_approve``,
``notify/cannot_approve``, ``auth/stepup_required``; ADR-042's access table)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from agentzaaheen.core.policy import (
    ACCESS,
    BOARD_OPS,
    INCREASES_RISK,
    MEMBER_OPS,
    OWN_ACCOUNT_OPS,
    PEOPLE,
    REDUCES_RISK,
    STEP_UP_MAX_AGE,
    AccessDecision,
    Channel,
    Operation,
    Principal,
    Role,
    Rule,
    authorize,
    is_person,
    may_on_dashboard,
)

NOW = datetime(2026, 10, 17, 9, 0, tzinfo=UTC)
FRESH = NOW - timedelta(minutes=5)
PHONE = [Channel.TELEGRAM, Channel.VOICE, Channel.NTFY]
OWNER_ONLY = {
    Operation.ERASE_WORKSPACE,
    Operation.EDIT_TENANT_SETTINGS,
    Operation.EDIT_POLICY,
    Operation.TRUST_MODEL_HOST,  # customer data may go to a model host: the owner's word (ADR-046)
    Operation.SEND_SEVERE_EMAIL,  # a severe (L4) reply leaves on the owner's word (ADR-SEC-002 rule 3)
    Operation.CONFIRM_NO_CUSTOMER_NAMES,  # an empty name list lets replies through (8 Dec 2026)
    Operation.REMOVE_CUSTOMER_NAMES,  # a name off the list lets text holding it through (14 Dec 2026)
    Operation.CHANGE_ADMIN,  # who is an admin or owner is the owner's to say (ADR-042 slice 4)
    Operation.LEAVE_STANDBY,  # a standby copy goes live: it reads mail and sends (ADR-047)
    Operation.ADD_SHARED_MAILBOX,  # one more mailbox read (ADR-SEC-020)
    Operation.REMOVE_SHARED_MAILBOX,  # the owner keeps the list of shared mailboxes (ADR-SEC-020)
    Operation.ACCEPT_UNTRUSTED_LESSON,  # a Board reviewer's words become advice agents read (ADR-050)
    Operation.BOARD_ON,  # a model may decide for the owner (ADR-051)
    Operation.RAISE_BOARD_CAP,  # more Board decisions a day (ADR-051)
    Operation.PUT_BOARD_KIND_BACK,  # the Board decides a kind of work again (ADR-051)
    Operation.CONNECT_PUBLISHER,  # a key that can write to a repository (ADR-SEC-024)
    Operation.CHANGE_PUBLISHER_FOLDER,  # where published files go (ADR-SEC-024)
}


def test_publishing_is_a_persons_passkey_and_only_the_owner_connects_the_publisher() -> None:
    assert ACCESS[Operation.PUBLISH_RESULT] == Rule(Role.ADMIN, step_up=True)
    assert ACCESS[Operation.CONNECT_PUBLISHER] == Rule(Role.OWNER, step_up=True)
    assert ACCESS[Operation.CHANGE_PUBLISHER_FOLDER] == Rule(Role.OWNER, step_up=True)
    assert ACCESS[Operation.DISCONNECT_PUBLISHER] == Rule(Role.ADMIN, step_up=False)
    for system in (Role.BOARD, Role.AI_OPERATOR, Role.AGENT_AUDITOR):  # never a model, from anywhere
        for channel in Channel:
            assert not authorize(system, Operation.PUBLISH_RESULT, channel, step_up_at=FRESH, now=NOW).allowed


def test_shared_mailboxes_are_the_owners_alone_with_a_passkey_both_ways() -> None:
    for operation in (Operation.ADD_SHARED_MAILBOX, Operation.REMOVE_SHARED_MAILBOX):
        assert ACCESS[operation] == Rule(Role.OWNER, step_up=True)
        admin = authorize(Role.ADMIN, operation, Channel.DASHBOARD, step_up_at=FRESH, now=NOW)
        assert not admin.allowed
        unsigned = authorize(Role.OWNER, operation, Channel.DASHBOARD, step_up_at=None, now=NOW)
        assert not unsigned.allowed
        assert authorize(Role.OWNER, operation, Channel.DASHBOARD, step_up_at=FRESH, now=NOW).allowed


def test_sending_a_reply_is_an_admins_passkey_a_severe_one_the_owners_and_a_sender_stops_freely() -> None:
    assert ACCESS[Operation.SEND_EMAIL] == Rule(Role.ADMIN, step_up=True)
    assert ACCESS[Operation.SEND_SEVERE_EMAIL] == Rule(Role.OWNER, step_up=True)
    assert ACCESS[Operation.CONNECT_EMAIL_SENDER] == Rule(Role.ADMIN, step_up=True)
    assert ACCESS[Operation.DISCONNECT_EMAIL_SENDER] == Rule(Role.ADMIN, step_up=False)
    member = authorize(Role.MEMBER, Operation.SEND_EMAIL, Channel.DASHBOARD, step_up_at=FRESH, now=NOW)
    assert (member.allowed, member.reason) == (False, "access.needs_admin")


def test_risk_sets_cover_every_operation_exactly_once() -> None:
    assert set(Operation) == REDUCES_RISK | INCREASES_RISK
    assert not REDUCES_RISK & INCREASES_RISK
    assert Operation.APPROVE_ACTION in INCREASES_RISK
    assert Operation.STOP_ALL in REDUCES_RISK


def test_the_table_lists_every_operation_and_a_step_up_exactly_for_the_risky_ones() -> None:
    assert set(ACCESS) == set(Operation)
    assert {op for op, rule in ACCESS.items() if rule.step_up} == INCREASES_RISK
    assert ACCESS[Operation.VIEW].lowest is Role.VIEWER
    assert ACCESS[Operation.STOP_ALL].lowest is Role.ADMIN  # the whole tenant stops
    assert {op for op, rule in ACCESS.items() if rule.lowest is Role.OWNER} == OWNER_ONLY
    assert {op for op, rule in ACCESS.items() if rule.lowest is Role.MEMBER} == MEMBER_OPS
    assert {op for op, rule in ACCESS.items() if rule.lowest is Role.VIEWER} == OWN_ACCOUNT_OPS | {
        Operation.VIEW
    }
    assert MEMBER_OPS < REDUCES_RISK
    admin_reducing = REDUCES_RISK - MEMBER_OPS - OWN_ACCOUNT_OPS - {Operation.VIEW}
    assert all(ACCESS[op] == Rule(Role.ADMIN, step_up=False) for op in admin_reducing)
    assert all(ACCESS[op].lowest is Role.ADMIN for op in INCREASES_RISK - OWNER_ONLY - OWN_ACCOUNT_OPS)


def test_every_person_manages_their_own_passkeys_and_adding_or_removing_needs_a_step_up() -> None:
    assert ACCESS[Operation.ADD_PASSKEY] == Rule(Role.VIEWER, step_up=True)
    assert ACCESS[Operation.REMOVE_PASSKEY] == Rule(Role.VIEWER, step_up=True)
    assert ACCESS[Operation.RENAME_PASSKEY] == Rule(Role.VIEWER, step_up=False)
    for role in PEOPLE:
        for op in OWN_ACCOUNT_OPS:
            assert authorize(role, op, Channel.DASHBOARD, step_up_at=FRESH, now=NOW).allowed
        stale = authorize(role, Operation.ADD_PASSKEY, Channel.DASHBOARD, step_up_at=None, now=NOW)
        assert (stale.allowed, stale.reason) == (False, "access.needs_fresh_passkey")
    for system in (Role.AI_OPERATOR, Role.AGENT_AUDITOR, Role.BOARD):
        assert not authorize(
            system, Operation.RENAME_PASSKEY, Channel.DASHBOARD, step_up_at=FRESH, now=NOW
        ).allowed


@pytest.mark.parametrize("operation", list(Operation))
@pytest.mark.parametrize("channel", list(Channel))
def test_ai_operator_only_ever_reads_over_mcp(operation: Operation, channel: Channel) -> None:
    decision = authorize(Role.AI_OPERATOR, operation, channel, step_up_at=FRESH, now=NOW)
    assert decision.allowed == (operation is Operation.VIEW and channel is Channel.MCP)


@pytest.mark.parametrize("operation", list(Operation))
def test_viewer_only_reads_on_the_dashboard_and_manages_their_own_passkeys(operation: Operation) -> None:
    decision = authorize(Role.VIEWER, operation, Channel.DASHBOARD, step_up_at=FRESH, now=NOW)
    own = operation is Operation.VIEW or operation in OWN_ACCOUNT_OPS
    assert decision.allowed == own
    if not own:
        assert decision.reason == "access.viewer_read_only"
    assert not authorize(Role.VIEWER, Operation.VIEW, Channel.TELEGRAM, step_up_at=None, now=NOW).allowed


@pytest.mark.parametrize("operation", list(Operation))
def test_agent_auditor_can_only_pause(operation: Operation) -> None:
    decision = authorize(Role.AGENT_AUDITOR, operation, Channel.SYSTEM, step_up_at=None, now=NOW)
    assert decision.allowed == (operation is Operation.PAUSE_AGENT)
    assert not authorize(
        Role.AGENT_AUDITOR, Operation.PAUSE_AGENT, Channel.TELEGRAM, step_up_at=None, now=NOW
    ).allowed


@pytest.mark.parametrize("operation", sorted(REDUCES_RISK - MEMBER_OPS - OWN_ACCOUNT_OPS - {Operation.VIEW}))
def test_a_member_may_not_run_the_place_even_where_it_reduces_risk(operation: Operation) -> None:
    refused = authorize(Role.MEMBER, operation, Channel.DASHBOARD, step_up_at=None, now=NOW)
    assert (refused.allowed, refused.reason) == (False, "access.needs_admin")
    assert authorize(Role.ADMIN, operation, Channel.DASHBOARD, step_up_at=None, now=NOW).allowed


@pytest.mark.parametrize("operation", sorted(MEMBER_OPS | {Operation.VIEW}))
def test_a_member_may_pull_the_brake_but_not_stop_everything_or_approve(operation: Operation) -> None:
    assert authorize(Role.MEMBER, operation, Channel.DASHBOARD, step_up_at=None, now=NOW).allowed
    stop = authorize(Role.MEMBER, Operation.STOP_ALL, Channel.DASHBOARD, step_up_at=None, now=NOW)
    assert (stop.allowed, stop.reason) == (False, "access.needs_admin")
    approve = authorize(Role.MEMBER, Operation.APPROVE_ACTION, Channel.DASHBOARD, step_up_at=FRESH, now=NOW)
    assert (approve.allowed, approve.reason) == (False, "access.needs_admin")


@pytest.mark.parametrize("operation", sorted(INCREASES_RISK))
@pytest.mark.parametrize("role", [Role.ADMIN, Role.OWNER])
def test_an_admin_approves_with_a_fresh_passkey_and_only_the_owner_erases(
    operation: Operation, role: Role
) -> None:
    decision = authorize(role, operation, Channel.DASHBOARD, step_up_at=FRESH, now=NOW)
    if role is Role.ADMIN and operation in OWNER_ONLY:
        assert (decision.allowed, decision.reason) == (False, "access.needs_owner")
    else:
        assert (decision.allowed, decision.reason) == (True, "access.step_up_ok")


@pytest.mark.parametrize("operation", sorted(REDUCES_RISK))
@pytest.mark.parametrize("channel", [Channel.DASHBOARD, *PHONE])
def test_the_owner_can_reduce_risk_from_any_channel(operation: Operation, channel: Channel) -> None:
    assert authorize(Role.OWNER, operation, channel, step_up_at=None, now=NOW).allowed


@pytest.mark.parametrize("channel", PHONE)
@pytest.mark.parametrize("role", [Role.ADMIN, Role.MEMBER])
def test_phone_and_voice_stay_the_owners_only(channel: Channel, role: Role) -> None:
    decision = authorize(role, Operation.PAUSE_AGENT, channel, step_up_at=None, now=NOW)
    assert (decision.allowed, decision.reason) == (False, "access.channel_owner_only")


@pytest.mark.parametrize("operation", sorted(INCREASES_RISK))
@pytest.mark.parametrize("channel", PHONE)
def test_nothing_risky_from_phone_or_voice_even_with_a_passkey(
    operation: Operation, channel: Channel
) -> None:
    decision = authorize(Role.OWNER, operation, channel, step_up_at=FRESH, now=NOW)
    assert not decision.allowed
    assert decision.reason == "access.needs_dashboard"


@pytest.mark.parametrize("operation", sorted(INCREASES_RISK))
def test_risky_operations_need_a_fresh_passkey(operation: Operation) -> None:
    assert authorize(Role.OWNER, operation, Channel.DASHBOARD, step_up_at=FRESH, now=NOW).allowed
    stale = NOW - STEP_UP_MAX_AGE - timedelta(seconds=1)
    for step_up in (None, stale, NOW + timedelta(seconds=1)):
        decision = authorize(Role.OWNER, operation, Channel.DASHBOARD, step_up_at=step_up, now=NOW)
        assert not decision.allowed
        assert decision.reason == "access.needs_fresh_passkey"


def test_step_up_exactly_at_the_limit_still_counts() -> None:
    edge = NOW - STEP_UP_MAX_AGE
    assert authorize(
        Role.OWNER, Operation.APPROVE_ACTION, Channel.DASHBOARD, step_up_at=edge, now=NOW
    ).allowed


def test_naive_times_never_count_as_a_step_up() -> None:
    naive = datetime(2026, 10, 17, 8, 59)  # noqa: DTZ001  # proving naive times are refused
    assert not authorize(
        Role.OWNER, Operation.APPROVE_ACTION, Channel.DASHBOARD, step_up_at=naive, now=NOW
    ).allowed


@pytest.mark.parametrize("channel", [Channel.MCP, Channel.SYSTEM])
@pytest.mark.parametrize("role", PEOPLE)
def test_people_do_not_act_through_machine_channels(channel: Channel, role: Role) -> None:
    decision = authorize(role, Operation.VIEW, channel, step_up_at=FRESH, now=NOW)
    assert (decision.allowed, decision.reason) == (False, "access.channel_not_for_people")


@pytest.mark.parametrize("role", ["viewer", "chairman", "admin", "owner", None])
def test_anything_that_is_not_a_real_role_is_denied(role: object) -> None:
    decision = authorize(
        role,  # type: ignore[arg-type]  # proving raw values from a DB or token fail closed
        Operation.APPROVE_ACTION,
        Channel.DASHBOARD,
        step_up_at=FRESH,
        now=NOW,
    )
    assert not decision.allowed
    assert decision.reason == "access.unknown_role"


def test_an_operation_that_is_not_listed_is_denied() -> None:
    decision = authorize(
        Role.OWNER,
        "delete_everything",  # type: ignore[arg-type]  # proving an unknown operation fails closed
        Channel.DASHBOARD,
        step_up_at=FRESH,
        now=NOW,
    )
    assert (decision.allowed, decision.reason) == (False, "access.not_listed")


def test_a_principal_names_a_person_by_id_and_a_system_actor_by_role() -> None:
    user = uuid4()
    person = Principal(role=Role.ADMIN, user_id=user)
    assert person.actor == f"user:{user}"
    assert is_person(person.actor)
    assert person.signed_by(user)
    assert not person.signed_by(uuid4())
    assert not person.signed_by(None)
    operator = Principal.system(Role.AI_OPERATOR)
    assert (operator.actor, Principal.system(Role.AGENT_AUDITOR).actor) == (
        "system:ai-operator",
        "system:agent-auditor",
    )
    assert not operator.signed_by(None)  # a system actor never signs a step-up
    assert not is_person("user:chairman")  # read on old rows, never written again
    assert not is_person(operator.actor)


@pytest.mark.parametrize(
    ("role", "user"),
    [
        (Role.OWNER, None),
        (Role.VIEWER, None),
        (Role.AI_OPERATOR, uuid4()),
        (Role.AGENT_AUDITOR, uuid4()),
        (Role.BOARD, uuid4()),
    ],
)
def test_a_person_needs_an_id_and_a_system_actor_has_none(role: Role, user: object) -> None:
    with pytest.raises(ValueError, match="user id"):
        Principal(role=role, user_id=user)


def test_may_on_dashboard_asks_as_if_signed_just_now() -> None:
    assert may_on_dashboard(Role.ADMIN, Operation.CONNECT_CONNECTOR, NOW)
    assert not may_on_dashboard(Role.MEMBER, Operation.CONNECT_CONNECTOR, NOW)
    assert not may_on_dashboard(Role.ADMIN, Operation.EDIT_TENANT_SETTINGS, NOW)
    assert may_on_dashboard(Role.OWNER, Operation.EDIT_TENANT_SETTINGS, NOW)


def test_model_hosts_follow_the_direction_of_risk() -> None:
    """ADR-046 slice 4: adding and moving a job need a passkey; trust is the owner's; the rest close doors."""
    assert ACCESS[Operation.ADD_MODEL_HOST] == Rule(Role.ADMIN, step_up=True)
    assert ACCESS[Operation.ASSIGN_MODEL_JOB] == Rule(Role.ADMIN, step_up=True)
    assert ACCESS[Operation.TRUST_MODEL_HOST] == Rule(Role.OWNER, step_up=True)
    for op in (Operation.TEST_MODEL_HOST, Operation.UNTRUST_MODEL_HOST, Operation.REMOVE_MODEL_HOST):
        assert ACCESS[op] == Rule(Role.ADMIN, step_up=False)
    assert not may_on_dashboard(Role.ADMIN, Operation.TRUST_MODEL_HOST, NOW)
    assert may_on_dashboard(Role.OWNER, Operation.TRUST_MODEL_HOST, NOW)
    assert not may_on_dashboard(Role.MEMBER, Operation.REMOVE_MODEL_HOST, NOW)


def test_email_triage_lists_follow_the_direction_of_risk() -> None:
    """ADR-042 amendment a: members read; admins raise classes; lowering them needs their passkey."""
    assert ACCESS[Operation.READ_EMAIL_SETTINGS] == Rule(Role.MEMBER, step_up=False)
    assert ACCESS[Operation.RAISE_EMAIL_TRIAGE] == Rule(Role.ADMIN, step_up=False)
    assert ACCESS[Operation.LOWER_EMAIL_TRIAGE] == Rule(Role.ADMIN, step_up=True)
    viewer = authorize(
        Role.VIEWER, Operation.READ_EMAIL_SETTINGS, Channel.DASHBOARD, step_up_at=None, now=NOW
    )
    assert not viewer.allowed
    unsigned = authorize(
        Role.ADMIN, Operation.LOWER_EMAIL_TRIAGE, Channel.DASHBOARD, step_up_at=None, now=NOW
    )
    assert not unsigned.allowed
    assert may_on_dashboard(Role.ADMIN, Operation.LOWER_EMAIL_TRIAGE, NOW)
    assert not may_on_dashboard(Role.MEMBER, Operation.RAISE_EMAIL_TRIAGE, NOW)


def test_marking_an_email_dealt_with_is_an_admins_without_a_passkey() -> None:
    """The Email tab (0059): a mark only takes an email off a person's list; its class never changes."""
    assert ACCESS[Operation.MARK_EMAIL] == Rule(Role.ADMIN, step_up=False)
    assert may_on_dashboard(Role.ADMIN, Operation.MARK_EMAIL, NOW)
    assert not may_on_dashboard(Role.MEMBER, Operation.MARK_EMAIL, NOW)


def test_marking_every_waiting_email_is_an_admins_with_a_fresh_passkey() -> None:
    """19 Dec 2026: Mark all as Not important clears the list unseen: signed for exactly that."""
    assert Operation.MARK_EMAIL_ALL in INCREASES_RISK
    assert ACCESS[Operation.MARK_EMAIL_ALL] == Rule(Role.ADMIN, step_up=True)
    for role in (Role.ADMIN, Role.OWNER):
        assert may_on_dashboard(role, Operation.MARK_EMAIL_ALL, NOW)
        unsigned = authorize(role, Operation.MARK_EMAIL_ALL, Channel.DASHBOARD, step_up_at=None, now=NOW)
        assert unsigned == AccessDecision(allowed=False, reason="access.needs_fresh_passkey")
        signed = authorize(role, Operation.MARK_EMAIL_ALL, Channel.DASHBOARD, step_up_at=FRESH, now=NOW)
        assert signed.allowed
    for role in (Role.MEMBER, Role.VIEWER):
        assert not may_on_dashboard(role, Operation.MARK_EMAIL_ALL, NOW)
    owner_phone = authorize(Role.OWNER, Operation.MARK_EMAIL_ALL, Channel.TELEGRAM, step_up_at=FRESH, now=NOW)
    assert not owner_phone.allowed


def test_writing_a_reply_is_an_admins_without_a_passkey_and_sending_it_still_needs_one() -> None:
    """ADR-SEC-002 amendment d: a person's reply is a draft only; approve and send keeps its passkey."""
    assert ACCESS[Operation.WRITE_EMAIL_REPLY] == Rule(Role.ADMIN, step_up=False)
    assert may_on_dashboard(Role.ADMIN, Operation.WRITE_EMAIL_REPLY, NOW)
    assert may_on_dashboard(Role.OWNER, Operation.WRITE_EMAIL_REPLY, NOW)
    assert not may_on_dashboard(Role.MEMBER, Operation.WRITE_EMAIL_REPLY, NOW)
    assert not may_on_dashboard(Role.VIEWER, Operation.WRITE_EMAIL_REPLY, NOW)
    assert ACCESS[Operation.SEND_EMAIL] == Rule(Role.ADMIN, step_up=True)


def test_only_the_owner_says_there_are_no_customer_names_and_an_admin_may_take_it_back() -> None:
    assert ACCESS[Operation.CONFIRM_NO_CUSTOMER_NAMES] == Rule(Role.OWNER, step_up=True)
    assert ACCESS[Operation.WITHDRAW_NO_CUSTOMER_NAMES] == Rule(Role.ADMIN, step_up=False)
    assert not may_on_dashboard(Role.ADMIN, Operation.CONFIRM_NO_CUSTOMER_NAMES, NOW)
    assert may_on_dashboard(Role.OWNER, Operation.CONFIRM_NO_CUSTOMER_NAMES, NOW)
    assert not authorize(
        Role.OWNER, Operation.CONFIRM_NO_CUSTOMER_NAMES, Channel.DASHBOARD, step_up_at=None, now=NOW
    ).allowed
    assert may_on_dashboard(Role.ADMIN, Operation.WITHDRAW_NO_CUSTOMER_NAMES, NOW)
    assert not may_on_dashboard(Role.MEMBER, Operation.WITHDRAW_NO_CUSTOMER_NAMES, NOW)


def test_only_the_owner_takes_names_off_the_customer_name_list_with_a_passkey() -> None:
    assert ACCESS[Operation.REMOVE_CUSTOMER_NAMES] == Rule(Role.OWNER, step_up=True)
    assert Operation.REMOVE_CUSTOMER_NAMES in INCREASES_RISK
    assert not may_on_dashboard(Role.ADMIN, Operation.REMOVE_CUSTOMER_NAMES, NOW)
    assert may_on_dashboard(Role.OWNER, Operation.REMOVE_CUSTOMER_NAMES, NOW)
    assert not authorize(
        Role.OWNER, Operation.REMOVE_CUSTOMER_NAMES, Channel.DASHBOARD, step_up_at=None, now=NOW
    ).allowed


def test_the_members_page_follows_the_direction_of_risk() -> None:
    assert ACCESS[Operation.INVITE_PERSON] == Rule(Role.ADMIN, step_up=True)
    assert ACCESS[Operation.RAISE_ROLE] == Rule(Role.ADMIN, step_up=True)
    assert ACCESS[Operation.DISABLE_PERSON] == Rule(Role.ADMIN, step_up=True)  # for good: a passkey
    assert ACCESS[Operation.REVOKE_INVITE] == Rule(Role.ADMIN, step_up=False)
    assert ACCESS[Operation.LOWER_ROLE] == Rule(Role.ADMIN, step_up=False)
    assert ACCESS[Operation.CHANGE_ADMIN] == Rule(Role.OWNER, step_up=True)


def test_the_chat_asking_before_it_acts_follows_the_direction_of_risk() -> None:
    """ADR-SEC-019: "always allow" raises risk (an admin's passkey); revoking one is a member's brake."""
    assert ACCESS[Operation.ALWAYS_ALLOW_CHAT_ACTION] == Rule(Role.ADMIN, step_up=True)
    assert ACCESS[Operation.REVOKE_CHAT_ALLOW] == Rule(Role.MEMBER, step_up=False)
    assert ACCESS[Operation.CHAT_TEST_NOTE] == Rule(Role.MEMBER, step_up=False)  # it changes nothing
    assert not may_on_dashboard(Role.MEMBER, Operation.ALWAYS_ALLOW_CHAT_ACTION, NOW)
    assert not authorize(
        Role.ADMIN, Operation.ALWAYS_ALLOW_CHAT_ACTION, Channel.DASHBOARD, step_up_at=None, now=NOW
    ).allowed
    assert may_on_dashboard(Role.ADMIN, Operation.ALWAYS_ALLOW_CHAT_ACTION, NOW)
    assert not may_on_dashboard(Role.VIEWER, Operation.REVOKE_CHAT_ALLOW, NOW)
    assert not may_on_dashboard(Role.VIEWER, Operation.CHAT_TEST_NOTE, NOW)


def test_deciding_a_chain_result_is_an_admins_without_a_passkey() -> None:
    """ADR-049 slice d: accepting or setting aside a chain run's result sends nothing: no passkey."""
    assert Operation.DECIDE_CHAIN_RESULT in REDUCES_RISK
    assert ACCESS[Operation.DECIDE_CHAIN_RESULT] == Rule(Role.ADMIN, step_up=False)
    assert may_on_dashboard(Role.ADMIN, Operation.DECIDE_CHAIN_RESULT, NOW)
    assert may_on_dashboard(Role.OWNER, Operation.DECIDE_CHAIN_RESULT, NOW)
    assert not may_on_dashboard(Role.MEMBER, Operation.DECIDE_CHAIN_RESULT, NOW)
    assert not may_on_dashboard(Role.VIEWER, Operation.DECIDE_CHAIN_RESULT, NOW)


@pytest.mark.parametrize("operation", list(Operation))
@pytest.mark.parametrize("channel", list(Channel))
def test_the_board_only_decides_chain_results_from_the_system(operation: Operation, channel: Channel) -> None:
    """ADR-051 decision 1: a closed list, Channel.SYSTEM only, never with a passkey's help."""
    decision = authorize(Role.BOARD, operation, channel, step_up_at=FRESH, now=NOW)
    assert decision.allowed == (operation is Operation.DECIDE_CHAIN_RESULT and channel is Channel.SYSTEM)
    assert {Operation.DECIDE_CHAIN_RESULT} == BOARD_OPS
    if not decision.allowed:
        assert decision.reason == "access.board_decides_only"


def test_the_board_switch_is_the_owners_with_a_passkey_and_anyone_running_the_place_switches_it_off() -> None:
    for op in (Operation.BOARD_ON, Operation.RAISE_BOARD_CAP, Operation.PUT_BOARD_KIND_BACK):
        assert ACCESS[op] == Rule(Role.OWNER, step_up=True)
        assert not authorize(Role.ADMIN, op, Channel.DASHBOARD, step_up_at=FRESH, now=NOW).allowed
        assert not authorize(Role.OWNER, op, Channel.DASHBOARD, step_up_at=None, now=NOW).allowed
    for op in (Operation.BOARD_OFF, Operation.LOWER_BOARD_CAP, Operation.TAKE_BOARD_KIND_OFF):
        assert ACCESS[op] == Rule(Role.ADMIN, step_up=False)
        assert authorize(Role.ADMIN, op, Channel.DASHBOARD, step_up_at=None, now=NOW).allowed
        assert not authorize(Role.MEMBER, op, Channel.DASHBOARD, step_up_at=None, now=NOW).allowed
    assert Principal.system(Role.BOARD).actor == "system:board"
