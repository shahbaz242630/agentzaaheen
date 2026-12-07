"""The mailbox shapes and the OAuth scope proof (ADR-045 slice E1, ADR-SEC-016 amendment b)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr, ValidationError

from agentzaaheen.core.sdk.email import (
    BODY_KEPT,
    MAX_BODY_BYTES,
    MAX_REPLY_TO_CHARS,
    MAX_REPLY_TO_ITEMS,
    Attachment,
    MailMessage,
    ScopeVerdict,
    TokenGrant,
    TokenRefused,
    address_items,
    capped_body,
    judge_scopes,
    oauth_code,
    one_line,
    plain_address,
    reply_to_of,
    scope_set,
)

READ = "https://www.googleapis.com/auth/gmail.readonly"
SEND = "https://www.googleapis.com/auth/gmail.send"
AT = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)


def message(**changes: object) -> MailMessage:
    fields: dict[str, object] = {
        "message_id": "m1",
        "thread_id": "t1",
        "received_at": AT,
        "sender": "someone@example.com",
        "subject": "Hello",
        "body": "Words.",
    }
    fields.update(changes)
    return MailMessage.model_validate(fields)


# ---- the scope proof ----------------------------------------------------------------------------


def test_only_the_exact_scopes_pass() -> None:
    asked = frozenset({READ})
    assert judge_scopes(asked, frozenset({READ})) is ScopeVerdict.EXACT
    assert judge_scopes(asked, frozenset({READ, SEND})) is ScopeVerdict.EXTRA
    assert judge_scopes(asked, frozenset()) is ScopeVerdict.MISSING


def test_an_extra_scope_is_worse_than_a_missing_one() -> None:
    assert judge_scopes(frozenset({READ}), frozenset({SEND})) is ScopeVerdict.EXTRA


def test_the_scope_field_is_split_on_spaces() -> None:
    assert scope_set(f"{READ}  {SEND}") == {READ, SEND}
    assert scope_set(None) == frozenset()
    assert scope_set(["not", "text"]) == frozenset()


# ---- token answers ------------------------------------------------------------------------------


def test_a_grant_never_prints_its_tokens() -> None:
    grant = TokenGrant(access_token=SecretStr("fake-access-1"), scopes=frozenset({READ}),
                       refresh_token=SecretStr("fake-refresh-1"))  # fmt: skip
    assert "fake-" not in repr(grant)


def test_a_refusal_keeps_only_a_short_code() -> None:
    assert TokenRefused(400, "invalid_grant").code == "invalid_grant"
    assert TokenRefused(500).code is None
    with pytest.raises(ValueError, match="short lowercase"):
        TokenRefused(400, "Bad Request: the grant was revoked")


def test_a_provider_code_is_kept_only_when_plain() -> None:
    assert oauth_code(" Invalid_Grant ") == "invalid_grant"
    assert oauth_code("a sentence with spaces") is None
    assert oauth_code(7) is None


# ---- cutting an email down ----------------------------------------------------------------------


def test_one_line_drops_control_characters_and_cuts() -> None:
    assert one_line("a\r\nb\tc", 10) == "a b c"
    assert one_line("x" * 20, 5) == "xxxxx"
    # C1 controls and the line separators too: the database refuses them in a header (one odd email must
    # never fail a whole batch and stop a mailbox's reads).
    assert one_line("a\x85b" + chr(0x2028) + "c\x00d", 10) == "a b c d"


def test_an_address_with_a_control_character_is_not_an_address() -> None:
    assert plain_address("a\x00b@example.com") is None
    with pytest.raises(ValidationError):
        message(sender="a\x9fb@example.com")


def test_a_subject_with_a_c1_control_is_refused_by_the_shape_too() -> None:
    with pytest.raises(ValidationError):
        message(subject="hi\x85there")


def test_the_bare_address_is_taken_from_a_from_header() -> None:
    assert plain_address('"Some One" <Some.One@Example.com>') == "some.one@example.com"
    assert plain_address("plain@example.com") == "plain@example.com"
    assert plain_address("not an address") is None
    assert plain_address("a@" + "b" * 400) is None


def test_a_body_is_capped_at_100_kb_of_utf8() -> None:
    assert capped_body("line\r\nnext\x00") == ("line\nnext", False)
    text, cut = capped_body("é" * MAX_BODY_BYTES)
    assert cut
    assert len(text.encode("utf-8")) <= MAX_BODY_BYTES


def test_an_attachment_is_one_plain_line() -> None:
    assert Attachment(name="a.pdf", mime_type="application/pdf", size=3).size == 3
    with pytest.raises(ValidationError):
        Attachment(name="a\nb", mime_type="text/plain", size=1)


def test_a_message_keeps_its_body_thirty_days() -> None:
    assert message().body_expires_at() == AT + BODY_KEPT
    assert timedelta(days=30) == BODY_KEPT


@pytest.mark.parametrize(
    "changes",
    [
        {"sender": "not an address"},
        {"subject": "two\nlines"},
        {"list_id": "bad\x07"},
        {"body": "x" * (MAX_BODY_BYTES + 1)},
        {"message_id": "has space"},
        {"reply_to": "not an address"},
        {"reply_to": "a@b\x07.example"},
        {"reply_to": None, "reply_to_flag": "several"},
        {"reply_to": "a@example.com", "reply_to_flag": "unreadable"},
        {"reply_to_flag": "many"},
    ],
)
def test_a_message_that_breaks_a_rule_is_refused(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        message(**changes)


def test_loop_headers_may_be_missing() -> None:
    assert message(auto_submitted=None, list_id="<list.example.com>").list_id == "<list.example.com>"


def test_a_message_keeps_its_reply_to_and_flag() -> None:
    assert (message().reply_to, message().reply_to_flag) == (None, None)
    several = message(reply_to="a@example.com", reply_to_flag="several")
    assert (several.reply_to, several.reply_to_flag) == ("a@example.com", "several")
    assert message(reply_to=None, reply_to_flag="unreadable").reply_to is None


def test_a_header_lists_its_addresses_split_outside_quotes_and_angles() -> None:
    header = (
        '"Shop, Help" <help@example.com>, other@example.net , '
        + '<odd,one@example.org>, "a \\" quote, x" <q@x.example>'
    )
    assert address_items(header) == [
        '"Shop, Help" <help@example.com>',
        "other@example.net",
        "<odd,one@example.org>",
        '"a \\" quote, x" <q@x.example>',
    ]
    assert address_items(" , ,") == []
    assert address_items("a@example.com" + "x" * (MAX_REPLY_TO_CHARS + 10) + ", b@example.com") == [
        "a@example.com" + "x" * (MAX_REPLY_TO_CHARS - len("a@example.com"))
    ]


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        ([], (None, None)),
        (["", "  "], (None, None)),
        (["Shop <Help@Example.com>"], ("help@example.com", None)),
        (["help@example.com", "HELP@example.com"], ("help@example.com", None)),  # one address, written twice
        (["a@example.com", "b@example.com"], ("a@example.com", "several")),
        (["a@example.com", "no address here"], ("a@example.com", "several")),
        (["a@example.com", None], ("a@example.com", "several")),
        (["no address here"], (None, "unreadable")),
        ([None], (None, "unreadable")),
    ],
)
def test_the_reply_to_is_one_address_and_a_flag(
    items: list[str | None], expected: tuple[str | None, str | None]
) -> None:
    assert reply_to_of(items) == expected


def test_a_reply_to_reads_only_so_many_entries() -> None:
    many = ["first@example.com"] * MAX_REPLY_TO_ITEMS + ["late@example.com"]
    assert reply_to_of(many) == ("first@example.com", None)  # the late one is never read
