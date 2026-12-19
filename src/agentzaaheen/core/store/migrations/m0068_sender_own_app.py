"""Migration 0068: a mailbox's sender signs in with its own OAuth app (ADR-SEC-002 amendment c, 19 Dec 2026).

The sender used to sign in with the reader's own OAuth app. Microsoft then merges every scope ever consented
to one app into every token of it, so adding ``Mail.Send`` to the reader's app widened the reader's token (the
reader stopped: ``email.scopes_widened``) and the sender's token carried read scopes
(``connections.sender_scopes_extra``). The sender now has an app of its own that holds only send scopes:

- ``email_senders.client_id``: the sender app's client id (not secret; Google's ``...apps.googleusercontent.com``
  or Microsoft's Application (client) ID, a GUID). Its client secret is sealed in the vault beside the sender's
  refresh token (``oauth_sender_secret``), never here.
- ``email_senders.tenant``: the Microsoft directory of the sender's app (``NULL`` for Google).

Both are ``NULL`` on every sender added before: such a sender used the reader's app, so it cannot be refreshed
any more and must be added again (the app says so in plain words; nothing is guessed). Both are written only
when a sender is added (again).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "sender_own_app"

SQL = r"""
ALTER TABLE agentzaaheen.email_senders
    ADD COLUMN client_id text CHECK (char_length(client_id) BETWEEN 8 AND 200 AND client_id ~ '^[A-Za-z0-9._-]+$'),
    ADD COLUMN tenant text CHECK (char_length(tenant) BETWEEN 3 AND 253 AND tenant ~ '^[a-z0-9.-]+$');
GRANT UPDATE (client_id, tenant) ON agentzaaheen.email_senders TO agentzaaheen_app;
"""
