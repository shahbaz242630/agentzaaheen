"""Replying from an Outlook shared mailbox (ADR-SEC-002 amendment b): the scopes, the hash, the call.

A ``httpx.MockTransport`` plays Graph and Gmail (the helpers of ``test_net_email_send``); nothing reaches a
provider. Every address is example.com / example.org and made up here; every token is made up at run time.
"""

from __future__ import annotations

import json

import httpx
import pytest

from agentzaaheen.core.net import NetError
from agentzaaheen.core.net.gmail import GmailClient
from agentzaaheen.core.net.outlook import OutlookClient, OutlookSender
from agentzaaheen.core.sdk.email import ScopeVerdict, judge_grant
from agentzaaheen.core.sdk.email_send import (
    GRAPH_MAIL_SEND_SHARED,
    SENDER_SCOPES,
    SHARED_SEND_AS_REFUSED,
    SendAnswer,
    content_hash,
    gmail_raw,
    sender_scopes,
    shared_send_offered,
)
from tests.unit.test_net_email_send import AFTER, TOKEN, google, microsoft, reply, run

HELP = "help@example.com"
BASE = SENDER_SCOPES["microsoft"]
SHARED = frozenset({GRAPH_MAIL_SEND_SHARED})


# ---- the scopes and the hash, in pure code ----------------------------------------------------------------


def test_the_shared_choice_adds_exactly_mail_send_shared_for_outlook_only() -> None:
    assert sender_scopes("microsoft", shared=False) == BASE
    assert sender_scopes("microsoft", shared=True) == BASE | SHARED
    assert sender_scopes("google", shared=False) == SENDER_SCOPES["google"]
    assert shared_send_offered("microsoft")
    assert not shared_send_offered("google")
    with pytest.raises(ValueError, match="cannot reply from shared mailboxes"):
        sender_scopes("google", shared=True)


@pytest.mark.parametrize(
    ("shared", "granted", "verdict"),
    [
        (False, BASE, ScopeVerdict.EXACT),
        (False, BASE | SHARED, ScopeVerdict.EXTRA),  # never asked for it: one too many
        (True, BASE | SHARED, ScopeVerdict.EXACT),
        (True, BASE, ScopeVerdict.MISSING),  # asked for it and did not get it
        (
            True,
            frozenset({"Mail.Send", "User.Read", "offline_access", "Mail.Send.Shared"}),
            ScopeVerdict.EXACT,
        ),
        (True, BASE | SHARED | {"https://graph.microsoft.com/Mail.Read.Shared"}, ScopeVerdict.EXTRA),
        (True, BASE | SHARED | {"https://graph.microsoft.com/Mail.ReadWrite.Shared"}, ScopeVerdict.EXTRA),
        (True, BASE | SHARED | {"https://graph.microsoft.com/.default"}, ScopeVerdict.EXTRA),
    ],
)
def test_a_sender_grant_is_judged_exactly_both_ways(
    shared: bool, granted: frozenset[str], verdict: ScopeVerdict
) -> None:
    assert judge_grant("microsoft", sender_scopes("microsoft", shared=shared), granted) is verdict


def test_the_passkey_signs_the_shared_mailbox_and_nothing_changes_without_one() -> None:
    words = ("customer@example.org", "Re: Order", "Thanks, we are on it.", "thread-1")
    plain = content_hash(*words)
    assert content_hash(*words, None) == plain
    shared = content_hash(*words, HELP)
    other = content_hash(*words, "sales@example.com")
    assert len({plain, shared, other}) == 3
    assert reply(mailbox=HELP).digest == shared
    assert reply().digest == plain


def test_gmail_has_no_shared_mailboxes_to_reply_from_or_look_in() -> None:
    with pytest.raises(ValueError, match="no shared mailboxes"):
        gmail_raw(reply(mailbox=HELP))
    gmail = GmailClient(google(lambda _: httpx.Response(200)))
    with pytest.raises(NetError):
        run(gmail.sent_since(TOKEN, "thread-1", AFTER, mailbox=HELP))


# ---- Graph: the one reply from the shared mailbox ---------------------------------------------------------


def test_outlook_replies_from_the_shared_mailbox_on_its_own_message() -> None:
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(202)

    answer = run(OutlookSender(microsoft(handle)).send(TOKEN, reply(mailbox=HELP)))
    assert answer == SendAnswer("sent", "yes", "email.sent", None)
    [request] = sent
    assert (request.method, request.url.raw_path.decode()) == (
        "POST",
        "/v1.0/users/help%40example.com/messages/AAMkAG-1=/reply",
    )
    message = json.loads(request.content)["message"]
    assert message["toRecipients"] == [{"emailAddress": {"address": "customer@example.org"}}]
    assert (message["ccRecipients"], message["bccRecipients"]) == ([], [])
    assert "from" not in message  # the mailbox in the path sends: nothing in the body names another


def test_microsoft_refusing_send_as_is_its_own_plain_code_never_retried() -> None:
    calls: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(403, json={"error": {"code": "ErrorSendAsDenied"}})

    answer = run(OutlookSender(microsoft(handle)).send(TOKEN, reply(mailbox=HELP)))
    assert answer == SendAnswer("failed", "yes", SHARED_SEND_AS_REFUSED)
    assert len(calls) == 1
    # The connected mailbox's own 403 is still the sender's access being refused.
    assert run(OutlookSender(microsoft(handle)).send(TOKEN, reply())).code == "email.provider_auth"
    # A shared mailbox's 401 is the token, not Send As.
    unauthorised = OutlookSender(microsoft(lambda _: httpx.Response(401)))
    assert run(unauthorised.send(TOKEN, reply(mailbox=HELP))).code == "email.provider_auth"


@pytest.mark.parametrize("odd", ["Help@Example.com", "help@example.com/../me", "me", "a b@example.com"])
def test_an_odd_shared_mailbox_is_refused_before_anything_leaves(odd: str) -> None:
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:  # pragma: no cover  # never reached
        sent.append(request)
        return httpx.Response(202)

    with pytest.raises(NetError):
        run(OutlookSender(microsoft(handle)).send(TOKEN, reply(mailbox=odd)))
    assert sent == []


def test_the_thread_check_reads_the_shared_mailboxs_own_sent_items() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.raw_path.decode().startswith(
            "/v1.0/users/help%40example.com/mailFolders/sentitems/"
        )
        assert request.url.params["$filter"] == "conversationId eq 'conv-1='"
        return httpx.Response(200, json={"value": [{"id": "x", "sentDateTime": "2026-12-07T08:30:00Z"}]})

    assert run(OutlookClient(microsoft(handle)).sent_since(TOKEN, "conv-1=", AFTER, mailbox=HELP)) is True
