"""Migration 0066: replying from an Outlook connection's shared mailboxes (ADR-SEC-002 amendment b, 18 Dec 2026).

An owner may add a mailbox's sender with "Also reply from shared mailboxes" (offered only when the connection
reads shared mailboxes, ADR-SEC-020). The sender's sign-in then asks for delegated ``Mail.Send.Shared`` too, and
at every refresh its grant must equal exactly the set it asked for, both ways.

- ``email_senders.shared_send``: whether the sender asked for ``Mail.Send.Shared``. ``false`` for every sender
  added before (they keep working unchanged and can never reply from a shared mailbox); written only when a
  sender is added (again).

Nothing else changes: which mailbox an email came to is already kept (``email_messages.mailbox``, 0063), and
which shared mailboxes are read is the owner's list (``email_shared_mailboxes``, 0063).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "shared_mailbox_replies"

SQL = r"""
ALTER TABLE agentzaaheen.email_senders ADD COLUMN shared_send boolean NOT NULL DEFAULT false;
GRANT UPDATE (shared_send) ON agentzaaheen.email_senders TO agentzaaheen_app;
"""
