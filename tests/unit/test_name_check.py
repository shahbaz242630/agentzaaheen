"""The customer-name check's rules with the store faked (white label G24): every guard and every code.

The real database is behind the same flows in ``tests/integration/test_name_check.py``. Here the
fingerprints, the audit chain and the workspaces are stand-ins, so each branch is reached on purpose:
turning on makes the key once and swaps it in at once, a source that fails says why and never stops
the others, typed names and senders' names only ever leave as counts.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.llm_gateway import HeldNames, KeyedPrinter, NameKey, PrintKind
from agentzaaheen.core.policy import AuditDraft
from agentzaaheen.core.policy import name_check as module
from agentzaaheen.core.policy import reply_names as reply_module
from agentzaaheen.core.policy.name_check import (
    EMAIL_NAMES,
    FILLED,
    MAX_TYPED_CHARS,
    MAX_TYPED_NAMES,
    NO_NAMES_CONFIRMED,
    NO_NAMES_WITHDRAWN,
    NOT_SAVED,
    REFUSED,
    REMOVED,
    SOURCE_FAILED,
    SOURCE_READ,
    SYSTEM,
    TERMINAL,
    TURNED_ON,
    TYPED,
    NameCheck,
    NameCheckVerdict,
    NameFeed,
    SourceFill,
    no_feeds,
    no_names_purpose,
)
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.store import NoNamesRow, Scoped, StoreError, StoreErrorCode, UserRow, WorkspaceRow
from agentzaaheen.core.store.email import SenderRow
from agentzaaheen.core.vault import MasterKey, NamePrinter
from tests.fixtures.principals import ADMIN, MEMBER, OWNER
from tests.unit.test_dashboard_model_hosts import run

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
TENANT = uuid4()
SHOP = WorkspaceRow(uuid4(), "shop", "Shop")
CLUB = WorkspaceRow(uuid4(), "club", "Club")


def made_up(n: int) -> str:
    """A made-up two-word customer name, built at run time (never a real person)."""
    first = "".join(chr(ord("a") + (n * 7 + i) % 26) for i in range(6)).capitalize()
    last = "".join(chr(ord("a") + (n * 11 + i * 3) % 26) for i in range(7)).capitalize()
    return f"{first} {last}"


class FakeDb:
    def scoped(self, tenant_id: UUID, workspace_id: UUID | None = None) -> Scoped:
        return Scoped(self, tenant_id, workspace_id)  # type: ignore[arg-type]  # never connects


@dataclass
class Row:
    at: datetime
    details: dict[str, Any]


class World:
    """The tables the check touches: fingerprints per workspace, the audit chain, the active workspaces."""

    def __init__(self) -> None:
        self.workspaces = [SHOP, CLUB]
        self.archived: list[WorkspaceRow] = []
        self.prints: dict[UUID, set[tuple[str, bytes, str]]] = {}
        self.drafts: list[AuditDraft] = []
        self.add_fails: set[int] = set()  # the n-th add (from 1) fails
        self.adds = 0
        self.no_names: NoNamesRow | None = None  # the owner's word that there are no customer names
        self.signed_at: datetime | None = None
        self.members: list[str] = []  # our own people's display names
        self.own: dict[UUID, frozenset[str]] = {}  # each workspace's mailbox addresses
        self.senders: dict[UUID, list[SenderRow]] = {}  # who wrote each workspace's kept emails

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        world = self

        class Prints:
            def __init__(self, scope: Scoped) -> None:
                self.where = scope.require_workspace()

            async def add(self, prints: Any, *, key_id: str, at: datetime) -> int:
                world.adds += 1
                if world.adds in world.add_fails:
                    raise StoreError(StoreErrorCode.UNAVAILABLE, "the database went away")
                kept = world.prints.setdefault(self.where, set())
                before = len(kept)
                kept |= {(kind, value, key_id) for kind, value in prints}
                return len(kept) - before

            async def count(self, key_id: str) -> int:
                return sum(1 for _, _, key in world.prints.get(self.where, set()) if key == key_id)

            async def held(self, prints: Any, *, key_id: str) -> int:
                kept = world.prints.get(self.where, set())
                return len({(kind, value, key_id) for kind, value in prints} & kept)

            async def remove(self, prints: Any, *, key_id: str) -> int:
                kept = world.prints.get(self.where, set())
                gone = {(kind, value, key_id) for kind, value in prints} & kept
                kept -= gone
                return len(gone)

        class Users:
            def __init__(self, scope: Scoped) -> None:
                del scope

            async def users(self) -> list[Any]:
                return [UserRow(uuid4(), name, "system:test", NOW, None, None) for name in world.members]

        class Boxes:
            def __init__(self, scope: Scoped) -> None:
                self.where = scope.require_workspace()

            async def addresses(self) -> frozenset[str]:
                return world.own.get(self.where, frozenset())

        class AllBoxes:
            def __init__(self, scope: Scoped) -> None:
                del scope

            async def addresses(self) -> frozenset[str]:
                return frozenset().union(*world.own.values())

        class Emails:
            def __init__(self, scope: Scoped) -> None:
                self.where = scope.require_workspace()

            async def senders(self) -> list[SenderRow]:
                return list(world.senders.get(self.where, []))

        class Audit:
            def __init__(self, scope: Scoped) -> None:
                del scope

            async def newest(self, project_id: UUID, action: str) -> Row | None:
                found = [d for d in world.drafts if d.project_id == project_id and d.action == action]
                return Row(found[-1].at, dict(found[-1].details)) if found else None

        class Workspaces:
            def __init__(self, scope: Scoped) -> None:
                del scope

            async def workspaces(self) -> list[WorkspaceRow]:
                return list(world.workspaces)

            async def archived(self) -> list[WorkspaceRow]:
                return list(world.archived)

        class Ledger:
            def __init__(self, db: object, tenant: UUID) -> None:
                del db, tenant

            async def record(self, draft: AuditDraft) -> None:
                world.drafts.append(draft)

        class AllPrints:
            def __init__(self, scope: Scoped) -> None:
                del scope

            async def made_with(self, key_id: str) -> set[tuple[str, bytes]]:
                return {(k, v) for kept in world.prints.values() for k, v, key in kept if key == key_id}

        class NoNames:
            def __init__(self, scope: Scoped) -> None:
                del scope

            async def get(self) -> NoNamesRow | None:
                return world.no_names

            async def put(self, row: NoNamesRow, *, step_up_at: datetime) -> None:
                world.no_names, world.signed_at = row, step_up_at

            async def clear(self) -> bool:
                gone, world.no_names = world.no_names is not None, None
                return gone

        monkeypatch.setattr(module, "NamePrints", Prints)
        monkeypatch.setattr(module, "AllNamePrints", AllPrints)
        monkeypatch.setattr(module, "NoNamesRows", NoNames)
        monkeypatch.setattr(reply_module, "NoNamesRows", NoNames)
        monkeypatch.setattr(module, "AuditRows", Audit)
        monkeypatch.setattr(module, "WorkspaceRows", Workspaces)
        monkeypatch.setattr(module, "Ledger", Ledger)
        monkeypatch.setattr(module, "UserRows", Users)
        monkeypatch.setattr(module, "Mailboxes", Boxes)
        monkeypatch.setattr(module, "EmailMessages", Emails)
        monkeypatch.setattr(module, "AllEmail", AllBoxes)

    def actions(self) -> list[str]:
        return [d.action for d in self.drafts]


class KeyFile:
    """The key file: made at most once; ``broken`` loads nothing."""

    def __init__(self, *, there: bool = False, broken: bool = False) -> None:
        self.there = there
        self.broken = broken
        self.made = 0

    def make(self) -> bool:
        if self.there:
            return False
        self.there = True
        self.made += 1
        return True

    def load(self) -> KeyedPrinter | None:
        if not self.there or self.broken:
            return None
        return NamePrinter(MasterKey("names-test", bytes(range(32))))


class Feed:
    def __init__(self, source: str, names: Sequence[str] = (), fails: BaseException | None = None) -> None:
        self._source = source
        self._names = list(names)
        self._fails = fails
        self.reads = 0

    @property
    def source(self) -> str:
        return self._source

    async def customer_names(self) -> list[str]:
        self.reads += 1
        if self._fails is not None:
            raise self._fails
        return list(self._names)


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class Hello:
    """The owner's own passkey: signs exactly the purpose it was asked for, unless ``refuse``."""

    def __init__(self, clock: Clock | None = None) -> None:
        self.purposes: list[str] = []
        self.refuse = False
        self.clock = clock
        self.during: Any = None  # something that happens while the person touches the key

    async def step_up_options(self, purpose: str, by: Principal | None = None) -> dict[str, object]:
        self.purposes.append(purpose)
        return {"purpose": purpose, "by": None if by is None else by.actor}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        if self.during is not None:
            self.during()
        if self.refuse or answer.get("purpose") != purpose:
            return None
        return NOW


def make(  # each is a separate stand-in
    monkeypatch: pytest.MonkeyPatch,
    *,
    key: NameKey | None = None,
    key_file: KeyFile | None = None,
    feeds: dict[UUID, list[NameFeed]] | None = None,
    hello: Hello | None = None,
) -> tuple[NameCheck, World, NameKey, KeyFile, Clock]:
    world, held, file, clock = World(), key or NameKey(), key_file or KeyFile(), Clock()
    world.install(monkeypatch)
    db = FakeDb()

    async def database() -> FakeDb:
        return db

    async def listed(workspace_id: UUID) -> Sequence[NameFeed]:
        return (feeds or {}).get(workspace_id, [])

    async def signer() -> Hello | None:
        return hello

    check = NameCheck(
        database,  # type: ignore[arg-type]
        TENANT,
        key=held,
        key_file=file,
        feeds=listed,
        clock=clock,
        passkeys=signer,
    )
    return check, world, held, file, clock


def on_key() -> NameKey:
    return NameKey(NamePrinter(MasterKey("names-test", bytes(range(32)))))


# --- turning it on ----------------------------------------------------------------------------------


def test_an_admin_turns_it_on_the_key_is_made_once_used_at_once_and_every_project_filled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paddle = Feed("paddle", [made_up(1), made_up(2)])
    check, world, key, file, _ = make(monkeypatch, feeds={SHOP.workspace_id: [paddle]})
    assert not check.on

    assert run(check.turn_on(ADMIN)) is NameCheckVerdict.DONE

    assert check.on
    assert key.printer is not None
    assert file.made == 1
    assert paddle.reads == 1
    assert world.actions() == [TURNED_ON, FILLED, FILLED]  # both projects filled, the empty one too
    turned = world.drafts[0]
    assert turned.details == {"verdict": "name_check.done", "made": True}
    assert turned.project_id is None
    assert turned.actor == ADMIN.actor
    shop = world.drafts[1]
    assert shop.project_id == SHOP.workspace_id
    assert shop.details["paddle_outcome"] == SOURCE_READ
    assert (shop.details["paddle_names"], shop.details["paddle_new"]) == (2, 4)  # full + first of each
    # Every leak check reading through the holder sees the new key at once.
    names = run(HeldNames(_AllPrints(world), key).known_names())
    assert names is not None
    assert names.found_in(f"Hello {made_up(1)}, thanks")


class _AllPrints:
    def __init__(self, world: World) -> None:
        self.world = world

    async def made_with(self, key_id: str) -> set[tuple[str, bytes]]:
        return {(k, v) for kept in self.world.prints.values() for k, v, key in kept if key == key_id}


def test_turning_it_on_again_never_makes_another_key_but_fills_again(monkeypatch: pytest.MonkeyPatch) -> None:
    check, world, _, file, _ = make(monkeypatch, key=on_key(), key_file=KeyFile(there=True))
    assert run(check.turn_on(OWNER)) is NameCheckVerdict.DONE
    assert file.made == 0
    assert world.drafts[0].details["made"] is False
    assert world.actions().count(FILLED) == 2


def test_a_key_file_made_from_a_terminal_while_it_ran_is_loaded_not_replaced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check, _, key, file, _ = make(monkeypatch, key_file=KeyFile(there=True))
    assert run(check.turn_on(ADMIN)) is NameCheckVerdict.DONE
    assert file.made == 0
    assert key.on


def test_a_member_cannot_turn_it_on(monkeypatch: pytest.MonkeyPatch) -> None:
    check, world, key, file, _ = make(monkeypatch)
    assert run(check.turn_on(MEMBER)) is NameCheckVerdict.NOT_ALLOWED
    assert not key.on
    assert file.made == 0
    assert world.actions() == [TURNED_ON]
    assert world.drafts[0].reason_code == "name_check.not_allowed"


def test_a_key_file_that_cannot_be_read_leaves_the_check_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    check, world, key, _, _ = make(monkeypatch, key_file=KeyFile(there=True, broken=True))
    assert run(check.turn_on(ADMIN)) is NameCheckVerdict.KEY_UNUSABLE
    assert not key.on
    assert world.actions() == [TURNED_ON]  # nothing filled
    assert "name_check.key_unusable" in capsys.readouterr().err


# --- filling --------------------------------------------------------------------------------------


def test_a_failing_source_says_why_and_never_stops_the_others(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    refused = SourceError(SourceErrorCode.AUTH, "no customers permission")
    feeds: list[NameFeed] = [
        Feed("stripe", fails=refused),
        Feed("paddle", fails=RuntimeError("boom")),
        Feed("bad source!", [made_up(9)]),  # not one of our ids: never read
        Feed("other", [made_up(3), "x", ""]),  # short and blank lines make no print
    ]
    check, world, _, _, _ = make(monkeypatch, key=on_key(), feeds={SHOP.workspace_id: feeds})

    assert run(check.refresh(SHOP, ADMIN)) is NameCheckVerdict.DONE

    assert feeds[2].reads == 0  # type: ignore[attr-defined]
    filled = world.drafts[-1]
    assert filled.action == FILLED
    assert filled.project_id == SHOP.workspace_id
    assert filled.details["sources"] == "stripe,paddle,other"
    assert filled.details["stripe_outcome"] == "source.auth"
    assert filled.details["paddle_outcome"] == SOURCE_FAILED
    assert (filled.details["other_outcome"], filled.details["other_names"]) == (SOURCE_READ, 3)
    err = capsys.readouterr().err
    said = [json.loads(line) for line in err.splitlines() if '"name_check_source_failed"' in line]
    assert {line["source"] for line in said} == {"stripe", "paddle"}
    assert all("Customer names for shop could not be read from" in line["what"] for line in said)
    assert made_up(3) not in err


def test_names_read_but_not_saved_are_dropped_and_said(monkeypatch: pytest.MonkeyPatch) -> None:
    check, world, _, _, _ = make(
        monkeypatch, key=on_key(), feeds={SHOP.workspace_id: [Feed("paddle", [made_up(4)])]}
    )
    world.add_fails = {1}
    run(check.refresh(SHOP, ADMIN))
    details = world.drafts[-1].details
    assert (details["paddle_outcome"], details["paddle_names"], details["paddle_new"]) == (NOT_SAVED, 1, 0)


def test_a_source_list_that_cannot_be_read_still_records_the_fill(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    check, world, _, _, _ = make(monkeypatch, key=on_key())

    async def broken(_workspace_id: UUID) -> Sequence[NameFeed]:
        raise LookupError("vault")

    check.connect_feeds(broken)
    run(check.refresh(SHOP, ADMIN))
    assert world.drafts[-1].details == {"verdict": "name_check.done", "sources": ""}
    assert "name_check_sources_unlisted" in capsys.readouterr().err


def test_refresh_is_refused_while_off_or_for_a_member(monkeypatch: pytest.MonkeyPatch) -> None:
    check, world, _, _, _ = make(monkeypatch)
    assert run(check.refresh(SHOP, ADMIN)) is NameCheckVerdict.OFF
    assert run(check.refresh(SHOP, MEMBER)) is NameCheckVerdict.NOT_ALLOWED
    assert world.actions() == [REFUSED, REFUSED]  # never mistaken for a fill
    assert run(check.status()).projects[0].refreshed_at is None


def test_the_daily_fill_does_nothing_while_off_and_acts_as_the_system(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check, world, _, _, _ = make(monkeypatch)
    assert run(check.refresh_all()) == 0
    check2, world2, _, _, _ = make(monkeypatch, key=on_key())
    assert run(check2.refresh_all()) == 2
    assert {d.actor for d in world2.drafts} == {SYSTEM}
    assert world.drafts == []


def test_with_no_connections_there_are_no_sources() -> None:
    assert run(no_feeds(uuid4())) == ()


# --- email senders --------------------------------------------------------------------------------


def test_senders_names_count_once_and_are_quiet_while_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    off, world_off, _, _, _ = make(monkeypatch)
    assert run(off.seen(SHOP.workspace_id, [made_up(5)])) == 0
    assert world_off.drafts == []

    check, world, _, _, _ = make(monkeypatch, key=on_key())
    assert run(check.seen(SHOP.workspace_id, [])) == 0
    assert run(check.seen(SHOP.workspace_id, [made_up(5), made_up(6)])) == 4
    assert run(check.seen(SHOP.workspace_id, [made_up(5)])) == 0  # nothing new: no second audit entry
    assert world.actions() == [EMAIL_NAMES]
    assert world.drafts[0].details == {"names": 2, "prints": 4, "new": 4}
    assert made_up(5) not in capsys.readouterr().err


# --- typed names ----------------------------------------------------------------------------------


def test_typed_names_are_fingerprinted_at_once_and_only_counts_are_kept(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    check, world, _, _, _ = make(monkeypatch, key=on_key())
    text = f"  {made_up(7)}\n\n{made_up(8)}\n{made_up(7)}\r\nMononym\n"
    verdict, counted = run(check.add_typed(SHOP, text, ADMIN))
    assert verdict is NameCheckVerdict.DONE
    assert (counted.names, counted.prints, counted.new) == (3, 5, 5)  # one repeat; a one-word name
    typed = world.drafts[-1]
    assert typed.action == TYPED
    assert typed.details == {"verdict": "name_check.done", "names": 3, "prints": 5, "new": 5}
    out = capsys.readouterr().err + repr(world.drafts)
    for name in (made_up(7), made_up(8), "Mononym"):
        assert name not in out


@pytest.mark.parametrize(
    ("who", "on", "text", "verdict"),
    [
        (MEMBER, True, "Somebody Here", NameCheckVerdict.NOT_ALLOWED),
        (ADMIN, False, "Somebody Here", NameCheckVerdict.OFF),
        (ADMIN, True, " \n \n", NameCheckVerdict.NO_NAMES),
        (
            ADMIN,
            True,
            "\n".join(f"Name{i} Here" for i in range(MAX_TYPED_NAMES + 1)),
            NameCheckVerdict.TOO_MANY,
        ),
        (ADMIN, True, "x" * (MAX_TYPED_CHARS + 1), NameCheckVerdict.TOO_MANY),
    ],
    ids=["member", "off", "blank", "too-many-lines", "too-many-chars"],
)
def test_typed_names_refused(
    monkeypatch: pytest.MonkeyPatch, who: Any, on: bool, text: str, verdict: NameCheckVerdict
) -> None:
    check, world, _, _, _ = make(monkeypatch, key=on_key() if on else None)
    answer, counted = run(check.add_typed(SHOP, text, who))
    assert answer is verdict
    assert counted.new == 0
    assert world.prints == {}
    assert world.drafts[-1].action == TYPED
    assert world.drafts[-1].outcome.value == "deny"


# --- status ---------------------------------------------------------------------------------------


def test_the_status_says_counts_sources_and_times_never_a_name(monkeypatch: pytest.MonkeyPatch) -> None:
    feeds: list[NameFeed] = [
        Feed("paddle", [made_up(1)]),
        Feed("stripe", fails=SourceError(SourceErrorCode.AUTH, "x")),
    ]
    check, _, _, _, clock = make(monkeypatch, key=on_key(), feeds={SHOP.workspace_id: feeds})
    off = run(make(monkeypatch)[0].status())
    assert not off.on
    assert [p.prints for p in off.projects] == [0, 0]

    run(check.refresh(SHOP, ADMIN))
    clock.now = NOW + timedelta(hours=1)
    run(check.seen(SHOP.workspace_id, [made_up(2)]))
    run(check.add_typed(SHOP, made_up(3), ADMIN))

    status = run(check.status())
    assert status.on
    shop, club = status.projects
    assert shop.workspace == SHOP
    assert shop.prints == 6
    assert shop.refreshed_at == NOW
    assert shop.sources == (
        SourceFill("paddle", SOURCE_READ, 1, 2),
        SourceFill("stripe", "source.auth", 0, 0),
    )
    assert (shop.email_at, shop.typed_at) == (NOW + timedelta(hours=1), NOW + timedelta(hours=1))
    assert (club.prints, club.refreshed_at, club.sources) == (0, None, ())


def test_a_fill_read_back_skips_anything_that_is_not_ours() -> None:
    fills = module._fills_of(
        {
            "sources": "paddle,Bad Id,stripe,gone",
            "paddle_outcome": SOURCE_READ,
            "paddle_names": 2,
            "paddle_new": True,  # a flag is not a count
            "stripe_outcome": "source.auth",
            "stripe_names": -1,
        }
    )
    assert fills == (SourceFill("paddle", SOURCE_READ, 2, 0), SourceFill("stripe", "source.auth", 0, 0))
    assert module._fills_of({"sources": 3}) == ()


# --- the owner's word that there are no customer names (Chairman, 8 Dec 2026) -------------------------


def _signed(purpose: str) -> dict[str, object]:
    return {"purpose": purpose}


def test_the_owner_confirms_an_empty_list_with_their_own_passkey_and_it_is_audited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hello = Hello()
    check, world, key, _, _ = make(monkeypatch, key=on_key(), hello=hello)
    assert key.printer is not None
    purpose = no_names_purpose(TENANT, key.printer.key_id)

    options = run(check.no_names_options(OWNER))
    assert options == {"purpose": purpose, "by": OWNER.actor}  # only the owner's own passkeys are offered
    assert run(check.confirm_no_names(None, OWNER)) is NameCheckVerdict.NEEDS_PASSKEY
    assert world.no_names is None
    assert run(check.confirm_no_names(_signed(purpose), OWNER)) is NameCheckVerdict.DONE

    assert world.no_names == NoNamesRow(key.printer.key_id, OWNER.actor, NOW)
    assert world.signed_at == NOW
    assert world.actions() == [NO_NAMES_CONFIRMED]
    assert world.drafts[-1].actor == OWNER.actor
    assert world.drafts[-1].reason_code == NameCheckVerdict.DONE.value
    status = run(check.status())
    assert (status.codes, status.no_names) == (0, world.no_names)


def test_an_admin_may_not_confirm_there_are_no_customer_names(monkeypatch: pytest.MonkeyPatch) -> None:
    hello = Hello()
    check, world, key, _, _ = make(monkeypatch, key=on_key(), hello=hello)
    assert key.printer is not None
    with pytest.raises(PasskeyError, match=NameCheckVerdict.NOT_ALLOWED.value):
        run(check.no_names_options(ADMIN))
    purpose = no_names_purpose(TENANT, key.printer.key_id)
    assert run(check.confirm_no_names(_signed(purpose), ADMIN)) is NameCheckVerdict.NOT_ALLOWED
    assert world.no_names is None
    assert world.drafts[-1].reason_code == NameCheckVerdict.NOT_ALLOWED.value
    assert hello.purposes == []


def test_nothing_to_confirm_while_off_or_once_the_list_holds_names(monkeypatch: pytest.MonkeyPatch) -> None:
    check, world, _, _, _ = make(monkeypatch, hello=Hello())
    with pytest.raises(PasskeyError, match=NameCheckVerdict.OFF.value):
        run(check.no_names_options(OWNER))
    assert run(check.confirm_no_names({}, OWNER)) is NameCheckVerdict.OFF

    check, world, key, _, _ = make(monkeypatch, key=on_key(), hello=Hello())
    run(check.add_typed(SHOP, made_up(3), ADMIN))
    with pytest.raises(PasskeyError, match=NameCheckVerdict.HAS_NAMES.value):
        run(check.no_names_options(OWNER))
    assert key.printer is not None
    purpose = no_names_purpose(TENANT, key.printer.key_id)
    assert run(check.confirm_no_names(_signed(purpose), OWNER)) is NameCheckVerdict.HAS_NAMES
    assert world.no_names is None


def test_a_name_added_while_the_owner_signs_makes_the_word_moot_so_it_is_not_saved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hello = Hello()
    check, world, key, _, _ = make(monkeypatch, key=on_key(), hello=hello)
    assert key.printer is not None
    printer = key.printer
    hello.during = lambda: world.prints.setdefault(SHOP.workspace_id, set()).add(
        ("single", printer("someone"), printer.key_id)
    )
    purpose = no_names_purpose(TENANT, printer.key_id)
    assert run(check.confirm_no_names(_signed(purpose), OWNER)) is NameCheckVerdict.HAS_NAMES
    assert world.no_names is None


def test_a_failed_or_missing_passkey_saves_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    hello = Hello()
    hello.refuse = True
    check, world, key, _, _ = make(monkeypatch, key=on_key(), hello=hello)
    assert key.printer is not None
    purpose = no_names_purpose(TENANT, key.printer.key_id)
    assert run(check.confirm_no_names(_signed(purpose), OWNER)) is NameCheckVerdict.PASSKEY_FAILED
    assert run(check.confirm_no_names(_signed("step:other"), OWNER)) is NameCheckVerdict.PASSKEY_FAILED
    assert world.no_names is None

    check, world, _, _, _ = make(monkeypatch, key=on_key(), hello=None)
    with pytest.raises(PasskeyError, match=NameCheckVerdict.NO_VAULT.value):
        run(check.no_names_options(OWNER))
    assert run(check.confirm_no_names(_signed(purpose), OWNER)) is NameCheckVerdict.NO_VAULT
    assert world.no_names is None


def test_an_admin_takes_the_word_back_at_once_and_a_member_cannot(monkeypatch: pytest.MonkeyPatch) -> None:
    check, world, key, _, _ = make(monkeypatch, key=on_key(), hello=Hello())
    assert key.printer is not None
    world.no_names = NoNamesRow(key.printer.key_id, OWNER.actor, NOW)

    assert run(check.withdraw_no_names(MEMBER)) is NameCheckVerdict.NOT_ALLOWED
    assert world.no_names is not None
    assert run(check.withdraw_no_names(ADMIN)) is NameCheckVerdict.DONE
    assert world.no_names is None
    assert world.actions() == [NO_NAMES_WITHDRAWN, NO_NAMES_WITHDRAWN]
    assert [d.details["removed"] for d in world.drafts] == [False, True]
    assert run(check.status()).no_names is None


def test_a_word_given_for_another_key_does_not_count(monkeypatch: pytest.MonkeyPatch) -> None:
    check, world, _, _, _ = make(monkeypatch, key=on_key(), hello=Hello())
    world.no_names = NoNamesRow("an-older-key", OWNER.actor, NOW - timedelta(days=3))
    assert run(check.status()).no_names is None


# --- names that are not customers (14 Dec 2026) ---------------------------------------------------


def _printer() -> NamePrinter:
    return NamePrinter(MasterKey("names-test", bytes(range(32))))


def _kinds(world: World, workspace: WorkspaceRow) -> list[str]:
    return sorted(kind for kind, _, _ in world.prints.get(workspace.workspace_id, set()))


def test_a_members_own_name_is_never_learned_from_email_but_a_customers_is(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    check, world, _, _, _ = make(monkeypatch, key=on_key())
    world.members = ["Zoë Plimbett"]  # made up; the email gives it with other case and no accent
    assert run(check.seen(SHOP.workspace_id, ["ZOE PLIMBETT", made_up(9)])) == 2  # only the customer's
    assert world.drafts[-1].details == {"names": 2, "prints": 2, "new": 2}
    err = capsys.readouterr().err
    assert '"skipped": 1' in err
    assert "Plimbett" not in err
    assert run(check.seen(SHOP.workspace_id, ["Zoe Plimbett"])) == 0  # all left out: nothing new


def test_the_terminal_takes_whole_names_off_one_project_and_audits_counts_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    check, world, key, _, _ = make(monkeypatch, key=on_key())
    run(check.seen(SHOP.workspace_id, ["Acme Alerts", "Grace Example", "Octohub"]))
    run(check.seen(CLUB.workspace_id, ["Octohub"]))
    stale = (PrintKind.SINGLE.value, _printer()("octohub"), "an-older-key")
    world.prints[SHOP.workspace_id].add(stale)  # made with another key: never touched
    world.drafts.clear()

    verdict, counted = run(check.remove(SHOP.workspace_id, ["  Octohub", "acme ALERTS", "Octohub", ""]))
    assert verdict is NameCheckVerdict.DONE
    assert (counted.names, counted.prints, counted.removed) == (2, 2, 2)
    # Left: Grace Example (full + first), Acme's first-word hint, and the other key's print.
    assert _kinds(world, SHOP) == ["first", "first", "full", "single"]
    assert stale in world.prints[SHOP.workspace_id]
    assert _kinds(world, CLUB) == ["single"]  # another project's list is its own
    assert key.printer is not None
    names = run(HeldNames(_AllPrints(world), key).known_names())
    assert names is not None
    assert not names.found_in("A notice from Acme Alerts.")
    assert names.found_in("A notice from Octohub.")  # the other project still holds it
    assert names.found_in("Dear Grace Example,")
    assert [d.action for d in world.drafts] == [REMOVED]
    assert world.drafts[0].actor == TERMINAL
    assert world.drafts[0].details == {"verdict": "name_check.done", "names": 2, "prints": 2, "removed": 2}
    out = capsys.readouterr().err + repr(world.drafts)
    for name in ("Octohub", "Acme", "Grace"):
        assert name not in out


def test_a_dry_run_counts_what_would_go_and_changes_and_audits_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check, world, _, _, _ = make(monkeypatch, key=on_key())
    run(check.seen(SHOP.workspace_id, ["Octohub"]))
    before, drafts = set(world.prints[SHOP.workspace_id]), len(world.drafts)
    verdict, counted = run(check.remove(SHOP.workspace_id, ["Octohub", "Nobody Known"], dry_run=True))
    assert verdict is NameCheckVerdict.DONE
    assert counted.removed == 1
    assert world.prints[SHOP.workspace_id] == before
    assert len(world.drafts) == drafts


@pytest.mark.parametrize(
    ("on", "names", "verdict"),
    [
        (False, ["Octohub"], NameCheckVerdict.OFF),
        (True, [" ", ""], NameCheckVerdict.NO_NAMES),
        (True, [f"Name{i} Here" for i in range(MAX_TYPED_NAMES + 1)], NameCheckVerdict.TOO_MANY),
    ],
    ids=["off", "blank", "too-many"],
)
def test_a_removal_that_cannot_run_removes_nothing(
    monkeypatch: pytest.MonkeyPatch, on: bool, names: list[str], verdict: NameCheckVerdict
) -> None:
    check, world, _, _, _ = make(monkeypatch, key=on_key() if on else None)
    answer, counted = run(check.remove(SHOP.workspace_id, names))
    assert answer is verdict
    assert counted.removed == 0
    assert world.drafts[-1].action == REMOVED
    assert world.drafts[-1].outcome.value == "deny"


def test_only_the_owner_with_a_fresh_passkey_takes_names_off_the_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check, world, _, _, _ = make(monkeypatch, key=on_key())
    run(check.seen(SHOP.workspace_id, ["Octohub"]))
    for who, signed in ((ADMIN, NOW), (OWNER, None), (OWNER, NOW - timedelta(days=1))):
        verdict, counted = run(check.remove_names(SHOP, "Octohub", who, step_up_at=signed))
        assert (verdict, counted.removed) == (NameCheckVerdict.NOT_ALLOWED, 0)
        assert world.drafts[-1].action == REMOVED
        assert world.drafts[-1].actor == who.actor
    assert _kinds(world, SHOP) == ["single"]
    verdict, counted = run(check.remove_names(SHOP, "Octohub\nNobody Known", OWNER, step_up_at=NOW))
    assert (verdict, counted.names, counted.removed) == (NameCheckVerdict.DONE, 2, 1)
    assert _kinds(world, SHOP) == []
    assert world.drafts[-1].actor == OWNER.actor


def _sender(address: str, name: str, **headers: str) -> SenderRow:
    return SenderRow(address, name, headers.get("auto"), headers.get("list_id"), headers.get("precedence"))


def test_the_names_mail_no_customer_wrote_are_found_and_taken_off(monkeypatch: pytest.MonkeyPatch) -> None:
    check, world, _, _, _ = make(monkeypatch, key=on_key())
    world.own[SHOP.workspace_id] = frozenset({"support@shop.example"})
    world.own[CLUB.workspace_id] = frozenset({"rafa@gmail.com"})  # his personal mailbox, another project
    world.senders[SHOP.workspace_id] = [
        _sender("noreply@octohub.example", "Octohub"),  # a no-reply notice
        _sender("news@acme.example", "Acme Alerts", list_id="<news.acme.example>"),  # list mail
        _sender("alerts@status.example", "Status Desk", auto="auto-generated"),  # automated
        _sender("ines@shop.example", "Ines Colleague"),  # our own domain
        _sender("grace@customer.example", "Grace Example"),  # a person: stays
        _sender("rafa@gmail.com", "Rafa Personal"),  # from another project's mailbox: ours
        _sender("billing-noreply@pay.example", "Grace Example"),  # the same name a person gave: stays
    ]
    run(check.seen(SHOP.workspace_id, [
        "Octohub", "Acme Alerts", "Status Desk", "Ines Colleague", "Grace Example", "Ines Owner",
        "Rafa Personal",
    ]))  # fmt: skip  # learned before the reader left them out
    world.members = ["Ines Owner"]  # a person who joined later
    world.drafts.clear()

    verdict, counted = run(check.remove_not_customers(SHOP.workspace_id, dry_run=True))
    assert (verdict, counted.names, counted.removed) == (NameCheckVerdict.DONE, 6, 6)
    assert world.drafts == []
    verdict, counted = run(check.remove_not_customers(SHOP.workspace_id))
    assert (verdict, counted.removed) == (NameCheckVerdict.DONE, 6)
    assert _kinds(world, SHOP).count("full") == 1  # Grace Example's alone
    assert world.drafts[-1].details["removed"] == 6

    off, _, _, _, _ = make(monkeypatch)
    assert run(off.remove_not_customers(SHOP.workspace_id))[0] is NameCheckVerdict.OFF


# --- the owner takes names off every project's list from the dashboard (15 Dec 2026) -------------------


OLD = WorkspaceRow(uuid4(), "old", "Old")


def _purpose_of(hello: Hello, check: NameCheck, text: str | None) -> str:
    """The purpose the owner's passkey is asked to sign for ``text``."""
    run(check.removal_options(text, OWNER))
    return hello.purposes[-1]


def test_the_owner_takes_typed_names_off_every_project_with_their_own_passkey(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hello = Hello()
    check, world, _, _, _ = make(monkeypatch, key=on_key(), hello=hello)
    world.archived = [OLD]
    for where in (SHOP, CLUB, OLD):
        run(check.seen(where.workspace_id, ["Octohub", made_up(len(where.slug))]))
    world.drafts.clear()
    text = "Octohub\n  octohub \nNobody Known\n"

    purpose = _purpose_of(hello, check, text)
    assert purpose.startswith(f"step:remove_names:{TENANT}:")
    assert "ctohub" not in purpose
    assert _purpose_of(hello, check, "Nobody Known\nOctohub") == purpose  # the same names, any order
    assert _purpose_of(hello, check, "Octohub") != purpose  # other names: another signature

    assert run(check.remove_everywhere(text, None, OWNER))[0] is NameCheckVerdict.NEEDS_PASSKEY
    assert world.drafts == []  # asking for the passkey is not a decision
    verdict, counted = run(check.remove_everywhere(text, _signed(purpose), OWNER))
    assert verdict is NameCheckVerdict.DONE
    assert (counted.names, counted.removed) == (3, 3)  # lines read; Octohub's print in each of three projects
    for where in (SHOP, CLUB, OLD):
        assert _kinds(world, where) == ["first", "full"]  # the customer stays
    assert world.actions() == [REMOVED, REMOVED, REMOVED]
    assert {d.actor for d in world.drafts} == {OWNER.actor}
    assert {d.project_id for d in world.drafts} == {SHOP.workspace_id, CLUB.workspace_id, OLD.workspace_id}
    out = capsys.readouterr().err + repr(world.drafts)
    assert "name_check_removed_everywhere" in out
    assert '"checked": 3' in out
    assert "Octohub" not in out
    assert "Nobody" not in out


def test_only_the_owner_with_a_good_signature_for_exactly_those_names_takes_them_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hello = Hello()
    check, world, _, _, _ = make(monkeypatch, key=on_key(), hello=hello)
    run(check.seen(SHOP.workspace_id, ["Octohub", "Acme Alerts"]))
    purpose = _purpose_of(hello, check, "Octohub")
    world.drafts.clear()

    with pytest.raises(PasskeyError, match=NameCheckVerdict.NOT_ALLOWED.value):
        run(check.removal_options("Octohub", ADMIN))
    assert run(check.remove_everywhere("Octohub", _signed(purpose), ADMIN))[0] is NameCheckVerdict.NOT_ALLOWED
    # A signature for other names does not fit these.
    wrong = run(check.remove_everywhere("Acme Alerts", _signed(purpose), OWNER))
    assert wrong[0] is NameCheckVerdict.PASSKEY_FAILED
    hello.refuse = True
    assert (
        run(check.remove_everywhere("Octohub", _signed(purpose), OWNER))[0] is NameCheckVerdict.PASSKEY_FAILED
    )
    assert len(world.prints[SHOP.workspace_id]) == 3  # nothing went (one single, one full, one first)
    assert world.actions() == [REMOVED, REMOVED, REMOVED]
    assert all(d.project_id is None and d.outcome.value == "deny" for d in world.drafts)
    assert [d.reason_code for d in world.drafts] == [
        NameCheckVerdict.NOT_ALLOWED.value,
        NameCheckVerdict.PASSKEY_FAILED.value,
        NameCheckVerdict.PASSKEY_FAILED.value,
    ]


def test_a_signature_that_is_stale_or_made_for_a_key_since_changed_removes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hello = Hello()
    check, world, key, _, clock = make(monkeypatch, key=on_key(), hello=hello)
    run(check.seen(SHOP.workspace_id, ["Octohub"]))
    purpose = _purpose_of(hello, check, "Octohub")
    clock.now = NOW + timedelta(days=1)  # the signature (made at NOW) is no longer fresh
    assert run(check.remove_everywhere("Octohub", _signed(purpose), OWNER))[0] is NameCheckVerdict.NOT_ALLOWED
    clock.now = NOW
    hello.during = lambda: key.use(NamePrinter(MasterKey("names-other", bytes(range(1, 33)))))
    assert run(check.remove_everywhere("Octohub", _signed(purpose), OWNER))[0] is NameCheckVerdict.OFF
    assert len(world.prints[SHOP.workspace_id]) == 1


@pytest.mark.parametrize(
    ("on", "text", "verdict"),
    [
        (False, "Octohub", NameCheckVerdict.OFF),
        (True, " \n", NameCheckVerdict.NO_NAMES),
        (True, "\n".join(f"Name{i} Here" for i in range(MAX_TYPED_NAMES + 1)), NameCheckVerdict.TOO_MANY),
        (True, "x" * (MAX_TYPED_CHARS + 1), NameCheckVerdict.TOO_MANY),
    ],
    ids=["off", "blank", "too-many-lines", "too-long"],
)
def test_names_that_cannot_be_removed_are_refused_before_the_passkey(
    monkeypatch: pytest.MonkeyPatch, on: bool, text: str, verdict: NameCheckVerdict
) -> None:
    hello = Hello()
    check, world, _, _, _ = make(monkeypatch, key=on_key() if on else None, hello=hello)
    with pytest.raises(PasskeyError, match=verdict.value):
        run(check.removal_options(text, OWNER))
    assert run(check.remove_everywhere(text, {"purpose": "x"}, OWNER))[0] is verdict
    assert hello.purposes == []
    assert world.drafts[-1].reason_code == verdict.value


def test_without_a_passkey_here_nothing_is_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    check, _, _, _, _ = make(monkeypatch, key=on_key(), hello=None)
    with pytest.raises(PasskeyError, match=NameCheckVerdict.NO_VAULT.value):
        run(check.removal_options("Octohub", OWNER))
    assert run(check.remove_everywhere("Octohub", {}, OWNER))[0] is NameCheckVerdict.NO_VAULT


def test_the_owner_takes_the_senders_names_off_every_project(monkeypatch: pytest.MonkeyPatch) -> None:
    hello = Hello()
    check, world, _, _, _ = make(monkeypatch, key=on_key(), hello=hello)
    world.senders[SHOP.workspace_id] = [
        _sender("noreply@octohub.example", "Octohub"),
        _sender("grace@customer.example", "Grace Example"),
    ]
    run(check.seen(SHOP.workspace_id, ["Octohub", "Grace Example"]))
    world.drafts.clear()
    purpose = _purpose_of(hello, check, None)
    assert purpose != _purpose_of(hello, check, "Octohub")

    verdict, counted = run(check.remove_everywhere(None, _signed(purpose), OWNER))
    assert (verdict, counted.names, counted.removed) == (NameCheckVerdict.DONE, 1, 1)
    assert _kinds(world, SHOP) == ["first", "full"]  # Grace Example stays
    # Club had no such mail: nothing to remove there, said as such.
    assert [d.reason_code for d in world.drafts] == [
        NameCheckVerdict.DONE.value,
        NameCheckVerdict.NO_NAMES.value,
    ]


def test_a_key_taken_away_part_way_stops_the_removal(monkeypatch: pytest.MonkeyPatch) -> None:
    hello = Hello()
    check, _, _, _, _ = make(monkeypatch, key=on_key(), hello=hello)
    purpose = _purpose_of(hello, check, "Octohub")
    asked: list[UUID] = []

    async def gone(workspace_id: UUID, names: Sequence[str], *, actor: str) -> tuple[Any, Any]:
        del names, actor
        asked.append(workspace_id)
        return NameCheckVerdict.OFF, module.RemovedCount(0, 0, 0)

    monkeypatch.setattr(check, "remove", gone)
    verdict, counted = run(check.remove_everywhere("Octohub", _signed(purpose), OWNER))
    assert (verdict, counted.removed) == (NameCheckVerdict.OFF, 0)
    assert asked == [SHOP.workspace_id]  # Club was never tried
