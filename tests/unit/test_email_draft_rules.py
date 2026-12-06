"""``email.draft`` (ADR-045 E4): its declaration, body rules, customer-scoped leak check and target.

Pure code: no database, no model. Every address is ``example.com``; every name is made up.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from agentzaaheen.core.llm_gateway import KnownNames
from agentzaaheen.core.policy import Target
from agentzaaheen.core.policy.email_drafts import (
    EMAIL_DRAFT,
    EMAIL_DRAFT_SPEC,
    EMAIL_DRAFT_TOOLS,
    EMAIL_THREAD,
    LINK_NOT_ALLOWED,
    MAX_DRAFT_CHARS,
    args_problem,
    body_problem,
)
from agentzaaheen.core.runner.leak import (
    IBAN,
    NO_NAME_LIST,
    OTHER_EMAIL,
    SECRET,
    TOO_LONG,
    CustomerScope,
    checked_action,
    reply_leak_check,
)
from agentzaaheen.core.runner.tool_loop import call_target
from agentzaaheen.core.sdk import ActionLevel, DataClass, ToolLevel, ToolSpec, Trust

RECIPIENT = "jane.doe@example.com"
NAMES = KnownNames.of(["Jane Doe", "Omar Haddad", "Priya"], lambda text: text.encode())


def test_the_tool_is_a_draft_that_reaches_nobody_and_names_the_email_it_answers() -> None:
    assert EMAIL_DRAFT_TOOLS == {EMAIL_DRAFT: EMAIL_DRAFT_SPEC}
    assert EMAIL_DRAFT_SPEC.level is ToolLevel.DRAFT
    assert EMAIL_DRAFT_SPEC.target_kind == EMAIL_THREAD
    assert not EMAIL_DRAFT_SPEC.outbound  # after email.read the split-run rule still lets it propose
    assert EMAIL_DRAFT_SPEC.output_data_class is DataClass.CUSTOMER_PII
    assert EMAIL_DRAFT_SPEC.result_trust is Trust.TRUSTED


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ("Thanks, we are on it.\n\tBest wishes", None),
        (42, "email.bad_draft_shape"),
        ("   \n", "email.empty_draft"),
        ("x" * (MAX_DRAFT_CHARS + 1), "email.draft_too_long"),
        ("Hi\x07there", "email.not_plain_text"),
        ("<a href='x'>click</a>", "email.not_plain_text"),
        ("I <3 this", None),
        ("See https://example.com/help", LINK_NOT_ALLOWED),
        ("See www.example.com", LINK_NOT_ALLOWED),
        ("See http://[bad", LINK_NOT_ALLOWED),
    ],
)
def test_the_body_is_short_plain_text_with_no_link(body: object, code: str | None) -> None:
    assert body_problem(body) == code


def test_a_link_passes_only_for_a_host_on_the_allowlist_named_exactly() -> None:
    hosts = ("help.example.com",)
    assert body_problem("See https://help.example.com/a", hosts) is None
    assert body_problem("See https://HELP.example.com/a", ("Help.Example.com",)) is None
    assert body_problem("See https://help.example.com.evil.example/a", hosts) == LINK_NOT_ALLOWED
    assert body_problem("See https://xhelp.example.com/a", hosts) == LINK_NOT_ALLOWED


@pytest.mark.parametrize(
    "body",
    [
        "Pay at pay-here.io/now please",
        "Visit evil.example.com for help",
        "Go to login.example.co.uk today.",
        "Our site: shop.example.ae",
        "See HELP.EXAMPLE.ORG",
    ],
)
def test_a_bare_address_with_no_scheme_is_a_link_too(body: str) -> None:
    assert body_problem(body) == LINK_NOT_ALLOWED


def test_a_bare_address_passes_only_when_its_host_is_on_the_allowlist() -> None:
    assert body_problem("See help.example.com for more", ("help.example.com",)) is None
    assert body_problem("See help.example.com.evil.io", ("help.example.com",)) == LINK_NOT_ALLOWED


@pytest.mark.parametrize(
    "body",
    [
        "Thanks, e.g. the invoice.pdf you sent; i.e. we will check it at 10 a.m.",
        "Reply to jane.doe@example.com any time.",  # an address is the leak check's, not a link
        "Version 1.2.3 is out. Regards,\nThe team",
        "U.S. orders ship today.",
    ],
)
def test_ordinary_text_is_not_mistaken_for_a_link(body: str) -> None:
    assert body_problem(body) is None


def test_the_arguments_are_only_the_body_after_the_email_moved_into_the_target() -> None:
    assert args_problem({"body": "Thanks."}) is None
    assert args_problem({"body": "Thanks.", "cc": "boss@example.com"}) == "email.bad_draft_shape"
    assert args_problem({}) == "email.bad_draft_shape"
    assert args_problem({"body": "https://example.com"}) == LINK_NOT_ALLOWED


# ---- the customer-scoped leak check


def test_the_recipients_own_address_and_name_may_be_in_the_reply() -> None:
    body = f"Hi Jane Doe, we have your address {RECIPIENT} on file."
    assert reply_leak_check([body, RECIPIENT], RECIPIENT, NAMES).passed
    assert reply_leak_check(["Dear Jane, thanks."], RECIPIENT, NAMES).passed


@pytest.mark.parametrize(
    ("body", "hit"),
    [
        ("Also copy omar@example.com please.", OTHER_EMAIL),
        ("Your address xjane.doe@example.com is set.", OTHER_EMAIL),
        ("Call +971 50 123 4567 any time.", "phone"),
        ("Card 4111 1111 1111 1111 was charged.", "card"),
        ("Pay to GB82 WEST 1234 5698 7654 32 today.", IBAN),
        ("Your id is cus_ABCDEFGH1234.", "customer_id"),
        ("Omar Haddad had the same problem.", "known_customer_name"),
        ("Priya said hello.", "known_customer_single_name"),
        ("Use the key sk-ant-api03-" + "a" * 80, SECRET),
    ],
)
def test_anything_about_another_customer_or_a_secret_fails(body: str, hit: str) -> None:
    found = reply_leak_check([body], RECIPIENT, NAMES)
    assert hit in found.hits
    assert not found.passed


def test_the_recipients_first_name_does_not_open_another_customers_full_name() -> None:
    # Recipient jane.doe: "Jane Smith" is not her, so a known "Jane Smith" still fails.
    names = KnownNames.of(["Jane Smith"], lambda text: text.encode())
    assert "known_customer_name" in reply_leak_check(["Jane Smith wrote too."], RECIPIENT, names).hits


def test_no_name_list_or_a_text_too_long_never_passes() -> None:
    assert reply_leak_check(["Thanks."], RECIPIENT, None).hits == (NO_NAME_LIST,)
    assert reply_leak_check(["x" * 2_000_001], RECIPIENT, NAMES).hits == (TOO_LONG,)


def test_an_address_with_no_letters_allows_no_name() -> None:
    assert reply_leak_check(["Omar Haddad"], "1234@example.com", NAMES).hits == ("known_customer_name",)


def _draft(body: str, names: KnownNames | None) -> tuple[bool, tuple[str, ...], tuple[DataClass, ...]]:
    action, found = checked_action(
        tenant_id=uuid4(),
        project_id=uuid4(),
        run_id=uuid4(),
        tool=EMAIL_DRAFT,
        level=ActionLevel.DRAFT,
        payload={"body": body, "to": RECIPIENT, "edited_by": f"user:{uuid4()}"},
        target_kind=EMAIL_THREAD,
        target_ref=str(uuid4()),
        data_classes=[DataClass.CUSTOMER_PII],
        idempotency_key="k",
        names=names,
        tainted=True,
        customer=CustomerScope(RECIPIENT),
    )
    return action.leak_check_passed, found.hits, action.data_classes


def test_a_reply_passes_with_customer_data_in_its_run_but_not_with_anothers() -> None:
    passed, hits, classes = _draft("Hi Jane Doe, your refund is on its way.", NAMES)
    assert (passed, hits) == (True, ())
    assert DataClass.CUSTOMER_PII in classes  # it answers a customer: never to a cloud model
    assert _draft("Omar Haddad asked the same.", NAMES)[:2] == (False, ("known_customer_name",))
    assert _draft("Thanks.", None)[:2] == (False, (NO_NAME_LIST,))


# ---- the target: the email the model names moves out of the arguments


def _spec(level: ToolLevel, kind: str | None) -> ToolSpec:
    return ToolSpec(name="x.tool", level=level, output_data_class=DataClass.INTERNAL, target_kind=kind,
                    description="A tool.")  # fmt: skip


def test_a_draft_names_its_email_by_argument_and_it_never_stays_in_the_arguments() -> None:
    email = str(uuid4())
    target, rest = call_target(EMAIL_DRAFT_SPEC, {"email": email, "body": "Thanks."})
    assert target == Target(kind=EMAIL_THREAD, ref=email)
    assert rest == {"body": "Thanks."}
    assert call_target(EMAIL_DRAFT_SPEC, {"body": "Thanks."}) == (None, {"body": "Thanks."})
    assert call_target(EMAIL_DRAFT_SPEC, {"email": 7, "body": "b"}) == (None, {"body": "b"})
    assert call_target(EMAIL_DRAFT_SPEC, {"email": "x" * 257})[0] is None


def test_other_tools_keep_their_targets_as_before() -> None:
    assert call_target(_spec(ToolLevel.READ, None), {"a": 1}) == (None, {"a": 1})
    acting = _spec(ToolLevel.ACT, "custom_mcp")
    assert call_target(acting, {"a": 1}) == (Target(kind="custom_mcp", ref="x.tool"), {"a": 1})
