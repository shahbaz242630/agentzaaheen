"""Agent Zaaheen on the server (F17 slice 7): secrets from systemd credentials, phone off unless --send."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from tools import dashboard, laptop_db, server_core
from tools.server_core import NotReadyError, admin_url, credentials, plan

ODD = "a@b/c:1"  # made up here: characters a database address must quote
KEYS = {
    "postgres_password": ODD + "\n",
    "vault_key": "vault-1:" + "a" * 44,
    "PADDLE_LIVE_API_KEY_ZAAHEEN": "pdl_live_x",
    "GITHUB_READ_TOKEN_AGENTZAAHEEN": "github_pat_x",
    "SUPABASE_READ_TOKEN_SANDOQ": "sbp_x",
    "AGENTZAAHEEN_NTFY_TOPIC": "topic-x",
    "AGENTZAAHEEN_BRIEFING_PING_URL": "https://hc-ping.com/x",
    "CLOUDFLARE_D1_READ_TOKEN_AGENTZAAHEEN": "d1_x",
}
CHECKER_DB = "a" * 32 + "/536927ad-6da6-44c8-a562-343c6285155d"  # made up here


@pytest.fixture
def creds(tmp_path: Path) -> Path:
    folder = tmp_path / "creds"
    folder.mkdir()
    for name, value in KEYS.items():
        (folder / name).write_text(value, encoding="utf-8")
    return folder


@pytest.fixture
def config(tmp_path: Path) -> Path:
    folder = tmp_path / "config"
    folder.mkdir()
    (folder / "uptime.yaml").write_text("{}", encoding="utf-8")
    (folder / "supabase.yaml").write_text("{}", encoding="utf-8")
    (folder / "keys.yaml").write_text("[]", encoding="utf-8")
    (folder / "slo.yaml").write_text("", encoding="utf-8")
    (folder / "checker-db.txt").write_text(CHECKER_DB + "\n", encoding="utf-8")
    return folder


def options_of(argv: list[str]) -> dict[str, str]:
    return {argv[i]: argv[i + 1] for i in range(len(argv) - 1) if argv[i].startswith("--")}


def test_credentials_are_read_by_name_and_trimmed(creds: Path) -> None:
    read = credentials(creds)
    assert read["postgres_password"] == ODD
    assert set(read) == set(KEYS)


def test_no_credentials_folder_is_said_plainly(tmp_path: Path) -> None:
    with pytest.raises(NotReadyError, match="no credentials folder"):
        credentials(tmp_path / "missing")


def test_the_admin_address_quotes_the_password() -> None:
    assert admin_url(ODD) == "postgresql://postgres:a%40b%2Fc%3A1@127.0.0.1:5432/postgres"


def test_without_send_nothing_reaches_the_phone(creds: Path, config: Path) -> None:
    argv, env = plan(credentials(creds), creds / "vault_key", config, send=False)
    options = options_of(argv)
    assert "--ntfy-topic-env" not in options
    assert "--briefing-ping-env" not in options
    assert options["--paddle-key-env"] == "PADDLE_LIVE_API_KEY_ZAAHEEN"
    assert options["--github-token-env"] == "GITHUB_READ_TOKEN_AGENTZAAHEEN"
    assert options["--uptime"] == str(config / "uptime.yaml")
    assert options["--supabase"] == str(config / "supabase.yaml")
    assert options["--keys"] == str(config / "keys.yaml")
    assert options["--slo"] == str(config / "slo.yaml")  # the uptime targets, as on the laptop
    assert options["--checker-db-key-env"] == "CLOUDFLARE_D1_READ_TOKEN_AGENTZAAHEEN"
    assert options["--checker-db"] == CHECKER_DB
    assert options["--vault-key"] == str(creds / "vault_key")
    assert "--switches" in argv
    assert "--no-sign-in" in argv  # serves no pages; answers only on 127.0.0.1 (ADR-SEC-010)
    assert "--model-url" not in options  # the summaries need no model
    assert env["SUPABASE_READ_TOKEN_SANDOQ"] == "sbp_x"
    assert "postgres_password" not in env  # only key-shaped names become environment
    assert "vault_key" not in env


def test_with_send_the_topic_and_the_ping_are_used(creds: Path, config: Path) -> None:
    options = options_of(plan(credentials(creds), creds / "vault_key", config, send=True)[0])
    assert options["--ntfy-topic-env"] == "AGENTZAAHEEN_NTFY_TOPIC"
    assert options["--briefing-ping-env"] == "AGENTZAAHEEN_BRIEFING_PING_URL"


def test_a_reader_without_its_key_or_file_is_left_out(creds: Path, tmp_path: Path) -> None:
    (creds / "PADDLE_LIVE_API_KEY_ZAAHEEN").unlink()
    options = options_of(plan(credentials(creds), creds / "vault_key", tmp_path / "no-config", send=True)[0])
    assert "--paddle-key-env" not in options
    assert "--uptime" not in options
    assert "--supabase" not in options
    assert "--keys" not in options
    assert "--slo" not in options


def test_the_uptime_targets_need_their_list(creds: Path, config: Path) -> None:
    (config / "slo.yaml").unlink()
    options = options_of(plan(credentials(creds), creds / "vault_key", config, send=False)[0])
    assert not {"--slo", "--checker-db", "--checker-db-key-env"} & options.keys()


@pytest.mark.parametrize("missing", ["key", "checker-db.txt"])
def test_the_key_and_the_checker_id_may_come_from_the_page_instead(
    creds: Path, config: Path, missing: str
) -> None:
    # Without the credential or the file the list is still handed on, naming the key: the dashboard looks
    # in the vault for what the owner saved on the page (ADR-047 slice 2), and says when it finds nothing.
    (creds / "CLOUDFLARE_D1_READ_TOKEN_AGENTZAAHEEN" if missing == "key" else config / missing).unlink()
    options = options_of(plan(credentials(creds), creds / "vault_key", config, send=False)[0])
    assert options["--slo"] == str(config / "slo.yaml")
    assert options["--checker-db-key-env"] == "CLOUDFLARE_D1_READ_TOKEN_AGENTZAAHEEN"
    assert ("--checker-db" in options) is (missing == "key")


@pytest.mark.parametrize("missing", ["postgres_password", "vault_key"])
def test_the_database_password_and_vault_key_are_required(creds: Path, config: Path, missing: str) -> None:
    (creds / missing).write_text("  \n", encoding="utf-8")
    with pytest.raises(NotReadyError, match=missing):
        plan(credentials(creds), creds / "vault_key", config, send=False)


def test_main_outside_systemd_refuses(capsys: pytest.CaptureFixture[str]) -> None:
    started: list[object] = []

    def start(*args: object, **kw: object) -> int:
        started.append(args)
        return 0

    assert server_core.main([], environ={}, start=start) == 1
    assert started == []
    assert "run this only as the systemd service" in capsys.readouterr().out


def test_main_says_what_is_missing_and_never_a_secret(
    creds: Path, config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (creds / "vault_key").unlink()
    code = server_core.main(
        ["--config", str(config)], environ={"CREDENTIALS_DIRECTORY": str(creds)}, start=lambda *a, **k: 0
    )
    out = capsys.readouterr().out
    assert code == 1
    assert "vault_key is missing" in out
    assert ODD not in out


def test_main_starts_the_dashboard_with_the_server_database_and_a_page(
    creds: Path, config: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, Any] = {}
    set_up_with: list[str] = []

    async def fake_set_up(admin: str) -> SecretStr:
        set_up_with.append(admin)
        return SecretStr("postgresql://app@127.0.0.1/agentzaaheen")

    monkeypatch.setattr(laptop_db, "set_up", fake_set_up)

    def start(argv: list[str], **kw: Any) -> int:
        seen.update(argv=argv, **kw)
        seen["page"] = (kw["static_dir"] / "index.html").read_text(encoding="utf-8")
        vault = Path(argv[argv.index("--vault-key") + 1])
        seen["vault"] = vault.read_text(encoding="ascii").strip()
        seen["vault_mode"] = vault.stat().st_mode & 0o777
        seen["url"] = asyncio.run(kw["prepare"]())
        return 0

    code = server_core.main(
        ["--send", "--config", str(config)], environ={"CREDENTIALS_DIRECTORY": str(creds)}, start=start
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "--ntfy-topic-env" in seen["argv"]
    assert seen["environ"]["PADDLE_LIVE_API_KEY_ZAAHEEN"] == "pdl_live_x"
    assert "Agent Zaaheen is running on the server" in seen["page"]
    assert seen["vault"] == KEYS["vault_key"]  # a private copy, not systemd's root-owned file
    assert str(creds) not in " ".join(seen["argv"])
    if os.name == "posix":
        assert seen["vault_mode"] == 0o600
    assert not seen["static_dir"].exists()  # the page folder is removed after
    assert set_up_with == [admin_url(ODD)]
    assert "phone on" in out
    assert not any(value.strip() in out for value in KEYS.values())


def test_a_folder_among_the_credentials_is_not_read_as_one(creds: Path) -> None:
    (creds / "nested").mkdir()
    assert "nested" not in credentials(creds)


@pytest.mark.parametrize("send", [False, True])
def test_our_server_never_connects_laptop_folders(creds: Path, config: Path, send: bool) -> None:
    """F18 (ADR-SEC-012): folders are the laptop's only; the server's dashboard never gets --folders."""
    argv, _env = plan(credentials(creds), creds / "vault_key", config, send=send)
    assert "--folders" not in argv


def test_with_pages_sign_in_is_on(creds: Path, config: Path) -> None:
    """ADR-SEC-010: the real UI is never served without a passkey."""
    argv, _env = plan(credentials(creds), creds / "vault_key", config, send=False, pages=True)
    assert "--no-sign-in" not in argv
    assert "--switches" in argv


def _ui(tmp_path: Path) -> Path:
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html><title>built</title>", encoding="utf-8")
    return ui


def _run(creds: Path, config: Path, extra: list[str]) -> tuple[int, dict[str, Any]]:
    seen: dict[str, Any] = {}

    def start(argv: list[str], **kw: Any) -> int:
        seen.update(argv=argv, **kw)
        return 0

    code = server_core.main(
        ["--config", str(config), *extra], environ={"CREDENTIALS_DIRECTORY": str(creds)}, start=start
    )
    return code, seen


def test_main_with_ui_serves_it_with_sign_in(
    creds: Path, config: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ui = _ui(tmp_path)
    code, seen = _run(creds, config, ["--ui", str(ui)])
    assert code == 0
    assert seen["static_dir"] == ui
    assert "--no-sign-in" not in seen["argv"]
    assert "--recover-owner" not in seen["argv"]
    assert "the dashboard with sign-in" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("extra", "handed_on"),
    [
        (["--recover-owner"], ["--recover-owner"]),
        (["--recover-owner", "--keep-other-passkeys"], ["--recover-owner", "--keep-other-passkeys"]),
        (
            ["--recover-owner", "9b2f6c1e-0000-4000-8000-000000000001", "--keep-other-passkeys"],
            ["--recover-owner", "9b2f6c1e-0000-4000-8000-000000000001", "--keep-other-passkeys"],
        ),
    ],
)
def test_recovery_is_handed_on_with_ui(
    creds: Path, config: Path, tmp_path: Path, extra: list[str], handed_on: list[str]
) -> None:
    code, seen = _run(creds, config, ["--ui", str(_ui(tmp_path)), *extra])
    assert code == 0
    argv = seen["argv"]
    start = argv.index("--recover-owner")
    assert argv[start : start + len(handed_on)] == handed_on


@pytest.mark.parametrize(
    ("extra", "said"),
    [
        (["--recover-owner"], "--recover-owner needs --ui"),
        (["--keep-other-passkeys"], "only goes with --recover-owner"),
    ],
)
def test_recovery_switches_are_refused_alone(
    creds: Path, config: Path, extra: list[str], said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code, seen = _run(creds, config, extra)
    assert code == 1
    assert seen == {}
    assert said in capsys.readouterr().out


def test_a_ui_folder_without_a_page_is_refused(
    creds: Path, config: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, seen = _run(creds, config, ["--ui", str(tmp_path)])
    assert code == 1
    assert seen == {}
    assert "no built UI" in capsys.readouterr().out


# ---------------------------------------------------------------- parity with the laptop's copy

MORE_KEYS = {
    "HEALTHCHECKS_READ_KEY_AGENTZAAHEEN": "hc_x",
    "EXA_API_KEY_AGENTZAAHEEN": "exa_x",
    "TAVILY_API_KEY_AGENTZAAHEEN": "tvly_x",
    "GRAFANA_WRITE_TOKEN_AGENTZAAHEEN": "glc_x",
}
MODELS = "chat: http://127.0.0.1:8766\nembed: http://127.0.0.1:8767\nsearch: http://127.0.0.1:8768\n"
OTEL = "endpoint=https://otlp.example.com/otlp\nuser=123456\n"  # made up here


@pytest.fixture
def everything(creds: Path, config: Path, tmp_path: Path) -> Path:
    """The config folder with every list, and the credentials with every key the laptop used."""
    for name, value in MORE_KEYS.items():
        (creds / name).write_text(value, encoding="utf-8")
    for name in ("healthchecks", "domains", "fixes", "knowledge", "company-knowledge"):
        (config / f"{name}.yaml").write_text("{}", encoding="utf-8")
    (config / "briefs").mkdir()
    (config / "model-hosts.yaml").write_text(MODELS, encoding="utf-8")
    (config / "otel.txt").write_text(OTEL, encoding="utf-8")
    (tmp_path / "docs-root" / "docs").mkdir(parents=True)
    return config


def _full_plan(creds: Path, config: Path, tmp_path: Path) -> list[str]:
    argv, _env = plan(
        credentials(creds),
        creds / "vault_key",
        config,
        send=True,
        state=tmp_path / "state",
        docs_root=tmp_path / "docs-root",
    )
    return argv


def test_the_server_hands_on_everything_the_laptop_did(creds: Path, everything: Path, tmp_path: Path) -> None:
    argv = _full_plan(creds, everything, tmp_path)
    options = options_of(argv)
    for option, file in (
        ("--healthchecks", "healthchecks.yaml"),
        ("--domains", "domains.yaml"),
        ("--fixes", "fixes.yaml"),
        ("--knowledge", "knowledge.yaml"),
        ("--company-knowledge", "company-knowledge.yaml"),
    ):
        assert options[option] == str(everything / file)
    assert options["--briefs"] == str(everything / "briefs")
    assert options["--company-root"] == str(tmp_path / "docs-root")
    assert options["--healthchecks-key-env"] == "HEALTHCHECKS_READ_KEY_AGENTZAAHEEN"
    assert options["--exa-key-env"] == "EXA_API_KEY_AGENTZAAHEEN"
    assert options["--tavily-key-env"] == "TAVILY_API_KEY_AGENTZAAHEEN"
    assert options["--model-url"] == "http://127.0.0.1:8766"
    assert options["--embed-url"] == "http://127.0.0.1:8767"
    assert options["--search-url"] == "http://127.0.0.1:8768"
    assert "--meaning" in argv
    assert options["--otel-token-env"] == "GRAFANA_WRITE_TOKEN_AGENTZAAHEEN"
    assert options["--otel-endpoint"] == "https://otlp.example.com/otlp"
    assert options["--otel-user"] == "123456"
    assert options["--names-key"] == str(tmp_path / "state" / "keys" / "names.key")
    assert options["--search-usage"] == str(tmp_path / "state" / "search" / "usage.json")
    assert "--folders" not in argv  # F18: never on our server


def test_the_dashboard_understands_every_option_the_server_hands_on(
    creds: Path, everything: Path, tmp_path: Path
) -> None:
    ns = dashboard._parser().parse_args(_full_plan(creds, everything, tmp_path))
    assert ns.switches
    assert ns.meaning
    assert not ns.folders
    assert ns.company_root == tmp_path / "docs-root"
    assert ns.names_key == tmp_path / "state" / "keys" / "names.key"
    assert (ns.model_url, ns.embed_url, ns.search_url) == (
        "http://127.0.0.1:8766",
        "http://127.0.0.1:8767",
        "http://127.0.0.1:8768",
    )
    assert dashboard._own_address_problem(ns) is None
    assert not ns.model_key_local  # the list says nothing about a key: the model servers take none


def test_with_none_of_the_new_lists_nothing_new_is_handed_on(creds: Path, config: Path) -> None:
    argv, _env = plan(credentials(creds), creds / "vault_key", config, send=False)
    options = options_of(argv)
    assert (
        not {
            "--healthchecks",
            "--domains",
            "--fixes",
            "--knowledge",
            "--briefs",
            "--company-knowledge",
            "--embed-url",
            "--otel-endpoint",
        }
        & options.keys()
    )
    # The service keys are always named: a credential, else the vault, else the dashboard leaves them off.
    assert options["--exa-key-env"] == "EXA_API_KEY_AGENTZAAHEEN"
    assert options["--healthchecks-key-env"] == "HEALTHCHECKS_READ_KEY_AGENTZAAHEEN"
    assert "--meaning" not in argv
    assert options["--names-key"] == str(server_core.STATE_DIR / "keys" / "names.key")


def test_our_own_documents_need_their_folder_and_say_so(
    creds: Path, everything: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv, _env = plan(
        credentials(creds), creds / "vault_key", everything, send=False, docs_root=tmp_path / "missing"
    )
    assert "--company-knowledge" not in argv
    assert "--company-root" not in argv
    out = capsys.readouterr().out
    assert "our own documents are not read" in out
    assert str(tmp_path / "missing") in out


def test_a_model_list_with_only_the_chat_leaves_meaning_and_search_with_it(creds: Path, config: Path) -> None:
    (config / "model-hosts.yaml").write_text("chat: ' http://127.0.0.1:8766 '\n", encoding="utf-8")
    argv, _env = plan(credentials(creds), creds / "vault_key", config, send=False)
    options = options_of(argv)
    assert options["--model-url"] == "http://127.0.0.1:8766"
    assert not {"--embed-url", "--search-url"} & options.keys()
    assert "--meaning" in argv


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("chat: [", "could not be read as YAML"),
        ("- http://127.0.0.1:8766\n", "must name chat:"),
        ("embed: http://127.0.0.1:8767\n", "must name chat:"),
        ("chat: http://127.0.0.1:8766\nvoice: http://127.0.0.1:9000\n", "must name chat:"),
        ("chat: ''\n", "must name chat:"),
        ("chat: 8766\n", "must name chat:"),
        ("chat: http://127.0.0.1:8766\nkey: 'yes'\n", "key: is true"),
    ],
)
def test_a_broken_model_list_stops_the_start_and_says_what_to_fix(
    creds: Path, config: Path, text: str, said: str
) -> None:
    (config / "model-hosts.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(NotReadyError, match=said):
        plan(credentials(creds), creds / "vault_key", config, send=False)


def test_traces_without_their_credential_name_the_token_for_the_vault(creds: Path, config: Path) -> None:
    (config / "otel.txt").write_text(OTEL, encoding="utf-8")
    argv, env = plan(credentials(creds), creds / "vault_key", config, send=False)
    options = options_of(argv)
    assert options["--otel-token-env"] == "GRAFANA_WRITE_TOKEN_AGENTZAAHEEN"
    assert options["--otel-endpoint"] == "https://otlp.example.com/otlp"
    assert "GRAFANA_WRITE_TOKEN_AGENTZAAHEEN" not in env  # the dashboard reads it from the vault at start


@pytest.mark.parametrize("text", ["user=123456\n", "endpoint=https://otlp.example.com/otlp\n", ""])
def test_a_tracing_file_without_both_lines_stops_the_start(creds: Path, config: Path, text: str) -> None:
    (config / "otel.txt").write_text(text, encoding="utf-8")
    with pytest.raises(NotReadyError, match=r"endpoint=\.\.\. line and a user=\.\.\. line"):
        plan(credentials(creds), creds / "vault_key", config, send=False)


def test_main_keeps_what_the_app_makes_in_systemd_s_state_folder(
    creds: Path, config: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "state"
    state.mkdir()
    seen: dict[str, Any] = {}

    def start(argv: list[str], **kw: Any) -> int:
        seen.update(argv=argv)
        return 0

    code = server_core.main(
        ["--config", str(config)],
        environ={"CREDENTIALS_DIRECTORY": str(creds), "STATE_DIRECTORY": str(state)},
        start=start,
    )
    out = capsys.readouterr().out
    assert code == 0
    assert options_of(seen["argv"])["--names-key"] == str(state / "keys" / "names.key")
    assert "state folder" not in out
    assert "no model-hosts.yaml" in out


def test_main_says_when_the_state_folder_is_missing(
    creds: Path, everything: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, seen = _run(
        creds,
        everything,
        ["--state", str(tmp_path / "no-state"), "--docs-root", str(tmp_path / "docs-root")],
    )
    out = capsys.readouterr().out
    assert code == 0
    assert options_of(seen["argv"])["--names-key"] == str(tmp_path / "no-state" / "keys" / "names.key")
    assert "StateDirectory=agentzaaheen" in out
    assert "the first model hosts from model-hosts.yaml" in out
    assert options_of(seen["argv"])["--company-root"] == str(tmp_path / "docs-root")


def test_main_with_a_broken_model_list_is_not_started(
    creds: Path, config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (config / "model-hosts.yaml").write_text("- nope\n", encoding="utf-8")
    code, seen = _run(creds, config, [])
    assert code == 1
    assert seen == {}
    assert "server: not started:" in capsys.readouterr().out


@pytest.mark.parametrize(("said", "handed"), [("true", True), ("false", False)])
def test_a_model_list_that_says_the_model_needs_its_key_hands_that_on(
    creds: Path, config: Path, said: str, handed: bool
) -> None:
    (config / "model-hosts.yaml").write_text(f"{MODELS}key: {said}\n", encoding="utf-8")
    argv, _env = plan(credentials(creds), creds / "vault_key", config, send=False)
    assert ("--model-key-local" in argv) is handed
    ns = dashboard._parser().parse_args(argv)
    assert ns.model_key_local is handed
    assert dashboard._own_address_problem(ns) is None


def test_standby_writes_its_file_in_the_state_folder_and_the_file_is_always_honoured(
    creds: Path, config: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "state"
    state.mkdir()
    seen: dict[str, Any] = {}

    def start(argv: list[str], **kw: Any) -> int:
        seen.update(argv=argv)
        return 0

    env = {"CREDENTIALS_DIRECTORY": str(creds), "STATE_DIRECTORY": str(state)}
    assert server_core.main(["--config", str(config)], environ=env, start=start) == 0
    assert options_of(seen["argv"])["--standby-file"] == str(state / "standby")
    assert not (state / "standby").exists()  # a live server stays live
    capsys.readouterr()
    assert server_core.main(["--config", str(config), "--standby"], environ=env, start=start) == 0
    assert "starts in standby" in capsys.readouterr().out
    assert "reads no mailbox" in (state / "standby").read_text(encoding="utf-8")
    ns = dashboard._parser().parse_args(seen["argv"])
    assert ns.standby_file == state / "standby"


def test_standby_without_its_state_folder_is_not_started(
    creds: Path, config: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, seen = _run(creds, config, ["--standby", "--state", str(tmp_path / "no-state")])
    assert code == 1
    assert seen == {}
    assert "--standby keeps its file in the state folder" in capsys.readouterr().out
