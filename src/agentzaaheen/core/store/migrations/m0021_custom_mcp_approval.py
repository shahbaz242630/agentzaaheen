"""Migration 0021: approving a custom MCP server, and switching it off when its tools change (ADR-041 slice 2).

A server added on the MCP tab can now be **approved** by the Chairman with
Windows Hello, after a test listed its tools. The approval keeps who and when,
the fingerprint of the exact tool list approved, and the tools he ticked as
"only reads" (every other tool stays an acting tool). If a later test lists a
different set of tools, the server is **changed** and off until approved again.

Rules the database holds, whatever the app does:

- A server is always added as a request (an insert can never be approved).
- An approval is whole (who, when, fingerprint and ticks together) and only
  ``user:`` actors approve.
- An approved server's current listing, when there is one, is the one approved.
- Becoming approved needs the listed tools, with that fingerprint, and every
  "only reads" tick must name one of them.
- Switching off (back to ``requested``) clears the approval; a changed or
  removed row keeps it as a record.

Still nothing here gives a server to an agent or the chat: that is slice 3.
Keys are never kept here: each server's key is in the vault, in a slot named
after this row's id.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "custom_mcp_approval"

SQL = r"""
ALTER TABLE agentzaaheen.custom_mcp_servers DROP CONSTRAINT custom_mcp_servers_status_check;
ALTER TABLE agentzaaheen.custom_mcp_servers
    ADD CONSTRAINT custom_mcp_servers_status_check
        CHECK (status IN ('requested', 'approved', 'changed', 'removed')),
    ADD COLUMN approved_by text CHECK (approved_by ~ '^user:[A-Za-z0-9_.-]{1,64}$'),
    ADD COLUMN approved_at timestamptz CHECK (approved_at IS NULL OR approved_at >= added_at),
    ADD COLUMN approved_fingerprint text CHECK (approved_fingerprint ~ '^[0-9a-f]{64}$'),
    ADD COLUMN read_only_tools jsonb CHECK (read_only_tools IS NULL OR (jsonb_typeof(read_only_tools) = 'array'
        AND jsonb_array_length(read_only_tools) <= 500)),
    -- An approval is whole: all four or none.
    ADD CONSTRAINT custom_mcp_approval_whole CHECK (
        (approved_at IS NULL) = (approved_by IS NULL)
        AND (approved_at IS NULL) = (approved_fingerprint IS NULL)
        AND (approved_at IS NULL) = (read_only_tools IS NULL)),
    -- Approved and changed servers carry their approval; a request carries none.
    ADD CONSTRAINT custom_mcp_approval_kept CHECK (status NOT IN ('approved', 'changed') OR approved_at IS NOT NULL),
    ADD CONSTRAINT custom_mcp_request_unapproved CHECK (status <> 'requested' OR approved_at IS NULL),
    -- An approved server never lists tools other than the ones approved.
    ADD CONSTRAINT custom_mcp_approved_listing CHECK (
        status <> 'approved' OR tools_fingerprint IS NULL OR tools_fingerprint = approved_fingerprint);

-- Added only as a request.
CREATE FUNCTION agentzaaheen.custom_mcp_added_as_request() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.status <> 'requested' OR NEW.approved_at IS NOT NULL THEN
        RAISE EXCEPTION 'a custom MCP server is added only as a request' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER custom_mcp_added_check BEFORE INSERT ON agentzaaheen.custom_mcp_servers
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.custom_mcp_added_as_request();

-- Becoming approved (or changing what is approved) needs the tools listed now, and ticks naming them.
CREATE FUNCTION agentzaaheen.custom_mcp_approval_checks() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.status = 'approved' AND (
        OLD.status IS DISTINCT FROM 'approved'
        OR NEW.approved_fingerprint IS DISTINCT FROM OLD.approved_fingerprint
        OR NEW.read_only_tools IS DISTINCT FROM OLD.read_only_tools
        OR NEW.approved_at IS DISTINCT FROM OLD.approved_at
    ) THEN
        IF NEW.tools IS NULL OR NEW.tools_fingerprint IS DISTINCT FROM NEW.approved_fingerprint THEN
            RAISE EXCEPTION 'a custom MCP server is approved only with the tools it lists now'
                USING ERRCODE = 'check_violation';
        END IF;
        IF EXISTS (
            SELECT 1 FROM jsonb_array_elements(NEW.read_only_tools) AS tick
            WHERE jsonb_typeof(tick) <> 'string'
               OR NOT EXISTS (
                   SELECT 1 FROM jsonb_array_elements(NEW.tools) AS tool
                   WHERE tool ->> 'name' = tick #>> '{}')
        ) THEN
            RAISE EXCEPTION 'an "only reads" tick names a tool the server does not list'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER custom_mcp_approval_check BEFORE UPDATE ON agentzaaheen.custom_mcp_servers
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.custom_mcp_approval_checks();

REVOKE ALL ON FUNCTION agentzaaheen.custom_mcp_added_as_request() FROM PUBLIC;
REVOKE ALL ON FUNCTION agentzaaheen.custom_mcp_approval_checks() FROM PUBLIC;
GRANT UPDATE (approved_by, approved_at, approved_fingerprint, read_only_tools)
    ON agentzaaheen.custom_mcp_servers TO agentzaaheen_app;
"""
