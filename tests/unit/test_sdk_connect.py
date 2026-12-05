"""The connect proof (F21): a pasted key is accepted only if it can read and is refused a change."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from agentzaaheen.core.sdk import (
    WRITE_UNVERIFIED,
    CardRecipe,
    ConnectorBatch,
    KeyReason,
    KeyVerdict,
    MultiCard,
    ProbeAnswer,
    ProbeKind,
    ProbeResult,
    ProbeVerdict,
    RevenueBatch,
    WriteRefusal,
    card_recipes,
    fill_path,
    judge_key,
    judge_read,
    judge_write,
    judge_writes,
    probe_failed,
    vendor_code,
    write_unverified,
)

FORBIDDEN = WriteRefusal(statuses=frozenset({403}))
PADDLE = WriteRefusal(statuses=frozenset({403}), codes=frozenset({"forbidden"}))
HEALTHCHECKS = WriteRefusal(statuses=frozenset({401}))
READ_OK = judge_read(200)
WRITE_REFUSED = judge_write(403, "permission_denied", FORBIDDEN)


# --- the read probe -------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [200, 204, 299])
def test_a_read_that_answers_passes(status: int) -> None:
    result = judge_read(status)
    assert (result.probe, result.verdict, result.status) == (ProbeKind.READ, ProbeVerdict.PASSED, status)


@pytest.mark.parametrize("status", [None, 301, 401, 403, 404, 429, 500])
def test_a_read_that_does_not_answer_2xx_is_unexpected(status: int | None) -> None:
    assert judge_read(status).verdict is ProbeVerdict.UNEXPECTED


def test_a_read_may_carry_the_keys_end_date() -> None:
    ends = datetime(2027, 3, 1, tzinfo=UTC)
    assert judge_read(200, key_expires_at=ends).key_expires_at == ends


# --- the write probe ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "code", "refusal", "verdict"),
    [
        (403, "permission_denied", FORBIDDEN, ProbeVerdict.REFUSED_AS_EXPECTED),
        (403, None, FORBIDDEN, ProbeVerdict.REFUSED_AS_EXPECTED),
        (403, "forbidden", PADDLE, ProbeVerdict.REFUSED_AS_EXPECTED),
        (401, None, HEALTHCHECKS, ProbeVerdict.REFUSED_AS_EXPECTED),
        # the vendor got past the permission check and complained about the missing field
        (400, "parameter_missing", FORBIDDEN, ProbeVerdict.KEY_CAN_WRITE),
        (422, "invalid_field", PADDLE, ProbeVerdict.KEY_CAN_WRITE),
        (409, None, FORBIDDEN, ProbeVerdict.KEY_CAN_WRITE),
        # it went through: something may have been created
        (200, None, FORBIDDEN, ProbeVerdict.KEY_CAN_WRITE),
        (201, None, FORBIDDEN, ProbeVerdict.KEY_CAN_WRITE),
        # proves nothing
        (404, "not_found", FORBIDDEN, ProbeVerdict.UNEXPECTED),  # route not found before the permission check
        (401, None, FORBIDDEN, ProbeVerdict.UNEXPECTED),  # Stripe's 401 is a bad key, not a refusal
        (403, "authentication_failed", PADDLE, ProbeVerdict.UNEXPECTED),  # not the declared code
        (403, None, PADDLE, ProbeVerdict.UNEXPECTED),
        (429, None, FORBIDDEN, ProbeVerdict.UNEXPECTED),
        (500, None, FORBIDDEN, ProbeVerdict.UNEXPECTED),
        (None, "net.timeout", FORBIDDEN, ProbeVerdict.UNEXPECTED),
    ],
)
def test_the_write_probe_is_judged_against_the_declared_refusal(
    status: int | None, code: str | None, refusal: WriteRefusal, verdict: ProbeVerdict
) -> None:
    result = judge_write(status, code, refusal)
    assert (result.probe, result.verdict, result.status, result.code) == (
        ProbeKind.WRITE,
        verdict,
        status,
        code,
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"statuses": frozenset()},
        {"statuses": frozenset({200})},
        {"statuses": frozenset({400})},
        {"statuses": frozenset({404})},
        {"statuses": frozenset({403, 422})},
        {"statuses": frozenset({403}), "codes": frozenset({"Not Allowed"})},
    ],
)
def test_only_a_permission_refusal_may_count_as_safe(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        WriteRefusal.model_validate(fields)


def test_no_answer_at_all_is_unexpected_with_our_reason_code() -> None:
    result = probe_failed(ProbeKind.WRITE, "net.timeout")
    assert (result.verdict, result.status, result.code) == (ProbeVerdict.UNEXPECTED, None, "net.timeout")
    assert probe_failed(ProbeKind.READ, "Some Words!").code is None


# --- a result cannot lie about its status -------------------------------------------------------


@pytest.mark.parametrize(
    ("probe", "verdict", "status"),
    [
        (ProbeKind.READ, ProbeVerdict.PASSED, 403),
        (ProbeKind.READ, ProbeVerdict.PASSED, None),
        (ProbeKind.WRITE, ProbeVerdict.PASSED, 200),
        (ProbeKind.WRITE, ProbeVerdict.REFUSED_AS_EXPECTED, 200),  # a 2xx can never be "refused"
        (ProbeKind.WRITE, ProbeVerdict.REFUSED_AS_EXPECTED, 404),
        (ProbeKind.READ, ProbeVerdict.REFUSED_AS_EXPECTED, 403),
        (ProbeKind.WRITE, ProbeVerdict.KEY_CAN_WRITE, 403),
        (ProbeKind.READ, ProbeVerdict.KEY_CAN_WRITE, 200),
    ],
)
def test_a_verdict_that_does_not_fit_its_status_cannot_be_built(
    probe: ProbeKind, verdict: ProbeVerdict, status: int | None
) -> None:
    with pytest.raises(ValidationError):
        ProbeResult(probe=probe, verdict=verdict, status=status)


@pytest.mark.parametrize("code", ["Your key sk_live_abc cannot do that", "x" * 65, "has space", ""])
def test_a_result_keeps_codes_never_the_vendors_words(code: str) -> None:
    with pytest.raises(ValidationError):
        ProbeResult(probe=ProbeKind.READ, verdict=ProbeVerdict.UNEXPECTED, status=500, code=code)


def test_a_result_holds_only_the_verdict_status_code_and_end_date() -> None:
    assert set(ProbeResult.model_fields) == {"probe", "verdict", "status", "code", "key_expires_at"}


# --- the verdict on the key -----------------------------------------------------------------------


def test_a_key_that_reads_and_is_refused_a_change_is_accepted() -> None:
    verdict = judge_key(READ_OK, WRITE_REFUSED)
    assert (verdict.accepted, verdict.reason, verdict.alarm) == (True, KeyReason.ACCEPTED, False)
    assert "read-only" in verdict.says


def test_a_write_that_went_through_rings_the_alarm() -> None:
    verdict = judge_key(READ_OK, judge_write(201, None, FORBIDDEN))
    assert (verdict.accepted, verdict.reason, verdict.alarm) == (False, KeyReason.WRITE_WENT_THROUGH, True)
    assert "not stored" in verdict.says


def test_the_alarm_rings_even_when_the_read_failed() -> None:
    verdict = judge_key(judge_read(500), judge_write(200, None, FORBIDDEN))
    assert (verdict.reason, verdict.alarm) == (KeyReason.WRITE_WENT_THROUGH, True)


def test_a_missing_field_complaint_means_the_key_can_write() -> None:
    verdict = judge_key(READ_OK, judge_write(400, "parameter_missing", FORBIDDEN))
    assert (verdict.accepted, verdict.reason, verdict.alarm) == (False, KeyReason.KEY_CAN_WRITE, False)
    assert "allowed to change things" in verdict.says


def test_a_404_before_the_permission_check_proves_nothing() -> None:
    verdict = judge_key(READ_OK, judge_write(404, "not_found", FORBIDDEN))
    assert (verdict.accepted, verdict.reason) == (False, KeyReason.WRITE_UNEXPECTED)
    assert "http 404, not_found" in verdict.says


def test_a_write_that_got_no_answer_proves_nothing() -> None:
    verdict = judge_key(READ_OK, probe_failed(ProbeKind.WRITE, "net.timeout"))
    assert verdict.reason is KeyReason.WRITE_UNEXPECTED
    assert "http no answer, net.timeout" in verdict.says


@pytest.mark.parametrize(("status", "reason"), [(401, KeyReason.READ_REFUSED), (403, KeyReason.READ_REFUSED)])
def test_a_key_the_service_will_not_let_read_is_refused(status: int, reason: KeyReason) -> None:
    verdict = judge_key(judge_read(status), WRITE_REFUSED)
    assert (verdict.accepted, verdict.reason) == (False, reason)
    assert f"http {status}" in verdict.says


def test_a_read_that_failed_otherwise_is_refused_too() -> None:
    verdict = judge_key(judge_read(503), WRITE_REFUSED)
    assert (verdict.accepted, verdict.reason) == (False, KeyReason.READ_FAILED)
    assert "http 503, no code" in verdict.says


def test_a_key_that_can_write_is_named_before_a_failed_read() -> None:
    verdict = judge_key(judge_read(403), judge_write(422, None, FORBIDDEN))
    assert verdict.reason is KeyReason.KEY_CAN_WRITE


def test_the_probes_must_come_in_order() -> None:
    with pytest.raises(ValueError, match="read probe"):
        judge_key(WRITE_REFUSED, READ_OK)


def test_only_one_combination_of_verdicts_is_accepted() -> None:
    reads = [judge_read(200), judge_read(403), judge_read(500), probe_failed(ProbeKind.READ, "net.timeout")]
    writes = [
        judge_write(403, None, FORBIDDEN),
        judge_write(400, None, FORBIDDEN),
        judge_write(200, None, FORBIDDEN),
        judge_write(404, None, FORBIDDEN),
        probe_failed(ProbeKind.WRITE, "net.timeout"),
    ]
    accepted = [(r.status, w.status) for r in reads for w in writes if judge_key(r, w).accepted]
    assert accepted == [(200, 403)]


def test_a_verdict_cannot_claim_acceptance_without_proof() -> None:
    verdict = judge_key(READ_OK, judge_write(400, None, FORBIDDEN))
    with pytest.raises(ValidationError):
        type(verdict).model_validate({**verdict.model_dump(), "accepted": True, "reason": KeyReason.ACCEPTED})


def test_a_verdict_never_carries_a_key() -> None:
    verdict = judge_key(READ_OK, WRITE_REFUSED)
    assert "sk_" not in verdict.model_dump_json()
    assert set(type(verdict).model_fields) == {"accepted", "reason", "alarm", "says", "read", "write"}


# --- picking a code out of the vendor's answer --------------------------------------------------


@pytest.mark.parametrize(
    ("body", "path", "code"),
    [
        (
            {"error": {"code": "parameter_missing", "message": "Missing name"}},
            ("error", "code"),
            "parameter_missing",
        ),
        ({"error": {"code": "FORBIDDEN"}}, ("error", "code"), "forbidden"),
        ({"error": {"code": "You may not do that, sk_live_123"}}, ("error", "code"), None),
        ({"error": {"code": 403}}, ("error", "code"), None),
        ({"error": "forbidden"}, ("error", "code"), None),
        ({}, ("error", "code"), None),
        ({"code": "forbidden"}, (), None),
    ],
)
def test_only_a_plain_code_is_taken_from_the_answer(
    body: dict[str, object], path: tuple[str, ...], code: str | None
) -> None:
    assert vendor_code(body, *path) == code


def test_an_answer_hides_its_body_and_headers_and_finds_a_header_in_any_case() -> None:
    answer = ProbeAnswer(403, {"error": {"message": "secret words"}}, {"x-expires": "2027-01-01"})
    assert "secret words" not in repr(answer)
    assert answer.header("X-Expires") == "2027-01-01"
    assert answer.header("missing") is None


# --- a vendor that allows no write probe (Paddle checks content before permissions) ---------------


def test_an_unverified_write_was_never_sent() -> None:
    result = write_unverified()
    assert (result.probe, result.verdict, result.status, result.code) == (
        ProbeKind.WRITE,
        ProbeVerdict.UNVERIFIED,
        None,
        WRITE_UNVERIFIED,
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"probe": ProbeKind.READ, "code": WRITE_UNVERIFIED},  # only a write can be unverified
        {"probe": ProbeKind.WRITE, "status": 403, "code": WRITE_UNVERIFIED},  # something was sent
        {"probe": ProbeKind.WRITE, "code": "forbidden"},
    ],
)
def test_an_unverified_result_that_does_not_fit_cannot_be_built(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ProbeResult(verdict=ProbeVerdict.UNVERIFIED, **fields)


def test_an_unverified_write_is_accepted_only_with_a_passed_read_and_the_owners_word() -> None:
    attested = judge_key(READ_OK, write_unverified(), attested=True)
    assert (attested.accepted, attested.reason, attested.alarm) == (
        True,
        KeyReason.ACCEPTED_WRITE_UNVERIFIED,
        False,
    )
    assert attested.write_unverified
    assert "not verified" in attested.says
    bare = judge_key(READ_OK, write_unverified())
    assert (bare.accepted, bare.reason, bare.write_unverified) == (False, KeyReason.NOT_ATTESTED, False)


@pytest.mark.parametrize(("status", "reason"), [(401, KeyReason.READ_REFUSED), (503, KeyReason.READ_FAILED)])
def test_the_owners_word_never_rescues_a_read_that_failed(status: int, reason: KeyReason) -> None:
    verdict = judge_key(judge_read(status), write_unverified(), attested=True)
    assert (verdict.accepted, verdict.reason) == (False, reason)


def test_attesting_changes_nothing_for_a_vendor_whose_write_was_tested() -> None:
    assert judge_key(READ_OK, WRITE_REFUSED, attested=True).reason is KeyReason.ACCEPTED
    can_write = judge_key(READ_OK, judge_write(400, None, FORBIDDEN), attested=True)
    assert (can_write.accepted, can_write.reason) == (False, KeyReason.KEY_CAN_WRITE)


def test_a_verdict_cannot_call_an_unverified_write_proven() -> None:
    with pytest.raises(ValidationError):
        KeyVerdict(
            accepted=True,
            reason=KeyReason.ACCEPTED,
            alarm=False,
            says="ok",
            read=READ_OK,
            write=write_unverified(),
        )


# --- settings in a probe's path ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("template", "settings", "path"),
    [
        ("/repos/{repo}/git/blobs", {"repo": "acme-labs/widget"}, "/repos/acme-labs/widget/git/blobs"),
        ("/v1/projects/{ref}", {"ref": "abcdefghijklmnopqrst"}, "/v1/projects/abcdefghijklmnopqrst"),
        ("/v1/items/{name}", {"name": "a b?c"}, "/v1/items/a%20b%3Fc"),  # each part URL-encoded
        ("/v1/items", {}, "/v1/items"),
    ],
)
def test_a_setting_is_placed_in_the_path_safely(template: str, settings: dict[str, str], path: str) -> None:
    assert fill_path(template, settings) == path


@pytest.mark.parametrize(
    "settings",
    [
        {},  # missing
        {"repo": ("a", "b")},  # a list
        {"repo": "a/b/c"},  # more than owner/name
        {"repo": "../admin"},
        {"repo": "acme/.."},
        {"repo": "/widget"},
        {"repo": ""},
    ],
)
def test_a_setting_that_could_climb_out_of_its_place_is_refused(settings: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="setting 'repo'"):
        fill_path("/repos/{repo}/git/blobs", settings)  # type: ignore[arg-type]


# --- several write probes, and probes plus the owner's word ----------------------------------------------


class _ByPath:
    def __init__(self, answers: dict[str, ProbeAnswer]) -> None:
        self.answers = answers
        self.sent: list[tuple[str, str, object]] = []

    async def probe(self, method: str, path: str, *, params: object, body: object) -> ProbeAnswer:
        self.sent.append((method, path, body))
        return self.answers.get(path, ProbeAnswer(403))


def test_judge_writes_tries_each_route_in_turn_and_stops_at_the_first_not_refused() -> None:
    every = _ByPath({})
    result = asyncio.run(judge_writes(every, ["/a", "/b", "/c"], FORBIDDEN))
    assert (result.verdict, result.status) == (ProbeVerdict.REFUSED_AS_EXPECTED, 403)
    assert every.sent == [("POST", "/a", {}), ("POST", "/b", {}), ("POST", "/c", {})]
    one = _ByPath({"/b": ProbeAnswer(400, {"error": {"code": "parameter_missing"}})})
    result = asyncio.run(judge_writes(one, ["/a", "/b", "/c"], FORBIDDEN, code_at=("error", "code")))
    assert (result.verdict, result.status, result.code) == (
        ProbeVerdict.KEY_CAN_WRITE,
        400,
        "parameter_missing",
    )
    assert [path for _, path, _ in one.sent] == ["/a", "/b"]


def test_probes_plus_the_owners_word_needs_both() -> None:
    proven = judge_key(READ_OK, WRITE_REFUSED, attested=True, attest_rest=True)
    assert (proven.accepted, proven.reason, proven.alarm) == (
        True,
        KeyReason.ACCEPTED_PROVEN_AND_ATTESTED,
        False,
    )
    assert not proven.write_unverified
    bare = judge_key(READ_OK, WRITE_REFUSED, attest_rest=True)
    assert (bare.accepted, bare.reason) == (False, KeyReason.NOT_ATTESTED)
    can_write = judge_key(READ_OK, judge_write(422, None, FORBIDDEN), attested=True, attest_rest=True)
    assert (can_write.accepted, can_write.reason) == (False, KeyReason.KEY_CAN_WRITE)
    with pytest.raises(ValidationError):  # a verdict cannot claim it without the probes' proof
        KeyVerdict(
            accepted=True,
            reason=KeyReason.ACCEPTED_PROVEN_AND_ATTESTED,
            alarm=False,
            says="x",
            read=READ_OK,
            write=write_unverified(),
        )


# --- which cards a read fills ----------------------------------------------------------------------

MAIN = CardRecipe(card_id="revenue", title="Revenue", source_label="Shop (live)")
CLIENTS = CardRecipe(card_id="clients", title="Clients", source_label="Shop (live)", kind="clients")
BATCH = RevenueBatch(source="shop", fetched_at=datetime(2026, 12, 5, 12, 0, tzinfo=UTC))


class OneCard:
    """Only ``card``: every connector before cards could be several (and Stripe's, Supabase's...)."""

    source = "shop"

    async def read_probe(self, http: object, settings: object) -> ProbeResult:  # pragma: no cover
        raise NotImplementedError

    async def write_probe(self, http: object, settings: object) -> ProbeResult:  # pragma: no cover
        raise NotImplementedError

    async def reader(
        self, http: object, settings: object, now: datetime
    ) -> ConnectorBatch:  # pragma: no cover
        raise NotImplementedError

    def card(self, batch: ConnectorBatch) -> CardRecipe:
        return MAIN


class SeveralCards(OneCard):
    def __init__(self, recipes: Sequence[CardRecipe]) -> None:
        self.recipes = recipes

    def cards(self, batch: ConnectorBatch) -> Sequence[CardRecipe]:
        return self.recipes


def test_a_recipe_builds_its_main_card_unless_it_says_clients() -> None:
    assert MAIN.kind == "main"
    assert CLIENTS.kind == "clients"
    with pytest.raises(ValidationError):
        CardRecipe(card_id="x", title="X", source_label="X", kind="who")


def test_a_connector_with_one_card_still_fills_just_that_card() -> None:
    assert not isinstance(OneCard(), MultiCard)
    assert card_recipes(OneCard(), BATCH) == (MAIN,)


def test_a_connector_with_several_cards_fills_each_in_its_order() -> None:
    several = SeveralCards([MAIN, CLIENTS])
    assert isinstance(several, MultiCard)
    assert card_recipes(several, BATCH) == (MAIN, CLIENTS)


@pytest.mark.parametrize("recipes", [[], [MAIN, MAIN]])
def test_no_card_or_the_same_card_twice_is_refused(recipes: list[CardRecipe]) -> None:
    with pytest.raises(ValueError, match="each card once"):
        card_recipes(SeveralCards(recipes), BATCH)
