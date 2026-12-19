"""Adding a sender with "Also reply from shared mailboxes" (ADR-SEC-002 amendment b), with no database.

The stand-ins of ``test_policy_email_sender`` (an Outlook plan named ``gmail`` there). The choice is the
owner's, offered only beside a reader that reads shared mailboxes, signed with the start, asks Microsoft for
delegated ``Mail.Send.Shared`` too, and is kept on the sender row only when the grant is exactly that set.
Every id, token and secret is made up at run time; addresses are example.com.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal, Role
from agentzaaheen.core.policy.access import Channel
from agentzaaheen.core.policy.email_connect import SAYS, OAuthOutcome, OAuthVerdict, says, sender_purpose
from agentzaaheen.core.sdk.email import TokenGrant
from agentzaaheen.core.sdk.email_send import GRAPH_MAIL_SEND_SHARED, SENDER_SCOPES
from tests.fixtures.principals import ADMIN, OWNER
from tests.unit.test_policy_email_connect import (
    ACCESS,
    BINDING,
    CLIENT_ID,
    CODE,
    NOW,
    REFRESH,
    WORKSPACE,
    _row,
    run,
)
from tests.unit.test_policy_email_sender import SENDER_GUID, SENDER_SECRET, _mailbox, _World, sender_row

PLAIN = frozenset({"Mail.Send", "User.Read", "offline_access"})
SHARED = PLAIN | {"Mail.Send.Shared"}
ROW = {**_row("live"), "settings": {"client_id": CLIENT_ID, "tenant": "common"}}


def reads_shared(on: bool = True) -> dict[str, object]:
    return {**_mailbox(), "shared_read": on}


def outlook(
    scopes: frozenset[str] = SHARED, *, mailbox: dict[str, object] | None = None, **kw: Any
) -> _World:
    grant = TokenGrant(access_token=ACCESS, scopes=scopes, refresh_token=REFRESH)
    return _World(answer=grant, outlook=True, row=ROW, mailbox=reads_shared() if mailbox is None else mailbox,
                  **kw)  # fmt: skip


def start(world: _World, *, shared: bool = True, principal: Any = OWNER) -> OAuthOutcome:
    return world.start(shared=shared, principal=principal)


def finish(world: _World, *, shared: bool = True, principal: Any = OWNER) -> OAuthOutcome:
    started = start(world, shared=shared, principal=principal)
    assert started.verdict is OAuthVerdict.SENDER_STARTED
    state = str(world.google.urls[-1]["state"])
    return run(world.control.finish(state, CODE, None, principal=principal, channel=Channel.DASHBOARD,
                                    now=NOW + timedelta(minutes=2), binding=BINDING))  # fmt: skip


# ---- starting ---------------------------------------------------------------------------------------------


def test_the_shared_choice_is_signed_with_the_sender() -> None:
    plain = sender_purpose(WORKSPACE, "gmail", SENDER_GUID, SENDER_SECRET, "common")
    shared = sender_purpose(WORKSPACE, "gmail", SENDER_GUID, SENDER_SECRET, "common", shared=True)
    assert shared == f"{plain}:shared"


def test_the_owner_starts_a_sender_asking_for_mail_send_shared_too() -> None:
    world = outlook()
    assert start(world).verdict is OAuthVerdict.SENDER_STARTED
    assert world.google.urls[-1]["scopes"] == SENDER_SCOPES["microsoft"] | {GRAPH_MAIL_SEND_SHARED}
    assert world.hello.purposes == [
        sender_purpose(WORKSPACE, "gmail", SENDER_GUID, SENDER_SECRET, "common", shared=True)
    ]
    assert world.options(shared=True) == {"challenge": "x"}
    assert world.hello.purposes[-1].endswith(":sender:shared")


def test_without_the_choice_nothing_changes() -> None:
    world = outlook(PLAIN)
    assert start(world, shared=False).verdict is OAuthVerdict.SENDER_STARTED
    assert world.google.urls[-1]["scopes"] == SENDER_SCOPES["microsoft"]


def test_an_admin_cannot_make_the_owners_choice_and_nothing_is_signed() -> None:
    world = outlook()
    assert start(world, principal=ADMIN).verdict is OAuthVerdict.NOT_ALLOWED
    assert world.hello.purposes == []
    assert world.google.urls == []


@pytest.mark.parametrize(
    ("world", "code"),
    [
        (lambda: outlook(mailbox=reads_shared(on=False)), OAuthVerdict.SHARED_SEND_NEEDS_READ),
        (lambda: outlook(mailbox=_mailbox()), OAuthVerdict.SHARED_SEND_NEEDS_READ),  # a row from before 0063
        (lambda: _World(mailbox=reads_shared()), OAuthVerdict.SHARED_SEND_NOT_OFFERED),  # Gmail
    ],
)
def test_the_choice_is_offered_only_beside_a_reader_of_shared_mailboxes(
    world: Any, code: OAuthVerdict
) -> None:
    made = world()
    assert start(made).verdict is code
    assert made.google.urls == []
    with pytest.raises(PasskeyError) as caught:
        made.options(shared=True)
    assert caught.value.code == code.value
    assert made.hello.purposes == []
    assert SAYS[code].endswith(".")


# ---- finishing: exactly the set asked for, both ways ------------------------------------------------------


def test_an_exact_grant_keeps_the_choice_on_the_sender_row_and_audits_it() -> None:
    world = outlook()
    assert finish(world).verdict is OAuthVerdict.SENDER_DONE
    [(_n, _sql, args)] = world.ran("INSERT INTO agentzaaheen.email_senders")
    assert args[-3] is True  # shared_send (then the sender's own client id and directory)
    assert "email.sender_connected" in world.audited()
    [connected] = [a for a in world.pool.audits() if a[4] == "email.sender_connected"]
    details = connected[10]
    assert isinstance(details, dict)
    assert details["shared"] is True  # the audit entry's details name the choice


def test_a_plain_sender_keeps_no_choice() -> None:
    world = outlook(PLAIN)
    assert finish(world, shared=False).verdict is OAuthVerdict.SENDER_DONE
    [(_n, _sql, args)] = world.ran("INSERT INTO agentzaaheen.email_senders")
    assert args[-3] is False


@pytest.mark.parametrize(
    ("shared", "scopes", "verdict"),
    [
        (False, SHARED, OAuthVerdict.SENDER_SCOPES_EXTRA),  # never asked for it: one too many
        (True, PLAIN, OAuthVerdict.SENDER_SCOPES_MISSING),  # asked for it and did not get it
        (True, SHARED | {"Mail.Read.Shared"}, OAuthVerdict.SENDER_SCOPES_EXTRA),
        (True, SHARED | {"Mail.ReadWrite.Shared"}, OAuthVerdict.SENDER_SCOPES_EXTRA),
        (True, SHARED | {".default"}, OAuthVerdict.SENDER_SCOPES_EXTRA),
    ],
)
def test_a_grant_not_exactly_the_set_asked_for_is_refused_and_nothing_kept(
    shared: bool, scopes: frozenset[str], verdict: OAuthVerdict
) -> None:
    world = outlook(scopes)
    assert finish(world, shared=shared).verdict is verdict
    assert world.ran("INSERT INTO agentzaaheen.email_senders") == []
    assert world.sealer.sealed == []
    assert "email.scope_refused" in world.audited()
    assert "Mail.Send.Shared" in says(verdict, "microsoft")


def test_a_reader_connected_again_without_shared_mailboxes_meanwhile_keeps_no_sender() -> None:
    world = outlook()
    assert start(world).verdict is OAuthVerdict.SENDER_STARTED
    world.pool.mailbox = reads_shared(on=False)  # the reader was connected again, unticked
    state = str(world.google.urls[-1]["state"])
    back = run(world.control.finish(state, CODE, None, principal=OWNER, channel=Channel.DASHBOARD,
                                    now=NOW + timedelta(minutes=2), binding=BINDING))  # fmt: skip
    assert back.verdict is OAuthVerdict.SHARED_SEND_NEEDS_READ
    assert world.ran("INSERT INTO agentzaaheen.email_senders") == []


def test_an_owner_lowered_to_admin_cannot_finish_the_shared_sign_in() -> None:
    world = outlook()
    assert start(world).verdict is OAuthVerdict.SENDER_STARTED
    state = str(world.google.urls[-1]["state"])
    lowered = Principal(role=Role.ADMIN, user_id=OWNER.user_id)  # the same person, no longer the owner
    back = run(world.control.finish(state, CODE, None, principal=lowered, channel=Channel.DASHBOARD,
                                    now=NOW + timedelta(minutes=2), binding=BINDING))  # fmt: skip
    assert back.verdict is OAuthVerdict.NOT_ALLOWED
    assert world.ran("INSERT INTO agentzaaheen.email_senders") == []


# ---- the card ---------------------------------------------------------------------------------------------


def test_the_card_says_whether_the_reader_reads_and_the_sender_replies_from_shared_mailboxes() -> None:
    from tests.unit.test_policy_email_sender import world_row  # noqa: PLC0415  # its ConnectionRow builder

    world = outlook(sender={**sender_row("live"), "shared_send": True})
    found = run(world.control.mail_status([world_row()], NOW - timedelta(days=1)))
    assert (found["gmail"].shared_read, found["gmail"].sender_shared) == (True, True)
    plain = outlook(mailbox=_mailbox(), sender=sender_row("live"))
    found = run(plain.control.mail_status([world_row()], NOW - timedelta(days=1)))
    assert (found["gmail"].shared_read, found["gmail"].sender_shared) == (False, False)
