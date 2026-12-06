"""What the Connectors grid shows, read from a real database (F21 slice 6).

A connection made through the desk's control shows as live with its key's end
date, read from the sealed slot's plain facts (the key is never opened); once
disconnected, its key is gone and the grid shows no end date. The grid never
carries the key.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.connections import ConnectionsDesk, control_maker, services_view
from agentzaaheen.core.broker import KeySealer
from agentzaaheen.core.policy import Channel, ConnectPlan, ConnectVerdict, Principal
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.sdk import ProbeAnswer, ProbeHttp, ProbeResult, WriteRefusal, judge_read, judge_write
from agentzaaheen.core.sdk.connect import ConnectSettings, ProbeMethod
from agentzaaheen.core.store import WorkspaceRow
from agentzaaheen.core.vault import Keyring, MasterKey
from tests.fixtures.principals import OWNER
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run

TENANT = uuid4()
PROJECT = uuid4()
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
RING = Keyring([MasterKey.generate("laptop-test")], "laptop-test")
KEY = SecretStr("zk_live_" + "Q7" * 12)  # never a real key
SETTINGS = {"account": "acme-shop"}
ME: dict[str, Any] = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": NOW}
WORKSPACE = WorkspaceRow(workspace_id=PROJECT, slug=f"w-{PROJECT.hex}", name="Shop")

SPEC = ConnectSpec.model_validate(
    {
        "display_name": "Acme Billing",
        "applies_to": "any",
        "key_format": r"^zk_(live|test)_[A-Za-z0-9]{10,200}$",
        "key_label": "Acme read key",
        "settings": [{"name": "account", "label": "Account name", "pattern": r"^[a-z0-9-]{1,40}$"}],
        "guide": {"steps": ["Make a read key."], "deep_link": "https://acme.test/keys"},
        "required_read_permissions": ["Items: read"],
        "read_probe": "GET /v1/items",
        "write_probe": "POST /v1/items",
        "cards": ["revenue"],
        "reread": "1h",
        "expiry": "default:30d",
    }
)


@pytest.fixture(autouse=True)
def _workspace(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, PROJECT))


class _Http:
    async def probe(
        self, method: ProbeMethod, path: str, *, params: Mapping[str, str], body: Mapping[str, object] | None
    ) -> ProbeAnswer:
        return ProbeAnswer(200 if method == "GET" else 403)


class _Acme:
    source = "acme"

    async def read_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        return judge_read((await http.probe("GET", "/v1/items", params={}, body=None)).status)

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        answer = await http.probe("POST", "/v1/items", params={}, body={})
        return judge_write(answer.status, None, WriteRefusal(statuses=frozenset({403})))

    async def reader(self, *_: object) -> Any:  # not used here
        raise NotImplementedError

    def card(self, _: object) -> Any:  # not used here
        raise NotImplementedError


class _Hello:
    async def step_up_options(self, purpose: str) -> dict[str, object]:
        return {"purpose": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        return NOW


@asynccontextmanager
async def _opener(_: ConnectPlan, __: SecretStr, ___: tuple[str, ...]) -> AsyncIterator[ProbeHttp]:
    yield _Http()


def test_the_grid_shows_a_live_connection_with_its_key_end_date_then_none_once_disconnected(
    test_db: ScratchDb,
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            plan = ConnectPlan("acme", SPEC, _Acme(), "api.acme.test", lambda key: {"Authorization": key})
            make = control_maker(
                db, TENANT, plans={"acme": plan}, opener=_opener, sealer=KeySealer(RING), passkeys=_Hello()
            )
            desk = ConnectionsDesk({"acme": SPEC}, make, lambda: NOW)
            control = desk.control(WORKSPACE)
            outcome = await control.connect("acme", SETTINGS, KEY, {"id": "c"}, **ME)
            assert outcome.verdict is ConnectVerdict.DONE

            rows = await control.connections()
            ends = await control.key_ends(rows)
            assert ends == {"acme": NOW + timedelta(days=30)}
            (acme,) = services_view(WORKSPACE.slug, desk.catalogue, rows, ends)
            assert (acme.status, acme.key_expires_at, acme.settings) == (
                "live",
                NOW + timedelta(days=30),
                SETTINGS,
            )
            assert KEY.get_secret_value() not in acme.model_dump_json()

            done = await control.disconnect("acme", **ME)
            assert done.verdict is ConnectVerdict.DONE
            rows = await control.connections()
            assert await control.key_ends(rows) == {}
            (gone,) = services_view(WORKSPACE.slug, desk.catalogue, rows, {})
            assert (gone.status, gone.key_expires_at) == ("disconnected", None)

    run(body())
