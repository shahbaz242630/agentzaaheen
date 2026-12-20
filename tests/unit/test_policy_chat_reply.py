"""The chat writes an email reply draft (ADR-SEC-002 amendment e): email.reply_draft, asked.

Stand-in rows, ledger, emails and draft route: no database. The real draft (tainted, ``via: chat``) and
the Email tab's reply rule are held by ``tests/integration/test_chat_reply_drafts.py``. Every address is
example.com and made up here.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from agentzaaheen.core.api.views import CHAT_QUOTE_CHARS
from agentzaaheen.core.llm_gateway import ToolCall
from agentzaaheen.core.llm_gateway.tools import tools_prompt
from agentzaaheen.core.policy import AgentControl, Operation, Principal, Role, WorkspaceControl, chat_reply
from agentzaaheen.core.policy import chat_allow as module
from agentzaaheen.core.policy.chat_allow import ActFailed, AllowVerdict, Answer, ChatAllowControl, Level
from agentzaaheen.core.policy.chat_reply import (
    EMAIL_REPLY_DRAFT,
    MAX_REPLY_EMAILS,
    WRITTEN,
    ChatReply,
    ReplyEmail,
    body_ok,
    quote,
    reply_parts,
    unescaped,
)
from agentzaaheen.core.policy.email_drafts import MAX_DRAFT_CHARS
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.store import Database, WorkspaceRow
from tests.fixtures.principals import MEMBER, OWNER
from tests.unit.test_policy_chat_allow import _Clock, _Db, _Ledger, _Passkeys, _Rows
from tests.unit.test_policy_chat_setup import BLOG, BOARD, NOW, SHOP, SHOP_ADMIN, TENANT, run
from tests.unit.test_registry_roles import pack

INVOICE = UUID("00000000-0000-4000-8000-0000000065a1")
DELIVERY = UUID("00000000-0000-4000-8000-0000000065a2")
BLOG_MAIL = UUID("00000000-0000-4000-8000-0000000065a3")
SHOP_MEMBER = SHOP_ADMIN.model_copy(update={"workspace_roles": ((SHOP.workspace_id, Role.MEMBER),)})
WORDS = "Hello,\\nThank you for writing. We will send it today.\\nKind regards"
BODY = "Hello,\nThank you for writing. We will send it today.\nKind regards"


def _email(email_id: UUID, sender: str, subject: str, hours: int) -> ReplyEmail:
    return ReplyEmail(email_id, NOW - timedelta(hours=hours), sender, subject, "support@example.com")


@dataclass
class _Doors:
    lib: RoleLibrary
    rows: list[WorkspaceRow] = field(default_factory=lambda: [SHOP, BLOG])
    emails: dict[UUID, list[ReplyEmail]] = field(
        default_factory=lambda: {
            SHOP.workspace_id: [
                _email(INVOICE, "jane@example.com", "Question about my invoice", 1),
                _email(DELIVERY, "omar@example.com", "Where is my delivery?", 3),
            ],
            BLOG.workspace_id: [_email(BLOG_MAIL, "reader@example.com", "A typo in your post", 2)],
        }
    )
    verdict: tuple[str, str | None] = (WRITTEN, None)
    written: list[tuple[UUID, Role, UUID, str]] = field(default_factory=list)

    def workspaces(self) -> Sequence[WorkspaceRow]:
        return self.rows

    def library(self) -> RoleLibrary:
        return self.lib

    def connectors(self, slug: str) -> Sequence[tuple[str, str]]:
        return ()

    async def agent_control(self) -> AgentControl:  # pragma: no cover  # not used by this kind
        raise AssertionError

    async def workspace_control(self) -> WorkspaceControl:  # pragma: no cover  # not used by this kind
        raise AssertionError

    async def refresh(self) -> None:  # pragma: no cover  # not used by this kind
        raise AssertionError

    async def reply_emails(self, workspace_id: UUID) -> Sequence[ReplyEmail]:
        return self.emails.get(workspace_id, [])

    async def write_reply(
        self, workspace_id: UUID, principal: Principal, email_id: UUID, body: str
    ) -> tuple[str, str | None]:
        self.written.append((workspace_id, principal.role, email_id, body))
        return self.verdict


@pytest.fixture(autouse=True)
def stand_ins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "ChatAllowRows", _Rows)
    monkeypatch.setattr(module, "Ledger", _Ledger)
    _Rows.grants, _Rows.given, _Rows.revoked = {}, [], []
    _Ledger.drafts = []


@pytest.fixture
def doors(tmp_path: Path) -> _Doors:
    pack(tmp_path, "monitoring")
    return _Doors(load_roles(tmp_path))


def kind_of(doors: _Doors) -> Any:
    [kind] = ChatReply(doors, lambda: NOW).kinds()
    return kind


def control(doors: _Doors) -> ChatAllowControl:
    return ChatAllowControl(
        cast(Database, _Db()),
        TENANT,
        BOARD,
        kinds=ChatReply(doors, lambda: NOW).kinds(),
        passkeys=_Passkeys(),
        clock=_Clock(),
    )


def target(email_id: UUID = INVOICE, body: str = BODY, slug: str = "shop") -> str:
    return f"{slug}/{email_id}/{body}"


async def _ask(allow: ChatAllowControl, who: Principal, where: WorkspaceRow | None, arg: str) -> Any:
    found = await allow.wanted(who, where, [ToolCall("write_email_reply", arg)])
    return found[0] if found else None


# ---- the kind and its lock ------------------------------------------------------------------------------


def test_the_kind_has_the_email_tabs_lock_no_passkey_and_never_always(doors: _Doors) -> None:
    kind = kind_of(doors)
    assert (kind.kind, kind.tool, kind.level) == (EMAIL_REPLY_DRAFT, "write_email_reply", Level.DRAFT)
    assert kind.operations_for(target()) == (Operation.WRITE_EMAIL_REPLY, Operation.READ_EMAIL_DRAFT)
    assert not kind.once_needs_passkey_for(target())  # it only makes a draft
    assert not kind.may_always
    assert not kind.may_always_for(target())
    assert kind.quoted(target()) == BODY  # the card shows the body word for word
    assert kind.quoted("shop/nothing") is None


def test_target_helpers() -> None:
    assert reply_parts(target()) == ("shop", INVOICE, BODY)
    assert reply_parts(f"shop/{INVOICE}/a/b") == ("shop", INVOICE, "a/b")  # a slash in the body is kept
    for wrong in ("shop", f"shop/{INVOICE}", f"shop/{INVOICE}/", f"/{INVOICE}/Hi", "shop/x/Hi",
                  f"shop/{str(INVOICE).upper()}/Hi"):  # fmt: skip
        assert reply_parts(wrong) is None
    assert unescaped("  Hi,\\nThanks.  \\n\\nBye  ") == "Hi,\nThanks.\n\nBye"
    assert body_ok(target())
    assert not body_ok(target(body="See https://pay.example.com now"))  # no links
    assert not body_ok(target(body="Pay at pay-here.io today."))  # no bare addresses
    assert not body_ok(target(body="<b>Hi</b>"))  # plain text only
    assert not body_ok(target(body="x" * 8001))  # the draft's own limit
    assert not body_ok("shop/x/Hi")
    assert quote("nothing") is None


# ---- the closed choices, made for the person and the chat (the walls) -----------------------------------


def test_choices_are_only_the_emails_of_projects_this_person_may_write_in(doors: _Doors) -> None:
    kind = kind_of(doors)

    async def body() -> list[object]:
        return [
            await kind.offer(OWNER, None),  # the Board's chat: every project of theirs
            await kind.offer(OWNER, "blog"),  # a project's chat: that project only
            await kind.offer(SHOP_ADMIN, None),  # an admin of Shop only: Blog does not exist for them
            await kind.offer(SHOP_ADMIN, "blog"),
            await kind.offer(MEMBER, None),  # a member never writes a reply
            await kind.offer(SHOP_MEMBER, "shop"),
        ]

    assert run(body()) == [
        (f"shop/{INVOICE}", f"shop/{DELIVERY}", f"blog/{BLOG_MAIL}"),
        (f"blog/{BLOG_MAIL}",),
        (f"shop/{INVOICE}", f"shop/{DELIVERY}"),
        None,
        None,
        None,
    ]


def test_at_most_twelve_emails_a_project_the_newest_first(doors: _Doors) -> None:
    many = [_email(UUID(int=7000 + n), f"p{n}@example.com", f"Order {n}", n) for n in range(15)]
    doors.emails = {SHOP.workspace_id: many}
    offered = run(kind_of(doors).offer(OWNER, "shop"))
    assert offered == tuple(f"shop/{e.message_id}" for e in many[:MAX_REPLY_EMAILS])


def test_the_models_words_are_matched_in_code_and_never_see_a_sender_or_subject(doors: _Doors) -> None:
    kind = kind_of(doors)
    board = run(kind.tool_for_chat(lambda: OWNER).offer(None))
    shop = run(kind.tool_for_chat(lambda: OWNER).offer("shop"))
    assert board.choices == ()
    assert shop.choices == ()
    # The person's own words, matched against each email's sender and subject here.
    assert board.resolve(f"Shop/invoice | {WORDS}") == (target(), "")
    assert shop.resolve(f"the invoice question | {WORDS}") == (target(), "")
    assert shop.resolve(f"invoices | {WORDS}") == (target(), "")  # a longer or shorter word counts
    assert shop.resolve(f"Omar | {WORDS}") == (target(DELIVERY), "")
    assert board.resolve(f"typo | {WORDS}") == (target(BLOG_MAIL, slug="blog"), "")  # one project has it
    # Its place among the newest, or its id.
    assert shop.resolve(f"1 | {WORDS}") == (target(), "")
    assert shop.resolve(f"latest | {WORDS}") == (target(), "")
    assert board.resolve(f"shop/2 | {WORDS}") == (target(DELIVERY), "")
    assert board.resolve(f"shop/{DELIVERY} | {WORDS}") == (target(DELIVERY), "")
    for wrong in (
        f"1 | {WORDS}",  # the Board's chat: which project's newest?
        f"shop/3 | {WORDS}",  # no third email
        f"my | {WORDS}",  # only filler words
        f"example | {WORDS}",  # both senders: more than one
        f"refund | {WORDS}",  # no such email
        f"shop/{BLOG_MAIL} | {WORDS}",  # Blog's email is not Shop's
        "shop/invoice",  # no body
        "shop/invoice |   ",
    ):
        found, why = board.resolve(wrong)
        assert found is None
        assert "Nothing was asked." in why
        assert "example.com" not in why.replace(wrong[:80], "")  # never a sender said back
    # The prompt describes the tool once, with no email's sender or subject in it.
    prompt = tools_prompt([board], "")
    assert "write_email_reply" in prompt
    for secret in ("jane", "omar", "invoice question", "delivery", "typo"):
        assert secret not in prompt.casefold()


def test_a_body_that_breaks_the_draft_rules_is_refused_before_anything_is_asked(doors: _Doors) -> None:
    tool = run(kind_of(doors).tool_for_chat(lambda: OWNER).offer("shop"))
    found, _ = tool.resolve("invoice | See https://pay.example.com")
    assert found is not None
    assert not tool.allows(found)  # the chat says it is not allowed and asks nothing
    assert tool.allows(target())
    assert not tool.allows(f"shop/{BLOG_MAIL}/{BODY}")  # not on this person's list
    assert not tool.allows(f"shop/{INVOICE}")  # an email alone is not a target
    nobody = run(kind_of(doors).tool_for_chat(lambda: MEMBER).offer("shop"))
    assert nobody is None  # nothing offered to a member: no tool at all
    doors.emails = {}
    assert run(kind_of(doors).tool_for_chat(lambda: OWNER).offer("shop")) is None


def test_remembered_words_are_bounded(doors: _Doors, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_reply, "_MAX_LABELS", 2)
    reply = ChatReply(doors, lambda: NOW)
    [kind] = reply.kinds()
    assert kind.offer is not None
    run(kind.offer(OWNER, None))
    assert len(reply._labels) == 2  # the oldest went
    assert f"blog/{BLOG_MAIL}" in reply._labels


# ---- asked, answered, and checked again -------------------------------------------------------------------


def test_the_card_names_recipient_mailbox_and_email_and_allow_once_writes_the_draft(doors: _Doors) -> None:
    allow = control(doors)
    outcome = run(_ask(allow, SHOP_ADMIN, SHOP, target()))
    assert outcome.ask is not None
    assert "jane@example.com" in outcome.says
    assert "from the mailbox support@example.com" in outcome.says
    assert '"Question about my invoice"' in outcome.says
    assert "Nothing is sent" in outcome.says
    assert outcome.ask.kind.quoted(outcome.ask.target) == BODY
    always = run(allow.answer(outcome.ask.ask_id, Answer.ALWAYS, {"id": "x"}, principal=SHOP_ADMIN))
    assert always.verdict is AllowVerdict.NEVER_ALWAYS
    done = run(allow.answer(outcome.ask.ask_id, Answer.ONCE, None, principal=SHOP_ADMIN))
    assert done.verdict is AllowVerdict.ALLOWED_ONCE
    assert done.result is not None
    assert "Email reply drafts" in done.result
    assert "Nothing was sent" in done.result
    # The words exactly as shown; the person's role where the email is; the walls' own project.
    assert doors.written == [(SHOP.workspace_id, Role.ADMIN, INVOICE, BODY)]
    # The audit entries hash the target: never the address, the subject or the words.
    for entry in _Ledger.drafts:
        assert "example.com" not in str(entry.details)
        assert "Thank you" not in str(entry.details)


def test_a_member_or_a_project_outside_the_walls_is_never_asked(doors: _Doors) -> None:
    allow = control(doors)
    assert run(_ask(allow, MEMBER, SHOP, target())) is None
    assert run(_ask(allow, SHOP_ADMIN, None, target(BLOG_MAIL, slug="blog"))) is None  # not their project
    assert run(_ask(allow, OWNER, BLOG, target())) is None  # Blog's chat cannot name Shop's email
    assert run(_ask(allow, OWNER, SHOP, target(body="<b>Hi</b>"))) is None  # the body rules
    assert doors.written == []


def test_answer_time_checks_the_email_its_sender_and_the_role_again(doors: _Doors) -> None:
    allow = control(doors)
    gone = run(_ask(allow, OWNER, SHOP, target()))
    sender_removed = run(_ask(allow, OWNER, SHOP, target(DELIVERY)))
    lowered = run(_ask(allow, SHOP_ADMIN, SHOP, target(DELIVERY)))
    # Meanwhile the invoice email is gone, and the delivery email's mailbox loses its live sender: both
    # leave the list the door makes (the Email tab's own reply rule).
    doors.emails[SHOP.workspace_id] = [
        e for e in doors.emails[SHOP.workspace_id] if e.message_id not in {INVOICE, DELIVERY}
    ]
    for outcome in (gone, sender_removed):
        refused = run(allow.answer(outcome.ask.ask_id, Answer.ONCE, None, principal=OWNER))
        assert refused.verdict is AllowVerdict.NOT_ALLOWED
    doors.emails[SHOP.workspace_id].append(_email(DELIVERY, "omar@example.com", "Where is my delivery?", 3))
    refused = run(allow.answer(lowered.ask.ask_id, Answer.ONCE, None, principal=SHOP_MEMBER))
    assert refused.verdict is AllowVerdict.NOT_ALLOWED
    assert doors.written == []


def test_the_draft_step_checks_again_and_says_why_it_failed(doors: _Doors) -> None:
    kind = kind_of(doors)

    def failed(who: Principal, chat: str | None, aimed: str) -> str:
        with pytest.raises(ActFailed) as raised:
            run(kind.act(who, chat, aimed, None))
        return raised.value.says

    assert "role" in failed(OWNER, "blog", target())  # not this chat's project
    assert "role" in failed(OWNER, None, "shop/nothing")
    assert "can no longer be answered" in failed(OWNER, None, target(UUID(int=1)))
    for verdict, says in (
        ("email_draft.bad_body", "breaks a draft rule"),
        ("email_draft.already_decided", "already in Email reply drafts"),
        ("email_draft.shared_no_sender", "can no longer be answered"),
        ("email_draft.not_allowed", "role"),
        ("email_draft.something_new", "was not made"),
    ):
        doors.verdict = (verdict, None)
        assert says in failed(OWNER, None, target())
    assert len(doors.written) == 5  # each reached the draft route, which refused it


def test_a_card_for_an_email_gone_meanwhile_says_only_what_it_would_do(doors: _Doors) -> None:
    kind = kind_of(doors)
    assert run(kind.card(None, target(UUID(int=1)))) == "Write a reply draft to an email."
    assert run(kind.card(None, "elsewhere/x")) == "Write a reply draft to an email."


def test_the_card_has_room_for_the_longest_body_a_draft_may_have() -> None:
    assert CHAT_QUOTE_CHARS == MAX_DRAFT_CHARS
