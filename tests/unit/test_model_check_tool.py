"""``tools.model_check``: the Test from the command line (ADR-046 slice 3).

A dry run by address writes nothing and sends no key; a saved host is tested by its label (faked here;
the real database is in ``tests/integration/test_model_test.py``). Only our own wording, codes and
numbers are printed: never the host's answer, a body, a key or the names the host gave its models.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.policy.model_routes import PASSED
from agentzaaheen.core.policy.model_test import REFUSED_SMALL_CONTEXT, WARN_CONTEXT_SMALL, HostTestReport
from agentzaaheen.core.sdk import SourceError
from tests.integration.conftest import run
from tools import model_check, vault_key

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
CANARY = "secret-answer-words"


async def lan(host: str) -> Sequence[str]:
    return ["172.18.0.4"]


def ollama(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/v1/models":
        return httpx.Response(200, json={"data": [{"id": "qwen3:8b"}, {"id": CANARY}]})
    if path == "/api/show":
        return httpx.Response(200, json={"model_info": {"qwen3.context_length": 12288}})
    if path == "/v1/chat/completions":
        return httpx.Response(200, json={"model": CANARY, "choices": [{"message": {"content": CANARY}}]})
    if path == "/v1/embeddings":
        return httpx.Response(200, json={"data": [{"embedding": [0.1] * 1024}]})
    if path == "/search":
        return httpx.Response(200, json={"results": [{"title": CANARY}]})
    return httpx.Response(404, text=CANARY)


def check(argv: list[str], **kw: Any) -> int:
    kw.setdefault("transport", httpx.MockTransport(ollama))
    kw.setdefault("resolver", lan)
    kw.setdefault("clock", lambda: NOW)
    return model_check.main(argv, **kw)


def test_a_dry_run_tests_an_address_and_keeps_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    code = check(["--url", "http://ollama:11434", "--model", "qwen3:8b", "--uses", "chat,embed,search"])
    out = capsys.readouterr().out
    assert code == 0
    assert out.splitlines() == [
        "model-check: the model host passed.",
        "  Models listed: 2",
        "  Context: 12288 tokens (from ollama)",
        "  Completion: answered (the model's name is kept, never shown or logged)",
        "  Meaning size: 1024 numbers",
        "  Search: answered with 1 results",
        "  Warning: model_host.warn_ollama_window",
        f"  Warning: {WARN_CONTEXT_SMALL}",
        "  Dry run: nothing was kept.",
    ]
    assert CANARY not in out


def test_a_dry_run_of_a_search_engine_needs_no_model(capsys: pytest.CaptureFixture[str]) -> None:
    assert check(["--url", "http://searxng:8080", "--kind", "searxng"]) == 0
    assert "Search: answered with 1 results" in capsys.readouterr().out


def test_a_dry_run_of_a_model_host_needs_its_model_name(capsys: pytest.CaptureFixture[str]) -> None:
    assert check(["--url", "http://ollama:11434"]) == 2
    assert "--model is needed" in capsys.readouterr().out


def test_an_address_outside_the_rules_fails_with_its_code(capsys: pytest.CaptureFixture[str]) -> None:
    assert check(["--url", "http://ollama:11434/v1/secret", "--model", "qwen3:8b"]) == 1
    out = capsys.readouterr().out
    assert out.splitlines()[0] == (
        "model-check: the model host did not pass: model_host.refused_address at the address step "
        "(net.blocked)."
    )
    assert "secret" not in out


def test_uses_are_checked(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        check(["--url", "http://ollama:11434", "--model", "x", "--uses", "chat,dance"])
    with pytest.raises(SystemExit):
        check(["--url", "http://ollama:11434", "--model", "x", "--uses", ","])


# ---------------------------------------------------------------- by label


async def _no_db() -> SecretStr | None:
    return None


async def _a_db() -> SecretStr | None:
    return SecretStr("postgresql://pretend@127.0.0.1:1/none")


def test_by_label_needs_the_vault(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check(["--label", "local-gemma"], key_file=tmp_path / "missing.key", prepare=_a_db) == 1
    assert "could not run, not a pass" in capsys.readouterr().out


@pytest.fixture
def key_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(vault_key, "load_keyring", lambda path: object())
    return tmp_path / "vault.key"


def test_by_label_needs_the_database(key_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check(["--label", "local-gemma"], key_file=key_file, prepare=_no_db) == 1
    assert "laptop database is not running" in capsys.readouterr().out


def _found(result: tuple[HostTestReport, bool] | None) -> Any:
    async def fake(*args: object, **kw: object) -> tuple[HostTestReport, bool] | None:
        return result

    return fake


def test_by_label_a_label_nobody_has_is_said_without_echoing_it(
    key_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(model_check, "check_label", _found(None))
    assert check(["--label", "no-such-host"], key_file=key_file, prepare=_a_db) == 1
    out = capsys.readouterr().out
    assert "no model host that is not removed has that label" in out
    assert "no-such-host" not in out


def test_by_label_the_result_is_kept_or_the_last_one_stands(
    key_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    passed = HostTestReport("local-gemma", "llm.example.com", PASSED, "done", tested_at=NOW)
    monkeypatch.setattr(model_check, "check_label", _found((passed, True)))
    assert check(["--label", "local-gemma"], key_file=key_file, prepare=_a_db) == 0
    assert capsys.readouterr().out.splitlines() == [
        "model-check: the model host passed.",
        "  The result is kept with the host.",
    ]
    outage = HostTestReport(
        "local-gemma", "llm.example.com", "model_host.refused_unavailable", "completion", "net.timeout"
    )
    monkeypatch.setattr(model_check, "check_label", _found((outage, False)))
    assert check(["--label", "local-gemma"], key_file=key_file, prepare=_a_db) == 1
    assert capsys.readouterr().out.splitlines() == [
        "model-check: the model host did not pass: model_host.refused_unavailable at the completion step "
        "(net.timeout).",
        "  The result was not kept: the host's last result stands.",
    ]


def test_report_lines_with_a_status_and_no_code() -> None:
    small = HostTestReport(
        "x", "h", REFUSED_SMALL_CONTEXT, "context", context_tokens=4096, context_from="props"
    )
    assert model_check.report_lines(small, kept=True)[:2] == [
        f"model-check: the model host did not pass: {REFUSED_SMALL_CONTEXT} at the context step.",
        "  Context: 4096 tokens (from props)",
    ]
    auth = HostTestReport("x", "h", "model_host.refused_auth", "completion", "net.auth", 401)
    assert model_check.report_lines(auth, kept=True)[0].endswith("(net.auth, http 401).")


def test_the_vault_slots_fail_closed_without_a_master_key() -> None:
    class Db:
        def scoped(self, tenant: object, workspace: object = None) -> object:
            return (tenant, workspace)

    slots = model_check.VaultSlots(Db(), None)  # type: ignore[arg-type]  # a fake database
    with pytest.raises(SourceError):
        run(slots.server_token())
    with pytest.raises(SourceError):
        run(slots.model_key())
