"""Migration 0048: sending an approved email reply (ADR-SEC-002, ADR-045 slice E5).

Three changes, all behind the workspace wall:

- **The original's Message-ID.** ``email_messages`` gains ``internet_message_id``:
  the email's own ``Message-ID`` header (``<id@host>``, printable ASCII, no space,
  at most 998 characters), so a Gmail reply can thread by ``In-Reply-To`` and
  ``References`` (rule 5). Emails read before this have none: they can still be
  copied by hand, but Gmail will not send a reply to them. Added with the row,
  never changed (the app's column privileges stay ``body`` and ``body_blanked_at``).
- **The sender connection.** ``email_senders``: one row per connected mailbox that
  may also send (Gmail ``gmail.send``, Outlook ``Mail.Send``), beside its reader and
  never instead of it (a foreign key to its ``email_mailboxes`` row): the address its
  grant proved (equal to the mailbox's, checked by the app before it is written), its
  status (``live``, ``failing``, ``refused_now_writes``, ``disconnected``), who
  connected it and when, the last change, the last daily check and how many token
  refreshes in a row were refused. Its refresh token is sealed in ``sealed_secrets``
  as ``oauth_sender``. Never deleted by the app.
- **Each send.** ``email_sends``: one row per approved ``email_reply`` proposal (its
  ``actions`` row), at most once: the email answered, the thread, the SHA-256 of the
  recipient (for the per-recipient cap; never the address) and of exactly what was
  approved, who approved it and when, and its state. The database holds the moves:
  born ``approved``; ``approved -> sending``; ``sending -> sent | failed | maybe``;
  ``maybe -> sent | failed`` (settled by the reader); nothing else, so a send is
  never repeated. ``reached`` (yes, maybe, no) is set exactly when it is finished or
  ``maybe``; ``sent`` always reached; ``maybe`` always maybe. At most one send in
  flight per thread (a unique index on the unfinished ones). Only the state, its
  times, ``reached``, the code and the provider's message ref may change.

``erase_workspace`` learns both tables (copied from 0047, unchanged otherwise):
``email_sends`` before ``actions`` and ``email_messages``, ``email_senders`` before
``email_mailboxes``.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "email_sends"

SQL = r"""
-- A new column is empty on every kept row, so no row is read for its check (no wall needs lifting).
ALTER TABLE agentzaaheen.email_messages
    ADD COLUMN internet_message_id text
        CHECK (char_length(internet_message_id) BETWEEN 3 AND 998
            AND internet_message_id ~ '^<[!-;=?-~]+>$');

CREATE TABLE agentzaaheen.email_senders (
    tenant_id        uuid NOT NULL,
    project_id       uuid NOT NULL,
    connector        text NOT NULL CHECK (connector ~ '^[a-z][a-z0-9_-]{0,63}$'),
    address          text NOT NULL
        CHECK (char_length(address) BETWEEN 3 AND 320 AND address ~ '^[^@[:space:]<>]+@[^@[:space:]<>]+$'),
    status           text NOT NULL CHECK (status IN ('live', 'failing', 'refused_now_writes', 'disconnected')),
    connected_by     text NOT NULL CHECK (connected_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    connected_at     timestamptz NOT NULL,
    changed_by       text NOT NULL CHECK (changed_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    changed_at       timestamptz NOT NULL,
    last_check_at    timestamptz,
    last_check_code  text
        CHECK (last_check_code ~ '^[a-z0-9_]+(\.[a-z0-9_]+)*$' AND char_length(last_check_code) <= 64),
    refresh_failures integer NOT NULL DEFAULT 0 CHECK (refresh_failures BETWEEN 0 AND 1000),
    PRIMARY KEY (tenant_id, project_id, connector),
    -- Beside a reader, never instead of it.
    FOREIGN KEY (tenant_id, project_id, connector)
        REFERENCES agentzaaheen.email_mailboxes (tenant_id, project_id, connector),
    CHECK ((last_check_at IS NULL) = (last_check_code IS NULL))
);

CREATE TABLE agentzaaheen.email_sends (
    tenant_id      uuid NOT NULL,
    project_id     uuid NOT NULL,
    action_id      uuid NOT NULL REFERENCES agentzaaheen.actions (id),
    connector      text NOT NULL CHECK (connector ~ '^[a-z][a-z0-9_-]{0,63}$'),
    email_id       uuid NOT NULL REFERENCES agentzaaheen.email_messages (id),
    thread_ref     text NOT NULL CHECK (thread_ref ~ '^[A-Za-z0-9_-]{1,255}={0,2}$'),
    recipient_hash text NOT NULL CHECK (recipient_hash ~ '^[0-9a-f]{64}$'),
    content_hash   text NOT NULL CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    approved_by    uuid NOT NULL,
    approved_at    timestamptz NOT NULL,
    state          text NOT NULL CHECK (state IN ('approved', 'sending', 'sent', 'failed', 'maybe')),
    sending_at     timestamptz,
    finished_at    timestamptz,
    reached        text CHECK (reached IN ('yes', 'maybe', 'no')),
    code           text CHECK (code ~ '^[a-z_]{1,32}\.[a-z_]{1,32}$'),
    provider_ref   text CHECK (provider_ref ~ '^[A-Za-z0-9_-]{1,128}$'),
    PRIMARY KEY (tenant_id, project_id, action_id),
    UNIQUE (action_id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    CONSTRAINT email_sends_sending_when CHECK ((state = 'approved') = (sending_at IS NULL)),
    CONSTRAINT email_sends_finished_when CHECK ((state IN ('sent', 'failed')) = (finished_at IS NOT NULL)),
    CONSTRAINT email_sends_reached_when CHECK ((state IN ('sent', 'failed', 'maybe')) = (reached IS NOT NULL)),
    CONSTRAINT email_sends_code_when CHECK ((state IN ('sent', 'failed', 'maybe')) = (code IS NOT NULL)),
    CONSTRAINT email_sends_sent_reached CHECK (state <> 'sent' OR reached = 'yes'),
    CONSTRAINT email_sends_maybe_reached CHECK (state <> 'maybe' OR reached = 'maybe'),
    CONSTRAINT email_sends_ref_when_sent CHECK (provider_ref IS NULL OR state = 'sent')
);
-- At most one send in flight per thread (rule 7): another waits until this one is finished.
CREATE UNIQUE INDEX email_sends_one_in_flight ON agentzaaheen.email_sends (tenant_id, project_id, connector, thread_ref)
    WHERE state IN ('approved', 'sending', 'maybe');
-- The daily caps count by workspace and by recipient.
CREATE INDEX email_sends_by_day ON agentzaaheen.email_sends (tenant_id, project_id, approved_at);
CREATE INDEX email_sends_by_recipient ON agentzaaheen.email_sends (tenant_id, project_id, recipient_hash, approved_at);

-- A send is born approved and moves only forward, once (rule 6): never sent twice.
CREATE FUNCTION agentzaaheen.email_send_born_approved() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.state <> 'approved' THEN
        RAISE EXCEPTION 'a send is written as approved; only its own steps move it'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER email_send_born_approved BEFORE INSERT ON agentzaaheen.email_sends
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.email_send_born_approved();

CREATE FUNCTION agentzaaheen.email_send_moves() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NOT ((OLD.state = 'approved' AND NEW.state = 'sending')
            OR (OLD.state = 'sending' AND NEW.state IN ('sent', 'failed', 'maybe'))
            OR (OLD.state = 'maybe' AND NEW.state IN ('sent', 'failed'))) THEN
        RAISE EXCEPTION 'a send moves only approved -> sending -> sent/failed/maybe, and maybe -> sent/failed'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.sending_at IS NOT NULL AND NEW.sending_at IS DISTINCT FROM OLD.sending_at THEN
        RAISE EXCEPTION 'when a send left never changes' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER email_send_moves BEFORE UPDATE ON agentzaaheen.email_sends
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.email_send_moves();

CREATE TRIGGER email_senders_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.email_senders
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();
CREATE TRIGGER email_sends_workspace_open BEFORE INSERT ON agentzaaheen.email_sends
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.email_senders ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.email_senders FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.email_senders
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));
ALTER TABLE agentzaaheen.email_sends ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.email_sends FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.email_sends
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.email_senders, agentzaaheen.email_sends FROM PUBLIC;
REVOKE ALL ON FUNCTION agentzaaheen.email_send_born_approved() FROM PUBLIC;
REVOKE ALL ON FUNCTION agentzaaheen.email_send_moves() FROM PUBLIC;
-- A sender is connected (again), checked and stopped; never deleted by the app.
GRANT SELECT, INSERT ON agentzaaheen.email_senders TO agentzaaheen_app;
GRANT UPDATE (address, status, connected_by, connected_at, changed_by, changed_at, last_check_at,
    last_check_code, refresh_failures) ON agentzaaheen.email_senders TO agentzaaheen_app;
-- A send is added once, then only its state moves; never deleted by the app.
GRANT SELECT, INSERT ON agentzaaheen.email_sends TO agentzaaheen_app;
GRANT UPDATE (state, sending_at, finished_at, reached, code, provider_ref)
    ON agentzaaheen.email_sends TO agentzaaheen_app;

-- Deleting for good: every workspace table, children before what they point at.
CREATE OR REPLACE FUNCTION agentzaaheen.erase_workspace(
    target uuid, by_whom text, step timestamptz, at_time timestamptz
) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    tenant uuid := agentzaaheen.current_tenant();
    t text;
BEGIN
    IF target IS DISTINCT FROM agentzaaheen.current_workspace() THEN
        RAISE EXCEPTION 'only the workspace this transaction is for' USING ERRCODE = 'insufficient_privilege';
    END IF;
    UPDATE agentzaaheen.workspaces
        SET state = 'deleted', state_changed_by = by_whom, state_changed_at = at_time, step_up_at = step
        WHERE tenant_id = tenant AND workspace_id = target AND state = 'archived';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'only an archived workspace can be deleted' USING ERRCODE = 'check_violation';
    END IF;
    FOREACH t IN ARRAY ARRAY['email_sends', 'email_senders', 'email_triage_settings', 'email_classifications',
        'email_messages', 'email_mailboxes', 'workspace_connectors', 'folder_index', 'folder_unblocks',
        'local_folders', 'left_laptop', 'board_messages', 'chat_turns', 'chat_conversations', 'events',
        'findings', 'actions', 'bookmarks', 'runs', 'run_starts', 'sealed_secrets', 'revenue_subscriptions',
        'revenue_payments', 'revenue_refunds', 'source_syncs', 'workspace_settings', 'agent_tool_grants',
        'agent_mcp_tools', 'agents', 'workspace_sources', 'scout_runs', 'daily_summaries',
        'customer_name_prints', 'knowledge_pieces']
    LOOP
        EXECUTE format('DELETE FROM agentzaaheen.%I WHERE tenant_id = $1 AND project_id = $2', t)
            USING tenant, target;
    END LOOP;
END
$$;
"""
