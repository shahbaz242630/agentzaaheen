"""Migration 0072: what agents learn from people's corrections, each lesson with its evidence (ADR-050 slice 1).

When people mark emails of one kind "Not important" again and again, the app notices and *suggests*;
nothing changes on its own. Three project-level tables, behind the workspace wall like every other:

- ``lessons``: one learned rule per group of corrections (``kind`` ``email.not_important``). The group is
  stated by code: the triage ``category``, the sorted ``rule_ids``, the sender's domain and the List-Id;
  ``group_hash`` is the SHA-256 of that key, and one group has one lesson (``UNIQUE``). Its ``text`` is a
  fixed template's (at most 300 characters, no control characters); ``trust`` is ``trusted`` (worded from
  our own keys and counts) or ``untrusted`` (later slices). ``status`` moves ``candidate`` -> ``active``
  (an owner or admin accepted it) -> ``off`` (switched off), or ``set_aside`` (never proposed again).
  ``used``, ``helped`` and ``contradicted`` count what happened to its suggestions;
  ``retire_suggested`` asks a person to retire it. Who decided, when, and the passkey moment if one
  was needed (``step_up_at``; slice 1 needs none).
- ``lesson_evidence``: the corrections behind a lesson, by id only (the email and the mark's who and
  when), never copied text. It points at the mark itself (``email_marks``) **ON DELETE CASCADE**: an Undo
  or Unmark deletes the mark, and with it the evidence, so a lesson can never stand on a mark taken back.
- ``lesson_uses``: each suggestion a person took ("Mark it": ``accepted``) or turned down ("Not this one":
  ``dismissed``), once per lesson and email.

The app reads, adds, changes (lessons only) and deletes these rows; every change is audited by the code
in the same transaction. Nothing new lands in an archived workspace. ``erase_workspace`` learns the three
tables, children first (copied from 0071, otherwise unchanged).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "lessons"

SQL = r"""
CREATE TABLE agentzaaheen.lessons (
    tenant_id        uuid NOT NULL,
    project_id       uuid NOT NULL,
    id               uuid NOT NULL,
    kind             text NOT NULL CHECK (kind IN ('email.not_important')),
    group_hash       text NOT NULL CHECK (group_hash ~ '^[0-9a-f]{64}$'),
    category         text NOT NULL CHECK (category ~ '^[a-z][a-z_]{0,39}$'),
    rule_ids         text[] NOT NULL
        CHECK (cardinality(rule_ids) <= 32 AND array_position(rule_ids, NULL) IS NULL
            AND (cardinality(rule_ids) = 0 OR array_ndims(rule_ids) = 1)
            AND array_to_string(rule_ids, ' ')
                ~ '^([a-z][a-z_]{0,31}\.[a-z][a-z_]{0,31}( [a-z][a-z_]{0,31}\.[a-z][a-z_]{0,31})*)?$'),
    sender_domain    text CHECK (char_length(sender_domain) BETWEEN 1 AND 255 AND sender_domain !~ '[[:cntrl:][:space:]@]'),
    list_id          text CHECK (char_length(list_id) <= 200 AND list_id !~ '[[:cntrl:]]'),
    text             text NOT NULL CHECK (char_length(text) BETWEEN 1 AND 300 AND text !~ '[[:cntrl:]]'),
    trust            text NOT NULL CHECK (trust IN ('trusted', 'untrusted')),
    status           text NOT NULL CHECK (status IN ('candidate', 'active', 'set_aside', 'off')),
    used             integer NOT NULL DEFAULT 0 CHECK (used >= 0),
    helped           integer NOT NULL DEFAULT 0 CHECK (helped >= 0),
    contradicted     integer NOT NULL DEFAULT 0 CHECK (contradicted >= 0),
    retire_suggested boolean NOT NULL DEFAULT false,
    proposed_at      timestamptz NOT NULL,
    decided_by       text CHECK (decided_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    decided_at       timestamptz,
    step_up_at       timestamptz,  -- the passkey moment, when a decision needed one (untrusted: later slices)
    updated_at       timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, project_id, id),
    UNIQUE (tenant_id, project_id, kind, group_hash),  -- one lesson per group of corrections
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    CHECK ((decided_by IS NULL) = (decided_at IS NULL))
);

CREATE TABLE agentzaaheen.lesson_evidence (
    tenant_id  uuid NOT NULL,
    project_id uuid NOT NULL,
    lesson_id  uuid NOT NULL,
    message_id uuid NOT NULL,
    marked_by  text NOT NULL CHECK (char_length(marked_by) BETWEEN 1 AND 200 AND marked_by !~ '[[:cntrl:]]'),
    marked_at  timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, project_id, lesson_id, message_id),
    FOREIGN KEY (tenant_id, project_id, lesson_id)
        REFERENCES agentzaaheen.lessons (tenant_id, project_id, id) ON DELETE CASCADE,
    -- The mark itself, in the same workspace: an Undo deletes the mark and so the evidence.
    FOREIGN KEY (tenant_id, project_id, message_id)
        REFERENCES agentzaaheen.email_marks (tenant_id, project_id, message_id) ON DELETE CASCADE
);

CREATE TABLE agentzaaheen.lesson_uses (
    tenant_id  uuid NOT NULL,
    project_id uuid NOT NULL,
    lesson_id  uuid NOT NULL,
    message_id uuid NOT NULL,
    outcome    text NOT NULL CHECK (outcome IN ('accepted', 'dismissed')),
    by         text NOT NULL CHECK (char_length(by) BETWEEN 1 AND 200 AND by !~ '[[:cntrl:]]'),
    at         timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, project_id, lesson_id, message_id),  -- once per lesson and email
    FOREIGN KEY (tenant_id, project_id, lesson_id)
        REFERENCES agentzaaheen.lessons (tenant_id, project_id, id) ON DELETE CASCADE
);
CREATE INDEX lesson_uses_when ON agentzaaheen.lesson_uses (tenant_id, project_id, lesson_id, at);

CREATE TRIGGER lessons_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.lessons
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();
CREATE TRIGGER lesson_evidence_workspace_open BEFORE INSERT ON agentzaaheen.lesson_evidence
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();
CREATE TRIGGER lesson_uses_workspace_open BEFORE INSERT ON agentzaaheen.lesson_uses
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.lessons ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.lessons FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.lessons
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));
ALTER TABLE agentzaaheen.lesson_evidence ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.lesson_evidence FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.lesson_evidence
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));
ALTER TABLE agentzaaheen.lesson_uses ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.lesson_uses FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.lesson_uses
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.lessons FROM PUBLIC;
REVOKE ALL ON agentzaaheen.lesson_evidence FROM PUBLIC;
REVOKE ALL ON agentzaaheen.lesson_uses FROM PUBLIC;
-- A lesson moves (accepted, switched off, counted) and can be deleted by a person; audited by the code.
GRANT SELECT, INSERT, UPDATE, DELETE ON agentzaaheen.lessons TO agentzaaheen_app;
-- Evidence and uses are added and removed (with their lesson or their mark), never changed.
GRANT SELECT, INSERT, DELETE ON agentzaaheen.lesson_evidence TO agentzaaheen_app;
GRANT SELECT, INSERT, DELETE ON agentzaaheen.lesson_uses TO agentzaaheen_app;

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
    FOREACH t IN ARRAY ARRAY['lesson_uses', 'lesson_evidence', 'lessons',
        'connector_assignments', 'chain_reviews', 'chat_allow_grants', 'agent_tasks', 'timeline',
        'email_marks',
        'email_sends', 'email_senders',
        'email_triage_settings', 'email_classifications', 'email_messages', 'email_shared_mailboxes',
        'email_mailboxes',
        'workspace_connectors', 'folder_index', 'folder_unblocks', 'local_folders', 'left_laptop',
        'board_messages', 'chat_turns', 'chat_conversations', 'events', 'findings', 'actions', 'bookmarks',
        'runs', 'run_starts', 'sealed_secrets', 'revenue_subscriptions', 'revenue_payments', 'revenue_refunds',
        'source_syncs', 'workspace_settings', 'agent_tool_grants', 'agent_mcp_tools', 'agent_chains', 'agents',
        'workspace_sources', 'scout_runs', 'daily_summaries', 'customer_name_prints', 'knowledge_pieces']
    LOOP
        EXECUTE format('DELETE FROM agentzaaheen.%I WHERE tenant_id = $1 AND project_id = $2', t)
            USING tenant, target;
    END LOOP;
END
$$;
"""
