"""Migration 0026: the knowledge bank's ``company`` section, for the Board only (ADR-037, F12 slice 2).

``company_pieces`` holds short passages cut from our own documents on the
laptop (the foundation documents and the handoffs; Chairman, 3 Dec 2026), each
with the file it came from, a git-style blob id of its bytes and when it was
read, like ``knowledge_pieces`` (migration 0020) but at tenant level: these
documents belong to the company, not to one project.

The section's readers are enforced by Postgres, not by Python alone: a row is
visible only in a transaction for its tenant **with no workspace set**, which
is how the Board's own work runs. A workspace's chat, agents and jobs always
run with their workspace set, so they can never find these passages, even
with hand-written SQL (ADR-037: "retrieval is filtered by the reader's
sections before the search, never after"; ADR-039 walls).

The app may read, add and delete (a changed or unlisted file is replaced as a
whole: these rows are copies of documents kept on the laptop, never the only
record).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "company_knowledge"

SQL = r"""
CREATE TABLE agentzaaheen.company_pieces (
    tenant_id   uuid NOT NULL REFERENCES agentzaaheen.tenants (tenant_id),
    section     text NOT NULL CHECK (section IN ('company')),
    source      text NOT NULL CHECK (source ~ '^[A-Za-z0-9_.][A-Za-z0-9_./-]{0,199}$' AND source !~ '\.\.'),
    blob_sha    text NOT NULL CHECK (blob_sha ~ '^[0-9a-f]{40}$'),
    position    integer NOT NULL CHECK (position BETWEEN 0 AND 999),
    title       text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 200),
    body        text NOT NULL CHECK (char_length(body) BETWEEN 1 AND 4000),
    read_at     timestamptz NOT NULL,
    words       tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('english', title), 'A') || setweight(to_tsvector('english', body), 'B')
    ) STORED,
    PRIMARY KEY (tenant_id, section, source, position)
);

CREATE INDEX company_pieces_words ON agentzaaheen.company_pieces USING gin (words);

-- The Board's own work only: this tenant, and no workspace named for the transaction.
CREATE FUNCTION agentzaaheen.at_board_level() RETURNS boolean
    LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
    SELECT COALESCE(current_setting('app.workspace_id', true), '') = ''
$$;

ALTER TABLE agentzaaheen.company_pieces ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.company_pieces FORCE ROW LEVEL SECURITY;
CREATE POLICY board_wall ON agentzaaheen.company_pieces
    USING (tenant_id = (SELECT agentzaaheen.current_tenant()) AND (SELECT agentzaaheen.at_board_level()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant()) AND (SELECT agentzaaheen.at_board_level()));

REVOKE ALL ON agentzaaheen.company_pieces FROM PUBLIC;
REVOKE ALL ON FUNCTION agentzaaheen.at_board_level() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agentzaaheen.at_board_level() TO agentzaaheen_app;
GRANT SELECT, INSERT, DELETE ON agentzaaheen.company_pieces TO agentzaaheen_app;
"""
