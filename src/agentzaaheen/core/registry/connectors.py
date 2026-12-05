"""Reading one connector folder: its reviewed ``plugin.yaml`` (Rulebook §3.2, ADR-027).

Agent Zaaheen decides what a connector may do from *our* manifest, never from what
an outside server says about itself (the MCP spec calls those hints
untrusted, research/07 §3.3). A manifest that declares no permissions counts
as ``act``, so it could only ever propose. A connector that declares itself
read-only may list only ``GET`` endpoints, and ``QUERY`` endpoints: an API
that reads only by ``POST`` (Cloudflare D1's SQL query), where the core sends
nothing but the fixed ``SELECT`` texts the connector names in code, with a
read-only key (``core.net.JsonClient.query_json``). The ``interface`` block is
the only place its display name and category live (white-label, ADR-027).

An optional ``connect:`` block (F21) lets a customer connect the connector from
the dashboard on their own: what to call it, which projects it suits, what its
key looks like, the non-secret settings to ask for, the steps to make a
read-only key, the two probe routes that prove the key can read and cannot
write (``core.sdk.connect``), which cards it fills, and how often it is read
and re-checked. It is strict: an unknown field, a non-https link, an
unanchored or risky key pattern, or a re-read faster than once a minute
refuses the whole manifest. A manifest without it loads exactly as before.
"""

from __future__ import annotations

import re
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

from agentzaaheen.core.registry.files import ItemError, fingerprint, load_mapping, read_text, refuse_secrets
from agentzaaheen.core.registry.models import ITEM_ID, Connector
from agentzaaheen.core.sdk import ConnectSettings, DataClass, ToolLevel, fill_path, is_sensitive_key
from agentzaaheen.core.sdk.connect import PLACEHOLDER

MANIFEST = "plugin.yaml"
_METHODS = ("GET /", "QUERY /", "POST /", "PUT /", "PATCH /", "DELETE /")
_READS = ("GET /", "QUERY /")


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class _Credential(_Strict):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    scope_hint: str = Field(min_length=1, max_length=300)
    verify: bool = True


class _Interface(_Strict):
    display_name: str = Field(min_length=1, max_length=40)
    category: str = Field(min_length=1, max_length=40)
    description: str = Field(min_length=1, max_length=200)


MAX_PATTERN_CHARS = 200
MAX_KEY_CHARS = 512
MAX_SETTING_CHARS = 2_000
_DURATION = re.compile(r"^([1-9][0-9]{0,3})([mhd])$")
_UNITS = {"m": timedelta(minutes=1), "h": timedelta(hours=1), "d": timedelta(days=1)}
# A repeated group that is itself repeated, such as (a+)+: such patterns can take very long on some input.
_NESTED_REPEAT = re.compile(r"\((?:[^()\\]|\\.)*[+*}](?:[^()\\]|\\.)*\)[+*{]")
_SETTING_NAME = r"^[a-z][a-z0-9_]{0,31}$"
_PROBE_PATH = r"^/[A-Za-z0-9_./-]{0,200}$"
WRITE_UNAVAILABLE = "unavailable"


def _duration(value: object) -> object:
    """``"5m"``, ``"1h"`` or ``"1d"`` as a timedelta; anything else is left for pydantic to refuse."""
    if isinstance(value, str) and (match := _DURATION.fullmatch(value.strip())):
        return int(match.group(1)) * _UNITS[match.group(2)]
    if isinstance(value, timedelta):
        return value
    raise ValueError("a duration is a whole number then m, h or d, such as '5m', '1h' or '1d'")


type Duration = Annotated[timedelta, BeforeValidator(_duration)]


def _check_pattern(pattern: str) -> str:
    """``pattern`` if it is a short, anchored regular expression that compiles and cannot run away."""
    if len(pattern) > MAX_PATTERN_CHARS:
        raise ValueError(f"a pattern may be at most {MAX_PATTERN_CHARS} characters")
    if not pattern.startswith(("^", r"\A")) or not (
        pattern.endswith(r"\Z") or (pattern.endswith("$") and not pattern.endswith(r"\$"))
    ):
        raise ValueError("a pattern must be anchored: start with ^ and end with $")
    if _NESTED_REPEAT.search(pattern):
        raise ValueError(
            "a pattern may not repeat a group that itself repeats, such as (a+)+: it can be slow"
        )
    try:
        re.compile(pattern)
    except re.error:
        raise ValueError("the pattern is not a valid regular expression") from None
    return pattern


@lru_cache(maxsize=256)
def _compiled(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


type Pattern = Annotated[str, BeforeValidator(lambda v: _check_pattern(v) if isinstance(v, str) else v)]


class _Setting(_Strict):
    """One non-secret setting the dashboard asks for (a repository name, a project's address)."""

    name: str = Field(pattern=_SETTING_NAME)
    label: str = Field(min_length=1, max_length=60)
    kind: Literal["string", "url", "list"] = "string"
    required: bool = True
    pattern: Pattern | None = None

    @model_validator(mode="after")
    def _not_a_secret(self) -> _Setting:
        if is_sensitive_key(self.name):
            raise ValueError(
                f"setting '{self.name}' sounds like a secret; secrets go in the key, not settings"
            )
        return self


class _Guide(_Strict):
    """How to make a read-only key: steps in order, and a link straight to the vendor's page for it."""

    steps: tuple[Annotated[str, Field(min_length=1, max_length=200)], ...] = Field(
        min_length=1, max_length=12
    )
    deep_link: str = Field(min_length=9, max_length=300)

    @model_validator(mode="after")
    def _https_only(self) -> _Guide:
        parts = urlsplit(self.deep_link)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ValueError("deep_link must be a plain https:// address")
        return self


class Expiry(_Strict):
    """How a connected key's end date is known: a response header, asking the person, or a default."""

    kind: Literal["header", "ask", "default"]
    header: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{1,64}$")
    days: int | None = Field(default=None, ge=1, le=366)

    @model_validator(mode="before")
    @classmethod
    def _from_text(cls, value: object) -> object:
        if not isinstance(value, str):
            raise ValueError("expiry is 'header:<name>', 'ask' or 'default:<days>d' (such as 'default:90d')")
        kind, _, rest = value.strip().partition(":")
        if kind == "ask" and not rest:
            return {"kind": "ask"}
        if kind == "header" and rest:
            return {"kind": "header", "header": rest}
        if kind == "default" and (match := re.fullmatch(r"([1-9][0-9]{0,2})d", rest)):
            return {"kind": "default", "days": int(match.group(1))}
        raise ValueError("expiry is 'header:<name>', 'ask' or 'default:<days>d' (such as 'default:90d')")


class ConnectSpec(_Strict):
    """The ``connect:`` block: how a customer connects this connector from the dashboard (F21).

    ``read_probe`` is one of the manifest's ``GET`` endpoints; ``write_probe`` is
    a ``POST`` to a route with no item id in its path, sent with a required field
    left out, which a read-only key must be refused (``core.sdk.connect``). A
    route may name a setting as ``{name}`` (``POST /repos/{repo}/git/blobs``): it
    must be a required text setting with a pattern, and its value is checked
    against that pattern before it is placed (:meth:`probe_routes`).

    ``write_probe: unavailable`` (with an ``unverified_reason``) is for vendors
    that check a request's content before its permissions, so no harmless write
    can be tested: the key is then accepted only with the owner's attestation.
    """

    display_name: str = Field(min_length=1, max_length=40)
    applies_to: Literal["any"] | tuple[Annotated[str, Field(pattern=ITEM_ID, max_length=64)], ...] = Field(
        min_length=1
    )
    key_format: Pattern
    key_label: str = Field(min_length=1, max_length=60)
    settings: tuple[_Setting, ...] = Field(default=(), max_length=8)
    guide: _Guide
    required_read_permissions: tuple[Annotated[str, Field(min_length=1, max_length=80)], ...] = Field(
        min_length=1, max_length=20
    )
    read_probe: str = Field(pattern=r"^GET /")
    write_probe: str = Field(pattern=r"^(POST /|unavailable$)")
    # Why no harmless write probe exists (only with ``write_probe: unavailable``): shown and logged.
    unverified_reason: str | None = Field(default=None, min_length=1, max_length=200)
    cards: tuple[Annotated[str, Field(pattern=ITEM_ID, max_length=64)], ...] = Field(
        min_length=1, max_length=8
    )
    reread: Duration
    recheck: Duration = timedelta(days=1)
    expiry: Expiry

    @model_validator(mode="after")
    def _sensible(self) -> ConnectSpec:
        if not timedelta(minutes=1) <= self.reread <= timedelta(days=1):
            raise ValueError("reread must be between 1m and 1d")
        if not timedelta(hours=1) <= self.recheck <= timedelta(days=7):
            raise ValueError("recheck must be between 1h and 7d")
        for what, items in (
            ("applies_to", () if self.applies_to == "any" else self.applies_to),
            ("cards", self.cards),
            ("settings", tuple(setting.name for setting in self.settings)),
        ):
            if len(items) != len(set(items)):
                raise ValueError(f"{what} lists the same name twice")
        for route in self._routes():
            self._check_route(route)
        unavailable = self.write_probe == WRITE_UNAVAILABLE
        if unavailable != (self.unverified_reason is not None):
            raise ValueError("write_probe: unavailable needs an unverified_reason, and only it may have one")
        return self

    def _check_route(self, route: str) -> None:
        """A route is a plain path; a ``{name}`` in it must be a required text setting with a pattern."""
        path = route.partition(" ")[2]
        kinds = {setting.name: setting for setting in self.settings}
        for name in PLACEHOLDER.findall(path):
            setting = kinds.get(name)
            if setting is None or setting.kind != "string" or not setting.required or setting.pattern is None:
                raise ValueError(
                    f"'{route}' names {{{name}}}: a placeholder is a required text setting with a pattern"
                )
        plain = PLACEHOLDER.sub("x", path)
        if not re.fullmatch(_PROBE_PATH, plain) or "/." in plain:
            raise ValueError(
                f"'{route}' must be a plain path (settings as {{name}} only), such as 'POST /v1/items'"
            )

    def _routes(self) -> tuple[str, ...]:
        return (self.read_probe,) if not self.write_provable else (self.read_probe, self.write_probe)

    @property
    def write_provable(self) -> bool:
        """Whether a harmless write probe exists (``False``: ``write_probe: unavailable``)."""
        return self.write_probe != WRITE_UNAVAILABLE

    def probe_routes(self, settings: ConnectSettings) -> tuple[str, ...]:
        """The probe routes with their ``{name}`` placeholders filled from ``settings``: read first.

        Each value must pass its setting's rules (its pattern in full) before it is
        placed, URL-encoded; raises ``ValueError`` (saying which setting) otherwise.
        Only the read route when the write probe is unavailable.
        """
        out: list[str] = []
        for route in self._routes():
            method, _, path = route.partition(" ")
            for name in PLACEHOLDER.findall(path):
                value = settings.get(name)
                if not isinstance(value, str) or self.setting_problem(name, value) is not None:
                    raise ValueError(f"the setting '{name}' is missing or not in the expected form")
            out.append(f"{method} {fill_path(path, settings)}")
        return tuple(out)

    def key_matches(self, key: str) -> bool:
        """Whether a pasted key has the right shape (checked before anything is sent)."""
        return len(key) <= MAX_KEY_CHARS and _compiled(self.key_format).fullmatch(key) is not None

    def setting_problem(self, name: str, value: str) -> str | None:
        """Why one setting's value is not usable (in plain English), or ``None`` if it is fine."""
        setting = next((s for s in self.settings if s.name == name), None)
        if setting is None:
            return f"there is no setting called '{name}'"
        if len(value) > MAX_SETTING_CHARS or not value.isprintable():
            return f"{setting.label} is too long or holds characters that cannot be typed"
        if setting.kind == "url" and urlsplit(value).scheme != "https":
            return f"{setting.label} must be an https:// address"
        if setting.pattern is not None and _compiled(setting.pattern).fullmatch(value) is None:
            return f"{setting.label} is not in the expected form"
        return None


class _Manifest(_Strict):
    id: str = Field(pattern=ITEM_ID, max_length=64)
    type: Literal["connector"]
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    sdk: str = Field(min_length=1, max_length=40)
    permissions: tuple[ToolLevel, ...] = (ToolLevel.ACT,)
    egress: tuple[str, ...] = Field(min_length=1)
    endpoints: tuple[str, ...] = Field(min_length=1)
    credentials: tuple[_Credential, ...] = ()
    data_class: DataClass
    interface: _Interface
    connect: ConnectSpec | None = None

    @model_validator(mode="after")
    def _read_only_means_get_only(self) -> _Manifest:
        if not self.permissions:
            raise ValueError("permissions may not be empty (leave the field out to mean 'act')")
        if not all(endpoint.startswith(_METHODS) for endpoint in self.endpoints):
            raise ValueError("each endpoint must be a method and a path, e.g. 'GET /items'")
        if self.level is ToolLevel.READ and not all(e.startswith(_READS) for e in self.endpoints):
            raise ValueError("it declares itself read-only but lists an endpoint that is not GET or QUERY")
        if self.connect is not None:
            if self.level is not ToolLevel.READ:
                raise ValueError("only a read-only connector can be connected from the dashboard")
            if not self.credentials:
                raise ValueError("a connector that can be connected needs a key slot under credentials")
            if self.connect.read_probe not in self.endpoints:
                raise ValueError("connect.read_probe must be one of the manifest's endpoints")
        return self

    @property
    def level(self) -> ToolLevel:
        """The highest permission declared."""
        return max(self.permissions, key=lambda level: level.rank)


def read_connector(folder: Path) -> Connector:
    """The connector in ``folder``, or :class:`ItemError` saying why it was refused."""
    manifest = _read_manifest(folder)
    return Connector(
        id=manifest.id,
        name=manifest.interface.display_name,
        category=manifest.interface.category,
        description=manifest.interface.description,
        version=manifest.version,
        level=manifest.level,
        hosts=manifest.egress,
        endpoints=manifest.endpoints,
        key_slots=tuple(credential.name for credential in manifest.credentials),
        fingerprint=fingerprint(folder),
    )


def read_connect(folder: Path) -> ConnectSpec | None:
    """The connector's ``connect:`` block, or ``None`` if it cannot be connected from the dashboard.

    Raises :class:`ItemError` exactly when :func:`read_connector` would.
    """
    return _read_manifest(folder).connect


def _read_manifest(folder: Path) -> _Manifest:
    path = folder / MANIFEST
    if not path.is_file():
        raise ItemError("registry.no_manifest", f"the folder has no {MANIFEST}")
    fields = load_mapping(read_text(path), MANIFEST)
    refuse_secrets(fields, MANIFEST)
    try:
        manifest = _Manifest.model_validate(fields)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or "the manifest"
        raise ItemError("registry.bad_manifest", f"{MANIFEST}: {where}: {first['msg']}") from None
    if manifest.id != folder.name:
        raise ItemError(
            "registry.name_mismatch", f"the connector is '{manifest.id}' but its folder is '{folder.name}'"
        )
    return manifest
