"""The website job: read every page, follow every link, compare every price. This part is code only.

Before it, ``list_reader`` has the AI say what the columns of a price list mean, when that can be had.

It reads the desk's own made-up website through ``site.answer``, starting at its front page
and following only links that stay under ``/shop/``. A price is only judged against a price
list the owner gave; without one it is not judged at all. What can be put right safely becomes
a proposal with "before" and "after"; everything else is told to the owner. Where a price, a currency,
the VAT or a product's name leaves a doubt, the owner is told what is unclear and nothing is proposed.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from desk import approvals, files, prices, site
from desk.site_match import meant, resolved, thing
from desk.site_reader import JOB, Page, count, price_tag, read_page, settle
from desk.store import Tx

MAX_PAGES = 40


@dataclass(frozen=True)
class Problem:
    """One thing that is wrong. ``after`` is the safe fix, if there is one."""

    kind: str
    path: str
    block: str
    text: str
    before: str
    after: str | None


def read_all(tx: Tx, desk_id: str) -> dict[str, Page]:
    """Every page that can be reached from the front page by links inside the website."""
    found: dict[str, Page] = {}
    waiting = [site.ROOT]
    while waiting and len(found) < MAX_PAGES:
        path = waiting.pop(0)
        if path in found:
            continue
        found[path] = read_page(tx, desk_id, path)
        if found[path].status == 200:
            asked = [resolved(path, to) for to, _, _ in found[path].links]
            waiting += [to for to in asked if to and to.startswith(site.ROOT) and to != site.STYLE_PATH]
    return found


def broken_links(seen: dict[str, Page]) -> list[Problem]:
    """Links that lead to no page, with the page they surely meant, and pages that do not answer."""
    titles = {path: page.title for path, page in seen.items() if page.status == 200}
    problems, down = [], set[str]()
    for page in seen.values():
        for written, words, block in page.links if page.status == 200 else []:
            to = resolved(page.path, written)
            if to is None or to == site.STYLE_PATH or to in titles:
                continue
            status = seen[to].status if to in seen else 404
            if status != 404:
                if to not in down:
                    down.add(to)
                    problems.append(_down(to, words, status))
                continue
            if not block or (to.startswith(site.ROOT) and to not in seen):  # beyond MAX_PAGES: not read
                continue
            after = meant(to, words, titles, site.ROOT)
            why = "which does not exist" if to.startswith(site.ROOT) else "which is no page of this website"
            text = f'The link "{words}" goes to {written}, {why}.'
            problems.append(Problem("link", page.path, block, text, written, after))
    if (front := seen.get(site.ROOT)) is not None and front.status != 200 and site.ROOT not in down:
        problems.append(_down(site.ROOT, "Home", front.status))
    return problems


def _down(path: str, words: str, status: int) -> Problem:
    text = f'The page "{words}" at {path} does not answer: it gives the error {status}.'
    return Problem("page", path, "", text, path, None)


@dataclass(frozen=True)
class Compared:
    """How the prices compare with the owner's lists."""

    problems: list[Problem]
    names: list[str]  # the lists used
    checked: int
    unknown: int  # on the website, but in no list
    unclear: int = 0  # in a list, but nothing certain can be said


def compare_prices(seen: dict[str, Page], lists: Sequence[tuple[str, Sequence[files.Offer]]]) -> Compared:
    """Every price on the website against the owner's price lists."""
    names = [name for name, priced in lists if any(offer.price for offer in priced)]
    cut = any(len(offers) >= files.MAX_OFFERS for _, offers in lists)
    known = _Known([offer for _, priced in lists for offer in priced])
    products = [(page, product) for page in seen.values() for product in page.products if names]
    alone = Counter(thing(product.get("item", "")) for _, product in products)
    said = {page.path: _vat_said([page]) for page in seen.values()}
    everywhere = _vat_said(list(seen.values()))
    problems, checked, unknown, unclear = [], 0, 0, 0
    for page, product in products:
        item, size, tag = (
            product.get("item", ""),
            product.get("size", ""),
            price_tag(product.get("price", "")),
        )
        name = f"{item}, size {size}" if size else item
        fits, sure = known.find(item, size, only_one=alone[thing(item)] == 1)
        if not fits:
            unknown += 1
            nowhere = "in none of the prices I read" if cut else "in no price list you gave me"
            text = f"{name}: it is on your website for {tag or 'no price'}, but {nowhere}."
            problems.append(Problem("not_in_list", page.path, product["block"], text, tag, None))
            continue
        shown = prices.read(tag)
        verdict = _judged(fits, shown, said[page.path] or everywhere, sure=sure)
        if verdict.right:
            checked += 1
            continue
        where = f"{fits[0].file} line {fits[0].line}"
        after = None if verdict.price is None else prices.restyled(tag, verdict.price)
        if verdict.price is not None and after is not None:
            checked += 1
            wanted = prices.spelled(verdict.price)
            listed = (
                f"{fits[0].price} before VAT, so {wanted} with 5% VAT" if wanted != fits[0].price else wanted
            )
            text = f"{name}: the website says {tag or 'nothing'}, {where} says {listed}."
            if any(offer.only_ai for offer in fits):
                text += (
                    " Only the AI read which column holds the price, so look at the list before you say yes."
                )
        else:
            unclear += 1
            why = verdict.why or "I cannot write the new price there with certainty"
            text = (
                f"{name}: the website says {tag or 'nothing'}. {_upper(why)} ({where}). So I changed nothing."
            )
        problems.append(Problem("price", page.path, product["block"], text, tag, after))
    return Compared(problems, names, checked, unknown, unclear)


def _upper(text: str) -> str:
    return text[:1].upper() + text[1:]


def _vat_said(pages: Sequence[Page]) -> str:
    """What the texts of these pages say about VAT in the prices; nothing when they disagree."""
    said = {basis for page in pages for text in page.texts if (basis := prices.vat_said_of_prices(text))}
    return said.pop() if len(said) == 1 else ""


class _Known:
    """The lines of the price lists, by product."""

    def __init__(self, offers: Sequence[files.Offer]) -> None:
        self._exact: dict[str, list[files.Offer]] = {}
        self._any_size: dict[str, list[files.Offer]] = {}
        for offer in offers:
            self._exact.setdefault(offer.named_with_size, []).append(offer)
            self._any_size.setdefault(offer.named, []).append(offer)

    def find(self, item: str, size: str, *, only_one: bool) -> tuple[list[files.Offer], bool]:
        """The lines for a product, and whether it is surely the same one."""
        if exact := self._exact.get(thing(item, size)):
            return exact, True
        lines = self._any_size.get(thing(item), [])
        if size:  # the list names no size: one price for all of them
            return [offer for offer in lines if not offer.size], only_one
        return lines, False  # the website names no size, the list does


def _judged(fits: Sequence[files.Offer], shown: prices.Amount, vat: str, *, sure: bool) -> prices.Verdict:
    """What the lines of the lists say about one price on the website."""
    ours = [offer for offer in fits if offer.currency == files.SHOP_CURRENCY]
    if not ours:
        return _other_currency(fits, shown)
    verdicts = []
    for offer in ours:
        if offer.price:
            verdicts.append(prices.judge(shown, _listed(offer), vat))
        elif any(prices.spelled(value) in offer.also for value in shown.readings):
            verdicts.append(prices.Verdict(right=True))
        else:
            verdicts.append(prices.Verdict(why="I cannot read one certain price for it in your list"))
    if sure and len({(o.price, o.vat, o.sale) for o in ours}) > 1:
        return prices.Verdict(why="your files give different prices, so I did not choose one")
    if any(verdict.right for verdict in verdicts):
        return prices.Verdict(right=True)
    if sure or verdicts[0].why:
        return verdicts[0]
    return prices.Verdict(why="your list and the website do not name the same size")


def _listed(offer: files.Offer) -> prices.Listed:
    also = tuple(Decimal(value) for value in offer.also)
    sale = None if offer.sale is None else Decimal(offer.sale)
    return prices.Listed(Decimal(offer.price), offer.vat, also, sale, offer.no_sale, offer.unsure)


def _other_currency(fits: Sequence[files.Offer], shown: prices.Amount) -> prices.Verdict:
    """A list in dollars can be held against dirhams at the fixed rate; for the rest there is no rate."""
    offer = fits[0]
    if offer.currency == "dollars" and offer.price and shown.currency in {None, prices.SHOP}:
        worth = Decimal(offer.price) * prices.PEG
        if any(prices.near(value, worth, exact=False) for value in shown.readings):
            return prices.Verdict(right=True)
        about = f"{worth:.2f} dirhams at the fixed rate"
        return prices.Verdict(why=f"your list says {offer.price} dollars, about {about}")
    return prices.Verdict(why=f"your list gives it in {offer.currency}, and I know no rate for that")


def run(tx: Tx, desk_id: str, now: datetime) -> None:
    """Check the whole website and keep what was found, with a proposal for each safe fix."""
    seen = read_all(tx, desk_id)
    for page in seen.values():
        tx.run(
            "UPDATE site_pages SET status = ? WHERE desk_id = ? AND path = ?", page.status, desk_id, page.path
        )
    alive = sum(page.status == 200 for page in seen.values())
    tx.job_step(desk_id, JOB, now, "read", f"Read your website: {alive} pages answer.", by="code",
                detail="\n".join(f"{p.path} {p.status}" for p in seen.values()))  # fmt: skip
    links = broken_links(seen)
    tx.job_step(
        desk_id,
        JOB,
        now,
        "check",
        f"Followed every link: {_said(len(links), 'is', 'are')} broken.",
        by="code",
    )
    compared, doubts = compare_prices(seen, files.listed(tx, desk_id)), files.doubts(tx, desk_id)
    if compared.names:
        wrong = sum(problem.after is not None for problem in compared.problems)
        result = f"{_said(wrong, 'does', 'do')} not match" if wrong else "all match"
        text = f"Compared {compared.checked} prices with {', '.join(compared.names)}: {result}."
        if compared.unknown:
            text += f" {compared.unknown} are in no list, so I did not judge them."
        if compared.unclear:
            text += f" {compared.unclear} are not clear, so I ask you."
    elif doubts:
        text = "I could not read a price in what you gave me, so I did not check any price. I do not guess."
    else:
        text = "You gave me no price list, so I did not check any price. I do not guess."
    tx.job_step(desk_id, JOB, now, "compare", text, by="code")
    tx.run("UPDATE desks SET price_list = ? WHERE id = ?", ", ".join(compared.names) or None, desk_id)
    unread = [Problem("list", site.ROOT, "", text, name, None) for name, text in doubts]
    titles = {p.path: p.title or p.path for p in seen.values()}
    _keep(tx, desk_id, [*unread, *links, *compared.problems], titles, now)
    settle(tx, desk_id)
    waiting = count(tx, desk_id, "waiting")
    if waiting:
        fixes = "fix waits" if waiting == 1 else "fixes wait"
        text = f"{waiting} {fixes} for your yes. Nothing changes before it."
        tx.job_step(desk_id, JOB, now, "wait", text, by="code")
    if left := count(tx, desk_id, "turned_down"):
        text = f"{left} left as {'it is' if left == 1 else 'they are'}, because you turned the fix down."
        tx.job_step(desk_id, JOB, now, "check", text, by="code")


def _said(count: int, one: str, many: str) -> str:
    return f"{count or 'none'} {one if count == 1 else many}"


def _keep(tx: Tx, desk_id: str, problems: Sequence[Problem], titles: dict[str, str], now: datetime) -> None:
    """Keep the findings: what still stands stays as it is, what is gone goes, what is new is added.

    A fix the owner turned down is not proposed again while nothing about it changed.
    """
    before = {
        _same(row["block_id"], row["before"], row["after"], row["text"]): row
        for row in tx.all("SELECT * FROM findings WHERE desk_id = ? AND state != 'fixed'", desk_id)
    }
    for problem in problems:
        if before.pop(_same(problem.block, problem.before, problem.after, problem.text), None) is not None:
            continue
        proposal_id = None
        title = "Your price list" if problem.kind == "list" else titles[problem.path]
        if problem.after is not None:
            proposal_id = approvals.propose_change(
                tx, desk_id, now=now, block=problem.block, path=problem.path, title=titles[problem.path],
                what=problem.text, before=problem.before, after=problem.after, kind=problem.kind,
            )  # fmt: skip
        tx.run(
            "INSERT INTO findings (id, desk_id, kind, path, page_title, block_id, text, before, "
            "after, state, "
            "proposal_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            str(uuid4()), desk_id, problem.kind, problem.path, title, problem.block,
            problem.text, problem.before, problem.after, "waiting" if proposal_id else "owner", proposal_id,
        )  # fmt: skip
    for gone in before.values():
        tx.run("DELETE FROM findings WHERE id = ?", gone["id"])
        tx.run(
            "UPDATE proposals SET state = 'turned_down' WHERE id = ? AND state = 'open'", gone["proposal_id"]
        )


def _same(block: str, before: str, after: str | None, text: str) -> tuple[str, str, str | None, str]:
    """What makes a finding the same one: the change itself, or what the owner is told when there is none."""
    return block, before, after, text if after is None else ""
