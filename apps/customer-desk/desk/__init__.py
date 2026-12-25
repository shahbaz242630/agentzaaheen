"""Customer Desk: the judges' demo, a small app on its own (ADR-SEC-025).

What it does:
    Gives each visitor their own made-up shop with an inbox. An agent sorts the
    emails, looks up orders and the shop's policy, writes replies and proposes
    changes; the visitor approves the exact text before anything happens.

How it fits together:
    ``config`` settings · ``store`` the SQLite file · ``seed`` the made-up shop ·
    ``limits`` spend and sign-in limits · ``model`` the metered door to Claude ·
    ``checks`` code checks on drafts and actions · ``agent`` one email from read to
    waiting · ``runner`` many emails at once · ``approvals`` the only way out ·
    ``lessons`` what the owner taught · ``api`` the web · ``main`` starts it ·
    ``evaluate`` and ``evaluate_site`` measure it (never in the image).

Must never:
    Be imported by ``src/`` or ``tools/``, or be copied into the customers' image.
    Send or change anything without an approved, unused digest.
    Hold real customers' data.
"""
