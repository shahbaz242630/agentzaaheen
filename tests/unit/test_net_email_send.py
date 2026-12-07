"""Sending an approved reply through Gmail and Graph, and finding it in its thread (ADR-SEC-002).

Never a real provider: an ``httpx.MockTransport`` plays each API by path. Every address is
example.com/example.org and every id is made up here.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Callable, Coroutine, Sequence
from datetime import UTC, datetime
from email import message_from_bytes, policy
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.net.gmail import GmailClient, GmailSender, cut_down
from agentzaaheen.core.net.google import GMAIL_HOST, GoogleHttp, token_answer
from agentzaaheen.core.net.microsoft import GRAPH_HOST, MicrosoftHttp
from agentzaaheen.core.net.oauth_http import HttpAnswer
from agentzaaheen.core.net.outlook import OutlookClient, OutlookSender
from agentzaaheen.core.net.outlook import cut_down as graph_cut_down
from agentzaaheen.core.sdk.email import TokenGrant
from agentzaaheen.core.sdk.email_send import ReplyMail, SendAnswer

TOKEN = SecretStr("fake-send-" + "s" * 20)
AFTER = datetime(2026, 12, 7, 8, 0, tzinfo=UTC)
LATER_MS = str(int(datetime(2026, 12, 7, 8, 30, tzinfo=UTC).timestamp() * 1000))
EARLIER_MS = str(int(datetime(2026, 12, 7, 7, 30, tzinfo=UTC).timestamp() * 1000))


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


async def _public(_: str) -> Sequence[str]:
    return ["142.250.0.10"]


def reply(**kw: object) -> ReplyMail:
    fields: dict[str, object] = {
        "sender": "support@example.com",
        "recipient": "customer@example.org",
        "subject": "Re: Order",
        "body": "Thanks, we are on it.",
        "thread_ref": "thread-1",
        "message_ref": "AAMkAG-1=",
        "in_reply_to": "<abc@mail.example.org>",
    }
    fields.update(kw)
    return ReplyMail(**fields)  # type: ignore[arg-type]  # each field named above


Handler = Callable[[httpx.Request], httpx.Response]


def google(handle: Handler) -> GoogleHttp:
    return GoogleHttp(resolver=_public, transport=httpx.MockTransport(handle))


def microsoft(handle: Handler) -> MicrosoftHttp:
    return MicrosoftHttp(resolver=_public, transport=httpx.MockTransport(handle))


# ---- Gmail: the one send ----------------------------------------------------------------------------


def test_gmail_sends_the_threaded_reply_once_with_the_send_token() -> None:
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"id": "sent-1", "threadId": "thread-1"})

    answer = run(GmailSender(google(handle)).send(TOKEN, reply()))
    assert answer == SendAnswer("sent", "yes", "email.sent", "sent-1")
    assert len(sent) == 1
    request = sent[0]
    assert (request.method, request.url.path) == ("POST", "/gmail/v1/users/me/messages/send")
    assert request.headers["Host"] == GMAIL_HOST
    assert request.headers["Authorization"] == f"Bearer {TOKEN.get_secret_value()}"
    body = json.loads(request.content)
    assert body["threadId"] == "thread-1"
    parsed = message_from_bytes(base64.urlsafe_b64decode(body["raw"]), policy=policy.default)
    assert (parsed["To"], parsed["In-Reply-To"]) == ("customer@example.org", "<abc@mail.example.org>")


def test_a_gmail_answer_without_a_usable_id_is_still_sent_but_names_no_ref() -> None:
    answer = run(
        GmailSender(google(lambda _: httpx.Response(200, json={"id": "bad id!"}))).send(TOKEN, reply())
    )
    assert answer == SendAnswer("sent", "yes", "email.sent", None)


@pytest.mark.parametrize(
    ("status", "state", "reached"),
    [(400, "failed", "yes"), (403, "failed", "yes"), (429, "failed", "yes"), (503, "maybe", "maybe")],
)
def test_a_gmail_refusal_or_server_error_is_failed_or_maybe(status: int, state: str, reached: str) -> None:
    answer = run(GmailSender(google(lambda _: httpx.Response(status, json={}))).send(TOKEN, reply()))
    assert (answer.state, answer.reached) == (state, reached)


def test_a_gmail_send_that_left_and_timed_out_is_maybe() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no answer", request=request)

    assert run(GmailSender(google(handle)).send(TOKEN, reply())) == SendAnswer(
        "maybe", "maybe", "email.no_answer"
    )


def test_a_gmail_send_that_never_connected_is_failed_and_reached_no() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    assert run(GmailSender(google(handle)).send(TOKEN, reply())) == SendAnswer(
        "failed", "no", "email.not_sent"
    )


def test_gmail_refuses_an_odd_thread_id_before_sending() -> None:
    with pytest.raises(NetError) as caught:
        run(GmailSender(google(lambda _: httpx.Response(200))).send(TOKEN, reply(thread_ref="../x")))
    assert caught.value.net_code is NetErrorCode.BLOCKED


# ---- Gmail: was the thread answered from our mailbox? -----------------------------------------------


def thread(*messages: dict[str, object]) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/gmail/v1/users/me/threads/thread-1"
        assert request.url.params["format"] == "minimal"
        return httpx.Response(200, json={"id": "thread-1", "messages": list(messages)})

    return handle


def test_gmail_finds_our_sent_message_after_a_time() -> None:
    found = thread(
        {"labelIds": ["INBOX"], "internalDate": LATER_MS}, {"labelIds": ["SENT"], "internalDate": LATER_MS}
    )
    assert run(GmailClient(google(found)).sent_since(TOKEN, "thread-1", AFTER)) is True


@pytest.mark.parametrize(
    "messages",
    [
        [],
        [{"labelIds": ["SENT"], "internalDate": EARLIER_MS}],
        [{"labelIds": ["INBOX"], "internalDate": LATER_MS}],
        [{"labelIds": ["SENT"], "internalDate": "soon"}],
        ["odd", {"labelIds": "SENT", "internalDate": LATER_MS}],
    ],
)
def test_gmail_finds_nothing_of_ours_after_the_time(messages: list[Any]) -> None:
    assert run(GmailClient(google(thread(*messages))).sent_since(TOKEN, "thread-1", AFTER)) is False


def test_a_gone_gmail_thread_is_none_and_an_odd_id_is_refused() -> None:
    client = GmailClient(google(lambda _: httpx.Response(404)))
    assert run(client.sent_since(TOKEN, "thread-1", AFTER)) is None
    with pytest.raises(NetError):
        run(client.sent_since(TOKEN, "a/b", AFTER))


def test_gmail_keeps_each_emails_message_id() -> None:
    body = {
        "id": "m1",
        "threadId": "t1",
        "internalDate": LATER_MS,
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "From", "value": "customer@example.org"},
                {"name": "Message-ID", "value": " <abc@mail.example.org>"},
            ],
            "body": {"data": base64.urlsafe_b64encode(b"Hello").decode()},
        },
    }
    email = run(cut_down(body))
    assert email is not None
    assert email.internet_message_id == "<abc@mail.example.org>"


def test_googles_token_answer_keeps_the_sign_in_token() -> None:
    answer = token_answer(HttpAnswer(200, {"access_token": "a" * 10, "id_token": "h.c.s", "scope": "openid"}))
    assert isinstance(answer, TokenGrant)
    assert answer.id_token is not None
    assert answer.id_token.get_secret_value() == "h.c.s"
    plain = token_answer(HttpAnswer(200, {"access_token": "a" * 10}))
    assert isinstance(plain, TokenGrant)
    assert plain.id_token is None


# ---- Graph: the one reply -----------------------------------------------------------------------------


def test_outlook_replies_on_the_stored_message_to_the_frozen_recipient_only() -> None:
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(202)

    answer = run(OutlookSender(microsoft(handle)).send(TOKEN, reply()))
    assert answer == SendAnswer("sent", "yes", "email.sent", None)
    request = sent[0]
    assert (request.method, request.url.path) == ("POST", "/v1.0/me/messages/AAMkAG-1=/reply")
    assert request.headers["Host"] == GRAPH_HOST
    body = json.loads(request.content)
    assert body == {
        "message": {
            "toRecipients": [{"emailAddress": {"address": "customer@example.org"}}],
            "ccRecipients": [],
            "bccRecipients": [],
            "body": {"contentType": "Text", "content": "Thanks, we are on it."},
        },
    }
    assert "comment" not in body  # Graph reads a comment as HTML: never used


def test_an_outlook_body_is_sent_verbatim_as_text_never_as_html() -> None:
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(202)

    markup = 'Hi <img src="https://tracker.example/p.gif"> there'
    run(OutlookSender(microsoft(handle)).send(TOKEN, reply(body=markup)))
    message = json.loads(sent[0].content)["message"]
    assert message["body"] == {"contentType": "Text", "content": markup}
    assert "comment" not in json.loads(sent[0].content)


def test_an_outlook_reply_that_left_and_timed_out_is_maybe() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.WriteError("cut", request=request)

    assert run(OutlookSender(microsoft(handle)).send(TOKEN, reply())).state == "maybe"


def test_outlook_refuses_an_odd_id_or_recipient_before_sending() -> None:
    sender = OutlookSender(microsoft(lambda _: httpx.Response(202)))
    with pytest.raises(NetError):
        run(sender.send(TOKEN, reply(message_ref="a/b")))
    with pytest.raises(ValueError, match="bare address"):
        run(sender.send(TOKEN, reply(recipient="A <customer@example.org>")))


# ---- Graph: was the conversation answered from our mailbox? -----------------------------------------


def sent_items(*items: object) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1.0/me/mailFolders/sentitems/messages"
        assert request.url.params["$filter"] == "conversationId eq 'conv-1='"
        return httpx.Response(200, json={"value": list(items)})

    return handle


def test_outlook_finds_our_sent_reply_after_a_time() -> None:
    found = sent_items({"id": "x", "sentDateTime": "2026-12-07T08:30:00Z", "isDraft": False})
    assert run(OutlookClient(microsoft(found)).sent_since(TOKEN, "conv-1=", AFTER)) is True


@pytest.mark.parametrize(
    "items",
    [
        [],
        [{"id": "x", "sentDateTime": "2026-12-07T07:30:00Z"}],
        [{"id": "x", "sentDateTime": "2026-12-07T08:30:00Z", "isDraft": True}],
        ["odd", {"id": "x", "sentDateTime": "soon"}],
    ],
)
def test_outlook_finds_nothing_of_ours_after_the_time(items: list[Any]) -> None:
    assert run(OutlookClient(microsoft(sent_items(*items))).sent_since(TOKEN, "conv-1=", AFTER)) is False


def test_outlook_refuses_an_odd_conversation_id() -> None:
    with pytest.raises(NetError):
        run(OutlookClient(microsoft(lambda _: httpx.Response(200))).sent_since(TOKEN, "a'b", AFTER))


def test_outlook_keeps_each_emails_message_id() -> None:
    body = {
        "id": "m1",
        "conversationId": "c1",
        "receivedDateTime": "2026-12-07T08:30:00Z",
        "from": {"emailAddress": {"address": "customer@example.org"}},
        "subject": "Hi",
        "body": {"contentType": "text", "content": "Hello"},
        "internetMessageId": "<abc@mail.example.org>",
    }
    email = run(graph_cut_down(body))
    assert email is not None
    assert email.internet_message_id == "<abc@mail.example.org>"


# ---- the pinned client's JSON post ----------------------------------------------------------------------


def test_a_post_that_reached_no_one_is_not_marked_as_gone_out() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow", request=request)

    with pytest.raises(NetError) as caught:
        run(google(handle).post_json(GMAIL_HOST, "/x", {"a": 1}, bearer=TOKEN))
    assert caught.value.went_out is False


def test_a_post_that_left_and_got_no_answer_is_marked_as_gone_out() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(NetError) as caught:
        run(google(handle).post_json(GMAIL_HOST, "/x", {"a": 1}, bearer=TOKEN))
    assert (caught.value.went_out, caught.value.net_code) == (True, NetErrorCode.TIMEOUT)
