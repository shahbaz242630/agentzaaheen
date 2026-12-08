"""Migration 0049: invites, so an owner or admin can bring another person in (ADR-042 slice 4, §7).

A company has more than one person. An owner or admin makes an invite on the
Members page (with their own passkey) and shares its link; the person who opens
it picks a display name and makes a passkey on their own device. The link
holds a random 32-byte token; this table keeps only its SHA-256, so a copy of
the database never lets anyone in.

- **One row per invite**, behind the tenant wall like ``users`` and
  ``memberships``: the role it gives (``admin``, ``member`` or ``viewer``,
  never ``owner``: an owner is made from someone already in, on the Members
  page), its scope (``project_id`` NULL = the whole tenant, else one
  workspace), who made it and when, and when it lapses (at most 72 hours
  after it was made).
- **One use.** Accepting marks it used (by whom, when) in the same transaction
  that adds the person, their membership and their passkey. Revoking marks it
  revoked (by whom, when). Once used or revoked it never changes again (a
  trigger), and it can never be both.
- **Never deleted**: used, revoked and lapsed invites stay as history. The app
  may add rows and set only the used and revoked columns (column grants).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "invites"

SQL = r"""
CREATE TABLE agentzaaheen.invites (
    tenant_id    uuid NOT NULL REFERENCES agentzaaheen.tenants (tenant_id),
    invite_id    uuid NOT NULL,
    role         text NOT NULL CHECK (role IN ('admin', 'member', 'viewer')),
    project_id   uuid,  -- NULL: the whole tenant
    -- SHA-256 of the 32 random bytes in the link; the token itself is never kept.
    token_sha256 bytea NOT NULL CHECK (octet_length(token_sha256) = 32),
    created_by   text NOT NULL CHECK (created_by ~ '^user:[0-9a-f-]{36}$'),
    created_at   timestamptz NOT NULL,
    expires_at   timestamptz NOT NULL,
    used_at      timestamptz,
    used_by      text CHECK (used_by ~ '^user:[0-9a-f-]{36}$'),
    revoked_at   timestamptz,
    revoked_by   text CHECK (revoked_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    PRIMARY KEY (tenant_id, invite_id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    CONSTRAINT invites_lapse CHECK (expires_at > created_at AND expires_at <= created_at + interval '72 hours'),
    CONSTRAINT invites_used_whole CHECK ((used_at IS NULL) = (used_by IS NULL)),
    CONSTRAINT invites_revoked_whole CHECK ((revoked_at IS NULL) = (revoked_by IS NULL)),
    CONSTRAINT invites_used_or_revoked CHECK (used_at IS NULL OR revoked_at IS NULL)
);
-- A token names one invite, ever.
CREATE UNIQUE INDEX invites_by_token ON agentzaaheen.invites (token_sha256);
CREATE INDEX invites_pending ON agentzaaheen.invites (tenant_id, expires_at)
    WHERE used_at IS NULL AND revoked_at IS NULL;

-- Used or revoked: settled for good.
CREATE FUNCTION agentzaaheen.invite_settled_stays() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF OLD.used_at IS NOT NULL OR OLD.revoked_at IS NOT NULL THEN
        RAISE EXCEPTION 'a used or revoked invite cannot change' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER invite_settled_check BEFORE UPDATE ON agentzaaheen.invites
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.invite_settled_stays();

ALTER TABLE agentzaaheen.invites ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.invites FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_wall ON agentzaaheen.invites
    USING (tenant_id = (SELECT agentzaaheen.current_tenant()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant()));

REVOKE ALL ON agentzaaheen.invites FROM PUBLIC;
REVOKE ALL ON FUNCTION agentzaaheen.invite_settled_stays() FROM PUBLIC;
-- Added, then used or revoked once; never deleted, and what it gives never changes.
GRANT SELECT, INSERT ON agentzaaheen.invites TO agentzaaheen_app;
GRANT UPDATE (used_at, used_by, revoked_at, revoked_by) ON agentzaaheen.invites TO agentzaaheen_app;
"""
