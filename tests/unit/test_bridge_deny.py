"""The Folder Bridge's deny-list: secrets and private data are never read (ADR-040, ADR-SEC-012, F18 1a)."""

from __future__ import annotations

import pytest

from agentzaaheen.core.bridge import BLOCKED_FOLDERS, BLOCKED_NAMES, DenyList, own_patterns

DEFAULT = DenyList()


def _example(pattern: str) -> str:
    return pattern.replace("*", "x")


@pytest.mark.parametrize("pattern", BLOCKED_NAMES)
def test_every_default_name_is_blocked_at_any_depth_and_case(pattern: str) -> None:
    name = _example(pattern)
    assert DEFAULT.blocked(name)
    assert DEFAULT.blocked(f"a/b/{name}")
    assert DEFAULT.blocked(f"A/{name.upper()}")


@pytest.mark.parametrize("folder", sorted(BLOCKED_FOLDERS))
def test_everything_inside_a_blocked_folder_is_blocked(folder: str) -> None:
    assert DEFAULT.blocked(folder)
    assert DEFAULT.blocked(f"{folder}/readme.md")
    assert DEFAULT.blocked(f"x/{folder.upper()}/deep/notes.txt")


@pytest.mark.parametrize(
    "name",
    [
        ".env",
        ".env.example",
        ".ENV.local",
        "server.pem",
        "id_rsa",
        "id_ed25519.pub",
        "a.token",
        "auth.json",
        "app.sqlite3",
        "data.db",
        "Thumbs.db",
        "desktop.ini",
        "credentials.csv",
        "wallet.dat",
        ".git-credentials",
        ".config/gcloud/creds.txt",
        "backup.bak",
        "mail.pst",
    ],
)
def test_named_examples_are_blocked(name: str) -> None:
    assert DEFAULT.blocked(name)


@pytest.mark.parametrize(
    "name",
    ["my.env.txt", "readme.md", "src/main.py", "docs/keys-guide.md", "notes.txt", "", "config/app.yaml"],
)
def test_ordinary_names_are_not_blocked(name: str) -> None:
    assert not DEFAULT.blocked(name)


def test_backslashes_count_as_separators() -> None:
    assert DEFAULT.blocked("a\\.ssh\\config")


def test_the_chairmans_own_patterns_come_on_top() -> None:
    mine = DenyList(own=("*.CSV", "private*"))
    assert mine.own == ("*.csv", "private*")
    assert mine.blocked("export/customers.csv")
    assert mine.blocked("Private-notes/a.md")
    assert not DEFAULT.blocked("export/customers.csv")


@pytest.mark.parametrize("bad", ["*", "*.*", "?", "../x", "a/b", "C:\\x", "x" * 65, ""])
def test_own_patterns_that_name_everything_or_a_path_are_refused(bad: str) -> None:
    with pytest.raises(ValueError, match="names files"):
        own_patterns([bad])


def test_unblocking_lifts_one_files_own_name_only() -> None:
    lifted = DenyList(unblocked=frozenset({"Config/.ENV.example"}))
    assert not lifted.blocked("config/.env.example")
    assert lifted.blocked("config/.env")
    assert lifted.blocked("other/.env.example")


def test_unblocking_never_lifts_a_blocked_folder_above() -> None:
    lifted = DenyList(unblocked=frozenset({".ssh/config", "secrets/readme.md"}))
    assert lifted.blocked(".ssh/config")
    assert lifted.blocked("secrets/readme.md")


def test_unblocking_a_folder_name_does_not_open_its_contents() -> None:
    lifted = DenyList(unblocked=frozenset({"secrets"}))
    assert lifted.blocked("secrets/a.txt")
