"""Migration 0036: the four checks that named the Chairman accept any person by id (ADR-042 slice 2).

Since migration 0035 people are users with their own ids, and the code now
writes ``user:<uuid>`` for whoever acts, never ``user:chairman``. Four checks
still allowed only the old name; each now accepts ``user:<uuid>`` **or**
``user:chairman``, so the rows kept before stay valid for good (they are never
rewritten: the audit chain and the records stay exactly as they were):

- ``board_messages.author`` (migrations 0028/0030): an agent, a person, or the
  Board Secretary;
- ``board_thread_closed`` (migration 0029): a person's message reopens a
  thread to agents, whoever wrote it, not only ``user:chairman``;
- ``left_laptop.approved_by`` (migration 0031): a person, or a system step;
- ``tenant_settings.changed_by`` (migration 0034): a person, or a system step.

A uuid is the lower-case form with hyphens, as the code writes it.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "people_by_id"

SQL = r"""
-- A person: ``user:<uuid>`` (new rows) or ``user:chairman`` (rows kept before people had ids).
ALTER TABLE agentzaaheen.board_messages DROP CONSTRAINT board_messages_author_check;
ALTER TABLE agentzaaheen.board_messages ADD CONSTRAINT board_messages_author_check
    CHECK (author ~ ('^(agent:[0-9a-f-]{36}|user:chairman'
        || '|user:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|system:board-secretary)$'));

-- Is a thread closed to agents at time ``at``? It counts from its newest message by a person, or its start.
CREATE OR REPLACE FUNCTION agentzaaheen.board_thread_closed(tenant uuid, project uuid, thread uuid, at timestamptz)
    RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
    WITH opened AS (
        SELECT seq, posted_at FROM agentzaaheen.board_messages
        WHERE tenant_id = tenant AND project_id = project AND thread_id = thread
            AND (id = thread OR author LIKE 'user:%')
        ORDER BY seq DESC LIMIT 1
    )
    SELECT COALESCE((
        SELECT (SELECT count(*) FROM agentzaaheen.board_messages m
                WHERE m.tenant_id = tenant AND m.project_id = project AND m.thread_id = thread
                    AND m.seq >= opened.seq) >= 10
            OR at > opened.posted_at + interval '24 hours'
        FROM opened), false)
$$;

ALTER TABLE agentzaaheen.left_laptop DROP CONSTRAINT left_laptop_approved_by_check;
ALTER TABLE agentzaaheen.left_laptop ADD CONSTRAINT left_laptop_approved_by_check
    CHECK (approved_by ~ ('^(user:chairman|user:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
        || '|system:[a-z-]+)$'));

ALTER TABLE agentzaaheen.tenant_settings DROP CONSTRAINT tenant_settings_changed_by_check;
ALTER TABLE agentzaaheen.tenant_settings ADD CONSTRAINT tenant_settings_changed_by_check
    CHECK (changed_by ~ ('^(user:chairman|user:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
        || '|system:[a-z-]+)$'));
"""
