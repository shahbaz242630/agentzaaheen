"""Migration 0029: message-board channels, threads and the turn limit (ADR-038, F14 slice 2a).

Every message now sits in a **channel** of its workspace: ``project`` (every
agent of the project), ``help`` (any agent asks), ``board`` (heads and the
Board) or ``team-<department>`` (a department's agents and its head). Who may
read and post where is decided by the runner from the role (policy
``board_seats``); the database keeps the rules that must hold whatever the
code above it does:

- **Threads:** a message starts a thread (``thread_id = id``) or answers one in
  the same workspace and channel.
- **Turn limit:** an agent cannot post into a thread that already holds 10
  messages, or whose start is more than 24 hours old. The Chairman's message
  reopens a thread: the count and the clock start again from it.
- **Customer side:** a message that may come from customer work is marked
  ``customer_side``; every answer in its thread is too, and the ``board``
  channel (read by Claude-based heads) never holds one. Claude-based readers
  are given no customer-side message (the runner's read filter).

Messages already kept by slice 1 move to the ``project`` channel, each its own thread.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "board_channels"

SQL = r"""
ALTER TABLE agentzaaheen.board_messages
    ADD COLUMN channel text NOT NULL DEFAULT 'project'
        CHECK (channel IN ('project', 'help', 'board', 'team-engineering', 'team-product', 'team-growth',
            'team-customers', 'team-finance', 'team-audit', 'team-office')),
    ADD COLUMN thread_id uuid,
    ADD COLUMN customer_side boolean NOT NULL DEFAULT false;

-- Slice 1's messages each start their own thread. The walls are lifted while the owner fills the column
-- and checks the new rules over every workspace's rows, inside the migration's one transaction.
ALTER TABLE agentzaaheen.board_messages NO FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.board_messages DISABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.board_messages DISABLE TRIGGER board_messages_workspace_open;  -- archived ones too
UPDATE agentzaaheen.board_messages SET thread_id = id;
ALTER TABLE agentzaaheen.board_messages ENABLE TRIGGER board_messages_workspace_open;

ALTER TABLE agentzaaheen.board_messages
    ALTER COLUMN channel DROP DEFAULT,
    ALTER COLUMN thread_id SET NOT NULL,
    ADD CONSTRAINT board_messages_thread FOREIGN KEY (thread_id) REFERENCES agentzaaheen.board_messages (id),
    -- the channel Claude-based heads read never holds customer-side words
    ADD CONSTRAINT board_messages_board_not_customer_side CHECK (NOT (channel = 'board' AND customer_side));

ALTER TABLE agentzaaheen.board_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.board_messages FORCE ROW LEVEL SECURITY;

CREATE INDEX board_messages_threads ON agentzaaheen.board_messages (tenant_id, project_id, thread_id, seq);
CREATE INDEX board_messages_channels ON agentzaaheen.board_messages (tenant_id, project_id, channel, seq DESC);

-- Is a thread closed to agents at time ``at``? It counts from its newest Chairman message, or its start.
CREATE FUNCTION agentzaaheen.board_thread_closed(tenant uuid, project uuid, thread uuid, at timestamptz)
    RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
    WITH opened AS (
        SELECT seq, posted_at FROM agentzaaheen.board_messages
        WHERE tenant_id = tenant AND project_id = project AND thread_id = thread
            AND (id = thread OR author = 'user:chairman')
        ORDER BY seq DESC LIMIT 1
    )
    SELECT COALESCE((
        SELECT (SELECT count(*) FROM agentzaaheen.board_messages m
                WHERE m.tenant_id = tenant AND m.project_id = project AND m.thread_id = thread
                    AND m.seq >= opened.seq) >= 10
            OR at > opened.posted_at + interval '24 hours'
        FROM opened), false)
$$;

CREATE FUNCTION agentzaaheen.board_message_thread() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    root_channel text;
    root_customer boolean;
BEGIN
    IF NEW.thread_id = NEW.id THEN
        RETURN NEW;
    END IF;
    -- one writer per thread at a time, so two runs cannot both post the 10th message
    PERFORM pg_advisory_xact_lock(hashtextextended(NEW.thread_id::text, 29));
    SELECT channel, customer_side INTO root_channel, root_customer FROM agentzaaheen.board_messages
        WHERE tenant_id = NEW.tenant_id AND project_id = NEW.project_id
            AND id = NEW.thread_id AND thread_id = id;
    IF root_channel IS NULL THEN
        RAISE EXCEPTION 'an answer must answer a thread of the same workspace'
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF root_channel <> NEW.channel THEN
        RAISE EXCEPTION 'an answer stays in its thread''s channel' USING ERRCODE = 'check_violation';
    END IF;
    NEW.customer_side := NEW.customer_side OR root_customer;
    IF NEW.author LIKE 'agent:%' AND agentzaaheen.board_thread_closed(
            NEW.tenant_id, NEW.project_id, NEW.thread_id, NEW.posted_at) THEN
        RAISE EXCEPTION 'this thread is closed: 10 messages or 24 hours' USING
            ERRCODE = 'check_violation', CONSTRAINT = 'board_thread_open';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER board_messages_thread BEFORE INSERT ON agentzaaheen.board_messages
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.board_message_thread();

REVOKE ALL ON FUNCTION agentzaaheen.board_thread_closed(uuid, uuid, uuid, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agentzaaheen.board_thread_closed(uuid, uuid, uuid, timestamptz) TO agentzaaheen_app;
"""
