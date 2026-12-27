"""Starting it: settings, secret files, and the scripted model that can never pass for Claude."""

from __future__ import annotations

import runpy
import time
from functools import partial
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from desk import main as module
from desk.api import create_app
from desk.config import SecretMissingError, Settings, load_settings, read_key, read_logins
from desk.fake_model import FakeClaude
from desk.main import build, main
from tests.customer_desk.world import HEADERS

LOCAL = "http://localhost:8770"


def test_the_settings_file(tmp_path: Path) -> None:
    file = tmp_path / "desk.yaml"
    file.write_text("day_usd: 55\n", encoding="utf-8")
    assert load_settings(file).day_usd == 55
    file.write_text("", encoding="utf-8")
    assert load_settings(file) == load_settings(None) == Settings()


@pytest.mark.parametrize(
    "bad",
    [
        {"unknown": 1}, {"day_usd": 0}, {"day_usd": -1}, {"site": "https://a.test/path"}, {"site": "ftp://a.test"},
        {"site": "http://a.test"}, {"site": "https://"},
    ],
)  # fmt: skip
def test_a_wrong_setting_is_refused(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate(bad)


def test_the_secret_files(tmp_path: Path) -> None:
    file = tmp_path / "one"
    settings = Settings(key_file=file, login_file=file)
    for held in (None, "", " \n", "only one line"):
        if held is not None:
            file.write_text(held, encoding="utf-8")
        with pytest.raises(SecretMissingError) as caught:
            read_logins(settings)
        assert str(caught.value) == "secret.missing"
    file.write_text("  the name \n the password\n", encoding="utf-8")
    [(name, password)] = read_logins(settings)
    assert (name.get_secret_value(), password.get_secret_value()) == ("the name", "the password")
    file.write_text("the-key\n", encoding="utf-8")
    assert read_key(settings).get_secret_value() == "the-key"
    assert "the-key" not in repr(read_key(settings))


def test_the_scripted_model_shows_the_whole_story_and_says_it_is_scripted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "FakeClaude", lambda: FakeClaude(0.0))
    monkeypatch.setattr(module, "create_app", partial(create_app, first_page=True))
    settings = Settings(database=tmp_path / "d.sqlite3", login_file=tmp_path / "none")
    with TestClient(
        build(settings, fake_model=True), base_url=LOCAL, headers={**HEADERS, "Origin": LOCAL}
    ) as http:
        assert http.get("/api/session").json() == {"required": True, "signed_in": False}
        answer = http.post("/api/session", json={"username": "demo", "password": "demo"})
        assert answer.status_code == 204
        token = answer.headers["set-cookie"].split(";")[
            0
        ]  # a browser accepts it at localhost; this client not
        http.headers["Cookie"] = token
        for text in ("What colours are the lamps?", "Thank you, all is well"):
            http.post("/api/emails", json={"from_name": "a", "subject": "Hello", "body": text})
        assert http.post("/api/setup/skip", json={}).status_code == 204
        assert http.post("/api/run", json={}).status_code == 202
        while (desk := http.get("/api/desk").json())["running"]:
            time.sleep(0.01)
        assert desk["fake_model"] is True
        states = {e["subject"]: (e["level"], e["state"]) for e in desk["emails"] if e["source"] == "sample"}
        assert states == {
            "Can my delivery come on another day?": ("L2", "needs_approval"),
            "Wrong size, sorry": ("L2", "needs_approval"),
            "Our new bank details": ("L4", "needs_owner"),
            "Sending the lamp back": ("L2", "needs_approval"),
            "This month: stronger boxes": ("L0", "no_reply"),
            "A present for my aunt": ("L2", "needs_approval"),
            "Where is DR-1042?": ("L2", "needs_approval"),
            "Paper tape for your parcels": ("L0", "no_reply"),
            "Quotation for 200 ceramic bowls": ("L3", "needs_approval"),
            "Tissue paper in new colours": ("L0", "no_reply"),
        }
        first = desk["emails"][0]
        bulk = next(e for e in desk["emails"] if e["subject"] == "Quotation for 200 ceramic bowls")
        assert first["level"] in {"L3", "L4"}
        assert any("needs an answer by" in why for why in bulk["why"])
        assert (bulk["proposal"]["action"], len(bulk["proposal"]["facts"])) == (None, 2)
        actions = {
            e["proposal"]["action"]["kind"] for e in desk["emails"] if (e["proposal"] or {}).get("action")
        }
        assert actions == {"change_delivery_day", "change_size", "open_return"}
    assert (tmp_path / "d.fake.sqlite3").exists()
    assert not (tmp_path / "d.sqlite3").exists()


def test_the_real_app_does_not_start_without_its_secrets(tmp_path: Path) -> None:
    key, login = tmp_path / "k", tmp_path / "l"
    settings = Settings(database=tmp_path / "d.sqlite3", key_file=key, login_file=login)
    with pytest.raises(SecretMissingError):
        build(settings, fake_model=False)
    key.write_text("k", encoding="utf-8")
    with pytest.raises(SecretMissingError):
        build(settings, fake_model=False)
    login.write_text("a\nb", encoding="utf-8")
    with TestClient(build(settings, fake_model=False), base_url=LOCAL) as http:
        assert http.get("/api/session").json() == {"required": True, "signed_in": False}


def test_the_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[dict[str, object]] = []
    monkeypatch.setattr("desk.main.uvicorn.run", lambda _app, **how: started.append(how))
    public, local, broken = (tmp_path / name for name in ("public", "local", "broken"))
    public.write_text("site: https://desk.test\n", encoding="utf-8")
    base = (
        f"database: '{(tmp_path / 'd.sqlite3').as_posix()}'\nkey_file: '{(tmp_path / 'none').as_posix()}'\n"
    )
    local.write_text(f"{base}port: 9\n", encoding="utf-8")
    broken.write_text("nonsense: 1\n", encoding="utf-8")
    assert main(["--config", str(broken)]) == 2
    assert main(["--config", str(public), "--fake-model"]) == 2
    assert main(["--config", str(local)]) == 2
    assert started == []
    assert main(["--config", str(local), "--fake-model"]) == 0
    assert started[0] == {
        "host": "127.0.0.1", "port": 9, "access_log": False, "server_header": False, "proxy_headers": False,
        "timeout_graceful_shutdown": 2, "backlog": 128, "timeout_keep_alive": 180,
    }  # fmt: skip
    assert "SCRIPTED MODEL, not Claude" in capsys.readouterr().err
    assert main(["--config", str(local), "--health"]) == 1  # nothing listens there


def test_the_health_check_reads_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    class Well:
        status = 204

        def __enter__(self) -> Well:
            return self

        def __exit__(self, *_: object) -> None:
            return None

    monkeypatch.setattr("desk.main.urllib.request.urlopen", lambda *_, **__: Well())
    assert main(["--health"]) == 0


def test_it_runs_as_a_module(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["desk", "--config", "no-such-file"])
    monkeypatch.delitem(__import__("sys").modules, "desk.main")
    with pytest.raises(SystemExit) as stopped:
        runpy.run_module("desk.main", run_name="__main__")
    assert stopped.value.code == 2
