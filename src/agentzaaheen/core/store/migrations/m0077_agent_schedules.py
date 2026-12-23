"""Migration 0077: a single agent's own schedule (23 Dec 2026).

An agent may have one schedule: a standing task in the owner's own words, a
local time of day and 1 to 7 weekdays (a bitmask, Monday 1 ... Sunday 64, as
an agent chain's in 0065), in the tenant's time zone. When it is due, the
scheduler queues an ordinary task for the agent, so nothing here lets an
agent do more than a person giving it that task would.

``agent_schedules`` has at most one row per agent (its key), behind the
project wall. ``last_scheduled_on`` is the local day it last started: the
scheduler sets it to today *before* it queues the task, in one UPDATE that
only succeeds while it is not already today, so two loops (or a restart)
never start it twice on one day. Who last set it, when, and the time of the
passkey that signed it are kept. The app adds, reads and changes a schedule
(switched off, it stays with its words), never deletes one.

``erase_workspace`` is unchanged: it deletes the workspace's agents, and a
schedule goes with its agent (``ON DELETE CASCADE``).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "agent_schedules"

SQL = r"""
CREATE TABLE agentzaaheen.agent_schedules (
    tenant_id         uuid NOT NULL,
    project_id        uuid NOT NULL,
    agent_id          uuid NOT NULL,
    task              text NOT NULL CHECK (char_length(task) BETWEEN 1 AND 2000),
    schedule_time     time NOT NULL,
    schedule_days     smallint NOT NULL CHECK (schedule_days BETWEEN 1 AND 127),
    enabled           boolean NOT NULL,
    last_scheduled_on date,
    set_by            text NOT NULL CHECK (set_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    set_at            timestamptz NOT NULL,
    step_up_at        timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, project_id, agent_id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    -- An agent of the same project; the app never deletes one, only erasing the whole workspace does.
    FOREIGN KEY (tenant_id, project_id, agent_id)
        REFERENCES agentzaaheen.agents (tenant_id, project_id, agent_id) ON DELETE CASCADE
);

CREATE TRIGGER agent_schedules_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.agent_schedules
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.agent_schedules ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.agent_schedules FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.agent_schedules
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.agent_schedules FROM PUBLIC;
GRANT SELECT, INSERT ON agentzaaheen.agent_schedules TO agentzaaheen_app;
GRANT UPDATE (task, schedule_time, schedule_days, enabled, last_scheduled_on, set_by, set_at, step_up_at)
    ON agentzaaheen.agent_schedules TO agentzaaheen_app;
"""
