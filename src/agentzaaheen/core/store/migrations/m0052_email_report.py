"""Migration 0052: the morning email report on the message board (ADR-045, the Chairman's ask of 8 Dec 2026).

Every morning, with the daily summaries, code (not a model) writes one report per
workspace with a connected mailbox: how many emails came in, how many sit on each
step of the escalation ladder, the drafts and sends, whether replies are held and
how the mailbox stands, and the emails still waiting for a person (sender and
subject). Those last two are an outsider's words, so the database keeps the
report's own rules whatever the code above it does:

- its author is ``system:email-report``, with no run and no role;
- it only **starts** a conversation, as a discussion, in ``team-customers``, and it
  is always **customer side** (so never in ``board``, which Claude-based heads read,
  and never shown to a Claude-based reader);
- it may hold up to 4,000 characters (ten emails per mailbox, each cut short);
  every other message keeps the 1,000-character limit.

Runs never read it (the store's read leaves it out) and it is not counted in the
board's week. No new table: the newest report's time is where the next one starts.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "email_report"

SQL = r"""
ALTER TABLE agentzaaheen.board_messages DROP CONSTRAINT board_messages_author_check;
ALTER TABLE agentzaaheen.board_messages ADD CONSTRAINT board_messages_author_check
    CHECK (author ~ ('^(agent:[0-9a-f-]{36}|user:chairman'
        || '|user:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
        || '|system:board-secretary|system:email-report)$'));

-- the report starts a customer-side discussion in team-customers; it never answers and is never in board
ALTER TABLE agentzaaheen.board_messages ADD CONSTRAINT board_messages_email_report
    CHECK (author <> 'system:email-report'
        OR (channel = 'team-customers' AND thread_id = id AND customer_side AND kind = 'discussion'));

-- 1,000 characters for every message, 4,000 for the email report only
ALTER TABLE agentzaaheen.board_messages DROP CONSTRAINT board_messages_body_check;
ALTER TABLE agentzaaheen.board_messages ADD CONSTRAINT board_messages_body_check
    CHECK (char_length(body) >= 1
        AND char_length(body) <= CASE WHEN author = 'system:email-report' THEN 4000 ELSE 1000 END);
"""
