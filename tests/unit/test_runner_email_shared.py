"""The mailbox reader and an Outlook connection's shared mailboxes (ADR-SEC-020).

The stand-in store and Graph of the Outlook reader tests (``test_runner_email_outlook``); no database, no
network. Every address is example.com and made up here; every token is made up at run time.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from uuid import UUID

import pytest

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.runner.email_poll import BACKFILL, NAME_RETRY, MailPoller, Reader, StoreMail
from agentzaaheen.core.sdk.email import MICROSOFT_SIGN_IN, MailMessage, ScopeVerdict
from agentzaaheen.core.store.email import MailboxRow, SharedMailboxRow
from tests.unit.test_policy_email_connect import TENANT, _Pool
from tests.unit.test_runner_email_outlook import (
    GRAPH_SCOPES,
    _Directories,
    _Graph,
    _Page,
    _store_mail,
    grant,
    store,
)
from tests.unit.test_runner_email_poll import NOW, SINCE, WORKSPACE, _Store, mail, row, run

SHARED = frozenset({"https://graph.microsoft.com/Mail.Read.Shared"})
HELP, SALES = "help@example.com", "sales@example.com"


def opted_in(cursor: str | None = "delta:saved") -> _Store:
    kept = store(cursor)
    kept.box = MailboxRow(
        "outlook", "support@example.com", SINCE, None, None, None, 0, cursor, shared_read=True
    )
    return kept


def shared_box(address: str, cursor: str | None = "delta:old", since: datetime = SINCE) -> SharedMailboxRow:
    return SharedMailboxRow("outlook", address, since, cursor, None, None, "user:owner", since)


def poller(kept: _Store, graph: _Graph, directories: _Directories, **kw: object) -> MailPoller:
    reader = Reader("outlook", GRAPH_SCOPES, directories.plain, graph, kind="microsoft", tenants=directories,
                    shared_scopes=SHARED)  # fmt: skip
    return MailPoller(kept, {"outlook": reader}, clock=lambda: NOW, **kw)  # type: ignore[arg-type]


WITH_SHARED = ("Mail.Read", "User.Read", "Mail.Read.Shared")


# ---- the exact grant, both ways -------------------------------------------------------------------------


def test_a_connection_that_never_chose_shared_mailboxes_is_stopped_if_it_gets_the_permission() -> None:
    kept, graph = store(), _Graph()
    run(poller(kept, graph, _Directories(grant(*WITH_SHARED))).round())
    assert ("widened", (ScopeVerdict.EXTRA, False)) in kept.said
    assert kept.saved == []
    assert graph.read_in == []


def test_a_connection_that_chose_them_must_still_hold_the_permission() -> None:
    kept, graph = opted_in(), _Graph()
    kept.shared_boxes = [shared_box(HELP)]
    run(poller(kept, graph, _Directories(grant("Mail.Read", "User.Read"))).round())
    assert ("reconnect", 0) in kept.said  # narrower: it cannot read, holds nothing wider
    assert kept.saved == []
    assert graph.read_in == []


def test_a_connection_made_before_this_reads_as_before_and_never_a_shared_mailbox() -> None:
    kept, graph = store(), _Graph()
    kept.shared_boxes = [shared_box(HELP)]  # listed somehow, but the connection never chose them
    run(poller(kept, graph, _Directories()).round())
    assert kept.saved == [(["o1", "o2"], "delta:next", 0)]
    assert graph.read_in == []


# ---- reading each shared mailbox --------------------------------------------------------------------------


def test_each_listed_shared_mailbox_is_read_after_the_mailbox_with_its_own_cursor() -> None:
    kept = opted_in()
    kept.shared_boxes = [shared_box(HELP), shared_box(SALES, cursor=None)]
    graph = _Graph(
        shared_pages={HELP: [_Page(("h1",), "delta:help")], SALES: [_Page(("s1",), "delta:sales", over=2)]},
        shared_messages={"h1": mail("h1"), "s1": mail("s1")},
    )
    run(poller(kept, graph, _Directories(grant(*WITH_SHARED))).round())
    assert kept.saved == [(["o1", "o2"], "delta:next", 0)]
    assert graph.read_in == [HELP, SALES]
    assert kept.shared_saved == [(HELP, ["h1"], "delta:help", 0), (SALES, ["s1"], "delta:sales", 2)]


def test_one_shared_mailbox_failing_never_stops_the_mailbox_or_the_others() -> None:
    kept = opted_in()
    kept.shared_boxes = [shared_box(HELP), shared_box(SALES)]
    refused = NetError(NetErrorCode.AUTH, "no access", status=403)
    graph = _Graph(shared_pages={HELP: [refused], SALES: [_Page(("s1",), "delta:sales")]},
                   shared_messages={"s1": mail("s1")})  # fmt: skip
    run(poller(kept, graph, _Directories(grant(*WITH_SHARED))).round())
    assert kept.saved == [(["o1", "o2"], "delta:next", 0)]  # the mailbox itself, as usual
    assert kept.shared_said == [(HELP, "net.auth")]  # written down on that one only
    assert kept.shared_saved == [(SALES, ["s1"], "delta:sales", 0)]


def test_an_unexpected_failure_on_one_shared_mailbox_is_logged_and_the_next_is_read() -> None:
    kept = opted_in()
    kept.shared_boxes = [shared_box(HELP), shared_box(SALES)]
    graph = _Graph(shared_pages={HELP: [RuntimeError("odd")], SALES: [_Page(("s1",), "delta:sales")]},
                   shared_messages={"s1": mail("s1")})  # fmt: skip
    run(poller(kept, graph, _Directories(grant(*WITH_SHARED))).round())
    assert kept.shared_saved == [(SALES, ["s1"], "delta:sales", 0)]


def test_a_lost_shared_cursor_starts_again_from_its_start_at_most_thirty_days_back() -> None:
    kept = opted_in()
    kept.shared_boxes = [shared_box(HELP, cursor="delta:old", since=NOW - timedelta(days=90))]
    graph = _Graph(
        shared_pages={HELP: [None, _Page(("h1",), "delta:fresh")]}, shared_messages={"h1": mail("h1")}
    )
    run(poller(kept, graph, _Directories(grant(*WITH_SHARED))).round())
    assert graph.shared_asked == [("delta:old", NOW - BACKFILL), (None, NOW - BACKFILL)]
    assert kept.shared_saved == [(HELP, ["h1"], "delta:fresh", 0)]


def test_a_shared_read_refused_as_lost_twice_is_written_down() -> None:
    kept = opted_in()
    kept.shared_boxes = [shared_box(HELP, cursor=None)]
    graph = _Graph(shared_pages={HELP: [None]})
    run(poller(kept, graph, _Directories(grant(*WITH_SHARED))).round())
    assert kept.shared_said == [(HELP, "source.bad_response")]
    assert kept.shared_saved == []


def test_emails_older_than_the_shared_mailboxs_add_time_are_left_out() -> None:
    kept = opted_in()
    kept.shared_boxes = [shared_box(HELP, since=NOW - timedelta(hours=1))]
    older = mail("old", NOW - timedelta(days=1))
    graph = _Graph(shared_pages={HELP: [_Page(("old", "new"), "delta:help")]},
                   shared_messages={"old": older, "new": mail("new")})  # fmt: skip
    run(poller(kept, graph, _Directories(grant(*WITH_SHARED))).round())
    assert kept.shared_saved == [(HELP, ["new"], "delta:help", 0)]


def test_a_failed_main_read_still_reads_the_shared_mailboxes() -> None:
    kept = opted_in()
    kept.shared_boxes = [shared_box(HELP)]
    graph = _Graph(pages=[None, None], shared_pages={HELP: [_Page(("h1",), "delta:help")]},
                   shared_messages={"h1": mail("h1")})  # fmt: skip
    run(poller(kept, graph, _Directories(grant(*WITH_SHARED))).round())
    assert kept.saved == []
    assert [s for s in kept.said if s[0] == "polled"]
    assert kept.shared_saved == [(HELP, ["h1"], "delta:help", 0)]


def test_when_the_list_cannot_be_read_the_mailbox_is_still_read() -> None:
    kept = opted_in()
    kept.shared_fails = True
    run(poller(kept, _Graph(), _Directories(grant(*WITH_SHARED))).round())
    assert kept.saved == [(["o1", "o2"], "delta:next", 0)]


def test_a_shared_mailbox_removed_while_read_keeps_nothing_and_learns_no_names() -> None:
    names: list[Sequence[str]] = []

    async def learn(workspace: UUID, found: Sequence[str]) -> int:
        names.append(found)
        return len(found)

    kept = opted_in()
    kept.ours = frozenset({"support@example.com", HELP})
    kept.shared_boxes = [shared_box(HELP)]
    kept.shared_gone = frozenset({HELP})
    graph = _Graph(pages=[_Page((), "delta:next")], shared_pages={HELP: [_Page(("h1",), "delta:help")]},
                   shared_messages={"h1": _named("h1", "a@customer.example", "A Customer")})  # fmt: skip
    run(poller(kept, graph, _Directories(grant(*WITH_SHARED)), sender_names=learn).round())
    assert kept.shared_saved == []
    assert names == []


def _named(message_id: str, sender: str, name: str) -> MailMessage:
    return MailMessage(message_id=message_id, thread_id="t", received_at=NOW, sender=sender, sender_name=name,
                       subject="Hi", body="Words.")  # fmt: skip


def test_the_shared_mailboxs_own_address_is_never_learned_as_a_customer_and_others_are() -> None:
    names: list[Sequence[str]] = []

    async def learn(workspace: UUID, found: Sequence[str]) -> int:
        names.append(found)
        return len(found)

    kept = opted_in()
    kept.ours = frozenset({"support@example.com", HELP})
    kept.shared_boxes = [shared_box(HELP)]
    graph = _Graph(
        pages=[_Page((), "delta:next")],
        shared_pages={HELP: [_Page(("ours", "theirs"), "delta:help")]},
        shared_messages={"ours": _named("ours", HELP, "Help Desk"),
                         "theirs": _named("theirs", "a@customer.example", "A Customer")},
    )  # fmt: skip
    run(poller(kept, graph, _Directories(grant(*WITH_SHARED)), sender_names=learn).round())
    assert names == [["A Customer"]]


def test_a_reader_that_offers_no_shared_permission_never_reads_a_shared_mailbox() -> None:
    kept = opted_in()
    kept.shared_boxes = [shared_box(HELP)]
    graph = _Graph()
    directories = _Directories(grant(*WITH_SHARED))
    reader = Reader("outlook", GRAPH_SCOPES | SHARED, directories.plain, graph, kind="microsoft",
                    tenants=directories)  # no shared scopes offered: never reads one  # fmt: skip
    run(MailPoller(kept, {"outlook": reader}, clock=lambda: NOW).round())
    assert graph.read_in == []


def test_the_sign_in_scopes_microsoft_adds_are_still_ignored() -> None:
    kept = opted_in()
    run(poller(kept, _Graph(), _Directories(grant(*WITH_SHARED, *sorted(MICROSOFT_SIGN_IN)))).round())
    assert kept.saved == [(["o1", "o2"], "delta:next", 0)]


# ---- the real store's parts, over the stand-in pool --------------------------------------------------------


class _SharedPool(_Pool):
    def __init__(self, *, listed: bool = True) -> None:
        super().__init__()
        self.listed = listed

    def answer(self, sql: str) -> object:
        if "UPDATE agentzaaheen.email_shared_mailboxes" in sql:
            return HELP if self.listed else None
        if "INSERT INTO agentzaaheen.email_messages" in sql:
            return "an id"
        if "FROM agentzaaheen.email_shared_mailboxes" in sql:
            return [
                {"connector": "outlook", "address": HELP, "since": SINCE, "sync_cursor": None,
                 "last_poll_at": None, "last_poll_code": None, "added_by": "user:owner", "added_at": SINCE}
            ]  # fmt: skip
        return super().answer(sql)


def test_the_store_saves_a_shared_read_with_the_mailbox_and_an_audit_that_names_no_address() -> None:
    pool = _SharedPool()
    store_mail: StoreMail = _store_mail(pool, None)
    connection = row("outlook")
    added = run(
        store_mail.save_shared(connection, HELP, [mail("h1")], cursor="delta:help", at=NOW, skipped=1)
    )
    assert added == 1
    [moved] = [args for _, sql, args in pool.touching("email_shared_mailboxes") if "UPDATE" in sql]
    assert moved[:4] == (TENANT, WORKSPACE, "outlook", HELP)
    [inserted] = [args for _, sql, args in pool.touching("email_messages") if "INSERT" in sql]
    assert inserted[-1] == HELP  # the shared mailbox it came to
    [audit] = pool.audits()
    assert HELP not in str(audit)
    assert "shared" in str(audit)
    assert [b.address for b in run(store_mail.shared(connection))] == [HELP]
    run(store_mail.shared_polled(connection, HELP, "net.auth", NOW))


def test_a_shared_mailbox_removed_meanwhile_keeps_nothing() -> None:
    pool = _SharedPool(listed=False)
    added = run(_store_mail(pool, None).save_shared(row("outlook"), HELP, [mail("h1")], cursor="delta:h",
                                                    at=NOW, skipped=0))  # fmt: skip
    assert added is None
    assert pool.touching("email_messages") == []
    assert pool.audits() == []


@pytest.mark.parametrize("odd", ["Help@example.com", "not an address"])
def test_the_store_refuses_an_address_not_kept_exactly(odd: str) -> None:
    with pytest.raises(ValueError, match="shared mailbox"):
        run(_store_mail(_SharedPool(), None).shared_polled(row("outlook"), odd, "net.auth", NOW))


def test_the_store_keeps_a_display_name_only_where_there_is_none() -> None:
    pool = _SharedPool()
    assert run(_store_mail(pool, None).shared_named(row("outlook"), HELP, "Help Desk Team")) is True
    [(sql, args)] = [
        (sql, args) for _, sql, args in pool.touching("email_shared_mailboxes") if "UPDATE" in sql
    ]
    assert "display_name IS NULL" in sql  # filled in once, never changed
    assert args == (TENANT, WORKSPACE, "outlook", HELP, "Help Desk Team")
    with pytest.raises(ValueError, match="display name"):
        run(_store_mail(pool, None).shared_named(row("outlook"), HELP, "Two\nlines"))


# ---- a shared mailbox's display name (migration 0070) ---------------------------------------------------


def naming(kept: _Store, graph: _Graph, names: list[str | Exception | None]) -> list[tuple[str, str]]:
    """Give the stand-ins the name read and the name kept; what was kept is listed in the answer."""
    asked: list[str] = []
    stored: list[tuple[str, str]] = []

    async def shared_name(token: object, *, mailbox: str) -> str | None:
        asked.append(mailbox)
        found = names.pop(0)
        if isinstance(found, Exception):
            raise found
        return found

    async def shared_named(_row: object, address: str, name: str) -> bool:
        stored.append((address, name))
        return True

    graph.shared_name = shared_name  # type: ignore[attr-defined]
    graph.asked_names = asked  # type: ignore[attr-defined]
    kept.shared_named = shared_named  # type: ignore[attr-defined]
    return stored


def read_help() -> _Graph:
    return _Graph(shared_pages={HELP: [_Page(("h1",), "delta:help")]}, shared_messages={"h1": mail("h1")})


def test_a_shared_mailbox_with_no_name_gets_its_name_after_a_good_read() -> None:
    kept = opted_in()
    kept.shared_boxes = [shared_box(HELP)]
    graph = read_help()
    stored = naming(kept, graph, ["Help Desk Team"])
    run(poller(kept, graph, _Directories(grant(*WITH_SHARED))).round())
    assert stored == [(HELP, "Help Desk Team")]


def test_a_named_one_is_never_asked_and_an_unnamed_one_at_most_every_few_hours() -> None:
    kept = opted_in()
    named = SharedMailboxRow("outlook", HELP, SINCE, "delta:old", None, None, "user:owner", SINCE, "Help")
    kept.shared_boxes = [named]
    graph = read_help()
    stored = naming(kept, graph, [])
    run(poller(kept, graph, _Directories(grant(*WITH_SHARED))).round())
    assert (stored, graph.asked_names) == ([], [])  # type: ignore[attr-defined]

    clock = [NOW]
    kept.shared_boxes = [shared_box(HELP)]
    graph = _Graph(
        pages=[_Page((), "delta:1"), _Page((), "delta:2"), _Page((), "delta:3")],
        shared_pages={HELP: [_Page((), "delta:a"), _Page((), "delta:b"), _Page((), "delta:c")]},
    )
    stored = naming(kept, graph, [None, NetError(NetErrorCode.SERVER_ERROR, "down", status=503)])
    reader = Reader("outlook", GRAPH_SCOPES, _Directories(grant(*WITH_SHARED)).plain, graph, kind="microsoft",
                    tenants=_Directories(grant(*WITH_SHARED)), shared_scopes=SHARED)  # fmt: skip
    polls = MailPoller(kept, {"outlook": reader}, clock=lambda: clock[0])
    run(polls.round())  # Graph has no name yet (it has sent nothing)
    run(polls.round())  # a moment later: not asked again
    clock[0] = NOW + NAME_RETRY
    run(polls.round())  # hours later: asked again; Graph refused that read, so nothing is kept
    assert graph.asked_names == [HELP, HELP]  # type: ignore[attr-defined]
    assert stored == []
