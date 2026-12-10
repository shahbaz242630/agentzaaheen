"""The server's one-time import of its connector keys from systemd credentials (F21 slice 7).

Without a database: what is tried and what is skipped (and why), the plain
words printed for each key, and every refusal before anything is read. The
import against a real database is ``tests/integration/test_dashboard_connections.py``.
Every key here is made up.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast
from uuid import UUID

import pytest
from pydantic import SecretStr

from agentzaaheen.core.broker import KeySealer, SealedSlot
from agentzaaheen.core.policy import ConnectOutcome, ConnectVerdict, ImportLine
from agentzaaheen.core.policy.model_local_key import LocalKeyResult, LocalKeyVerdict
from agentzaaheen.core.policy.service_key_import import ImportedKey, ImportVerdict, WantedKey
from agentzaaheen.core.registry import load_registry
from agentzaaheen.core.store import Database, StoreError, StoreErrorCode, WorkspaceRow
from tools import import_connector_keys, laptop_db, server_core, vault_key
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


# ---------------------------------------------------------------- Stripe on the owner's word


STRIPE_KEY = "rk_live_" + "x" * 24  # built here, never a real key


def test_the_owners_word_may_be_given_for_stripe_too() -> None:
    ns = import_connector_keys._parser().parse_args(["--from-credentials", "--attest", "stripe"])
    assert ns.attest == ["stripe"]
    ns = import_connector_keys._parser().parse_args(
        ["--from-credentials", "--attest", "paddle", "--attest", "stripe"]
    )
    assert frozenset(ns.attest) == {"paddle", "stripe"}
    with pytest.raises(SystemExit):
        import_connector_keys._parser().parse_args(["--from-credentials", "--attest", "github"])


def test_stripe_with_the_owners_word_is_imported_as_attested_and_without_it_is_not() -> None:
    key = [FlagKey("zaaheen", "stripe", "STRIPE_TEST")]
    creds = {"STRIPE_TEST": STRIPE_KEY}
    attested, _ = plan_items(
        key, creds, workspaces=[ZAAHEEN], held=frozenset(), found=FOUND, attest=frozenset({"stripe"})
    )
    plain, _ = plan_items(key, creds, workspaces=[ZAAHEEN], held=frozenset(), found=FOUND, attest=frozenset())
    assert [(i.connector, i.attested) for i in attested] == [("stripe", True)]
    assert [(i.connector, i.attested) for i in plain] == [("stripe", False)]


def test_main_hands_the_owners_word_for_stripe_to_the_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, object] = {}

    async def fake_import(*_args: object, **kw: object) -> tuple[list[ImportLine], list[Skipped]]:
        seen.update(kw)
        return [], []

    _fake_database(monkeypatch)
    monkeypatch.setattr(import_connector_keys, "import_keys", fake_import)
    env = {server_core.CREDENTIALS: str(_server_creds(tmp_path))}
    argv = ["--from-credentials", "--attest", "stripe"]
    assert import_connector_keys.main(argv, environ=env, prepare=_up, plugins_root=ROOT) == 0
    assert seen["attest"] == frozenset({"stripe"})
    assert "0 imported, 0 refused, 0 skipped." in capsys.readouterr().out


# ---------------------------------------------------------------- our model's key (--model-key)


MODEL_KEY = "a1" * 32  # built here, never the real one


def _server_creds(tmp_path: Path, **more: str) -> Path:
    key_file = tmp_path / "master.key"
    vault_key.main(["make-key"], key_file=key_file)
    return _creds(
        tmp_path / "creds",
        postgres_password=FAKE_DB_PASSWORD,
        vault_key=key_file.read_text(encoding="ascii").strip(),
        **more,
    )


async def _up(_admin: str) -> SecretStr:
    return SecretStr("postgresql://pretend@127.0.0.1:1/none")


def _fake_database(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    closed: list[str] = []

    class FakeDb:
        def scoped(self, tenant_id: UUID, workspace_id: UUID | None = None) -> tuple[UUID, UUID | None]:
            return tenant_id, workspace_id

        async def close(self) -> None:
            closed.append("closed")

    async def fake_open(_settings: object) -> FakeDb:
        return FakeDb()

    monkeypatch.setattr(Database, "open", fake_open)
    return closed


def test_the_model_key_needs_its_own_credential(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = {server_core.CREDENTIALS: str(_server_creds(tmp_path))}
    assert import_connector_keys.main(["--from-credentials", "--model-key"], environ=env) == 1
    assert "the credential llm_api_key is missing" in capsys.readouterr().out


def test_the_model_key_is_sealed_from_its_credential_for_the_install_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, object] = {}

    async def fake_key(
        db: object, tenant: UUID, workspace: UUID, key: SecretStr, **kw: object
    ) -> LocalKeyResult:
        seen.update(tenant=tenant, workspace=workspace, key=key.get_secret_value(), **kw)
        return LocalKeyResult(LocalKeyVerdict.DONE, sealed=True, hosts=("local-gemma", "local-meaning"))

    closed = _fake_database(monkeypatch)
    monkeypatch.setattr(import_connector_keys, "key_local_hosts", fake_key)
    env = {server_core.CREDENTIALS: str(_server_creds(tmp_path, llm_api_key=f"{MODEL_KEY}\n"))}
    assert import_connector_keys.main(["--from-credentials", "--model-key"], environ=env, prepare=_up) == 0
    assert (seen["tenant"], seen["workspace"], seen["key"]) == (
        laptop_db.LAPTOP_TENANT,
        vault_key.CLAUDE_WORKSPACE,
        MODEL_KEY,  # read from the very file the llama-servers read, its line end dropped
    )
    assert isinstance(seen["slot"], SealedSlot)
    assert closed == ["closed"]
    out = capsys.readouterr().out
    assert "sealed the model's key in the vault" in out
    assert "local-gemma, local-meaning now send the key with every call" in out
    assert MODEL_KEY not in out


@pytest.mark.parametrize(
    ("result", "code", "words"),
    [
        (LocalKeyResult(LocalKeyVerdict.NOTHING_TO_DO), 0, "nothing to do"),
        (LocalKeyResult(LocalKeyVerdict.BAD_KEY, why="it is too short"), 1, "(it is too short)"),
        (LocalKeyResult(LocalKeyVerdict.CHANGED_MEANWHILE), 1, "run it again"),
        (LocalKeyResult(LocalKeyVerdict.DONE, sealed=True), 0, "no local model host needed it"),
        (LocalKeyResult(LocalKeyVerdict.DONE, hosts=("local-gemma",)), 0, "already held this very key"),
    ],
)
def test_each_model_key_result_is_said_in_plain_words(
    result: LocalKeyResult, code: int, words: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert import_connector_keys.said_model_key(result) == code
    assert words in capsys.readouterr().out


# ---------------------------------------------------------------- the credential-only keys (--service-keys)

TOPIC = "made-up-topic-" + "t" * 10  # each built here, never a real one
PING = "https://hc-ping.com/" + "0" * 8 + "-0000-4000-8000-" + "0" * 12
D1 = "cf" + "k" * 38
CHECKER = "a" * 32 + "/12345678-90ab-cdef-1234-567890abcdef"
EXA = "made-up-exa-" + "e" * 20
ALL_SEVEN = {
    "AGENTZAAHEEN_NTFY_TOPIC": TOPIC,
    "AGENTZAAHEEN_BRIEFING_PING_URL": PING,
    "CLOUDFLARE_D1_READ_TOKEN_AGENTZAAHEEN": D1,
    "EXA_API_KEY_AGENTZAAHEEN": EXA,
    "TAVILY_API_KEY_AGENTZAAHEEN": "made-up-tvly-" + "t" * 20,
    "HEALTHCHECKS_READ_KEY_AGENTZAAHEEN": "made-up-hc-" + "h" * 21,
    "GRAFANA_WRITE_TOKEN_AGENTZAAHEEN": "made-up-glc-" + "g" * 40,
}


def test_every_credential_only_key_present_is_wanted_for_the_pages_own_setting(tmp_path: Path) -> None:
    (tmp_path / "checker-db.txt").write_text(f"{CHECKER}\n", encoding="utf-8")
    wanted, notes = import_connector_keys.service_keys_wanted(ALL_SEVEN, tmp_path)
    assert notes == []
    assert [(key.label, key.problem) for key in wanted] == [
        ("alerts:ntfy", None),
        ("alerts:healthchecks", None),
        ("alerts:checker", None),
        ("services:exa", None),
        ("services:tavily", None),
        ("services:healthchecks", None),
        ("services:traces", None),
    ]
    checker = wanted[2]
    assert {name: value.get_secret_value() for name, value in checker.values.items()} == {
        "checker_key": D1,
        "checker_db": CHECKER,  # its line end dropped
    }
    assert checker.source == "CLOUDFLARE_D1_READ_TOKEN_AGENTZAAHEEN + checker-db.txt"
    assert not any(secret in repr(wanted) for secret in ALL_SEVEN.values())


def test_a_key_not_there_or_unusable_is_said_and_never_sealed(tmp_path: Path) -> None:
    creds = {"CLOUDFLARE_D1_READ_TOKEN_AGENTZAAHEEN": D1, "EXA_API_KEY_AGENTZAAHEEN": "short"}
    wanted, notes = import_connector_keys.service_keys_wanted(creds, tmp_path)
    assert [(key.label, key.problem) for key in wanted] == [("services:exa", "services.bad_key")]
    assert "AGENTZAAHEEN_NTFY_TOPIC is not among the credentials" in notes
    assert any("checker-db.txt is not, so the checker's id is unknown" in note for note in notes)
    assert len(notes) == 6  # two alert keys, the checker, three service keys: each said once


def test_each_service_key_result_is_said_in_plain_words_and_never_a_value(
    capsys: pytest.CaptureFixture[str],
) -> None:
    done = [
        ImportedKey("alerts:ntfy", "AGENTZAAHEEN_NTFY_TOPIC", ImportVerdict.IMPORTED),
        ImportedKey("services:exa", "EXA_API_KEY_AGENTZAAHEEN", ImportVerdict.ALREADY),
        ImportedKey(
            "services:tavily", "TAVILY_API_KEY_AGENTZAAHEEN", ImportVerdict.BAD_VALUE, "services.bad_key"
        ),
    ]
    notes = ["GRAFANA_WRITE_TOKEN_AGENTZAAHEEN is not there"]
    assert import_connector_keys.said_service_keys(done, notes) == 1
    out = capsys.readouterr().out
    assert "sealed alerts:ntfy (from AGENTZAAHEEN_NTFY_TOPIC) into the page's own slot." in out
    assert "services:exa (from EXA_API_KEY_AGENTZAAHEEN) is already in the vault, ignored" in out
    assert "NOT imported services:tavily (from TAVILY_API_KEY_AGENTZAAHEEN) (services.bad_key)" in out
    assert "skipped: GRAFANA_WRITE_TOKEN_AGENTZAAHEEN is not there." in out
    assert "1 sealed, 1 already in the vault, 1 refused, 1 skipped." in out
    assert "system:server-import" in out
    assert import_connector_keys.said_service_keys(done[1:2], []) == 0
    assert "system:server-import" not in capsys.readouterr().out


def test_the_model_key_and_the_service_keys_go_one_at_a_time(capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["--from-credentials", "--model-key", "--service-keys"]
    assert import_connector_keys.main(argv, environ={}) == 2
    assert "one at a time" in capsys.readouterr().out


def test_the_service_keys_are_sealed_from_the_credentials_for_the_install_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, object] = {}

    async def fake_import(
        db: object, tenant: UUID, workspace: UUID, wanted: list[WantedKey], **kw: object
    ) -> list[ImportedKey]:
        seen.update(tenant=tenant, workspace=workspace, labels=[key.label for key in wanted], **kw)
        return [ImportedKey(key.label, key.source, ImportVerdict.IMPORTED) for key in wanted]

    closed = _fake_database(monkeypatch)
    monkeypatch.setattr(import_connector_keys, "import_server_keys", fake_import)
    config = tmp_path / "config"
    config.mkdir()
    (config / "checker-db.txt").write_text(CHECKER, encoding="utf-8")
    env = {server_core.CREDENTIALS: str(_server_creds(tmp_path, **ALL_SEVEN))}
    argv = ["--from-credentials", "--service-keys", "--config", str(config)]
    assert import_connector_keys.main(argv, environ=env, prepare=_up) == 0
    assert (seen["tenant"], seen["workspace"]) == (laptop_db.LAPTOP_TENANT, vault_key.CLAUDE_WORKSPACE)
    assert len(cast("list[str]", seen["labels"])) == 7
    assert isinstance(seen["sealer"], KeySealer)
    assert closed == ["closed"]
    out = capsys.readouterr().out
    assert "7 sealed, 0 already in the vault, 0 refused, 0 skipped." in out
    assert not any(secret in out for secret in ALL_SEVEN.values())


def test_with_no_credential_only_key_nothing_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def never(*_args: object, **_kw: object) -> list[ImportedKey]:
        raise AssertionError("nothing to import, so the database is not written")

    _fake_database(monkeypatch)
    monkeypatch.setattr(import_connector_keys, "import_server_keys", never)
    env = {server_core.CREDENTIALS: str(_server_creds(tmp_path))}
    argv = ["--from-credentials", "--service-keys", "--config", str(tmp_path)]
    assert import_connector_keys.main(argv, environ=env, prepare=_up) == 0
    assert "0 sealed, 0 already in the vault, 0 refused, 7 skipped." in capsys.readouterr().out
