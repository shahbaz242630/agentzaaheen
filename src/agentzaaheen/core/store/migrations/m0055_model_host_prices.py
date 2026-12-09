"""Migration 0055: what a cloud model host costs, and the OpenAI door's fixed address (ADR-046 slice 6).

Slice 6 lets the owner point the model map's levels (2, 2b, 3 and 4) at a host
of their own choosing, and adds the **OpenAI door** (``openai_cloud``). A cloud
model costs money for each call, and the monthly spend caps (ADR-033) can only
count what they know the price of. So a host may now carry the owner's price:

- ``price_in_usd`` and ``price_out_usd``: USD per million tokens in and out,
  both or neither, each above 0 and at most 1,000. A price of 0 would let a
  cloud model slip past the caps, so it is refused. Empty for a host that costs
  nothing per call (the customer's own machine).
- The OpenAI door always carries a price: no price, no host (Decision 2).
- The two cloud doors are fixed addresses: ``openai_cloud`` is always
  ``https://api.openai.com`` and ``anthropic`` always
  ``https://api.anthropic.com``, and each call to them carries a key.

What a host is never changes in place (0037): a price is written when the host
is added and kept when its trust changes (a new row copies it). The table's
existing grants (read and add) already cover the new columns; the app may not
change a price later.

Migration 0054 belongs to another slice built at the same time; this one does
not depend on it.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "model_host_prices"

SQL = r"""
ALTER TABLE agentzaaheen.model_hosts
    ADD COLUMN price_in_usd numeric(10, 4) CHECK (price_in_usd > 0 AND price_in_usd <= 1000),
    ADD COLUMN price_out_usd numeric(10, 4) CHECK (price_out_usd > 0 AND price_out_usd <= 1000),
    ADD CONSTRAINT model_hosts_price_pair CHECK ((price_in_usd IS NULL) = (price_out_usd IS NULL)),
    ADD CONSTRAINT model_hosts_openai_door CHECK (kind <> 'openai_cloud'
        OR (base_url = 'https://api.openai.com' AND price_in_usd IS NOT NULL AND auth = 'bearer')),
    ADD CONSTRAINT model_hosts_anthropic_door CHECK (kind <> 'anthropic'
        OR (base_url = 'https://api.anthropic.com' AND auth = 'bearer'));
"""
