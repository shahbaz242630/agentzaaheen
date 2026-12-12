"""The vault's master key on this laptop: make it once, and find the sealed slots that use it.

Commands:
    make-key        create the master key file (once; refuses to overwrite)

The master key file unlocks every key sealed in the laptop database. It lives
outside the repository and outside the database (``KEY_FILE``). **Keep one
copy off the laptop** (the Chairman's choice, 25 Oct 2026: his OneDrive
Personal Vault): without it, a lost laptop means pasting every key again.
Never put it anywhere else, and never next to a copy of the database.

Usage:
    uv run python -m tools.vault_key make-key
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

from agentzaaheen.core.broker import SealedSlot
from agentzaaheen.core.policy import (
    alert_keys,
    claude_key,
    custom_mcp,
    model_host_control,
    model_key,
    server_token,
    service_keys,
)
from agentzaaheen.core.store import Database
from agentzaaheen.core.vault import CredentialSlot, Keyring, VaultError, load_master_key
from tools.laptop_db import INSTALL_WORKSPACE, LAPTOP_TENANT
from tools.name_prints import make_key

KEY_ID = "vault-1"
KEY_FILE = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Agent Zaaheen" / "keys" / "vault.key"
# The Claude key is shared by every project, so it lives in Agent Zaaheen's own workspace.
CLAUDE_WORKSPACE = INSTALL_WORKSPACE.workspace_id


def load_keyring(path: Path = KEY_FILE) -> Keyring | None:
    """The vault's keyring from the master key file; ``None`` if none is usable (after saying why)."""
    if not path.is_file():
        print(f"vault: no master key at {path}. Make one: python -m tools.vault_key make-key")
        return None
    try:
        key = load_master_key(path)
    except VaultError as exc:
        print(f"vault: the master key at {path} could not be used ({exc.code}).")
        return None
    return Keyring([key], current_id=key.key_id)


def claude_slot(db: Database, keyring: Keyring | None) -> SealedSlot:
    """The Claude key's sealed slot in the Agent Zaaheen workspace."""
    slot = CredentialSlot(
        tenant_id=LAPTOP_TENANT,
        project_id=CLAUDE_WORKSPACE,
        connector=claude_key.CONNECTOR,
        name=claude_key.NAME,
        environment="production",
    )
    # It can spend money, so it is not a read-only key.
    return SealedSlot(db.scoped(LAPTOP_TENANT, CLAUDE_WORKSPACE), keyring, slot, access="read_write")


def openai_slot(db: Database, keyring: Keyring | None) -> SealedSlot:
    """The OpenAI key's sealed slot (the chat's GPT, V1-REVIEW item 7), beside the Claude key."""
    slot = CredentialSlot(
        tenant_id=LAPTOP_TENANT,
        project_id=CLAUDE_WORKSPACE,
        connector=claude_key.OPENAI.connector,
        name=claude_key.NAME,
        environment="production",
    )
    # It can spend money, so it is not a read-only key.
    return SealedSlot(db.scoped(LAPTOP_TENANT, CLAUDE_WORKSPACE), keyring, slot, access="read_write")


def server_token_slot(db: Database, keyring: Keyring | None) -> SealedSlot:
    """The Cloudflare service token's sealed slot, beside the Claude key in the Agent Zaaheen workspace."""
    slot = CredentialSlot(
        tenant_id=LAPTOP_TENANT,
        project_id=CLAUDE_WORKSPACE,
        connector=server_token.CONNECTOR,
        name=server_token.NAME,
        environment="production",
    )
    # It makes our server's model work for the laptop, so it is not a read-only key either.
    return SealedSlot(db.scoped(LAPTOP_TENANT, CLAUDE_WORKSPACE), keyring, slot, access="read_write")


def mcp_key_slot(db: Database, keyring: Keyring | None, server_id: UUID) -> SealedSlot:
    """One custom MCP server's key slot in Agent Zaaheen's workspace, named after its row id (ADR-041)."""
    slot = CredentialSlot(
        tenant_id=LAPTOP_TENANT,
        project_id=CLAUDE_WORKSPACE,
        connector=custom_mcp.key_connector(server_id),
        name=custom_mcp.KEY_NAME,
        environment="production",
    )
    # Someone else's service: we cannot know what its key allows, so it is not called read-only.
    return SealedSlot(db.scoped(LAPTOP_TENANT, CLAUDE_WORKSPACE), keyring, slot, access="read_write")


def model_key_slot(db: Database, keyring: Keyring | None) -> SealedSlot:
    """Our server model's key's sealed slot, beside the server token in the Agent Zaaheen workspace."""
    slot = CredentialSlot(
        tenant_id=LAPTOP_TENANT,
        project_id=CLAUDE_WORKSPACE,
        connector=model_key.CONNECTOR,
        name=model_key.NAME,
        environment="production",
    )
    # It makes our server's model answer, so it is not a read-only key either.
    return SealedSlot(db.scoped(LAPTOP_TENANT, CLAUDE_WORKSPACE), keyring, slot, access="read_write")


def model_host_slot(db: Database, keyring: Keyring | None, host_id: UUID, name: str) -> SealedSlot:
    """One model host's own sealed slot (``model-<host id>`` / ``api_key`` or ``access_token``, ADR-046)."""
    slot = CredentialSlot(
        tenant_id=LAPTOP_TENANT,
        project_id=CLAUDE_WORKSPACE,
        connector=model_host_control.slot_connector(host_id),
        name=name,
        environment="production",
    )
    # Someone else's model server: we cannot know what its key allows, so it is not called read-only.
    return SealedSlot(db.scoped(LAPTOP_TENANT, CLAUDE_WORKSPACE), keyring, slot, access="read_write")


def alert_slot(db: Database, keyring: Keyring | None, name: str) -> SealedSlot:
    """One alert setting's sealed slot (``alerts`` / ``ntfy_topic`` …, ADR-047 slice 2) in Agent Zaaheen's."""
    slot = CredentialSlot(
        tenant_id=LAPTOP_TENANT,
        project_id=CLAUDE_WORKSPACE,
        connector=alert_keys.CONNECTOR,
        name=name,
        environment="production",
    )
    # It reaches the owner's phone (or reads the checker): not a key we can call read-only.
    return SealedSlot(db.scoped(LAPTOP_TENANT, CLAUDE_WORKSPACE), keyring, slot, access="read_write")


def service_slot(db: Database, keyring: Keyring | None, name: str) -> SealedSlot:
    """One service key's sealed slot (``services`` / ``exa_key`` …, ADR-047 slice 5b-1) in Agent Zaaheen's."""
    slot = CredentialSlot(
        tenant_id=LAPTOP_TENANT,
        project_id=CLAUDE_WORKSPACE,
        connector=service_keys.CONNECTOR,
        name=name,
        environment="production",
    )
    # Each spends at, reads from or writes to an outside service: not a key we can call read-only.
    return SealedSlot(db.scoped(LAPTOP_TENANT, CLAUDE_WORKSPACE), keyring, slot, access="read_write")


def main(argv: Sequence[str] | None = None, *, key_file: Path = KEY_FILE) -> int:
    """Run one command; 0 when it worked."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("make-key")
    parser.parse_args(argv)
    if make_key(key_file, KEY_ID):
        print(f"vault: made the master key at {key_file}.")
        print("  Copy this file to your OneDrive Personal Vault now; keep no other copy.")
    else:
        print(f"vault: a master key is already at {key_file}; left it as it is.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
