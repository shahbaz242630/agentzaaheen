"""``tools.chat_probe``: one question to the chat's model with the chat's own prompt (session 58).

The model, the database and the vault are faked: the probe must build the chat's exact prompt, print
the tool block and answer, never run or act on anything, and say plainly why it could not ask.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import SecretStr

from agentzaaheen.core.llm_gateway.tools import ACT_NOW
from agentzaaheen.core.store import Database
from tools import bundle_start, chat_probe, vault_key

NOW = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)


def clock() -> datetime:
    return NOW


def test_the_prompt_is_the_chats_own_with_every_acting_tool_and_the_rule_last() -> None:
    messages = chat_probe.probe_messages(
        "switch off the analytics agent in Zaaheen", "Project: Zaaheen", clock
    )
    system = messages[0]["content"]
    for name in ("load_skill", "switch_agent", "add_agent", "set_agent_cap", "mark_email"):
        assert f"- {name}" in system
    assert system.rstrip().endswith("```")
    assert ACT_NOW in system
    assert messages[1]["content"].startswith("<facts>\nProject: Zaaheen")
    assert messages[-1]["content"] == "Question: switch off the analytics agent in Zaaheen"


def test_a_skill_the_chat_would_open_itself_is_opened_and_said(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    messages = chat_probe.probe_messages("Why did Zaaheen's latest build fail?", "Project: Zaaheen", clock)
    assert messages[-3]["content"] == "Question: Why did Zaaheen's latest build fail?"
    assert messages[-2]["content"] == "```tool\nname: load_skill\narg: triage-failing-build\n```"
    assert "# Triage a failing build" in messages[-1]["content"]
    out = tmp_path / "m.json"
    assert (
        chat_probe.main(["--question", "Is Zaaheen meeting its SLOs?", "--dump", str(out)], clock=clock) == 0
    )
    said = capsys.readouterr().out
    assert said.startswith(
        "chat-probe: the chat opens check-slo itself (load_skill, by its trigger phrases)."
    )


def test_reply_lines_show_the_block_and_the_answer() -> None:
    lines = chat_probe.reply_lines("```tool\nname: switch_agent\narg: Zaaheen/analytics/off\n```", 12.4)
    assert lines == [
        "chat-probe: answered in 12 s.",
        "  Tool block: name='switch_agent' arg='Zaaheen/analytics/off'",
        "  Answer text:",
        "    (empty)",
    ]
    lines = chat_probe.reply_lines("No.\nNothing to do.", 1.0)
    assert lines[1:] == ["  Tool block: none", "  Answer text:", "    No.", "    Nothing to do."]


def test_dump_writes_the_messages_and_asks_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    facts = tmp_path / "facts.txt"
    facts.write_text("Project: Shop; health good", encoding="utf-8")
    out = tmp_path / "m.json"
    code = chat_probe.main(["--question", "hi", "--facts-file", str(facts), "--dump", str(out)], clock=clock)
    assert code == 0
    messages = json.loads(out.read_text(encoding="utf-8"))
    assert "Project: Shop" in messages[1]["content"]
    assert capsys.readouterr().out.startswith(f"chat-probe: wrote {len(messages)} messages")


def test_a_messages_file_must_be_a_list_of_role_and_content(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for text in ("not json", json.dumps({"role": "user"}), json.dumps([{"role": "user", "content": 3}])):
        bad = tmp_path / "bad.json"
        bad.write_text(text, encoding="utf-8")
        assert chat_probe.main(["--messages", str(bad)]) == 2
        assert "not a JSON list" in capsys.readouterr().out
    assert chat_probe.main(["--messages", str(tmp_path / "missing.json")]) == 2


def test_it_needs_the_vault(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert chat_probe.main(["--question", "hi"], key_file=tmp_path / "missing.key", clock=clock) == 1
    assert "the vault cannot open the host's key" in capsys.readouterr().out


@pytest.fixture
def key_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(vault_key, "load_keyring", lambda path: object())
    return tmp_path / "vault.key"


async def _no_db() -> SecretStr | None:
    return None


async def _a_db() -> SecretStr | None:
    return SecretStr("postgresql://pretend@127.0.0.1:1/none")


def test_it_needs_the_database(key_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert chat_probe.main(["--question", "hi"], key_file=key_file, prepare=_no_db, clock=clock) == 1
    assert "the database is not running" in capsys.readouterr().out


def test_in_the_bundle_it_uses_the_bundles_database(
    key_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = tmp_path / "db_password"
    secret.write_text("pw", encoding="utf-8")
    seen: list[str] = []

    async def set_up(admin: str) -> SecretStr:
        seen.append(admin)
        return SecretStr("postgresql://app@db/agentzaaheen")

    async def ask(*args: object, **kw: object) -> list[str] | None:
        return ["chat-probe: answered in 1 s."]

    monkeypatch.setattr(chat_probe, "ask", ask)
    code = chat_probe.main(
        ["--question", "hi", "--bundle"],
        key_file=key_file,
        set_up=set_up,
        environ={},
        secret_file=secret,
        clock=clock,
    )
    assert code == 0
    assert len(seen) == 1
    assert capsys.readouterr().out == "chat-probe: answered in 1 s.\n"


def test_in_the_bundle_a_missing_secret_is_said(
    key_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = chat_probe.main(
        ["--question", "hi", "--bundle"], key_file=key_file, environ={}, secret_file=tmp_path / "none"
    )
    assert code == 1
    assert "chat-probe: not started:" in capsys.readouterr().out


@dataclass
class Row:
    label: str
    removed_at: object = None


class FakeDb:
    closed = False

    def scoped(self, tenant: object, workspace: object = None) -> object:
        return (tenant, workspace)

    async def close(self) -> None:
        FakeDb.closed = True


class FakeClient:
    def __init__(self) -> None:
        self.sent: list[Sequence[Mapping[str, str]]] = []

    async def chat(
        self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
    ) -> str:
        self.sent.append(messages)
        return "```tool\nname: switch_agent (asks first)\narg: Zaaheen/analytics/off\n```"


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> FakeClient:
    client = FakeClient()

    async def open_db(settings: object) -> FakeDb:
        return FakeDb()

    class Rows:
        def __init__(self, db: object) -> None:
            pass

        async def hosts(self) -> list[Row]:
            return [Row("gone", removed_at=NOW), Row("local-gemma")]

    monkeypatch.setattr(Database, "open", open_db)
    monkeypatch.setattr(chat_probe, "ModelHostRows", Rows)
    monkeypatch.setattr(chat_probe, "host_from_row", lambda row: row)
    monkeypatch.setattr(chat_probe, "model_client", lambda *a, **kw: client)
    return client


def test_it_asks_the_saved_host_as_often_as_told_and_closes_the_database(
    key_file: Path, fakes: FakeClient, capsys: pytest.CaptureFixture[str]
) -> None:
    FakeDb.closed = False
    code = chat_probe.main(
        ["--question", "switch off the analytics agent in Zaaheen", "--repeat", "2"],
        key_file=key_file,
        prepare=_a_db,
        clock=clock,
    )
    assert code == 0
    assert len(fakes.sent) == 2
    assert FakeDb.closed
    out = capsys.readouterr().out
    assert out.count("Tool block: name='switch_agent' arg='Zaaheen/analytics/off'") == 2


def test_a_label_nobody_has_is_said(
    key_file: Path, fakes: FakeClient, capsys: pytest.CaptureFixture[str]
) -> None:
    code = chat_probe.main(
        ["--question", "hi", "--label", "gone"], key_file=key_file, prepare=_a_db, clock=clock
    )
    assert code == 1
    assert "no model host that is not removed has that label" in capsys.readouterr().out
    assert fakes.sent == []


def test_the_bundle_paths_are_the_bundles() -> None:
    assert chat_probe.BUNDLE_VAULT_KEY == bundle_start.DATA / "keys" / "vault.key"
    assert "Analytics (role analytics): on" in chat_probe.SAMPLE_FACTS  # counts and made-up names only
