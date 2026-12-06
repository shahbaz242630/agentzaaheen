"""Gmail connector: a mailbox's Inbox, read only, through the customer's own OAuth app (ADR-045 slice E1).

What it does:
    Nothing in code: this folder is its reviewed manifest (``plugin.yaml``).
    The core does every step itself, so no plugin code ever holds a token:
    the Connect wizard's sign-in with PKCE, the exact-scope proof
    (``core.sdk.email.judge_scopes``), the read probe, the vault slots, the
    poller (``core.runner.email_poll``) and the reads (``core.net.gmail``).

Public interface:
    ``plugin.yaml`` only: ``key_format: oauth``, provider ``google``, the one
    reader scope ``gmail.readonly``, and the guide the wizard shows.

How to test:
    ``uv run pytest tests/unit/test_registry_connect.py tests/unit/test_net_gmail.py
    tests/unit/test_policy_email_connect.py`` (fake Google; never the real one).

Must never:
    Ask for a scope wider than ``gmail.readonly``; send, change, label or
    delete mail; download an attachment; show an email's words on a page.
"""
