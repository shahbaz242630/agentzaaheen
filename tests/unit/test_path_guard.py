from __future__ import annotations

import pytest

from tools import path_guard


@pytest.mark.parametrize(
    "path",
    [
        "src/agentzaaheen/__init__.py",
        "src/agentzaaheen/core/sdk/models.py",
        "src/agentzaaheen/py.typed",
        "tests/unit/test_sdk_models.py",
        "tools/path_guard.py",
        "src/agentzaaheen/plugins/agents/support/prompt.md",
        "src/agentzaaheen/plugins/skills/triage/SKILL.md",
        "src/agentzaaheen/plugins/connectors/paddle/plugin.yaml",
        "pyproject.toml",
        "uv.lock",
        ".python-version",
        ".github/workflows/ci.yml",
        "./pyproject.toml",
        "src\\agentzaaheen\\core\\sdk\\models.py",
        "apps/dashboard/index.html",
        "apps/dashboard/package-lock.json",
        "apps/dashboard/.npmrc",
        "apps/dashboard/src/App.tsx",
        "apps/dashboard/src/components/ChatPanel.tsx",
        "apps/dashboard/src/index.css",
        "apps/dashboard/src/contract/sample.json",
        "apps/dashboard/public/favicon.svg",
        "apps/dashboard/public/theme-boot.js",
        "apps/customer-desk/desk/agent.py",
        "apps/customer-desk/deploy/compose.yaml",
        "apps/customer-desk/web/index.html",
        "apps/customer-desk/web/js/main.js",
        "apps/customer-desk/web/fonts/karla-400.woff2",
        "apps/customer-desk/web/fonts/karla-OFL.txt",
        "apps/customer-desk/web-dev/page.test.mjs",
        "deploy/Dockerfile",
        "deploy/compose.yaml",
        "deploy/README.md",
        "deploy/install.sh",
        "deploy/install.ps1",
        "deploy/backup.ps1",
        "deploy/test-restore.ps1",
    ],
)
def test_code_is_allowed(path: str) -> None:
    assert path_guard.check([path]) == []


@pytest.mark.parametrize(
    "path",
    [
        # documentation and admin material (ADR-014)
        "README.md",
        "docs/02-PRD.md",
        "HANDOFF.md",
        "research/03-market.md",
        "runbooks/site-down.md",
        "src/agentzaaheen/core/README.md",
        "src/agentzaaheen/plugins/agents/support/notes.md",
        "architecture.html",
        "plan.pdf",
        # secrets
        ".env",
        ".env.production",
        "src/agentzaaheen/core/vault/master.key",
        "deploy/tls.pem",
        "AuthKey_ABC123.p8",
        # real configs
        "projects/zaaheen/project.yaml",
        "src/agentzaaheen/plugins/connectors/paddle/config.yaml",
        # anything unknown
        "random.txt",
        ".github/workflows/ci.yaml.bak",
        "src/agentzaaheen/plugins/agents/support/extra/prompt.md",
        # the dashboard: build output, notes and stray data stay out
        "apps/dashboard/dist/index.html",
        "apps/dashboard/dist/assets/index.js",
        "apps/dashboard/README.md",
        "apps/dashboard/src/notes.md",
        "apps/dashboard/src/data/customers.json",
        "apps/dashboard/node_modules/react/index.js",
        "apps/dashboard/.env",
        # the self-host bundle: its settings, backups and anything not named stay out
        "apps/customer-desk/README.md",
        "apps/customer-desk/deploy/secrets/desk_claude_key",
        "apps/customer-desk/deploy/secrets/desk_login",
        "apps/customer-desk/deploy/.env",
        "apps/customer-desk/deploy/notes.txt",
        "apps/customer-desk/desk/prices.csv",
        "apps/customer-desk/desk/sub/agent.py",
        "apps/customer-desk/web/owners.html",
        "apps/customer-desk/web/fonts/notes.txt",
        "apps/customer-desk/web/fonts/schibsted-grotesk-OFL.txt",
        "apps/customer-desk/web/js/customers.json",
        "deploy/.env",
        "deploy/.env.new",
        "deploy/secrets/db_password",
        "deploy/secrets/db_password.new",
        "deploy/notes.md",
        "deploy/agentzaaheen-backup-2026-01-01-120000.age",
        "deploy/extra.sh",
        "deploy/sub/install.sh",
    ],
)
def test_everything_else_is_rejected(path: str) -> None:
    assert path_guard.check([path]) == [path.replace("\\", "/")]


def test_mixed_list_reports_only_bad_paths() -> None:
    assert path_guard.check(["pyproject.toml", "docs/BRD.md", "", "src/agentzaaheen/x.py"]) == ["docs/BRD.md"]


def test_cli_exit_codes(capsys: pytest.CaptureFixture[str]) -> None:
    assert path_guard.main(["pyproject.toml"]) == 0
    assert path_guard.main(["pyproject.toml", "docs/PRD.md"]) == 1
    out = capsys.readouterr().out
    assert "docs/PRD.md" in out
    assert "code only" in out


class _FakeCompleted:
    def __init__(self, stdout: str) -> None:
        self.stdout = stdout


def test_staged_and_tracked_modes_ask_git(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_: object) -> _FakeCompleted:
        calls.append(argv)
        return _FakeCompleted("pyproject.toml\n\nsrc/agentzaaheen/a.py\n")

    monkeypatch.setattr("tools.path_guard.subprocess.run", fake_run)
    assert path_guard.main(["--staged"]) == 0
    assert path_guard.main(["--tracked"]) == 0
    assert calls[0][:2] == ["git", "diff"]
    assert calls[1] == ["git", "ls-files"]
