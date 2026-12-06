"""Migration 0045: a folder's "Your model host (private)" approval names the host it was given for (ADR-046 slice 4).

A folder set to ``our_server`` lets a few short passages of its files go with a
chat question to the chat's model host, when that host is trusted with customer
data. Until now the approval named no host. From slice 4 the owner can change
which host is private (Customize → Models), so the approval now records which
host it was given for:

- ``local_folders.approved_host``: the private host's id at approval, and
  ``approved_host_hash``: the SHA-256 (hex) of that host's address. Both or
  neither, and only on an ``our_server`` folder. When the chat's host is another
  one (another id, or an address with another hash), the folder **pauses**: its
  passages are not offered until someone signs Our server for it again, which
  records the host of that moment. A host row never changes in place (0037), so
  a changed host is always a new id.
- **One-time backfill.** Folders already set to ``our_server`` were approved for
  our own server, which the one-time import (0037) wrote as the host
  ``local-gemma`` (actor ``system:model-import``). Each is linked to its
  tenant's live imported host, so nothing pauses on upgrade. Folders in an
  archived workspace are left as they are (nothing changes in a closed
  workspace); a tenant with no imported host has nothing to link, and its
  folders stay paused until signed again (fails closed).

The app may set the two columns with a setting change; nothing else changes.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "folder_host_tie"

_COLUMNS = r"""
-- Adding the foreign key checks every folder row against the hosts; that check reads both tables, so their
-- walls are lifted for it (inside this one transaction) and put back straight after.
ALTER TABLE agentzaaheen.local_folders NO FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.local_folders DISABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.model_hosts NO FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.model_hosts DISABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.local_folders
    ADD COLUMN approved_host uuid,
    ADD COLUMN approved_host_hash text CHECK (approved_host_hash ~ '^[0-9a-f]{64}$'),
    ADD CONSTRAINT local_folders_host_both CHECK ((approved_host IS NULL) = (approved_host_hash IS NULL)),
    ADD CONSTRAINT local_folders_host_our_server CHECK (approved_host IS NULL OR setting = 'our_server'),
    ADD CONSTRAINT local_folders_host_fk FOREIGN KEY (tenant_id, approved_host)
        REFERENCES agentzaaheen.model_hosts (tenant_id, host_id);
ALTER TABLE agentzaaheen.local_folders ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.local_folders FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.model_hosts ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.model_hosts FORCE ROW LEVEL SECURITY;
"""

# Its own part so a test can run it again (it touches only folders not linked yet).
BACKFILL = r"""
-- The backfill reads every tenant's rows: the walls are lifted for it, inside this one transaction.
ALTER TABLE agentzaaheen.local_folders NO FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.local_folders DISABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.model_hosts NO FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.model_hosts DISABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.workspaces NO FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.workspaces DISABLE ROW LEVEL SECURITY;

UPDATE agentzaaheen.local_folders f
SET approved_host = h.host_id,
    approved_host_hash = encode(sha256(convert_to(h.base_url, 'UTF8')), 'hex')
FROM agentzaaheen.model_hosts h
WHERE f.setting = 'our_server'
  AND f.approved_host IS NULL
  AND h.tenant_id = f.tenant_id
  AND h.label = 'local-gemma'
  AND h.changed_by = 'system:model-import'
  AND h.step_up_at IS NULL
  AND h.removed_at IS NULL
  AND EXISTS (SELECT 1 FROM agentzaaheen.workspaces w
              WHERE w.tenant_id = f.tenant_id AND w.workspace_id = f.project_id AND w.state = 'active');

ALTER TABLE agentzaaheen.local_folders ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.local_folders FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.model_hosts ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.model_hosts FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.workspaces ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.workspaces FORCE ROW LEVEL SECURITY;
"""

_GRANTS = r"""
GRANT UPDATE (approved_host, approved_host_hash) ON agentzaaheen.local_folders TO agentzaaheen_app;
"""

SQL = _COLUMNS + BACKFILL + _GRANTS
