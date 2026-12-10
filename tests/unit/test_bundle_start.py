"""The self-host bundle's start (ADR-044): settings from .env, the vault key made once, the gateway."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from tools import bundle_start, config_folder, dashboard, laptop_db, server_core
from tools.bundle_start import (
    NotReadyError,
    admin_url,
    gateway,
    health,
    local_peers,
    plan,
    port_of,
    read_secret,
)

# /proc/net/route as Docker's bridge network gives it (made up here): default route via 172.18.0.1.
ROUTES = (
    "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
    "eth0\t00000000\t010012AC\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
    "eth0\t000012AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
)
ODD = "p@ss/w:rd"  # made up here: characters a database address must quote
ENV = {
    "AGENTZAAHEEN_PORT": "18765",
    "AGENTZAAHEEN_PUBLISHED_ON": "127.0.0.1",
}


@pytest.fixture
def secret(tmp_path: Path) -> Path:
    """The Compose secret file as install.sh writes it (here with a line end, as an editor might add)."""
    path = tmp_path / "db_password"
    path.write_text(ODD + "\n", encoding="utf-8")
    return path


def options_of(argv: list[str]) -> dict[str, str]:
    return {argv[i]: argv[i + 1] for i in range(len(argv) - 1) if argv[i].startswith("--")}


def test_the_gateway_is_read_from_the_default_route() -> None:
    assert gateway(ROUTES) == "172.18.0.1"


@pytest.mark.parametrize(
    "routes",
    [
        "",
        "Iface\tDestination\tGateway \tFlags\n",
        "Iface\tDestination\tGateway \tFlags\neth0\t000012AC\t00000000\t0001\n",  # no default route
        "Iface\tDestination\tGateway \tFlags\neth0\t00000000\t010012AC\t0001\n",  # not flagged as a gateway
        "Iface\tDestination\tGateway \tFlags\neth0\tzz\tyy\txx\nshort\n",  # not hex, too short
    ],
)
def test_no_default_gateway_means_none(routes: str) -> None:
    assert gateway(routes) is None


def test_the_hosts_browser_counts_as_this_computer_only_when_published_on_loopback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert local_peers(ENV, ROUTES) == ["--local-peer", "172.18.0.1"]
    assert local_peers({**ENV, "AGENTZAAHEEN_PUBLISHED_ON": "::1"}, ROUTES) == ["--local-peer", "172.18.0.1"]
    capsys.readouterr()
    for published in ("0.0.0.0", "192.168.1.5", "", "localhost"):  # noqa: S104
        assert local_peers({**ENV, "AGENTZAAHEEN_PUBLISHED_ON": published}, ROUTES) == []
        assert "AGENTZAAHEEN_RECOVER_OWNER=1" in capsys.readouterr().out
    assert local_peers(ENV, "") == []
    assert "no network gateway" in capsys.readouterr().out


def test_the_plan_keeps_everything_in_the_data_volume(tmp_path: Path) -> None:
    argv = plan(ENV, tmp_path, ROUTES)
    options = options_of(argv)
    assert "--switches" in argv
    assert "--listen-all" in argv
    assert options["--port"] == "18765"  # the same port inside and out: the passkey sees one address
    assert options["--vault-key"] == str(tmp_path / "keys" / "vault.key")
    assert options["--names-key"] == str(tmp_path / "keys" / "names.key")
    assert options["--log-dir"] == str(tmp_path / "logs")
    assert options["--local-peer"] == "172.18.0.1"
    assert "--recover-owner" not in argv
    assert "--recover-owner" in plan({**ENV, "AGENTZAAHEEN_RECOVER_OWNER": "1"}, tmp_path, ROUTES)
    assert options["--standby-file"] == str(tmp_path / "standby")  # honoured whenever it is there


@pytest.mark.parametrize("port", ["80", "70000", "web", ""])
def test_an_odd_port_is_refused(port: str) -> None:
    with pytest.raises(NotReadyError, match="AGENTZAAHEEN_PORT"):
        port_of({"AGENTZAAHEEN_PORT": port})


def test_the_admin_address_quotes_the_password_from_the_secret_file(secret: Path) -> None:
    assert read_secret(secret) == ODD
    assert admin_url(ENV, ODD) == "postgresql://postgres:p%40ss%2Fw%3Ard@db:5432/postgres"
    assert admin_url({**ENV, "AGENTZAAHEEN_DB_HOST": "other"}, ODD).endswith("@other:5432/postgres")


def test_a_missing_or_empty_secret_file_is_named(tmp_path: Path) -> None:
    with pytest.raises(NotReadyError, match="secrets/db_password"):
        read_secret(tmp_path / "none")
    (tmp_path / "empty").write_text("  \n", encoding="utf-8")
    with pytest.raises(NotReadyError, match="missing or empty"):
        read_secret(tmp_path / "empty")


def test_the_vault_key_is_made_on_the_first_start_and_kept_after(
    tmp_path: Path, secret: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[list[str]] = []

    def start(argv: list[str], **_: Any) -> int:
        started.append(argv)
        return 0

    routes = tmp_path / "route"
    routes.write_text(ROUTES, encoding="ascii")
    data = tmp_path / "data"
    assert (
        bundle_start.main([], environ=ENV, data=data, routes_file=routes, secret_file=secret, start=start)
        == 0
    )
    key = data / "keys" / "vault.key"
    first = key.read_text(encoding="ascii")
    assert first.split()[1] == "vault-1"
    assert "made a new vault master key" in capsys.readouterr().out
    if os.name == "posix":
        assert key.stat().st_mode & 0o777 == 0o600
    assert (
        bundle_start.main([], environ=ENV, data=data, routes_file=routes, secret_file=secret, start=start)
        == 0
    )
    assert key.read_text(encoding="ascii") == first  # never replaced
    assert "already in the app data volume" in capsys.readouterr().out
    assert len(started) == 2


def test_no_secret_file_means_no_start(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = tmp_path / "no-secret"
    assert (
        bundle_start.main([], environ={}, data=tmp_path, routes_file=tmp_path / "none", secret_file=missing)
        == 1
    )
    assert "not started" in capsys.readouterr().out
    assert not (tmp_path / "keys").exists()


def test_no_secret_is_handed_to_the_dashboard(tmp_path: Path, secret: Path) -> None:
    seen: dict[str, Any] = {}

    def start(argv: list[str], **kwargs: Any) -> int:
        seen.update(kwargs, argv=argv)
        return 0

    bundle_start.main(
        [], environ=ENV, data=tmp_path, routes_file=tmp_path / "none", secret_file=secret, start=start
    )
    assert seen["environ"] == {}
    assert ODD not in " ".join(seen["argv"])


def test_the_database_is_tried_again_while_it_starts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tries: list[str] = []

    async def set_up(admin: str) -> SecretStr:
        tries.append(admin)
        if len(tries) < 3:
            raise ConnectionRefusedError
        return SecretStr("postgresql://app@db/agentzaaheen")

    monkeypatch.setattr(laptop_db, "set_up", set_up)
    url = asyncio.run(bundle_start.set_up_with_tries("postgresql://x", wait_s=0))
    assert url is not None
    assert len(tries) == 3
    assert "not ready yet" in capsys.readouterr().out


def test_a_database_that_never_answers_stops_the_start(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def set_up(_admin: str) -> SecretStr:
        raise TimeoutError

    monkeypatch.setattr(laptop_db, "set_up", set_up)
    assert asyncio.run(bundle_start.set_up_with_tries("postgresql://x", tries=2, wait_s=0)) is None
    assert "could not be set up" in capsys.readouterr().out


def test_the_prepare_step_given_to_the_dashboard_sets_the_database_up(
    tmp_path: Path, secret: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    admins: list[str] = []

    async def set_up(admin: str) -> SecretStr:
        admins.append(admin)
        return SecretStr("postgresql://app@db/agentzaaheen")

    def start(_argv: list[str], **kwargs: Any) -> int:
        return 0 if asyncio.run(kwargs["prepare"]()) is not None else 1

    monkeypatch.setattr(laptop_db, "set_up", set_up)
    assert (
        bundle_start.main(
            [], environ=ENV, data=tmp_path, routes_file=tmp_path / "none", secret_file=secret, start=start
        )
        == 0
    )
    assert admins == [admin_url(ENV, ODD)]


def test_health_is_the_page_answering(capsys: pytest.CaptureFixture[str]) -> None:
    asked: list[str] = []

    def ok(url: str) -> int:
        asked.append(url)
        return 200

    assert health(ENV, ok) == 0
    assert asked == ["http://127.0.0.1:18765/"]
    assert health(ENV, lambda _u: 503) == 1
    assert "answered 503" in capsys.readouterr().out

    def down(_url: str) -> int:
        raise httpx.ConnectError("refused")

    assert health(ENV, down) == 1
    assert health({"AGENTZAAHEEN_PORT": "1"}, ok) == 1


def test_standby_in_env_leaves_the_standby_file_at_every_start(
    tmp_path: Path, secret: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[list[str]] = []

    def start(argv: list[str], **_: Any) -> int:
        started.append(argv)
        return 0

    data, none = tmp_path / "data", tmp_path / "none"
    bundle_start.main([], environ=ENV, data=data, routes_file=none, secret_file=secret, start=start)
    assert not (data / "standby").exists()  # a live install stays live
    assert "starts in standby" not in capsys.readouterr().out  # (the test folder's own name says standby)
    standby = {**ENV, "AGENTZAAHEEN_STANDBY": "1"}
    bundle_start.main([], environ=standby, data=data, routes_file=none, secret_file=secret, start=start)
    assert "reads no mailbox, sends nothing" in (data / "standby").read_text(encoding="utf-8")
    assert "starts in standby" in capsys.readouterr().out
    (data / "standby").write_text("kept\n", encoding="utf-8")
    bundle_start.main([], environ=standby, data=data, routes_file=none, secret_file=secret, start=start)
    assert (data / "standby").read_text(encoding="utf-8") == "kept\n"  # one already there is kept
    assert all(options_of(argv)["--standby-file"] == str(data / "standby") for argv in started)


# ---------------------------------------------------------------- the config folder (ADR-047 slice 2)

MODELS = "chat: http://model:8080\n"  # the bundle's own model service


def started(*_args: Any, **_kwargs: Any) -> int:
    return 0


@pytest.fixture
def config(tmp_path: Path) -> Path:
    """/data/config with a few of the server's lists (all made up here)."""
    folder = tmp_path / "config"
    folder.mkdir()
    (folder / "uptime.yaml").write_text("{}", encoding="utf-8")
    (folder / "keys.yaml").write_text("[]", encoding="utf-8")
    (folder / "briefs").mkdir()
    (folder / "model-hosts.yaml").write_text(MODELS, encoding="utf-8")
    return folder


def test_the_config_folder_is_handed_on_as_our_server_hands_it_on(
    tmp_path: Path, config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = plan(ENV, tmp_path, ROUTES)
    options = options_of(argv)
    assert options["--uptime"] == str(config / "uptime.yaml")
    assert options["--keys"] == str(config / "keys.yaml")
    assert options["--briefs"] == str(config / "briefs")
    assert options["--model-url"] == "http://model:8080"
    assert "--meaning" in argv
    assert "--supabase" not in options
    out = capsys.readouterr().out
    assert "found uptime.yaml, keys.yaml, briefs/, model-hosts.yaml;" in out
    assert "not there (skipped): supabase.yaml, healthchecks.yaml" in out
    ns = dashboard._parser().parse_args(argv)  # the dashboard understands every option it is handed
    assert ns.model_url == "http://model:8080"
    assert ns.briefs == config / "briefs"


def test_the_bundle_and_our_server_read_one_config_folder_the_same_way(tmp_path: Path, config: Path) -> None:
    (config / "fixes.yaml").write_text("{}", encoding="utf-8")
    bundle = plan(ENV, tmp_path, ROUTES)
    creds = {"postgres_password": "made-up", "vault_key": "made-up"}
    server, _env = server_core.plan(creds, tmp_path / "vault.key", config, send=False)
    shared = config_folder.options(config, tmp_path / "docs-root", left_out=print)
    assert "--fixes" in shared
    for argv in (bundle, server):
        assert " ".join(shared) in " ".join(argv)
        assert " ".join(config_folder.service_key_options()) in " ".join(argv)


def test_no_config_folder_says_all_lists_are_optional(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = plan(ENV, tmp_path, ROUTES)
    assert "--uptime" not in argv
    assert "no config folder at" in capsys.readouterr().out


def test_an_empty_config_folder_says_nothing_was_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "config").mkdir()
    plan(ENV, tmp_path, ROUTES)
    out = capsys.readouterr().out
    assert "found nothing;" in out
    assert "not there (skipped): uptime.yaml" in out


def test_a_full_config_folder_says_nothing_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "config"
    folder.mkdir()
    for name in config_folder.EVERYTHING:
        if name.endswith("/"):
            (folder / name).mkdir()
        else:
            (folder / name).write_text("", encoding="utf-8")
    (folder / "model-hosts.yaml").write_text(MODELS, encoding="utf-8")
    (folder / "otel.txt").write_text("endpoint=https://otlp.example.com\nuser=1\n", encoding="utf-8")
    plan(ENV, tmp_path, ROUTES)
    assert "not there (skipped): nothing." in capsys.readouterr().out


def test_a_list_that_needs_a_key_names_it_for_the_vault_and_one_without_its_folder_says_so(
    tmp_path: Path, config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (config / "otel.txt").write_text("endpoint=https://otlp.example.com\nuser=1\n", encoding="utf-8")
    (config / "slo.yaml").write_text("", encoding="utf-8")
    (config / "company-knowledge.yaml").write_text("{}", encoding="utf-8")
    argv = plan(ENV, tmp_path, ROUTES)
    assert not {"--company-knowledge", "--checker-db"} & set(argv)
    out = capsys.readouterr().out
    assert str(tmp_path / "docs-root") in out  # our own documents are read from the data volume
    # The traces token and the service keys are named: the dashboard reads them from the vault at start.
    named = options_of(argv)
    assert (named["--otel-token-env"], named["--otel-endpoint"], named["--otel-user"]) == (
        "GRAFANA_WRITE_TOKEN_AGENTZAAHEEN",
        "https://otlp.example.com",
        "1",
    )
    assert named["--exa-key-env"] == "EXA_API_KEY_AGENTZAAHEEN"
    assert named["--tavily-key-env"] == "TAVILY_API_KEY_AGENTZAAHEEN"
    assert named["--healthchecks-key-env"] == "HEALTHCHECKS_READ_KEY_AGENTZAAHEEN"
    # The SLO list names the D1 key: the dashboard reads it (and the checker's id) from the vault.
    assert options_of(argv)["--checker-db-key-env"] == "CLOUDFLARE_D1_READ_TOKEN_AGENTZAAHEEN"
    (config / "checker-db.txt").write_text("a/b\n", encoding="utf-8")
    (tmp_path / "docs-root").mkdir()
    options = options_of(plan(ENV, tmp_path, ROUTES))
    assert options["--company-root"] == str(tmp_path / "docs-root")
    assert options["--slo"] == str(config / "slo.yaml")
    assert options["--checker-db"] == "a/b"  # the file wins over an id saved on the page


def test_a_broken_list_stops_the_start_and_says_what_to_fix(
    tmp_path: Path, config: Path, secret: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (config / "model-hosts.yaml").write_text("embed: http://model:8080\n", encoding="utf-8")
    with pytest.raises(NotReadyError, match="must name chat"):
        plan(ENV, tmp_path, ROUTES)
    code = bundle_start.main(
        [], environ=ENV, data=tmp_path, routes_file=tmp_path / "none", secret_file=secret, start=started
    )
    assert code == 1
    assert "bundle: not started:" in capsys.readouterr().out


def test_the_start_makes_the_config_folder_in_the_data_volume(tmp_path: Path, secret: Path) -> None:
    data = tmp_path / "data"
    bundle_start.main(
        [], environ=ENV, data=data, routes_file=tmp_path / "none", secret_file=secret, start=started
    )
    assert (data / "config").is_dir()
    if os.name == "posix":
        assert (data / "config").stat().st_mode & 0o777 == 0o700


def test_the_phone_switch_is_off_unless_env_says_1(tmp_path: Path) -> None:
    assert "--ntfy-topic-env" not in plan(ENV, tmp_path, ROUTES)
    for odd in ("0", "yes", "true", ""):
        assert "--ntfy-topic-env" not in plan({**ENV, "AGENTZAAHEEN_SEND": odd}, tmp_path, ROUTES)
    # On, both are named with no key handed in: the dashboard reads them from the vault (ADR-047 slice 2).
    options = options_of(plan({**ENV, "AGENTZAAHEEN_SEND": "1"}, tmp_path, ROUTES))
    assert options["--ntfy-topic-env"] == "AGENTZAAHEEN_NTFY_TOPIC"
    assert options["--briefing-ping-env"] == "AGENTZAAHEEN_BRIEFING_PING_URL"


def test_the_start_says_whether_the_phone_is_on(
    tmp_path: Path, secret: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(env: dict[str, str]) -> str:
        bundle_start.main(
            [], environ=env, data=tmp_path, routes_file=tmp_path / "none", secret_file=secret, start=started
        )
        return capsys.readouterr().out

    assert "phone off (set AGENTZAAHEEN_SEND=1 in .env" in run(ENV)
    assert "phone on (AGENTZAAHEEN_SEND=1): alerts and the briefing use" in run(
        {**ENV, "AGENTZAAHEEN_SEND": "1"}
    )
