"""The config folder (ADR-047 slice 2): which file in it turns on which dashboard option.

Our hand-made server (``tools/server_core.py``) reads the folder from
``/opt/agentzaaheen/config``; the self-host bundle (``tools/bundle_start.py``)
from ``/data/config``, inside the app data volume, so every backup carries it.
Both read it with this one module, so the same files turn on exactly the same
options in both, and moving from one to the other changes nothing.

Every file is optional: a part whose file is not there is simply off.

- ``uptime.yaml``, ``supabase.yaml``, ``keys.yaml``, ``healthchecks.yaml``,
  ``domains.yaml``, ``fixes.yaml``, ``knowledge.yaml`` and the ``briefs/``
  folder: handed on as the dashboard's options of the same names.
- ``company-knowledge.yaml``: our own documents for the Board's chat, read
  from the documents folder (``--company-root``); left out, and said, when
  that folder is missing.
- ``model-hosts.yaml``: the first start's model hosts (``--model-url``,
  ``--embed-url``, ``--search-url``, ``--model-key-local``) with ``--meaning``;
  later, a new address for a host it wrote that nobody changed on the page.
- ``otel.txt`` (``endpoint=`` and ``user=`` lines): traces to Grafana, sent
  with the key ``GRAFANA_WRITE_TOKEN_AGENTZAAHEEN``, which may instead be
  saved on the page (the address and the stack id are not secrets: they stay
  in this file, so the backups carry them and there is one place for them).
- ``slo.yaml``: the uptime targets, read with the checker's D1 key
  ``CLOUDFLARE_D1_READ_TOKEN_AGENTZAAHEEN`` and ``checker-db.txt``
  (``ACCOUNT_ID/DATABASE_ID``), each of which may instead be saved on the page.

The phone switch (``--send``) is here too: with it on, the dashboard is told
the ntfy topic's and the Healthchecks briefing ping's names.

**The alert keys** (the ntfy topic, the briefing ping, the D1 key and the
checker's id) are saved by the owner on the page (Customize, Settings, Alerts),
sealed in the vault (ADR-047 slice 2), and read by the dashboard at start. A
value given here instead (a server credential, or ``checker-db.txt``) wins.
**The service keys** (Exa, Tavily, the Healthchecks read key, the Grafana
traces token) work the same way (Customize, Settings, Service keys; ADR-047
slice 5b-1); the first three are always named (:func:`service_key_options`),
and the dashboard says at start which are not set up.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import yaml

# Each list that is handed on as it is, under the dashboard's option of the same name.
LISTS = (
    ("--uptime", "uptime.yaml"),
    ("--supabase", "supabase.yaml"),
    ("--keys", "keys.yaml"),
    ("--healthchecks", "healthchecks.yaml"),
    ("--domains", "domains.yaml"),
    ("--fixes", "fixes.yaml"),
    ("--knowledge", "knowledge.yaml"),
)
BRIEFS = "briefs"
COMPANY = "company-knowledge.yaml"
MODEL_HOSTS = "model-hosts.yaml"
MODEL_JOBS = {"chat": "--model-url", "embed": "--embed-url", "search": "--search-url"}
MODEL_KEY = "key"  # model-hosts.yaml's ``key: true``: the local model servers need our model's key
OTEL = "otel.txt"
OTEL_TOKEN = "GRAFANA_WRITE_TOKEN_AGENTZAAHEEN"  # noqa: S105  # nosec B105  # a key's name, not a secret
SLO = "slo.yaml"
CHECKER_DB = "checker-db.txt"
CHECKER_KEY = "CLOUDFLARE_D1_READ_TOKEN_AGENTZAAHEEN"
NTFY_TOPIC = "AGENTZAAHEEN_NTFY_TOPIC"
BRIEFING_PING = "AGENTZAAHEEN_BRIEFING_PING_URL"
SENDERS = {NTFY_TOPIC: "--ntfy-topic-env", BRIEFING_PING: "--briefing-ping-env"}
EXA_KEY = "EXA_API_KEY_AGENTZAAHEEN"
TAVILY_KEY = "TAVILY_API_KEY_AGENTZAAHEEN"
HEALTHCHECKS_KEY = "HEALTHCHECKS_READ_KEY_AGENTZAAHEEN"
# The service keys the dashboard is always told the names of (a credential, else the vault, else off).
SERVICE_KEYS = {
    EXA_KEY: "--exa-key-env",
    TAVILY_KEY: "--tavily-key-env",
    HEALTHCHECKS_KEY: "--healthchecks-key-env",
}
# Everything the folder may hold, in the order it is listed to the owner (a folder ends in "/").
EVERYTHING = (
    *(file for _, file in LISTS),
    f"{BRIEFS}/",
    COMPANY,
    MODEL_HOSTS,
    OTEL,
    SLO,
    CHECKER_DB,
)

LeftOut = Callable[[str], None]


class ConfigError(Exception):
    """A file in the config folder cannot be used as it is; the message says what to fix, never a secret."""


def inventory(config: Path) -> tuple[list[str], list[str]]:
    """Which of the known files are in ``config`` and which are not, each in :data:`EVERYTHING`'s order."""
    found: list[str] = []
    missing: list[str] = []
    for name in EVERYTHING:
        there = (config / name.rstrip("/")).is_dir() if name.endswith("/") else (config / name).is_file()
        (found if there else missing).append(name)
    return found, missing


def model_options(path: Path) -> list[str]:
    """The first start's model hosts from ``model-hosts.yaml``, as the dashboard's options, with meaning on.

    The file names ``chat:`` (required) and may name ``embed:`` and ``search:``, one address each; the
    dashboard checks each address itself. ``key: true`` says the model servers answer only calls with
    our server model's key (``--model-key-local``). Anything else is refused, saying what to fix.
    """
    try:
        listed = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        raise ConfigError(f"{path} could not be read as YAML; fix it or remove it") from None
    listed = dict(listed) if isinstance(listed, dict) else {}
    key = listed.pop(MODEL_KEY, False)
    if (
        not set(listed) <= MODEL_JOBS.keys()
        or not all(isinstance(url, str) and url.strip() for url in listed.values())
        or "chat" not in listed
    ):
        raise ConfigError(
            f"{path} must name chat: and may name embed: and search:, one address each"
            " (for example chat: http://127.0.0.1:8766)"
        )
    if not isinstance(key, bool):
        raise ConfigError(f"{path}: key: is true (the model servers need our model's key) or false")
    argv: list[str] = []
    for job, option in MODEL_JOBS.items():
        if job in listed:
            argv += [option, listed[job].strip()]
    return [*argv, *(["--model-key-local"] if key else []), "--meaning"]


def otel_options(path: Path) -> list[str]:
    """Tracing to Grafana from ``otel.txt`` (``endpoint=`` and ``user=`` lines), with the write token's name.

    The token is read from a credential or else from the vault, where the owner saved it on the page; the
    dashboard says at start when neither has it and leaves tracing off. A file without both lines is refused.
    """
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        values[name.strip()] = value.strip()
    if not values.get("endpoint") or not values.get("user"):
        raise ConfigError(f"{path} must have an endpoint=... line and a user=... line; fix it or remove it")
    return [
        *("--otel-token-env", OTEL_TOKEN),
        *("--otel-endpoint", values["endpoint"]),
        *("--otel-user", values["user"]),
    ]


def company_options(listed: Path, docs_root: Path, left_out: LeftOut) -> list[str]:
    """Our own documents' list, read from the documents folder; left out (and said) without that folder."""
    if not listed.is_file():
        return []
    if not docs_root.is_dir():
        left_out(
            f"our own documents are not read for the Board's chat: {listed.name} is there but the documents"
            f" folder {docs_root} is not; copy the documents there (the list's paths are read from it,"
            " e.g. docs/...) and restart"
        )
        return []
    return ["--company-knowledge", str(listed), "--company-root", str(docs_root)]


def slo_options(config: Path) -> list[str]:
    """The uptime targets: ``slo.yaml``, with the checker's D1 key and ``checker-db.txt`` when it is there.

    The key and the checker's id may instead be saved on the page (Customize, Settings, Alerts); the
    dashboard looks there at start, and says when neither has them (the numbers then say "not connected").
    """
    if not (config / SLO).is_file():
        return []
    argv = ["--slo", str(config / SLO), "--checker-db-key-env", CHECKER_KEY]
    if (config / CHECKER_DB).is_file():
        argv += ["--checker-db", (config / CHECKER_DB).read_text(encoding="utf-8").strip()]
    return argv


def options(config: Path, docs_root: Path, *, left_out: LeftOut) -> list[str]:
    """What the config folder turns on: the lists, the briefs, our documents, the model, tracing, the SLOs.

    No key is read here: the dashboard finds each in its environment or the vault at start. Raises
    :class:`ConfigError` for a file that is there but cannot be used.
    """
    argv: list[str] = []
    for option, file in LISTS:
        if (config / file).is_file():
            argv += [option, str(config / file)]
    if (config / BRIEFS).is_dir():
        argv += ["--briefs", str(config / BRIEFS)]
    argv += company_options(config / COMPANY, docs_root, left_out)
    if (config / MODEL_HOSTS).is_file():
        argv += model_options(config / MODEL_HOSTS)
    if (config / OTEL).is_file():
        argv += otel_options(config / OTEL)
    argv += slo_options(config)
    return argv


def sender_options(*, send: bool) -> list[str]:
    """With the phone switch on, the ntfy topic and the briefing ping, by their names.

    Each is read from the dashboard's environment (a server credential) or else from the vault, where the
    owner saved it on the page; the dashboard says at start when neither has one and leaves that part off.
    """
    if not send:
        return []
    return [part for name, option in SENDERS.items() for part in (option, name)]


def service_key_options() -> list[str]:
    """The service keys, by their names: Exa, Tavily and the Healthchecks read key.

    Each is read from the dashboard's environment (a server credential) or else from the vault, where the
    owner saved it on the page; the dashboard says at start which are not set up and leaves those off.
    """
    return [part for name, option in SERVICE_KEYS.items() for part in (option, name)]
