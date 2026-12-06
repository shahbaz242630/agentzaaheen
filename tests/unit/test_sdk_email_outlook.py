"""Microsoft's scope proof, directories and Graph-sized ids (ADR-045 slice E2, ADR-SEC-016 amendment b).

The rule under test: Microsoft scopes are compared after dropping only Graph's
resource prefix, letter case and percent-encoding, and the sign-in scopes that
open no mail (``offline_access``, ``openid``, ``profile``, ``email``). Anything
else (another resource, ``.default``, a wider or a narrower Mail scope) keeps
its name and so breaks the exact equality.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from agentzaaheen.core.sdk.email import (
    MailMessage,
    ScopeVerdict,
    compared_scopes,
    graph_scopes,
    judge_grant,
    microsoft_tenant,
    scope_set,
)

ASKED = frozenset(
    {"https://graph.microsoft.com/Mail.Read", "https://graph.microsoft.com/User.Read", "offline_access"}
)
GOOGLE_READ = "https://www.googleapis.com/auth/gmail.readonly"


@pytest.mark.parametrize(
    "said",
    [
        "https://graph.microsoft.com/Mail.Read https://graph.microsoft.com/User.Read",
        "Mail.Read User.Read",
        "mail.read user.read",
        "Mail.Read User.Read profile openid email",
        "Mail.Read User.Read offline_access",
        "https%3A%2F%2Fgraph.microsoft.com%2FMail.Read https%3A%2F%2Fgraph.microsoft.com%2FUser.Read",
        "https%3A%2F%2Fgraph.microsoft.com%2Fmail.read+https%3A%2F%2Fgraph.microsoft.com%2Fuser.read",
        "HTTPS://GRAPH.MICROSOFT.COM/MAIL.READ User.Read",
    ],
)
def test_the_ways_microsoft_writes_the_asked_scopes_all_count_as_exact(said: str) -> None:
    assert judge_grant("microsoft", ASKED, scope_set(said)) is ScopeVerdict.EXACT


@pytest.mark.parametrize(
    "said",
    [
        "Mail.Read User.Read Mail.ReadWrite",
        "Mail.Read User.Read Mail.Send",
        "Mail.Read User.Read Mail.Read.Shared",
        "Mail.Read User.Read Mail.ReadBasic",  # narrower still, but not asked for: an exact set is exact
        "Mail.Read User.Read https://graph.microsoft.com/.default",
        "Mail.Read User.Read https://outlook.office.com/Mail.Read",
        "Mail.Read User.Read 00000003-0000-0000-c000-000000000000/Mail.Read",
        "Mail.Read User.Read https://graph.microsoft.com/",
    ],
)
def test_any_other_scope_is_one_too_many(said: str) -> None:
    assert judge_grant("microsoft", ASKED, scope_set(said)) is ScopeVerdict.EXTRA


@pytest.mark.parametrize("said", ["User.Read", "Mail.Read", "offline_access openid", "", None])
def test_a_missing_read_scope_is_missing(said: str | None) -> None:
    assert judge_grant("microsoft", ASKED, scope_set(said)) is ScopeVerdict.MISSING


def test_the_normalised_names_are_what_is_counted() -> None:
    assert graph_scopes(ASKED) == {"mail.read", "user.read"}
    assert compared_scopes("microsoft", frozenset({"Mail.Send"})) == {"mail.send"}


def test_googles_scopes_are_compared_as_they_are() -> None:
    assert compared_scopes("google", frozenset({GOOGLE_READ})) == {GOOGLE_READ}
    assert judge_grant("google", frozenset({GOOGLE_READ}), frozenset({GOOGLE_READ})) is ScopeVerdict.EXACT
    assert (
        judge_grant("google", frozenset({GOOGLE_READ}), frozenset({GOOGLE_READ.upper()}))
        is ScopeVerdict.EXTRA
    )


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        ("common", "common"),
        ("Organizations", "organizations"),
        (" consumers ", "consumers"),
        ("00000000-1111-4111-8111-111111111111", "00000000-1111-4111-8111-111111111111"),
        ("00000000-AAAA-4111-8111-111111111111", "00000000-aaaa-4111-8111-111111111111"),
        ("contoso.onmicrosoft.com", "contoso.onmicrosoft.com"),
        ("example.com", "example.com"),
    ],
)
def test_a_directory_is_one_of_the_shapes_microsoft_takes(typed: str, kept: str) -> None:
    assert microsoft_tenant(typed) == kept


@pytest.mark.parametrize(
    "typed",
    ["", "common/oauth2", "../common", "evil.example.com/x", "a b.example.com", "localhost", "x" * 300, 7,
     None, "-bad.example.com", "00000000-1111-4111-8111-11111111111"],
)  # fmt: skip
def test_anything_else_is_not_a_directory(typed: object) -> None:
    assert microsoft_tenant(typed) is None


def test_a_graph_sized_id_with_padding_is_kept_and_a_path_like_one_is_not() -> None:
    graph_id = "AAMkAG" + "A1b2-_" * 25 + "AAA="
    when = datetime.now(UTC)
    kept = MailMessage(message_id=graph_id, thread_id="AAQkAG" + "x" * 60 + "=", received_at=when,
                       sender="someone@example.com", subject="Hi", body="")  # fmt: skip
    assert kept.message_id == graph_id
    for bad in ["a/b", "a.b", "a=b", "x" * 257, "a?b"]:
        with pytest.raises(ValidationError):
            MailMessage(message_id=bad, thread_id="t", received_at=datetime.now(UTC),
                        sender="someone@example.com", subject="Hi", body="")  # fmt: skip
