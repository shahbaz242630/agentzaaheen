"""Migration 0058: tasks given to an agent, worked in the background (Agents tab revamp, 12 Dec 2026).

Until now asking an agent started one run and the page waited for it; a second
task was refused while the first ran, and a restart forgot what was asked.
``agent_tasks`` keeps each task a person gives an agent:

- ``queued`` when asked; the dashboard's task worker picks the oldest queued
  task of each agent and moves it to ``running`` (one at a time per agent);
- ``finished`` when its run ended with an answer (or found nothing), ``failed``
  when the run could not run, was refused, or the dashboard stopped half way
  (``code`` says why: the run's own code, or ``task.interrupted``);
- ``run_id`` is the runner's run for it, so its answers are that run's findings;
- ``seen_at`` is set when the person has read the "finished" notification.

A task only moves forward (trigger ``agent_task_moves_forward``): queued →
running → finished/failed, or queued → failed. Who asked, when and the task's
words never change (no grant on them); only a task that has ended can be
marked seen. The app never deletes a task; deleting a workspace for good
removes them (``erase_workspace`` learns the table, copied from 0057,
otherwise unchanged).

The row is project-level, behind the same wall as the rest. The task's words
are the person's own: they are shown back to people with a role in the
workspace and given to the agent's run; never written to a log or a phone alert.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "agent_tasks"

SQL = r"""
CREATE TABLE agentzaaheen.agent_tasks (
    tenant_id   uuid NOT NULL,
    project_id  uuid NOT NULL,
    task_id     uuid NOT NULL,
    agent_id    uuid NOT NULL,
    task        text NOT NULL CHECK (char_length(task) BETWEEN 1 AND 2000),
    asked_by    text NOT NULL CHECK (asked_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    asked_at    timestamptz NOT NULL,
    state       text NOT NULL CHECK (state IN ('queued', 'running', 'finished', 'failed')),
    started_at  timestamptz,
    finished_at timestamptz,
    run_id      uuid REFERENCES agentzaaheen.runs (id),
    outcome     text CHECK (outcome ~ '^[a-z][a-z_]{0,39}$'),
    code        text CHECK (char_length(code) <= 80 AND code ~ '^[a-z0-9_]+(\.[a-z0-9_]+)*$'),
    seen_at     timestamptz,
    PRIMARY KEY (tenant_id, project_id, task_id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    FOREIGN KEY (tenant_id, project_id, agent_id) REFERENCES agentzaaheen.agents (tenant_id, project_id, agent_id),
    CHECK (state = 'failed' OR (state = 'queued') = (started_at IS NULL)),
    CHECK ((state IN ('finished', 'failed')) = (finished_at IS NOT NULL)),
    CHECK (seen_at IS NULL OR finished_at IS NOT NULL)
);

CREATE INDEX agent_tasks_by_agent ON agentzaaheen.agent_tasks (tenant_id, project_id, agent_id, asked_at DESC);
CREATE INDEX agent_tasks_waiting ON agentzaaheen.agent_tasks (tenant_id, project_id, state)
    WHERE state IN ('queued', 'running');
CREATE INDEX agent_tasks_unseen ON agentzaaheen.agent_tasks (tenant_id, project_id, finished_at DESC)
    WHERE finished_at IS NOT NULL AND seen_at IS NULL;

CREATE TRIGGER agent_tasks_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.agent_tasks
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

-- A task only moves forward, and once seen it stays seen.
CREATE FUNCTION agentzaaheen.agent_task_moves_forward() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.state IS DISTINCT FROM OLD.state AND NOT (
        (OLD.state = 'queued' AND NEW.state IN ('running', 'failed'))
        OR (OLD.state = 'running' AND NEW.state IN ('finished', 'failed'))
    ) THEN
        RAISE EXCEPTION 'a task only moves forward' USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.state IN ('finished', 'failed') AND (
        NEW.finished_at IS DISTINCT FROM OLD.finished_at OR NEW.run_id IS DISTINCT FROM OLD.run_id
        OR NEW.outcome IS DISTINCT FROM OLD.outcome OR NEW.code IS DISTINCT FROM OLD.code
    ) THEN
        RAISE EXCEPTION 'an ended task keeps how it ended' USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.started_at IS NOT NULL AND NEW.started_at IS DISTINCT FROM OLD.started_at THEN
        RAISE EXCEPTION 'a task starts once' USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.seen_at IS NOT NULL AND NEW.seen_at IS DISTINCT FROM OLD.seen_at THEN
        RAISE EXCEPTION 'a task once seen stays seen' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER agent_task_moves_forward BEFORE UPDATE ON agentzaaheen.agent_tasks
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.agent_task_moves_forward();

ALTER TABLE agentzaaheen.agent_tasks ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.agent_tasks FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.agent_tasks
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.agent_tasks FROM PUBLIC;
-- Added and read; only how it moves, ends and is seen may change. Never deleted by the app.
GRANT SELECT, INSERT ON agentzaaheen.agent_tasks TO agentzaaheen_app;
GRANT UPDATE (state, started_at, finished_at, run_id, outcome, code, seen_at)
    ON agentzaaheen.agent_tasks TO agentzaaheen_app;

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
    FOREACH t IN ARRAY ARRAY['agent_tasks', 'timeline', 'email_sends', 'email_senders', 'email_triage_settings',
        'email_classifications', 'email_messages', 'email_mailboxes', 'workspace_connectors', 'folder_index',
        'folder_unblocks', 'local_folders', 'left_laptop', 'board_messages', 'chat_turns', 'chat_conversations',
        'events', 'findings', 'actions', 'bookmarks', 'runs', 'run_starts', 'sealed_secrets',
        'revenue_subscriptions', 'revenue_payments', 'revenue_refunds', 'source_syncs', 'workspace_settings',
        'agent_tool_grants', 'agent_mcp_tools', 'agents', 'workspace_sources', 'scout_runs', 'daily_summaries',
        'customer_name_prints', 'knowledge_pieces']
    LOOP
        EXECUTE format('DELETE FROM agentzaaheen.%I WHERE tenant_id = $1 AND project_id = $2', t)
            USING tenant, target;
    END LOOP;
END
$$;
"""
