"""Customize → Models, slice 6 (ADR-046): owner prices, the OpenAI door, and levels 3 and 4 on a host.

The store, the vault, the probe and the passkey are the stand-ins of ``test_model_host_control``; here
each new rule is reached on purpose: a price is both or neither, above 0 and at most 1,000; the OpenAI
door is always ``https://api.openai.com``, chat only, with a key and a price; a known cloud needs a
price; the passkey signs the price; levels 3 and 4 take a priced host, or a private one customer data
may go to right now; levels 2 and 2b never take a paid host.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st
from pydantic import SecretStr

from agentzaaheen.core.policy import HostDraft, HostSecrets, HostVerdict
from agentzaaheen.core.policy.model_host_control import (
    draft_host,
    draft_prices,
    fingerprint,
    normalized,
    parse_price,
    summary,
)
from agentzaaheen.core.policy.model_routes import PASSED
from tests.fixtures.principals import ADMIN, OWNER
from tests.unit.test_dashboard_model_hosts import run
from tests.unit.test_model_host_control import (
    FAKE_KEY,
    LAN,
    NOW,
    Rig,
    added,
    make,
    signs,
    trusted,
)

OPENAI = HostDraft(
    label="gpt",
    kind="openai_cloud",
    base_url="",
    upstream_model="gpt-model",
    uses=frozenset({"chat"}),
    auth="bearer",
    secrets=HostSecrets(SecretStr(FAKE_KEY)),
    price_in="0.15",
    price_out="0.6",
)
PRICED_LAN = replace(LAN, label="priced-lan", price_in="1", price_out="2")


# ---------------------------------------------------------------- prices


@given(st.decimals(min_value=Decimal("0.0001"), max_value=Decimal(1000), places=4))
def test_any_price_above_0_up_to_1000_with_4_places_is_a_price(value: Decimal) -> None:
    assert parse_price(str(value)) == value


@given(st.decimals(allow_nan=True, allow_infinity=True, places=6))
def test_a_price_is_never_0_negative_huge_or_finer_than_4_places(value: Decimal) -> None:
    found = parse_price(str(value))
    if found is not None:
        assert Decimal(0) < found <= Decimal(1000)
        assert found == found.quantize(Decimal("0.0001"))


def test_prices_that_are_not_prices_are_refused() -> None:
    assert parse_price("free") is None
    assert parse_price("0") is None
    assert parse_price("-1") is None
    assert parse_price("1000.0001") is None
    assert parse_price("0.00001") is None
    assert parse_price("NaN") is None
    assert parse_price(" 2.5 ") == Decimal("2.5")


def test_two_prices_or_none() -> None:
    assert draft_prices(LAN) is None
    assert draft_prices(PRICED_LAN) == (Decimal(1), Decimal(2))
    assert draft_prices(replace(LAN, price_in="1")) is HostVerdict.BAD_PRICE
    assert draft_prices(replace(LAN, price_out="1")) is HostVerdict.BAD_PRICE
    assert draft_prices(replace(LAN, price_in="1", price_out="x")) is HostVerdict.BAD_PRICE
    assert normalized(replace(LAN, price_in="1")) is HostVerdict.BAD_PRICE


def test_a_kept_price_is_written_back_as_its_number() -> None:
    cleaned = normalized(replace(LAN, price_in=" 1.50 ", price_out="2"))
    assert isinstance(cleaned, HostDraft)
    assert (cleaned.price_in, cleaned.price_out) == ("1.50", "2")
    unpriced = normalized(LAN)
    assert isinstance(unpriced, HostDraft)
    assert (unpriced.price_in, unpriced.price_out) == ("", "")


def test_the_passkey_signs_the_price() -> None:
    one, other = normalized(PRICED_LAN), normalized(replace(PRICED_LAN, price_out="3"))
    assert isinstance(one, HostDraft)
    assert isinstance(other, HostDraft)
    assert fingerprint(one) != fingerprint(other)


# ---------------------------------------------------------------- the OpenAI door


def test_the_openai_door_is_its_fixed_address_chat_only_with_a_key_and_a_price() -> None:
    cleaned = normalized(OPENAI)
    assert isinstance(cleaned, HostDraft)
    assert (cleaned.base_url, cleaned.kind) == ("https://api.openai.com", "openai_cloud")
    assert isinstance(normalized(replace(OPENAI, base_url="https://api.openai.com/")), HostDraft)
    assert normalized(replace(OPENAI, base_url="https://gpu.example.com")) is HostVerdict.BAD_ADDRESS
    assert normalized(replace(OPENAI, uses=frozenset({"chat", "embed"}))) is HostVerdict.BAD_USES
    assert normalized(replace(OPENAI, auth="none", secrets=HostSecrets())) is HostVerdict.BAD_AUTH
    assert normalized(replace(OPENAI, price_in="", price_out="")) is HostVerdict.NEEDS_PRICE


def test_a_known_cloud_used_for_chat_needs_a_price() -> None:
    groq = replace(
        LAN,
        label="groq",
        base_url="https://api.groq.com",
        auth="bearer",
        secrets=HostSecrets(SecretStr(FAKE_KEY)),
    )
    assert normalized(groq) is HostVerdict.NEEDS_PRICE
    assert isinstance(normalized(replace(groq, price_in="0.1", price_out="0.2")), HostDraft)
    assert isinstance(normalized(LAN), HostDraft)  # the customer's own machine costs nothing


def test_the_door_draft_is_tested_as_the_openai_door_with_its_price() -> None:
    cleaned = normalized(OPENAI)
    assert isinstance(cleaned, HostDraft)
    host = draft_host(cleaned)
    assert (host.kind, host.trust, host.price_in_usd, host.price_out_usd) == (
        "openai_cloud",
        "cloud",
        Decimal("0.15"),
        Decimal("0.6"),
    )


def test_adding_the_openai_door_keeps_its_price_and_shows_it() -> None:
    r = make()
    assert run(added(r, OPENAI)) is HostVerdict.DONE
    row = r.live("gpt")
    assert (row.kind, row.base_url, row.auth, row.trust) == (
        "openai_cloud",
        "https://api.openai.com",
        "bearer",
        "cloud",
    )
    assert (row.price_in_usd, row.price_out_usd) == (Decimal("0.15"), Decimal("0.6"))
    shown = summary(row, {}, NOW)
    assert (shown.price_in_usd, shown.price_out_usd, shown.known_cloud) == ("0.15", "0.6", True)
    assert summary(r.live("gpt"), {}, NOW).data_allowed is False


def test_a_test_with_one_price_does_not_add_another() -> None:
    r = make()

    async def body() -> HostVerdict:
        await r.control.test(PRICED_LAN, principal=ADMIN)
        return await r.control.add(replace(PRICED_LAN, price_out="9"), None, principal=ADMIN)

    assert run(body()) is HostVerdict.NEEDS_TEST


# ---------------------------------------------------------------- levels 3 and 4, and the chat levels


async def _move(r: Rig, job: str, label: str) -> HostVerdict:
    verdict = await r.control.assign(job, label, None, principal=ADMIN)
    if verdict is not HostVerdict.NEEDS_PASSKEY:
        return verdict
    options = await r.control.assign_options(job, label)
    return await r.control.assign(job, label, signs(options), principal=ADMIN)


def test_levels_3_and_4_take_a_priced_host_or_a_private_one_never_an_unpriced_cloud() -> None:
    r = make()

    async def body() -> list[HostVerdict]:
        await added(r)  # lan-ollama: cloud trust, no price
        await added(r, PRICED_LAN)
        await added(r, OPENAI)
        verdicts = [
            await _move(r, "level3", "lan-ollama"),
            await _move(r, "level3", "priced-lan"),
            await _move(r, "level4", "gpt"),
        ]
        await trusted(r)  # the owner marks lan-ollama private after its fresh test
        verdicts.append(await _move(r, "level4", "lan-ollama"))
        return verdicts

    assert run(body()) == [HostVerdict.NEEDS_PRICE, HostVerdict.DONE, HostVerdict.DONE, HostVerdict.DONE]
    assert r.rows.jobs["level3"] == r.live("priced-lan").host_id
    assert r.rows.jobs["level4"] == r.live("lan-ollama").host_id
    assert ("model_assignment.move", "model_hosts.needs_price") in r.refusals()


def test_a_private_host_whose_test_went_stale_needs_a_price_for_level_3() -> None:
    r = make()

    async def body() -> HostVerdict:
        await added(r)
        await trusted(r)
        r.clock.now += timedelta(days=8)
        return await _move(r, "level3", "lan-ollama")

    assert run(body()) is HostVerdict.NEEDS_PRICE
    assert r.live("lan-ollama").verdict == PASSED


def test_the_chat_levels_take_no_paid_host() -> None:
    r = make()

    async def body() -> list[HostVerdict]:
        await added(r, PRICED_LAN)
        await added(r, OPENAI)
        await added(r)
        return [
            await _move(r, "level2", "priced-lan"),
            await _move(r, "level2b", "gpt"),
            await _move(r, "level2", "lan-ollama"),
        ]

    assert run(body()) == [HostVerdict.PAID_CHAT, HostVerdict.PAID_CHAT, HostVerdict.DONE]


def test_only_the_owner_marks_a_priced_lan_host_private_and_its_price_stays() -> None:
    r = make()

    async def body() -> HostVerdict:
        await added(r, PRICED_LAN)
        return await trusted(r, "priced-lan")

    assert run(body()) is HostVerdict.DONE
    row = r.live("priced-lan")
    assert (row.trust, row.price_in_usd, row.changed_by) == ("private", Decimal(1), OWNER.actor)
