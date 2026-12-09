"""What a cloud model host costs, and the OpenAI door's fixed address, on a real database (migration 0055).

ADR-046 slice 6: a host may carry the owner's price per million tokens (both or neither, above 0 and at
most 1,000); the OpenAI door is always ``https://api.openai.com``, with a key and a price; the Anthropic
door is always ``https://api.anthropic.com`` with a key. A price is read back exactly as written and is
kept on the row; the app may not change it later.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.store import ModelHostRows
from tests.integration.conftest import ScratchDb
from tests.integration.test_model_hosts import GOOD, NOW, TENANT, _raw, _tenants, within

__all__ = ["_tenants"]  # the tenants fixture (autouse), shared by name

_INSERT = (
    "INSERT INTO agentzaaheen.model_hosts (tenant_id, host_id, label, kind, base_url, upstream_model,"
    " for_chat, for_embed, for_search, trust, auth, key_ref, access_ref, verdict, tested_at, changed_by,"
    " changed_at, created_at, price_in_usd, price_out_usd) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10,"
    " $11, $12, $13, $14, $15, $16, $17, $17, $18, $19)"
)
DOOR: dict[str, object] = {
    **GOOD,
    "label": "gpt",
    "kind": "openai_cloud",
    "base_url": "https://api.openai.com",
    "upstream_model": "gpt-model",
    "auth": "bearer",
    "key_ref": "model-x/api_key",
}


def _add(test_db: ScratchDb, values: dict[str, object], price_in: object, price_out: object) -> UUID:
    host_id = uuid4()
    _raw(test_db, _INSERT, TENANT, host_id, *(values[k] for k in GOOD), NOW, price_in, price_out)
    return host_id


def test_a_price_is_kept_and_read_back_exactly(test_db: ScratchDb) -> None:
    _add(test_db, GOOD, Decimal("0.15"), Decimal("0.6"))
    _add(test_db, {**GOOD, "label": "free-lan"}, None, None)
    _add(test_db, DOOR, Decimal("2.5"), Decimal(10))
    rows = {row.label: row for row in within(test_db, lambda db: ModelHostRows(db.scoped(TENANT)).hosts())}
    assert (rows["office-gpu"].price_in_usd, rows["office-gpu"].price_out_usd) == (
        Decimal("0.15"),
        Decimal("0.6"),
    )
    assert (rows["free-lan"].price_in_usd, rows["free-lan"].price_out_usd) == (None, None)
    assert (rows["gpt"].kind, rows["gpt"].price_out_usd) == ("openai_cloud", Decimal(10))


@pytest.mark.parametrize(
    ("values", "price_in", "price_out"),
    [
        (GOOD, Decimal(1), None),  # both or neither
        (GOOD, None, Decimal(1)),
        (GOOD, Decimal(0), Decimal(1)),  # a free cloud would slip past the caps
        (GOOD, Decimal(-1), Decimal(1)),
        (GOOD, Decimal("1000.0001"), Decimal(1)),
        (DOOR, None, None),  # the OpenAI door always has a price
        ({**DOOR, "base_url": "https://gpu.example.com"}, Decimal(1), Decimal(1)),
        ({**DOOR, "auth": "none", "key_ref": None}, Decimal(1), Decimal(1)),
        ({**GOOD, "kind": "anthropic", "auth": "bearer", "key_ref": "model-x/api_key"}, None, None),
    ],
)
def test_the_database_keeps_the_price_and_door_rules(
    test_db: ScratchDb, values: dict[str, object], price_in: object, price_out: object
) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        _add(test_db, values, price_in, price_out)


def test_the_app_may_not_change_a_price_later(test_db: ScratchDb) -> None:
    host_id = _add(test_db, GOOD, Decimal(1), Decimal(2))
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        _raw(test_db, "UPDATE agentzaaheen.model_hosts SET price_in_usd = 0.5 WHERE host_id = $1", host_id)
