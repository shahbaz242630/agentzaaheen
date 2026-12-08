"""Passkey checks (ADR-SEC-007), with a software authenticator making real signatures."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from agentzaaheen.core.auth import (
    ADD,
    CHALLENGE_TTL,
    FIRST_RUN,
    SIGN_IN,
    Challenges,
    KnownPasskey,
    NewPasskey,
    PasskeyError,
    PasskeyUser,
    Site,
    approve_options,
    challenge_of,
    credential_id_of,
    credential_ref,
    enrol_options,
    verify_approval,
    verify_enrol,
)
from agentzaaheen.core.auth.passkeys import MAX_MANY_CHALLENGES, USER_ID
from tests.fixtures.soft_authenticator import SoftAuthenticator, b64url

NOW = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
SITE = Site(origin="http://localhost:8765")
PURPOSE = "approve:6f1c7a52-3b9e-4d0a-9a43-1f6f1d2b8c11"


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


def enrolled(device: SoftAuthenticator) -> KnownPasskey:
    challenge = b"c" * 32
    made: NewPasskey = verify_enrol(SITE, challenge, device.register(enrol_options(SITE, challenge, [])))
    return KnownPasskey(made.credential_id, made.public_key, made.sign_count)


def test_set_up_asks_this_laptop_for_a_verified_discoverable_passkey() -> None:
    options = enrol_options(SITE, b"c" * 32, [b"x" * 16])
    assert options["rp"] == {"name": "Agent Zaaheen", "id": "localhost"}
    selection = options["authenticatorSelection"]
    # Discoverable: the device keeps it with its person's id, so sign-in needs no list of passkeys.
    assert selection == {"authenticatorAttachment": "platform", "residentKey": "required",
                         "requireResidentKey": True, "userVerification": "required"}  # fmt: skip
    assert len(options["excludeCredentials"]) == 1  # type: ignore[arg-type]
    assert options["user"]["id"] == b64url(USER_ID)  # type: ignore[index]  # no person given: the old id


def test_a_new_passkey_carries_its_persons_uuid_and_name() -> None:
    person = UUID("0f0f0f0f-0000-4000-8000-00000000000a")
    options = enrol_options(SITE, b"c" * 32, [], PasskeyUser.of(person, "Test Person"))
    assert options["user"] == {
        "id": b64url(person.bytes), "name": "Test Person", "displayName": "Test Person"
    }  # fmt: skip


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"rawId": b64url(b"k" * 32), "id": "ignored"}, b"k" * 32),
        ({"id": b64url(b"j" * 16)}, b"j" * 16),
        ({"rawId": 7}, None),  # not text
        ({}, None),
        ({"rawId": "not base64url!"}, None),
        ({"rawId": "a"}, None),  # one character cannot be decoded
        ({"rawId": ""}, None),
        ({"rawId": b64url(b"x" * 1024)}, None),  # longer than the database keeps
    ],
)
def test_the_credential_id_a_signed_answer_names(answer: dict[str, object], expected: bytes | None) -> None:
    assert credential_id_of(answer) == expected


def test_a_passkey_is_named_on_the_page_by_its_credential_id() -> None:
    assert credential_ref(b"k" * 32) == b64url(b"k" * 32)
    assert credential_id_of({"rawId": credential_ref(b"k" * 32)}) == b"k" * 32


def test_another_passkey_for_a_person_has_its_own_challenge_purpose() -> None:
    challenges = Challenges(Clock())
    purpose = f"{ADD}:0f0f0f0f-0000-4000-8000-00000000000a"
    challenges.issue(purpose)
    assert len(challenges.take(purpose)) == 32
    with pytest.raises(ValueError, match="purpose"):
        challenges.issue(f"{ADD}:not-a-uuid!")


def test_a_new_passkey_keeps_only_public_data() -> None:
    device = SoftAuthenticator()
    known = enrolled(device)
    assert known.credential_id == device.credential_id
    assert known.sign_count == 0
    assert len(known.public_key) > 32


@pytest.mark.parametrize(
    "answer",
    [
        lambda d, o: d.register(o, origin="http://evil.example"),
        lambda d, o: d.register(o, verified=False),  # a touch without PIN or fingerprint is not enough
        lambda d, o: d.register({**o, "challenge": "b3RoZXI"}),
    ],
)
def test_set_up_refuses_another_origin_no_verification_or_another_challenge(answer: object) -> None:
    device = SoftAuthenticator()
    options = enrol_options(SITE, b"c" * 32, [])
    with pytest.raises(PasskeyError) as caught:
        verify_enrol(SITE, b"c" * 32, answer(device, options))  # type: ignore[operator]
    assert caught.value.code == "passkey.not_verified"


def test_an_approval_signed_by_the_stored_passkey_holds_and_moves_the_counter() -> None:
    device = SoftAuthenticator()
    known = enrolled(device)
    options = approve_options(SITE, b"a" * 32, [known])
    assert options["userVerification"] == "required"
    used, count = verify_approval(SITE, b"a" * 32, device.sign(options), [known])
    assert (used, count) == (known, 1)


@pytest.mark.parametrize(
    ("knob", "value"),
    [
        ("origin", "http://127.0.0.1:8765"),
        ("rp_id", "example.com"),
        ("verified", False),
        ("challenge", "b3RoZXI"),  # signed for another challenge (another request)
        ("tamper", True),
    ],
)
def test_an_approval_is_refused_when_anything_is_off(knob: str, value: object) -> None:
    device = SoftAuthenticator()
    known = enrolled(device)
    options = approve_options(SITE, b"a" * 32, [known])
    with pytest.raises(PasskeyError) as caught:
        verify_approval(SITE, b"a" * 32, device.sign(options, **{knob: value}), [known])  # type: ignore[arg-type]
    assert caught.value.code == "passkey.not_verified"


def test_a_counter_going_backwards_is_refused() -> None:
    device = SoftAuthenticator()
    known = enrolled(device)
    ahead = KnownPasskey(known.credential_id, known.public_key, 50)
    with pytest.raises(PasskeyError):
        verify_approval(SITE, b"a" * 32, device.sign(approve_options(SITE, b"a" * 32, [ahead])), [ahead])


def test_a_passkey_we_do_not_know_is_refused() -> None:
    known = enrolled(SoftAuthenticator())
    stranger = SoftAuthenticator()
    with pytest.raises(PasskeyError) as caught:
        verify_approval(SITE, b"a" * 32, stranger.sign({"challenge": "YQ"}), [known])
    assert caught.value.code == "passkey.unknown"


def test_an_oversized_answer_is_refused_before_any_check() -> None:
    with pytest.raises(PasskeyError) as caught:
        verify_enrol(SITE, b"c" * 32, {"padding": "x" * 20_000})
    assert caught.value.code == "passkey.answer_too_big"


def test_a_challenge_is_used_once_for_one_purpose_and_lapses() -> None:
    clock = Clock()
    challenges = Challenges(clock)
    first = challenges.issue(PURPOSE)
    assert len(first) == 32
    assert challenges.take(PURPOSE) == first
    with pytest.raises(PasskeyError) as again:
        challenges.take(PURPOSE)
    assert again.value.code == "passkey.no_challenge"
    with pytest.raises(PasskeyError):
        challenges.take("enrol")  # never issued
    challenges.issue(PURPOSE)
    clock.now = NOW + CHALLENGE_TTL + timedelta(seconds=1)
    with pytest.raises(PasskeyError) as late:
        challenges.take(PURPOSE)
    assert late.value.code == "passkey.challenge_expired"


def test_a_new_challenge_replaces_the_old_one_and_odd_purposes_are_refused() -> None:
    challenges = Challenges(Clock())
    old = challenges.issue("enrol")
    new = challenges.issue("enrol")
    assert old != new
    assert challenges.take("enrol") == new
    for odd in ("approve:anything", "approve:", "delete", ""):
        with pytest.raises(ValueError, match="purpose"):
            challenges.issue(odd)


def test_a_sign_in_challenge_is_its_own_purpose() -> None:
    """ADR-SEC-010: a sign-in signature fits no approval, and an approval's fits no sign-in."""
    challenges = Challenges(Clock())
    sign_in = challenges.issue(SIGN_IN)
    approval = challenges.issue(PURPOSE)
    assert sign_in != approval
    assert challenges.take(SIGN_IN) == sign_in
    with pytest.raises(PasskeyError):
        challenges.take(SIGN_IN)
    for odd in ("signin:x", "sign-in", "SIGNIN"):
        with pytest.raises(ValueError, match="purpose"):
            challenges.issue(odd)


def test_a_first_run_challenge_is_not_a_code_set_up_one() -> None:
    """ADR-SEC-015: the no-code first passkey has its own purpose, so it cannot answer a set-up with code."""
    challenges = Challenges(Clock())
    first = challenges.issue(FIRST_RUN)
    with pytest.raises(PasskeyError):
        challenges.take("enrol")  # none issued for set-up with the code
    assert challenges.take(FIRST_RUN) == first
    for odd in ("enrol:second", "enrol:", "first"):
        with pytest.raises(ValueError, match="purpose"):
            challenges.issue(odd)


def test_open_challenges_are_capped() -> None:
    challenges = Challenges(Clock())
    ids = [f"approve:00000000-0000-0000-0000-{n:012d}" for n in range(40)]
    for purpose in ids:
        challenges.issue(purpose)
    with pytest.raises(PasskeyError):
        challenges.take(ids[0])  # the oldest were dropped
    assert len(challenges.take(ids[-1])) == 32


def test_the_site_origin_must_be_a_plain_web_address() -> None:
    with pytest.raises(ValueError, match="should match pattern"):
        Site(origin="javascript:alert(1)")
    assert Site(origin="http://localhost:9000").rp_id == "localhost"


def test_sign_in_challenges_stay_open_side_by_side_and_each_is_used_once() -> None:
    # Asking for sign-in options in a loop never replaces the challenge someone is signing (ADR-042 §8).
    clock = Clock()
    challenges = Challenges(clock)
    mine = challenges.issue_many(SIGN_IN)
    for _ in range(50):
        challenges.issue_many(SIGN_IN)
    assert challenges.take_many(SIGN_IN, mine) == mine
    with pytest.raises(PasskeyError, match=r"passkey.no_challenge"):
        challenges.take_many(SIGN_IN, mine)  # used once
    with pytest.raises(PasskeyError, match=r"passkey.no_challenge"):
        challenges.take_many(SIGN_IN, b"x" * 32)  # one never issued
    with pytest.raises(PasskeyError, match=r"passkey.no_challenge"):
        challenges.take_many(SIGN_IN, None)
    late = challenges.issue_many(SIGN_IN)
    clock.now += CHALLENGE_TTL + timedelta(seconds=1)
    with pytest.raises(PasskeyError, match=r"passkey.challenge_expired"):
        challenges.take_many(SIGN_IN, late)


def test_at_most_a_bounded_number_of_sign_in_challenges_are_kept() -> None:
    challenges = Challenges(Clock())
    first = challenges.issue_many(SIGN_IN)
    for _ in range(MAX_MANY_CHALLENGES):
        challenges.issue_many(SIGN_IN)
    with pytest.raises(PasskeyError, match=r"passkey.no_challenge"):
        challenges.take_many(SIGN_IN, first)  # the oldest made room


def test_the_challenge_an_answer_signed_is_read_from_its_client_data() -> None:
    challenge = b"s" * 32
    answer = SoftAuthenticator().sign(approve_options(SITE, challenge, []))
    assert challenge_of(answer) == challenge
    assert challenge_of({}) is None
    assert challenge_of({"response": {"clientDataJSON": "!!"}}) is None
    assert challenge_of({"response": {"clientDataJSON": b64url(b"not json")}}) is None
    assert challenge_of({"response": {"clientDataJSON": b64url(b'{"challenge": 5}')}}) is None


def test_a_sign_in_answer_holds_only_for_the_challenge_it_signed() -> None:
    challenges = Challenges(Clock())
    device = SoftAuthenticator()
    known = enrolled(device)
    one, two = challenges.issue_many(SIGN_IN), challenges.issue_many(SIGN_IN)
    answer = device.sign(approve_options(SITE, two, []))
    taken = challenges.take_many(SIGN_IN, challenge_of(answer))
    assert taken == two
    assert verify_approval(SITE, taken, answer, [known])[0] == known
    assert challenges.take_many(SIGN_IN, one) == one  # the other stays open until used
