"""Outlook connector: a mailbox's Inbox, read only, through the customer's own Entra app (ADR-045 slice E2).

What it does:
    Nothing in code: this folder is its reviewed manifest (``plugin.yaml``).
    The core does every step itself, so no plugin code ever holds a token:
    the Connect wizard's sign-in with PKCE against the customer's own directory,
    the exact-scope proof (``core.sdk.email.judge_grant``, after
    ``core.sdk.email.graph_scopes``), the read probe, the vault slots (a rotated
    refresh token replaces the old one), the poller (``core.runner.email_poll``)
    and the reads (``core.net.outlook``, Graph's delta query).

Public interface:
    ``plugin.yaml`` only: ``key_format: oauth``, provider ``microsoft``, the
    delegated reader scopes ``Mail.Read``, ``User.Read`` and ``offline_access``,
    and the guide the wizard shows.

How to test:
    ``uv run pytest tests/unit/test_registry_connect.py tests/unit/test_net_outlook.py
    tests/unit/test_policy_email_outlook.py`` (fake Microsoft; never the real one).

Must never:
    Ask for Mail.ReadWrite, Mail.Send, Mail.Read.Shared, ``.default`` or any
    application permission; send, move, flag or delete mail; download an
    attachment; show an email's words on a page.
"""
