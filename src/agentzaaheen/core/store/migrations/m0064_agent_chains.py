"""Migration 0064: agent chains (ADR-049 slice b, F22, 18 Dec 2026).

The owner sets an ordered list of 2 to 5 agents of one project (a *chain*,
e.g. Researcher → Writer → Reviewer) and the owner's standing words for its
first step. When a step's task finishes, the task worker (code, never a model)
queues the next agent's task. Two changes, both behind the project wall:

- ``agent_chains``: one row per chain. Its ``name`` (1 to 80 printable
  characters, no ``/``) and ``task`` (1 to 2000) are the owner's own words;
  ``steps`` are agent ids of this project, all different (a run never loops
  back). ``state`` is ``on``, ``paused`` (the brake) or ``removed`` (final:
  the row stays as history and never changes again). Who made it, who last
  changed its state and when, and the passkey time of the last riskier change
  are kept. The app adds, reads and changes a chain, never deletes one.
- ``agent_tasks`` learns which chain run a task is a step of: ``chain_id``,
  ``chain_run`` (one id per run of the chain), ``chain_step`` (0 to 4) and
  ``after_task`` (the previous step's task; none for the first step). The
  first three are set together or not at all; ``after_task`` is set exactly
  when the step is not the first. They never change (no grant on them). At
  most one task of a chain is queued or running at a time (a unique index):
  one run of a chain at a time, held by the database too. A step task must be
  for the chain's own agent at that step, and the chain must be ``on``.

``erase_workspace`` learns ``agent_chains`` (copied from 0063, otherwise
unchanged): after ``agent_tasks`` (which point at chains), before ``agents``.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "agent_chains"

SQL = r"""
CREATE TABLE agentzaaheen.agent_chains (
    tenant_id        uuid NOT NULL,
    project_id       uuid NOT NULL,
    chain_id         uuid NOT NULL,
    name             text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80 AND name !~ '[[:cntrl:]/]'),
    task             text NOT NULL CHECK (char_length(task) BETWEEN 1 AND 2000),
    steps            uuid[] NOT NULL CHECK (cardinality(steps) BETWEEN 2 AND 5 AND array_ndims(steps) = 1
                                            AND array_position(steps, NULL) IS NULL),
    state            text NOT NULL CHECK (state IN ('on', 'paused', 'removed')),
    created_by       text NOT NULL CHECK (created_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    created_at       timestamptz NOT NULL,
    state_changed_by text NOT NULL CHECK (state_changed_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    state_changed_at timestamptz NOT NULL,
    step_up_at       timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, project_id, chain_id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id)
);

CREATE TRIGGER agent_chains_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.agent_chains
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

-- Every step is an agent of the same project, each once; a removed chain never changes again.
CREATE FUNCTION agentzaaheen.agent_chain_checked() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND OLD.state = 'removed' THEN
        RAISE EXCEPTION 'a removed chain stays removed' USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'UPDATE' AND (NEW.created_by IS DISTINCT FROM OLD.created_by
        OR NEW.created_at IS DISTINCT FROM OLD.created_at) THEN
        RAISE EXCEPTION 'who made a chain never changes' USING ERRCODE = 'check_violation';
    END IF;
    IF (SELECT count(DISTINCT s) FROM unnest(NEW.steps) AS s) <> cardinality(NEW.steps) THEN
        RAISE EXCEPTION 'each agent is in a chain once' USING ERRCODE = 'check_violation';
    END IF;
    IF (SELECT count(*) FROM agentzaaheen.agents a
        WHERE a.tenant_id = NEW.tenant_id AND a.project_id = NEW.project_id AND a.agent_id = ANY(NEW.steps))
        <> cardinality(NEW.steps) THEN
        RAISE EXCEPTION 'every step is an agent of the same project' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER agent_chain_checked BEFORE INSERT OR UPDATE ON agentzaaheen.agent_chains
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.agent_chain_checked();

ALTER TABLE agentzaaheen.agent_chains ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.agent_chains FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.agent_chains
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.agent_chains FROM PUBLIC;
-- Added, read and changed (its words, steps and state); never deleted by the app.
GRANT SELECT, INSERT ON agentzaaheen.agent_chains TO agentzaaheen_app;
GRANT UPDATE (state, state_changed_by, state_changed_at, step_up_at, name, task, steps)
    ON agentzaaheen.agent_chains TO agentzaaheen_app;

-- A task may be one step of one run of a chain. Checking the new foreign keys reads the tables, which their
-- walls refuse without a tenant: the owner steps past the walls for this transaction only, then puts them back.
ALTER TABLE agentzaaheen.agent_tasks NO FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.agent_chains NO FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.agent_tasks
    ADD COLUMN chain_id   uuid,
    ADD COLUMN chain_run  uuid,
    ADD COLUMN chain_step smallint CHECK (chain_step BETWEEN 0 AND 4),
    ADD COLUMN after_task uuid,
    ADD CONSTRAINT agent_tasks_chain_link_together CHECK (
        (chain_id IS NULL) = (chain_run IS NULL) AND (chain_id IS NULL) = (chain_step IS NULL)
        AND (after_task IS NULL) = (chain_step IS NULL OR chain_step = 0)
    ),
    ADD CONSTRAINT agent_tasks_chain FOREIGN KEY (tenant_id, project_id, chain_id)
        REFERENCES agentzaaheen.agent_chains (tenant_id, project_id, chain_id),
    ADD CONSTRAINT agent_tasks_after_task FOREIGN KEY (tenant_id, project_id, after_task)
        REFERENCES agentzaaheen.agent_tasks (tenant_id, project_id, task_id);
ALTER TABLE agentzaaheen.agent_tasks FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.agent_chains FORCE ROW LEVEL SECURITY;

-- One run of a chain at a time: at most one of its tasks is queued or running.
CREATE UNIQUE INDEX agent_tasks_one_chain_step ON agentzaaheen.agent_tasks (tenant_id, project_id, chain_id)
    WHERE chain_id IS NOT NULL AND state IN ('queued', 'running');
CREATE INDEX agent_tasks_by_chain ON agentzaaheen.agent_tasks (tenant_id, project_id, chain_id, asked_at DESC)
    WHERE chain_id IS NOT NULL;

-- A step task is for the chain's own agent at that step, and only while the chain is on.
CREATE FUNCTION agentzaaheen.agent_task_chain_step() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    chain record;
BEGIN
    IF NEW.chain_id IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT c.state, c.steps INTO chain FROM agentzaaheen.agent_chains c
        WHERE c.tenant_id = NEW.tenant_id AND c.project_id = NEW.project_id AND c.chain_id = NEW.chain_id;
    IF NOT FOUND OR chain.state <> 'on' THEN
        RAISE EXCEPTION 'a chain step is queued only while its chain is on' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.chain_step >= cardinality(chain.steps) OR chain.steps[NEW.chain_step + 1] <> NEW.agent_id THEN
        RAISE EXCEPTION 'a chain step is for the agent at that step' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER agent_task_chain_step BEFORE INSERT ON agentzaaheen.agent_tasks
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.agent_task_chain_step();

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
    FOREACH t IN ARRAY ARRAY['chat_allow_grants', 'agent_tasks', 'timeline', 'email_marks', 'email_sends',
        'email_senders',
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
