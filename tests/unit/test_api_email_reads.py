"""An asked agent's ``email.read`` (ADR-045 E3): its own workspace's stored emails, bounded, untrusted.

A stand-in store: no database. The real wall is held by ``tests/integration/test_email_triage_store.py``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Coroutine
from datetime import UTC, datetime
from typing import Any, ClassVar, cast
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.api import email_reads as module
from agentzaaheen.core.api.email_reads import (
    EMAIL_READ,
    EMAIL_READ_SPEC,
    EMAIL_TOOLS,
    MAX_BODY_CHARS,
    NO_EMAIL,
    EmailReads,
    email_text,
    emails_text,
    limit_of,
)
from agentzaaheen.core.policy import Target
from agentzaaheen.core.policy.agent_mcp_tools import DraftPlan
from agentzaaheen.core.policy.email_drafts import EMAIL_DRAFT, EMAIL_DRAFT_SPEC, EMAIL_THREAD
from agentzaaheen.core.sdk import DataClass, SourceError, ToolLevel, Trust, WrongRequestError
from agentzaaheen.core.store import Database, StoreError, StoreErrorCode, WorkspaceRow
from agentzaaheen.core.store.email_triage import StoredEmail

AT = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
TENANT = UUID("00000000-0000-4000-8000-0000000048c0")
SHOP = WorkspaceRow(UUID("00000000-0000-4000-8000-0000000048c1"), "shop", "Shop")


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def call(answer: Awaitable[str]) -> str:
    """A tool run's answer (a run is any awaitable, not only a coroutine)."""

    async def waited() -> str:
        return await answer

    return asyncio.run(waited())


def stored(mail_class: str | None = "L4", body: str | None = "Please refund me.") -> StoredEmail:
    return StoredEmail(uuid4(), "gmail", AT, "customer@example.com", "Refund", body, 1, mail_class)


def test_the_tool_is_a_read_of_untrusted_customer_data_that_reaches_nothing_outside() -> None:
    assert EMAIL_TOOLS == {EMAIL_READ: EMAIL_READ_SPEC, EMAIL_DRAFT: EMAIL_DRAFT_SPEC}
    assert EMAIL_READ_SPEC.level is ToolLevel.READ
    assert EMAIL_READ_SPEC.output_data_class is DataClass.CUSTOMER_PII
    assert EMAIL_READ_SPEC.result_trust is Trust.UNTRUSTED
    assert not EMAIL_READ_SPEC.outbound
    assert EMAIL_READ_SPEC.target_kind is None


@pytest.mark.parametrize(("args", "limit"), [({}, 5), ({"limit": 1}, 1), ({"limit": 10}, 10)])
def test_it_takes_nothing_or_a_limit(args: dict[str, object], limit: int) -> None:
    assert limit_of(args) == limit


@pytest.mark.parametrize(
    "args",
    [
        {"limit": 0},
        {"limit": 11},
        {"limit": "5"},
        {"limit": True},
        {"project": "other"},
        {"limit": 2, "x": 1},
    ],
)
def test_anything_else_is_refused(args: dict[str, object]) -> None:
    with pytest.raises(SourceError):
        limit_of(args)


def test_an_email_shows_its_class_and_the_senders_domain_only() -> None:
    text = email_text(stored())
    assert "class: L4 severe" in text
    assert "from a sender at example.com" in text
    assert "customer@example.com" not in text
    assert "attachments: 1" in text
    assert "Subject: Refund" in text
    assert text.endswith("Please refund me.")
    assert "not classified yet" in email_text(stored(None))
    assert "(blanked after 30 days)" in email_text(stored(body=None))
    long = email_text(stored(body="x" * (MAX_BODY_CHARS + 10)))
    assert long.split("Subject: Refund\n")[1] == "x" * MAX_BODY_CHARS
    odd = StoredEmail(uuid4(), "gmail", AT, "nobody@", "s", "b", 0, "L0")
    assert "from a sender at unknown" in email_text(odd)


def test_an_email_shows_the_name_to_greet_its_sender_by_and_never_the_rest_of_their_from() -> None:
    def named(name: str | None) -> StoredEmail:
        # A fixed id: a random one sometimes holds "4111", which the last checks look for.
        return StoredEmail(
            UUID(int=0), "gmail", AT, "s.e@example.com", "Help", "Hi.", 0, "L2", sender_name=name
        )

    assert "\nGreet the sender as: Sarah\nSubject: Help" in email_text(named("Sarah Example"))
    assert "Example" not in email_text(named("Sarah Example"))  # the first name only, when it is clear
    none_given = 'Sender\'s name: none given (greet them with "Hello,")'
    assert none_given in email_text(named(None))
    odd = email_text(named("Refund 4111 now"))  # not plainly a name: nothing of it reaches the run
    assert none_given in odd
    assert "4111" not in odd
    assert "Sarah" not in repr(named("Sarah Example"))


def test_no_email_is_said_plainly() -> None:
    assert emails_text([]) == NO_EMAIL
    assert emails_text([stored(), stored("L2")]).count("---") == 1


class _Rows:
    found: ClassVar[list[StoredEmail]] = []
    fails: bool = False
    asked: ClassVar[list[tuple[object, int]]] = []

    def __init__(self, scope: object) -> None:
        self.scope = scope

    async def newest(self, limit: int = 20) -> list[StoredEmail]:
        if _Rows.fails:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        _Rows.asked.append((self.scope, limit))
        return _Rows.found[:limit]


class _Db:
    def scoped(self, tenant_id: UUID, workspace_id: UUID) -> tuple[UUID, UUID]:
        return (tenant_id, workspace_id)


def made() -> EmailReads:
    async def database() -> Database:
        return cast(Database, _Db())

    return EmailReads(database, TENANT, lambda w: SHOP if w == SHOP.workspace_id else None)


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> EmailReads:
    monkeypatch.setattr(module, "EmailTriageRows", _Rows)
    _Rows.found, _Rows.fails, _Rows.asked = [stored(), stored("L2")], False, []
    return made()


def test_an_asked_agent_reads_only_its_own_workspace(
    reads: EmailReads, capsys: pytest.CaptureFixture[str]
) -> None:
    reads = made()  # made inside the test, so its log lines go to the captured stream
    tools = run(reads.tools_for(SHOP.workspace_id))
    assert tools.specs == {}  # the spec and the permission stay the runner's (the frozen job card)
    answer = call(tools.runs[EMAIL_READ]({"limit": 1}, None))
    assert answer.count("Email ") == 1
    # The newest 20 once as the run starts (what a draft may answer), then the read itself.
    assert _Rows.asked == [((TENANT, SHOP.workspace_id), 20), ((TENANT, SHOP.workspace_id), 1)]
    said = capsys.readouterr().err
    assert '"event": "email_tool_read"' in said
    assert "Refund" not in said
    assert "customer@example.com" not in said


def test_a_workspace_that_is_not_active_gets_no_tool(reads: EmailReads) -> None:
    assert run(reads.tools_for(uuid4())).runs == {}


def test_a_store_failure_is_a_refusal_not_a_crash(reads: EmailReads) -> None:
    run_tool = run(reads.tools_for(SHOP.workspace_id)).runs[EMAIL_READ]
    _Rows.fails = True
    with pytest.raises(SourceError, match="could not be read"):
        call(run_tool({}, None))
    with pytest.raises(SourceError):
        call(run_tool({"limit": 99}, None))


# ---- email.draft (ADR-045 E4): the target owner, the argument check and the drafter


def test_a_draft_answers_only_a_stored_email_of_this_workspace_and_freezes_its_sender(
    reads: EmailReads,
) -> None:
    first, newsletter = stored("L2"), stored("L0")
    _Rows.found = [first, newsletter]
    tools = run(reads.tools_for(SHOP.workspace_id))
    mine, other = Target(kind=EMAIL_THREAD, ref=str(first.id)), Target(kind=EMAIL_THREAD, ref=str(uuid4()))
    assert tools.owners[EMAIL_THREAD](SHOP.workspace_id, mine) is True
    assert tools.owners[EMAIL_THREAD](SHOP.workspace_id, other) is False
    assert tools.owners[EMAIL_THREAD](SHOP.workspace_id, Target(kind="ticket", ref=str(first.id))) is False
    assert tools.args[EMAIL_DRAFT]({"body": "Thanks, we will look."}) is None
    with pytest.raises(WrongRequestError, match="Send only email and body"):
        tools.args[EMAIL_DRAFT]({"body": "x", "to": "someone@example.com"})
    plan = tools.drafters[EMAIL_DRAFT]({"body": "Thanks."}, mine)
    assert plan == DraftPlan(
        payload={"body": "Thanks.", "to": "customer@example.com"}, recipient="customer@example.com"
    )
    assert tools.drafters[EMAIL_DRAFT]({"body": "Thanks."}, other) == "gate.target_not_owned"
    newsletter_target = Target(kind=EMAIL_THREAD, ref=str(newsletter.id))
    assert tools.drafters[EMAIL_DRAFT]({"body": "Thanks."}, newsletter_target) == module.NO_REPLY
    assert tools.drafters[EMAIL_DRAFT]({"body": "see https://example.com"}, mine) == "email.link_not_allowed"


def test_a_draft_carries_the_name_its_recipient_gave_read_from_the_stored_email(reads: EmailReads) -> None:
    named = StoredEmail(uuid4(), "gmail", AT, "s.e@example.com", "Help", "Hi.", 0, "L2", "Sarah Example")
    _Rows.found = [named]
    tools = run(reads.tools_for(SHOP.workspace_id))
    plan = tools.drafters[EMAIL_DRAFT](
        {"body": "Hi Sarah, thanks."}, Target(kind=EMAIL_THREAD, ref=str(named.id))
    )
    assert isinstance(plan, DraftPlan)
    assert (plan.recipient, plan.recipient_name) == ("s.e@example.com", "Sarah Example")
    assert plan.payload == {"body": "Hi Sarah, thanks.", "to": "s.e@example.com"}  # the name is not proposed
    assert "Sarah Example" not in repr(plan)


@pytest.mark.usefixtures("reads")
def test_an_allowed_link_host_passes_only_when_it_is_named_exactly() -> None:
    async def database() -> Database:
        return cast(Database, _Db())

    first = stored("L2")
    _Rows.found, _Rows.fails = [first], False
    reads = EmailReads(database, TENANT, lambda _w: SHOP, link_hosts=("Help.Example.com",))
    tools = run(reads.tools_for(SHOP.workspace_id))
    target = Target(kind=EMAIL_THREAD, ref=str(first.id))
    assert isinstance(
        tools.drafters[EMAIL_DRAFT]({"body": "See https://help.example.com/a"}, target), DraftPlan
    )
    assert (
        tools.args[EMAIL_DRAFT]({"body": "See https://evil-help.example.com/a"}) == "email.link_not_allowed"
    )


def test_unreadable_emails_leave_nothing_to_answer(
    reads: EmailReads, capsys: pytest.CaptureFixture[str]
) -> None:
    reads = made()
    _Rows.fails = True
    tools = run(reads.tools_for(SHOP.workspace_id))
    assert tools.owners[EMAIL_THREAD](SHOP.workspace_id, Target(kind=EMAIL_THREAD, ref=str(uuid4()))) is False
    assert '"event": "email_tool_unreadable"' in capsys.readouterr().err
