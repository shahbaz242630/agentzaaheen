"""Proving it is the Chairman: passkeys (WebAuthn, Windows Hello) for approvals and sign-in.

ADR-SEC-007 (approvals) and ADR-SEC-010 (sign-in sessions).

What it does:
    Makes the options a browser needs to set up a passkey or sign one
    challenge, and checks the answers with the ``webauthn`` library
    (signature, origin, site name, user verification, counter). Keeps the
    open challenges: one per purpose, used once, two minutes. Keeps who is
    signed in (``Sessions``: token hashes in memory, 3 h idle, 12 h at most)
    and the wait after failed sign-ins (``SignInWait``).

Public interface:
    ``Site``, ``Challenges``, ``enrol_options``, ``verify_enrol``,
    ``approve_options``, ``verify_approval``, ``NewPasskey``, ``KnownPasskey``, ``PasskeyUser``,
    ``credential_id_of``, ``credential_ref``,
    ``PasskeyError``, ``CHALLENGE_TTL``, ``SIGN_IN``, ``FIRST_RUN``, ``ADD``; ``Sessions``, ``SessionCheck``,
    ``Started``, ``SignInWait``, ``IDLE_AFTER``, ``LONGEST``, ``MAX_LIVE`` (sessions per person);
    ``Sites``, ``site_address``, ``site_of``, ``SiteAddressError``, ``current_site``, ``through``,
    ``is_local``, ``LOCAL_RP_ID`` (this computer's address and the owner's https site address, ADR-042 §8).

How to test:
    ``uv run pytest tests/unit/test_auth_passkeys.py tests/unit/test_auth_sessions.py``
    (a software authenticator; no browser).

Must never:
    Accept an answer without user verification, for another origin or site
    name, for a challenge that was used, expired or issued for another
    purpose; parse WebAuthn data itself; store a private key; touch the
    database, the network or the vault; keep a session token itself (only its hash).
"""

from agentzaaheen.core.auth.passkeys import (
    ADD,
    CHALLENGE_TTL,
    FIRST_RUN,
    SIGN_IN,
    Challenges,
    KnownPasskey,
    NewPasskey,
    PasskeyError,
    PasskeyUser,
    Site,
    approve_options,
    challenge_of,
    credential_id_of,
    credential_ref,
    enrol_options,
    verify_approval,
    verify_enrol,
)
from agentzaaheen.core.auth.sessions import (
    IDLE_AFTER,
    LONGEST,
    MAX_LIVE,
    SessionCheck,
    Sessions,
    SignInWait,
    Started,
)
from agentzaaheen.core.auth.sites import (
    LOCAL_RP_ID,
    SiteAddressError,
    Sites,
    current_site,
    is_local,
    site_address,
    site_of,
    through,
)

__all__ = [
    "ADD",
    "CHALLENGE_TTL",
    "FIRST_RUN",
    "IDLE_AFTER",
    "LOCAL_RP_ID",
    "LONGEST",
    "MAX_LIVE",
    "SIGN_IN",
    "Challenges",
    "KnownPasskey",
    "NewPasskey",
    "PasskeyError",
    "PasskeyUser",
    "SessionCheck",
    "Sessions",
    "SignInWait",
    "Site",
    "SiteAddressError",
    "Sites",
    "Started",
    "approve_options",
    "challenge_of",
    "credential_id_of",
    "credential_ref",
    "current_site",
    "enrol_options",
    "is_local",
    "site_address",
    "site_of",
    "through",
    "verify_approval",
    "verify_enrol",
]
