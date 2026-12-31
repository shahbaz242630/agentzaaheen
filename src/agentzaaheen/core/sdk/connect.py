"""Connecting a connector from the dashboard: the proof that a pasted key can read and cannot write (F21).

A customer pastes a key; before anything is stored the connector runs two
probes through the core's one HTTP client:

- the **read probe**: one GET the connector already uses for its card. It must
  answer 2xx;
- the **write probe**: one create with a required field left out, on a route
  with no item id in its path, so even a key that *can* write changes nothing.
  It must be **refused** with the permission answer the connector declares
  (:class:`WriteRefusal`: 403 for Stripe and GitHub, 401 for Healthchecks). A
  400 or 422 means the vendor got past the permission check and complained
  about the missing field: the key can write. A 2xx means something may have
  been created: an alarm. Anything else (404, 429, 5xx, a network failure)
  proves nothing, so the key is refused too.

A route may hold a ``{setting}`` placeholder (``POST /repos/{repo}/git/blobs``),
filled by :func:`fill_path` from the connection's own settings.

Some vendors check a request's content before its permissions (Paddle answers
400 to every write, whatever the key may do), so no harmless write can tell a
read-only key from one that can write. Such a connector declares
``write_probe: unavailable`` with its reason; its write result is
:func:`write_unverified` (nothing is sent), and the key is accepted only if
the read passed **and** the owner attested they made the key with only the read
permissions listed. The verdict, the connection's probe codes and the audit
all say the write was not verified.

:func:`judge_key` accepts a key **only** if the read passed and the write was
refused as expected (or, for those vendors, was unverified and attested). A
:class:`ProbeResult` keeps the HTTP status and the
vendor's error code, never the response text and never the key; its own rules
make a verdict that does not fit its status impossible to build, so a
connector cannot report a 200 as "refused".

Everything here is pure: no network, no secrets. The connector's ``connect.py``
implements :class:`Connectable`; its ``plugin.yaml`` ``connect:`` block says how
the dashboard shows it (``core.registry.connectors``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Literal, Protocol, runtime_checkable
from urllib.parse import quote

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from agentzaaheen.core.sdk.backend import BackendHealth, BackendState, JsonReader
from agentzaaheen.core.sdk.code import RepoHealth
from agentzaaheen.core.sdk.heartbeats import HeartbeatReport
from agentzaaheen.core.sdk.revenue import RevenueBatch, RevenueRead, RevenueTotals
from agentzaaheen.core.sdk.uptime import UptimeReport

# A vendor's error code ("parameter_missing", "forbidden") or one of our reason codes ("net.timeout").
PROBE_CODE = r"^[a-z0-9][a-z0-9_.\-]{0,63}$"
_PROBE_CODE = re.compile(PROBE_CODE)
_CARD_ID = r"^[a-z0-9]+(-[a-z0-9]+)*$"
_SOURCE = r"^[a-z][a-z0-9_]{0,63}$"
_MAX_DIG = 4

# The code a write probe carries when the vendor makes it impossible (``write_probe: unavailable``).
WRITE_UNVERIFIED = "probe.write_unverified"
# A ``{setting}`` placeholder in a probe route.
PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]{0,31})\}")
_DOT_PARTS = frozenset({"", ".", ".."})
# The permission refusals a write probe may count on: anything else does not prove the key is read-only.
REFUSAL_STATUSES = frozenset({401, 403})
# The vendor checked the request's fields, so it had already let the key through the permission check.
VALIDATION_STATUSES = frozenset({400, 409, 422})

type ProbeMethod = Literal["GET", "POST"]
type CardKind = Literal["main", "clients"]
type ConnectSettings = Mapping[str, str | tuple[str, ...]]
type ConnectorBatch = (
    RevenueBatch | RevenueRead | RevenueTotals | BackendHealth | RepoHealth | HeartbeatReport | UptimeReport
)


class _Shape(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ProbeKind(StrEnum):
    """Which of the two probes."""

    READ = "read"
    WRITE = "write"


class ProbeVerdict(StrEnum):
    """How one probe ended. Only ``passed`` (read) and ``refused_as_expected`` (write) are good."""

    PASSED = "passed"
    REFUSED_AS_EXPECTED = "refused_as_expected"
    KEY_CAN_WRITE = "key_can_write"
    UNEXPECTED = "unexpected"
    UNVERIFIED = "unverified"  # a write probe the vendor makes impossible: nothing was sent


def _ok(status: int | None) -> bool:
    return status is not None and 200 <= status < 300  # the 2xx range


class ProbeResult(_Shape):
    """One probe's outcome: its verdict, the HTTP status and the vendor's error code.

    ``status`` is ``None`` when no answer came (the network failed; ``code`` then
    holds our reason code, such as ``net.timeout``). ``key_expires_at`` is set
    when the vendor said when the key ends (GitHub sends it in a header).
    Never the response text, never the key.
    """

    probe: ProbeKind
    verdict: ProbeVerdict
    status: int | None = Field(default=None, ge=100, le=599)
    code: str | None = Field(default=None, pattern=PROBE_CODE)
    key_expires_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _verdict_fits_status(self) -> ProbeResult:
        read = self.probe is ProbeKind.READ
        if self.verdict is ProbeVerdict.PASSED and not (read and _ok(self.status)):
            raise ValueError("only a read probe that answered 2xx has passed")
        if self.verdict is ProbeVerdict.REFUSED_AS_EXPECTED and (read or self.status not in REFUSAL_STATUSES):
            raise ValueError("only a write probe refused with 401 or 403 was refused as expected")
        if self.verdict is ProbeVerdict.KEY_CAN_WRITE and (
            read or not (_ok(self.status) or self.status in VALIDATION_STATUSES)
        ):
            raise ValueError("only a write probe that answered 2xx, 400, 409 or 422 shows the key can write")
        if self.verdict is ProbeVerdict.UNVERIFIED and (
            read or self.status is not None or self.code != WRITE_UNVERIFIED
        ):
            raise ValueError("only a write probe that was never sent is unverified")
        return self


class WriteRefusal(_Shape):
    """What counts as the safe answer to a connector's write probe.

    ``statuses`` are 401 and/or 403 only. ``codes``, when given, are the vendor
    error codes that must come with it (Paddle's ``forbidden``); empty means any
    code with one of those statuses.
    """

    statuses: frozenset[int] = Field(min_length=1)
    codes: frozenset[str] = frozenset()

    @model_validator(mode="after")
    def _permission_answers_only(self) -> WriteRefusal:
        if not self.statuses <= REFUSAL_STATUSES:
            raise ValueError("a write probe may only count 401 or 403 as refused")
        if not all(_PROBE_CODE.fullmatch(code) for code in self.codes):
            raise ValueError("refusal codes are lowercase codes such as 'forbidden'")
        return self


@dataclass(frozen=True)
class ProbeAnswer:
    """What the core's HTTP client got back for one probe: status, decoded JSON body, response headers.

    The body and headers are the vendor's words: untrusted, never logged,
    stored or shown. A connector only picks a code out of them
    (:func:`vendor_code`) or a date (a key's end date).
    """

    status: int
    body: Mapping[str, object] = field(default_factory=dict, repr=False)
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)  # names in lowercase

    def header(self, name: str) -> str | None:
        """One response header, by name in any case."""
        return self.headers.get(name.lower())


class ProbeHttp(Protocol):
    """The core's probe client: only a connector's declared read and write probe routes, nothing else."""

    async def probe(
        self,
        method: ProbeMethod,
        path: str,
        *,
        params: Mapping[str, str],
        body: Mapping[str, object] | None,
    ) -> ProbeAnswer:
        """Send one probe and return the answer whatever its status.

        Raises ``SourceError`` (or a subclass) only when no answer came.
        """
        ...


class CardRecipe(_Shape):
    """Which dashboard card a batch fills, and what to call it.

    A connector cannot build the card itself (cards live in the core, beyond
    the SDK), so it names the card from its manifest's ``cards`` list and its
    labels; the core builds it and judges its freshness each time it is shown.

    ``kind`` says which of the core's cards to build from the batch: ``main``
    (the default) is the card the batch's own type makes (a revenue batch makes
    the Revenue card); ``clients`` is the Clients card, counted from a revenue
    batch's subscriptions (counts only, never who).
    """

    card_id: str = Field(pattern=_CARD_ID, max_length=64)
    title: str = Field(min_length=1, max_length=40)
    source_label: str = Field(min_length=1, max_length=40)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")  # labels an MRR of zero
    kind: CardKind = "main"


class Connectable(Protocol):
    """What a connector's ``connect.py`` offers so a customer can connect it from the dashboard."""

    @property
    def source(self) -> str:
        """The connector id, e.g. ``stripe``."""
        ...

    async def read_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        """One GET the connector already uses; build the result with :func:`judge_read`."""
        ...

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        """One create with a required field left out (build the result with :func:`judge_write`).

        A connector whose manifest says ``write_probe: unavailable`` returns :func:`write_unverified`
        and sends nothing; the core does not call it then.
        """
        ...

    async def reader(self, http: JsonReader, settings: ConnectSettings, now: datetime) -> ConnectorBatch:
        """Read the connector's data once. Raises ``SourceError`` (or a subclass) only.

        A connector with no key (``key_format: none``, such as uptime) is handed the core's
        status-only client instead, which is also a :class:`StatusGetter`; it never sends a probe
        (the core does not call :meth:`read_probe` or :meth:`write_probe` for it).
        """
        ...

    def card(self, batch: ConnectorBatch) -> CardRecipe:
        """Which card ``batch`` fills (its first, if it fills several: see :class:`MultiCard`)."""
        ...


@runtime_checkable
class QuickState(Protocol):
    """A connectable whose project can stop by itself (a hosted backend). Optional.

    Between two full reads the core asks only for the project's state, about once a minute, so a pause is
    heard of soon without reading everything that often. One cheap call, never more.
    """

    async def read_state(self, http: JsonReader, settings: ConnectSettings, now: datetime) -> BackendState:
        """The project's state. Raises ``SourceError`` (or a subclass) only."""
        ...


@runtime_checkable
class MultiCard(Protocol):
    """A connectable whose one read fills several cards (Paddle: Revenue and Clients).

    Optional: a connector that fills one card implements only
    :meth:`Connectable.card`. One that fills more adds ``cards``, every card it
    fills in the order shown, the first being what ``card`` returns. Every card
    comes from the same read, so they always agree on its age.
    """

    def cards(self, batch: ConnectorBatch) -> Sequence[CardRecipe]:
        """Every card ``batch`` fills."""
        ...


def card_recipes(connectable: Connectable, batch: ConnectorBatch) -> tuple[CardRecipe, ...]:
    """Every card ``connectable`` fills from ``batch``: its ``cards`` if it has them, else its one ``card``.

    Raises ``ValueError`` if it names no card or the same card twice.
    """
    recipes = (
        tuple(connectable.cards(batch)) if isinstance(connectable, MultiCard) else (connectable.card(batch),)
    )
    ids = [recipe.card_id for recipe in recipes]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("a connector must name at least one card, and each card once")
    return recipes


def vendor_code(body: Mapping[str, object], *path: str) -> str | None:
    """The vendor's error code at ``path`` in ``body`` (such as ``"error", "code"``), if it is a plain code.

    Anything that is not a short plain code (a sentence, a number, missing) is
    dropped, so the vendor's own words never travel on.
    """
    if not path or len(path) > _MAX_DIG:
        return None
    value: object = body
    for step in path:
        if not isinstance(value, Mapping):
            return None
        value = value.get(step)
    if not isinstance(value, str):
        return None
    code = value.strip().lower()
    return code if _PROBE_CODE.fullmatch(code) else None


def judge_read(
    status: int | None, code: str | None = None, *, key_expires_at: datetime | None = None
) -> ProbeResult:
    """The read probe's result: ``passed`` on 2xx, otherwise ``unexpected``."""
    verdict = ProbeVerdict.PASSED if _ok(status) else ProbeVerdict.UNEXPECTED
    return ProbeResult(
        probe=ProbeKind.READ, verdict=verdict, status=status, code=code, key_expires_at=key_expires_at
    )


def judge_write(status: int | None, code: str | None, refusal: WriteRefusal) -> ProbeResult:
    """The write probe's result, against the refusal the connector declares.

    2xx, 400, 409 and 422 show the key can write; the declared 401/403 (with
    one of its codes, if any are named) is the safe answer; anything else
    (404 before the permission check, 429, 5xx, no answer) proves nothing.
    """
    if _ok(status) or status in VALIDATION_STATUSES:
        verdict = ProbeVerdict.KEY_CAN_WRITE
    elif status in refusal.statuses and (not refusal.codes or code in refusal.codes):
        verdict = ProbeVerdict.REFUSED_AS_EXPECTED
    else:
        verdict = ProbeVerdict.UNEXPECTED
    return ProbeResult(probe=ProbeKind.WRITE, verdict=verdict, status=status, code=code)


def probe_failed(probe: ProbeKind, reason_code: str) -> ProbeResult:
    """A probe that got no answer at all (``reason_code``: ``net.timeout``, ``source.unavailable``...)."""
    code = reason_code.lower()
    return ProbeResult(
        probe=probe, verdict=ProbeVerdict.UNEXPECTED, code=code if _PROBE_CODE.fullmatch(code) else None
    )


async def judge_writes(
    http: ProbeHttp, paths: Sequence[str], refusal: WriteRefusal, *, code_at: Sequence[str] = ()
) -> ProbeResult:
    """Each write probe in turn (``POST`` with ``{}``), stopping at the first that is not refused.

    For a connector whose manifest lists several ``write_probes`` (keys with a permission per
    resource): ``paths`` are its routes, settings already placed (:func:`fill_path`), in manifest
    order. The result is the first answer that was not the declared refusal, or the last refusal when
    all were refused. ``code_at`` is where the vendor's error code sits in the body, if it sends one.
    The core still checks every declared route was sent and refused before it believes it.
    """
    result = probe_failed(ProbeKind.WRITE, "connect.no_write_route")
    for path in paths:
        answer = await http.probe("POST", path, params={}, body={})
        code = vendor_code(answer.body, *code_at) if code_at else None
        result = judge_write(answer.status, code, refusal)
        if result.verdict is not ProbeVerdict.REFUSED_AS_EXPECTED:
            return result
    return result


def write_unverified() -> ProbeResult:
    """The write result of a connector whose vendor makes a harmless write probe impossible (nothing sent)."""
    return ProbeResult(probe=ProbeKind.WRITE, verdict=ProbeVerdict.UNVERIFIED, code=WRITE_UNVERIFIED)


def fill_path(template: str, settings: ConnectSettings) -> str:
    """``template`` with each ``{name}`` replaced by the setting ``name``, each part URL-encoded.

    A value may hold at most one ``/`` (``owner/name``), and no part of it may be
    empty, ``.`` or ``..``, so a setting can never climb out of its place in the
    path. Raises ``ValueError`` for a missing, listed or unusable value. The
    manifest's patterns are checked by the core before any probe is sent
    (``ConnectSpec.probe_routes``); this only places the value safely.
    """

    def one(match: re.Match[str]) -> str:
        value = settings.get(match.group(1))
        if not isinstance(value, str):
            raise ValueError(f"the route needs the setting '{match.group(1)}' as plain text")
        parts = value.split("/")
        if len(parts) > 2 or any(part in _DOT_PARTS for part in parts):  # owner/name
            raise ValueError(f"the setting '{match.group(1)}' cannot be placed in a path")
        return "/".join(quote(part, safe="") for part in parts)

    return PLACEHOLDER.sub(one, template)


class KeyReason(StrEnum):
    """Why a key was accepted or refused. Safe to log, store and show."""

    ACCEPTED = "connect.accepted"
    ACCEPTED_WRITE_UNVERIFIED = "connect.accepted_write_unverified"
    # Every write probe refused, and the owner attested for writes no probe can test (``attest: required``).
    ACCEPTED_PROVEN_AND_ATTESTED = "connect.accepted_proven_and_attested"
    NOT_ATTESTED = "connect.not_attested"
    WRITE_WENT_THROUGH = "connect.write_went_through"
    KEY_CAN_WRITE = "connect.key_can_write"
    READ_REFUSED = "connect.read_refused"
    READ_FAILED = "connect.read_failed"
    WRITE_UNEXPECTED = "connect.write_unexpected"


_SAYS: Mapping[KeyReason, str] = {
    KeyReason.ACCEPTED: "The key can read, and it was refused when it tried to change something, so it is "
    "read-only. It can be connected.",
    KeyReason.ACCEPTED_WRITE_UNVERIFIED: "The key can read. This service does not let us test that a key "
    "cannot change things, so that was not verified: it is connected because you confirmed you made it "
    "with only the read permissions listed.",
    KeyReason.ACCEPTED_PROVEN_AND_ATTESTED: "The key can read, and it was refused on every change we could "
    "test. Some changes cannot be tested safely, so for those it is connected on your word that you made it "
    "with Read permissions only and no Write permission anywhere.",
    KeyReason.NOT_ATTESTED: "This service does not let us test that a key cannot change things, so the "
    "key was not stored. Confirm you made it with only the read permissions listed, then connect again.",
    KeyReason.WRITE_WENT_THROUGH: "The key was able to create something when we tested it, so it is not "
    "read-only and was not stored. Check the service for anything new, delete this key there, and make a "
    "read-only one.",
    KeyReason.KEY_CAN_WRITE: "The key is allowed to change things (the service checked the test request's "
    "fields instead of refusing it), so it was not stored. Make a read-only key with only the read "
    "permissions listed.",
    KeyReason.READ_REFUSED: "The service refused the key when reading (http {status}), so it was not "
    "stored. Check the key was copied whole and has the read permissions listed.",
    KeyReason.READ_FAILED: "The read test did not work (http {status}, {code}), so the key was not stored. "
    "Try again in a few minutes; if it keeps happening the service may be down.",
    KeyReason.WRITE_UNEXPECTED: "The service gave an answer we did not expect when we checked the key cannot "
    "change things (http {status}, {code}), so we cannot prove it is read-only and it was not stored. Try "
    "again in a few minutes.",
}


class KeyVerdict(_Shape):
    """Whether a pasted key may be connected, and why in plain English.

    ``alarm`` is set when the write probe answered 2xx: something may have been
    created at the vendor, so the owner must be told at once.
    """

    accepted: bool
    reason: KeyReason
    alarm: bool
    says: str = Field(min_length=1, max_length=400)
    read: ProbeResult
    write: ProbeResult

    @model_validator(mode="after")
    def _accepted_only_when_proven(self) -> KeyVerdict:
        passed = self.read.verdict is ProbeVerdict.PASSED
        proven = passed and self.write.verdict is ProbeVerdict.REFUSED_AS_EXPECTED
        attested = passed and self.write.verdict is ProbeVerdict.UNVERIFIED
        good = {
            KeyReason.ACCEPTED: proven,
            KeyReason.ACCEPTED_PROVEN_AND_ATTESTED: proven,
            KeyReason.ACCEPTED_WRITE_UNVERIFIED: attested,
        }
        if self.accepted != good.get(self.reason, False):
            raise ValueError(
                "a key is accepted only when its read passed and its write was refused (or, where no write "
                "can be tested, the owner attested it is read-only)"
            )
        if self.alarm != _ok(self.write.status):
            raise ValueError("the alarm rings exactly when the write probe answered 2xx")
        return self

    @property
    def write_unverified(self) -> bool:
        """Accepted with writes untested: the vendor allows no write probe; the owner attested it."""
        return self.reason is KeyReason.ACCEPTED_WRITE_UNVERIFIED


def judge_key(
    read: ProbeResult, write: ProbeResult, *, attested: bool = False, attest_rest: bool = False
) -> KeyVerdict:
    """Accept the key only if ``read`` passed **and** ``write`` was refused as expected.

    The worst finding wins: a write that went through, then a key that can
    write, then a read that failed, then a write answer that proves nothing.
    A write that is :func:`write_unverified` (the vendor allows no harmless
    write probe) is accepted only with a passed read **and** ``attested``: the
    owner confirmed they made the key with only the read permissions listed.
    With ``attest_rest`` (``attest: required``: some writes cannot be probed)
    a key whose probes all passed is accepted only if ``attested`` too.
    """
    if read.probe is not ProbeKind.READ or write.probe is not ProbeKind.WRITE:
        raise ValueError("judge_key takes the read probe's result first, then the write probe's")
    unverified = write.verdict is ProbeVerdict.UNVERIFIED
    if unverified and read.verdict is ProbeVerdict.PASSED:
        reason = KeyReason.ACCEPTED_WRITE_UNVERIFIED if attested else KeyReason.NOT_ATTESTED
        return KeyVerdict(
            accepted=attested, reason=reason, alarm=False, says=_SAYS[reason], read=read, write=write
        )
    if _ok(write.status):
        reason = KeyReason.WRITE_WENT_THROUGH
    elif write.verdict is ProbeVerdict.KEY_CAN_WRITE:
        reason = KeyReason.KEY_CAN_WRITE
    elif read.verdict is not ProbeVerdict.PASSED:
        reason = KeyReason.READ_REFUSED if read.status in REFUSAL_STATUSES else KeyReason.READ_FAILED
    elif write.verdict is not ProbeVerdict.REFUSED_AS_EXPECTED:
        reason = KeyReason.WRITE_UNEXPECTED
    elif attest_rest:
        reason = KeyReason.ACCEPTED_PROVEN_AND_ATTESTED if attested else KeyReason.NOT_ATTESTED
    else:
        reason = KeyReason.ACCEPTED
    failed = read if reason in {KeyReason.READ_REFUSED, KeyReason.READ_FAILED} else write
    status = "no answer" if failed.status is None else str(failed.status)
    says = _SAYS[reason].format(status=status, code=failed.code or "no code")
    return KeyVerdict(
        accepted=reason in {KeyReason.ACCEPTED, KeyReason.ACCEPTED_PROVEN_AND_ATTESTED},
        reason=reason,
        alarm=_ok(write.status),
        says=says,
        read=read,
        write=write,
    )
