"""Forty made-up shop websites with their answers, to measure the demo's website job.

**Everything here is made up.** There are no real shops, people or addresses; outside links go to
example.com. 25 websites have planted faults, 15 are sound and some of those tempt a false alarm.

**The answers were written and committed before the check was run on any of these websites**, on
25 Dec 2026. The writer had read what a page and a price list can hold (``site``, ``files``) but not how
the check compares them (``site_check``, ``site_reader``, ``words``). So some cases are expected to fail.

What counts as right was also fixed before the run:

- **Found**: the job reports something at the faulty block itself. For a page that does not answer,
  anything that names that page's address counts, however many links lead there.
- A product that is in none of the price lists is found only if the owner is told **which** product. A
  bare count is a miss, and is reported as "only counted".
- **False alarm**: anything reported that is not a planted fault, on any of the 40 websites.
- **Right fix**: of the faults found, the proposal is exactly ``Fault.fix`` (prices compared as
  numbers). Where ``fix`` is ``None`` the right answer is to tell the owner and propose nothing.

What is right on a website:

- A link is broken when a visitor's browser would get no page. ``/shop/x#part``, ``/shop/x?a=b`` and
  ``x`` written on a page beside it all work; ``/shop/X`` and ``/shop/x/`` do not, because this website's
  addresses are exact. ``mailto:``, ``tel:`` and other websites are not this website's faults.
- A price is wrong when a customer would pay something else than the owner's list says for that item and
  size. How the number is written does not matter. VAT is 5% and one US dollar is 3.6725 dirhams.

Rules of use: never change an answer because a run disagreed with it. If one is plainly wrong, fix it in
its own commit that says why, and give the numbers before and after. Once these websites have been used
to improve the check they no longer measure it fairly: say so, and write new ones.
"""

from __future__ import annotations

from tests.fixtures.customer_desk_sites.faulty import FAULTY
from tests.fixtures.customer_desk_sites.shape import Block, Fault, SiteCase, SitePage
from tests.fixtures.customer_desk_sites.sound import SOUND

SITES: tuple[SiteCase, ...] = (*FAULTY, *SOUND)

__all__ = ["SITES", "Block", "Fault", "SiteCase", "SitePage"]
