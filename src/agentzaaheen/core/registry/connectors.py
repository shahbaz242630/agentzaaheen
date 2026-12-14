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
``key_format: none`` marks a connector that needs no key at all (uptime): it
asks only for settings, sends no probes and stores nothing in the vault.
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
MAX_WRITES = 16  # write probe routes a connect block may list
KEYLESS = "none"  # ``key_format: none``: a connector that needs no key (uptime watches public addresses)
# ``key_format: oauth``: the customer signs in at the provider with their own OAuth app (ADR-045, Gmail).
OAUTH = "oauth"
# The vault slots an OAuth connector keeps: the reader's refresh token, and the customer's client secret.
OAUTH_SLOTS = ("oauth_reader", "oauth_client_secret")
# What each provider's reader may ask for, and nothing else: the token proves read-only (ADR-045 decision 2).
# Never ``mail.google.com/``, ``gmail.modify``, ``gmail.compose``, ``gmail.send``, ``gmail.insert``, settings.
READER_SCOPES: dict[str, frozenset[str]] = {
    "google": frozenset({"https://www.googleapis.com/auth/gmail.readonly"}),
    # Microsoft Graph, delegated only (ADR-045 E2): read mail, read the signed-in person's own profile (the
    # mailbox's address), and a refresh token. Never Mail.ReadWrite, Mail.Send, Mail.Read.Shared or .default.
    "microsoft": frozenset(
        {"https://graph.microsoft.com/Mail.Read", "https://graph.microsoft.com/User.Read", "offline_access"}
    ),
}
# The one more scope an owner may opt in to, per provider (ADR-SEC-020): delegated Mail.Read.Shared reads the
# shared mailboxes the signed-in person already has Full Access to, and only those the owner lists. Google has
# none. Never Mail.Send.Shared, Mail.ReadWrite.Shared or an application permission.
SHARED_READ_SCOPES: dict[str, frozenset[str]] = {
    "google": frozenset(),
    "microsoft": frozenset({"https://graph.microsoft.com/Mail.Read.Shared"}),
}
# The one host each provider's reads go to. Its sign-in and token addresses are fixed in the core's code.
PROVIDER_EGRESS: dict[str, tuple[str, ...]] = {
    "google": ("gmail.googleapis.com",),
    "microsoft": ("graph.microsoft.com",),
}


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


def _key_format(value: object) -> object:
    """``none`` (no key), ``oauth`` (a sign-in), or a pattern :func:`_check_pattern` accepts."""
    if value in (KEYLESS, OAUTH):
        return value
    return _check_pattern(value) if isinstance(value, str) else value


type KeyFormat = Annotated[str, BeforeValidator(_key_format)]


class _Setting(_Strict):
    """One non-secret setting the dashboard asks for (a repository name, a project's address).

    ``public`` (a ``url`` or a ``list`` of them): each value is a web address the core will
    fetch, so before it is accepted, and again before each read, it must be ``https://`` and
    every address its name points to must be on the public internet (``core.net.public``).
    """

    name: str = Field(pattern=_SETTING_NAME)
    label: str = Field(min_length=1, max_length=60)
    kind: Literal["string", "url", "list"] = "string"
    required: bool = True
    pattern: Pattern | None = None
    public: bool = False

    @model_validator(mode="after")
    def _not_a_secret(self) -> _Setting:
        if is_sensitive_key(self.name):
            raise ValueError(
                f"setting '{self.name}' sounds like a secret; secrets go in the key, not settings"
            )
        if self.public and self.kind == "string":
            raise ValueError(f"setting '{self.name}' is public: it must be a url or a list of urls")
        return self


class _Guide(_Strict):
    """How to make a read-only key: steps in order, and a link straight to the vendor's page for it.

    ``deep_link`` may be left out only by a connector with no key (there is no vendor page to open).
    """

    steps: tuple[Annotated[str, Field(min_length=1, max_length=200)], ...] = Field(
        min_length=1, max_length=12
    )
    deep_link: str | None = Field(default=None, min_length=9, max_length=300)

    @model_validator(mode="after")
    def _https_only(self) -> _Guide:
        if self.deep_link is None:
            return self
        parts = urlsplit(self.deep_link)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ValueError("deep_link must be a plain https:// address")
        return self


class _KeyRefusal(_Strict):
    """A kind of key to refuse with its own plain words (Stripe's full-power ``sk_`` keys).

    Checked before ``key_format``, so the person learns *why* that key is wrong, not only
    that it is. ``says`` is our own sentence; it never quotes the key.
    """

    pattern: Pattern
    says: str = Field(min_length=1, max_length=200)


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


class OAuthSpec(_Strict):
    """The ``oauth:`` block of a ``key_format: oauth`` connector (ADR-045 slice E1).

    ``provider`` picks the sign-in and token addresses, which are fixed in the core's code
    and never read from here. ``reader_scopes`` must be scopes that provider's reader may
    ask for (:data:`READER_SCOPES`): for Google, ``gmail.readonly`` only; for Microsoft (E2), Graph's
    delegated ``Mail.Read`` and ``User.Read`` and ``offline_access`` only.

    ``shared_scopes`` (ADR-SEC-020) is what an owner may opt in to on top, when connecting, to read shared
    mailboxes: only :data:`SHARED_READ_SCOPES` (Microsoft's delegated ``Mail.Read.Shared``). Empty: no opt-in.
    """

    provider: Literal["google", "microsoft"]
    reader_scopes: tuple[Annotated[str, Field(min_length=1, max_length=120)], ...] = Field(
        min_length=1, max_length=4
    )
    shared_scopes: tuple[Annotated[str, Field(min_length=1, max_length=120)], ...] = Field(
        default=(), max_length=1
    )

    @model_validator(mode="after")
    def _read_only_scopes(self) -> OAuthSpec:
        if len(self.reader_scopes) != len(set(self.reader_scopes)):
            raise ValueError("reader_scopes lists the same scope twice")
        wider = sorted(set(self.reader_scopes) - READER_SCOPES[self.provider])
        if wider:
            raise ValueError(f"a reader may not ask for {', '.join(wider)}: only read-only scopes")
        unshared = sorted(set(self.shared_scopes) - SHARED_READ_SCOPES[self.provider])
        if unshared:
            raise ValueError(
                f"shared_scopes may not name {', '.join(unshared)}: only reading shared mailboxes"
            )
        return self

    @property
    def scopes(self) -> frozenset[str]:
        """The reader's scopes as a set: what a granted token must hold, exactly."""
        return frozenset(self.reader_scopes)

    @property
    def shared(self) -> frozenset[str]:
        """The scopes an owner's "Also read shared mailboxes" adds (ADR-SEC-020); empty if not offered."""
        return frozenset(self.shared_scopes)


class ConnectSpec(_Strict):
    """The ``connect:`` block: how a customer connects this connector from the dashboard (F21).

    ``read_probe`` is one of the manifest's ``GET`` endpoints; ``write_probe`` is
    a ``POST`` to a route with no item id in its path, sent with a required field
    left out, which a read-only key must be refused (``core.sdk.connect``). A
    route may name a setting as ``{name}`` (``POST /repos/{repo}/git/blobs``): it
    must be a required text setting with a pattern, and its value is checked
    against that pattern before it is placed (:meth:`probe_routes`).

    ``write_probes`` (instead of ``write_probe``) lists several such routes, for
    vendors whose keys hold a permission per resource (Stripe): the key must be
    refused on **every** one, and the daily re-check runs them all again.
    ``attest: required`` adds the owner's word on top of the probes, for vendors
    where some writes cannot be probed harmlessly: the key is accepted only if
    every probe was refused **and** the owner attested it can write nothing.

    ``write_probe: unavailable`` (with an ``unverified_reason``) is for vendors
    that check a request's content before its permissions, so no harmless write
    can be tested: the key is then accepted only with the owner's attestation.

    ``key_format: none`` is a connector that needs **no key** (uptime: it only
    asks public addresses for their status). It has no key label, read
    permissions, probes, expiry or key refusals, and must ask for at least one
    required setting; a ``public`` setting's addresses are checked to be public
    before it is connected. Every other block loads exactly as before.

    ``key_format: oauth`` (with an ``oauth:`` block) is a connector the customer
    signs in to with their **own** OAuth app (Gmail, ADR-045): no pasted key, no
    probes, settings, key words or expiry here. The proof is the grant itself: its
    scopes must equal ``oauth.reader_scopes`` exactly (ADR-SEC-016 amendment b).
    """

    display_name: str = Field(min_length=1, max_length=40)
    applies_to: Literal["any"] | tuple[Annotated[str, Field(pattern=ITEM_ID, max_length=64)], ...] = Field(
        min_length=1
    )
    key_format: KeyFormat
    key_label: str | None = Field(default=None, min_length=1, max_length=60)
    # Kinds of key refused with their own words before the format is checked (Stripe's sk_ keys).
    key_refusals: tuple[_KeyRefusal, ...] = Field(default=(), max_length=4)
    settings: tuple[_Setting, ...] = Field(default=(), max_length=8)
    guide: _Guide
    required_read_permissions: tuple[Annotated[str, Field(min_length=1, max_length=80)], ...] = Field(
        default=(), max_length=20
    )
    read_probe: str | None = Field(default=None, pattern=r"^GET /")
    write_probe: str | None = Field(default=None, pattern=r"^(POST /|unavailable$)")
    # Several write probes, every one of which a read-only key must be refused (Stripe's restricted keys
    # hold a permission per resource, so one refused route proves nothing about the others).
    write_probes: tuple[Annotated[str, Field(pattern=r"^POST /")], ...] = Field(
        default=(), max_length=MAX_WRITES
    )
    # ``required``: the probes must all be refused **and** the owner must attest the key has no write
    # permission anywhere, for vendors where some writes cannot be probed harmlessly (Stripe's refunds).
    attest: Literal["required"] | None = None
    # Why no harmless write probe exists (only with ``write_probe: unavailable``): shown and logged.
    unverified_reason: str | None = Field(default=None, min_length=1, max_length=200)
    cards: tuple[Annotated[str, Field(pattern=ITEM_ID, max_length=64)], ...] = Field(
        min_length=1, max_length=8
    )
    reread: Duration
    recheck: Duration = timedelta(days=1)
    expiry: Expiry | None = None
    oauth: OAuthSpec | None = None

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
        if self.uses_oauth or self.oauth is not None:
            self._oauth_fits()
            return self
        if self.keyless:
            self._keyless_fits()
            return self
        missing = [
            name
            for name, value in (
                ("key_label", self.key_label),
                ("required_read_permissions", self.required_read_permissions or None),
                ("read_probe", self.read_probe),
                ("write_probe", self.write_probe or (self.write_probes or None)),
                ("expiry", self.expiry),
                ("guide.deep_link", self.guide.deep_link),
            )
            if value is None
        ]
        if missing:
            raise ValueError(f"a connector with a key needs {', '.join(missing)}")
        if self.write_probe is not None and self.write_probes:
            raise ValueError("give write_probe or write_probes, not both")
        if len(self.write_probes) != len(set(self.write_probes)):
            raise ValueError("write_probes lists the same route twice")
        if self.attest is not None and not self.write_routes:
            raise ValueError("attest: required adds the owner's word to write probes; give write_probe(s)")
        for route in self._routes():
            self._check_route(route)
        unavailable = self.write_probe == WRITE_UNAVAILABLE
        if unavailable != (self.unverified_reason is not None):
            raise ValueError("write_probe: unavailable needs an unverified_reason, and only it may have one")
        return self

    def _keyless_fits(self) -> None:
        """A connector with no key has nothing to prove: no probes, permissions, expiry or key words."""
        given = [
            name
            for name, value in (
                ("key_label", self.key_label),
                ("key_refusals", self.key_refusals or None),
                ("required_read_permissions", self.required_read_permissions or None),
                ("read_probe", self.read_probe),
                ("write_probe", self.write_probe),
                ("write_probes", self.write_probes or None),
                ("attest", self.attest),
                ("unverified_reason", self.unverified_reason),
                ("expiry", self.expiry),
            )
            if value is not None
        ]
        if given:
            raise ValueError(f"key_format: none has no key, so it may not give {', '.join(given)}")
        if not any(setting.required for setting in self.settings):
            raise ValueError("key_format: none reads only what its settings name: give a required setting")

    def _oauth_fits(self) -> None:
        """A sign-in connector proves itself by its grant's scopes: no key, probes, settings or expiry."""
        if not self.uses_oauth or self.oauth is None:
            raise ValueError("an oauth: block goes with key_format: oauth, and key_format: oauth needs one")
        given = [
            name
            for name, value in (
                ("key_label", self.key_label),
                ("key_refusals", self.key_refusals or None),
                ("settings", self.settings or None),
                ("read_probe", self.read_probe),
                ("write_probe", self.write_probe),
                ("write_probes", self.write_probes or None),
                ("attest", self.attest),
                ("unverified_reason", self.unverified_reason),
                ("expiry", self.expiry),
            )
            if value is not None
        ]
        if given:
            raise ValueError(
                f"key_format: oauth proves itself by its scopes, so it may not give {', '.join(given)}"
            )
        if self.guide.deep_link is None:
            raise ValueError(
                "key_format: oauth needs guide.deep_link (where the customer makes their OAuth app)"
            )

    @property
    def keyless(self) -> bool:
        """Whether this connector needs no key (``key_format: none``)."""
        return self.key_format == KEYLESS

    @property
    def uses_oauth(self) -> bool:
        """Whether the customer signs in with their own OAuth app instead of pasting a key."""
        return self.key_format == OAUTH

    @property
    def expiry_kind(self) -> Literal["header", "ask", "default", "none"]:
        """How the key's end date is known; ``none`` for a connector with no key."""
        return "none" if self.expiry is None else self.expiry.kind

    def key_refused(self, key: str) -> str | None:
        """The manifest's own words for a kind of key it refuses (``sk_`` for Stripe), if ``key`` is one."""
        for refusal in self.key_refusals:
            if len(key) <= MAX_KEY_CHARS and _compiled(refusal.pattern).fullmatch(key) is not None:
                return refusal.says
        return None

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
        """The probe routes, read first; none for a connector with no key."""
        if self.read_probe is None:
            return ()
        return (self.read_probe, *self.write_routes)

    @property
    def write_routes(self) -> tuple[str, ...]:
        """Every write probe route in order: ``write_probes``, else the one ``write_probe``; maybe none."""
        if self.write_probes:
            return self.write_probes
        if self.write_probe is None or self.write_probe == WRITE_UNAVAILABLE:
            return ()
        return (self.write_probe,)

    @property
    def needs_attestation(self) -> bool:
        """Whether the owner must attest the key is read-only: no write probe, or ``attest: required``."""
        if self.keyless or self.uses_oauth:  # nothing pasted: nothing to attest
            return False
        return not self.write_provable or self.attest == "required"

    @property
    def write_provable(self) -> bool:
        """Whether a harmless write probe exists (``False``: ``write_probe: unavailable``, or no key)."""
        return bool(self.write_routes)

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
        """Whether a pasted key has the right shape (checked before anything is sent); never, with no key."""
        if self.keyless or self.uses_oauth:
            return False
        return len(key) <= MAX_KEY_CHARS and _compiled(self.key_format).fullmatch(key) is not None

    def setting_problem(self, name: str, value: str) -> str | None:
        """Why one setting's value is not usable (in plain English), or ``None`` if it is fine."""
        setting = next((s for s in self.settings if s.name == name), None)
        if setting is None:
            return f"there is no setting called '{name}'"
        if len(value) > MAX_SETTING_CHARS or not value.isprintable():
            return f"{setting.label} is too long or holds characters that cannot be typed"
        if (setting.kind == "url" or setting.public) and urlsplit(value).scheme != "https":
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
            if self.connect.keyless:
                if self.credentials:
                    raise ValueError("a connector with key_format: none may not list credentials")
            elif self.connect.oauth is not None:
                self._oauth_manifest(self.connect.oauth)
            elif not self.credentials:
                raise ValueError("a connector that can be connected needs a key slot under credentials")
            elif self.connect.read_probe not in self.endpoints:
                raise ValueError("connect.read_probe must be one of the manifest's endpoints")
        return self

    def _oauth_manifest(self, oauth: OAuthSpec) -> None:
        """A sign-in connector names its two vault slots and reads only from its provider's one host."""
        if tuple(sorted(c.name for c in self.credentials)) != tuple(sorted(OAUTH_SLOTS)):
            raise ValueError(
                f"a connector with key_format: oauth lists exactly the credentials {OAUTH_SLOTS}"
            )
        if self.egress != PROVIDER_EGRESS[oauth.provider]:
            raise ValueError(f"a {oauth.provider} reader's egress is {list(PROVIDER_EGRESS[oauth.provider])}")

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
