"""Migration 0041: Outlook mailboxes beside Gmail ones (ADR-045 slice E2).

An Outlook mailbox is read through Microsoft Graph and kept in the same two
tables as a Gmail one (0039, connector ``outlook``). Two things did not fit:

- **Graph's ids are longer.** A Graph message or conversation id is url-safe
  base64 of about 150 characters that may end in ``=`` padding
  (``AAMkAG...AAA=``). Both id CHECKs now take up to 256 such characters and at
  most two ``=`` at the end. Still never a ``/``, ``?`` or ``.``, so an id stays
  one path segment, and every Gmail id still fits.
- **Graph has no history id.** Its delta query goes on from a state token.
  ``history_id`` takes digits only, so ``email_mailboxes`` gains
  ``sync_cursor``: ``skip:<token>`` (the round has more pages) or
  ``delta:<token>`` (the round is done). Only the token Microsoft gave is kept,
  never its link: the address is rebuilt in code, so a stored value can never
  send a read anywhere else. The app may move it like the history id.

Nothing else changes: the walls, the 30-day body rule and the privileges stay.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "outlook_mail"

SQL = r"""
ALTER TABLE agentzaaheen.email_messages
    DROP CONSTRAINT email_messages_provider_message_id_check,
    DROP CONSTRAINT email_messages_provider_thread_id_check,
    ADD CONSTRAINT email_messages_provider_message_id_check
        CHECK (char_length(rtrim(provider_message_id, '=')) <= 256 AND provider_message_id ~ '^[A-Za-z0-9_-]+={0,2}$'),
    ADD CONSTRAINT email_messages_provider_thread_id_check
        CHECK (char_length(rtrim(provider_thread_id, '=')) <= 256 AND provider_thread_id ~ '^[A-Za-z0-9_-]+={0,2}$');

ALTER TABLE agentzaaheen.email_mailboxes
    ADD COLUMN sync_cursor text CHECK (char_length(sync_cursor) <= 4006
        AND sync_cursor ~ '^(delta|skip):[A-Za-z0-9._~=+/-]+$');

GRANT UPDATE (sync_cursor) ON agentzaaheen.email_mailboxes TO agentzaaheen_app;
"""
