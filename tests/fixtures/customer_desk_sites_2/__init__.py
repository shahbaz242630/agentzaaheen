"""A second forty made-up websites with their answers, to measure the website job once more, fairly.

**Everything here is made up.** There are no real businesses, people or addresses; outside links go to
example.com. 25 websites have planted faults, 15 are sound and 8 of those tempt a false alarm.

**Why a second set.** The first forty (``tests/fixtures/customer_desk_sites``) were used to improve the
check, so they no longer measure it fairly. These were written on 25 Dec 2026 by a helper who had seen
the first set, but neither the check's code nor any result, and who never ran the check on them.

The shape of a website, what counts as found, as a false alarm and as the right fix, and what is right
on a website (exact addresses, VAT 5%, one US dollar is 3.6725 dirhams) are the first set's, word for
word: see its package. ``LISTED`` adds the line of the owner's list each shown price was compared with,
by hand, so that a test can prove the websites, the lists and the answers agree.

Rules of use: **run it once, after the faults the first set showed are fixed.** Never change an answer
because a run disagreed with it. If one is plainly wrong, fix it in its own commit that says why, and
give the numbers before and after. Once a result here has been used to improve the check, this set is
spent too.
"""

from __future__ import annotations

from tests.fixtures.customer_desk_sites.shape import Block, Fault, SiteCase, SitePage
from tests.fixtures.customer_desk_sites_2.faulty import FAULTY
from tests.fixtures.customer_desk_sites_2.listed import LISTED, Listed
from tests.fixtures.customer_desk_sites_2.sound import SOUND

SITES: tuple[SiteCase, ...] = (*FAULTY, *SOUND)

__all__ = ["LISTED", "SITES", "Block", "Fault", "Listed", "SiteCase", "SitePage"]
