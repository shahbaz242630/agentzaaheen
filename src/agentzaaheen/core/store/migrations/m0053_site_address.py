"""Migration 0053: the owner's site address, one https address the dashboard is also reached at (ADR-042 §8).

Out of the box the dashboard answers at ``localhost`` only. An owner who puts
their own tunnel or reverse proxy in front saves its address here, such as
``https://team.example.com``; the dashboard then answers there too.

- ``site_address``: ``https://`` + a lowercase ASCII host name (an
  international name in its ``xn--`` form) + an optional port; no path, query,
  fragment or user name. NULL: none (localhost only), the default, so nothing
  changes until the owner saves one. The policy layer checks it fully
  (``core.auth.site_address``); this is the database's own floor.

Set, changed and cleared by the owner only, with their own passkey; the row's
``changed_by``, ``changed_at`` and ``step_up_at`` record the newest change. The
table's grants (read, add, change, never delete) already cover the column.

Migrations 0049 and 0052 belong to other slices; this one does not depend on them.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "site_address"

SQL = r"""
ALTER TABLE agentzaaheen.tenant_settings ADD COLUMN site_address text
    CHECK (site_address IS NULL OR (
        char_length(site_address) <= 300
        AND site_address ~ '^https://[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]{1,5})?$'
        AND site_address !~ '\.\.'
    ));
"""
