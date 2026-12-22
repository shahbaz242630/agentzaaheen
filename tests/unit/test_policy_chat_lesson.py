"""The chat offers to keep a correction as a lesson (ADR-050, 21 Dec 2026): lesson.keep, asked.

Stand-in rows, ledger and Lessons card: no database. The real lesson (``person.taught``, active, audited
``via: chat``) and the name check are held by ``tests/integration/test_chat_lesson.py``. The projects
and roles are made up here (global: any project, any role).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from agentzaaheen.core.llm_gateway import ToolCall
from agentzaaheen.core.llm_gateway.chat import LESSON_RULE, LESSON_TOOL, build_messages
from agentzaaheen.core.llm_gateway.tools import tools_prompt
from agentzaaheen.core.policy import AgentControl, Operation, Principal, Role, WorkspaceControl
from agentzaaheen.core.policy import chat_allow as module
from agentzaaheen.core.policy.chat_allow import (
    MAX_SAYS,
    ActFailed,
    AllowVerdict,
    Answer,
    ChatAllowControl,
    Level,
)
from agentzaaheen.core.policy.chat_lesson import (
    LESSON_KEEP,
    TAUGHT,
    ChatLesson,
    cleaned,
    lesson_parts,
    sentence_ok,
)
from agentzaaheen.core.policy.lessons import LessonDesk, RoleChoice, who_label
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.store import Database, WorkspaceRow
from tests.fixtures.principals import MEMBER, OWNER
from tests.unit.test_policy_chat_allow import _Clock, _Db, _Ledger, _Passkeys, _Rows
from tests.unit.test_policy_chat_setup import BLOG, BOARD, NOW, SHOP, SHOP_ADMIN, TENANT, run
from tests.unit.test_registry_roles import pack

SHOP_MEMBER = SHOP_ADMIN.model_copy(update={"workspace_roles": ((SHOP.workspace_id, Role.MEMBER),)})
SAID = "Answer in short, plain sentences."
EMAIL = "task:email_reply"


def _roles(*ids: str) -> list[RoleChoice]:
    found = [RoleChoice(f"role:{i}", i.replace("-", " ").capitalize()) for i in ids]
    return [*found, RoleChoice(EMAIL, "Email replies (chat)")]


@dataclass
class _Doors:
    lib: RoleLibrary
    rows: list[WorkspaceRow] = field(default_factory=lambda: [SHOP, BLOG])
    roles: dict[UUID, list[RoleChoice]] = field(
        default_factory=lambda: {
            SHOP.workspace_id: _roles("customer-support", "order-checker"),
            BLOG.workspace_id: _roles("writer"),
        }
    )
    verdict: str = TAUGHT
    taught: list[tuple[UUID, Role, str, str]] = field(default_factory=list)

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

    async def lesson_roles(self, workspace_id: UUID) -> Sequence[RoleChoice]:
        return self.roles.get(workspace_id, [])

    async def teach_lesson(self, workspace_id: UUID, principal: Principal, applies_to: str, text: str) -> str:
        self.taught.append((workspace_id, principal.role, applies_to, text))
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
    [kind] = ChatLesson(doors, lambda: NOW).kinds()
    return kind


def control(doors: _Doors) -> ChatAllowControl:
    return ChatAllowControl(
        cast(Database, _Db()),
        TENANT,
        BOARD,
        kinds=ChatLesson(doors, lambda: NOW).kinds(),
        passkeys=_Passkeys(),
        clock=_Clock(),
    )


def target(applies_to: str = "role:customer-support", sentence: str = SAID, slug: str = "shop") -> str:
    return f"{slug}/{applies_to}/{sentence}"


async def _ask(allow: ChatAllowControl, who: Principal, where: WorkspaceRow | None, arg: str) -> Any:
    found = await allow.wanted(who, where, [ToolCall(LESSON_TOOL, arg)])
    return found[0] if found else None


# ---- the kind and its lock ------------------------------------------------------------------------------


def test_the_kind_has_the_lessons_cards_lock_no_passkey_and_never_always(doors: _Doors) -> None:
    kind = kind_of(doors)
    assert (kind.kind, kind.tool, kind.level) == (LESSON_KEEP, "keep_lesson", Level.DRAFT)
    assert kind.operations_for(target()) == (Operation.MARK_EMAIL, Operation.READ_EMAIL_DRAFT)
    assert not kind.once_needs_passkey_for(target())
    assert not kind.may_always
    assert not kind.may_always_for(target())
    assert kind.quoted(target()) is None  # the card itself shows the sentence


def test_target_helpers() -> None:
    assert lesson_parts(target()) == ("shop", "role:customer-support", SAID)
    assert lesson_parts(target(sentence="Check a/b first.")) == (
        "shop",
        "role:customer-support",
        "Check a/b first.",
    )
    for wrong in ("shop", "shop/role:x", "shop/role:x/", "/role:x/Hi", "shop/role:X/Hi", "shop/nobody/Hi",
                  "shop/task:other/Hi", "shop/role:-x/Hi"):  # fmt: skip
        assert lesson_parts(wrong) is None
    assert sentence_ok(target())
    assert sentence_ok(target(EMAIL))
    assert not sentence_ok(target(sentence="See https://example.com first"))  # no links
    assert not sentence_ok(target(sentence="Write to jane@example.com"))  # no customer details
    assert not sentence_ok(target(sentence="x" * 301))  # 300 at most
    assert not sentence_ok(target(sentence="a\tb"))  # no control characters
    assert not sentence_ok("shop/nobody/Hi")
    assert cleaned('  "Answer   in short\n sentences."  ') == "Answer in short sentences."
    assert cleaned("“Be brief.”") == "Be brief."


# ---- the closed choices, made for the person and the chat (the walls) -----------------------------------


def test_choices_are_the_roles_of_projects_where_this_person_decides_lessons(doors: _Doors) -> None:
    kind = kind_of(doors)

    async def body() -> list[object]:
        return [
            await kind.offer(OWNER, None),  # the Board's chat: every project of theirs
            await kind.offer(OWNER, "blog"),  # a project's chat: that project only
            await kind.offer(SHOP_ADMIN, None),  # an admin of Shop only: Blog does not exist for them
            await kind.offer(SHOP_ADMIN, "blog"),
            await kind.offer(MEMBER, None),  # a member never decides lessons
            await kind.offer(SHOP_MEMBER, "shop"),
        ]

    shop = ("shop/role:customer-support", "shop/role:order-checker", f"shop/{EMAIL}")
    assert run(body()) == [
        (*shop, "blog/role:writer", f"blog/{EMAIL}"),
        ("blog/role:writer", f"blog/{EMAIL}"),
        shop,
        None,
        None,
        None,
    ]


def test_the_models_words_for_who_are_matched_in_code(doors: _Doors) -> None:
    kind = kind_of(doors)
    board = run(kind.tool_for_chat(lambda: OWNER).offer(None))
    shop = run(kind.tool_for_chat(lambda: OWNER).offer("shop"))
    assert board.choices == ()
    assert shop.choices == ()
    for words in (
        "customer-support",
        "Customer support",
        "the customer support agent",
        "role:customer-support",
    ):
        assert shop.resolve(f"{words} | {SAID}") == (target(), "")
    assert board.resolve(f"Shop/customer support | {SAID}") == (target(), "")
    assert shop.resolve(f"email replies | “{SAID}”") == (target(EMAIL), "")
    assert shop.resolve(f"the chat | {SAID}") == (target(EMAIL), "")
    assert board.resolve(f"blog / writer | {SAID}") == (target("role:writer", slug="blog"), "")
    for wrong in (
        f"customer support | {SAID}",  # the Board's chat: which project? (it must be named)
        f"shop/writer | {SAID}",  # Blog's role is not Shop's
        f"shop/nobody | {SAID}",  # no such role
        "shop/customer support",  # no sentence
        "shop/customer support |   ",
        f"elsewhere/customer support | {SAID}",  # not a project of theirs
    ):
        found, why = board.resolve(wrong)
        assert found is None
        assert "Nothing was asked." in why
    assert shop.resolve(f"blog/writer | {SAID}")[0] is None  # Shop's chat cannot name Blog
    # Two roles a few words could both name: neither is chosen.
    doors.roles[SHOP.workspace_id] = _roles("support", "support-agent")
    both = run(kind.tool_for_chat(lambda: OWNER).offer("shop"))
    assert both.resolve(f"support agent | {SAID}")[0] is None
    assert both.resolve(f"support | {SAID}") == (target("role:support"), "")


def test_a_role_is_named_by_its_packs_own_title(
    doors: _Doors, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = pack(tmp_path, "customer-support")
    card = (folder / "ROLE.md").read_text(encoding="utf-8")
    (folder / "ROLE.md").write_text(card.replace("# Monitoring", "# Care & Support", 1), encoding="utf-8")
    doors.lib = load_roles(tmp_path)
    assert who_label("role:customer-support", doors.lib) == "Care & Support"
    assert who_label("role:order-checker", doors.lib) == "Order checker"  # not in the library: from its id
    assert who_label("role:order-checker", None) == "Order checker"
    assert who_label(EMAIL, doors.lib) == "Email replies (chat)"

    class _Work:
        async def roles(self) -> list[str]:
            return ["customer-support", "order-checker"]

    async def work(_self: LessonDesk, _workspace: UUID) -> _Work:
        return _Work()

    monkeypatch.setattr(LessonDesk, "_work", work)  # the Teach form's own list
    desk = LessonDesk(cast(Any, None), TENANT, clock=lambda: NOW, library=doors.lib)
    assert [r.label for r in run(desk.roles(SHOP.workspace_id))] == [
        "Care & Support", "Order checker", "Email replies (chat)",
    ]  # fmt: skip
    kind = kind_of(doors)
    shop = run(kind.tool_for_chat(lambda: OWNER).offer("shop"))
    for words in ("Care & Support", "the care & support agent", "customer support"):  # the title or the id
        assert shop.resolve(f"{words} | {SAID}") == (target(), "")
    assert run(kind.card("shop", target())).startswith("Keep as a lesson for Care & Support in Shop:")


def test_a_sentence_the_lesson_filter_refuses_is_never_asked(doors: _Doors) -> None:
    tool = run(kind_of(doors).tool_for_chat(lambda: OWNER).offer("shop"))
    found, _ = tool.resolve("customer support | See https://example.com first")
    assert found is not None
    assert not tool.allows(found)
    assert tool.allows(target())
    assert not tool.allows(target("role:writer"))  # not on this person's list here
    assert not tool.allows("shop/role:customer-support")  # who alone is not a target
    assert run(kind_of(doors).tool_for_chat(lambda: MEMBER).offer("shop")) is None  # no tool for a member
    doors.rows = []
    assert run(kind_of(doors).tool_for_chat(lambda: OWNER).offer("shop")) is None


def test_the_prompt_says_when_to_offer_it_only_when_it_is_offered(doors: _Doors) -> None:
    tool = run(kind_of(doors).tool_for_chat(lambda: OWNER).offer("shop"))
    system = build_messages("hi", "Card: x", (tool,))[0]["content"]
    assert LESSON_RULE in system
    assert "keep_lesson" in tools_prompt([tool], "")
    for said in ("one-off fact", "customer's details", "permission", "never changes any tool"):
        assert said in LESSON_RULE
    assert LESSON_RULE not in build_messages("hi", "Card: x", ())[0]["content"]


# ---- asked, answered, and checked again -------------------------------------------------------------------


def test_the_card_names_who_the_project_and_the_sentence_and_allow_once_teaches_it(doors: _Doors) -> None:
    allow = control(doors)
    outcome = run(_ask(allow, SHOP_ADMIN, SHOP, target()))
    assert outcome.ask is not None
    assert outcome.says.startswith(f"Keep as a lesson for Customer support in Shop: “{SAID}”")
    assert "never changes what anyone may do" in outcome.says
    always = run(allow.answer(outcome.ask.ask_id, Answer.ALWAYS, {"id": "x"}, principal=SHOP_ADMIN))
    assert always.verdict is AllowVerdict.NEVER_ALWAYS
    done = run(allow.answer(outcome.ask.ask_id, Answer.ONCE, None, principal=SHOP_ADMIN))
    assert done.verdict is AllowVerdict.ALLOWED_ONCE
    assert done.result == (
        'Kept as a lesson for Customer support in Shop. It is on the project\'s "What your agents learned" '
        "card, where you can switch it off or delete it."
    )
    # The words exactly as shown; the person's role where the project is.
    assert doors.taught == [(SHOP.workspace_id, Role.ADMIN, "role:customer-support", SAID)]
    for entry in _Ledger.drafts:  # the ask's audit entries hash the target, never the words
        assert "plain sentences" not in str(entry.details)


def test_the_longest_sentence_is_shown_whole_on_the_card(doors: _Doors) -> None:
    longest = "Check it first. " * 18 + "Be kind."  # 296 characters
    outcome = run(_ask(control(doors), OWNER, SHOP, target(EMAIL, longest.strip())))
    assert outcome.ask is not None
    assert f"“{longest.strip()}”" in outcome.says
    assert len(outcome.says) <= MAX_SAYS


def test_deny_keeps_nothing(doors: _Doors) -> None:
    allow = control(doors)
    outcome = run(_ask(allow, OWNER, None, target()))
    assert outcome.ask is not None
    denied = run(allow.answer(outcome.ask.ask_id, Answer.DENY, None, principal=OWNER))
    assert denied.verdict is AllowVerdict.DENIED
    assert doors.taught == []


def test_a_member_or_a_project_outside_the_walls_is_never_asked(doors: _Doors) -> None:
    allow = control(doors)
    assert run(_ask(allow, MEMBER, SHOP, target())) is None
    assert run(_ask(allow, SHOP_ADMIN, None, target("role:writer", slug="blog"))) is None  # not their project
    assert run(_ask(allow, OWNER, BLOG, target())) is None  # Blog's chat cannot name Shop's roles
    assert run(_ask(allow, OWNER, SHOP, target(sentence="See www.example.com"))) is None  # the text filter
    assert doors.taught == []


def test_answer_time_checks_the_role_again(doors: _Doors) -> None:
    allow = control(doors)
    lowered = run(_ask(allow, SHOP_ADMIN, SHOP, target()))
    refused = run(allow.answer(lowered.ask.ask_id, Answer.ONCE, None, principal=SHOP_MEMBER))
    assert refused.verdict is AllowVerdict.NOT_ALLOWED
    assert doors.taught == []


def test_the_teach_step_checks_again_and_says_why_it_failed(doors: _Doors) -> None:
    kind = kind_of(doors)

    def failed(who: Principal, chat: str | None, aimed: str) -> str:
        with pytest.raises(ActFailed) as raised:
            run(kind.act(who, chat, aimed, None))
        return raised.value.says

    assert "role" in failed(OWNER, "blog", target())  # not this chat's project
    assert "role" in failed(OWNER, None, "shop/nothing")
    for verdict, says in (
        ("lesson.text_refused", "customer's name"),
        ("lesson.unknown_role", "no longer in the project"),
        ("lesson.not_allowed", "role"),
        ("lesson.something_new", "was not kept"),
    ):
        doors.verdict = verdict
        assert says in failed(OWNER, None, target())
    assert len(doors.taught) == 4  # each reached the Lessons card's Teach, which refused it


def test_a_card_for_a_project_gone_meanwhile_says_only_what_it_would_do(doors: _Doors) -> None:
    kind = kind_of(doors)
    assert run(kind.card(None, target(slug="gone"))) == "Keep a lesson."
    assert run(kind.card(None, "elsewhere/x")) == "Keep a lesson."
