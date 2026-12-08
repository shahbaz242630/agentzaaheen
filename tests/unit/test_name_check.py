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
from agentzaaheen.core.llm_gateway import HeldNames, KeyedPrinter, NameKey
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
    SOURCE_FAILED,
    SOURCE_READ,
    SYSTEM,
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
from agentzaaheen.core.store import NoNamesRow, Scoped, StoreError, StoreErrorCode, WorkspaceRow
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
        self.prints: dict[UUID, set[tuple[str, bytes, str]]] = {}
        self.drafts: list[AuditDraft] = []
        self.add_fails: set[int] = set()  # the n-th add (from 1) fails
        self.adds = 0
        self.no_names: NoNamesRow | None = None  # the owner's word that there are no customer names
        self.signed_at: datetime | None = None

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
