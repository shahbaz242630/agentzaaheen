"""Migration 0069: a person writes a reply to one email themselves (ADR-SEC-002 amendment d, 19 Dec 2026).

An owner or admin can now write a reply to an email on the Email tab. It becomes the same reply draft (a
proposal in ``actions``) that an agent holding ``email.draft`` makes, and it leaves only through approve and
send (one person, one passkey, one email; every rule checked again at send).

Such a draft was made by no agent's run, so ``actions.run_id`` may now be ``NULL``, but only for exactly that:
a draft (``level = 'draft'``) of the ``email.draft`` tool answering one stored email (``email_thread``) whose
payload names the person who wrote it (``written_by``: ``user:<uuid>``, our own actor reference, never an
address). Every other action still names the run that proposed it; the foreign key to ``runs`` is unchanged.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "person_reply_drafts"

SQL = r"""
ALTER TABLE agentzaaheen.actions ALTER COLUMN run_id DROP NOT NULL;
-- COALESCE: a CHECK that comes out NULL would pass, so a payload with no writer must come out false.
ALTER TABLE agentzaaheen.actions ADD CONSTRAINT actions_run_or_person_reply CHECK (
    run_id IS NOT NULL
    OR COALESCE(
        tool = 'email.draft'
        AND target_kind = 'email_thread'
        AND level = 'draft'
        AND jsonb_typeof(payload) = 'object'
        AND jsonb_typeof(payload -> 'written_by') = 'string'
        AND (payload ->> 'written_by')
            ~ '^user:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',
        false
    )
);
"""
