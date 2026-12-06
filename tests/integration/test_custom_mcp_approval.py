"""Custom MCP servers, slice 2, on a real database with the real passkey and vault (ADR-041).

A server's key is sealed only after Windows Hello signs that key for that
server, sits in a slot named after the server's row id, is sent only when that
server is tested, and is deleted with it. Approving needs a listing, the exact
list the page showed, ticks that name listed tools, and a signature over all
of that. An approved server whose tools change is switched off by the next
check; one that cannot be reached stays approved. The database refuses an
approval the rules do not allow, whatever the app sends.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

import asyncpg
import pytest
from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.broker import SealedSlot
from agentzaaheen.core.net import NetError, NetErrorCode, check_mcp_url
from agentzaaheen.core.policy import (
    Channel,
    CustomMcpControl,
    McpVerdict,
    PasskeyApprovals,
    RegistryControl,
)
from agentzaaheen.core.policy.custom_mcp import KEY_NAME, key_connector
from agentzaaheen.core.store import CustomMcpRow, Database, StoreError, StoreErrorCode
from agentzaaheen.core.vault import CredentialSlot, Keyring
from tests.fixtures.principals import MEMBER, OWNER, VIEWER
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_claude_key import HOME, RING, TENANT, audit, stored
from tests.integration.test_passkey_approvals import CODE, SITE, Clock, enrol, registry
from tests.integration.test_passkey_approvals import NOW as NOW_
from tests.unit.test_log_door_lines import lines

KEY = SecretStr("mcp-key-" + "q" * 32)  # built here, never a real key
OTHER = SecretStr("mcp-key-" + "w" * 32)
URL = "https://mcp.example.com/mcp"
PRINT = "c" * 64
NEW_PRINT = "d" * 64


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, HOME))


@dataclass(frozen=True)
class Tool:
    name: str
    description: str


@dataclass(frozen=True)
class Found:
    server_name: str = "Example"
    tools: Sequence[Tool] = field(
        default_factory=lambda: (Tool("search", "Search the web."), Tool("send", "Send an email."))
    )
    skipped: int = 0
    fingerprint: str = PRINT


class FakeTester:
    """Answers like ``net.list_tools``; records each address and the key it was given."""

    def __init__(self) -> None:
        self.answer: Found | NetError = Found()
        self.asked: list[tuple[str, str | None]] = []

    async def __call__(self, url: str, key: SecretStr | None = None) -> Found:
        self.asked.append((url, None if key is None else key.get_secret_value()))
        if isinstance(self.answer, NetError):
            raise self.answer
        return self.answer


@dataclass
class Bench:
    control: CustomMcpControl
    device: SoftAuthenticator
    clock: Clock
    tester: FakeTester

    @property
    def me(self) -> dict[str, object]:
        return {"principal": OWNER, "channel": Channel.DASHBOARD, "now": self.clock()}

    async def added(self, name: str = "example") -> CustomMcpRow:
        await self.control.add(name, URL, **self.me)  # type: ignore[arg-type]
        return await self.row(name)

    async def row(self, name: str = "example") -> CustomMcpRow:
        return next(r for r in await self.control.servers() if r.name == name)

    async def test(self, name: str = "example") -> McpVerdict:
        self.clock.now += timedelta(seconds=1)
        return await self.control.test(name, **self.me)  # type: ignore[arg-type]

    async def save_key(
        self, name: str = "example", key: SecretStr = KEY, signed: SecretStr | None = None
    ) -> McpVerdict:
        self.clock.now += timedelta(seconds=1)
        options = await self.control.key_options(name, signed or key)
        return await self.control.save_key(
            name, key, self.device.sign(options), now=self.clock(), principal=OWNER
        )

    async def approve(
        self,
        name: str = "example",
        ticks: Sequence[str] = ("search",),
        fingerprint: str = PRINT,
        signed_ticks: Sequence[str] | None = None,
    ) -> McpVerdict:
        self.clock.now += timedelta(seconds=1)
        options = await self.control.approve_options(name, fingerprint, signed_ticks or ticks)
        return await self.control.approve(
            name, fingerprint, ticks, self.device.sign(options), now=self.clock(), principal=OWNER
        )


def bench[T](
    test_db: ScratchDb, use: Callable[[Bench], Awaitable[T]], *, keyring: Keyring | None = RING
) -> T:
    async def body() -> T:
        clock, device, tester = Clock(), SoftAuthenticator(), FakeTester()
        async with open_db(test_db.app_url) as db:
            passkeys = PasskeyApprovals(
                db, TENANT, RegistryControl(db, TENANT, registry()), SITE, enrol_code=CODE, clock=clock
            )
            await enrol(passkeys, device)

            def slot(server_id: UUID, db: Database = db) -> SealedSlot:
                where = CredentialSlot(
                    tenant_id=TENANT,
                    project_id=HOME,
                    connector=key_connector(server_id),
                    name=KEY_NAME,
                    environment="production",
                )
                return SealedSlot(db.scoped(TENANT, HOME), keyring, where, access="read_write")

            control = CustomMcpControl(
                db,
                TENANT,
                taken=("github",),
                check_address=check_mcp_url,
                tester=tester,
                keys=slot,
                key_workspace=HOME,
                passkeys=passkeys,
            )
            return await use(Bench(control, device, clock, tester))

    return run(body())


# ---- the key


def test_a_signed_key_is_sealed_and_only_that_server_gets_it(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> list[object]:
        server = await b.added()
        await b.test()  # before any key: none sent
        unsigned = await b.control.save_key("example", KEY, None, now=b.clock(), principal=OWNER)
        nothing = await b.control.keys_saved()
        done = await b.save_key()
        saved = await b.control.keys_saved()
        await b.test()
        return [server.id, unsigned, nothing, done, set(saved), list(b.tester.asked)]

    server_id, unsigned, nothing, done, saved, asked = bench(test_db, use)
    assert (unsigned, nothing, done) == (McpVerdict.NEEDS_PASSKEY, {}, McpVerdict.DONE)
    assert saved == {server_id}
    assert asked == [(URL, None), (URL, KEY.get_secret_value())]
    sealed = stored(test_db)
    assert len(sealed) == 1
    assert KEY.get_secret_value().encode() not in sealed[0]
    rows = audit(test_db)
    assert ("custom_mcp.save_key", "allow", "mcp.done") in [r[:3] for r in rows]
    assert all(KEY.get_secret_value() not in r[3] for r in rows)


def test_a_signature_for_one_key_cannot_save_another(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> tuple[McpVerdict, dict[UUID, datetime]]:
        await b.added()
        return await b.save_key(key=OTHER, signed=KEY), await b.control.keys_saved()

    verdict, saved = bench(test_db, use)
    assert (verdict, saved) == (McpVerdict.PASSKEY_FAILED, {})
    assert ("custom_mcp.save_key", "deny", "mcp.passkey_failed") in [r[:3] for r in audit(test_db)]


def test_a_signature_for_one_server_cannot_save_the_other_servers_key(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> tuple[McpVerdict, dict[UUID, datetime]]:
        await b.added("one")
        await b.added("two")
        b.clock.now += timedelta(seconds=1)
        options = await b.control.key_options("one", KEY)
        verdict = await b.control.save_key("two", KEY, b.device.sign(options), now=b.clock(), principal=OWNER)
        return verdict, await b.control.keys_saved()

    assert bench(test_db, use) == (McpVerdict.PASSKEY_FAILED, {})


def test_a_bad_key_or_no_vault_is_refused_before_windows_hello(test_db: ScratchDb) -> None:
    async def bad(b: Bench) -> list[str]:
        await b.added()
        codes = []
        for key in (SecretStr("short"), SecretStr("has a space in it"), SecretStr("x" * 5000)):
            with pytest.raises(PasskeyError) as caught:
                await b.control.key_options("example", key)
            codes.append(caught.value.code)
        with pytest.raises(PasskeyError) as unknown:
            await b.control.key_options("nobody", KEY)
        return [*codes, unknown.value.code]

    assert bench(test_db, bad) == ["mcp.bad_key"] * 3 + ["mcp.unknown_server"]

    async def no_vault(b: Bench) -> str:
        await b.added("vaultless")
        with pytest.raises(PasskeyError) as caught:
            await b.control.key_options("vaultless", KEY)
        return caught.value.code

    assert bench(test_db, no_vault, keyring=None) == "mcp.no_vault"


def test_removing_a_server_deletes_its_key_and_a_new_one_of_that_name_never_gets_it(
    test_db: ScratchDb,
) -> None:
    async def use(b: Bench) -> list[object]:
        await b.added()
        await b.save_key()
        await b.control.remove("example", **b.me)  # type: ignore[arg-type]
        after_remove = await b.control.keys_saved()
        await b.added()
        await b.test()
        return [after_remove, b.tester.asked[-1]]

    after_remove, asked = bench(test_db, use)
    assert after_remove == {}
    assert asked == (URL, None)
    assert stored(test_db) == []


def test_a_key_that_will_not_open_is_never_replaced_by_no_key(test_db: ScratchDb) -> None:
    async def save(b: Bench) -> None:
        await b.added()
        await b.save_key()

    bench(test_db, save)

    # The next run has no vault (its master key file is gone): the saved key cannot be opened.
    async def test_it(b: Bench) -> tuple[str | None, list[tuple[str, str | None]]]:
        await b.test()
        row = await b.row()
        return (None if row.test is None else row.test.outcome), b.tester.asked

    outcome, asked = bench(test_db, test_it, keyring=None)
    assert (outcome, asked) == ("mcp.key_unopened", [])


# ---- approving


def test_approving_needs_a_listing_the_same_list_and_ticks_that_name_listed_tools(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> list[str]:
        await b.added()
        codes = []
        for name, fingerprint, ticks in (
            ("example", PRINT, ()),  # not tested yet
            ("nobody", PRINT, ()),
        ):
            with pytest.raises(PasskeyError) as caught:
                await b.control.approve_options(name, fingerprint, ticks)
            codes.append(caught.value.code)
        await b.test()
        tried: tuple[tuple[str, tuple[str, ...]], ...] = ((NEW_PRINT, ()), (PRINT, ("delete_everything",)))
        for fingerprint, picked in tried:
            with pytest.raises(PasskeyError) as caught:
                await b.control.approve_options("example", fingerprint, picked)
            codes.append(caught.value.code)
        unsigned = await b.control.approve(
            "example", PRINT, ("search",), None, now=b.clock(), principal=OWNER
        )
        return [*codes, unsigned.value]

    assert bench(test_db, use) == [
        "mcp.not_listed",
        "mcp.unknown_server",
        "mcp.list_changed",
        "mcp.unknown_tool",
        "mcp.needs_passkey",
    ]


def test_a_signed_approval_keeps_the_list_and_the_ticks(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> tuple[McpVerdict, McpVerdict, CustomMcpRow]:
        await b.added()
        await b.test()
        done = await b.approve(ticks=("search",))
        again = await b.control.approve("example", PRINT, ("search",), None, now=b.clock(), principal=OWNER)
        return done, again, await b.row()

    done, again, row = bench(test_db, use)
    assert (done, again) == (McpVerdict.DONE, McpVerdict.ALREADY_APPROVED)
    assert row.status == "approved"
    assert row.approval is not None
    assert (row.approval.by, row.approval.fingerprint, row.approval.read_only) == (
        OWNER.actor,
        PRINT,
        ("search",),
    )
    assert ("custom_mcp.approve", "allow", "mcp.done") in [r[:3] for r in audit(test_db)]


def test_a_signature_for_some_ticks_cannot_approve_other_ticks(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> tuple[McpVerdict, str]:
        await b.added()
        await b.test()
        # Signed with "send" left acting; the page then sends "send" as only reading.
        verdict = await b.approve(ticks=("search", "send"), signed_ticks=("search",))
        return verdict, (await b.row()).status

    assert bench(test_db, use) == (McpVerdict.PASSKEY_FAILED, "requested")


def test_a_list_that_changed_after_the_page_was_shown_is_refused(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> tuple[McpVerdict, str]:
        await b.added()
        await b.test()
        b.clock.now += timedelta(seconds=1)
        options = await b.control.approve_options("example", PRINT, ())
        b.tester.answer = Found(fingerprint=NEW_PRINT)
        await b.test()  # the server's tools changed meanwhile
        verdict = await b.control.approve(
            "example", PRINT, (), b.device.sign(options), now=b.clock(), principal=OWNER
        )
        return verdict, (await b.row()).status

    assert bench(test_db, use) == (McpVerdict.LIST_CHANGED, "requested")


# ---- drift and switching off


def test_changed_tools_switch_an_approved_server_off_until_approved_again(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> list[object]:
        await b.added()
        await b.test()
        await b.approve()
        same = await b.control.check_drift(b.clock())
        status_same = (await b.row()).status
        b.tester.answer = Found(fingerprint=NEW_PRINT)
        changed = await b.control.check_drift(b.clock())
        status_changed = (await b.row()).status
        again = await b.approve(fingerprint=NEW_PRINT, ticks=())
        return [same, status_same, changed, status_changed, again, (await b.row()).status]

    assert bench(test_db, use) == [0, "approved", 1, "changed", McpVerdict.DONE, "approved"]
    rows = [r[:3] for r in audit(test_db)]
    assert ("custom_mcp.changed", "allow", "mcp.done") in rows


def test_an_unreachable_server_stays_approved(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> tuple[int, str, str | None]:
        await b.added()
        await b.test()
        await b.approve()
        b.tester.answer = NetError(NetErrorCode.TIMEOUT, "slow")
        changed = await b.control.check_drift(b.clock())
        row = await b.row()
        return changed, row.status, None if row.test is None else row.test.outcome

    assert bench(test_db, use) == (0, "approved", "mcp.no_answer")


def test_the_chairmans_own_test_also_switches_a_changed_server_off(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> str:
        await b.added()
        await b.test()
        await b.approve()
        b.tester.answer = Found(fingerprint=NEW_PRINT)
        await b.test()
        return (await b.row()).status

    assert bench(test_db, use) == "changed"
    changed = [r for r in audit(test_db) if r[0] == "custom_mcp.changed"]
    assert len(changed) == 1


def test_only_approved_servers_are_checked(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> int:
        await b.added()
        await b.test()
        before = len(b.tester.asked)
        await b.control.check_drift(b.clock())
        return len(b.tester.asked) - before

    assert bench(test_db, use) == 0


def test_switching_off_works_at_once_and_clears_the_approval(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> list[object]:
        await b.added()
        not_on = await b.control.switch_off("example", **b.me)  # type: ignore[arg-type]
        await b.test()
        await b.approve()
        off = await b.control.switch_off("example", **b.me)  # type: ignore[arg-type]
        row = await b.row()
        unknown = await b.control.switch_off("nobody", **b.me)  # type: ignore[arg-type]
        return [not_on, off, row.status, row.approval, unknown]

    assert bench(test_db, use) == [
        McpVerdict.NOT_ON,
        McpVerdict.DONE,
        "requested",
        None,
        McpVerdict.UNKNOWN_SERVER,
    ]


def test_only_the_chairman_may_switch_off(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> McpVerdict:
        await b.added()
        return await b.control.switch_off(
            "example", principal=VIEWER, channel=Channel.DASHBOARD, now=b.clock()
        )

    assert bench(test_db, use) == McpVerdict.NOT_ALLOWED


# ---- the database's own rules


def _raw(test_db: ScratchDb, sql: str, *args: object) -> None:
    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            await conn.execute(sql, *args)
        finally:
            await conn.close()

    run(body())


def _listed(test_db: ScratchDb) -> UUID:
    async def use(b: Bench) -> UUID:
        server = await b.added()
        await b.test()
        return server.id

    return bench(test_db, use)


APPROVE_SQL = (
    "UPDATE agentzaaheen.custom_mcp_servers SET status = 'approved', approved_by = 'user:chairman',"
    " approved_at = now(), approved_fingerprint = $2, read_only_tools = $3::jsonb WHERE id = $1"
)


@pytest.mark.parametrize(
    ("fingerprint", "ticks"),
    [
        (NEW_PRINT, "[]"),  # not the list the server lists now
        (PRINT, '["delete_everything"]'),  # a tick naming no listed tool
        (PRINT, "[1]"),  # a tick that is not a name
    ],
)
def test_the_database_refuses_an_approval_the_rules_do_not_allow(
    test_db: ScratchDb, fingerprint: str, ticks: str
) -> None:
    server = _listed(test_db)
    with pytest.raises(asyncpg.CheckViolationError):
        _raw(test_db, APPROVE_SQL, server, fingerprint, ticks)


def test_the_database_refuses_a_half_approval_or_an_approved_insert(test_db: ScratchDb) -> None:
    server = _listed(test_db)
    with pytest.raises(asyncpg.CheckViolationError):
        _raw(test_db, "UPDATE agentzaaheen.custom_mcp_servers SET status = 'approved' WHERE id = $1", server)
    with pytest.raises(asyncpg.CheckViolationError):
        _raw(
            test_db,
            "UPDATE agentzaaheen.custom_mcp_servers SET approved_by = 'user:chairman', approved_at = now(),"
            " approved_fingerprint = $2, read_only_tools = '[]' WHERE id = $1",  # a request with an approval
            server,
            PRINT,
        )
    with pytest.raises(asyncpg.CheckViolationError):
        _raw(
            test_db,
            "INSERT INTO agentzaaheen.custom_mcp_servers"
            " (id, tenant_id, name, url, status, added_by, added_at)"
            " VALUES (gen_random_uuid(), $1, 'sneaky', $2, 'approved', 'user:chairman', now())",
            TENANT,
            URL,
        )


def test_the_database_keeps_an_approved_server_to_its_approved_list(test_db: ScratchDb) -> None:
    server = _listed(test_db)
    _raw(test_db, APPROVE_SQL, server, PRINT, '["search"]')  # allowed: the rules hold
    with pytest.raises(asyncpg.CheckViolationError):
        _raw(
            test_db,
            "UPDATE agentzaaheen.custom_mcp_servers SET tools_fingerprint = $2 WHERE id = $1",
            server,
            NEW_PRINT,
        )
    with pytest.raises(asyncpg.CheckViolationError):
        _raw(
            test_db,
            "UPDATE agentzaaheen.custom_mcp_servers SET approved_by = 'system:sneaky' WHERE id = $1",
            server,
        )


def test_a_signature_for_one_list_cannot_approve_the_list_that_replaced_it(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> tuple[McpVerdict, str]:
        await b.added()
        await b.test()
        b.clock.now += timedelta(seconds=1)
        old = await b.control.approve_options("example", PRINT, ())  # signed for the first list
        b.tester.answer = Found(fingerprint=NEW_PRINT)
        await b.test()  # the list changed; the page now sends the new one with the old signature
        verdict = await b.control.approve(
            "example", NEW_PRINT, (), b.device.sign(old), now=b.clock(), principal=OWNER
        )
        return verdict, (await b.row()).status

    assert bench(test_db, use) == (McpVerdict.PASSKEY_FAILED, "requested")


def _failed_test(test_db: ScratchDb) -> UUID:
    """A server whose last test listed nothing (so it has no tools and no fingerprint)."""

    async def use(b: Bench) -> UUID:
        server = await b.added()
        b.tester.answer = NetError(NetErrorCode.TIMEOUT, "slow")
        await b.test()
        return server.id

    return bench(test_db, use)


def test_the_database_refuses_an_approval_with_no_listed_tools(test_db: ScratchDb) -> None:
    server = _failed_test(test_db)  # only the approval trigger stands between this and "approved"
    with pytest.raises(asyncpg.CheckViolationError):
        _raw(test_db, APPROVE_SQL, server, PRINT, "[]")


@pytest.mark.parametrize("status", ["approved", "changed"])
def test_the_database_refuses_a_server_added_already_approved(test_db: ScratchDb, status: str) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        _raw(
            test_db,
            "INSERT INTO agentzaaheen.custom_mcp_servers"
            " (id, tenant_id, name, url, status, added_by, added_at,"
            " approved_by, approved_at, approved_fingerprint, read_only_tools)"
            " VALUES (gen_random_uuid(), $1, 'sneaky', $2, $3, 'user:chairman', now(),"
            " 'user:chairman', now(), $4, '[]')",
            TENANT,
            URL,
            status,
            PRINT,
        )


# ---- without a vault or a passkey (our server's copy, or no master key file)


def test_without_a_vault_or_passkey_keys_and_approval_are_refused_plainly(test_db: ScratchDb) -> None:
    tester = FakeTester()

    async def body() -> list[object]:
        async with open_db(test_db.app_url) as db:
            control = CustomMcpControl(
                db, TENANT, taken=(), check_address=check_mcp_url, tester=tester
            )  # no keys, no passkey
            me = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": NOW_}
            await control.add("example", URL, **me)  # type: ignore[arg-type]
            await control.test("example", **me)  # type: ignore[arg-type]
            codes: list[object] = [await control.keys_saved()]
            with pytest.raises(PasskeyError) as no_key:
                await control.key_options("example", KEY)
            with pytest.raises(PasskeyError) as no_approval:
                await control.approve_options("example", PRINT, ())
            codes += [no_key.value.code, no_approval.value.code]
            codes.append(await control.save_key("example", KEY, {"any": "thing"}, now=NOW_, principal=OWNER))
            codes.append(
                await control.approve("example", PRINT, (), {"any": "thing"}, now=NOW_, principal=OWNER)
            )
            codes.append(await control.remove("example", **me))  # type: ignore[arg-type]
            return codes

    assert run(body()) == [
        {},
        "mcp.no_vault",
        "mcp.not_allowed",
        McpVerdict.NO_VAULT,
        McpVerdict.NOT_ALLOWED,
        McpVerdict.DONE,  # removing needs no vault
    ]
    assert tester.asked == [(URL, None)]


class UndeletableSlot:
    """A vault slot whose key cannot be deleted (the database went away)."""

    ready = True

    async def save(self, secret: SecretStr) -> None:
        return None

    async def open(self) -> SecretStr:
        raise AssertionError("never opened here")

    async def forget(self) -> bool:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")


def test_a_key_that_cannot_be_deleted_never_stops_a_removal(
    test_db: ScratchDb, capsys: pytest.CaptureFixture[str]
) -> None:
    async def body() -> McpVerdict:
        async with open_db(test_db.app_url) as db:
            control = CustomMcpControl(
                db,
                TENANT,
                taken=(),
                check_address=check_mcp_url,
                tester=FakeTester(),
                keys=lambda _server: UndeletableSlot(),
                key_workspace=HOME,
            )
            me = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": NOW_}
            await control.add("example", URL, **me)  # type: ignore[arg-type]
            return await control.remove("example", **me)  # type: ignore[arg-type]

    assert run(body()) == McpVerdict.DONE
    (line,) = lines(capsys, "custom_mcp_key_not_deleted")
    assert (line["server"], line["code"], line["level"]) == ("example", "store.unavailable", "warning")


def test_each_server_keeps_its_own_key(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> tuple[list[tuple[str, str | None]], set[UUID], set[UUID]]:
        one = await b.added("one")
        two = await b.added("two")
        await b.save_key("one", KEY)
        await b.save_key("two", OTHER)
        await b.test("one")
        await b.test("two")
        return b.tester.asked, set(await b.control.keys_saved()), {one.id, two.id}

    asked, saved, both = bench(test_db, use)
    assert asked == [(URL, KEY.get_secret_value()), (URL, OTHER.get_secret_value())]
    assert saved == both
    assert len(stored(test_db)) == 2


def test_a_member_may_not_approve_a_server_or_save_its_key(test_db: ScratchDb) -> None:
    async def use(b: Bench) -> list[McpVerdict]:
        await b.added()
        await b.test()
        return [
            await b.control.approve(
                "example", PRINT, ("search",), {"id": "x"}, now=b.clock(), principal=MEMBER
            ),
            await b.control.save_key(
                "example", SecretStr("k" * 20), {"id": "x"}, now=b.clock(), principal=MEMBER
            ),
        ]

    assert bench(test_db, use) == [McpVerdict.NOT_ALLOWED, McpVerdict.NOT_ALLOWED]
