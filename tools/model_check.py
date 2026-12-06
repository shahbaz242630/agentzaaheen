"""Test a model host from the command line, on the laptop or on a server (ADR-046 slice 3).

The same Test the daily re-test runs (``core.policy.model_test``): the address
checked and pinned before a byte leaves, then only a few fixed requests (the
models list, the context length, a five-token completion, one word's meaning
and a test search, as the host's jobs need). It never sends customer data.

Two ways:

- ``--label local-gemma``: a host saved in the laptop database, with the token
  and key its row names, opened from the vault for each request exactly as a
  chat call opens them. The result is kept on the host (as the daily re-test
  keeps it); a host that could not be reached keeps its last result.
- ``--url http://ollama:11434 --model qwen3:8b``: a **dry run** for an address
  not saved yet. Nothing is written and no key is sent.

Only our own wording, codes and numbers are printed: never the host's answer,
an error body, a key, or the names the host gave its models.

Usage:
    uv run python -m tools.model_check --label local-gemma
    uv run python -m tools.model_check --url http://ollama:11434 --model qwen3:8b [--trust private]
        [--uses chat,embed] [--kind openai_compatible]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Callable, Coroutine, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args
from uuid import UUID

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net.public import Resolver, resolve
from agentzaaheen.core.policy.model_key import key_source
from agentzaaheen.core.policy.model_routes import ModelHost, host_from_row
from agentzaaheen.core.policy.model_test import HostTestReport, ModelHostTest, record_test
from agentzaaheen.core.policy.server_token import ServiceToken, token_source
from agentzaaheen.core.store import Database, DatabaseSettings, HostTrust, HostUse, ModelHostRows
from agentzaaheen.core.vault import Keyring
from tools import laptop_db, vault_key
from tools.dashboard_models import probe_opener

DRY_LABEL = "dry-run"
NO_MODEL = "-"  # a search engine is asked for no model
KINDS = ("openai_compatible", "searxng")
USES: tuple[HostUse, ...] = get_args(HostUse)
TRUSTS: tuple[HostTrust, ...] = get_args(HostTrust)

Prepare = Callable[[], Coroutine[Any, Any, SecretStr | None]]
Clock = Callable[[], datetime]


class VaultSlots:
    """A host's slots, opened from the vault for each request (no passkey: opening only)."""

    def __init__(self, db: Database, keyring: Keyring | None) -> None:
        self._db = db
        self._keyring = keyring
        self._token = token_source(vault_key.server_token_slot(db, keyring))
        self._key = key_source(vault_key.model_key_slot(db, keyring))

    async def model_host_secret(self, host_id: UUID, name: str) -> SecretStr:
        """A host's own sealed secret (added on the Models page) for one request."""
        return await vault_key.model_host_slot(self._db, self._keyring, host_id, name).open()

    async def server_token(self) -> ServiceToken:
        """The Cloudflare Access token for one request."""
        return await self._token()

    async def model_key(self) -> SecretStr:
        """The server model's key for one request."""
        return await self._key()


async def check_label(  # noqa: PLR0913  # the database, the vault, which host, the time, the wire
    url: SecretStr,
    keyring: Keyring | None,
    label: str,
    *,
    clock: Clock,
    transport: httpx.AsyncBaseTransport | None,
    resolver: Resolver,
    tenant_id: UUID = laptop_db.LAPTOP_TENANT,
) -> tuple[HostTestReport, bool] | None:
    """Test the saved host called ``label`` and keep its result; ``None`` if no host has that label."""
    db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=2))
    try:
        rows = await ModelHostRows(db.scoped(tenant_id)).hosts()
        row = next((r for r in rows if r.removed_at is None and r.label == label), None)
        if row is None:
            return None
        host = host_from_row(row)
        opener = probe_opener(VaultSlots(db, keyring), transport=transport, resolver=resolver)
        report = await ModelHostTest(opener, clock=clock).run(host, tenant_id=tenant_id, source="command")
        return report, await record_test(db, tenant_id, host, report)
    finally:
        await db.close()


def dry_host(
    url: str, model: str | None, *, trust: HostTrust, uses: frozenset[HostUse], kind: str
) -> ModelHost:
    """The host a dry run tests: never saved, no slot named (so no key is sent)."""
    if kind == "searxng":
        return ModelHost(DRY_LABEL, "searxng", url, NO_MODEL, trust, frozenset({"search"}))
    return ModelHost(DRY_LABEL, "openai_compatible", url, model or NO_MODEL, trust, uses)


async def check_dry(
    host: ModelHost, *, clock: Clock, transport: httpx.AsyncBaseTransport | None, resolver: Resolver
) -> HostTestReport:
    """Test an address not saved yet; nothing is written."""
    opener = probe_opener(None, transport=transport, resolver=resolver)
    return await ModelHostTest(opener, clock=clock).run(
        host, tenant_id=laptop_db.LAPTOP_TENANT, source="command"
    )


def report_lines(report: HostTestReport, *, kept: bool | None) -> list[str]:
    """What to print: our own wording, codes and numbers only. ``kept`` is ``None`` for a dry run."""
    if report.passed:
        lines = ["model-check: the model host passed."]
    else:
        status = f", http {report.status}" if report.status is not None else ""
        code = f" ({report.code}{status})" if report.code is not None else ""
        lines = [
            f"model-check: the model host did not pass: {report.verdict} at the {report.stage} step{code}."
        ]
    if report.models:
        lines.append(f"  Models listed: {len(report.models)}")
    if report.context_tokens is not None:
        lines.append(f"  Context: {report.context_tokens} tokens (from {report.context_from})")
    if report.answered_model is not None:
        lines.append("  Completion: answered (the model's name is kept, never shown or logged)")
    if report.embed_dims is not None:
        lines.append(f"  Meaning size: {report.embed_dims} numbers")
    if report.search_results is not None:
        lines.append(f"  Search: answered with {report.search_results} results")
    lines.extend(f"  Warning: {warning}" for warning in report.warnings)
    if kept is None:
        lines.append("  Dry run: nothing was kept.")
    elif kept:
        lines.append("  The result is kept with the host.")
    else:
        lines.append("  The result was not kept: the host's last result stands.")
    return lines


def _uses(value: str) -> frozenset[HostUse]:
    chosen = {part.strip() for part in value.split(",") if part.strip()}
    if not chosen or not chosen <= set(USES):
        raise argparse.ArgumentTypeError("uses are chat, embed and search, comma-separated")
    return frozenset(use for use in USES if use in chosen)


def main(  # noqa: PLR0913  # the arguments and the outside world, each replaceable in tests
    argv: Sequence[str] | None = None,
    *,
    key_file: Path = vault_key.KEY_FILE,
    prepare: Prepare = laptop_db.prepare,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: Resolver = resolve,
    clock: Clock = lambda: datetime.now(UTC),
) -> int:
    """Run the Test; 0 when the host passed, 1 otherwise."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--label", help="a model host saved in the laptop database")
    which.add_argument("--url", help="an address not saved yet (a dry run: nothing is written)")
    parser.add_argument("--model", help="the name the host knows the model by (dry run)")
    parser.add_argument(
        "--trust",
        choices=TRUSTS,
        default="private",
        help="the data trust to test it as (address rules: a known cloud's, else a customer's own host's)",
    )
    parser.add_argument("--uses", type=_uses, default=frozenset({"chat"}), help="chat, embed, search")
    parser.add_argument("--kind", choices=KINDS, default="openai_compatible")
    ns = parser.parse_args(argv)
    if ns.url is not None:
        if ns.kind != "searxng" and not ns.model:
            print("model-check: --model is needed to test a model host by its address.")
            return 2
        host = dry_host(ns.url, ns.model, trust=ns.trust, uses=ns.uses, kind=ns.kind)
        report = asyncio.run(check_dry(host, clock=clock, transport=transport, resolver=resolver))
        return _print(report, kept=None)
    keyring = vault_key.load_keyring(key_file)
    if keyring is None:
        print("model-check: could not run, not a pass: the vault cannot open the host's key.")
        return 1
    url = asyncio.run(prepare())
    if url is None:
        print("model-check: the laptop database is not running. Start it: python -m tools.laptop_db up")
        return 1
    found = asyncio.run(
        check_label(url, keyring, ns.label, clock=clock, transport=transport, resolver=resolver)
    )
    if found is None:
        print("model-check: no model host that is not removed has that label.")
        return 1
    report, kept = found
    return _print(report, kept=kept)


def _print(report: HostTestReport, *, kept: bool | None) -> int:
    for line in report_lines(report, kept=kept):
        print(line)
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
