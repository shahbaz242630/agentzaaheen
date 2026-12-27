"""The whole platform with an honest label on every part.

:data:`ABILITIES` is what the page shows under "What works today". :data:`AREAS` and :data:`CONNECTIONS`
are what the scout chooses from. The labels mean the same in all three:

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
_LIVE = "/api/workspaces/desert-rose"
_ASK = ("POST", f"{_LIVE}/agents/x/ask")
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
        "A buyer writes at 02:40 with a deadline. The reply is ready before you open the shop.",
        routes=(
            _ASK, ("POST", f"{_LIVE}/email-drafts/x/send"),
        ),
        job="inbox",
    ),
    Item(
        "website", "Website", "works_now",
        "Reads your website, follows its links and compares its prices with your list.",
        "A lamp is shown at 102 dirhams, your list says 120. The fix waits for your yes.",
        routes=(_ASK, ("GET", "/shop/")), job="website",
    ),
    Item(
        "marketing", "Marketing", "works_now",
        "Writes a short post from your own facts, never from guesses.",
        "A post about free gift wrap, on the news page after your yes.",
        routes=(_ASK, ("GET", "/shop/news")), job="content",
    ),
    Item(
        "analytics", "Analytics", "works_now",
        "Writes the daily report: what was done, what waits, what it cost.",
        "Two replies and one website fix wait for you. One email is severe.",
        routes=(_ASK, ("GET", "/api/briefings")), job="report",
    ),
    Item(
        "code", "Code", "being_built",
        "Reviews changes to your code and explains why a build failed.",
        "A build broke. The report names the step and the likely cause.",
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
        "200 bowls asked for, a complete quotation waiting within the hour.",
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
         (("POST", f"{_LIVE}/emails/needs-you/read"), _ASK)),
    Item("website", "Website", "works_now", "The website the agent checks.", "Six made-up pages.", _SAMPLE,
         (_ASK, ("GET", "/shop/"))),
    Item("orders", "Orders", "works_now", "The order book the agent looks orders up in.",
         "Eight made-up orders.", _SAMPLE, (_ASK,)),
    Item("price_list", "Price list", "works_now", "The prices the agent may use and compare with.",
         "The sample list, or a file of your own.", _SAMPLE,
         (("GET", f"{_LIVE}/folders"),)),
    _ours("gmail", "Gmail", "Reads and answers a Gmail inbox.", "Your real inbox instead of the sample."),
    _ours("outlook", "Outlook", "Reads and answers an Outlook inbox.", "The same, for Microsoft mail."),
    _ours("github", "GitHub", "Reads code, changes and builds.", "Why the last build failed."),
    _ours("supabase", "Supabase", "Reads the health of an app's database.", "Is the database answering?"),
    _ours("stripe", "Stripe", "Reads payments and subscriptions.", "What came in this week."),
    _ours("paddle", "Paddle", "Reads payments and subscriptions.", "Who cancelled, and how many renewed."),
    _ours("revenuecat", "RevenueCat", "Reads the subscriptions of an app.", "How many subscribers it has."),
    _ours("uptime", "Uptime", "Asks your addresses whether they answer.", "The app was away for 4 minutes."),
    _ours("health_checks", "Health checks", "Notices when a job stops reporting.", "The backup did not run."),
    Item("aws", "AWS", "planned", "Reads the state of your servers.", "A server's disk is almost full."),
    Item("azure", "Microsoft Azure", "planned", "Reads the state of your servers.", "The same, on Azure."),
    Item("google_cloud", "Google Cloud", "planned", "Reads the state of your servers.",
         "The same, on Google Cloud."),
    Item("vercel", "Vercel", "planned", "Reads deployments.", "Which release is live, and since when."),
    Item("grafana", "Grafana", "planned", "Reads your dashboards.", "The one number that moved."),
    Item("social_media", "Social media", "planned", "Publishes approved posts.",
         "The news post on your channels."),
    Item("online_shops", "Online shops", "planned", "Reads orders and stock from a shop.",
         "Real orders instead of the sample."),
)  # fmt: skip


@dataclass(frozen=True)
class Option:
    """One service a pillar can be connected with, and how a customer really connects it."""

    id: str
    name: str
    what: str
    guide: tuple[str, ...]
    soon: bool = False  # not in our product yet: the page says so, and the guide tells the plan


@dataclass(frozen=True)
class Pillar:
    """One of the five parts of a business the set-up connects. One option is enough."""

    id: str
    name: str
    what: str
    options: tuple[Option, ...]
    turns_on: str | None = None  # the connection the agents then really use; without one: sample numbers


_CUSTOMIZE = "Open Customize, then Connectors, and choose"
_LAST = "Agent Zaaheen tests it, and only then shows it as connected."


def _cloud(item: str, name: str, what: str, access: str) -> Option:
    """A place where servers and apps run. We have none of these connections yet, only the plan."""
    return Option(item, name, what, (
        f"You will choose {name} under Customize, then Connectors.",
        access,
        "It will read the state only. Starting, stopping or changing anything stays with you.",
    ), soon=True)  # fmt: skip


PILLARS: tuple[Pillar, ...] = (
    Pillar(
        "communication", "Communication", "Where your customers write to you.",
        (
            Option("gmail", "Gmail", "Reads the inbox and prepares the replies.", (
                f"{_CUSTOMIZE} Gmail.",
                "Sign in on Google's own page and allow it to read the inbox. Your password stays there.",
                "Sending is a separate permission, and every reply still waits for your yes.",
            )),
            Option("outlook", "Outlook", "The same for an Outlook or Microsoft 365 mailbox.", (
                f"{_CUSTOMIZE} Outlook.",
                "Sign in on Microsoft's own page and allow it to read the inbox. Your password stays there.",
                "Sending is a separate permission, and every reply still waits for your yes.",
            )),
        ),
        turns_on="mailbox",
    ),
    Pillar(
        "monitoring", "Monitoring", "Whether your website, app and regular jobs work.",
        (
            Option("uptime", "Uptime", "Asks your addresses whether they answer.", (
                f"{_CUSTOMIZE} Uptime.",
                "Give it the public addresses to watch. Nothing secret is needed.",
                "It asks them every few minutes and tells you when one stops answering.",
            )),
            Option("health_checks", "Health checks", "Notices when a regular job stops reporting.", (
                f"{_CUSTOMIZE} Healthchecks.",
                "Make a read-only key in your Healthchecks project and save it in your own install.",
                _LAST,
            )),
            Option("supabase", "Supabase", "Watches the health of an app's database.", (
                f"{_CUSTOMIZE} Supabase.",
                "Make a token in your Supabase account and save it in your own install.",
                "It reads the state and the health of the database, never the data in it.",
            )),
            _cloud("aws", "AWS", "Watches your servers and services on Amazon Web Services.",
                   "You will give it a role in AWS that can only read."),
            _cloud("azure", "Microsoft Azure", "Watches your servers and services on Azure.",
                   "You will give it an app registration in Azure with the Reader role."),
            _cloud("google_cloud", "Google Cloud", "Watches your servers and services on Google Cloud.",
                   "You will give it a service account in Google Cloud that can only view."),
            _cloud("vercel", "Vercel", "Watches your website's releases on Vercel.",
                   "You will give it access to one project in Vercel."),
        ),
    ),
    Pillar(
        "code", "Code maintenance", "The code behind your website or app.",
        (
            Option("github", "GitHub", "Reads changes and builds, and says why one failed.", (
                f"{_CUSTOMIZE} GitHub.",
                "Make a token on GitHub that can only read this repository, and save it in your own install.",
                _LAST,
            )),
        ),
    ),
    Pillar(
        "content", "Content", "What you publish.",
        (
            Option("website", "Website", "Reads your pages, and prepares fixes and news.", (
                "Connect the GitHub repository your website is kept in.",
                "The agents read the pages and compare them with your own price list.",
                "A fix or a post is a proposal: it goes on the website only after your yes.",
            )),
        ),
        turns_on="website",
    ),
    Pillar(
        "payments", "Payments", "What comes in, and which payments fail.",
        (
            Option("stripe", "Stripe", "Reads payments, refunds and subscriptions.", (
                f"{_CUSTOMIZE} Stripe.",
                "Make a restricted key in Stripe that can only read, and save it in your own install.",
                "A key that fails the read-only checks is refused, and you confirm that it can only read.",
            )),
            Option("paddle", "Paddle", "Reads payments, refunds and subscriptions.", (
                f"{_CUSTOMIZE} Paddle.",
                "Make a key in Paddle that can only read, and save it in your own install.",
                "Every call it makes only reads. It never changes a payment.",
            )),
            Option("revenuecat", "RevenueCat", "Reads the subscriptions of an app.", (
                f"{_CUSTOMIZE} RevenueCat.",
                "Make a key in RevenueCat that can only read, and save it in your own install.",
                "It reads totals only, never a customer's name.",
            )),
        ),
    ),
)  # fmt: skip


@dataclass(frozen=True)
class Ability:
    """One line under "What works today"."""

    id: str
    name: str
    label: Label
    what: str
    routes: tuple[tuple[str, str], ...] = ()  # as for an :class:`Item`


ABILITIES: tuple[Ability, ...] = (
    Ability("board", "The Board's chat", "works_now",
            "Ask about the business, or tell it what to do. It answers from the business's own facts.",
            (("POST", "/api/chat"), ("POST", f"{_LIVE}/chat"))),
    Ability("agents", "Asking agents", "works_now",
            "Set one agent to work, or all of them. You see each step and what it cost.",
            (_ASK,)),
    Ability("scout", "The scout", "works_now",
            "Reads what the business wrote about itself and suggests which agents to start with.",
            (("POST", f"{_LIVE}/scout"),)),
    Ability("website", "Website check", "works_now",
            "Reads every page and compares it with your price list. A fix goes on the page after your yes.",
            (_ASK, ("GET", "/shop/"), ("POST", f"{_LIVE}/proposals/x/approve"))),
    Ability("posts", "Posts", "works_now",
            "Writes a short post from your own facts. It goes on the news page after your yes.",
            (_ASK, ("GET", "/shop/news"), ("POST", f"{_LIVE}/proposals/x/approve"))),
    Ability("inbox", "Inbox", "works_now",
            "Sorts every email, looks the facts up and writes replies for your yes.",
            (_ASK, ("POST", f"{_LIVE}/email-drafts/x/send"))),
    Ability("reports", "Reports", "works_now",
            "Says what was done, what waits for you and what it cost.",
            (_ASK, ("GET", "/api/briefings"))),
    Ability("lessons", "Lessons", "works_now",
            "Your corrections become lessons. An agent uses one only after you accept it.",
            (("POST", f"{_LIVE}/emails/x/mark"), ("POST", f"{_LIVE}/lessons/x/accept"))),
    Ability("files", "Files", "works_now",
            "Bring a file, such as a price list, and the agents work with it.",
            (("POST", "/api/files"), ("GET", f"{_LIVE}/folders"))),
    Ability("gmail", "Gmail", "being_built", "Reads a Gmail inbox and prepares the replies."),
    Ability("outlook", "Outlook", "being_built", "The same for an Outlook or Microsoft 365 mailbox."),
    Ability("github", "GitHub", "being_built", "Reads code, changes and builds, and opens a pull request."),
    Ability("supabase", "Supabase", "being_built", "Watches the health of an app's database."),
    Ability("stripe", "Stripe", "being_built", "Reads payments, refunds and subscriptions."),
    Ability("paddle", "Paddle", "being_built", "Reads payments, refunds and subscriptions."),
    Ability("revenuecat", "RevenueCat", "being_built", "Reads the subscriptions of an app."),
    Ability("uptime", "Uptime", "being_built", "Asks your addresses if they answer, and tells you when not."),
    Ability("health_checks", "Health checks", "being_built", "Notices when a regular job stops reporting."),
    Ability("code_review", "Code review", "being_built",
            "Reviews changes to your code and explains why a build failed."),
    Ability("private_models", "Private AI models", "being_built",
            "The same agents on a model on your own server, so your data stays with you."),
    Ability("writing_code", "Writing code", "planned", "One agent writes the fix, another one reviews it."),
    Ability("clouds", "AWS, Azure, Google Cloud and Vercel", "planned",
            "Watches your servers and releases there, and tells you when something stops."),
    Ability("social", "Social media and ads", "planned", "Prepares posts and small campaigns for your yes."),
    Ability("tenders", "Tenders", "planned", "Puts a quotation together from your price list, in time."),
    Ability("live_pricing", "Live pricing", "planned", "Follows supplier prices and proposes your new ones."),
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
    return {
        "labels": labels,
        "areas": _shown(AREAS),
        "connections": _shown(CONNECTIONS),
        "abilities": [
            {"id": one.id, "name": one.name, "label": one.label, "what": one.what} for one in ABILITIES
        ],
    }
