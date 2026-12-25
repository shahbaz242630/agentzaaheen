"""A third forty made-up websites with their answers, for the website job's final score.

**Everything here is made up.** There are no real businesses, people or addresses; outside links go to
example.com. 25 websites have planted faults, 15 are sound and 8 of those tempt a false alarm.

**Why a third set.** The first two (``customer_desk_sites`` and ``customer_desk_sites_2``) were used to
improve the check and are practice now. These were written on 25 Dec 2026 by the helper who wrote the
second set, who had read neither the check's code nor any result, and never ran the check on them. They
are meant to be like what small businesses really hand over: most price lists are ordinary but written in
many ways, and only some are difficult.

The shape of a website, what counts as found, as a false alarm and as the right fix, and what is right
on a website (exact addresses, VAT 5%, one US dollar is 3.6725 dirhams) are the first set's, word for
word: see its package. ``LISTED`` has the line of the owner's list each shown price was compared with.

Rules of use: **run it once.** Never change an answer because a run disagreed with it. If one is plainly
wrong, fix it in its own commit that says why, and give the numbers before and after. Once a result here
has been used to improve the check, this set is spent too.
"""

from __future__ import annotations

from tests.fixtures.customer_desk_sites.shape import Block, Fault, SiteCase, SitePage
from tests.fixtures.customer_desk_sites_2.listed import Listed
from tests.fixtures.customer_desk_sites_3.faulty import FAULTY
from tests.fixtures.customer_desk_sites_3.listed import LISTED
from tests.fixtures.customer_desk_sites_3.sound import SOUND

SITES: tuple[SiteCase, ...] = (*FAULTY, *SOUND)

__all__ = ["LISTED", "SITES", "Block", "Fault", "Listed", "SiteCase", "SitePage"]
