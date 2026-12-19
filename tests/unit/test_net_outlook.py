"""Reading an Outlook mailbox through Graph (ADR-045 E2): GETs only, delta tokens kept, each email cut down.

A ``httpx.MockTransport`` plays Graph, routing by path; nothing reaches
Microsoft. Every token is made up at run time, addresses are example.com, and
the Graph ids are made-up strings of Graph's shape.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Sequence
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.net.microsoft import MicrosoftHttp
from agentzaaheen.core.net.outlook import (
    DELTA,
    MAX_PAGE,
    OutlookClient,
    attachment_facts,
    auth_verdicts,
    cursor_from,
    cut_down,
)
from agentzaaheen.core.sdk.email import MAX_BODY_BYTES

TOKEN = SecretStr("fake-access-" + "a" * 20)
SINCE = datetime(2026, 12, 1, 8, 30, tzinfo=UTC)
MESSAGE_ID = "AAMkAGI2" + "Tg-_x" * 30 + "AAA="
THREAD_ID = "AAQkAGI2" + "Qx" * 20 + "="
BASE = "https://graph.microsoft.com/v1.0/me/mailFolders"
NEXT = f"{BASE}('inbox')/messages/microsoft.graph.delta()?$skiptoken=fake-skip.Tok~en_1"
DONE = f"{BASE}/inbox/messages/delta?$deltatoken=fake-delta-Tok%2Ben"

type Route = Callable[[httpx.Request], httpx.Response]


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


async def _public(host: str) -> Sequence[str]:
    return ["20.190.0.20"]


def graph(routes: dict[str, httpx.Response | Route], sent: list[httpx.Request]) -> OutlookClient:
    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        found = routes.get(request.url.path)
        if found is None:
            return httpx.Response(404, json={})
        return found(request) if callable(found) else found

    return OutlookClient(MicrosoftHttp(resolver=_public, transport=httpx.MockTransport(handle)))


def message_body(**changes: object) -> dict[str, object]:
    body: dict[str, object] = {
        "id": MESSAGE_ID,
        "conversationId": THREAD_ID,
        "receivedDateTime": "2026-12-02T10:15:00Z",
        "from": {"emailAddress": {"name": "A Customer", "address": "Customer@Example.com"}},
        "subject": "Where is\r\nmy order?",
        "body": {"contentType": "text", "content": "Hello,\r\nit has not come."},
        "hasAttachments": False,
        "internetMessageHeaders": [
            {"name": "Authentication-Results", "value": "spf=pass (sender IP is 192.0.2.1) "
             "smtp.mailfrom=example.com; dkim=pass (signature was verified) header.d=example.com;"
             "dmarc=pass action=none header.from=example.com;compauth=pass reason=100"},
            {"name": "Authentication-Results", "value": "spf=fail; dkim=fail; dmarc=fail"},
            {"name": "Auto-Submitted", "value": "auto-replied"},
            {"name": "List-Id", "value": "<news.example.com>"},
            {"name": "Precedence", "value": "bulk"},
        ],
    }  # fmt: skip
    body.update(changes)
    return body


# ---- the probe ------------------------------------------------------------------------------------------


def test_the_profile_gives_the_mail_address_or_else_the_sign_in_name() -> None:
    sent: list[httpx.Request] = []
    me = httpx.Response(200, json={"mail": "Support@Example.com", "userPrincipalName": "x@example.com"})
    found = run(graph({"/v1.0/me": me}, sent).profile(TOKEN))
    assert (found.address, found.history_id) == ("support@example.com", None)
    assert sent[0].url.params["$select"] == "mail,userPrincipalName"
    personal = httpx.Response(200, json={"mail": None, "userPrincipalName": "someone@example.com"})
    assert run(graph({"/v1.0/me": personal}, []).profile(TOKEN)).address == "someone@example.com"


def test_a_profile_with_no_address_is_an_odd_answer() -> None:
    with pytest.raises(NetError) as caught:
        run(graph({"/v1.0/me": httpx.Response(200, json={"mail": "not an address"})}, []).profile(TOKEN))
    assert caught.value.net_code is NetErrorCode.BAD_RESPONSE


def test_listing_one_inbox_message_proves_the_token_can_read() -> None:
    sent: list[httpx.Request] = []
    listed = httpx.Response(200, json={"value": [{"id": MESSAGE_ID}]})
    assert run(graph({"/v1.0/me/mailFolders/inbox/messages": listed}, sent).any_message(TOKEN)) == 1
    assert sent[0].url.params["$top"] == "1"


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, NetErrorCode.AUTH), (403, NetErrorCode.AUTH), (429, NetErrorCode.RATE_LIMITED),
     (503, NetErrorCode.SERVER_ERROR), (400, NetErrorCode.CLIENT_ERROR)],
)  # fmt: skip
def test_graph_refusing_is_said_in_our_own_words(status: int, code: NetErrorCode) -> None:
    with pytest.raises(NetError) as caught:
        run(
            graph({"/v1.0/me": httpx.Response(status, json={"error": {"message": "words"}})}, []).profile(
                TOKEN
            )
        )
    assert caught.value.net_code is code
    assert "words" not in str(caught.value)


# ---- the delta read --------------------------------------------------------------------------------------


def test_the_first_read_asks_for_created_inbox_mail_since_a_time_and_keeps_only_the_skip_token() -> None:
    sent: list[httpx.Request] = []
    page = httpx.Response(200, json={"@odata.nextLink": NEXT, "value": [
        {"id": MESSAGE_ID, "receivedDateTime": "2026-12-02T10:15:00Z"},
        {"id": MESSAGE_ID},  # the same one twice: read once
        {"id": "AAMk-gone", "@removed": {"reason": "deleted"}},
        {"id": "not/an/id"},
        "odd",
    ]})  # fmt: skip
    found = run(graph({DELTA: page}, sent).delta(TOKEN, None, SINCE))
    assert found is not None
    assert found.ids == (MESSAGE_ID,)
    assert found.cursor == "skip:fake-skip.Tok~en_1"
    assert found.more
    params = sent[0].url.params
    assert params["changeType"] == "created"
    assert params["$filter"] == "receivedDateTime ge 2026-12-01T08:30:00Z"
    assert params["$select"] == "id,receivedDateTime"
    assert sent[0].headers["Prefer"] == "odata.maxpagesize=50"


def test_the_next_read_goes_on_from_the_saved_token_on_our_own_address() -> None:
    sent: list[httpx.Request] = []
    page = httpx.Response(200, json={"@odata.deltaLink": DONE, "value": []})
    found = run(graph({DELTA: page}, sent).delta(TOKEN, "skip:fake-skip.Tok~en_1", SINCE))
    assert found is not None
    assert (found.ids, found.cursor, found.more) == ((), "delta:fake-delta-Tok+en", False)
    assert sent[0].url.path == DELTA
    assert dict(sent[0].url.params) == {"$skiptoken": "fake-skip.Tok~en_1"}
    run(graph({DELTA: page}, sent).delta(TOKEN, "delta:fake-delta-Tok+en", SINCE))
    assert dict(sent[1].url.params) == {"$deltatoken": "fake-delta-Tok+en"}


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(410, json={"error": {"code": "syncStateNotFound"}}),
        httpx.Response(400, json={"error": {"code": "SyncStateInvalid"}}),
        httpx.Response(400, json={"error": {"code": "resyncRequired"}}),
    ],
)
def test_a_token_microsoft_no_longer_knows_is_said_as_lost(answer: httpx.Response) -> None:
    assert run(graph({DELTA: answer}, []).delta(TOKEN, "delta:old", SINCE)) is None


def test_another_bad_request_is_a_refusal_not_a_lost_token() -> None:
    with pytest.raises(NetError) as caught:
        run(graph({DELTA: httpx.Response(400, json={"error": "odd"})}, []).delta(TOKEN, "delta:old", SINCE))
    assert caught.value.net_code is NetErrorCode.CLIENT_ERROR


def test_a_saved_cursor_of_the_wrong_shape_is_never_sent() -> None:
    sent: list[httpx.Request] = []
    with pytest.raises(NetError) as caught:
        run(graph({}, sent).delta(TOKEN, "https://evil.example.com/x", SINCE))
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert sent == []


def test_a_page_with_no_usable_next_step_is_an_odd_answer() -> None:
    evil = httpx.Response(200, json={"@odata.nextLink": "https://evil.example.com/v1.0/me/mailFolders/inbox/"
                                     "messages/delta?$skiptoken=x", "value": []})  # fmt: skip
    with pytest.raises(NetError) as caught:
        run(graph({DELTA: evil}, []).delta(TOKEN, None, SINCE))
    assert caught.value.net_code is NetErrorCode.BAD_RESPONSE


def test_more_ids_than_a_page_reads_are_counted_never_silently_lost() -> None:
    many = [{"id": f"AAMk{i:04d}"} for i in range(MAX_PAGE + 3)]
    page = httpx.Response(200, json={"@odata.deltaLink": DONE, "value": many})
    found = run(graph({DELTA: page}, []).delta(TOKEN, None, SINCE))
    assert found is not None
    assert (len(found.ids), found.over) == (MAX_PAGE, 3)


@pytest.mark.parametrize(
    ("link", "kind", "cursor"),
    [
        (NEXT, "skip", "skip:fake-skip.Tok~en_1"),
        (DONE, "delta", "delta:fake-delta-Tok+en"),
        (f"{BASE}/AAMkFolder=/messages/delta?$deltatoken=abc&other=1", "delta", "delta:abc"),
        (f"{BASE}/inbox/messages/delta?$skiptoken=abc", "delta", None),  # the wrong kind of token
        (f"{BASE}/inbox/messages/delta?$deltatoken=a&$deltatoken=b", "delta", None),
        (f"{BASE}/inbox/messages/delta?$deltatoken=a%20b", "delta", None),
        (f"{BASE}/inbox/messages/delta?$deltatoken=", "delta", None),
        (f"http://graph.microsoft.com{DELTA}?$deltatoken=a", "delta", None),
        (f"https://graph.microsoft.com:444{DELTA}?$deltatoken=a", "delta", None),
        (f"https://graph.microsoft.com:x{DELTA}?$deltatoken=a", "delta", None),
        (f"https://u@graph.microsoft.com{DELTA}?$deltatoken=a", "delta", None),
        (f"https://graph.microsoft.com.evil.example{DELTA}?$deltatoken=a", "delta", None),
        ("https://graph.microsoft.com/v1.0/me/messages/delta?$deltatoken=a", "delta", None),
        (f"https://graph.microsoft.com{DELTA}?$deltatoken=a#x", "delta", None),
        ("https://[::1/v1.0", "delta", None),
        (None, "delta", None),
    ],
)  # fmt: skip
def test_only_graphs_own_delta_link_gives_a_cursor(link: object, kind: str, cursor: str | None) -> None:
    assert cursor_from(link, kind) == cursor


def test_an_overlong_link_is_not_even_parsed() -> None:
    assert cursor_from(DONE + "x" * 300_000, "delta") is None


# ---- one email ------------------------------------------------------------------------------------------


def test_one_email_is_asked_for_as_text_and_cut_down() -> None:
    sent: list[httpx.Request] = []
    path = f"/v1.0/me/messages/{MESSAGE_ID}"
    kept = run(graph({path: httpx.Response(200, json=message_body())}, sent).message(TOKEN, MESSAGE_ID))
    assert kept is not None
    assert (kept.message_id, kept.thread_id) == (MESSAGE_ID, THREAD_ID)
    assert kept.sender == "customer@example.com"
    assert kept.subject == "Where is my order?"
    assert kept.body == "Hello,\nit has not come."
    assert kept.received_at == datetime(2026, 12, 2, 10, 15, tzinfo=UTC)
    assert (kept.spf, kept.dkim, kept.dmarc) == ("pass", "pass", "pass")  # the topmost header, Microsoft's
    assert (kept.auto_submitted, kept.list_id, kept.precedence) == (
        "auto-replied",
        "<news.example.com>",
        "bulk",
    )
    assert kept.attachments == ()
    assert sent[0].headers["Prefer"] == 'outlook.body-content-type="text"'
    assert "internetMessageHeaders" in sent[0].url.params["$select"]
    assert "replyTo" in sent[0].url.params["$select"].split(",")
    assert (kept.reply_to, kept.reply_to_flag) == (None, None)  # no replyTo in the answer: none kept
    assert len(sent) == 1  # no attachments: no second call


def test_the_reply_to_is_kept_as_one_address_and_a_flag() -> None:
    one = [{"emailAddress": {"name": "Shop", "address": "Help@Example.com"}}]
    kept = run(cut_down(message_body(replyTo=one)))
    assert kept is not None
    assert (kept.reply_to, kept.reply_to_flag) == ("help@example.com", None)
    two = [*one, {"emailAddress": {"address": "other@example.net"}}]
    several = run(cut_down(message_body(replyTo=two)))
    assert several is not None
    assert (several.reply_to, several.reply_to_flag) == ("help@example.com", "several")
    for odd in ([{"emailAddress": {"name": "only a name", "address": ""}}], ["odd"], [{"emailAddress": "x"}]):
        unread = run(cut_down(message_body(replyTo=odd)))
        assert unread is not None
        assert (unread.reply_to, unread.reply_to_flag) == (None, "unreadable")
    assert run(cut_down(message_body(replyTo="odd"))) is not None  # not a list: as if none


def test_attachments_are_listed_by_name_type_and_size_never_downloaded() -> None:
    sent: list[httpx.Request] = []
    path = f"/v1.0/me/messages/{MESSAGE_ID}"
    listed = httpx.Response(200, json={"value": [
        {"name": "invoice.pdf", "contentType": "Application/PDF", "size": 1234},
        {"name": None, "contentType": None, "size": True},
        "odd",
    ]})  # fmt: skip
    routes: dict[str, httpx.Response | Route] = {
        path: httpx.Response(200, json=message_body(hasAttachments=True)),
        f"{path}/attachments": listed,
    }
    kept = run(graph(routes, sent).message(TOKEN, MESSAGE_ID))
    assert kept is not None
    assert [(a.name, a.mime_type, a.size) for a in kept.attachments] == [
        ("invoice.pdf", "application/pdf", 1234),
        ("(no name)", "", 0),
    ]
    assert sent[1].url.params["$select"] == "name,contentType,size"
    assert all(r.method == "GET" for r in sent)


def test_an_html_body_becomes_plain_text_without_hidden_parts() -> None:
    html = {"contentType": "html", "content": "<p>Visible</p><div style='display:none'>hidden</div>"}
    kept = run(cut_down(message_body(body=html)))
    assert kept is not None
    assert "Visible" in kept.body
    assert "hidden" not in kept.body


def test_a_long_body_is_cut_to_the_cap() -> None:
    kept = run(cut_down(message_body(body={"contentType": "text", "content": "é" * MAX_BODY_BYTES})))
    assert kept is not None
    assert kept.body_cut
    assert len(kept.body.encode("utf-8")) <= MAX_BODY_BYTES


def test_a_gone_message_is_none_and_a_bad_id_is_never_sent() -> None:
    sent: list[httpx.Request] = []
    assert run(graph({}, sent).message(TOKEN, MESSAGE_ID)) is None
    with pytest.raises(NetError) as caught:
        run(graph({}, sent).message(TOKEN, "../me/sendMail"))
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert len(sent) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"id": None},
        {"conversationId": 7},
        {"receivedDateTime": "yesterday"},
        {"receivedDateTime": "2026-12-02T10:15:00"},  # no zone
        {"receivedDateTime": 5},
        {"receivedDateTime": "2" * 50},
        {"from": {"emailAddress": {"address": "nobody"}}},
        {"from": "x"},
        {"id": "a/b"},  # an id of the wrong shape: refused by the shape
    ],
)
def test_an_email_missing_what_is_needed_is_not_kept(changes: dict[str, object]) -> None:
    assert run(cut_down(message_body(**changes))) is None


def test_odd_parts_are_dropped_rather_than_refusing_the_email() -> None:
    kept = run(cut_down(message_body(subject=None, body="odd", internetMessageHeaders="odd")))
    assert kept is not None
    assert (kept.subject, kept.body, kept.spf, kept.list_id) == ("", "", "unknown", None)
    kept = run(
        cut_down(message_body(internetMessageHeaders=[{"name": "List-Id"}, "x", {"name": "A", "value": 1}]))
    )
    assert kept is not None


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([], ("unknown", "unknown", "unknown")),
        (
            ["mx.example.com; spf=pass; dkim=pass; dmarc=pass"],
            ("unknown", "unknown", "unknown"),
        ),  # names a server
        (["spf=softfail smtp.mailfrom=x; dkim=none; dmarc=bestguesspass"], ("softfail", "none", "unknown")),
        (["spf=pass; spf=fail; dkim=pass"], ("pass", "pass", "unknown")),  # the first verdict of each counts
        (  # Exchange Online's form since Dec 2026: its own name first
            [
                "mx.microsoft.com 1; spf=pass (sender IP is 192.0.2.1) smtp.mailfrom=example.com; dkim=pass "
                "(signature was verified) header.d=example.com;dmarc=pass action=none "
                "header.from=example.com;"
                "compauth=pass reason=100"
            ],
            ("pass", "pass", "pass"),
        ),
        (["mx.microsoft.com; spf=fail; dkim=none; dmarc=fail"], ("fail", "none", "fail")),
        (["MX.Microsoft.com 2; dmarc=pass"], ("unknown", "unknown", "pass")),
        (["mx.microsoft.com.evil.example; dmarc=pass"], ("unknown", "unknown", "unknown")),  # not Microsoft
        (["mx.microsoft.com x; dmarc=pass"], ("unknown", "unknown", "unknown")),  # not a version number
        (
            ["mx.example.com; dmarc=fail", "mx.microsoft.com 1; dmarc=pass"],
            ("unknown", "unknown", "unknown"),
        ),  # only the topmost header counts
    ],
)
def test_only_microsofts_own_topmost_verdict_counts(
    values: list[str], expected: tuple[str, str, str]
) -> None:
    found = auth_verdicts(values)
    assert (found["spf"], found["dkim"], found["dmarc"]) == expected


def test_attachment_facts_stop_at_fifty() -> None:
    assert (
        len(attachment_facts([{"name": f"f{i}", "contentType": "text/plain", "size": i} for i in range(60)]))
        == 50
    )
    assert attachment_facts("odd") == []
