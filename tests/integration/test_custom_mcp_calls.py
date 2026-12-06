"""Calling a tool on an approved custom MCP server, every rule first (ADR-SEC-011, F20 slice 3a).

Real database, real passkey (SoftAuthenticator), real vault; the server is a
fake that records what it was sent. Only "only reads" tools of approved
servers are ever called; limits hold; nothing secret or about a customer goes
out; the tool list is checked against the approval before a run's first call;
arguments must fit the tool's shape; the audit never holds the words.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.broker import SealedSlot
from agentzaaheen.core.llm_gateway import KnownNames
from agentzaaheen.core.net import NetError, NetErrorCode, check_mcp_url
from agentzaaheen.core.policy import (
    Channel,
    CustomMcpControl,
    McpCaller,
    McpCallResult,
    McpCallVerdict,
    PasskeyApprovals,
    RegistryControl,
)
from agentzaaheen.core.policy import custom_mcp_calls as calls_module
from agentzaaheen.core.policy.custom_mcp import KEY_NAME, key_connector
from agentzaaheen.core.store import CustomMcpRow, Database
from agentzaaheen.core.vault import CredentialSlot, Keyring
from tests.fixtures.name_prints import PRINTER
from tests.fixtures.principals import OWNER
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_claude_key import HOME, RING, TENANT
from tests.integration.test_custom_mcp_approval import KEY, NEW_PRINT, PRINT, URL, FakeTester, Found, Tool
from tests.integration.test_passkey_approvals import CODE, SITE, Clock, enrol, registry

SEARCH_SHAPE = json.dumps(
    {
        "type": "object",
        "properties": {"q": {"type": "string"}, "limit": {"type": "integer"}},
        "required": ["q"],
        "additionalProperties": False,
    },
    sort_keys=True,
)
NAMES = KnownNames.of(["Grace Hopper"], PRINTER)


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, HOME))


@dataclass(frozen=True)
class ShapedTool:
    name: str
    description: str
    shape: str = "{}"


@dataclass(frozen=True)
class FreshListing:
    server_name: str = "Example"
    tools: tuple[ShapedTool, ...] = field(
        default_factory=lambda: (
            ShapedTool("search", "Search the web.", SEARCH_SHAPE),
            ShapedTool("send", "Send."),
        )
    )
    skipped: int = 0
    fingerprint: str = PRINT


@dataclass(frozen=True)
class Answer:
    text: str
    is_error: bool = False


class Server:
    """The far end: what a fresh listing says, what a call answers, and what it was sent."""

    def __init__(self) -> None:
        self.listing: FreshListing | NetError = FreshListing()
        self.answer: Answer | NetError = Answer("Sunny, 21 degrees.")
        self.listed: list[str | None] = []
        self.called: list[tuple[str, str, dict[str, object], str | None]] = []

    async def lister(self, url: str, key: SecretStr | None) -> FreshListing:
        self.listed.append(None if key is None else key.get_secret_value())
        if isinstance(self.listing, NetError):
            raise self.listing
        return self.listing

    async def calling(
        self, url: str, tool: str, arguments: dict[str, object], key: SecretStr | None
    ) -> Answer:
        self.called.append((url, tool, arguments, None if key is None else key.get_secret_value()))
        if isinstance(self.answer, NetError):
            raise self.answer
        return self.answer


@dataclass
class Rig:
    control: CustomMcpControl
    caller: McpCaller
    server: Server
    clock: Clock
    device: SoftAuthenticator

    @property
    def me(self) -> dict[str, object]:
        return {"principal": OWNER, "channel": Channel.DASHBOARD, "now": self.clock()}

    async def approved(self, *, read_only: Sequence[str] = ("search",), key: SecretStr | None = None) -> None:
        await self.control.add("example", URL, **self.me)  # type: ignore[arg-type]
        await self.control.test("example", **self.me)  # type: ignore[arg-type]
        if key is not None:
            self.clock.now += timedelta(seconds=1)
            options = await self.control.key_options("example", key)
            await self.control.save_key(
                "example", key, self.device.sign(options), now=self.clock(), principal=OWNER
            )
        self.clock.now += timedelta(seconds=1)
        options = await self.control.approve_options("example", PRINT, read_only)
        await self.control.approve(
            "example", PRINT, read_only, self.device.sign(options), now=self.clock(), principal=OWNER
        )

    async def row(self) -> CustomMcpRow:
        return next(r for r in await self.control.servers() if r.name == "example")

    async def call(
        self, arguments: dict[str, object] | None = None, tool: str = "search", run_id: UUID | None = None
    ) -> McpCallResult:
        return await self.caller.call(
            "example", tool, {"q": "weather"} if arguments is None else arguments, run_id=run_id or RUN
        )


RUN = uuid4()


def rig[T](
    test_db: ScratchDb,
    use: Callable[[Rig], Awaitable[T]],
    *,
    names: KnownNames | None = NAMES,
    keyring: Keyring | None = RING,
) -> T:
    async def body() -> T:
        clock, device = Clock(), SoftAuthenticator()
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

            tester = FakeTester()
            tester.answer = Found(tools=(Tool("search", "Search the web."), Tool("send", "Send.")))
            control = CustomMcpControl(
                db,
                TENANT,
                taken=(),
                check_address=check_mcp_url,
                tester=tester,
                keys=slot,
                key_workspace=HOME,
                passkeys=passkeys,
            )
            server = Server()
            caller = McpCaller(
                db, TENANT, keys=slot, names=names, lister=server.lister, calling=server.calling, clock=clock
            )
            return await use(Rig(control, caller, server, clock, device))

    return run(body())


def calls_audited(test_db: ScratchDb) -> list[tuple[str, str, str]]:
    async def body() -> list[tuple[str, str, str]]:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            rows = await conn.fetch(
                "SELECT outcome, reason_code, details::text AS d FROM agentzaaheen.audit_log"
                " WHERE tenant_id = $1 AND action = 'custom_mcp.call' ORDER BY seq",
                TENANT,
            )
        finally:
            await conn.close()
        return [(r["outcome"], r["reason_code"], r["d"]) for r in rows]

    return run(body())


# ---- what may be called


def test_a_read_tool_of_an_approved_server_is_called_with_its_key(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> tuple[McpCallResult, Server]:
        await r.approved(key=KEY)
        return await r.call({"q": "weather", "limit": 3}), r.server

    result, server = rig(test_db, use)
    assert result == McpCallResult(McpCallVerdict.DONE, "Sunny, 21 degrees.", False, went_out=True)
    assert server.called == [(URL, "search", {"q": "weather", "limit": 3}, KEY.get_secret_value())]
    assert server.listed == [KEY.get_secret_value()]  # the list was checked first, with the key
    ((outcome, reason, details),) = calls_audited(test_db)
    assert (outcome, reason) == ("allow", "mcp_call.done")
    assert '"sent_sha256"' in details
    assert "weather" not in details  # the words never reach the audit


def test_without_a_key_none_is_sent(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> list[tuple[str, str, dict[str, object], str | None]]:
        await r.approved()
        await r.call()
        return r.server.called

    assert rig(test_db, use)[0][3] is None


@pytest.mark.parametrize(
    ("tool", "verdict"),
    [("send", McpCallVerdict.ACTS), ("delete_all", McpCallVerdict.UNKNOWN_TOOL)],
)
def test_acting_and_unknown_tools_are_never_called(
    test_db: ScratchDb, tool: str, verdict: McpCallVerdict
) -> None:
    async def use(r: Rig) -> tuple[McpCallVerdict, int]:
        await r.approved()
        return (await r.call(tool=tool)).verdict, len(r.server.called) + len(r.server.listed)

    assert rig(test_db, use) == (verdict, 0)


def test_only_approved_servers_are_called(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> list[McpCallVerdict]:
        unknown = (await r.call()).verdict
        await r.control.add("example", URL, **r.me)  # type: ignore[arg-type]
        await r.control.test("example", **r.me)  # type: ignore[arg-type]
        requested = (await r.call()).verdict
        return [unknown, requested]

    assert rig(test_db, use) == [McpCallVerdict.UNKNOWN_SERVER, McpCallVerdict.NOT_APPROVED]


# ---- what may go out


@pytest.mark.parametrize(
    ("arguments", "verdict"),
    [
        ({"q": "x" * (9 * 1024)}, McpCallVerdict.TOO_BIG),
        ({"q": "use sk-ant-api03-" + "a" * 40}, McpCallVerdict.SECRET),
        ({"q": "write to grace@example.com"}, McpCallVerdict.CUSTOMER_DATA),
        ({"q": "what did Grace Hopper buy"}, McpCallVerdict.CUSTOMER_DATA),
        ({"q": "card 4111 1111 1111 1111"}, McpCallVerdict.CUSTOMER_DATA),
        ({"q": float("nan")}, McpCallVerdict.NOT_DATA),
    ],
)
def test_nothing_secret_or_about_a_customer_goes_out(
    test_db: ScratchDb, arguments: dict[str, object], verdict: McpCallVerdict
) -> None:
    async def use(r: Rig) -> tuple[McpCallVerdict, int]:
        await r.approved()
        return (await r.call(arguments)).verdict, len(r.server.called)

    assert rig(test_db, use) == (verdict, 0)
    ((outcome, reason, details),) = calls_audited(test_db)
    assert (outcome, reason) == ("deny", verdict.value)
    assert "Grace" not in details
    assert "grace@" not in details


def test_without_a_name_list_nothing_goes(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> tuple[McpCallVerdict, int]:
        await r.approved()
        return (await r.call()).verdict, len(r.server.called)

    assert rig(test_db, use, names=None) == (McpCallVerdict.NO_NAME_LIST, 0)


@pytest.mark.parametrize(
    "arguments",
    [{}, {"q": 7}, {"q": "w", "extra": "x"}, {"q": "w", "limit": True}],
)
def test_arguments_must_fit_the_tools_shape(test_db: ScratchDb, arguments: dict[str, object]) -> None:
    async def use(r: Rig) -> tuple[McpCallVerdict, int]:
        await r.approved()
        return (await r.call(arguments)).verdict, len(r.server.called)

    assert rig(test_db, use) == (McpCallVerdict.BAD_ARGUMENTS, 0)


# ---- the list checked before a run's first call


def test_a_changed_list_switches_the_server_off_before_anything_is_sent(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> tuple[McpCallVerdict, str, int, McpCallVerdict]:
        await r.approved()
        r.server.listing = FreshListing(fingerprint=NEW_PRINT)
        verdict = (await r.call()).verdict
        after = (await r.call(run_id=uuid4())).verdict
        return verdict, (await r.row()).status, len(r.server.called), after

    assert rig(test_db, use) == (McpCallVerdict.CHANGED, "changed", 0, McpCallVerdict.NOT_APPROVED)


def test_the_list_is_checked_once_per_run_and_again_for_a_new_run(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> int:
        await r.approved()
        await r.call()
        await r.call()
        await r.call(run_id=uuid4())
        return len(r.server.listed)

    assert rig(test_db, use) == 2


def test_a_list_that_cannot_be_fetched_sends_nothing(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> tuple[McpCallResult, int]:
        await r.approved()
        r.server.listing = NetError(NetErrorCode.TIMEOUT, "slow")
        return await r.call(), len(r.server.called)

    assert rig(test_db, use) == (McpCallResult(McpCallVerdict.FAILED, outcome="net.timeout"), 0)


def test_a_key_that_will_not_open_sends_nothing(test_db: ScratchDb) -> None:
    async def save(r: Rig) -> None:
        await r.approved(key=KEY)

    rig(test_db, save)

    async def use(r: Rig) -> tuple[McpCallVerdict, int]:
        return (await r.call()).verdict, len(r.server.called) + len(r.server.listed)

    assert rig(test_db, use, keyring=None) == (McpCallVerdict.KEY_UNOPENED, 0)


# ---- limits


def test_ten_calls_per_run(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> tuple[list[McpCallVerdict], McpCallVerdict]:
        await r.approved()
        verdicts = [(await r.call()).verdict for _ in range(11)]
        other_run = (await r.call(run_id=uuid4())).verdict
        return verdicts, other_run

    verdicts, other_run = rig(test_db, use)
    assert verdicts == [McpCallVerdict.DONE] * 10 + [McpCallVerdict.RUN_LIMIT]
    assert other_run is McpCallVerdict.DONE


def test_a_daily_cap_per_server(test_db: ScratchDb, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(calls_module, "MAX_CALLS_PER_DAY", 3)

    async def use(r: Rig) -> tuple[list[McpCallVerdict], McpCallVerdict]:
        await r.approved()
        verdicts = [(await r.call(run_id=uuid4())).verdict for _ in range(4)]
        r.clock.now += timedelta(days=1)
        return verdicts, (await r.call(run_id=uuid4())).verdict

    verdicts, next_day = rig(test_db, use)
    assert verdicts == [McpCallVerdict.DONE] * 3 + [McpCallVerdict.DAY_LIMIT]
    assert next_day is McpCallVerdict.DONE


def test_five_failures_in_a_row_pause_the_server_for_an_hour(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> tuple[list[McpCallVerdict], McpCallVerdict, McpCallVerdict]:
        await r.approved()
        r.server.answer = NetError(NetErrorCode.SERVER_ERROR, "boom")
        failed = [(await r.call(run_id=uuid4())).verdict for _ in range(6)]
        r.clock.now += timedelta(minutes=59)
        still = (await r.call(run_id=uuid4())).verdict
        r.clock.now += timedelta(minutes=2)
        r.server.answer = Answer("back")
        return failed, still, (await r.call(run_id=uuid4())).verdict

    failed, still, back = rig(test_db, use)
    assert failed == [McpCallVerdict.FAILED] * 5 + [McpCallVerdict.PAUSED]
    assert still is McpCallVerdict.PAUSED
    assert back is McpCallVerdict.DONE


def test_a_success_clears_the_failure_count(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> McpCallVerdict:
        await r.approved()
        for _ in range(4):
            r.server.answer = NetError(NetErrorCode.SERVER_ERROR, "boom")
            await r.call(run_id=uuid4())
        r.server.answer = Answer("ok")
        await r.call(run_id=uuid4())
        r.server.answer = NetError(NetErrorCode.SERVER_ERROR, "boom")
        await r.call(run_id=uuid4())  # 1 in a row since the success, not 5
        r.server.answer = Answer("ok")
        return (await r.call(run_id=uuid4())).verdict

    assert rig(test_db, use) is McpCallVerdict.DONE  # not paused


# ---- what comes back


def test_a_long_reply_is_cut_before_a_model_sees_it(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> McpCallResult:
        await r.approved()
        r.server.answer = Answer("x" * 20_000, is_error=True)
        return await r.call()

    result = rig(test_db, use)
    assert len(result.text) <= calls_module.MODEL_CHARS
    assert "20,000 characters" in result.text
    assert result.is_error


def test_a_finished_run_is_forgotten(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> int:
        await r.approved()
        await r.call()
        r.caller.forget_run(RUN)
        await r.call()
        return len(r.server.listed)

    assert rig(test_db, use) == 2  # checked again: the run's memory went
