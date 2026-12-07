"""Sending an approved reply, the pure parts (ADR-SEC-002): scopes, subject, signed hash, RFC 5322 reply.

No network and no store. Every address is example.com/example.org, made up here.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy
from uuid import UUID

import pytest
from pydantic import SecretStr

from agentzaaheen.core.sdk.email import (
    MailMessage,
    ScopeVerdict,
    compared_scopes,
    google_scopes,
    judge_grant,
    message_id_header,
)
from agentzaaheen.core.sdk.email_send import (
    GMAIL_SEND,
    SENDER_SCOPES,
    ReplyMail,
    SendAnswer,
    answer_for,
    content_hash,
    gmail_raw,
    id_token_email,
    recipient_hash,
    reply_subject,
    send_purpose,
    unanswered,
)

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
CLIENT = "1234-abcdefgh.apps.example"
ACTION = UUID("11111111-2222-4333-8444-555555555555")


def reply(**kw: object) -> ReplyMail:
    fields: dict[str, object] = {
        "sender": "support@example.com",
        "recipient": "customer@example.org",
        "subject": "Re: Your order",
        "body": "Hello,\nthanks for writing.",
        "thread_ref": "thread-1",
        "message_ref": "message-1",
        "in_reply_to": "<abc.123@mail.example.org>",
    }
    fields.update(kw)
    return ReplyMail(**fields)  # type: ignore[arg-type]  # each field named above


def _part(value: object) -> str:
    raw = json.dumps(value).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def id_token(**claims: object) -> SecretStr:
    base: dict[str, object] = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT,
        "exp": int((NOW + timedelta(hours=1)).timestamp()),
        "email": "Support@Example.com",
        "email_verified": True,
    }
    base.update(claims)
    return SecretStr(f"{_part({'alg': 'RS256'})}.{_part(base)}.signature")


# ---- the sender's scopes ------------------------------------------------------------------------------


def test_a_gmail_sender_holds_exactly_send_and_its_sign_in_scopes_as_google_writes_them() -> None:
    granted = frozenset({GMAIL_SEND, "openid", "https://www.googleapis.com/auth/userinfo.email"})
    assert judge_grant("google", SENDER_SCOPES["google"], granted) is ScopeVerdict.EXACT
    wider = granted | {"https://www.googleapis.com/auth/gmail.readonly"}
    assert judge_grant("google", SENDER_SCOPES["google"], wider) is ScopeVerdict.EXTRA
    assert judge_grant("google", SENDER_SCOPES["google"], frozenset({"openid"})) is ScopeVerdict.MISSING
    assert google_scopes(frozenset({"profile"})) == {"https://www.googleapis.com/auth/userinfo.profile"}
    assert compared_scopes("google", frozenset({"email"})) == {
        "https://www.googleapis.com/auth/userinfo.email"
    }


def test_an_outlook_sender_holds_exactly_mail_send_and_user_read() -> None:
    granted = frozenset({"Mail.Send", "User.Read", "openid", "profile", "email", "offline_access"})
    assert judge_grant("microsoft", SENDER_SCOPES["microsoft"], granted) is ScopeVerdict.EXACT
    assert judge_grant("microsoft", SENDER_SCOPES["microsoft"], granted | {"Mail.Read"}) is ScopeVerdict.EXTRA


def test_a_reader_holding_send_is_wider_than_read_only() -> None:
    read = frozenset({"https://www.googleapis.com/auth/gmail.readonly"})
    assert judge_grant("google", read, read | {GMAIL_SEND}) is ScopeVerdict.EXTRA


# ---- the subject, the hash and what the passkey signs -------------------------------------------------


@pytest.mark.parametrize(
    ("original", "subject"),
    [
        ("Your order", "Re: Your order"),
        ("RE: re:  Your order", "Re: Your order"),
        ("Line\r\nBcc: someone@example.net", "Re: Line Bcc: someone@example.net"),
        ("", "Re:"),
        ("re:", "Re:"),
    ],
)
def test_the_subject_is_re_and_the_original_without_control_characters(original: str, subject: str) -> None:
    assert reply_subject(original) == subject


def test_the_subject_is_at_most_200_characters() -> None:
    assert len(reply_subject("x" * 500)) == 200


def test_the_content_hash_changes_with_any_part_and_the_purpose_names_the_proposal() -> None:
    first = content_hash("a@example.org", "Re: x", "body", "t1")
    assert len(first) == 64
    assert first != content_hash("b@example.org", "Re: x", "body", "t1")
    assert first != content_hash("a@example.org", "Re: x", "body!", "t1")
    assert first != content_hash("a@example.org", "Re: x", "body", "t2")
    assert send_purpose(ACTION, first) == f"step:email:{ACTION}:{first}"
    assert reply().digest == content_hash(
        "customer@example.org", "Re: Your order", "Hello,\nthanks for writing.", "thread-1"
    )
    with pytest.raises(ValueError, match="64"):
        send_purpose(ACTION, "short")


def test_a_recipient_is_counted_by_a_hash_never_its_address() -> None:
    assert recipient_hash("Customer@Example.org ") == recipient_hash("customer@example.org")
    assert "example" not in recipient_hash("customer@example.org")


def test_a_reply_never_prints_an_address_or_its_words() -> None:
    shown = repr(reply())
    assert "example" not in shown
    assert "thanks" not in shown
    assert str(reply()) == shown


# ---- Google's sign-in token -----------------------------------------------------------------------------


def test_the_gmail_senders_address_comes_from_a_verified_fresh_sign_in_token_for_this_client() -> None:
    assert id_token_email(id_token(), CLIENT, NOW) == "support@example.com"
    assert id_token_email(id_token(aud=[CLIENT, "other"]), CLIENT, NOW) == "support@example.com"
    assert id_token_email(id_token(iss="accounts.google.com"), CLIENT, NOW) == "support@example.com"


@pytest.mark.parametrize(
    "claims",
    [
        {"email_verified": False},
        {"email_verified": "true"},
        {"aud": "someone-else"},
        {"iss": "https://evil.example"},
        {"exp": int((NOW - timedelta(seconds=1)).timestamp())},
        {"exp": True},
        {"email": "not an address"},
        {"email": 7},
    ],
)
def test_a_sign_in_token_that_does_not_prove_the_address_gives_none(claims: dict[str, object]) -> None:
    assert id_token_email(id_token(**claims), CLIENT, NOW) is None


@pytest.mark.parametrize("raw", ["", "a.b", "a.%%%.c", f"a.{_part([1, 2])}.c", "x." * 5000 + "y"])
def test_a_broken_sign_in_token_gives_none(raw: str) -> None:
    assert id_token_email(SecretStr(raw), CLIENT, NOW) is None
    assert id_token_email(None, CLIENT, NOW) is None


# ---- the RFC 5322 reply ---------------------------------------------------------------------------------


def test_the_gmail_reply_is_plain_text_threaded_from_the_mailbox_to_the_recipient_only() -> None:
    raw = base64.urlsafe_b64decode(gmail_raw(reply(subject="Re: Café"), NOW))
    parsed = message_from_bytes(raw, policy=policy.default)
    assert parsed["From"] == "support@example.com"
    assert parsed["To"] == "customer@example.org"
    assert parsed["Subject"] == "Re: Café"
    assert parsed["In-Reply-To"] == parsed["References"] == "<abc.123@mail.example.org>"
    assert parsed["Cc"] is None
    assert parsed["Bcc"] is None
    assert parsed.get_content_type() == "text/plain"
    assert not parsed.is_multipart()
    assert parsed.get_content().replace("\r\n", "\n").strip() == "Hello,\nthanks for writing."


@pytest.mark.parametrize(
    "changed",
    [
        {"subject": "Re: x\nBcc: someone@example.net"},  # a header cannot be injected
        {"recipient": "Customer <customer@example.org>"},
        {"sender": "two@example.com, three@example.com"},
        {"in_reply_to": None},
        {"in_reply_to": "<a b@example.org>"},
    ],
)
def test_a_reply_that_cannot_be_one_plain_message_is_refused(changed: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r"\w"):
        gmail_raw(reply(**changed), NOW)


def test_the_reply_is_dated_now_when_no_time_is_given() -> None:
    parsed = message_from_bytes(base64.urlsafe_b64decode(gmail_raw(reply())), policy=policy.default)
    assert parsed["Date"]


# ---- a provider's answer --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "answer"),
    [
        (200, SendAnswer("sent", "yes", "email.sent", "ref-1")),
        (202, SendAnswer("sent", "yes", "email.sent", "ref-1")),
        (401, SendAnswer("failed", "yes", "email.provider_auth")),
        (403, SendAnswer("failed", "yes", "email.provider_auth")),
        (429, SendAnswer("failed", "yes", "email.provider_busy")),
        (400, SendAnswer("failed", "yes", "email.provider_refused")),
        (500, SendAnswer("maybe", "maybe", "email.no_answer")),
        (302, SendAnswer("maybe", "maybe", "email.no_answer")),
    ],
)
def test_a_providers_answer_says_sent_failed_or_maybe(status: int, answer: SendAnswer) -> None:
    assert answer_for(status, "ref-1") == answer


def test_no_answer_is_maybe_if_it_left_and_failed_if_it_never_did() -> None:
    assert unanswered(went_out=True) == SendAnswer("maybe", "maybe", "email.no_answer")
    assert unanswered(went_out=False) == SendAnswer("failed", "no", "email.not_sent")


# ---- an email's own Message-ID --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "kept"),
    [
        (" <abc@mail.example.org> ", "<abc@mail.example.org>"),
        ("<a.b-c_d+e@x.example>", "<a.b-c_d+e@x.example>"),
        ("abc@mail.example.org", None),
        ("<abc@ex ample.org>", None),
        ("<abc@x>\r\nBcc: y@z", None),
        ("<a<b@x>", None),
        ("<" + "a" * 997 + ">", None),
        (None, None),
    ],
)
def test_only_one_plain_message_id_is_kept(value: object, kept: str | None) -> None:
    assert message_id_header(value) == kept


def test_a_stored_email_keeps_its_message_id() -> None:
    email = MailMessage(
        message_id="m1", thread_id="t1", received_at=NOW, sender="customer@example.org", subject="Hi",
        body="Hello", internet_message_id="<abc@mail.example.org>",
    )  # fmt: skip
    assert email.internet_message_id == "<abc@mail.example.org>"
