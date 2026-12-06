"""Migration 0038: several passkeys per person, named, and never the last one taken away (ADR-042 slice 3).

Until now a tenant had at most one active passkey (the unique index
``passkeys_one_active`` from migration 0005). A person now keeps several, one
per device, so losing one device never locks them out:

- **The one-active index goes.** Each passkey is found by its credential id
  (the primary key already makes that unique within a tenant).
- **A name** (``name``): what its owner calls it ("Work laptop"), 1 to 60
  characters, no control characters, no spaces at either end. Passkeys kept
  before are called "Passkey" (filled by ``ADD COLUMN ... DEFAULT``, so no
  UPDATE runs and the trigger that keeps a revoked passkey unchanged is
  neither fired nor switched off). The app may rename an active passkey; a
  revoked one stays exactly as it was (that trigger refuses the change).
  ``last_used_at`` (migration 0005) already says when each was last used.
- **At most 10 active passkeys per person**, checked as each one is added,
  after waiting for any other change to that person's passkeys (a lock per
  person), so two adds at once cannot both slip past the limit.
- **A person's last active passkey cannot be revoked.** Checked when the
  transaction commits (a constraint trigger, deferred), under the same lock
  per person, so recovery can revoke a person's old passkeys and add the new
  one in one transaction, and two removals at once cannot leave nobody able
  to sign in.

Revoked rows are kept for good, as before; the app still cannot delete one.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "several_passkeys"

SQL = r"""
DROP INDEX agentzaaheen.passkeys_one_active;

ALTER TABLE agentzaaheen.passkeys
    ADD COLUMN name text NOT NULL DEFAULT 'Passkey'
        CHECK (char_length(name) BETWEEN 1 AND 60 AND name !~ '[[:cntrl:]]' AND name = btrim(name));
CREATE INDEX passkeys_active_by_user ON agentzaaheen.passkeys (tenant_id, user_id) WHERE revoked_at IS NULL;

-- One change to a person's passkeys at a time: each check below counts only after the others committed.
CREATE FUNCTION agentzaaheen.passkeys_lock_person(tenant uuid, person uuid) RETURNS void
    LANGUAGE sql SET search_path = pg_catalog AS $$
    SELECT pg_advisory_xact_lock(hashtextextended('agentzaaheen.passkeys:' || tenant::text || ':' || person::text, 0))
$$;

-- At most 10 active passkeys per person.
CREATE FUNCTION agentzaaheen.passkeys_at_most_ten() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.revoked_at IS NOT NULL THEN
        RETURN NEW;
    END IF;
    PERFORM agentzaaheen.passkeys_lock_person(NEW.tenant_id, NEW.user_id);
    IF (SELECT count(*) FROM agentzaaheen.passkeys p
        WHERE p.tenant_id = NEW.tenant_id AND p.user_id = NEW.user_id AND p.revoked_at IS NULL) >= 10 THEN
        RAISE EXCEPTION 'a person keeps at most 10 active passkeys' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER passkeys_at_most_ten_check BEFORE INSERT ON agentzaaheen.passkeys
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.passkeys_at_most_ten();

-- A person's last active passkey stays: checked at commit, so a revoke and an add can share a transaction.
CREATE FUNCTION agentzaaheen.passkeys_keep_the_last() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NOT (OLD.revoked_at IS NULL AND NEW.revoked_at IS NOT NULL) THEN
        RETURN NULL;
    END IF;
    PERFORM agentzaaheen.passkeys_lock_person(NEW.tenant_id, NEW.user_id);
    IF NOT EXISTS (
        SELECT 1 FROM agentzaaheen.passkeys p
        WHERE p.tenant_id = NEW.tenant_id AND p.user_id = NEW.user_id AND p.revoked_at IS NULL
    ) THEN
        RAISE EXCEPTION 'a person''s last passkey cannot be revoked' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END
$$;
CREATE CONSTRAINT TRIGGER passkeys_keep_the_last_check AFTER UPDATE ON agentzaaheen.passkeys
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.passkeys_keep_the_last();

REVOKE ALL ON FUNCTION agentzaaheen.passkeys_lock_person(uuid, uuid), agentzaaheen.passkeys_at_most_ten(),
    agentzaaheen.passkeys_keep_the_last() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agentzaaheen.passkeys_lock_person(uuid, uuid) TO agentzaaheen_app;
-- A passkey may be renamed while active; nothing else about it changes but its counter, last use and revoking.
GRANT UPDATE (name) ON agentzaaheen.passkeys TO agentzaaheen_app;
"""
