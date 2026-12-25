"""The whole platform with an honest label on every part: the one table the page reads.

- **works_now**: a visitor can press it in this demo, and it has tests. ``routes`` names where;
  a test calls each of them, so nothing can be called working that is not there.
- **being_built**: we have it, or part of it, but not in this demo.
- **planned**: an idea with a place, and nothing more.

Only what works now can be switched on or run. The page shows the others as a card.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

type Label = Literal["works_now", "being_built", "planned"]
LABELS: tuple[tuple[Label, str], ...] = (
    ("works_now", "Already working"),
    ("being_built", "In progress"),
    ("planned", "Coming next"),
)
_NOT_HERE = "On our platform, not connected in this demo."
_SAMPLE = "A sample connection with made-up data."


@dataclass(frozen=True)
class Item:
    """One area of work, or one connection."""

    id: str
    name: str
    label: Label
    what: str
    example: str
    note: str | None = None
    routes: tuple[tuple[str, str], ...] = ()  # method and path, for what works now
    job: str | None = None  # the job an area does


AREAS: tuple[Item, ...] = (
    Item(
        "customers", "Customers", "works_now",
        "Reads and sorts every email, looks facts up and writes replies for your yes.",
        "A buyer writes at 02:40 with a deadline. The reply waits for your yes long before it ends.",
        routes=(
            ("POST", "/api/run"), ("POST", "/api/emails/x/prepare"), ("POST", "/api/proposals/x/approve"),
        ),
        job="inbox",
    ),
    Item(
        "website", "Website", "works_now",
        "Reads your website, follows its links and compares its prices with your list.",
        "A lamp is shown at 102 dirhams, your list says 120. The fix waits for your yes.",
        routes=(("POST", "/api/run"), ("GET", "/shop/")), job="website",
    ),
    Item(
        "marketing", "Marketing", "works_now",
        "Writes a short post from your own facts, never from guesses.",
        "A post about free gift wrap, on the news page after your yes.",
        routes=(("POST", "/api/run"), ("GET", "/shop/news")), job="content",
    ),
    Item(
        "analytics", "Analytics", "works_now",
        "Writes the daily report: what was done, what waits, what it cost.",
        "Two replies and one website fix wait for you. One email is severe.",
        routes=(("POST", "/api/run"), ("GET", "/api/desk")), job="report",
    ),
    Item(
        "code", "Code", "being_built",
        "Reviews changes to your code and explains why a build failed.",
        "The build broke. The report names the step and the likely cause.",
        "Reviews and explanations run on our platform, not in this demo. Writing the fix comes next.",
    ),
    Item(
        "uptime", "Uptime and maintenance", "being_built",
        "Watches whether your website and apps answer, and when certificates end.",
        "The shop page stopped answering at 03:10. You are told which part and since when.",
        "Runs on our platform, not in this demo.",
    ),
    Item(
        "social", "Social media and ads", "planned",
        "Prepares posts and small campaigns for your channels, for your yes.",
        "The approved news post, cut to fit two channels.",
    ),
    Item(
        "tenders", "Tenders and quotations", "planned",
        "Puts a quotation together from your price list before the deadline.",
        "200 bowls asked for at 02:40, a complete quotation waiting long before the deadline.",
    ),
    Item(
        "live_pricing", "Live pricing", "planned",
        "Follows supplier prices and proposes new ones for your list.",
        "A supplier raised a price. Three of yours would now lose money.",
    ),
    Item(
        "product_planning", "Product planning", "planned",
        "Collects what customers ask for and turns it into a plan.",
        "Eleven customers asked for a larger lamp this month.",
    ),
)  # fmt: skip


def _ours(item: str, name: str, what: str, example: str) -> Item:
    return Item(item, name, "being_built", what, example, _NOT_HERE)


CONNECTIONS: tuple[Item, ...] = (
    Item("mailbox", "Mailbox", "works_now", "The inbox the agent reads.", "Ten made-up emails.", _SAMPLE,
         (("POST", "/api/connections/mailbox"), ("POST", "/api/run"))),
    Item("website", "Website", "works_now", "The website the agent checks.", "Six made-up pages.", _SAMPLE,
         (("POST", "/api/connections/website"), ("GET", "/shop/"))),
    Item("orders", "Orders", "works_now", "The order book the agent looks orders up in.",
         "Eight made-up orders.", _SAMPLE, (("POST", "/api/connections/orders"),)),
    Item("price_list", "Price list", "works_now", "The prices the agent may use and compare with.",
         "The sample list, or a file of your own.", _SAMPLE,
         (("POST", "/api/connections/price_list"), ("POST", "/api/files/sample"))),
    _ours("gmail", "Gmail", "Reads and answers a Gmail inbox.", "Your real inbox instead of the sample."),
    _ours("outlook", "Outlook", "Reads and answers an Outlook inbox.", "The same, for Microsoft mail."),
    _ours("github", "GitHub", "Reads code, changes and builds.", "Why the last build failed."),
    _ours("supabase", "Supabase", "Reads the health of an app's database.", "Is the database answering?"),
    _ours("stripe", "Stripe", "Reads payments and subscriptions.", "What came in this week."),
    _ours("paddle", "Paddle", "Reads payments and subscriptions.", "Who cancelled, and how many renewed."),
    _ours("uptime", "Uptime", "Asks your addresses whether they answer.", "The app was away for 4 minutes."),
    _ours("health_checks", "Health checks", "Notices when a job stops reporting.", "The backup did not run."),
    Item("vercel", "Vercel", "planned", "Reads deployments.", "Which release is live, and since when."),
    Item("grafana", "Grafana", "planned", "Reads your dashboards.", "The one number that moved today."),
    Item("social_media", "Social media", "planned", "Publishes approved posts.",
         "The news post on your channels."),
    Item("online_shops", "Online shops", "planned", "Reads orders and stock from a shop.",
         "Real orders instead of the sample."),
)  # fmt: skip

WORKING_AREAS = tuple(item.id for item in AREAS if item.label == "works_now")
WORKING_CONNECTIONS = tuple(item.id for item in CONNECTIONS if item.label == "works_now")
LATER_AREAS = {item.id: item.label for item in AREAS if item.label != "works_now"}  # may be named, never run
AREA_OF_JOB = {item.job: item.id for item in AREAS if item.job is not None}


def _shown(items: tuple[Item, ...]) -> list[dict[str, str | None]]:
    order = {label: place for place, (label, _) in enumerate(LABELS)}
    return [
        {key: getattr(item, key) for key in ("id", "name", "label", "what", "example", "note")}
        for item in sorted(items, key=lambda item: order[item.label])
    ]


def shown() -> dict[str, object]:
    """The table as the page gets it."""
    labels = [{"id": label, "name": name} for label, name in LABELS]
    return {"labels": labels, "areas": _shown(AREAS), "connections": _shown(CONNECTIONS)}
