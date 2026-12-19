"""Migration 0067: the Board reviewer's note on a chain run's result (ADR-049 slice d, F22, 18 Dec 2026).

When the last step of a chain run finishes, the Board reviewer (Claude, on the
tenant's own key) reads the owner's task and the last step's answers and
writes a short note: ``ready``, ``needs_changes`` or ``do_not_use``, a summary
and up to 5 points. It advises only: an owner or admin then accepts the result
or sets it aside. One row per chain run, in ``chain_reviews``:

- which chain, which run, and the run's last task (whose answers were read);
- ``verdict``, ``summary`` (up to 300 characters) and ``points`` (0 to 5, each
  up to 200 characters): the reviewer's own words, shown as plain text only;
- ``skipped``: why it was not reviewed (``review.no_model``,
  ``review.no_budget``, ``review.customer_data``, ``review.bad_answer``...),
  set exactly when there is no verdict, so the result still lands;
- ``model`` and ``cost_micro``: who reviewed it and what it cost (0 when
  skipped before a call);
- ``decision`` (``accepted`` or ``set_aside``), ``decided_by`` and
  ``decided_at``: set together, once. The app adds and reads rows and may set
  those three columns only, and only while they are empty (a trigger); it
  never deletes one.

Behind the project wall like ``agent_tasks``; the workspace must be open to
write. ``erase_workspace`` learns ``chain_reviews`` (copied from 0064, otherwise
unchanged): first, before the ``agent_tasks`` and ``agent_chains`` it points at.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "chain_reviews"

SQL = r"""
CREATE TABLE agentzaaheen.chain_reviews (
    tenant_id   uuid NOT NULL,
    project_id  uuid NOT NULL,
    review_id   uuid NOT NULL,
    chain_id    uuid NOT NULL,
    chain_run   uuid NOT NULL,
    last_task   uuid NOT NULL,
    verdict     text CHECK (verdict IN ('ready', 'needs_changes', 'do_not_use')),
    summary     text CHECK (char_length(summary) BETWEEN 1 AND 300),
    points      text[] NOT NULL DEFAULT '{}' CHECK (cardinality(points) <= 5
                    AND coalesce(array_ndims(points), 1) = 1
                    AND array_position(points, NULL) IS NULL),
    skipped     text CHECK (skipped ~ '^review\.[a-z_]{1,40}$'),
    model       text CHECK (model ~ '^[a-z0-9][a-z0-9.-]{0,63}$'),
    cost_micro  bigint NOT NULL DEFAULT 0 CHECK (cost_micro >= 0),
    created_at  timestamptz NOT NULL,
    decision    text CHECK (decision IN ('accepted', 'set_aside')),
    decided_by  text CHECK (decided_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    decided_at  timestamptz,
    PRIMARY KEY (tenant_id, project_id, review_id),
    UNIQUE (tenant_id, project_id, chain_run),  -- one review per run
    CONSTRAINT chain_reviews_verdict_or_skipped CHECK ((verdict IS NULL) = (skipped IS NOT NULL)),
    CONSTRAINT chain_reviews_verdict_has_summary CHECK (verdict IS NULL OR summary IS NOT NULL),
    CONSTRAINT chain_reviews_decided_together CHECK (
        (decision IS NULL) = (decided_by IS NULL) AND (decision IS NULL) = (decided_at IS NULL)
    ),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    FOREIGN KEY (tenant_id, project_id, chain_id)
        REFERENCES agentzaaheen.agent_chains (tenant_id, project_id, chain_id),
    FOREIGN KEY (tenant_id, project_id, last_task)
        REFERENCES agentzaaheen.agent_tasks (tenant_id, project_id, task_id)
);

-- A point is at most 200 characters (a CHECK cannot read inside an array on its own).
CREATE FUNCTION agentzaaheen.chain_review_checked() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM unnest(NEW.points) AS p WHERE char_length(p) NOT BETWEEN 1 AND 200) THEN
        RAISE EXCEPTION 'a review point is 1 to 200 characters' USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.decision IS NOT NULL THEN
        RAISE EXCEPTION 'a chain result is decided once' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER chain_review_checked BEFORE INSERT OR UPDATE ON agentzaaheen.chain_reviews
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.chain_review_checked();
CREATE TRIGGER chain_reviews_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.chain_reviews
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

CREATE INDEX chain_reviews_newest ON agentzaaheen.chain_reviews (tenant_id, project_id, created_at DESC);
CREATE INDEX chain_reviews_by_chain ON agentzaaheen.chain_reviews (tenant_id, project_id, chain_id, created_at DESC);

ALTER TABLE agentzaaheen.chain_reviews ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.chain_reviews FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.chain_reviews
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.chain_reviews FROM PUBLIC;
-- Added and read; only its decision is set, once (the trigger); never deleted by the app.
GRANT SELECT, INSERT ON agentzaaheen.chain_reviews TO agentzaaheen_app;
GRANT UPDATE (decision, decided_by, decided_at) ON agentzaaheen.chain_reviews TO agentzaaheen_app;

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
    FOREACH t IN ARRAY ARRAY['chain_reviews', 'chat_allow_grants', 'agent_tasks', 'timeline', 'email_marks',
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
