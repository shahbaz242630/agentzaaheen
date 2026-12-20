"""Reading an Outlook connection's shared mailboxes through Graph (ADR-SEC-020): the path and the delta check.

A ``httpx.MockTransport`` plays Graph (the helpers of ``test_net_outlook``); nothing reaches Microsoft. Every
address is example.com and made up here, every token is made up at run time.
"""

from __future__ import annotations

import httpx
import pytest

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.net.outlook import cursor_from, mailbox_path
from agentzaaheen.core.registry.connectors import SHARED_READ_SCOPES, OAuthSpec
from agentzaaheen.core.sdk.email import (
    MAX_SHARED_MAILBOXES,
    ScopeVerdict,
    asked_scopes,
    judge_grant,
    shared_mailbox_address,
)
from tests.unit.test_net_outlook import MESSAGE_ID, SINCE, TOKEN, graph, message_body, run

HELP = "help@example.com"
SALES = "sales@example.com"
GRAPH = "https://graph.microsoft.com"
BASE_SCOPES = frozenset(
    {"https://graph.microsoft.com/Mail.Read", "https://graph.microsoft.com/User.Read", "offline_access"}
)
SHARED = frozenset({"https://graph.microsoft.com/Mail.Read.Shared"})


# ---- the address and the scopes, in pure code --------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        ("help@example.com", "help@example.com"),
        ("  Help@Example.COM ", "help@example.com"),
        ("first.last+tag@sub.example.com", "first.last+tag@sub.example.com"),
        ("a@example.com", "a@example.com"),
        ("help@example", None),  # no top-level domain
        ("help@@example.com", None),
        ("help@example.com/../me", None),
        ("help@example.com?x=1", None),
        ("he lp@example.com", None),
        ("help'@example.com", None),
        ("Name <help@example.com>", None),
        (".help@example.com", None),
        ("help.@example.com", None),
        ("", None),
        (None, None),
        (7, None),
    ],
)
def test_a_shared_mailbox_address_is_checked_strictly(typed: object, kept: str | None) -> None:
    assert shared_mailbox_address(typed) == kept


def test_the_cap_is_ten_per_connection() -> None:
    assert MAX_SHARED_MAILBOXES == 10


@pytest.mark.parametrize(
    ("opted_in", "granted", "verdict"),
    [
        (False, BASE_SCOPES, ScopeVerdict.EXACT),
        (False, BASE_SCOPES | SHARED, ScopeVerdict.EXTRA),  # never asked for it: one too many
        (True, BASE_SCOPES | SHARED, ScopeVerdict.EXACT),
        (True, BASE_SCOPES, ScopeVerdict.MISSING),  # asked for it and did not get it
        (True, frozenset({"Mail.Read", "User.Read", "Mail.Read.Shared"}), ScopeVerdict.EXACT),  # short names
        (True, BASE_SCOPES | SHARED | {"https://graph.microsoft.com/Mail.Send.Shared"}, ScopeVerdict.EXTRA),
        (
            True,
            BASE_SCOPES | SHARED | {"https://graph.microsoft.com/Mail.ReadWrite.Shared"},
            ScopeVerdict.EXTRA,
        ),
        (True, BASE_SCOPES | SHARED | {"https://graph.microsoft.com/.default"}, ScopeVerdict.EXTRA),
    ],
)
def test_the_grant_must_equal_exactly_the_set_the_connection_asked_for(
    opted_in: bool, granted: frozenset[str], verdict: ScopeVerdict
) -> None:
    wanted = asked_scopes(BASE_SCOPES, SHARED, opted_in=opted_in)
    assert judge_grant("microsoft", wanted, granted) is verdict


def test_a_manifest_may_offer_only_mail_read_shared_and_google_offers_nothing() -> None:
    spec = OAuthSpec(
        provider="microsoft", reader_scopes=tuple(sorted(BASE_SCOPES)), shared_scopes=tuple(SHARED)
    )
    assert spec.shared == SHARED == SHARED_READ_SCOPES["microsoft"]
    assert OAuthSpec(provider="microsoft", reader_scopes=tuple(sorted(BASE_SCOPES))).shared == frozenset()
    for wider in (
        "https://graph.microsoft.com/Mail.Send.Shared",
        "https://graph.microsoft.com/Mail.ReadWrite.Shared",
    ):
        with pytest.raises(ValueError, match="only reading shared mailboxes"):
            OAuthSpec(provider="microsoft", reader_scopes=tuple(sorted(BASE_SCOPES)), shared_scopes=(wider,))
    with pytest.raises(ValueError, match="only reading shared mailboxes"):
        OAuthSpec(
            provider="google",
            reader_scopes=("https://www.googleapis.com/auth/gmail.readonly",),
            shared_scopes=tuple(SHARED),
        )


# ---- the path ----------------------------------------------------------------------------------------------


def test_the_signed_in_mailbox_is_me_and_a_shared_one_is_its_address_quoted() -> None:
    assert mailbox_path(None) == "/v1.0/me"
    assert mailbox_path(HELP) == "/v1.0/users/help%40example.com"


@pytest.mark.parametrize("odd", ["Help@example.com", "help@example.com/../me", "x", " help@example.com"])
def test_a_path_is_never_built_from_an_address_that_is_not_kept_exactly(odd: str) -> None:
    with pytest.raises(NetError) as caught:
        mailbox_path(odd)
    assert caught.value.net_code is NetErrorCode.BLOCKED


def test_a_shared_mailbox_is_probed_read_and_its_emails_fetched_at_its_own_path() -> None:
    sent: list[httpx.Request] = []
    listed = httpx.Response(200, json={"value": [{"id": MESSAGE_ID}]})
    done = f"{GRAPH}/v1.0/users/help%40example.com/mailFolders('inbox')/messages/delta?$deltatoken=fake-d"
    page = httpx.Response(200, json={"@odata.deltaLink": done, "value": [{"id": MESSAGE_ID}]})
    routes = {
        "/v1.0/users/help@example.com/mailFolders/inbox/messages": listed,
        "/v1.0/users/help@example.com/mailFolders/inbox/messages/delta": page,
        f"/v1.0/users/help@example.com/messages/{MESSAGE_ID}": httpx.Response(200, json=message_body()),
    }
    client = graph(dict(routes), sent)  # the stand-in routes by the decoded path
    assert run(client.any_message(TOKEN, mailbox=HELP)) == 1
    found = run(client.delta(TOKEN, None, SINCE, mailbox=HELP))
    assert found is not None
    assert (found.ids, found.cursor) == ((MESSAGE_ID,), "delta:fake-d")
    email = run(client.message(TOKEN, MESSAGE_ID, mailbox=HELP))
    assert email is not None
    assert email.sender == "customer@example.com"
    assert [r.url.raw_path.split(b"?")[0].decode() for r in sent] == [
        "/v1.0/users/help%40example.com/mailFolders/inbox/messages",
        "/v1.0/users/help%40example.com/mailFolders/inbox/messages/delta",
        f"/v1.0/users/help%40example.com/messages/{MESSAGE_ID}",
    ]
    assert all(r.method == "GET" for r in sent)


@pytest.mark.parametrize("status", [403, 404])
def test_no_full_access_to_a_shared_mailbox_comes_back_with_graphs_status(status: int) -> None:
    refused = httpx.Response(status, json={"error": {"code": "ErrorAccessDenied", "message": "words"}})
    client = graph({"/v1.0/users/help@example.com/mailFolders/inbox/messages": refused}, [])
    with pytest.raises(NetError) as caught:
        run(client.any_message(TOKEN, mailbox=HELP))
    assert caught.value.status == status
    assert "words" not in str(caught.value)


def test_a_shared_mailboxs_delta_page_whose_link_names_another_mailbox_is_refused() -> None:
    other = f"{GRAPH}/v1.0/users/sales%40example.com/mailFolders/inbox/messages/delta?$deltatoken=fake-d"
    page = httpx.Response(200, json={"@odata.deltaLink": other, "value": []})
    client = graph({"/v1.0/users/help@example.com/mailFolders/inbox/messages/delta": page}, [])
    with pytest.raises(NetError) as caught:
        run(client.delta(TOKEN, None, SINCE, mailbox=HELP))
    assert caught.value.net_code is NetErrorCode.BAD_RESPONSE


# ---- whose delta link it is -----------------------------------------------------------------------------

_TAIL = "/mailFolders('inbox')/messages/microsoft.graph.delta()?$deltatoken=fake-d"


@pytest.mark.parametrize(
    ("link", "mailbox", "kept"),
    [
        (f"{GRAPH}/v1.0/me{_TAIL}", None, True),
        (f"{GRAPH}/v1.0/me{_TAIL}", HELP, False),  # a /me link never counts for a shared mailbox
        (f"{GRAPH}/v1.0/users/help%40example.com{_TAIL}", HELP, True),
        (f"{GRAPH}/v1.0/users/help@example.com{_TAIL}", HELP, True),
        (f"{GRAPH}/v1.0/users/Help%40Example.com{_TAIL}", HELP, True),  # Graph may write its own case
        (f"{GRAPH}/v1.0/users('help%40example.com'){_TAIL}", HELP, True),
        (f"{GRAPH}/v1.0/users/help%40example.com{_TAIL}", None, False),  # never for me
        (f"{GRAPH}/v1.0/users/help%40example.com{_TAIL}", SALES, False),  # never for another
        (f"{GRAPH}/v1.0/users/sales%40example.com{_TAIL}", HELP, False),
        (f"{GRAPH}/v1.0/users('sales@example.com'){_TAIL}", HELP, False),
        # Graph may name the shared mailbox by its object id: only the token is kept, the address rebuilt
        (f"{GRAPH}/v1.0/users/0f2b9c1e-5a7d-4e3b-9c8a-1d2e3f4a5b6c{_TAIL}", HELP, True),
        (f"{GRAPH}/v1.0/users('0F2B9C1E-5A7D-4E3B-9C8A-1D2E3F4A5B6C'){_TAIL}", HELP, True),
        (f"{GRAPH}/v1.0/users/0f2b9c1e-5a7d-4e3b-9c8a-1d2e3f4a5b6c{_TAIL}", None, False),  # never for me
        (f"{GRAPH}/v1.0/users/0f2b9c1e-5a7d-4e3b-9c8a{_TAIL}", HELP, False),  # not an id
        (f"{GRAPH}/v1.0/users/help%40example.com%2F..{_TAIL}", HELP, False),
        (f"{GRAPH}/v1.0/users/help%40example.com/me{_TAIL}", HELP, False),
        (f"https://evil.example.com/v1.0/users/help%40example.com{_TAIL}", HELP, False),
        (f"http://graph.microsoft.com/v1.0/users/help%40example.com{_TAIL}", HELP, False),
    ],
)
def test_a_delta_link_counts_only_for_the_mailbox_being_read(
    link: str, mailbox: str | None, kept: bool
) -> None:
    found = cursor_from(link, "delta", mailbox)
    assert (found == "delta:fake-d") is kept
    assert found is None or kept


# ---- a shared mailbox's display name (migration 0070) ---------------------------------------------------

SENT = "/v1.0/users/help@example.com/mailFolders/sentitems/messages"
MY_SENT = "/v1.0/me/mailFolders/sentitems/messages"


def _sent(*items: object) -> httpx.Response:
    return httpx.Response(200, json={"value": list(items)})


def _from(name: object, address: str = "Help@Example.com") -> dict[str, object]:
    return {"from": {"emailAddress": {"name": name, "address": address}}}


@pytest.mark.parametrize(
    ("answer", "name"),
    [
        (_sent(_from("Help Desk Team")), "Help Desk Team"),
        (_sent(_from("  Help\r\nDesk\x00 Team ")), "Help Desk Team"),  # one clean line
        (_sent(_from("x" * 300)), "x" * 200),  # cut to the longest kept
        (_sent(), None),  # it has sent nothing kept in its own Sent Items
        (_sent(_from("Someone Else", "other@example.com")), None),  # not from this very mailbox
        (_sent(_from("help@example.com")), None),  # an address is no name
        (_sent(_from("   ")), None),
        (_sent(_from(7)), None),
        (_sent({"from": "odd"}), None),
        (_sent("odd"), None),
        (httpx.Response(200, json={"value": "odd"}), None),
    ],
)
def test_a_shared_mailboxs_name_is_the_from_of_its_own_sent_mail(
    answer: httpx.Response, name: str | None
) -> None:
    sent: list[httpx.Request] = []
    client = graph({SENT: answer, MY_SENT: _sent()}, sent)
    assert run(client.shared_name(TOKEN, mailbox=HELP)) == name
    request = sent[0]
    assert len(sent) == (1 if name else 2)  # no name in its own: the signed-in account's are asked next
    assert request.method == "GET"
    assert (
        request.url.raw_path.split(b"?")[0].decode()
        == "/v1.0/users/help%40example.com/mailFolders/sentitems/messages"
    )
    assert dict(request.url.params) == {"$top": "1", "$select": "from"}  # nothing but who sent it


def test_mail_sent_as_it_from_outlook_names_it_from_the_signed_in_accounts_sent_items() -> None:
    sent: list[httpx.Request] = []
    client = graph({SENT: _sent(), MY_SENT: _sent(_from("Help Desk Team"))}, sent)
    assert run(client.shared_name(TOKEN, mailbox=HELP)) == "Help Desk Team"
    mine = sent[1]
    assert mine.url.path == MY_SENT
    assert dict(mine.url.params) == {
        "$top": "1",
        "$select": "from",
        "$filter": "from/emailAddress/address eq 'help@example.com'",
    }


def test_a_message_there_from_someone_else_gives_no_name() -> None:
    client = graph({SENT: _sent(), MY_SENT: _sent(_from("Me Myself", "me@example.com"))}, [])
    assert run(client.shared_name(TOKEN, mailbox=HELP)) is None


def test_a_refused_name_read_comes_back_as_graphs_status() -> None:
    refused = httpx.Response(403, json={"error": {"code": "ErrorAccessDenied", "message": "words"}})
    client = graph({SENT: refused}, [])
    with pytest.raises(NetError) as caught:
        run(client.shared_name(TOKEN, mailbox=HELP))
    assert caught.value.status == 403
