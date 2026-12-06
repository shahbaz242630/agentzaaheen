"""Migration 0037: the tenant's model hosts and which host does which job (ADR-046 slice 1).

Until now one model host was built into the code (our own server, reached
through the tunnel) and given at start with ``--model-url``. A customer runs
their own install (ADR-043), so each tenant now keeps its own:

- ``model_hosts``: one row per host. ``label`` is the short slug logs and
  records show (the same shape the model-id columns of 0007, 0010, 0012, 0014
  and 0018 accept, so they keep their checks); ``upstream_model`` is the name
  the host itself knows the model by (any text up to 200 characters, never put
  in an id column). ``base_url`` is a scheme, host and port only: no user,
  password, path or query. ``kind`` is how it is spoken to; ``for_chat``,
  ``for_embed`` and ``for_search`` say what it is used for (at least one);
  ``trust`` says whether customer data may go there (``private``) or not
  (``cloud``); ``auth`` says what a call carries, and ``key_ref`` /
  ``access_ref`` name the vault slots (``connector/name``) that hold it, never
  the secret itself. The last test's findings sit beside it. Rows are never
  deleted: a host is removed (``removed_at``) and then never changes again.
  Only one host that is not removed may have a label.
- ``model_assignments``: which host does each job: chat at level 2 and 2b,
  meaning (embed), web search, and levels 3 and 4. One row per job.

Slice 1 changes no behaviour: nothing reads these tables to route a call yet.
A one-time importer turns today's ``--model-url`` into the equivalent rows.
Both tables are tenant-level, behind the tenant wall.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "model_hosts"

SQL = r"""
CREATE TABLE agentzaaheen.model_hosts (
    tenant_id      uuid NOT NULL REFERENCES agentzaaheen.tenants (tenant_id),
    host_id        uuid NOT NULL,
    label          text NOT NULL CHECK (label ~ '^[a-z0-9][a-z0-9.-]{0,63}$'),
    kind           text NOT NULL
        CHECK (kind IN ('openai_compatible', 'anthropic', 'openai_cloud', 'searxng')),
    -- A scheme, a host and maybe a port: no user, password, path, query or fragment.
    base_url       text NOT NULL
        CHECK (char_length(base_url) <= 300 AND base_url ~ '^https?://[a-z0-9.\[\]:-]+$'),
    upstream_model text NOT NULL
        CHECK (char_length(upstream_model) BETWEEN 1 AND 200 AND upstream_model !~ '[[:cntrl:]]'),
    for_chat       boolean NOT NULL,
    for_embed      boolean NOT NULL,
    for_search     boolean NOT NULL,
    trust          text NOT NULL CHECK (trust IN ('private', 'cloud')),
    auth           text NOT NULL CHECK (auth IN ('none', 'bearer', 'bearer_access')),
    -- Which vault slot holds the key and the Cloudflare Access token: a name, never the secret.
    key_ref        text CHECK (key_ref ~ '^[a-z0-9][a-z0-9_:-]{0,63}/[a-z0-9][a-z0-9_]{0,63}$'),
    access_ref     text CHECK (access_ref ~ '^[a-z0-9][a-z0-9_:-]{0,63}/[a-z0-9][a-z0-9_]{0,63}$'),
    -- What the last test found (all empty until the first test).
    context_tokens integer CHECK (context_tokens > 0),
    embed_dims     integer CHECK (embed_dims BETWEEN 1 AND 2000),
    verdict        text CHECK (verdict ~ '^model_host\.[a-z_]{1,60}$'),
    tested_at      timestamptz,
    changed_by     text NOT NULL CHECK (changed_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    changed_at     timestamptz NOT NULL,
    step_up_at     timestamptz,  -- the passkey signature that allowed the newest change (none for an import)
    created_at     timestamptz NOT NULL,
    removed_at     timestamptz,
    PRIMARY KEY (tenant_id, host_id),
    CONSTRAINT model_hosts_used_for_something CHECK (for_chat OR for_embed OR for_search),
    -- A search host only searches; the two cloud doors are cloud and never search.
    CONSTRAINT model_hosts_searxng_searches CHECK (kind <> 'searxng' OR (for_search AND NOT for_chat
        AND NOT for_embed)),
    CONSTRAINT model_hosts_cloud_doors CHECK (kind NOT IN ('anthropic', 'openai_cloud')
        OR (trust = 'cloud' AND NOT for_search)),
    -- A key slot exactly when the call carries a key; an Access slot exactly with bearer + Access.
    CONSTRAINT model_hosts_key_ref CHECK ((auth = 'none') = (key_ref IS NULL)),
    CONSTRAINT model_hosts_access_ref CHECK ((auth = 'bearer_access') = (access_ref IS NOT NULL)),
    CONSTRAINT model_hosts_tested CHECK ((verdict IS NULL) = (tested_at IS NULL))
);
-- One host that is not removed per label: the label is what logs and records name.
CREATE UNIQUE INDEX model_hosts_one_label ON agentzaaheen.model_hosts (tenant_id, label)
    WHERE removed_at IS NULL;

-- A removed host stays removed and no longer changes.
CREATE FUNCTION agentzaaheen.model_host_removed_stays() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF OLD.removed_at IS NOT NULL THEN
        RAISE EXCEPTION 'a removed model host cannot change' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER model_host_removed_check BEFORE UPDATE ON agentzaaheen.model_hosts
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.model_host_removed_stays();

CREATE TABLE agentzaaheen.model_assignments (
    tenant_id  uuid NOT NULL,
    job        text NOT NULL CHECK (job IN ('level2', 'level2b', 'embed', 'search', 'level3', 'level4')),
    host_id    uuid NOT NULL,
    changed_by text NOT NULL CHECK (changed_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    changed_at timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, job),
    FOREIGN KEY (tenant_id, host_id) REFERENCES agentzaaheen.model_hosts (tenant_id, host_id)
);

-- Tenant-level tables: the whole tenant, never another one.
ALTER TABLE agentzaaheen.model_hosts ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.model_hosts FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_wall ON agentzaaheen.model_hosts
    USING (tenant_id = (SELECT agentzaaheen.current_tenant()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant()));
ALTER TABLE agentzaaheen.model_assignments ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.model_assignments FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_wall ON agentzaaheen.model_assignments
    USING (tenant_id = (SELECT agentzaaheen.current_tenant()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant()));

REVOKE ALL ON agentzaaheen.model_hosts, agentzaaheen.model_assignments FROM PUBLIC;
REVOKE ALL ON FUNCTION agentzaaheen.model_host_removed_stays() FROM PUBLIC;
-- A host is added, tested and removed, never deleted; what it is (its address, model and trust) never
-- changes in place. A job is moved to another host, never deleted.
GRANT SELECT, INSERT ON agentzaaheen.model_hosts TO agentzaaheen_app;
GRANT UPDATE (context_tokens, embed_dims, verdict, tested_at, removed_at) ON agentzaaheen.model_hosts
    TO agentzaaheen_app;
GRANT SELECT, INSERT, UPDATE ON agentzaaheen.model_assignments TO agentzaaheen_app;
"""
