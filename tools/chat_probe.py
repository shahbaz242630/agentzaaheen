"""Ask the chat's model one question with the chat's own prompt, and print what it answers (owner only).

For trying prompt changes against the live model without a deploy (each
deploy signs everyone out; session 58). The prompt is built exactly as the
chat builds it (``core.llm_gateway.build_messages``): the chat's rules, the
skill catalogue and ``load_skill``, and every tool the chat may ask to act
with (the setup helper's kinds), each described once as the chat describes
it. Nothing is ever acted on: the probe only prints the model's first reply
and the tool block it wrote, if any. When the chat would open a skill itself
for the question (its trigger phrases, ``core.llm_gateway.chat.routed``), the
probe opens it the same way (it only reads our own skill text), says so, and
the messages carry it just as the chat's would.

The facts are a small made-up sample (counts only, no customer data), or a
file the owner gives (``--facts-file``). ``--dump`` writes the messages to a
JSON file instead of asking; ``--messages`` sends such a file (edited by hand
to try a change). The model is reached through its saved host, with the key
its row names opened from the vault for the call. A key is never printed.

Usage (on the server, inside the bundle's app container, add ``--bundle``:
``docker compose exec -T app python -m tools.chat_probe --bundle ...``):
    uv run python -m tools.chat_probe --question "switch off the analytics agent in Zaaheen"
    uv run python -m tools.chat_probe --question "..." --dump /tmp/messages.json
    uv run python -m tools.chat_probe --messages /tmp/messages.json [--repeat 3]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Callable, Coroutine, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from pydantic import SecretStr

from agentzaaheen import plugins
from agentzaaheen.core.llm_gateway import Tool, ToolCall, build_messages
from agentzaaheen.core.llm_gateway.chat import routed
from agentzaaheen.core.llm_gateway.tools import call_block, parse_call, strip_calls, wrap_result
from agentzaaheen.core.policy.model_routes import host_from_row
from agentzaaheen.core.registry import load_registry
from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.store import Database, DatabaseSettings, ModelHostRows
from agentzaaheen.core.vault import Keyring
from agentzaaheen.plugins.roles import STARTER_ROLES
from tools import bundle_start, laptop_db, vault_key
from tools.chat_tools import tools_for
from tools.dashboard_chat_setup import setup_kinds
from tools.dashboard_models import model_client
from tools.model_check import VaultSlots

PLUGINS_ROOT = Path(plugins.__file__).resolve().parent  # the chat's skills, wherever the package is
TIMEOUT_S = 300.0
MAX_TOKENS = 400  # the chat's own
TEMPERATURE = 0.2  # the chat's own
BUNDLE_VAULT_KEY = bundle_start.DATA / "keys" / "vault.key"
SAMPLE_FACTS = """\
Project: Zaaheen; health good; open alerts 0
Project: Agent Zaaheen; health good; open alerts 0
Card: Action required (source our records); 3 waiting
Card: Revenue (source Paddle); MRR unknown: not connected
Agents (an agent runs only when it and its project's switch are on and both have a cap left):
  - Zaaheen: agents switch on
    - Analytics (role analytics): on
    - Researcher (role researcher): off
    - Writer (role writer): off; no monthly cap set
  - Agent Zaaheen: no agents"""  # the agents as ``home_facts.agents_lines`` writes them

SetUp = Callable[[str], Coroutine[Any, Any, SecretStr]]
Prepare = Callable[[], Coroutine[Any, Any, SecretStr | None]]
Clock = Callable[[], datetime]
Messages = list[dict[str, str]]


def offered_tools(clock: Clock) -> list[Tool]:
    """The chat's tools as the model sees them: ``load_skill`` and every acting kind, described once."""
    reads, _ = tools_for(load_registry(PLUGINS_ROOT), PLUGINS_ROOT, None, {}, clock)
    _, kinds = setup_kinds(load_roles(STARTER_ROLES), clock)
    acting = [replace(kind.tool_for_chat(), offer=None) for kind in kinds]
    return [*reads, *acting]


def skills_catalogue(clock: Clock) -> str:
    """The skill catalogue the chat's prompt carries."""
    _, skills = tools_for(load_registry(PLUGINS_ROOT), PLUGINS_ROOT, None, {}, clock)
    return skills


def routed_call(question: str, clock: Clock) -> ToolCall | None:
    """The call the chat would make itself for ``question`` before asking the model, if any."""
    return routed(offered_tools(clock), question)


async def _read(tool: Tool, arg: str) -> str:
    return await tool.run(arg)


def probe_messages(question: str, facts: str, clock: Clock) -> Messages:
    """The exact first messages the chat would send for ``question`` with ``facts``.

    A skill the chat opens itself comes after the question, as the chat sends it.
    """
    tools = offered_tools(clock)
    messages = build_messages(question, facts, tools, skills_catalogue(clock))
    call = routed(tools, question)
    if call is not None:
        tool = next(t for t in tools if t.name == call.name)
        text = asyncio.run(_read(tool, call.arg))
        messages += [
            {"role": "assistant", "content": call_block(call.name, call.arg)},
            {"role": "user", "content": wrap_result(call.name, text, trusted=tool.trusted)},
        ]
    return messages


def reply_lines(reply: str, seconds: float) -> list[str]:
    """What to print: the tool block the model wrote (if any), then its answer text."""
    call = parse_call(reply)
    lines = [f"chat-probe: answered in {seconds:.0f} s."]
    if call is None:
        lines.append("  Tool block: none")
    else:
        lines.append(f"  Tool block: name={call.name!r} arg={call.arg!r}")
    lines.append("  Answer text:")
    lines.extend(f"    {line}" for line in (strip_calls(reply) or "(empty)").splitlines())
    return lines


async def ask(  # noqa: PLR0913  # the database, the vault, which host, the messages, how often, the wire
    url: SecretStr,
    keyring: Keyring | None,
    label: str,
    messages: Sequence[Mapping[str, str]],
    *,
    repeat: int,
    transport: httpx.AsyncBaseTransport | None,
    tenant_id: UUID = laptop_db.LAPTOP_TENANT,
) -> list[str] | None:
    """Send ``messages`` ``repeat`` times to the host called ``label``; ``None`` if no such host."""
    db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=2))
    try:
        rows = await ModelHostRows(db.scoped(tenant_id)).hosts()
        row = next((r for r in rows if r.removed_at is None and r.label == label), None)
        if row is None:
            return None
        client = model_client(
            host_from_row(row), VaultSlots(db, keyring), timeout_s=TIMEOUT_S, transport=transport
        )
        lines: list[str] = []
        for _ in range(repeat):
            started = time.monotonic()
            reply = await client.chat(messages, max_tokens=MAX_TOKENS, temperature=TEMPERATURE)
            lines += reply_lines(reply, time.monotonic() - started)
        return lines
    finally:
        await db.close()


async def database_url(
    bundle: bool, prepare: Prepare, set_up: SetUp, environ: Mapping[str, str] | None, secret_file: Path
) -> SecretStr | None:
    """The database's URL: the bundle's (from its own secret) or the laptop's."""
    if not bundle:
        return await prepare()
    env = os.environ if environ is None else environ
    return await set_up(bundle_start.admin_url(env, bundle_start.read_secret(secret_file)))


def _read_messages(path: Path) -> Messages | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, list) or not all(
        isinstance(m, dict) and isinstance(m.get("role"), str) and isinstance(m.get("content"), str)
        for m in data
    ):
        return None
    return [{"role": m["role"], "content": m["content"]} for m in data]


def main(  # noqa: PLR0911, PLR0913  # one return per refusal; the outside world replaceable in tests
    argv: Sequence[str] | None = None,
    *,
    key_file: Path = vault_key.KEY_FILE,
    prepare: Prepare = laptop_db.prepare,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Clock = lambda: datetime.now(UTC),
    set_up: SetUp = laptop_db.set_up,
    environ: Mapping[str, str] | None = None,
    secret_file: Path = bundle_start.SECRET_FILE,
) -> int:
    """Build (or read) the prompt, then dump it or ask the model; 0 when it answered."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--question", help="the question, asked with the chat's own prompt")
    which.add_argument("--messages", type=Path, help="a JSON list of messages (from --dump, edited)")
    parser.add_argument("--facts-file", type=Path, help="facts to send (default: a small made-up sample)")
    parser.add_argument("--dump", type=Path, help="write the messages here instead of asking")
    parser.add_argument("--label", default="local-gemma", help="the model host's label")
    parser.add_argument("--repeat", type=int, default=1, choices=range(1, 6), help="ask 1-5 times")
    parser.add_argument(
        "--bundle", action="store_true", help="inside the bundle's app container (the server)"
    )
    ns = parser.parse_args(argv)
    if ns.messages is not None:
        messages = _read_messages(ns.messages)
        if messages is None:
            print("chat-probe: that file is not a JSON list of {role, content} messages.")
            return 2
    else:
        facts = SAMPLE_FACTS if ns.facts_file is None else ns.facts_file.read_text(encoding="utf-8")
        messages = probe_messages(ns.question, facts, clock)
        call = routed_call(ns.question, clock)
        if call is not None:
            print(f"chat-probe: the chat opens {call.arg} itself ({call.name}, by its trigger phrases).")
    if ns.dump is not None:
        ns.dump.write_text(json.dumps(messages, indent=1, ensure_ascii=False), encoding="utf-8")
        chars = sum(len(m["content"]) for m in messages)
        print(f"chat-probe: wrote {len(messages)} messages ({chars} characters) to {ns.dump}.")
        return 0
    keyring = vault_key.load_keyring(BUNDLE_VAULT_KEY if ns.bundle else key_file)
    if keyring is None:
        print("chat-probe: the vault cannot open the host's key.")
        return 1
    try:
        url = asyncio.run(database_url(ns.bundle, prepare, set_up, environ, secret_file))
    except bundle_start.NotReadyError as exc:
        print(f"chat-probe: not started: {exc}.")
        return 1
    if url is None:
        print("chat-probe: the database is not running.")
        return 1
    lines = asyncio.run(ask(url, keyring, ns.label, messages, repeat=ns.repeat, transport=transport))
    if lines is None:
        print("chat-probe: no model host that is not removed has that label.")
        return 1
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
