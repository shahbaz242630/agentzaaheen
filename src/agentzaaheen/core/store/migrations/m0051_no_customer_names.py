"""Migration 0051: the owner's word that the tenant has no customer names (Chairman, 8 Dec 2026).

While the customer-name list is empty, email reply drafts and email sends are
held, as with no list at all, because the check could catch nothing. The owner
may say "we have no customer names": then an empty list lets replies through.
That lowers safety, so it is the owner's alone, with their own passkey.

One row per tenant at most, behind the tenant wall:

- ``key_id``: the name key in use when the owner confirmed. A confirmation
  counts only for that key: a new key (an empty list again) needs the owner's
  word again. Once the list holds a name the confirmation no longer matters
  (prints are never deleted while the key lasts), so nothing has to clear it;
- ``confirmed_by``: the owner, ``user:<uuid>``;
- ``confirmed_at``: when; ``step_up_at``: the passkey signature that allowed it.

Taking the word back (holding replies again) deletes the row: it only makes the
check stricter. The audit log keeps both steps.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "no_customer_names"

SQL = r"""
CREATE TABLE agentzaaheen.no_customer_names (
    tenant_id    uuid PRIMARY KEY REFERENCES agentzaaheen.tenants (tenant_id),
    key_id       text NOT NULL CHECK (key_id ~ '^[a-z0-9][a-z0-9-]{0,62}$'),
    confirmed_by text NOT NULL
        CHECK (confirmed_by ~ '^user:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'),
    confirmed_at timestamptz NOT NULL,
    step_up_at   timestamptz NOT NULL  -- the owner's passkey signature that allowed it
);

ALTER TABLE agentzaaheen.no_customer_names ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.no_customer_names FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_wall ON agentzaaheen.no_customer_names
    USING (tenant_id = (SELECT agentzaaheen.current_tenant()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant()));

REVOKE ALL ON agentzaaheen.no_customer_names FROM PUBLIC;
-- Confirmed (or confirmed again for a new key) and taken back; the audit log keeps the history.
GRANT SELECT, INSERT, UPDATE, DELETE ON agentzaaheen.no_customer_names TO agentzaaheen_app;
"""
