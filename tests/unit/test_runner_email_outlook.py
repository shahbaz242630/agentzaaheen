"""The mailbox reader for Outlook (ADR-045 E2): the directory's endpoint, rotated tokens kept, delta pages.

The stand-in store of the Gmail reader tests (``test_runner_email_poll``), a
stand-in Microsoft per directory and a stand-in Graph; no database, no network.
``StoreMail.rotated`` runs over the stand-in pool of the connect tests, so the
statement it sends is seen. Every token is made up at run time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import pytest
from pydantic import SecretStr

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.policy import Ledger
from agentzaaheen.core.runner.email_poll import BACKFILL, MailPoller, Reader, StoreMail
from agentzaaheen.core.sdk.email import MailMessage, ScopeVerdict, TokenAnswer, TokenGrant, TokenRefused
from agentzaaheen.core.store import Database, SealedRow, SlotKey, StoreError
from agentzaaheen.core.store.email import Mailboxes, MailboxRow
from tests.unit.test_policy_email_connect import TENANT, _Pool, _Sealer
from tests.unit.test_runner_email_poll import (
    ACCESS,
    CLIENT_ID,
    NOW,
    REFRESH,
    SINCE,
    WORKSPACE,
    _Store,
    mail,
    row,
    run,
)

GRAPH_SCOPES = frozenset(
    {"https://graph.microsoft.com/Mail.Read", "https://graph.microsoft.com/User.Read", "offline_access"}
)
DIRECTORY = "00000000-1111-4111-8111-111111111111"
ROTATED = SecretStr("fake-rotated-" + "n" * 20)


def grant(*scopes: str, refresh: SecretStr | None = ROTATED) -> TokenGrant:
    return TokenGrant(access_token=ACCESS, scopes=frozenset(scopes or ("Mail.Read", "User.Read")),
                      refresh_token=refresh)  # fmt: skip


class _Microsoft:
    def __init__(self, answer: TokenAnswer | Exception) -> None:
        self.answer = answer
        self.refreshed = 0
        self.revoked: list[str] = []

    def authorize_url(self, **_: Any) -> str:
        raise NotImplementedError

    async def exchange(self, **_: Any) -> TokenAnswer:
        raise NotImplementedError

    async def refresh(
        self, *, client_id: str, client_secret: SecretStr, refresh_token: SecretStr
    ) -> TokenAnswer:
        assert (client_id, refresh_token) == (CLIENT_ID, REFRESH)
        self.refreshed += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def revoke(self, token: SecretStr) -> bool:
        self.revoked.append(token.get_secret_value())
        return False


@dataclass(frozen=True)
class _Page:
    ids: tuple[str, ...]
    cursor: str
    over: int = 0


@dataclass
class _Graph:
    pages: list[_Page | None] = field(default_factory=lambda: [_Page(("o1", "o2"), "delta:next")])
    messages: dict[str, MailMessage | Exception | None] = field(
        default_factory=lambda: {"o1": mail("o1"), "o2": mail("o2")}
    )
    asked: list[tuple[str | None, datetime]] = field(default_factory=list)
    # A shared mailbox's pages and emails by its address (ADR-SEC-020), and which mailbox each read named.
    shared_pages: dict[str, list[_Page | Exception | None]] = field(default_factory=dict)
    shared_messages: dict[str, MailMessage | Exception | None] = field(default_factory=dict)
    read_in: list[str | None] = field(default_factory=list)
    shared_asked: list[tuple[str | None, datetime]] = field(default_factory=list)

    async def delta(
        self, token: SecretStr, cursor: str | None, since: datetime, *, mailbox: str | None = None
    ) -> _Page | None:
        assert token == ACCESS
        if mailbox is not None:
            self.read_in.append(mailbox)
            self.shared_asked.append((cursor, since))
            page = self.shared_pages[mailbox].pop(0)
            if isinstance(page, Exception):
                raise page
            return page
        self.asked.append((cursor, since))
        return self.pages.pop(0)

    async def message(
        self, token: SecretStr, message_id: str, *, mailbox: str | None = None
    ) -> MailMessage | None:
        found = (self.messages if mailbox is None else self.shared_messages).get(message_id)
        if isinstance(found, Exception):
            raise found
        return found


def outlook_box(cursor: str | None = "delta:saved") -> MailboxRow:
    return MailboxRow("outlook", "support@example.com", SINCE, None, None, None, 0, cursor)


def store(cursor: str | None = "delta:saved", tenant: object = DIRECTORY) -> _Store:
    settings: dict[str, object] = {"client_id": CLIENT_ID}
    if tenant is not None:
        settings["tenant"] = tenant
    return _Store(rows=[row("outlook", settings)], box=outlook_box(cursor))


@dataclass
class _Directories:
    answer: TokenAnswer | Exception = field(default_factory=grant)
    made: dict[str, _Microsoft] = field(default_factory=dict)
    plain: _Microsoft = field(init=False)

    def __post_init__(self) -> None:
        self.plain = _Microsoft(self.answer)

    def __call__(self, tenant: str) -> _Microsoft:
        return self.made.setdefault(tenant, _Microsoft(self.answer))


def poller(kept: _Store, graph: _Graph, directories: _Directories) -> MailPoller:
    reader = Reader("outlook", GRAPH_SCOPES, directories.plain, graph, kind="microsoft", tenants=directories)
    return MailPoller(kept, {"outlook": reader}, clock=lambda: NOW)


# ---- tokens ---------------------------------------------------------------------------------------------


def test_the_refresh_goes_to_the_connections_own_directory_and_a_rotated_token_is_kept() -> None:
    kept, graph, directories = store(), _Graph(), _Directories()
    run(poller(kept, graph, directories).round())
    assert directories.made[DIRECTORY].refreshed == 1
    assert directories.plain.refreshed == 0
    assert ("rotated", ROTATED.get_secret_value()) in kept.said
    assert ("refreshed", None) not in kept.said  # the rotation restarts the refused count itself
    assert kept.saved == [(["o1", "o2"], "delta:next", 0)]


def test_a_connection_without_a_saved_directory_uses_the_plain_calls() -> None:
    kept, directories = store(tenant=None), _Directories()
    run(poller(kept, _Graph(), directories).round())
    assert directories.plain.refreshed == 1
    assert directories.made == {}


@pytest.mark.parametrize("refresh", [None, REFRESH])
def test_no_new_refresh_token_or_the_same_one_is_a_plain_refresh(refresh: SecretStr | None) -> None:
    kept = store()
    run(poller(kept, _Graph(), _Directories(grant(refresh=refresh))).round())
    assert ("refreshed", None) in kept.said
    assert not [s for s in kept.said if s[0] == "rotated"]


def test_a_rotated_token_that_cannot_be_kept_stops_this_round_and_reads_nothing() -> None:
    kept, graph = store(), _Graph()
    kept.rotation_kept = False
    run(poller(kept, graph, _Directories()).round())
    assert kept.saved == []
    assert graph.asked == []


def test_a_wider_microsoft_grant_stops_reading_and_is_never_rotated_in() -> None:
    kept, directories = store(), _Directories(grant("Mail.Read", "User.Read", "Mail.Send"))
    run(poller(kept, _Graph(), directories).round())
    assert ("widened", (ScopeVerdict.EXTRA, False)) in kept.said
    assert directories.made[DIRECTORY].revoked == [REFRESH.get_secret_value()]
    assert not [s for s in kept.said if s[0] == "rotated"]


def test_a_refused_microsoft_refresh_is_counted() -> None:
    kept = store()
    run(poller(kept, _Graph(), _Directories(TokenRefused(400, "invalid_grant"))).round())
    assert kept.failures == 1
    assert kept.saved == []


# ---- delta pages ----------------------------------------------------------------------------------------


def test_a_round_goes_on_from_the_saved_cursor() -> None:
    kept, graph = store("skip:saved"), _Graph()
    run(poller(kept, graph, _Directories()).round())
    assert graph.asked == [("skip:saved", SINCE)]


def test_the_first_round_starts_from_the_connect_time() -> None:
    kept, graph = store(None), _Graph()
    run(poller(kept, graph, _Directories()).round())
    assert graph.asked == [(None, SINCE)]


def test_a_lost_cursor_reads_again_from_the_connect_time_at_most_thirty_days_back() -> None:
    kept = store("delta:old")
    kept.box = MailboxRow("outlook", "support@example.com", NOW - timedelta(days=90), None, None, None, 0,
                          "delta:old")  # fmt: skip
    graph = _Graph(pages=[None, _Page(("o1",), "delta:fresh")])
    run(poller(kept, graph, _Directories()).round())
    assert graph.asked == [("delta:old", NOW - BACKFILL), (None, NOW - BACKFILL)]
    assert kept.saved == [(["o1"], "delta:fresh", 0)]


def test_a_fresh_read_refused_as_lost_fails_the_round() -> None:
    kept = store(None)
    run(poller(kept, _Graph(pages=[None]), _Directories()).round())
    assert kept.saved == []
    assert [s for s in kept.said if s[0] == "polled"]  # the round's failure is written down


def test_ids_over_the_page_cap_and_unreadable_emails_are_counted_as_skipped() -> None:
    graph = _Graph(pages=[_Page(("o1", "o2"), "delta:next", over=4)],
                   messages={"o1": mail("o1"), "o2": NetError(NetErrorCode.TOO_LARGE, "big")})  # fmt: skip
    kept = store()
    run(poller(kept, graph, _Directories()).round())
    assert kept.saved == [(["o1"], "delta:next", 5)]


# ---- keeping a rotated token ----------------------------------------------------------------------------


class _RotatingPool(_Pool):
    def __init__(self, *, live: bool) -> None:
        super().__init__()
        self.live = live

    def answer(self, sql: str) -> object:
        if "UPDATE agentzaaheen.sealed_secrets" in sql:
            return "oauth_reader" if self.live else None
        return super().answer(sql)


def _store_mail(pool: _Pool, sealer: _Sealer | None) -> StoreMail:
    db = Database(pool)  # type: ignore[arg-type]  # a stand-in pool: no database needed

    async def opener(slot: SlotKey) -> SecretStr | None:  # pragma: no cover - not opened here
        return None

    return StoreMail(db.scoped(TENANT), Ledger(db, TENANT), opener, frozenset({"outlook"}), sealer=sealer)


def test_a_rotated_token_is_sealed_into_the_same_slot_and_the_count_restarts_in_one_go() -> None:
    pool, sealer = _RotatingPool(live=True), _Sealer()
    connection = row("outlook", {"client_id": CLIENT_ID, "tenant": DIRECTORY})
    assert run(_store_mail(pool, sealer).rotated(connection, ROTATED, NOW)) is True
    [(slot, secret, ends, access)] = sealer.sealed
    assert (slot.name, slot.connector, slot.project_id) == ("oauth_reader", "outlook", WORKSPACE)
    assert (secret, ends, access) == (ROTATED.get_secret_value(), NOW + timedelta(days=365), "read_only")
    rotated = pool.touching("sealed_secrets")
    assert len(rotated) == 1
    assert "status = 'live'" in rotated[0][1]
    reset = pool.touching("email_mailboxes")
    assert [n for n, *_ in reset] == [rotated[0][0]]  # the same connection: one transaction


def test_a_rotation_on_a_connection_that_went_away_writes_nothing_more() -> None:
    pool = _RotatingPool(live=False)
    connection = row("outlook")
    assert run(_store_mail(pool, _Sealer()).rotated(connection, ROTATED, NOW)) is False
    assert pool.touching("email_mailboxes") == []


def test_without_a_sealer_a_rotation_is_not_kept() -> None:
    pool = _RotatingPool(live=True)
    assert run(_store_mail(pool, None).rotated(row("outlook"), ROTATED, NOW)) is False
    assert pool.statements() == []


def test_a_sealed_row_of_another_workspace_or_connector_is_refused_before_any_statement() -> None:
    pool = _RotatingPool(live=True)
    db = Database(pool)  # type: ignore[arg-type]  # a stand-in pool
    boxes = Mailboxes(db.scoped(TENANT, WORKSPACE))
    other = SealedRow(SlotKey(TENANT, WORKSPACE, "gmail", "oauth_reader", "prod"), 1, "k", b"w", b"c")
    with pytest.raises(StoreError):
        run(boxes.rotate_token("outlook", other))
    assert pool.statements() == []
