"""The server's one-time import of its connector keys from systemd credentials (F21 slice 7).

Without a database: what is tried and what is skipped (and why), the plain
words printed for each key, and every refusal before anything is read. The
import against a real database is ``tests/integration/test_dashboard_connections.py``.
Every key here is made up.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest
from pydantic import SecretStr

from agentzaaheen.core.policy import ConnectOutcome, ConnectVerdict, ImportLine
from agentzaaheen.core.registry import load_registry
from agentzaaheen.core.store import StoreError, StoreErrorCode, WorkspaceRow
from tools import import_connector_keys, server_core, vault_key
from tools.dashboard_connections import FlagKey, connect_plans
from tools.import_connector_keys import Skipped, plan_items, said, server_keys

ROOT = Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins"
# A made-up database password for the fake credentials folder, built at run time so secret scanners
# (gitleaks, GitGuardian) never see a password-shaped literal.
FAKE_DB_PASSWORD = "-".join(("pw", "test"))
FOUND = connect_plans(load_registry(ROOT), ROOT)
ZAAHEEN = WorkspaceRow(
    workspace_id=UUID("00000000-0000-4000-8000-0000000021f1"), slug="zaaheen", name="Zaaheen"
)
GH_KEY = "github_pat_" + "Zq9_" * 16
PADDLE_KEY = "pdl_live_apikey_" + "A1" * 13 + "_" + "B2" * 12


def _creds(folder: Path, **values: str) -> Path:
    folder.mkdir()
    for name, value in values.items():
        (folder / name).write_text(value, encoding="utf-8")
    return folder


def test_it_asks_where_the_keys_are(capsys: pytest.CaptureFixture[str]) -> None:
    assert import_connector_keys.main([], environ={}) == 2
    assert "--from-credentials" in capsys.readouterr().out


def test_it_runs_only_with_the_services_credentials(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert import_connector_keys.main(["--from-credentials"], environ={}) == 1
    assert "no credentials from systemd" in capsys.readouterr().out
    folder = _creds(tmp_path / "creds", vault_key="x")
    assert (
        import_connector_keys.main(["--from-credentials"], environ={server_core.CREDENTIALS: str(folder)})
        == 1
    )
    assert "the credential postgres_password is missing" in capsys.readouterr().out


def test_a_vault_key_that_cannot_be_used_stops_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = _creds(tmp_path / "creds", postgres_password=FAKE_DB_PASSWORD, vault_key="not a key")
    env = {server_core.CREDENTIALS: str(folder)}
    assert import_connector_keys.main(["--from-credentials"], environ=env, plugins_root=ROOT) == 1
    assert "could not be used" in capsys.readouterr().out


def test_a_database_that_fails_imports_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    key_file = tmp_path / "master.key"
    vault_key.main(["make-key"], key_file=key_file)
    folder = _creds(
        tmp_path / "creds",
        postgres_password=FAKE_DB_PASSWORD,
        vault_key=key_file.read_text(encoding="ascii").strip(),
    )

    async def down(_admin: str) -> SecretStr:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    env = {server_core.CREDENTIALS: str(folder)}
    assert (
        import_connector_keys.main(["--from-credentials"], environ=env, prepare=down, plugins_root=ROOT) == 1
    )
    out = capsys.readouterr().out
    assert "nothing was imported" in out
    assert FAKE_DB_PASSWORD not in out


def test_the_keys_are_the_ones_the_server_reads_today(tmp_path: Path) -> None:
    creds = {server_core.PADDLE_KEY: PADDLE_KEY, server_core.GITHUB_TOKEN: GH_KEY}
    repos = {"zaaheen": "owner/zaaheen", "gone": "owner/gone"}  # as saved with each project
    keys = server_keys(creds, tmp_path, ["zaaheen"], repos)  # no supabase.yaml here
    assert [(k.id, k.env) for k in keys] == [
        ("zaaheen/paddle", server_core.PADDLE_KEY),
        ("zaaheen/github", server_core.GITHUB_TOKEN),
    ]
    assert server_keys({}, tmp_path, ["zaaheen"], repos) == []


def test_the_stripe_key_is_imported_for_zaaheen_when_the_server_has_it(tmp_path: Path) -> None:
    creds = {import_connector_keys.STRIPE_KEY: "rk_live_" + "x" * 24}
    keys = server_keys(creds, tmp_path, ["zaaheen"], {})
    assert [(k.id, k.env) for k in keys] == [("zaaheen/stripe", import_connector_keys.STRIPE_KEY)]


def test_a_project_with_no_saved_repository_has_no_github_key_to_import(tmp_path: Path) -> None:
    creds = {server_core.GITHUB_TOKEN: GH_KEY}
    assert server_keys(creds, tmp_path, ["zaaheen"], {}) == []


def test_each_key_is_tried_or_skipped_with_a_reason() -> None:
    keys = [
        FlagKey("zaaheen", "paddle", "PADDLE_TEST"),
        FlagKey("zaaheen", "github", "GITHUB_TEST", {"repo": "acme/zaaheen"}),
        FlagKey("zaaheen", "supabase", "SUPA_TEST", {"ref": "abcdefghij"}),
        FlagKey("nowhere", "github", "GITHUB_TEST", {"repo": "acme/nowhere"}),
        FlagKey("zaaheen", "nothing-here", "GITHUB_TEST"),
        FlagKey("zaaheen", "healthchecks", "HC_TEST"),
    ]
    creds = {"PADDLE_TEST": PADDLE_KEY, "GITHUB_TEST": GH_KEY, "HC_TEST": "hcw_writeable"}
    items, skipped = plan_items(
        keys,
        creds,
        workspaces=[ZAAHEEN],
        held=frozenset({("zaaheen", "github")}),
        found=FOUND,
        attest=frozenset({"paddle"}),
    )
    assert [(i.connector, i.attested, i.source) for i in items] == [("paddle", True, "PADDLE_TEST")]
    assert [(s.key.connector, s.why) for s in skipped] == [
        ("github", "already in the vault"),
        ("supabase", "the credential SUPA_TEST is empty"),
        ("github", "the project is not on this server"),
        ("nothing-here", "this service cannot be connected here"),
        ("healthchecks", "the credential HC_TEST is not a Healthchecks read-only API key"),
    ]


def test_without_the_owners_word_paddle_is_tried_and_refused_by_the_policy() -> None:
    items, _ = plan_items(
        [FlagKey("zaaheen", "paddle", "PADDLE_TEST")],
        {"PADDLE_TEST": PADDLE_KEY},
        workspaces=[ZAAHEEN],
        held=frozenset(),
        found=FOUND,
        attest=frozenset(),
    )
    assert [i.attested for i in items] == [False]


def test_each_result_is_said_in_plain_words_and_never_a_key(capsys: pytest.CaptureFixture[str]) -> None:
    lines = [
        ImportLine("zaaheen", "github", "GITHUB_TEST", ConnectOutcome(ConnectVerdict.DONE, "Read-only.")),
        ImportLine(
            "zaaheen", "paddle", "PADDLE_TEST", ConnectOutcome(ConnectVerdict.KEY_REFUSED, "Not saved.")
        ),
    ]
    skipped = [Skipped(FlagKey("eva", "supabase", "SUPA_TEST"), "already in the vault")]
    assert said(lines, skipped, FOUND) == 1
    out = capsys.readouterr().out
    assert "imported GitHub for zaaheen (from GITHUB_TEST): Read-only." in out
    assert "NOT imported Paddle for zaaheen (from PADDLE_TEST) (connections.key_refused)" in out
    assert "skipped Supabase for eva: already in the vault." in out
    assert "1 imported, 1 refused, 1 skipped." in out
    assert "restart the service" in out
    assert said([], [], FOUND) == 0
    printed = capsys.readouterr().out
    assert GH_KEY not in out + printed
