"""Migration 0035: users and memberships; the owner is the first user; each passkey names its user (ADR-042 slice 1).

Until now the product knew one person, assumed rather than recorded: the
Chairman, ``user:chairman``, with one passkey per tenant. A company has more
than one person, so this step records who people are, with no change to how
anything behaves yet (slices 2-5 move the code over):

- ``users``: one row per person of a tenant (a uuid and a display name, never
  deleted, only disabled). ``legacy_actor`` marks the one user who was called
  ``user:chairman`` before, so old rows (which keep that actor for good: the
  audit chain hashes them) show under that person's name.
- ``memberships``: what a user may do, tenant-wide (``project_id`` NULL) or in
  one workspace: ``owner`` (tenant-wide only), ``admin``, ``member`` or
  ``viewer``. Never deleted, only revoked; at most one active membership per
  user and scope.
- **At least one active owner.** Revoking the last active owner membership of
  a tenant, or disabling the last owner, is refused when the transaction
  commits (a constraint trigger, deferred, so a hand-over in one transaction
  works). A tenant that never had an owner (a fresh install before its first
  passkey) is not required to have one.
- **The owner is the first user; nothing old is rewritten.** Every tenant gets
  one owner with ``user_id = uuid5(NAMESPACE_URL, "agentzaaheen:user:chairman")``:
  past ``actions.approved_by`` already holds that id. Its name is the tenant's
  ``owner_display_name`` if it saved one, else "Chairman".
- ``passkeys.user_id`` and ``passkeys.rp_id``: whose passkey it is and the
  host name it was made for (a passkey made at ``localhost`` never works
  anywhere else). Existing passkeys, revoked ones too, belong to the tenant's
  owner and were made at ``localhost``. They are filled by ``ADD COLUMN ...
  DEFAULT`` (one constant each: every backfilled owner has the same id),
  then the default is dropped. That writes no UPDATE, so the trigger that
  keeps a revoked passkey unchanged (``passkey_revoked_check``) is neither
  fired nor switched off, and revoked rows stay exactly as they were. The app
  gains no right to change either column.

Migration 0006 made a tenant row for every tenant that had rows then, but did
not look at passkeys; a tenant that has a passkey and no row gets one here
(named "Tenant", as 0006 named them), so every owner has a tenant.

The walls are lifted on ``tenants``, ``tenant_settings`` and ``passkeys`` while
the owner role reads every tenant's rows, inside the migration's one
transaction, and put back before it ends (as migration 0029 did).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "users"

SQL = r"""
CREATE TABLE agentzaaheen.users (
    tenant_id    uuid NOT NULL REFERENCES agentzaaheen.tenants (tenant_id),
    user_id      uuid NOT NULL,
    display_name text NOT NULL
        CHECK (char_length(display_name) BETWEEN 1 AND 60
            AND display_name !~ '[[:cntrl:]]' AND display_name = btrim(display_name)),
    created_by   text NOT NULL CHECK (created_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    created_at   timestamptz NOT NULL,
    disabled_at  timestamptz,
    -- The actor this person had before users existed. Only the owner made by this migration has one, and
    -- its id is the one ``actions.approved_by`` already holds:
    -- uuid5(NAMESPACE_URL, "agentzaaheen:user:chairman") = b9e69b9c-33c1-5d78-b573-eb769e1cd17f
    legacy_actor text CHECK (legacy_actor IS NULL
        OR (legacy_actor = 'user:chairman' AND user_id = 'b9e69b9c-33c1-5d78-b573-eb769e1cd17f')),
    PRIMARY KEY (tenant_id, user_id)
);
-- At most one user per tenant was ever ``user:chairman``.
CREATE UNIQUE INDEX users_one_legacy ON agentzaaheen.users (tenant_id) WHERE legacy_actor IS NOT NULL;

CREATE TABLE agentzaaheen.memberships (
    tenant_id  uuid NOT NULL,
    user_id    uuid NOT NULL,
    project_id uuid,  -- NULL: the whole tenant
    role       text NOT NULL CHECK (role IN ('owner', 'admin', 'member', 'viewer')),
    granted_by text NOT NULL CHECK (granted_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    granted_at timestamptz NOT NULL,
    revoked_at timestamptz,
    FOREIGN KEY (tenant_id, user_id) REFERENCES agentzaaheen.users (tenant_id, user_id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    -- An owner owns the whole tenant, never one workspace.
    CONSTRAINT memberships_owner_tenant_wide CHECK (role <> 'owner' OR project_id IS NULL)
);
-- One active membership per user and scope. NULL (the whole tenant) counts as one scope: Postgres treats
-- NULLs as different in a unique index, so the nil uuid stands for it here (no workspace has that id).
CREATE UNIQUE INDEX memberships_one_active ON agentzaaheen.memberships
    (tenant_id, user_id, COALESCE(project_id, '00000000-0000-0000-0000-000000000000'::uuid))
    WHERE revoked_at IS NULL;
CREATE INDEX memberships_owners ON agentzaaheen.memberships (tenant_id)
    WHERE role = 'owner' AND revoked_at IS NULL;

-- A revoked membership stays revoked; a disabled user stays disabled (and no longer changes).
CREATE FUNCTION agentzaaheen.membership_revoked_stays() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF OLD.revoked_at IS NOT NULL THEN
        RAISE EXCEPTION 'a revoked membership cannot change' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER membership_revoked_check BEFORE UPDATE ON agentzaaheen.memberships
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.membership_revoked_stays();

CREATE FUNCTION agentzaaheen.user_disabled_stays() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF OLD.disabled_at IS NOT NULL THEN
        RAISE EXCEPTION 'a disabled user cannot change' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER user_disabled_check BEFORE UPDATE ON agentzaaheen.users
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.user_disabled_stays();

-- At least one active owner: an owner membership that is not revoked, of a user who is not disabled.
-- Checked at commit, and only when an owner is taken away, so a tenant that never had one is left alone.
CREATE FUNCTION agentzaaheen.tenant_keeps_an_owner() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME = 'memberships' THEN
        IF NOT (OLD.role = 'owner' AND OLD.revoked_at IS NULL AND NEW.revoked_at IS NOT NULL) THEN
            RETURN NULL;
        END IF;
    ELSIF NOT (OLD.disabled_at IS NULL AND NEW.disabled_at IS NOT NULL AND EXISTS (
            SELECT 1 FROM agentzaaheen.memberships m
            WHERE m.tenant_id = NEW.tenant_id AND m.user_id = NEW.user_id
                AND m.role = 'owner' AND m.revoked_at IS NULL)) THEN
        RETURN NULL;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM agentzaaheen.memberships m
        JOIN agentzaaheen.users u ON u.tenant_id = m.tenant_id AND u.user_id = m.user_id
        WHERE m.tenant_id = NEW.tenant_id AND m.role = 'owner' AND m.revoked_at IS NULL
            AND u.disabled_at IS NULL
    ) THEN
        RAISE EXCEPTION 'a tenant must keep at least one active owner' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END
$$;
CREATE CONSTRAINT TRIGGER memberships_keep_an_owner AFTER UPDATE ON agentzaaheen.memberships
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.tenant_keeps_an_owner();
CREATE CONSTRAINT TRIGGER users_keep_an_owner AFTER UPDATE ON agentzaaheen.users
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.tenant_keeps_an_owner();

-- The backfill reads every tenant's rows: the walls are lifted for it, inside this one transaction.
ALTER TABLE agentzaaheen.tenants NO FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.tenants DISABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.tenant_settings NO FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.tenant_settings DISABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.passkeys NO FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.passkeys DISABLE ROW LEVEL SECURITY;

-- A tenant with a passkey but no tenant row (migration 0006 did not look at passkeys) gets one.
INSERT INTO agentzaaheen.tenants (tenant_id, name)
SELECT DISTINCT tenant_id, 'Tenant' FROM agentzaaheen.passkeys
ON CONFLICT (tenant_id) DO NOTHING;

-- Every tenant's owner: the person who was ``user:chairman``, under the id past approvals already hold.
INSERT INTO agentzaaheen.users (tenant_id, user_id, display_name, created_by, created_at, legacy_actor)
SELECT t.tenant_id, 'b9e69b9c-33c1-5d78-b573-eb769e1cd17f'::uuid, COALESCE(s.owner_display_name, 'Chairman'),
    'system:identity', now(), 'user:chairman'
FROM agentzaaheen.tenants t LEFT JOIN agentzaaheen.tenant_settings s ON s.tenant_id = t.tenant_id;
INSERT INTO agentzaaheen.memberships (tenant_id, user_id, project_id, role, granted_by, granted_at)
SELECT tenant_id, user_id, NULL, 'owner', 'system:identity', created_at FROM agentzaaheen.users;

-- Each passkey names its user and its host. Filled by the column defaults (no UPDATE: a revoked passkey
-- is never touched and its trigger stays on), then the defaults go: a new passkey must say both.
ALTER TABLE agentzaaheen.passkeys
    ADD COLUMN user_id uuid NOT NULL DEFAULT 'b9e69b9c-33c1-5d78-b573-eb769e1cd17f',
    ADD COLUMN rp_id text NOT NULL DEFAULT 'localhost'
        CHECK (char_length(rp_id) BETWEEN 1 AND 253 AND rp_id ~ '^[a-z0-9.-]+$');
ALTER TABLE agentzaaheen.passkeys
    ALTER COLUMN user_id DROP DEFAULT,
    ALTER COLUMN rp_id DROP DEFAULT,
    ADD CONSTRAINT passkeys_user FOREIGN KEY (tenant_id, user_id)
        REFERENCES agentzaaheen.users (tenant_id, user_id);
CREATE INDEX passkeys_by_user ON agentzaaheen.passkeys (tenant_id, user_id);

ALTER TABLE agentzaaheen.tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.tenants FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.tenant_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.tenant_settings FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.passkeys ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.passkeys FORCE ROW LEVEL SECURITY;

-- Tenant-level tables: the whole tenant, never another one.
ALTER TABLE agentzaaheen.users ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.users FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_wall ON agentzaaheen.users
    USING (tenant_id = (SELECT agentzaaheen.current_tenant()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant()));
ALTER TABLE agentzaaheen.memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.memberships FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_wall ON agentzaaheen.memberships
    USING (tenant_id = (SELECT agentzaaheen.current_tenant()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant()));

REVOKE ALL ON agentzaaheen.users, agentzaaheen.memberships FROM PUBLIC;
REVOKE ALL ON FUNCTION agentzaaheen.membership_revoked_stays(), agentzaaheen.user_disabled_stays(),
    agentzaaheen.tenant_keeps_an_owner() FROM PUBLIC;
-- Disabled and revoked, never deleted; only a name can be changed, never who someone was before or a role.
GRANT SELECT, INSERT ON agentzaaheen.users, agentzaaheen.memberships TO agentzaaheen_app;
GRANT UPDATE (display_name, disabled_at) ON agentzaaheen.users TO agentzaaheen_app;
GRANT UPDATE (revoked_at) ON agentzaaheen.memberships TO agentzaaheen_app;
"""
