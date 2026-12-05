"""A fresh install starts with no projects and no repositories of ours (white label, G4, 5 Dec 2026).

The database is faked (``dashboard.connect``), so these tests never open one: they
check what the dashboard does with what a fresh set-up leaves (only the install's
own workspace), that the local lists are checked against the install's own
projects rather than the sample's, and that the sample still shows without a
database (demo).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.api import SamplePortfolio
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.policy.registry_control import Standing
from agentzaaheen.core.registry import Kind, Registry, State
from agentzaaheen.core.store import WorkspaceRow
from tools import dashboard, laptop_db
from tools.dashboard_switches import Connected, Prepare

NOW = datetime(2026, 12, 5, 8, 0, tzinfo=UTC)
FAKE_TOKEN = "github_pat_" + "f" * 30  # built here, never a real token
SHOP = WorkspaceRow(workspace_id=laptop_db.workspace_id("shop"), slug="shop", name="Shop")
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}


def _never(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"no request may be sent: {request.url}")


@pytest.fixture
def ui(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    return tmp_path


def _install(
    monkeypatch: pytest.MonkeyPatch, *added: WorkspaceRow, repos: Mapping[str, str] | None = None
) -> None:
    """Pretend the laptop database holds the install's own workspace and ``added`` (none when fresh)."""
    workspaces = (laptop_db.INSTALL_WORKSPACE, *added)

    def connect(_registry: Registry, _prepare: Prepare) -> Connected:
        return Connected(
            SecretStr("postgresql://pretend@127.0.0.1:1/none"),
            Standing(states={(Kind.CONNECTOR, "github"): State.ON}, pending=()),
            workspaces,
            frozenset(w.slug for w in workspaces),
            dict(repos or {}),
        )

    monkeypatch.setattr(dashboard, "connect", connect)


def _start(ui: Path, argv: list[str], env: Mapping[str, str] | None = None) -> tuple[int, list[FastAPI]]:
    apps: list[FastAPI] = []
    code = dashboard.main(
        ["--switches", "--no-sign-in", "--vault-key", str(ui / "no-vault.key"), *argv],
        static_dir=ui,
        serve=lambda app, _h, _p: apps.append(app),
        environ=dict(env or {}),
        transport=httpx.MockTransport(_never),
        clock=lambda: NOW,
    )
    return code, apps


def _workspaces(app: FastAPI) -> list[str]:
    answer = TestClient(app, base_url="http://127.0.0.1").get("/api/workspaces", headers=OURS)
    assert answer.status_code == 200
    return [w["id"] for w in answer.json()]


def test_a_fresh_install_lists_only_its_own_workspace_and_says_to_add_a_project(
    ui: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch)
    code, apps = _start(ui, [])
    assert code == 0
    assert _workspaces(apps[0]) == [laptop_db.INSTALL_SLUG]
    out = capsys.readouterr().out
    assert 'there are no projects yet; add your first on the Home page ("Add a project")' in out
    sample = {p.id for p in SamplePortfolio(NOW).projects()}
    assert not sample & set(_workspaces(apps[0]))


def test_a_fresh_install_reads_no_repository_even_with_a_github_token(
    ui: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch)
    code, _ = _start(ui, ["--github-token-env", "T"], {"T": FAKE_TOKEN})
    assert code == 0  # _never would have failed any request
    out = capsys.readouterr().out
    assert "no project reads a GitHub repository yet, so GitHub was not read" in out
    assert FAKE_TOKEN not in out


def test_a_project_the_customer_added_is_listed_and_its_own_repository_is_the_one_wired(
    ui: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, SHOP, repos={"shop": "owner/shop"})
    code, apps = _start(ui, [])
    assert code == 0
    assert _workspaces(apps[0]) == [laptop_db.INSTALL_SLUG, "shop"]
    assert dashboard.wiring_for({}, None, {"shop": "owner/shop"})["github"] == ("github", ("shop",))


def test_a_local_list_naming_a_sample_project_is_refused_on_a_fresh_install(
    ui: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The lists used to be checked against the sample's ids, which are our own projects' addresses.
    listed = ui / "uptime.yaml"
    listed.write_text("zaaheen:\n  - not-an-address\n", encoding="utf-8")
    _install(monkeypatch)
    code, apps = _start(ui, ["--uptime", str(listed)])
    assert (code, apps) == (1, [])
    assert "the uptime list names an unknown project: 'zaaheen'" in capsys.readouterr().out


def test_a_local_list_is_checked_against_the_install_s_own_projects(
    ui: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    listed = ui / "uptime.yaml"
    listed.write_text("shop:\n  - not-an-address\n", encoding="utf-8")
    _install(monkeypatch, SHOP)
    code, _ = _start(ui, ["--uptime", str(listed)])
    assert code == 1
    out = capsys.readouterr().out
    assert "unknown project" not in out  # shop is a project here: it got as far as its addresses
    assert "shop: an address is not usable" in out


def test_without_a_database_the_sample_projects_still_show(ui: Path) -> None:
    # Demo: no database means the sample dashboard, with its made-up projects.
    apps: list[FastAPI] = []
    code = dashboard.main(
        [],
        static_dir=ui,
        serve=lambda app, _h, _p: apps.append(app),
        environ={},
        transport=httpx.MockTransport(_never),
        clock=lambda: NOW,
    )
    assert code == 0
    sample = [p.id for p in SamplePortfolio(NOW).projects()]
    assert _workspaces(apps[0]) == [*sample, laptop_db.INSTALL_SLUG]


def test_the_sample_workspaces_keep_the_ids_they_always_had() -> None:
    made = dashboard.sample_workspaces(SamplePortfolio(NOW))
    assert made[-1] == laptop_db.INSTALL_WORKSPACE
    assert all(w.workspace_id == laptop_db.workspace_id(w.slug) for w in made)
