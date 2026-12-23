"""Which GitHub key already on this server a new project may be connected with (S1a).

Only for the owner, only the project's own saved repository, and only a key that
lists it now. Every name and key here is made up.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.connections import SavedKey
from agentzaaheen.core.broker import BrokerError, BrokerErrorCode
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.sdk import SourceError
from agentzaaheen.core.store import StoreError, StoreErrorCode, WorkspaceRow
from tests.fixtures.principals import ADMIN, OWNER, VIEWER, acting_as
from tests.unit.test_dashboard_github_keys import CAFE, SHOP, START_KEY, VAULT_KEY, FakeVault
from tools.dashboard_github_keys import GitHubKeys
from tools.dashboard_saved_keys import SavedGitHub

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
ENDS = NOW + timedelta(days=40)
NEW = WorkspaceRow(uuid4(), "new-shop", "New Shop")
REPO = "acme/new-shop"
CAFE_KEY = SecretStr("github_pat_" + "c" * 70)
WANTED = {"repo": REPO}


class Lab:
    """The keys, what each lists (or its http status), and who was asked."""

    def __init__(
        self,
        lists: Mapping[SecretStr, list[str] | int],
        *,
        found: dict[UUID, tuple[str, SecretStr] | Exception] | None = None,
        start: SecretStr | None = None,
        repos: Mapping[str, str] | None = None,
    ) -> None:
        self.vault = FakeVault(found or {})
        self.vault.listed = [SHOP, CAFE, NEW]
        self.asked: list[str] = []
        by_key = {f"Bearer {key.get_secret_value()}": what for key, what in lists.items()}

        def serve(request: httpx.Request) -> httpx.Response:
            assert (request.method, request.url.path) == ("GET", "/user/repos")  # names only, ever
            key = request.headers["Authorization"]
            self.asked.append(key.removeprefix("Bearer "))
            what = by_key[key]
            if isinstance(what, int):
                return httpx.Response(what)
            return httpx.Response(200, json=[{"full_name": name} for name in what])

        async def saved() -> Mapping[str, str]:
            return {NEW.slug: REPO, SHOP.slug: "acme/shop"} if repos is None else repos

        self.keys = SavedGitHub(
            GitHubKeys(start, self.vault), saved, httpx.MockTransport(serve), clock=lambda: NOW
        )

    def ask(
        self, settings: Mapping[str, str] | None = WANTED, *, who: Principal | None = OWNER
    ) -> SavedKey | None:
        async def go() -> SavedKey | None:
            call = self.keys.saved(NEW, settings)
            return await (call if who is None else acting_as(who, call))

        return asyncio.run(go())


def _shop() -> dict[UUID, tuple[str, SecretStr] | Exception]:
    return {SHOP.workspace_id: ("acme/shop", VAULT_KEY)}


def test_the_key_that_lists_the_repository_is_found_with_its_end_date(
    capsys: pytest.CaptureFixture[str],
) -> None:
    lab = Lab({VAULT_KEY: ["acme/shop"], CAFE_KEY: ["Acme/New-Shop"]},
              found={**_shop(), CAFE.workspace_id: ("acme/cafe", CAFE_KEY)})  # fmt: skip
    lab.vault.end_dates = {CAFE.workspace_id: ENDS}
    assert lab.ask() == SavedKey(CAFE_KEY, ENDS)
    err = capsys.readouterr().err
    assert CAFE_KEY.get_secret_value() not in err
    (said,) = [e for e in map(json.loads, err.splitlines()) if e["event"] == "github_saved_key_found"]
    assert (said["workspace"], said["source"]) == ("new-shop", "cafe's connection")
    assert lab.ask(None) == SavedKey(CAFE_KEY, ENDS)  # the guide's question: found, and nothing said
    assert "github_saved_key_found" not in capsys.readouterr().err


def test_with_sign_in_off_this_computers_owner_asks() -> None:
    assert Lab({VAULT_KEY: [REPO]}, found=_shop()).ask(who=None) == SavedKey(VAULT_KEY)


@pytest.mark.parametrize("who", [ADMIN, VIEWER])
def test_nobody_but_the_owner_opens_a_key_or_asks_github(who: Principal) -> None:
    lab = Lab({VAULT_KEY: [REPO]}, found=_shop())
    assert lab.ask(who=who) is None
    assert lab.ask(None, who=who) is None
    assert (lab.vault.opened, lab.asked) == ([], [])


@pytest.mark.parametrize("settings", [{"repo": "acme/shop"}, {"repo": "ACME/new-shop"}, {}])
def test_another_repository_than_the_saved_one_finds_no_key(settings: dict[str, str]) -> None:
    lab = Lab({VAULT_KEY: [REPO, "acme/shop"]}, found=_shop())
    assert lab.ask(settings) is None
    assert (lab.vault.opened, lab.asked) == ([], [])


def test_a_project_with_no_repository_has_no_saved_key() -> None:
    lab = Lab({VAULT_KEY: [REPO]}, found=_shop(), repos={})
    assert lab.ask() is None
    assert lab.ask(None) is None
    assert lab.vault.opened == []


def test_the_projects_own_connection_is_never_the_saved_key() -> None:
    lab = Lab({VAULT_KEY: [REPO]}, found={NEW.workspace_id: (REPO, VAULT_KEY)})
    assert lab.ask() is None
    assert NEW.workspace_id not in lab.vault.opened


def test_the_start_key_is_tried_last_and_has_no_known_end() -> None:
    lab = Lab({VAULT_KEY: ["acme/shop"], START_KEY: [REPO]}, found=_shop(), start=START_KEY)
    assert lab.ask() == SavedKey(START_KEY, None)
    assert lab.asked == [VAULT_KEY.get_secret_value(), START_KEY.get_secret_value()]


def test_an_end_date_already_past_is_left_out() -> None:
    lab = Lab({VAULT_KEY: [REPO]}, found=_shop())
    lab.vault.end_dates = {SHOP.workspace_id: NOW - timedelta(days=1)}
    assert lab.ask() == SavedKey(VAULT_KEY, None)  # GitHub just accepted it; the read probe says when it ends


@pytest.mark.parametrize("status", [401, 403])
def test_a_key_github_turns_away_covers_nothing(status: int) -> None:
    assert Lab({VAULT_KEY: status}, found=_shop()).ask() is None


def test_a_key_that_cannot_be_opened_is_passed_over() -> None:
    broken = BrokerError(BrokerErrorCode.MISSING, "gone")
    lab = Lab({CAFE_KEY: [REPO]}, found={SHOP.workspace_id: broken, CAFE.workspace_id: (REPO, CAFE_KEY)})
    assert lab.ask() == SavedKey(CAFE_KEY)


def test_github_not_answering_is_not_no_key_unless_another_key_covers_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_wait(_: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_wait)  # the client's tries at a 503
    with pytest.raises(SourceError):
        Lab({VAULT_KEY: 503}, found=_shop()).ask()
    both = Lab({VAULT_KEY: 503, START_KEY: [REPO]}, found=_shop(), start=START_KEY)
    assert both.ask() == SavedKey(START_KEY)


def test_a_database_that_does_not_answer_is_not_no_key() -> None:
    lab = Lab({}, start=START_KEY)
    lab.vault.listed = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    with pytest.raises(StoreError):
        lab.ask()


def test_with_no_vault_only_the_start_key_is_tried() -> None:
    async def body() -> tuple[int, datetime | None]:
        keys = GitHubKeys(START_KEY)
        held = [h async for h in keys.held_by_others(NEW)]
        return len(held), await keys.ends(held[0])

    assert asyncio.run(body()) == (1, None)
