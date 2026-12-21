"""Migration 0073: agents get advice from what people corrected (ADR-050 slice 2).

Slice 1 learned from "Not important" marks. Now an agent learns from its own work that people corrected:

- **An edit names what it replaced.** ``actions.replaces_action_id`` is the proposal an edit took the place
  of (the Email tab's Edit keeps a new draft and rejects the old one). It is set only when the edit is
  written, never changed (the decision trigger of 0023 now refuses a change too, and the app has no
  UPDATE grant on it), never points at itself, and the replaced proposal is in the same tenant and project
  (a foreign key on all three, so the database holds it). An action is replaced at most once (a partial
  unique index). Edits kept before this migration are linked here once, from their ``edit:<uuid>:`` key;
  from now on the code reads only the column.
- **New lesson kinds** (``lessons.kind``): ``draft.edited`` (drafts a person edited), ``draft.rejected``
  (drafts turned down with no replacement), ``chain.review`` (chain results the Board reviewer sent back or
  a person set aside) and ``person.taught`` (an owner's or admin's own sentence). The email-only columns
  ``category`` and ``rule_ids`` are set exactly for ``email.not_important``; ``applies_to`` (who a lesson is
  for: ``role:<role id>`` or ``task:email_reply``) exactly for every other kind.
- ``lesson_work_evidence``: the corrections behind a lesson of the new kinds, by id only (one action or one
  chain review each, who and when), never copied text. Added and removed (with the lesson), never changed.
- ``lesson_runs``: which lessons were given to which run (``used``), so a run can be replayed exactly. It
  points at the run's start (``run_starts``): lessons are given before the agent works, when the run's end
  (``runs``) does not exist yet. ``outcome`` and ``counted_at`` mark, once, whether the run's work then
  helped or contradicted the lesson, so the daily round counts each run once.

Both new tables are project-level, behind the workspace wall, and nothing new lands in an archived workspace.
``erase_workspace`` learns them, children first (copied from 0072, otherwise unchanged).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "lesson_advice"

SQL = r"""
-- A proposal is found by its tenant, project and id together (the composite keys below point at that).
CREATE UNIQUE INDEX actions_in_project ON agentzaaheen.actions (tenant_id, project_id, id);
-- And a run's start by its tenant, project and run id.
CREATE UNIQUE INDEX run_starts_in_project ON agentzaaheen.run_starts (tenant_id, project_id, run_id);

-- Checking the new foreign key reads the table, which its wall refuses without a tenant; and edits kept
-- before now are linked once, from their "edit:<uuid>:" key (the earliest edit of each original). The owner
-- steps past the wall, the workspace check (archived workspaces too) and the decision trigger for this, inside
-- the migration's one transaction, then puts them back.
ALTER TABLE agentzaaheen.actions NO FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.actions
    ADD COLUMN replaces_action_id uuid,
    ADD CONSTRAINT actions_replaces_not_itself CHECK (replaces_action_id <> id),
    -- The replaced proposal is in the same tenant and project.
    ADD CONSTRAINT actions_replaces FOREIGN KEY (tenant_id, project_id, replaces_action_id)
        REFERENCES agentzaaheen.actions (tenant_id, project_id, id);
ALTER TABLE agentzaaheen.actions DISABLE TRIGGER action_decision;
ALTER TABLE agentzaaheen.actions DISABLE TRIGGER actions_workspace_open;
WITH edits AS (
    SELECT DISTINCT ON (e.tenant_id, o.id) e.id AS edit_id, o.id AS original_id
    FROM agentzaaheen.actions AS e
    JOIN agentzaaheen.actions AS o
        ON o.tenant_id = e.tenant_id AND o.project_id = e.project_id AND o.id <> e.id
        AND o.id::text = substring(e.idempotency_key
            FROM '^edit:([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}):')
    WHERE e.idempotency_key LIKE 'edit:%'
    ORDER BY e.tenant_id, o.id, e.created_at, e.id
)
UPDATE agentzaaheen.actions AS a SET replaces_action_id = edits.original_id
FROM edits WHERE a.id = edits.edit_id;
ALTER TABLE agentzaaheen.actions ENABLE TRIGGER actions_workspace_open;
ALTER TABLE agentzaaheen.actions ENABLE TRIGGER action_decision;
ALTER TABLE agentzaaheen.actions FORCE ROW LEVEL SECURITY;

-- An action is replaced at most once.
CREATE UNIQUE INDEX actions_replaced_once ON agentzaaheen.actions (tenant_id, project_id, replaces_action_id)
    WHERE replaces_action_id IS NOT NULL;

-- 0023's decision rules, and: what a proposal replaced never changes.
CREATE OR REPLACE FUNCTION agentzaaheen.action_decision_check() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.replaces_action_id IS DISTINCT FROM OLD.replaces_action_id THEN
        RAISE EXCEPTION 'what a proposal replaced is set when it is written, never changed'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT ((OLD.status = 'proposed' AND NEW.status IN ('approved', 'rejected'))
            OR (OLD.status = 'approved' AND NEW.status IN ('sent', 'failed'))) THEN
        RAISE EXCEPTION 'a proposal moves only proposed -> approved/rejected -> sent/failed, once'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.status = 'approved'
        AND (NEW.approved_by IS DISTINCT FROM OLD.approved_by OR NEW.approved_at IS DISTINCT FROM OLD.approved_at)
    THEN
        RAISE EXCEPTION 'who approved a proposal and when never change' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;

-- The new lesson kinds; the email-only keys only on email lessons; who a lesson is for on every other one.
ALTER TABLE agentzaaheen.lessons
    DROP CONSTRAINT lessons_kind_check,
    ADD CONSTRAINT lessons_kind_check CHECK (
        kind IN ('email.not_important', 'draft.edited', 'draft.rejected', 'chain.review', 'person.taught')
    ),
    ALTER COLUMN category DROP NOT NULL,
    ALTER COLUMN rule_ids DROP NOT NULL,
    -- role:<a role id, the rule of role_versions.role_id: at most 64 characters> or task:email_reply
    ADD COLUMN applies_to text CHECK (
        char_length(applies_to) <= 5 + 64 AND applies_to ~ '^(role:[a-z0-9]+(-[a-z0-9]+)*|task:email_reply)$'
    ),
    ADD CONSTRAINT lessons_email_keys CHECK (
        (kind = 'email.not_important') = (category IS NOT NULL)
        AND (kind = 'email.not_important') = (rule_ids IS NOT NULL)
    ),
    ADD CONSTRAINT lessons_applies_to CHECK ((kind = 'email.not_important') = (applies_to IS NULL));
CREATE INDEX lessons_by_who ON agentzaaheen.lessons (tenant_id, project_id, applies_to, status)
    WHERE applies_to IS NOT NULL;

CREATE TABLE agentzaaheen.lesson_work_evidence (
    tenant_id  uuid NOT NULL,
    project_id uuid NOT NULL,
    lesson_id  uuid NOT NULL,
    action_id  uuid,
    review_id  uuid,
    by         text NOT NULL CHECK (char_length(by) BETWEEN 1 AND 200 AND by !~ '[[:cntrl:]]'),
    at         timestamptz NOT NULL,
    CONSTRAINT lesson_work_evidence_one_item CHECK ((action_id IS NULL) <> (review_id IS NULL)),
    FOREIGN KEY (tenant_id, project_id, lesson_id)
        REFERENCES agentzaaheen.lessons (tenant_id, project_id, id) ON DELETE CASCADE,
    -- The proposal or the chain review itself, in the same workspace (neither is ever deleted by the app).
    FOREIGN KEY (tenant_id, project_id, action_id) REFERENCES agentzaaheen.actions (tenant_id, project_id, id),
    FOREIGN KEY (tenant_id, project_id, review_id)
        REFERENCES agentzaaheen.chain_reviews (tenant_id, project_id, review_id)
);
CREATE UNIQUE INDEX lesson_work_evidence_action
    ON agentzaaheen.lesson_work_evidence (tenant_id, project_id, lesson_id, action_id) WHERE action_id IS NOT NULL;
CREATE UNIQUE INDEX lesson_work_evidence_review
    ON agentzaaheen.lesson_work_evidence (tenant_id, project_id, lesson_id, review_id) WHERE review_id IS NOT NULL;

CREATE TABLE agentzaaheen.lesson_runs (
    tenant_id  uuid NOT NULL,
    project_id uuid NOT NULL,
    lesson_id  uuid NOT NULL,
    run_id     uuid NOT NULL,
    at         timestamptz NOT NULL,
    outcome    text CHECK (outcome IN ('helped', 'contradicted')),
    counted_at timestamptz,
    PRIMARY KEY (tenant_id, project_id, lesson_id, run_id),
    CONSTRAINT lesson_runs_counted_together CHECK ((outcome IS NULL) = (counted_at IS NULL)),
    FOREIGN KEY (tenant_id, project_id, lesson_id)
        REFERENCES agentzaaheen.lessons (tenant_id, project_id, id) ON DELETE CASCADE,
    -- The run's start: written before the agent works (the run's end does not exist yet).
    FOREIGN KEY (tenant_id, project_id, run_id)
        REFERENCES agentzaaheen.run_starts (tenant_id, project_id, run_id)
);
CREATE INDEX lesson_runs_by_run ON agentzaaheen.lesson_runs (tenant_id, project_id, run_id);

-- A run's effect on a lesson is counted once.
CREATE FUNCTION agentzaaheen.lesson_run_counted_once() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF OLD.outcome IS NOT NULL THEN
        RAISE EXCEPTION 'a run is counted for a lesson once' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER lesson_run_counted_once BEFORE UPDATE ON agentzaaheen.lesson_runs
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.lesson_run_counted_once();
REVOKE ALL ON FUNCTION agentzaaheen.lesson_run_counted_once() FROM PUBLIC;

CREATE TRIGGER lesson_work_evidence_workspace_open BEFORE INSERT ON agentzaaheen.lesson_work_evidence
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();
CREATE TRIGGER lesson_runs_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.lesson_runs
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.lesson_work_evidence ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.lesson_work_evidence FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.lesson_work_evidence
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));
ALTER TABLE agentzaaheen.lesson_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.lesson_runs FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.lesson_runs
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.lesson_work_evidence FROM PUBLIC;
REVOKE ALL ON agentzaaheen.lesson_runs FROM PUBLIC;
-- Evidence is added and removed (with its lesson), never changed.
GRANT SELECT, INSERT, DELETE ON agentzaaheen.lesson_work_evidence TO agentzaaheen_app;
-- A lesson given to a run is added and removed (with its lesson); only its counted outcome is set, once.
GRANT SELECT, INSERT, DELETE ON agentzaaheen.lesson_runs TO agentzaaheen_app;
GRANT UPDATE (outcome, counted_at) ON agentzaaheen.lesson_runs TO agentzaaheen_app;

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
    FOREACH t IN ARRAY ARRAY['lesson_runs', 'lesson_work_evidence', 'lesson_uses', 'lesson_evidence', 'lessons',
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
