"""Migration 0030: the Board Secretary's weekly minutes on the message board (ADR-038, F14 slice 3).

On Mondays, after the morning summaries are gathered, the Board Secretary (code,
not a model) writes each project's weekly meeting minutes into its ``board``
channel: counts of the week's conversations and which heads reported, never any
message's words. Heads answer the minutes with their progress, blockers and asks.

The database keeps the Secretary's rules whatever the code above it does:

- its author is ``system:board-secretary``, with no run and no role;
- it writes only in ``board``, only to **start** a conversation (the minutes),
  and never anything customer side.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "board_minutes"

SQL = r"""
ALTER TABLE agentzaaheen.board_messages DROP CONSTRAINT board_messages_author_check;
ALTER TABLE agentzaaheen.board_messages ADD CONSTRAINT board_messages_author_check
    CHECK (author ~ '^(agent:[0-9a-f-]{36}|user:chairman|system:board-secretary)$');

-- the Secretary starts the minutes' conversation in board; it never answers and is never customer side
ALTER TABLE agentzaaheen.board_messages ADD CONSTRAINT board_messages_secretary_minutes
    CHECK (author <> 'system:board-secretary'
        OR (channel = 'board' AND thread_id = id AND NOT customer_side AND kind = 'discussion'));

CREATE INDEX board_messages_posted ON agentzaaheen.board_messages (tenant_id, project_id, posted_at);
"""
