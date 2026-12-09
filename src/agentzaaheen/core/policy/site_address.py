"""The owner's site address: one https address the dashboard is also reached at (ADR-042 §8, slice 5).

Out of the box the dashboard answers at ``localhost`` only. To use it from
elsewhere (a team, or a server that runs all day), the owner puts their own
tunnel or reverse proxy in front (Cloudflare Tunnel + Access is the documented
gate) and saves its https address here, such as ``https://team.example.com``.
From then on the dashboard answers there too, and localhost keeps working:
each passkey works only at the host it was made at.

The address is checked (:func:`~agentzaaheen.core.auth.site_address`): https,
a real host name, no path, query, fragment or user name, the default port or
one explicit port. Setting, changing and clearing it are the **owner's** alone,
each signed with their own passkey for exactly that value: the challenge's
purpose names the tenant and a short hash of the address. Every save and
refusal is audited (``settings.site_address``, never the address itself) and
logged in plain words. A saved change is answered at once (``on_change``), with
no restart.
"""

from __future__ import annotations

import hashlib
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from agentzaaheen.core.auth import PasskeyError, SiteAddressError, site_address
from agentzaaheen.core.policy.access import Operation
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.passkey_approvals import PasskeyApprovals
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database, TenantSettingsRows

_HASH_CHARS = 16  # 64 bits of SHA-256: enough to tell two addresses apart


class SiteVerdict(StrEnum):
    """How saving the site address ended. Safe to log and show."""

    SAVED = "site.saved"
    NEEDS_PASSKEY = "site.needs_passkey"  # sign this exact address with a passkey, then send it again
    PASSKEY_FAILED = "site.passkey_failed"
    NOT_ALLOWED = "site.not_allowed"  # only an owner sets the site address
    NOT_HTTPS = "site.not_https"
    HAS_PATH = "site.has_path"
    HAS_USER = "site.has_user"
    BAD_HOST = "site.bad_host"
    IP_ADDRESS = "site.ip_address"
    LOCAL_NAME = "site.local_name"
    BAD_PORT = "site.bad_port"
    TOO_LONG = "site.too_long"


@dataclass(frozen=True)
class SavedSite:
    """The site address in use (``None``: localhost only), and when it was last saved."""

    address: str | None
    changed_at: datetime | None


def wanted_address(text: str | None) -> str | None:
    """The address ``text`` asks for, checked; ``None`` (or blank) clears it. Raises ``SiteAddressError``."""
    if text is None or not text.strip():
        return None
    return site_address(text)


def purpose(tenant_id: UUID, address: str | None) -> str:
    """The challenge's purpose: names exactly this address (or none), so its signature fits no other."""
    digest = hashlib.sha256((address or "").encode("utf-8")).hexdigest()[:_HASH_CHARS]
    return f"step:site:{tenant_id}:{digest}"


class SiteAddressControl:
    """Read the site address, and set, change or clear it once the owner's own passkey signed that value."""

    def __init__(  # the database, the tenant, the passkeys, the time, who to tell
        self,
        db: Database,
        tenant_id: UUID,
        *,
        passkeys: PasskeyApprovals,
        clock: Callable[[], datetime],
        on_change: Callable[[str | None], Awaitable[object] | None] | None = None,
    ) -> None:
        """``on_change`` is told each address saved (``None``: removed); it may be a coroutine.

        The web door then answers it at once, and sessions started at an address no longer used end.
        """
        self._tenant_id = tenant_id
        self._rows = TenantSettingsRows(db.scoped(tenant_id))
        self._ledger = Ledger(db, tenant_id)
        self._passkeys = passkeys
        self._clock = clock
        self._on_change = on_change

    async def read(self) -> SavedSite:
        """The site address in use now (``None`` until the owner saves one)."""
        found = await self._rows.site_address()
        return SavedSite(None, None) if found is None else SavedSite(found[0], found[1])

    async def options(self, text: str | None, *, principal: Principal) -> dict[str, Any]:
        """Options for the owner's passkey to sign exactly this address; refused if it cannot be used."""
        try:
            address = wanted_address(text)
        except SiteAddressError as exc:
            raise PasskeyError(exc.code) from None
        if not may_on_dashboard(principal.role, Operation.EDIT_TENANT_SETTINGS, self._clock()):
            raise PasskeyError(SiteVerdict.NOT_ALLOWED.value)
        return await self._passkeys.step_up_options(purpose(self._tenant_id, address), principal)

    async def save(
        self, text: str | None, credential: dict[str, Any] | None, *, principal: Principal
    ) -> SiteVerdict:
        """Save the address (``None`` or blank clears it) once the owner signed it; audited either way."""
        now = self._clock()
        try:
            address = wanted_address(text)
        except SiteAddressError as exc:
            return await self._decided(SiteVerdict(exc.code), now, principal, cleared=False)
        cleared = address is None
        if not may_on_dashboard(principal.role, Operation.EDIT_TENANT_SETTINGS, now):
            return await self._decided(SiteVerdict.NOT_ALLOWED, now, principal, cleared=cleared)
        if credential is None:
            return SiteVerdict.NEEDS_PASSKEY
        signed_at = await self._passkeys.step_up(purpose(self._tenant_id, address), credential, by=principal)
        if signed_at is None:
            return await self._decided(SiteVerdict.PASSKEY_FAILED, now, principal, cleared=cleared)
        await self._rows.put_site(address, changed_by=principal.actor, changed_at=now, step_up_at=signed_at)
        if self._on_change is not None:
            told = self._on_change(address)
            if inspect.isawaitable(told):
                await told
        log = get_logger("agentzaaheen.settings")
        if cleared:
            say(log, "site_address_cleared")
        else:
            say(log, "site_address_in_use", host=address)
        return await self._decided(SiteVerdict.SAVED, now, principal, cleared=cleared)

    async def _decided(
        self, verdict: SiteVerdict, now: datetime, principal: Principal, *, cleared: bool
    ) -> SiteVerdict:
        say(get_logger("agentzaaheen.settings"), "site_address_decided", verdict=verdict.value)
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=principal.actor,
                action="settings.site_address",
                outcome=AuditOutcome.ALLOW if verdict is SiteVerdict.SAVED else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                target_ref="settings:site",
                details={"cleared": cleared},
            )
        )
        return verdict
