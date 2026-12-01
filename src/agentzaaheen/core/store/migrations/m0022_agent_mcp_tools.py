"""Migration 0022: giving an agent a custom MCP tool, and a record of every call (ADR-SEC-011, F20 slice 3b-1b).

**Given tools.** The Chairman gives one agent one tool of an approved custom
MCP server, with Windows Hello. The row keeps the exact tool, whether it only
reads (it was ticked "only reads") or acts, and the fingerprint of the tool
list that was approved when it was given. A tool only counts while its server
is still approved with that same list and that same tick: approving the server
again (a new list or new ticks) means giving the tool again. Taking a tool away
deletes the row. Rows sit behind the workspace wall, like the agents.

Rules the database holds, whatever the app does:

- Only a person gives a tool, with a passkey step-up time.
- The server must be approved now with the fingerprint kept, the tool must be
  one it lists, and "read" must match the "only reads" tick.
- At most 6 given tools per agent (the gate's limit for all of an agent's tools).
- A given tool is never changed: it is taken away and given again.

**Call records.** Every call through ``McpCaller`` (allowed or not) is one row:
which server, which run, which tool, the verdict, whether it went out, whether
this failure paused the server, sizes and a hash of what was sent. Never the
words. The per-run, per-day and failure limits are read from these rows, so a
restart forgets nothing. Rows are only ever added.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "agent_mcp_tools"

SQL = r"""
CREATE TABLE agentzaaheen.agent_mcp_tools (
    tenant_id     uuid NOT NULL,
    project_id    uuid NOT NULL,
    agent_id      uuid NOT NULL,
    server_id     uuid NOT NULL,
    tool          text NOT NULL CHECK (tool ~ '^[A-Za-z0-9_./-]{1,128}$'),
    level         text NOT NULL CHECK (level IN ('read', 'act')),
    fingerprint   text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    given_by      text NOT NULL CHECK (given_by ~ '^user:[A-Za-z0-9_.-]{1,64}$'),
    given_at      timestamptz NOT NULL,
    step_up_at    timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, project_id, agent_id, server_id, tool),
    FOREIGN KEY (tenant_id, project_id, agent_id)
        REFERENCES agentzaaheen.agents (tenant_id, project_id, agent_id),
    FOREIGN KEY (tenant_id, server_id) REFERENCES agentzaaheen.custom_mcp_servers (tenant_id, id)
);
CREATE INDEX agent_mcp_tools_by_server ON agentzaaheen.agent_mcp_tools (tenant_id, server_id);

-- Given only for a tool the server lists under its current approval, at the level it was ticked, and
-- at most 6 per agent.
CREATE FUNCTION agentzaaheen.agent_mcp_tool_given_check() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    server record;
    ticked boolean;
BEGIN
    SELECT status, approved_fingerprint, tools, read_only_tools INTO server
    FROM agentzaaheen.custom_mcp_servers WHERE tenant_id = NEW.tenant_id AND id = NEW.server_id;
    IF NOT FOUND OR server.status <> 'approved' OR server.approved_fingerprint IS DISTINCT FROM NEW.fingerprint
    THEN
        RAISE EXCEPTION 'a tool is given only from a server approved with that tool list'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM jsonb_array_elements(server.tools) AS t WHERE t ->> 'name' = NEW.tool) THEN
        RAISE EXCEPTION 'a tool is given only if the server lists it' USING ERRCODE = 'check_violation';
    END IF;
    ticked := EXISTS (
        SELECT 1 FROM jsonb_array_elements(server.read_only_tools) AS r WHERE r #>> '{}' = NEW.tool);
    IF ticked <> (NEW.level = 'read') THEN
        RAISE EXCEPTION 'a tool is given at the level the Chairman ticked' USING ERRCODE = 'check_violation';
    END IF;
    IF (SELECT count(*) FROM agentzaaheen.agent_mcp_tools
        WHERE tenant_id = NEW.tenant_id AND project_id = NEW.project_id AND agent_id = NEW.agent_id) >= 6 THEN
        RAISE EXCEPTION 'an agent has at most 6 tools' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER agent_mcp_tool_given BEFORE INSERT ON agentzaaheen.agent_mcp_tools
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.agent_mcp_tool_given_check();

ALTER TABLE agentzaaheen.agent_mcp_tools ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.agent_mcp_tools FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.agent_mcp_tools
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

CREATE TABLE agentzaaheen.custom_mcp_calls (
    id            uuid PRIMARY KEY,
    seq           bigint GENERATED ALWAYS AS IDENTITY UNIQUE,  -- the order calls were kept in
    tenant_id     uuid NOT NULL,
    server_id     uuid NOT NULL,
    run_id        uuid NOT NULL,
    tool          text NOT NULL CHECK (char_length(tool) <= 128),
    at            timestamptz NOT NULL,
    verdict       text NOT NULL CHECK (verdict ~ '^mcp_call\.[a-z_]{1,32}$'),
    outcome       text CHECK (char_length(outcome) <= 64),
    went_out      boolean NOT NULL,  -- the call itself was sent (counts toward the run and day limits)
    paused        boolean NOT NULL,  -- this failure paused the server for an hour
    sent_bytes    integer CHECK (sent_bytes >= 0),
    sent_sha256   text CHECK (sent_sha256 ~ '^[0-9a-f]{64}$'),
    reply_chars   integer NOT NULL CHECK (reply_chars >= 0),
    FOREIGN KEY (tenant_id, server_id) REFERENCES agentzaaheen.custom_mcp_servers (tenant_id, id),
    CHECK (NOT paused OR verdict = 'mcp_call.failed')
);
CREATE INDEX custom_mcp_calls_by_server ON agentzaaheen.custom_mcp_calls (tenant_id, server_id, at);
CREATE INDEX custom_mcp_calls_by_run ON agentzaaheen.custom_mcp_calls (tenant_id, run_id);

ALTER TABLE agentzaaheen.custom_mcp_calls ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.custom_mcp_calls FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_wall ON agentzaaheen.custom_mcp_calls
    USING (tenant_id = (SELECT agentzaaheen.current_tenant()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant()));

REVOKE ALL ON agentzaaheen.agent_mcp_tools, agentzaaheen.custom_mcp_calls FROM PUBLIC;
REVOKE ALL ON FUNCTION agentzaaheen.agent_mcp_tool_given_check() FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON agentzaaheen.agent_mcp_tools TO agentzaaheen_app;
GRANT SELECT, INSERT ON agentzaaheen.custom_mcp_calls TO agentzaaheen_app;
"""
