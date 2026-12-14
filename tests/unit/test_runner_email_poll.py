"""The mailbox reader (ADR-045 E1): code polls each mailbox, re-checks the grant, and stops when it must.

A stand-in store, Google and Gmail; no database, no network. The store's real
version (``StoreMail``) is held by ``tests/integration/test_email_store.py``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Coroutine, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.runner.email_poll import (
    BACKFILL,
    NO_MAILBOX,
    REFRESH_LIMIT,
    MailPoller,
    Reader,
)
from agentzaaheen.core.sdk.email import MailMessage, ScopeVerdict, TokenAnswer, TokenGrant, TokenRefused
from agentzaaheen.core.store import ConnectionRow
from agentzaaheen.core.store.email import MailboxRow, SharedMailboxRow

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
SINCE = NOW - timedelta(days=2)
READ = "https://www.googleapis.com/auth/gmail.readonly"
SEND = "https://www.googleapis.com/auth/gmail.send"
WORKSPACE = UUID("00000000-0000-4000-8000-0000000046d1")
ACCESS = SecretStr("fake-access-" + "a" * 20)
REFRESH = SecretStr("fake-refresh-" + "r" * 20)
CLIENT_ID = "5" * 12 + "-" + "m" * 32 + ".apps.google" + "usercontent.com"


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def row(connector: str = "gmail", settings: dict[str, object] | None = None) -> ConnectionRow:
    then = NOW - timedelta(days=2)
    return ConnectionRow(
        id=uuid4(), tenant_id=uuid4(), project_id=WORKSPACE, connector=connector, status="live",
        settings={"client_id": CLIENT_ID} if settings is None else settings, connected_by="user:x",
        connected_at=then, rotated_at=None, status_by="user:x", status_at=then, last_probe_at=then,
        last_probe_codes=("oauth.scopes_exact",), last_read_at=None, last_read_code=None, created_at=then,
        updated_at=then,
    )  # fmt: skip


def mail(message_id: str, received: datetime = NOW) -> MailMessage:
    return MailMessage(message_id=message_id, thread_id="t", received_at=received, sender="a@example.com",
                       subject="Hi", body="Words.")  # fmt: skip


def mailbox(history_id: str | None = "100") -> MailboxRow:
    return MailboxRow("gmail", "support@example.com", SINCE, history_id, None, None, 0)


@dataclass
class _Store:
    rows: list[ConnectionRow] = field(default_factory=lambda: [row()])
    box: MailboxRow | None = field(default_factory=mailbox)
    secrets: dict[str, SecretStr | None] = field(
        default_factory=lambda: {"oauth_reader": REFRESH, "oauth_client_secret": SecretStr("fake-client-sec")}
    )
    failures: int = 0
    blanked: int = 0
    live_fails: bool = False
    said: list[tuple[str, object]] = field(default_factory=list)
    saved: list[tuple[list[str], str | None, int]] = field(default_factory=list)
    rotation_kept: bool = True
    ours: frozenset[str] = frozenset({"support@example.com"})  # every mailbox of the tenant
    ours_fail: bool = False
    ours_read: int = 0
    # Shared mailboxes listed on the connection (ADR-SEC-020), and what their reads kept or said.
    shared_boxes: list[SharedMailboxRow] = field(default_factory=list)
    shared_fails: bool = False
    shared_saved: list[tuple[str, list[str], str, int]] = field(default_factory=list)
    shared_said: list[tuple[str, str]] = field(default_factory=list)
    shared_gone: frozenset[str] = frozenset()  # removed by the owner while being read

    async def live(self) -> Sequence[ConnectionRow]:
        if self.live_fails:
            raise RuntimeError("database down")
        return self.rows

    async def slug(self, row: ConnectionRow) -> str:
        return "shop"

    async def mailbox(self, row: ConnectionRow) -> MailboxRow | None:
        return self.box

    async def secret(self, row: ConnectionRow, name: str) -> SecretStr | None:
        return self.secrets.get(name)

    async def refresh_refused(self, row: ConnectionRow, at: datetime) -> int:
        self.failures += 1
        return self.failures

    async def refreshed(self, row: ConnectionRow) -> None:
        self.said.append(("refreshed", None))

    async def polled(self, row: ConnectionRow, code: str, at: datetime) -> None:
        self.said.append(("polled", code))

    async def save(  # as MailStore.save
        self,
        row: ConnectionRow,
        messages: Sequence[MailMessage],
        history_id: str | None,
        at: datetime,
        skipped: int,
        *,
        cursor: str | None = None,
    ) -> int:
        self.saved.append(
            ([m.message_id for m in messages], history_id if cursor is None else cursor, skipped)
        )
        return len(messages)

    async def rotated(self, row: ConnectionRow, token: SecretStr, at: datetime) -> bool:
        self.said.append(("rotated", token.get_secret_value()))
        return self.rotation_kept

    async def reconnect_needed(self, row: ConnectionRow, at: datetime, failures: int) -> None:
        self.said.append(("reconnect", failures))

    async def widened(self, row: ConnectionRow, at: datetime, verdict: ScopeVerdict, revoked: bool) -> None:
        self.said.append(("widened", (verdict, revoked)))

    async def blank_expired(self, at: datetime) -> int:
        self.said.append(("blank", at))
        return self.blanked

    async def own_addresses(self) -> frozenset[str]:
        self.ours_read += 1
        if self.ours_fail:
            raise RuntimeError("database down")
        return self.ours

    async def shared(self, row: ConnectionRow) -> Sequence[SharedMailboxRow]:
        if self.shared_fails:
            raise RuntimeError("database down")
        return self.shared_boxes

    async def save_shared(  # as MailStore.save_shared
        self,
        row: ConnectionRow,
        address: str,
        messages: Sequence[MailMessage],
        *,
        cursor: str,
        at: datetime,
        skipped: int,
    ) -> int | None:
        if address in self.shared_gone:
            return None
        self.shared_saved.append((address, [m.message_id for m in messages], cursor, skipped))
        return len(messages)

    async def shared_polled(self, row: ConnectionRow, address: str, code: str, at: datetime) -> None:
        self.shared_said.append((address, code))


class _Google:
    def __init__(self, answer: TokenAnswer | Exception, revokes: bool | Exception = True) -> None:
        self.answer, self.revokes = answer, revokes
        self.revoked: list[str] = []

    def authorize_url(self, **_: Any) -> str:
        raise NotImplementedError

    async def exchange(self, **_: Any) -> TokenAnswer:
        raise NotImplementedError

    async def refresh(
        self, *, client_id: str, client_secret: SecretStr, refresh_token: SecretStr
    ) -> TokenAnswer:
        assert (client_id, refresh_token) == (CLIENT_ID, REFRESH)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def revoke(self, token: SecretStr) -> bool:
        self.revoked.append(token.get_secret_value())
        if isinstance(self.revokes, Exception):
            raise self.revokes
        return self.revokes


@dataclass(frozen=True)
class _Ids:
    ids: tuple[str, ...]
    history_id: str | None


@dataclass(frozen=True)
class _Facts:
    address: str
    history_id: str


class _Gmail:
    def __init__(
        self,
        *,
        history: _Ids | None = _Ids(("m1", "m2"), "120"),  # noqa: B008  # a frozen value
        listed: tuple[str, ...] = ("m3",),
        messages: dict[str, MailMessage | Exception | None] | None = None,
        fails: Exception | None = None,
    ) -> None:
        self._history, self._listed, self._fails = history, listed, fails
        self._messages = messages if messages is not None else {m: mail(m) for m in ("m1", "m2", "m3")}
        self.since_asked: list[datetime] = []
        self.tokens: set[str] = set()

    async def history(self, token: SecretStr, start: str) -> _Ids | None:
        self.tokens.add(token.get_secret_value())
        if self._fails is not None:
            raise self._fails
        return self._history

    async def since(self, token: SecretStr, after: datetime) -> _Ids:
        self.since_asked.append(after)
        return _Ids(self._listed, None)

    async def profile(self, token: SecretStr) -> _Facts:
        return _Facts("support@example.com", "999")

    async def message(self, token: SecretStr, message_id: str) -> MailMessage | None:
        found = self._messages.get(message_id)
        if isinstance(found, Exception):
            raise found
        return found


def grant(scopes: frozenset[str] = frozenset({READ})) -> TokenGrant:
    return TokenGrant(access_token=ACCESS, scopes=scopes)


def poller(
    store: _Store, google: _Google | None = None, gmail: _Gmail | None = None, **kw: Any
) -> MailPoller:
    reader = Reader("gmail", frozenset({READ}), google or _Google(grant()), gmail or _Gmail())
    return MailPoller(store, {"gmail": reader}, clock=lambda: NOW, **kw)


# ---- a good round ---------------------------------------------------------------------------------


def test_a_round_reads_new_inbox_mail_with_a_fresh_token_and_moves_the_history_id() -> None:
    store, gmail = _Store(), _Gmail()
    run(poller(store, gmail=gmail).round())
    assert store.saved == [(["m1", "m2"], "120", 0)]
    assert ("refreshed", None) in store.said
    assert gmail.tokens == {ACCESS.get_secret_value()}  # only the access token reads mail


def test_mail_older_than_the_connect_time_is_never_kept_and_gone_mail_is_counted() -> None:
    old = mail("m2", SINCE - timedelta(minutes=1))
    store = _Store()
    run(poller(store, gmail=_Gmail(messages={"m1": None, "m2": old})).round())
    assert store.saved == [([], "120", 1)]


def test_a_history_id_that_is_too_old_falls_back_to_mail_since_the_connect_time() -> None:
    store, gmail = _Store(), _Gmail(history=None)
    run(poller(store, gmail=gmail).round())
    assert store.saved == [(["m3"], "999", 0)]
    assert gmail.since_asked == [SINCE]


def test_the_fallback_never_reaches_further_back_than_thirty_days() -> None:
    store = _Store(box=MailboxRow("gmail", "s@example.com", NOW - timedelta(days=90), None, None, None, 0))
    gmail = _Gmail()
    run(poller(store, gmail=gmail).round())
    assert gmail.since_asked == [NOW - BACKFILL]  # no history id at all: the fallback too


def test_a_quiet_mailbox_still_moves_its_history_id() -> None:
    store = _Store()
    run(poller(store, gmail=_Gmail(history=_Ids((), "130"))).round())
    assert store.saved == [([], "130", 0)]


def test_only_the_readers_connectors_are_polled() -> None:
    store = _Store(rows=[row("stripe")])
    run(poller(store).round())
    assert store.saved == []


# ---- one email_polled line per mailbox per completed poll --------------------------------------------


def polled_lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    err = capsys.readouterr().err
    return [json.loads(raw) for raw in err.splitlines() if '"email_polled"' in raw]


def test_every_completed_poll_says_email_polled_quiet_mailboxes_too(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _Store(rows=[row(), row()])
    run(poller(store, gmail=_Gmail(history=_Ids((), "130"))).round())  # nothing new in either mailbox
    lines = polled_lines(capsys)
    assert len(lines) == 2  # one per mailbox, never one per email
    for line in lines:
        assert line["level"] == "info"
        assert (line["source"], line["count"], line["skipped"]) == ("gmail", 0, 0)
        assert isinstance(line["duration_ms"], int)
        assert line["duration_ms"] >= 0
        assert line["what"].startswith("Polled the gmail mailbox of ")
        assert "0 new email(s)" in line["what"]
        assert line["why"]
        assert line["next"]


def test_the_polled_line_counts_new_and_skipped_mail_and_names_no_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run(poller(_Store(), gmail=_Gmail(messages={"m1": mail("m1"), "m2": None})).round())
    [line] = polled_lines(capsys)
    assert (line["count"], line["skipped"]) == (1, 1)
    text = json.dumps(line)
    for private in ("a@example.com", "support@example.com", "Words."):
        assert private not in text  # never an address, a subject or an email's words


def test_a_poll_that_did_not_complete_says_no_email_polled(capsys: pytest.CaptureFixture[str]) -> None:
    run(poller(_Store(box=None)).round())
    run(
        poller(
            _Store(), gmail=_Gmail(fails=NetError(NetErrorCode.RATE_LIMITED, "slow down", status=429))
        ).round()
    )
    assert polled_lines(capsys) == []  # those say email_poll_failed instead


# ---- the grant, re-checked at every refresh --------------------------------------------------------


@pytest.mark.parametrize("revokes", [True, NetError(NetErrorCode.TIMEOUT, "slow")])
def test_a_grant_that_widened_stops_reading_at_once_and_is_revoked(revokes: bool | Exception) -> None:
    store, google, gmail = _Store(), _Google(grant(frozenset({READ, SEND})), revokes), _Gmail()
    run(poller(store, google, gmail).round())
    assert google.revoked == [REFRESH.get_secret_value()]
    assert store.said[0] == ("widened", (ScopeVerdict.EXTRA, revokes is True))
    assert store.saved == []
    assert gmail.tokens == set()


def test_a_grant_that_narrowed_needs_reconnecting_and_is_not_revoked() -> None:
    store, google, gmail = _Store(), _Google(grant(frozenset())), _Gmail()
    run(poller(store, google, gmail).round())
    assert google.revoked == []
    assert store.said[0] == ("reconnect", 0)
    assert store.saved == []


def test_one_email_that_can_never_be_read_is_skipped_not_retried_forever() -> None:
    store = _Store()
    big = NetError(NetErrorCode.TOO_LARGE, "too big", status=200)
    run(poller(store, gmail=_Gmail(messages={"m1": big, "m2": mail("m2")})).round())
    assert store.saved == [(["m2"], "120", 1)]


def test_gmail_failing_on_one_email_fails_the_round_to_be_tried_again() -> None:
    store = _Store()
    down = NetError(NetErrorCode.SERVER_ERROR, "down", status=503)
    run(poller(store, gmail=_Gmail(messages={"m1": down})).round())
    assert ("polled", "net.server_error") in store.said
    assert store.saved == []


def test_refused_refreshes_are_counted_and_the_third_stops_the_connection() -> None:
    store = _Store()
    reader = poller(store, _Google(TokenRefused(400, "invalid_grant")))
    for _ in range(REFRESH_LIMIT):
        run(reader.round())
    assert [s for s in store.said if s[0] == "reconnect"] == [("reconnect", REFRESH_LIMIT)]
    assert store.saved == []


def test_a_refresh_that_gets_no_answer_is_not_counted() -> None:
    store = _Store()
    run(poller(store, _Google(NetError(NetErrorCode.UNAVAILABLE, "down"))).round())
    assert store.failures == 0
    assert ("polled", "net.unavailable") in store.said


@pytest.mark.parametrize(
    "store",
    [
        lambda: _Store(rows=[row(settings={})]),
        lambda: _Store(secrets={"oauth_reader": None, "oauth_client_secret": SecretStr("x" * 12)}),
    ],
)
def test_a_connection_missing_its_client_or_tokens_needs_reconnecting(store: Any) -> None:
    made: _Store = store()
    run(poller(made).round())
    assert ("reconnect", 0) in made.said


# ---- failures that only wait for the next round ----------------------------------------------------


def test_a_missing_mailbox_row_is_written_down() -> None:
    store = _Store(box=None)
    run(poller(store).round())
    assert ("polled", NO_MAILBOX) in store.said


def test_a_read_that_fails_is_written_down_and_nothing_is_saved() -> None:
    store = _Store()
    run(
        poller(
            store, gmail=_Gmail(fails=NetError(NetErrorCode.RATE_LIMITED, "slow down", status=429))
        ).round()
    )
    assert ("polled", "net.rate_limited") in store.said
    assert store.saved == []


def test_one_mailbox_crashing_never_stops_the_round() -> None:
    class _Broken(_Store):
        async def mailbox(self, row: ConnectionRow) -> MailboxRow | None:
            raise RuntimeError("bug")

    store = _Broken()
    run(poller(store).round())  # logged, not raised
    assert any(s[0] == "blank" for s in store.said)


# ---- triage after each poll (ADR-045 E3) ---------------------------------------------------------------


@dataclass
class _Triage:
    fails: bool = False
    seen: list[tuple[str, str]] = field(default_factory=list)

    async def round(self, row: ConnectionRow, project: str) -> int:
        self.seen.append((row.connector, project))
        if self.fails:
            raise RuntimeError("bug")
        return 1


def test_each_mailbox_is_triaged_right_after_its_poll_even_when_the_poll_failed() -> None:
    triage = _Triage()
    store = _Store(rows=[row(), row("unknown")])
    run(poller(store, triage=triage).round())
    assert triage.seen == [("gmail", "shop")]  # a connector with no reader is neither read nor triaged
    assert store.saved
    broken = _Store()
    broken.box = None  # the poll fails (no mailbox row): emails kept earlier are still triaged
    again = _Triage()
    run(poller(broken, triage=again).round())
    assert again.seen == [("gmail", "shop")]


def test_triage_failing_never_stops_reading(capsys: pytest.CaptureFixture[str]) -> None:
    store = _Store(rows=[row(), row()])
    triage = _Triage(fails=True)
    run(poller(store, triage=triage).round())
    assert len(triage.seen) == 2
    assert len(store.saved) == 2
    assert "classify one mailbox" in capsys.readouterr().err


# ---- sends settled and the sender checked after each poll (ADR-SEC-002) --------------------------------


@dataclass
class _Sends:
    fails: bool = False
    seen: list[tuple[str, str]] = field(default_factory=list)

    async def after_read(self, workspace_id: UUID, connector: str, reader_token: SecretStr) -> int:
        self.seen.append((connector, reader_token.get_secret_value()))
        if self.fails:
            raise RuntimeError("bug")
        return 1


def test_each_read_mailbox_settles_its_sends_with_the_same_fresh_token() -> None:
    sends = _Sends()
    store = _Store(rows=[row()])
    run(poller(store, sends=sends).round())
    assert sends.seen == [("gmail", ACCESS.get_secret_value())]
    broken = _Store()
    broken.box = None  # a poll that read nothing new still had no token for settling: nothing settled
    again = _Sends()
    run(poller(broken, sends=again).round())
    assert again.seen == []


def test_settling_failing_never_stops_reading(capsys: pytest.CaptureFixture[str]) -> None:
    store = _Store(rows=[row(), row()])
    sends = _Sends(fails=True)
    run(poller(store, sends=sends).round())
    assert len(sends.seen) == 2
    assert len(store.saved) == 2
    assert "settle sends" in capsys.readouterr().err


# ---- the 30-day blanking and the loop --------------------------------------------------------------


def test_bodies_are_blanked_once_an_hour() -> None:
    store = _Store(rows=[], blanked=4)
    times = iter([NOW, NOW + timedelta(minutes=5), NOW + timedelta(hours=1)])
    reader = MailPoller(store, {}, clock=lambda: next(times))
    for _ in range(3):
        run(reader.round())
    assert [s[1] for s in store.said if s[0] == "blank"] == [NOW, NOW + timedelta(hours=1)]


def test_the_loop_survives_a_bad_round_and_sleeps_between_rounds() -> None:
    store = _Store(live_fails=True)
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 2:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        run(poller(store, sleep=sleep, every=timedelta(minutes=5)).run())
    assert slept == [300.0, 300.0]
